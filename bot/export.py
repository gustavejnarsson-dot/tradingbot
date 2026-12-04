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

    start_cap = _num(state.get("starting_capital_sek"))
    if start_cap is None:
        try:
            from bot.config import load_config
            start_cap = float(load_config().get("starting_capital_sek", 100000))
        except Exception:
            start_cap = 100000.0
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
            "value_sek": _r(_num(r.get("value_sek"))),
            "fee_sek": _r(_num(r.get("fee_sek"))),
            "pnl_sek": _r(_num(r.get("pnl_sek"))),
            "reason": r.get("reason") or "",
        })
    trades.sort(key=lambda x: x["_t"] or datetime.min.replace(tzinfo=timezone.utc))
    closed = [t for t in trades if t["pnl_sek"] is not None]
    wins = [t for t in closed if t["pnl_sek"] > 0]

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
        "periods": periods,
        "series": series,
        "daily": daily,
        "allocation": {"region": region_alloc, "side": side_alloc},
        "positions": positions,
        "trades": [{k: v for k, v in t.items() if k != "_t"} for t in reversed(trades[-N_TRADES:])],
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
