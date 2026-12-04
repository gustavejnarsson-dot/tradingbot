"""Build docs/data/dashboard.json from data/* for the static dashboard.

Stdlib only (no pandas) so it is cheap and robust. Every input file may be missing
on a fresh start; the output is then a valid, mostly empty document that the page
renders as empty states.
"""
from __future__ import annotations

import csv
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bot.config import DATA_DIR, DOCS_DIR
from bot.universe import BENCHMARKS, INSTRUMENTS, MARKETS, REGIONS, is_open

TZ = ZoneInfo("Europe/Stockholm")
MAX_POINTS = 2000
FULL_RES_DAYS = 35          # keep every point this far back when downsampling
N_TRADES = 200
N_NEWS = 60
BASE_COLS = {"time", "equity_sek", "cash_sek", "long_sek", "short_sek", "n_positions"}
PERIODS = [("today", "Idag"), ("week", "Vecka"), ("month", "Månad"), ("total", "Totalt")]
N_CLOSED = 150
SPARK_POINTS = 96           # max points per position sparkline
MIN_DAYS_RATIO = 5          # need this many daily returns for Sharpe/Sortino/volatility
TRADING_DAYS = 252
NORDIC = {"SE", "NO", "DK", "FI"}
CFD_MARKETS = {"FX", "CMD"}
DEFAULT_COSTS = {"nordic_courtage_pct": 0.069, "foreign_courtage_pct": 0.15, "courtage_min_sek": 1,
                 "fx_fee_pct": 0.25, "slippage_pct": 0.05, "cfd_spread_pct": 0.05}


# ---------------------------------------------------------------- helpers
def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _read_csv(path: Path) -> list[dict]:
    try:
        with path.open(newline="", encoding="utf-8") as f:
            return [r for r in csv.DictReader(f) if r]
    except OSError:
        return []


def _num(v, default=None):
    if v is None or v == "":
        return default
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    return x if math.isfinite(x) else default


def _ts(v) -> datetime | None:
    if not v:
        return None
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _iso(d: datetime | None) -> str | None:
    return d.astimezone(timezone.utc).isoformat(timespec="seconds") if d else None


def _r(x, n=2):
    return None if x is None else round(x, n)


def _pct(a, b):
    """Percent change from b to a."""
    if a is None or not b:
        return None
    return (a / b - 1) * 100


def _period_starts(now: datetime) -> dict[str, datetime | None]:
    local = now.astimezone(TZ)
    day = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return {
        "today": day,
        "week": day - timedelta(days=local.weekday()),
        "month": day.replace(day=1),
        "total": None,
    }


def _asset_class(inst: dict, market: str) -> str:
    typ = inst.get("type", "stock")
    if typ == "lev_etf":
        return "lev"
    if market == "FX" or inst.get("market") == "FX":
        return "fx"
    if market == "CMD" or inst.get("market") == "CMD":
        return "cmd"
    return "stock"


def _exit_kind(reason: str) -> str:
    r = (reason or "").lower()
    if "trailing" in r:
        return "trail"
    if "stop" in r:
        return "stop"
    if "signal" in r or "vänd" in r or "score" in r or "poäng" in r:
        return "signal"
    return "other"


def _fee_split(market: str, currency: str, value: float, fee: float, costs: dict) -> dict:
    """Split an actual fee into courtage / FX / spread using the configured cost model,
    scaled so the parts add up to the recorded fee."""
    v = abs(value or 0)
    if market in CFD_MARKETS:
        parts = {"courtage": 0.0, "fx": 0.0, "spread": v * costs["cfd_spread_pct"] / 100}
    else:
        pct = costs["nordic_courtage_pct"] if market in NORDIC else costs["foreign_courtage_pct"]
        parts = {"courtage": max(float(costs["courtage_min_sek"]), v * pct / 100),
                 "fx": v * costs["fx_fee_pct"] / 100 if currency and currency != "SEK" else 0.0,
                 "spread": 0.0}
    tot = sum(parts.values())
    if fee is None:
        return parts
    if tot <= 0:
        return {"courtage": fee, "fx": 0.0, "spread": 0.0}
    return {k: x * fee / tot for k, x in parts.items()}


def _std(xs: list[float]) -> float | None:
    if len(xs) < 2:
        return None
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def _closed_trades(trades: list[dict]) -> list[dict]:
    """Pair every SELL/COVER with the open lot it closes (FIFO per ticker, average cost)."""
    lots: dict[str, dict] = {}
    out = []
    for t in trades:
        side, tk, qty = t["side"], t["ticker"], abs(t["qty"] or 0)
        if side in ("BUY", "SHORT"):
            lot = lots.get(tk)
            if lot is None or lot["side"] != side:
                lot = lots[tk] = {"side": side, "qty": 0.0, "value": 0.0, "fee": 0.0, "time": t["_t"],
                                  "reason": t["reason"]}
            lot["qty"] += qty
            lot["value"] += abs(t["value_sek"] or 0)
            lot["fee"] += t["fee_sek"] or 0
        elif side in ("SELL", "COVER"):
            lot = lots.get(tk)
            exp_side = "BUY" if side == "SELL" else "SHORT"
            if lot and lot["side"] == exp_side and lot["qty"] > 0:
                frac = min(1.0, qty / lot["qty"]) if lot["qty"] else 1.0
                entry_val, entry_fee = lot["value"] * frac, lot["fee"] * frac
                entry_time, entry_reason = lot["time"], lot["reason"]
                entry_px = (entry_val / qty / (t.get("fx") or 1)) if qty else None
                lot["qty"] -= qty
                lot["value"] -= entry_val
                lot["fee"] -= entry_fee
                if lot["qty"] <= 1e-9:
                    del lots[tk]
            else:
                entry_val = entry_fee = entry_time = entry_px = None
                entry_reason = ""
            pnl = t["pnl_sek"]
            if pnl is None and entry_val is not None:
                gross = (abs(t["value_sek"] or 0) - entry_val) * (1 if side == "SELL" else -1)
                pnl = gross - (t["fee_sek"] or 0) - (entry_fee or 0)
            hold_h = ((t["_t"] - entry_time).total_seconds() / 3600
                      if entry_time and t["_t"] else None)
            out.append({
                "ticker": tk, "name": t["name"], "market": t["market"],
                "class": _asset_class(INSTRUMENTS.get(tk, {}), t["market"]),
                "side": "short" if side == "COVER" else "long",
                "entry_time": _iso(entry_time), "exit_time": t["time"], "_t": t["_t"],
                "hold_hours": _r(hold_h, 2), "qty": t["qty"],
                "entry_price": _r(entry_px, 4) if entry_px else None, "exit_price": t["price"],
                "currency": t["currency"],
                "entry_value_sek": _r(entry_val),
                "fees_sek": _r((t["fee_sek"] or 0) + (entry_fee or 0)),
                "pnl_sek": _r(pnl),
                "return_pct": _r(pnl / entry_val * 100, 3) if pnl is not None and entry_val else None,
                "exit_kind": _exit_kind(t["reason"]), "reason": t["reason"], "entry_reason": entry_reason,
            })
    return out


def _stop_level(pos_state: dict, last: float | None, short: bool, s: dict):
    """Effective stop (the tighter of hard stop and trailing stop) in local currency.
    Uses strategy.stop_level() (ATR-aware) when available, else fixed percentages."""
    entry = _num(pos_state.get("entry_price"))
    if entry is None:
        return None, None
    try:
        from bot.strategy import stop_level as _sl
        lvl, kind = _sl({**pos_state, "qty": -1 if short else 1}, s)
        if _num(lvl) is not None and _num(lvl) > 0:
            return float(lvl), kind
    except Exception:  # noqa: BLE001 – fall back to the fixed-% rule below
        pass
    stop, trail = s.get("stop_loss_pct"), s.get("trailing_stop_pct")
    if stop is None and trail is None:
        return None, None
    if not short:
        cands = []
        if stop is not None:
            cands.append((entry * (1 - stop / 100), "stop"))
        peak = _num(pos_state.get("peak"), entry)
        if trail is not None and peak:
            cands.append((peak * (1 - trail / 100), "trail"))
        lvl, kind = max(cands)
    else:
        cands = []
        if stop is not None:
            cands.append((entry * (1 + stop / 100), "stop"))
        trough = _num(pos_state.get("trough"), entry)
        if trail is not None and trough:
            cands.append((trough * (1 + trail / 100), "trail"))
        lvl, kind = min(cands)
    return lvl, kind


def _thin(pts: list, n: int) -> list:
    if len(pts) <= n:
        return pts
    step = (len(pts) - 1) / (n - 1)
    return [pts[round(i * step)] for i in range(n)]


def _health(data_dir: Path, news: dict, last_update) -> dict:
    """Bot health: bot.health.summary() when available, plus cheap fallbacks from data/."""
    out: dict = {}
    try:
        if Path(data_dir).resolve() != Path(DATA_DIR).resolve():
            raise ImportError("health.summary() describes the live bot only")
        from bot import health as _h  # optional module (owned by the data agent)
        res = _h.summary()
        if isinstance(res, dict):
            out = json.loads(json.dumps(res, default=str))
            out["available"] = True
    except Exception as e:  # noqa: BLE001 – the dashboard must never break on health
        out = {"available": False, "error": f"{type(e).__name__}"} if not isinstance(e, ImportError) else {
            "available": False}
    out.setdefault("last_cycle", _iso(last_update))
    out.setdefault("last_news_analysis", news.get("last_analysis"))
    if "pending_news" not in out:
        pend = _read_json(data_dir / "news_pending.json")
        if isinstance(pend, dict) and isinstance(pend.get("items"), list):
            out["pending_news"] = len(pend["items"])
        elif isinstance(pend, list):
            out["pending_news"] = len(pend)
    return out


# ---------------------------------------------------------------- equity
def _load_equity(rows: list[dict], start_cap: float, started: datetime | None):
    """Returns (times, equity, {bench: values}) sorted by time; prepends the
    starting point (equity = starting capital) when state.started precedes the data."""
    bench_names = list(BENCHMARKS)
    if rows:
        bench_names += [c for c in rows[0] if c not in BASE_COLS and c not in BENCHMARKS]
    pts = []
    for r in rows:
        t, eq = _ts(r.get("time")), _num(r.get("equity_sek"))
        if t is None or eq is None:
            continue
        pts.append((t, eq, _num(r.get("cash_sek")), _num(r.get("long_sek")), _num(r.get("short_sek")),
                    {b: _num(r.get(b)) for b in bench_names}))
    pts.sort(key=lambda p: p[0])
    if pts and started and started < pts[0][0]:
        first = pts[0]
        pts.insert(0, (started, start_cap, start_cap, 0.0, 0.0, dict(first[5])))
    # forward/back-fill benchmark gaps so every point has a value
    for b in bench_names:
        last = None
        for p in pts:
            if p[5][b] is None:
                p[5][b] = last
            else:
                last = p[5][b]
        nxt = None
        for p in reversed(pts):
            if p[5][b] is None:
                p[5][b] = nxt
            else:
                nxt = p[5][b]
    bench_names = [b for b in bench_names if any(p[5][b] for p in pts)]
    return pts, bench_names


def _downsample(idx: list[int], times: list[datetime]) -> list[int]:
    if len(idx) <= MAX_POINTS:
        return idx
    cutoff = times[idx[-1]] - timedelta(days=FULL_RES_DAYS)
    old, recent = [i for i in idx if times[i] < cutoff], [i for i in idx if times[i] >= cutoff]
    by_day: dict = {}
    for i in old:                       # last point per local day for the old part
        by_day[times[i].astimezone(TZ).date()] = i
    out = sorted(by_day.values()) + recent
    if len(out) > MAX_POINTS:           # still too many: uniform stride, keep the last
        step = math.ceil(len(out) / MAX_POINTS)
        out = out[::step] + ([out[-1]] if out[-1] not in out[::step] else [])
    return out


def _max_drawdown(values: list[float]) -> float:
    peak, mdd = None, 0.0
    for v in values:
        peak = v if peak is None or v > peak else peak
        if peak:
            mdd = min(mdd, (v / peak - 1) * 100)
    return mdd


# ---------------------------------------------------------------- build
def build(now: datetime | None = None, data_dir: Path = DATA_DIR,
          out_path: Path = DOCS_DIR / "data" / "dashboard.json") -> None:
    now = (now or datetime.now(timezone.utc))
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    data_dir, out_path = Path(data_dir), Path(out_path)

    state = _read_json(data_dir / "state.json") or {}
    snap = _read_json(data_dir / "snapshot.json") or {}
    signals = _read_json(data_dir / "signals.json") or {}
    news = _read_json(data_dir / "news.json") or {}
    trades_raw = _read_csv(data_dir / "trades.csv")
    eq_rows = _read_csv(data_dir / "equity.csv")

    try:
        from bot.config import load_config
        cfg = load_config()
    except Exception:  # noqa: BLE001
        cfg = {}
    costs = {**DEFAULT_COSTS, **(cfg.get("costs") or {})}
    strat = cfg.get("strategy") or {}
    start_cap = _num(state.get("starting_capital_sek"))
    if start_cap is None:
        start_cap = _num(cfg.get("starting_capital_sek"), 100000.0)
    started = _ts(state.get("started"))

    pts, bench_names = _load_equity(eq_rows, start_cap, started)
    times = [p[0] for p in pts]
    eqs = [p[1] for p in pts]

    # current values: snapshot > last equity row > state
    equity = _num(snap.get("equity_sek"), eqs[-1] if eqs else None)
    cash = _num(snap.get("cash_sek"), _num(state.get("cash_sek"), pts[-1][2] if pts else None))
    if equity is None:
        equity = cash if cash is not None and not state.get("positions") else start_cap
    if cash is None:
        cash = equity
    long_sek = abs(_num(snap.get("long_sek"), pts[-1][3] if pts else 0) or 0)
    short_sek = abs(_num(snap.get("short_sek"), pts[-1][4] if pts else 0) or 0)
    t_snap = _ts(snap.get("time"))
    if t_snap and _num(snap.get("equity_sek")) is not None and (not times or t_snap > times[-1]):
        # snapshot is newer than the series (or there is no series yet): extend it
        pts.append((t_snap, equity, cash, long_sek, short_sek, dict(pts[-1][5]) if pts else {}))
        times.append(t_snap)
        eqs.append(equity)

    # ---- trades
    trades = []
    for r in trades_raw:
        t = _ts(r.get("time"))
        trades.append({
            "time": _iso(t) if t else r.get("time"),
            "_t": t,
            "side": (r.get("side") or "").upper(),
            "ticker": r.get("ticker") or "",
            "name": r.get("name") or INSTRUMENTS.get(r.get("ticker"), {}).get("name", r.get("ticker")),
            "market": r.get("market") or "",
            "qty": _r(_num(r.get("qty")), 4),
            "price": _r(_num(r.get("price")), 4),
            "currency": r.get("currency") or "",
            "fx": _num(r.get("fx")),
            "value_sek": _r(_num(r.get("value_sek"))),
            "fee_sek": _r(_num(r.get("fee_sek"))),
            "pnl_sek": _r(_num(r.get("pnl_sek"))),
            "reason": r.get("reason") or "",
        })
    trades.sort(key=lambda x: x["_t"] or datetime.min.replace(tzinfo=timezone.utc))
    closed = [t for t in trades if t["pnl_sek"] is not None]
    wins = [t for t in closed if t["pnl_sek"] > 0]
    round_trips = _closed_trades(trades)

    # ---- periods
    starts = _period_starts(now)
    periods = {}
    for key, label in PERIODS:
        ps = starts[key]
        started_in_period = True
        if ps is None or not pts:
            base_i = 0 if pts else None
        else:
            before = [i for i, t in enumerate(times) if t < ps]
            started_in_period = not before
            base_i = before[-1] if before else 0
        base_eq = eqs[base_i] if base_i is not None else start_cap
        if key == "total" or started_in_period:
            base_eq = start_cap  # the bot began inside this period: measure from starting capital
        bench = {}
        if base_i is not None and base_i < len(pts) - 1:  # need two points to measure a change
            for b in bench_names:
                v0, v1 = pts[base_i][5].get(b), pts[-1][5].get(b)
                bench[b] = _r(_pct(v1, v0), 3)
        in_p = [t for t in trades if ps is None or (t["_t"] and t["_t"] >= ps)]
        periods[key] = {
            "label": label,
            "start": _iso(ps) if ps else _iso(started or (times[0] if times else None)),
            "base_equity": _r(base_eq),
            "pnl_sek": _r(equity - base_eq),
            "pct": _r(_pct(equity, base_eq), 3),
            "bench": bench,
            "n_trades": len(in_p),
            "realized_sek": _r(sum(t["pnl_sek"] or 0 for t in in_p)),
        }

    # ---- equity series (rebased benchmarks)
    keep = _downsample(list(range(len(pts))), times)
    bench_series = {}
    for b in bench_names:
        first = next((p[5][b] for p in pts if p[5].get(b)), None)
        bench_series[b] = [_r(pts[i][5][b] * start_cap / first) if first and pts[i][5].get(b) else None
                           for i in keep]
    series = {
        "t": [int(times[i].timestamp()) for i in keep],
        "equity": [_r(eqs[i]) for i in keep],
        "bench": bench_series,
    }

    # ---- daily returns (Stockholm calendar days)
    daily, prev = [], start_cap
    by_day: dict = {}
    for t, e in zip(times, eqs):
        by_day[t.astimezone(TZ).date()] = e
    for d in sorted(by_day):
        e = by_day[d]
        daily.append({"date": d.isoformat(), "equity": _r(e), "pnl_sek": _r(e - prev), "pct": _r(_pct(e, prev), 3)})
        prev = e

    # ---- positions
    positions = []
    for p in snap.get("positions") or []:
        tk = p.get("ticker", "")
        inst = INSTRUMENTS.get(tk, {})
        positions.append({
            "ticker": tk,
            "name": p.get("name") or inst.get("name", tk),
            "market": p.get("market") or inst.get("market", ""),
            "region": p.get("region") or inst.get("region") or REGIONS.get(p.get("market"), "Övrigt"),
            "type": inst.get("type", "stock"),
            "side": p.get("side") or ("short" if (_num(p.get("qty"), 0) or 0) < 0 else "long"),
            "qty": _r(_num(p.get("qty")), 4),
            "entry_price": _r(_num(p.get("entry_price")), 4),
            "last_price": _r(_num(p.get("last_price")), 4),
            "currency": p.get("currency") or inst.get("currency", ""),
            "value_sek": _r(_num(p.get("value_sek"))),
            "pnl_sek": _r(_num(p.get("pnl_sek"))),
            "pnl_pct": _r(_num(p.get("pnl_pct")), 3),
            "fee_sek": _r(_num(p.get("fee_sek"))),
            "weight_pct": _r(_num(p.get("weight_pct")), 2),
            "entry_time": p.get("entry_time"),
            "reason": p.get("reason") or "",
        })
    if not positions and state.get("positions"):
        # no snapshot yet: fall back to state (no live prices)
        for tk, p in state["positions"].items():
            inst = INSTRUMENTS.get(tk, {})
            qty = _num(p.get("qty"), 0) or 0
            val = qty * (_num(p.get("entry_price"), 0) or 0) * (_num(p.get("entry_fx"), 1) or 1)
            positions.append({
                "ticker": tk, "name": inst.get("name", tk), "market": p.get("market") or inst.get("market", ""),
                "region": inst.get("region", "Övrigt"), "type": inst.get("type", "stock"),
                "side": "short" if qty < 0 else "long", "qty": qty,
                "entry_price": _num(p.get("entry_price")), "last_price": None,
                "currency": p.get("currency") or inst.get("currency", ""), "value_sek": _r(val),
                "pnl_sek": None, "pnl_pct": None,
                "weight_pct": _r(abs(val) / equity * 100 if equity else None),
                "entry_time": p.get("entry_time"), "reason": p.get("reason") or "",
            })
    positions.sort(key=lambda p: -abs(p["value_sek"] or 0))

    # stop level, holding time and a price sparkline per open position
    prev = _read_json(out_path) or {}
    prev_spark = {(p.get("ticker"), p.get("entry_time")): p.get("spark") or []
                  for p in prev.get("positions") or [] if isinstance(p, dict)}
    hist = _read_json(data_dir / "price_history.json") or {}
    st_pos = state.get("positions") or {}
    t_now = t_snap or (times[-1] if times else now)
    for p in positions:
        tk, short = p["ticker"], p["side"] == "short"
        inst = INSTRUMENTS.get(tk, {})
        p["class"] = _asset_class(inst, p["market"])
        ps = st_pos.get(tk) or {}
        last = p["last_price"] if p["last_price"] is not None else _num(ps.get("last_price"))
        lvl, kind = _stop_level({**ps, "entry_price": ps.get("entry_price", p["entry_price"])}, last, short, strat)
        p["stop_price"] = _r(lvl, 4)
        p["stop_kind"] = kind
        p["stop_dist_pct"] = _r((lvl / last - 1) * 100 * (1 if short else -1), 2) if lvl and last else None
        et = _ts(p["entry_time"])
        p["hold_hours"] = _r((t_now - et).total_seconds() / 3600, 2) if et else None
        # sparkline: [epoch, price] pairs since entry; merges data/price_history.json (optional)
        # with what earlier exports accumulated, then appends the current price.
        pts_s: dict[int, float] = {}
        for x in prev_spark.get((tk, p["entry_time"])) or []:
            if isinstance(x, list) and len(x) == 2 and _num(x[1]) is not None:
                pts_s[int(x[0])] = float(x[1])
        for x in (hist.get(tk) or []) if isinstance(hist, dict) else []:
            tt = _ts(x[0]) if isinstance(x, list) and len(x) == 2 else None
            if tt and (not et or tt >= et) and _num(x[1]) is not None:
                pts_s[int(tt.timestamp())] = float(x[1])
        if et and p["entry_price"] is not None:
            pts_s.setdefault(int(et.timestamp()), p["entry_price"])
        if last is not None:
            pts_s[int(t_now.timestamp())] = last
        p["spark"] = _thin([[k, _r(v, 4)] for k, v in sorted(pts_s.items())], SPARK_POINTS)
    if positions and not (long_sek or short_sek):
        long_sek = sum(p["value_sek"] or 0 for p in positions if p["side"] == "long")
        short_sek = sum(abs(p["value_sek"] or 0) for p in positions if p["side"] == "short")

    # ---- allocation (gross exposure, % of equity)
    reg: dict[str, float] = {}
    for p in positions:
        reg[p["region"]] = reg.get(p["region"], 0) + abs(p["value_sek"] or 0)
    order = ["Norden", "Europa", "USA", "Valuta", "Råvaror"]
    region_alloc = [{"name": k, "value_sek": _r(v), "pct": _r(v / equity * 100 if equity else 0)}
                    for k, v in sorted(reg.items(), key=lambda kv: (order.index(kv[0]) if kv[0] in order else 9))]
    side_alloc = [{"name": "Lång", "value_sek": _r(long_sek), "pct": _r(long_sek / equity * 100 if equity else 0)},
                  {"name": "Kort", "value_sek": _r(short_sek), "pct": _r(short_sek / equity * 100 if equity else 0)}]

    # ---- news
    items = sorted(news.get("items") or [], key=lambda i: _ts(i.get("published")) or datetime.min.replace(tzinfo=timezone.utc),
                   reverse=True)[:N_NEWS]
    news_items = [{
        "ticker": i.get("ticker"),
        "name": INSTRUMENTS.get(i.get("ticker") or "", {}).get("name"),
        "title": i.get("title") or "",
        "publisher": i.get("publisher") or "",
        "link": i.get("link") or "",
        "published": _iso(_ts(i.get("published"))),
        "score": _r(_num(i.get("score")), 2),
        "summary": i.get("summary") or "",
    } for i in items]
    ticker_signals = sorted(({
        "ticker": tk, "name": INSTRUMENTS.get(tk, {}).get("name", tk),
        "score": _r(_num(s.get("score")), 3), "confidence": _r(_num(s.get("confidence")), 2),
        "summary": s.get("summary") or "", "updated": s.get("updated"),
    } for tk, s in (news.get("signals") or {}).items()), key=lambda s: -abs(s["score"] or 0))
    macro = news.get("macro") or {}

    # ---- markets
    open_set = {m for m in MARKETS if is_open(m, now)}
    markets = [{"code": m, "name": v["name"], "open": m in open_set, "hours": f'{v["open"]}–{v["close"]}',
                "tz": v["tz"]} for m, v in MARKETS.items()]

    last_update = max([d for d in (_ts(snap.get("time")), times[-1] if times else None) if d], default=None)
    fees = _num(state.get("fees_paid_sek"), None)
    if fees is None:
        fees = sum(t["fee_sek"] or 0 for t in trades)
    borrow = _num(state.get("borrow_fees_sek"), 0) or 0

    # ---- performance analytics
    rets = [d["pct"] / 100 for d in daily if d["pct"] is not None]
    sd = _std(rets)
    mean = sum(rets) / len(rets) if rets else None
    down = [min(0.0, x) for x in rets]
    dd = math.sqrt(sum(x * x for x in down) / len(down)) if down else None
    enough = len(rets) >= MIN_DAYS_RATIO
    ann = math.sqrt(TRADING_DAYS)
    rt_pnl = [c["pnl_sek"] for c in round_trips if c["pnl_sek"] is not None]
    rt_w = [x for x in rt_pnl if x > 0]
    rt_l = [x for x in rt_pnl if x <= 0]
    holds = [c["hold_hours"] for c in round_trips if c["hold_hours"] is not None]
    best_t = max((c for c in round_trips if c["pnl_sek"] is not None), key=lambda c: c["pnl_sek"], default=None)
    worst_t = min((c for c in round_trips if c["pnl_sek"] is not None), key=lambda c: c["pnl_sek"], default=None)
    best_d = max((d for d in daily if d["pct"] is not None), key=lambda d: d["pct"], default=None)
    worst_d = min((d for d in daily if d["pct"] is not None), key=lambda d: d["pct"], default=None)
    pick = lambda c: c and {"name": c["name"], "ticker": c["ticker"], "pnl_sek": c["pnl_sek"],  # noqa: E731
                            "return_pct": c["return_pct"], "exit_time": c["exit_time"]}
    unreal = sum(p["pnl_sek"] or 0 for p in positions)
    split = {"courtage": 0.0, "fx": 0.0, "spread": 0.0}
    slip = 0.0
    for t in trades:
        for k, v in _fee_split(t["market"], t["currency"], t["value_sek"], t["fee_sek"], costs).items():
            split[k] += v
        sp = costs.get("slippage_pct") or 0
        slip += abs(t["value_sek"] or 0) * sp / (100 + sp)
    stats = {
        "n_days": len(rets),
        "sharpe": _r(mean / sd * ann, 2) if enough and sd else None,
        "sortino": _r(mean / dd * ann, 2) if enough and dd else None,
        "volatility_pct": _r(sd * ann * 100, 2) if enough and sd is not None else None,
        "best_day": best_d and {"date": best_d["date"], "pct": best_d["pct"], "pnl_sek": best_d["pnl_sek"]},
        "worst_day": worst_d and {"date": worst_d["date"], "pct": worst_d["pct"], "pnl_sek": worst_d["pnl_sek"]},
        "n_round_trips": len(rt_pnl),
        "avg_win_sek": _r(sum(rt_w) / len(rt_w)) if rt_w else None,
        "avg_loss_sek": _r(sum(rt_l) / len(rt_l)) if rt_l else None,
        "profit_factor": _r(sum(rt_w) / -sum(rt_l), 2) if rt_l and sum(rt_l) < 0 else None,
        "expectancy_sek": _r(sum(rt_pnl) / len(rt_pnl)) if rt_pnl else None,
        "avg_hold_hours": _r(sum(holds) / len(holds), 1) if holds else None,
        "best_trade": pick(best_t),
        "worst_trade": pick(worst_t),
        "realized_sek": _r(sum(rt_pnl) if rt_pnl else sum(t["pnl_sek"] for t in closed)),
        "unrealized_sek": _r(unreal),
        "costs": {"courtage_sek": _r(split["courtage"]), "fx_sek": _r(split["fx"]),
                  "spread_sek": _r(split["spread"]), "borrow_sek": _r(borrow),
                  "slippage_est_sek": _r(slip), "total_sek": _r(fees + borrow)},
        "exit_kinds": {k: sum(1 for c in round_trips if c["exit_kind"] == k)
                       for k in ("stop", "trail", "signal", "other")},
    }

    out = {
        "generated": _iso(now),
        "last_update": _iso(last_update),
        "started": _iso(started or (times[0] if times else None)),
        "starting_capital": _r(start_cap),
        "benchmarks": bench_names,
        "markets": markets,
        "open_markets": [MARKETS[m]["name"] for m in MARKETS if m in open_set],
        "kpi": {
            "equity": _r(equity),
            "cash": _r(cash),
            "total_return_pct": _r(_pct(equity, start_cap), 3),
            "total_return_sek": _r(equity - start_cap),
            "max_drawdown_pct": _r(_max_drawdown([start_cap] + eqs), 3),
            "win_rate_pct": _r(len(wins) / len(closed) * 100 if closed else None, 1),
            "n_trades": len(trades),
            "n_closed": len(closed),
            "n_wins": len(wins),
            "realized_sek": _r(sum(t["pnl_sek"] for t in closed)),
            "fees_paid_sek": _r(fees),
            "borrow_fees_sek": _r(borrow),
            "long_pct": _r(long_sek / equity * 100 if equity else 0),
            "short_pct": _r(short_sek / equity * 100 if equity else 0),
            "gross_pct": _r((long_sek + short_sek) / equity * 100 if equity else 0),
            "net_pct": _r((long_sek - short_sek) / equity * 100 if equity else 0),
            "n_positions": len(positions),
        },
        "stats": stats,
        "health": _health(data_dir, news, last_update),
        "periods": periods,
        "series": series,
        "daily": daily,
        "allocation": {"region": region_alloc, "side": side_alloc},
        "positions": positions,
        "trades": [{k: v for k, v in t.items() if k not in ("_t", "fx")} for t in reversed(trades[-N_TRADES:])],
        "closed": [{k: v for k, v in c.items() if k != "_t"} for c in reversed(round_trips[-N_CLOSED:])],
        "signals": {"time": signals.get("time"), "top": signals.get("top") or []},
        "news": {"last_analysis": news.get("last_analysis"), "macro": {
            "score": _r(_num(macro.get("score")), 3), "summary": macro.get("summary") or ""},
            "items": news_items, "signals": ticker_signals},
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str), encoding="utf-8")
    tmp.replace(out_path)


if __name__ == "__main__":
    build()
