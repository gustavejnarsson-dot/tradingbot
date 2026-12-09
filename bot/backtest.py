"""Daily-bar backtester that runs the *real* strategy and broker code.

    python -m bot.backtest                       # default period, prints stats
    python -m bot.backtest --write               # also writes docs/data/backtest.json
    python -m bot.backtest --fill close          # sensitivity: trade at the signal close

How it works (no look-ahead):
- Daily OHLCV for every instrument, FX rate and benchmark is downloaded once with yfinance
  and cached (pickle) in a temp dir.
- Indicators are computed per ticker with exactly the same definitions as
  `bot.data.compute_indicators`, vectorised over the whole history; the value used on day
  d only depends on bars up to and including d (tested in tests/).
- Each day d: `strategy.score_instruments` on the indicators of close d (news = 0, macro = 0).
  Default fill mode "next_open": `strategy.run_cycle` executes at the next session's open
  (open d+1, slippage + all costs from config.json via `broker.Portfolio`). During each
  session the intraday stops are simulated with the day's high/low (a gap through the stop
  fills at the open), mirroring the live bot that checks stops every 30 min.
- FX: SEK conversion with each day's FX close (open for next-open fills).
- `bot.config.DATA_DIR` is redirected to a temp dir so nothing in data/ is touched.
"""
from __future__ import annotations

import argparse
import json
import math
import pickle
import tempfile
from datetime import datetime, time, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from bot import config as _config
from bot.universe import BENCHMARKS, FX_TICKERS, INSTRUMENTS

DEFAULT_CACHE = Path(tempfile.gettempdir()) / "tradingbot_backtest_cache"
FIELDS = ["Open", "High", "Low", "Close", "Volume"]
IND_COLS = ["price", "sma20", "sma50", "sma200", "rsi14", "mom5", "mom20", "mom60",
            "mom120", "mom252", "mom12_1", "vol20", "vol60", "atr_pct", "vol_ratio", "dist_52w_high"]


# ---------------------------------------------------------------------------- data

def load_history(start: str = "2020-06-01", end: str | None = None,
                 cache_dir: Path | None = None, refresh: bool = False) -> dict[str, pd.DataFrame]:
    """{"open","high","low","close","volume"} -> DataFrame (date x ticker), local currency.
    Covers INSTRUMENTS + FX_TICKERS + BENCHMARKS. Cached per (start, end)."""
    import yfinance as yf

    cache_dir = Path(cache_dir or DEFAULT_CACHE)
    cache_dir.mkdir(parents=True, exist_ok=True)
    end = end or datetime.now(timezone.utc).date().isoformat()
    path = cache_dir / f"hist_{start}_{end}.pkl"
    tickers = list(dict.fromkeys(list(INSTRUMENTS) + list(FX_TICKERS.values()) + list(BENCHMARKS.values())))
    out = pickle.loads(path.read_bytes()) if path.exists() and not refresh else None
    tried = set(out.get("_tried", out["close"].columns)) if out else set()
    missing = [t for t in tickers if t not in tried]
    if out is not None and not missing:
        return out
    # download only what the cache lacks (e.g. after the universe grew), in chunks
    # Yahoo rate-limits (HTTP 429) bursts of ~400 tickers: small chunks with pauses, and a
    # second pass for whatever failed. The cache is keyed by period and merged per ticker,
    # so a grown universe only downloads the new tickers.
    import time as _time
    frames = []
    todo = list(missing)
    for attempt in range(3):
        failed = []
        for i in range(0, len(todo), 50):
            chunk = todo[i:i + 50]
            df = yf.download(chunk, start=start, end=end, auto_adjust=True, progress=False,
                             group_by="column", threads=True)
            if df is not None and not df.empty:
                if not isinstance(df.columns, pd.MultiIndex):
                    df.columns = pd.MultiIndex.from_product([df.columns, chunk])
                df = df.dropna(axis=1, how="all")
                frames.append(df)
            got_now = set(df["Close"].columns) if df is not None and not df.empty and "Close" in df.columns.get_level_values(0) else set()
            failed += [t for t in chunk if t not in got_now]
            _time.sleep(3)
        if not failed:
            break
        todo = failed
        _time.sleep(60)
    new = {}
    for f in FIELDS:
        parts = [d[f] for d in frames if f in d.columns.get_level_values(0)]
        if not parts:
            continue
        d = pd.concat(parts, axis=1)
        d.index = pd.DatetimeIndex(d.index).tz_localize(None).normalize()
        new[f.lower()] = d.groupby(level=0).last().sort_index()
    res = {}
    for f in FIELDS:
        k = f.lower()
        old_f = out[k] if out else None
        new_f = new.get(k)
        if old_f is None:
            res[k] = new_f
        elif new_f is None:
            res[k] = old_f
        else:
            res[k] = pd.concat([old_f, new_f.drop(columns=[c for c in new_f.columns if c in old_f.columns])],
                               axis=1).sort_index()
    got = set(res["close"].dropna(axis=1, how="all").columns) if res.get("close") is not None else set()
    res["_tried"] = sorted(tried | (set(missing) & got))  # failed (rate-limited) ones are retried next time
    path.write_bytes(pickle.dumps(res))
    return res


def _wilder(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def ticker_indicator_history(close: pd.Series, high: pd.Series, low: pd.Series,
                             volume: pd.Series) -> pd.DataFrame:
    """Indicator values for every bar of one ticker, identical to
    bot.data._ticker_indicators evaluated on the history up to that bar."""
    close = close.dropna()
    high, low, volume = (s.reindex(close.index) for s in (high, low, volume))
    out = pd.DataFrame(index=close.index)
    out["price"] = close
    for n in (20, 50, 200):
        out[f"sma{n}"] = close.rolling(n, min_periods=n).mean()
    delta = close.diff()
    gain, loss = _wilder(delta.clip(lower=0), 14), _wilder(-delta.clip(upper=0), 14)
    rsi = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    out["rsi14"] = rsi.where(loss != 0, 100.0).where(gain.notna())
    for n in (5, 20, 60, 120, 252):
        out[f"mom{n}"] = close / close.shift(n) - 1
    out["mom12_1"] = close.shift(21) / close.shift(252) - 1
    rets = close.pct_change()
    out["vol20"] = rets.rolling(20, min_periods=20).std() * np.sqrt(252)
    out["vol60"] = rets.rolling(60, min_periods=60).std() * np.sqrt(252)
    prev = close.shift()
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1, skipna=False)
    atr = _wilder(tr.dropna(), 14).reindex(close.index).ffill()
    out["atr_pct"] = atr / close
    vol = volume.dropna()
    avg = vol.shift(1).rolling(20, min_periods=1).mean()
    vr = (vol / avg).where(avg > 0)
    out["vol_ratio"] = vr.reindex(close.index).ffill()
    hi = pd.concat([high.rolling(252, min_periods=1).max(), close.rolling(252, min_periods=1).max()],
                   axis=1).max(axis=1)
    out["dist_52w_high"] = close / hi - 1
    return out


def indicator_panels(hist: dict) -> dict[str, pd.DataFrame]:
    """col -> DataFrame(date x ticker) on the union calendar, forward-filled across a
    ticker's holidays (values only ever come from bars at or before the date)."""
    cal = hist["close"].index
    per = {}
    for t in INSTRUMENTS:
        if t not in hist["close"] or hist["close"][t].dropna().empty:
            continue
        per[t] = ticker_indicator_history(hist["close"][t], hist["high"][t], hist["low"][t],
                                          hist["volume"][t]).reindex(cal).ffill()
        if INSTRUMENTS[t]["type"] == "cfd":
            per[t]["vol_ratio"] = np.nan  # live data.py has no volume for CFDs
    return {c: pd.DataFrame({t: df[c] for t, df in per.items()}) for c in IND_COLS}


# ---------------------------------------------------------------------------- simulation

def _fx_frames(hist: dict) -> dict[str, pd.DataFrame]:
    """field -> DataFrame(date x currency) of SEK per unit, forward-filled."""
    cols = {cur: t for cur, t in FX_TICKERS.items() if t in hist["close"]}
    close = pd.DataFrame({c: hist["close"][t] for c, t in cols.items()}).ffill()
    opn = pd.DataFrame({c: hist["open"][t] for c, t in cols.items()})
    opn = opn.where(opn > 0).fillna(close.shift(1)).fillna(close)
    return {"close": close, "open": opn}


def _fx_row(frame: pd.DataFrame, d) -> dict:
    row = frame.loc[d]
    return {"SEK": 1.0, **{c: float(v) for c, v in row.items() if v > 0}}


def _legacy_stop_level(pos: dict, s: dict, atr_pct: float = math.nan):
    entry = pos["entry_price"]
    stop, trail = s["stop_loss_pct"] / 100, s["trailing_stop_pct"] / 100
    if pos["qty"] > 0:
        return max(entry * (1 - stop), pos.get("peak", entry) * (1 - trail))
    return min(entry * (1 + stop), pos.get("trough", entry) * (1 + trail))


def _intraday_stops(pf, strat, cfg, day_open, day_high, day_low, atr, fx, markets, now, log):
    """Exit positions whose stop was hit during the session (gap -> fill at open)."""
    s = cfg["strategy"]
    level_fn = getattr(strat, "stop_level", None)
    for t in sorted(pf.positions):
        pos = pf.positions[t]
        if pos["market"] not in markets:
            continue
        o, h, lo = day_open.get(t, np.nan), day_high.get(t, np.nan), day_low.get(t, np.nan)
        if not (o > 0 and h > 0 and lo > 0):
            continue
        a = float(atr.get(t, np.nan))
        lvl = level_fn(pos, s, a) if level_fn else _legacy_stop_level(pos, s, a)
        if isinstance(lvl, tuple):
            lvl = lvl[0]
        if lvl is None or not (lvl > 0):
            continue
        fill = None
        if pos["qty"] > 0:
            if o <= lvl:
                fill = o
            elif lo <= lvl:
                fill = lvl
        else:
            if o >= lvl:
                fill = o
            elif h >= lvl:
                fill = lvl
        if fill is not None:
            side = "SELL" if pos["qty"] > 0 else "COVER"
            tr = pf.trade(side, t, abs(pos["qty"]), fill, fx, now, "Stopp (intradag)")
            if hasattr(strat, "note_exit"):
                strat.note_exit(pf, t, now)
            log.append(tr)
        else:
            # live bot sees intraday prices every 30 min: extend peak/trough
            pos["peak"] = max(float(pos.get("peak", h)), h)
            pos["trough"] = min(float(pos.get("trough", lo)), lo)


def run_backtest(cfg: dict, hist: dict, panels: dict, start: str, end: str | None = None,
                 strat=None, fill: str = "next_open") -> dict:
    """Simulate; returns {"equity": DataFrame(date: equity, gross, net, n), "trades": list}."""
    from bot import broker
    from bot import strategy as default_strategy

    strat = strat or default_strategy
    tmp = Path(tempfile.mkdtemp(prefix="bt_"))
    orig_dir = _config.DATA_DIR
    _config.DATA_DIR = tmp
    try:
        pf = broker.Portfolio(cfg)
        pf.started = f"{start}T00:00:00+00:00"
        closes, opens = hist["close"], hist["open"]
        inst_cols = [t for t in panels["price"].columns]
        cal = closes.index[(closes.index >= pd.Timestamp(start))]
        if end:
            cal = cal[cal <= pd.Timestamp(end)]
        inst_close = closes[inst_cols]
        traded = inst_close.notna()
        trades: list[dict] = []
        rows = []
        pending = None  # (scores, ind) from previous close for next_open mode
        fxf = _fx_frames(hist)
        atr_prev_all = panels["atr_pct"].shift(1)
        for d in cal:
            mk = {INSTRUMENTS[t]["market"] for t in inst_cols if traded.at[d, t]}
            fx_c = _fx_row(fxf["close"], d)
            ind = pd.DataFrame({c: panels[c].loc[d] for c in IND_COLS}).dropna(subset=["price"])
            ind = ind[ind["price"] > 0]
            o_d = opens.loc[d, inst_cols]
            h_d, l_d = hist["high"].loc[d, inst_cols], hist["low"].loc[d, inst_cols]
            atr_prev = atr_prev_all.loc[d]
            if fill == "next_open":
                t_open = datetime.combine(d.date(), time(14, 0), tzinfo=timezone.utc)
                if pending is not None:
                    sc_prev, ind_prev = pending
                    ind_x = ind_prev.copy()
                    px_open = o_d.reindex(ind_x.index)
                    ok = px_open > 0
                    ind_x.loc[ok, "price"] = px_open[ok]
                    ind_x = ind_x[ind_x.index.isin(o_d.index[o_d > 0]) | ind_x.index.isin(list(pf.positions))]
                    trades += strat.run_cycle(pf, ind_x, sc_prev, _fx_row(fxf["open"], d), mk, cfg, t_open)
                _intraday_stops(pf, strat, cfg, o_d, h_d, l_d, atr_prev, fx_c, mk, t_open, trades)
            else:
                t_mid = datetime.combine(d.date(), time(14, 0), tzinfo=timezone.utc)
                _intraday_stops(pf, strat, cfg, o_d, h_d, l_d, atr_prev, fx_c, mk, t_mid, trades)
            now = datetime.combine(d.date(), time(20, 30), tzinfo=timezone.utc)
            sc = _score(strat, ind, cfg)
            if fill == "close":
                trades += strat.run_cycle(pf, ind, sc, fx_c, mk, cfg, now)
            else:
                pf.update_marks(ind["price"])
                if hasattr(strat, "update_state"):
                    strat.update_state(pf, ind["price"], fx_c, now, cfg)
                pending = (sc, ind)
            pf.accrue_borrow_fees(ind["price"], fx_c, now)
            px = ind["price"]
            vals = {t: pf.position_value_sek(t, px, fx_c) for t in pf.positions}
            eq = pf.cash_sek + sum(vals.values())
            rows.append({"date": d, "equity": eq, "gross": sum(abs(v) for v in vals.values()),
                         "net": sum(vals.values()), "n": len(vals),
                         "fees": pf.fees_paid_sek + pf.borrow_fees_sek + getattr(pf, "margin_interest_sek", 0.0)})
        eq = pd.DataFrame(rows).set_index("date")
        return {"equity": eq, "trades": trades, "fees": pf.fees_paid_sek, "borrow": pf.borrow_fees_sek}
    finally:
        _config.DATA_DIR = orig_dir


def _score(strat, ind, cfg):
    try:
        return strat.score_instruments(ind, {}, cfg=cfg)
    except TypeError:  # legacy signature
        return strat.score_instruments(ind, {})


# ---------------------------------------------------------------------------- statistics

def _dd(eq: pd.Series) -> float:
    return float((eq / eq.cummax() - 1).min())


def series_stats(eq: pd.Series) -> dict:
    eq = eq.dropna()
    r = eq.pct_change().dropna()
    years = max((eq.index[-1] - eq.index[0]).days / 365.25, 1e-9)
    total = eq.iloc[-1] / eq.iloc[0] - 1
    cagr = (eq.iloc[-1] / eq.iloc[0]) ** (1 / years) - 1
    vol = r.std() * math.sqrt(252)
    down = r[r < 0]
    dd_std = math.sqrt((down ** 2).sum() / max(len(r), 1)) * math.sqrt(252)
    return {"total_return_pct": round(total * 100, 2), "cagr_pct": round(cagr * 100, 2),
            "max_drawdown_pct": round(_dd(eq) * 100, 2), "volatility_pct": round(vol * 100, 2),
            "sharpe": round(r.mean() * 252 / vol, 2) if vol > 0 else None,
            "sortino": round(r.mean() * 252 / dd_std, 2) if dd_std > 0 else None,
            "calmar": round(cagr / abs(_dd(eq)), 2) if _dd(eq) < 0 else None}


def trade_stats(trades: list[dict], eq: pd.DataFrame) -> dict:
    opens: dict[str, str] = {}
    pnls, holds = [], []
    traded = 0.0
    for t in trades:
        traded += abs(t["value_sek"])
        if t["side"] in ("BUY", "SHORT"):
            opens.setdefault(t["ticker"], t["time"])
        elif t["pnl_sek"] is not None:
            pnls.append(t["pnl_sek"])
            if t["ticker"] in opens:
                a, b = datetime.fromisoformat(opens.pop(t["ticker"])), datetime.fromisoformat(t["time"])
                holds.append((b - a).total_seconds() / 86400)
    pnls = np.array(pnls) if pnls else np.array([0.0])
    wins, losses = pnls[pnls > 0], pnls[pnls < 0]
    years = max((eq.index[-1] - eq.index[0]).days / 365.25, 1e-9)
    e = eq["equity"]
    return {"round_trips": int(len(pnls)) if trades else 0,
            "win_rate_pct": round(len(wins) / max(len(pnls), 1) * 100, 1),
            "profit_factor": round(wins.sum() / -losses.sum(), 2) if losses.sum() < 0 else None,
            "avg_win_sek": round(float(wins.mean()), 0) if len(wins) else 0,
            "avg_loss_sek": round(float(losses.mean()), 0) if len(losses) else 0,
            "avg_hold_days": round(float(np.mean(holds)), 1) if holds else None,
            "turnover_x_per_year": round(traded / e.mean() / years, 1),
            "fees_sek": round(float(eq["fees"].iloc[-1] - eq["fees"].iloc[0]), 0),
            "avg_gross_exposure_pct": round(float((eq["gross"] / e).mean() * 100), 1),
            "avg_net_exposure_pct": round(float((eq["net"] / e).mean() * 100), 1),
            "time_in_market_pct": round(float((eq["n"] > 0).mean() * 100), 1),
            "avg_positions": round(float(eq["n"].mean()), 1)}


def benchmark_curves(hist: dict, index, sek: bool = True) -> dict[str, pd.Series]:
    """Buy-and-hold of OMXS30 and S&P 500 (price index; S&P converted to SEK)."""
    out = {}
    for name in ("OMXS30", "S&P 500"):
        s = hist["close"][BENCHMARKS[name]].reindex(index).ffill()
        if sek and name == "S&P 500":
            s = s * hist["close"][FX_TICKERS["USD"]].reindex(index).ffill()
        out[name] = s
    return out


def month_odds(eq: pd.Series, bench: pd.Series | None = None, horizon: int = 21) -> dict:
    """Odds for a one-month (``horizon`` trading days) run, from every rolling window of the
    backtest's daily equity curve (each start day is one historical "month").

    ``quantiles[h]`` holds the 1st..99th percentile of the h-day return (in %), h = 0..horizon,
    so the dashboard can draw the range of outcomes per day and condition on the live result
    so far (remaining days = horizon - elapsed)."""
    eq = eq.dropna()
    v = eq.to_numpy(dtype=float)
    ps = np.arange(1, 100)
    quant = []
    for h in range(horizon + 1):
        r = (v[h:] / v[: len(v) - h] - 1) * 100 if h else np.zeros(1)
        quant.append([round(float(x), 2) for x in np.percentile(r, ps)])
    m = (v[horizon:] / v[:-horizon] - 1) * 100
    out = {
        "horizon_days": horizon,
        "n_windows": int(len(m)),
        "period": {"start": str(eq.index[0].date()), "end": str(eq.index[-1].date())},
        "p_positive": round(float((m > 0).mean() * 100), 1),
        "p_below_minus10": round(float((m < -10).mean() * 100), 1),
        "p_above_plus10": round(float((m > 10).mean() * 100), 1),
        "median_pct": round(float(np.median(m)), 2),
        "mean_pct": round(float(m.mean()), 2),
        "p5_pct": round(float(np.percentile(m, 5)), 2),
        "p95_pct": round(float(np.percentile(m, 95)), 2),
        "worst_pct": round(float(m.min()), 2),
        "best_pct": round(float(m.max()), 2),
        "quantiles": quant,
    }
    if bench is not None:
        b = bench.reindex(eq.index).ffill().to_numpy(dtype=float)
        bm = (b[horizon:] / b[:-horizon] - 1) * 100
        ok = ~np.isnan(bm)
        if ok.any():
            out["bench_name"] = getattr(bench, "name", None) or "OMXS30"
            out["p_beat_bench"] = round(float((m[ok] > bm[ok]).mean() * 100), 1)
            out["bench_p_positive"] = round(float((bm[ok] > 0).mean() * 100), 1)
            out["bench_median_pct"] = round(float(np.median(bm[ok])), 2)
    return out


def evaluate(res: dict, hist: dict, start=None, end=None) -> dict:
    eq = res["equity"]
    if start is not None:
        eq = eq[eq.index >= pd.Timestamp(start)]
    if end is not None:
        eq = eq[eq.index <= pd.Timestamp(end)]
    tr = [t for t in res["trades"]
          if (start is None or t["time"][:10] >= str(start)[:10]) and (end is None or t["time"][:10] <= str(end)[:10])]
    st = {**series_stats(eq["equity"]), **trade_stats(tr, eq)}
    bench = {k: series_stats(v.dropna()) for k, v in benchmark_curves(hist, eq.index).items()}
    return {"strategy": st, **bench}


# ---------------------------------------------------------------------------- CLI

def backtest_config(cfg: dict) -> dict:
    """Live config adapted to daily bars: session-time entry rules do not apply."""
    c = json.loads(json.dumps(cfg))
    c["strategy"]["entry_buffer_min"] = 0
    return c


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2022-01-03")
    ap.add_argument("--end", default=None)
    ap.add_argument("--split", type=float, default=0.6, help="in-sample fraction")
    ap.add_argument("--fill", choices=["next_open", "close"], default="next_open")
    ap.add_argument("--cache", default=None)
    ap.add_argument("--write", action="store_true", help="write docs/data/backtest.json")
    a = ap.parse_args(argv)

    hist = load_history(end=a.end, cache_dir=a.cache)
    last_full = hist["close"].dropna(how="all").index
    end = a.end or str(last_full[-2].date())  # last complete session
    panels = indicator_panels(hist)
    cfg = backtest_config(_config.load_config())
    res = run_backtest(cfg, hist, panels, a.start, end, fill=a.fill)
    idx = res["equity"].index
    is_end = idx[int(len(idx) * a.split)]
    full = evaluate(res, hist)
    ins = evaluate(res, hist, end=is_end)
    oos = evaluate(res, hist, start=is_end)
    for lbl, st in (("FULL", full), ("IN-SAMPLE", ins), ("OUT-OF-SAMPLE", oos)):
        print(f"== {lbl}")
        for k, v in st.items():
            print(f"  {k:10s} {v}")
    if a.write:
        write_json(res, hist, cfg, full, ins, oos, is_end, a.fill)
    return 0


def write_json(res, hist, cfg, full, ins, oos, is_end, fill) -> Path:
    eq = res["equity"]["equity"]
    bench = benchmark_curves(hist, eq.index)
    weekly = eq.resample("W-FRI").last().dropna()
    if weekly.index[-1] != eq.index[-1]:
        weekly.loc[eq.index[-1]] = eq.iloc[-1]
    cap = float(cfg.get("starting_capital_sek", 100000))
    pts = []
    for d in weekly.index:
        row = {"date": str(d.date()), "strategy": round(float(eq.loc[:d].iloc[-1]) / eq.iloc[0] * cap, 0)}
        for k, s in bench.items():
            s0 = s.dropna()
            row[k] = round(float(s.loc[:d].dropna().iloc[-1] / s0.iloc[0] * cap), 0)
        pts.append(row)
    s = cfg["strategy"]
    params = {k: s[k] for k in s if k != "weights"}
    params["weights"] = s.get("weights")
    params["fill"] = fill
    out = {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "period": {"start": str(eq.index[0].date()), "end": str(eq.index[-1].date())},
        "method": (
            "Dagliga kurser (yfinance), en körning per dag med samma strategi- och mäklarkod som "
            "boten. Signal på dagens stängning, affär på nästa dags öppning med slippage, courtage, "
            "valutaavgift, CFD-spread och blankningsränta. Stopp simuleras intradag med dagens "
            "högsta/lägsta. Nyheter = 0 (kan inte backtestas). Parametrar valda på första 60 % "
            "(in-sample), resten är orört test. Index: prisindex utan utdelning, S&P 500 i SEK. "
            f"Obs: dagens instrumentlista ({len(INSTRUMENTS)} instrument) används bakåt (överlevnadsbias)."),
        "params": params,
        "stats": full,
        "stats_in_sample": ins,
        "stats_out_of_sample": oos,
        "equity": pts,
        "in_sample_end": str(pd.Timestamp(is_end).date()),
        "month_odds": month_odds(eq, bench.get("OMXS30").rename("OMXS30") if "OMXS30" in bench else None),
    }
    path = _config.DOCS_DIR / "data" / "backtest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=1, ensure_ascii=False, default=float))
    return path


if __name__ == "__main__":
    raise SystemExit(main())
