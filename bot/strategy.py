"""Signal scoring and the trading cycle (exits, then entries). Deterministic, no network.

Design (validated with bot/backtest.py, see BACKTEST.md):
- Price-based core score = trend + volatility-normalised momentum (last few days skipped),
  blended with a cross-sectional momentum rank. News and macro (LLM routine) only *tilt*
  the core score; an entry needs the price core to agree on its own (`core_min`).
- Position size from a per-position risk budget: equity * risk_per_position_pct /
  (stop_atr * ATR%), capped per position. Volatile names get small positions, quiet ones
  larger, so every position risks roughly the same amount.
- ATR-based hard stop and trailing stop (fixed-% fallback for positions without ATR).
- Market regime from breadth (share of stocks above their 200-day average): in a weak
  market new longs are smaller and leveraged longs are not opened.
- Portfolio drawdown brake: after a drawdown from the equity peak new positions are smaller.
- Concentration: max positions per correlated group, never long and short the same group.
- Anti-churn: cooldown before re-entering a ticker, max new entries per cycle, no entries
  close to a market's open/close, leveraged ETFs have a max holding time.
Every rule is switched by config.json["strategy"]; missing keys fall back to defaults so an
older config / state keeps working.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from bot.universe import INSTRUMENTS, MARKETS

# Inverse leveraged ETFs (short exposure); the macro view is flipped for them.
INVERSE = {t for t, i in INSTRUMENTS.items() if i["type"] == "lev_etf" and "-" in i["name"]}

DEFAULT_WEIGHTS = {"trend": 0.5, "momentum": 0.5, "news": 0.2, "macro": 0.05, "xs_mom": 0.0}

# Highly correlated clusters: at most `max_per_group` positions each and never both
# directions at once (a long inverse ETF counts as short exposure).
GROUPS = {
    "halvledare": ["NVDA", "AMD", "AVGO", "MU", "ARM", "SMCI", "ASML.AS", "IFX.DE", "SOXL", "SOXS"],
    "usa_index_hävstång": ["TQQQ", "SQQQ", "UPRO", "SPXU"],
    "krypto": ["COIN", "MSTR", "HOOD"],
    "olja": ["CL=F", "BZ=F", "EQNR.OL", "TTE.PA", "XOM"],
    "ädelmetaller": ["GC=F", "SI=F", "PL=F"],
    "nordiska_banker": ["NDA-SE.ST", "SEB-A.ST", "SHB-A.ST", "SWED-A.ST", "DNB.OL"],
    "försvar": ["SAAB-B.ST", "RHM.DE", "KOG.OL"],
    "usd_valuta": ["EURUSD=X", "GBPUSD=X", "AUDUSD=X", "USDSEK=X"],
}
GROUP_OF = {t: g for g, ts in GROUPS.items() for t in ts}


def _groups(t: str, s: dict) -> list[tuple[str, int]]:
    """Concentration groups of a ticker with their limits: the hand-made correlated cluster
    (GROUPS, `max_per_group`) and, if the universe has a "sector" field and `max_per_sector`
    is set, its sector. Instruments without a sector simply have no sector limit."""
    out = []
    g = GROUP_OF.get(t)
    if g and s.get("max_per_group"):
        out.append((g, int(s["max_per_group"])))
    sec = INSTRUMENTS.get(t, {}).get("sector")
    if sec and s.get("max_per_sector"):
        out.append((f"sektor:{sec}", int(s["max_per_sector"])))
    ind = INSTRUMENTS.get(t, {}).get("industry")
    if ind and s.get("max_per_industry"):
        out.append((f"bransch:{ind}", int(s["max_per_industry"])))
    return out

DEFAULTS = {
    # sizing
    "max_positions": 6, "position_size_pct": 20, "lev_etf_size_pct": 10,
    "max_gross_exposure_pct": 150, "risk_per_position_pct": None, "max_position_pct": None,
    # entries / exits
    "allow_short": True, "entry_score": 0.55, "short_entry_score": -0.55, "exit_score": 0.0,
    "core_min": 0.0, "min_hold_hours": 20,
    "stop_loss_pct": 7, "trailing_stop_pct": 10, "stop_atr": None, "trail_atr": None,
    # regime / risk
    "regime_breadth": None, "regime_long_scale": 0.5, "short_stocks": "always",
    "drawdown_brake_pct": None, "drawdown_scale": 0.5,
    # concentration / churn
    "allowed_types": None, "short_commodities": True,  # e.g. ["stock", "lev_etf"]; None = all
    "max_per_group": None, "cooldown_hours": 0, "max_entries_per_cycle": None,
    "entry_buffer_min": 0, "lev_etf_max_hold_days": None,
    # scoring
    "mom_skip_days": 0, "rsi_dampen": True, "xs_rank_weight": 0.3,
    "xs_mom_6m_share": 0.0, "max_per_sector": None, "max_per_industry": None,
    # skip stock/ETF buys smaller than this (SEK): the minimum courtage makes them a loss
    "min_trade_sek": None,
    # order of qualifying long candidates (entry still needs entry_score/core_min):
    # "score" (default) or a cross-sectional key, see _rank_key
    "rank_by": "score",
    # rotation when full: sell the weakest long (held >= rotate_min_hold_days) if a qualifying
    # candidate scores at least rotate_margin higher; None = off
    "rotate_margin": None, "rotate_min_hold_days": 10,
    # portfolio volatility targeting (None = off): gross exposure so that the estimated
    # portfolio vol ~ vol_target_pct, between vol_target_min_gross_pct and max_gross_exposure_pct
    "vol_target_pct": None, "vol_target_corr": 0.5, "vol_target_min_gross_pct": 30,
    "vol_target_trim": False, "vol_target_band": 0.25,
}


def params(cfg: dict | None) -> dict:
    s = dict(DEFAULTS)
    s.update((cfg or {}).get("strategy", {}) or {})
    return s


def _f(x) -> float:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return math.nan
    return x if math.isfinite(x) else math.nan


def _wavg(parts: list[tuple[float, float]]) -> float:
    """Weighted average of (value, weight) skipping NaNs; 0 if nothing valid."""
    num = den = 0.0
    for v, w in parts:
        if not math.isnan(v):
            num += v * w
            den += w
    return num / den if den else 0.0


def _trend(r) -> float:
    p, s20, s50, s200 = _f(r.get("price")), _f(r.get("sma20")), _f(r.get("sma50")), _f(r.get("sma200"))
    def rel(a, b, scale):
        return math.tanh((a / b - 1) / scale) if a > 0 and b > 0 else math.nan
    return float(np.clip(_wavg([
        (rel(p, s20, 0.03), 0.25), (rel(p, s50, 0.06), 0.25),
        (rel(p, s200, 0.10), 0.25), (rel(s20, s50, 0.04), 0.25),  # slope: short MA vs long MA
    ]), -1, 1))


def _long_trend(r) -> float:
    """Slow trend: distance above the 200-day average and proximity to the 52-week high
    (the two most robust trend signals in the backtest; fixed scales, not tuned)."""
    p, s200, d52 = _f(r.get("price")), _f(r.get("sma200")), _f(r.get("dist_52w_high"))
    k = 0.10
    a = math.tanh((p / s200 - 1) / k) if p > 0 and s200 > 0 else math.nan
    b = math.tanh((d52 + k) / k) if not math.isnan(d52) else math.nan
    return float(np.clip(_wavg([(a, 0.5), (b, 0.5)]), -1, 1))


def _momentum_raw(r, skip: int = 0) -> float:
    """Volatility-normalised momentum. With skip=5 the last week is excluded from the
    20/60-day returns (short-term reversal noise) and the 5-day term is dropped."""
    vol = _f(r.get("vol20"))
    if math.isnan(vol) or vol <= 0:
        vol = 0.40
    vol = max(vol, 0.05)
    m5 = _f(r.get("mom5"))
    parts = []
    terms = (("mom5", 5, 0.2), ("mom20", 20, 0.4), ("mom60", 60, 0.4))
    for col, days, w in terms:
        m = _f(r.get(col))
        if skip:
            if col == "mom5":
                continue
            if not math.isnan(m5) and not math.isnan(m) and m5 > -1:
                m = (1 + m) / (1 + m5) - 1
                days -= 5
        z = m / (vol * math.sqrt(days / 252)) if not math.isnan(m) else math.nan
        parts.append((z, w))
    raw = math.tanh(_wavg(parts) / 1.5)
    vr = _f(r.get("vol_ratio"))
    if not math.isnan(vr) and not skip:
        if vr >= 1.5 and not math.isnan(m5) and np.sign(m5) == np.sign(raw):
            raw *= 1.2  # volume confirms the move
        elif vr < 0.7:
            raw *= 0.85  # thin volume, weaker conviction
    return float(np.clip(raw, -1, 1))


def _xs_momentum(ind: pd.DataFrame, share_6m: float = 0.0) -> pd.Series:
    """Cross-sectional 12-1 momentum factor on -1..1: the return from t-252 to t-21 divided by
    the instrument's volatility (a Sharpe-like, vol-adjusted measure), ranked across the
    universe. Optionally blended with 6-1 momentum (t-120 to t-21). Instruments without
    enough history get 0 (neutral)."""
    def col(c):
        return pd.to_numeric(ind[c], errors="coerce") if c in ind else pd.Series(np.nan, index=ind.index)
    vol = col("vol60").fillna(col("vol20")).fillna(0.40).clip(lower=0.05)
    m12 = col("mom12_1") / (vol * math.sqrt(231 / 252))
    m6 = ((1 + col("mom120")) / (1 + col("mom20")) - 1) / (vol * math.sqrt(99 / 252))
    out = pd.Series(0.0, index=ind.index)
    parts = [(m12, 1 - share_6m), (m6, share_6m)]
    wsum = pd.Series(0.0, index=ind.index)
    for raw, w in parts:
        raw = raw.replace([np.inf, -np.inf], np.nan)
        if w <= 0 or raw.notna().sum() < 5:
            continue
        n = raw.notna().sum()
        rank = (raw.rank() - 1) / (n - 1) * 2 - 1  # best = +1, worst = -1
        ok = rank.notna()
        out[ok] += w * rank[ok]
        wsum[ok] += w
    return (out / wsum.where(wsum > 0)).fillna(0.0).clip(-1, 1)


def score_instruments(ind: pd.DataFrame, news: dict, cfg: dict | None = None) -> pd.DataFrame:
    """Score every ticker in `ind` on -1..1.
    Columns: score, trend, momentum, news, macro, reason (+ core = price-only score)."""
    if cfg is None:
        from bot.config import load_config
        try:
            cfg = load_config()
        except Exception:
            cfg = {}
    s = params(cfg)
    weights = {**DEFAULT_WEIGHTS, **(s.get("weights") or {})}
    news = news or {}
    signals = news.get("signals", {}) or {}
    macro = _f((news.get("macro") or {}).get("score"))
    macro = 0.0 if math.isnan(macro) else float(np.clip(macro, -1, 1))

    cols = ["score", "trend", "momentum", "news", "macro", "reason", "core"]
    if ind is None or ind.empty:
        return pd.DataFrame(columns=cols)

    skip = int(s.get("mom_skip_days") or 0)
    trend = {t: _trend(r) for t, r in ind.iterrows()}
    mom_raw = pd.Series({t: _momentum_raw(r, skip) for t, r in ind.iterrows()}, dtype=float)
    xw = float(s.get("xs_rank_weight", 0.3))
    if len(mom_raw) >= 5 and xw > 0:  # blend in cross-sectional rank (-1..1)
        rank = (mom_raw.rank(pct=True) - 0.5) * 2
        mom = ((1 - xw) * mom_raw + xw * rank).clip(-1, 1)
    else:
        mom = mom_raw

    wt, wm, wl = weights.get("trend", 0.5), weights.get("momentum", 0.5), weights.get("long_trend", 0.0)
    wx = float(weights.get("xs_mom", 0.0) or 0.0)
    xs = _xs_momentum(ind, float(s.get("xs_mom_6m_share") or 0.0)) if wx else pd.Series(0.0, index=ind.index)
    wn, wmac = weights.get("news", 0.2), weights.get("macro", 0.05)
    rows = {}
    for t, r in ind.iterrows():
        sig = signals.get(t) or {}
        ns = _f(sig.get("score")) * _f(sig.get("confidence", 1.0))
        ns = 0.0 if math.isnan(ns) else float(np.clip(ns, -1, 1))
        mc = -macro if t in INVERSE else macro
        if INSTRUMENTS.get(t, {}).get("type") == "cfd":
            mc = 0.0  # risk-on/off has no fixed sign for FX pairs and commodities (gold is a haven)
        lt = _long_trend(r) if wl else 0.0
        core = (wt * trend[t] + wm * float(mom[t]) + wl * lt + wx * float(xs[t])) / max(wt + wm + wl + wx, 1e-9)
        rsi = _f(r.get("rsi14"))
        note = ""
        if s.get("rsi_dampen", True):
            if core > 0 and rsi > 80:
                core *= 0.6
                note = f"överköpt (RSI {rsi:.0f})"
            elif core < 0 and rsi < 20:
                core *= 0.6
                note = f"översåld (RSI {rsi:.0f})"
        core = float(np.clip(core, -1, 1))
        score = float(np.clip(core + wn * ns + wmac * mc, -1, 1))  # news/macro tilt the core
        tr_disp = (wt * trend[t] + wl * lt) / (wt + wl) if wt + wl > 0 else trend[t]  # shown trend incl. slow part
        mom_disp = (wm * float(mom[t]) + wx * float(xs[t])) / (wm + wx) if wm + wx > 0 else float(mom[t])
        comp = {"trend": float(tr_disp), "momentum": float(mom_disp), "news": ns, "macro": mc}
        rows[t] = {**comp, "score": score, "core": core,
                   "reason": _reason(comp, {"trend": wt + wl, "momentum": wm + wx, "news": wn, "macro": wmac}, note)}
    return pd.DataFrame.from_dict(rows, orient="index")[cols]


_LABELS = {
    "trend": ("stark upptrend", "nedtrend"),
    "momentum": ("positivt momentum", "negativt momentum"),
    "news": ("positiva nyheter", "negativa nyheter"),
    "macro": ("stödjande makro", "svagt makro"),
}


def _reason(comp: dict, weights: dict, note: str) -> str:
    contrib = sorted(comp.items(), key=lambda kv: -abs(weights.get(kv[0], 0) * kv[1]))
    parts = [f"{_LABELS[k][0 if v > 0 else 1]} ({v:+.2f})" for k, v in contrib[:3] if abs(v) >= 0.1]
    if note:
        parts.append(note)
    if not parts:
        return "Neutral signal"
    text = ", ".join(parts)
    return text[0].upper() + text[1:]


# ---------------------------------------------------------------------- helpers

def _utc(now: datetime) -> datetime:
    return now if now.tzinfo else now.replace(tzinfo=timezone.utc)


def _hours_since(ts: str | None, now: datetime) -> float:
    if not ts:
        return math.inf
    t = datetime.fromisoformat(ts)
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return (_utc(now) - t).total_seconds() / 3600


def _pos_atr(pos: dict, atr_pct: float) -> float:
    """ATR (fraction of price) used for a position's stops: the value stored at entry,
    else the current one (positions opened before ATR stops existed)."""
    a = _f(pos.get("entry_atr_pct"))
    if math.isnan(a) or a <= 0:
        a = _f(atr_pct)
    return a if a > 0 else math.nan


def stop_level(pos: dict, s: dict, atr_pct: float = math.nan) -> tuple[float, str]:
    """Effective stop price (local currency) = the tighter of the hard stop and the trailing
    stop, plus its kind ("stop"/"trail"). ATR based when configured and ATR is known,
    otherwise fixed percentages."""
    s = {**DEFAULTS, **s}
    entry = float(pos["entry_price"])
    a = _pos_atr(pos, atr_pct)
    if s.get("stop_atr") and not math.isnan(a):
        stop_d = s["stop_atr"] * a
        trail_d = (s.get("trail_atr") or s["stop_atr"]) * a
    else:
        stop_d, trail_d = s["stop_loss_pct"] / 100, s["trailing_stop_pct"] / 100
    if pos["qty"] > 0:
        hard = entry * (1 - stop_d)
        trail = float(pos.get("peak", entry)) * (1 - trail_d)
        return (hard, "stop") if hard >= trail else (trail, "trail")
    hard = entry * (1 + stop_d)
    trail = float(pos.get("trough", entry)) * (1 + trail_d)
    return (hard, "stop") if hard <= trail else (trail, "trail")


def _exit_reason(pos: dict, price: float, score: float, held_h: float, s: dict,
                 atr_pct: float = math.nan, ticker: str = "") -> str | None:
    s = {**DEFAULTS, **s}
    entry = pos["entry_price"]
    lvl, kind = stop_level(pos, s, atr_pct)
    exit_score, min_hold = s.get("exit_score", 0.0), s.get("min_hold_hours", 0)
    long = pos["qty"] > 0
    if (long and price <= lvl) or (not long and price >= lvl):
        if kind == "stop":
            return f"Stop loss{'' if long else ' blankning'} ({price / entry - 1:+.1%})"
        ref = pos.get("peak", entry) if long else pos.get("trough", entry)
        return (f"Trailing stop{'' if long else ' blankning'} ({price / ref - 1:+.1%} "
                f"från {'topp' if long else 'botten'})")
    if held_h >= min_hold and not math.isnan(score):
        if (long and score < exit_score) or (not long and score > -exit_score):
            return f"Signalen vände (score {score:+.2f})"
    max_days = s.get("lev_etf_max_hold_days")
    if max_days and INSTRUMENTS.get(ticker, {}).get("type") == "lev_etf" and held_h >= max_days * 24:
        return f"Max innehavstid hävstångs-ETF ({held_h / 24:.0f} d)"
    return None


def market_breadth(ind: pd.DataFrame) -> float:
    """Share of stocks trading above their 200-day average (NaN if too few)."""
    if ind is None or ind.empty or "sma200" not in ind:
        return math.nan
    stocks = [t for t in ind.index if INSTRUMENTS.get(t, {}).get("type") == "stock"]
    sub = ind.loc[stocks, ["price", "sma200"]].dropna()
    sub = sub[(sub["price"] > 0) & (sub["sma200"] > 0)]
    if len(sub) < 10:
        return math.nan
    return float((sub["price"] > sub["sma200"]).mean())


def _short_ok(typ: str, mode: str | None, weak: bool) -> bool:
    """Stocks have a structural upward drift, so single-stock shorts can be limited to weak
    markets ("weak") or disabled ("never"). CFDs (FX, commodities) can always be shorted."""
    if typ != "stock":
        return True
    mode = mode or "always"
    return mode == "always" or (mode == "weak" and weak)


def _direction(ticker: str, qty_sign: int) -> int:
    """Economic direction: a long inverse ETF is short exposure."""
    return -qty_sign if ticker in INVERSE else qty_sign


def _session_ok(market: str, now: datetime, buffer_min: float) -> bool:
    """False within `buffer_min` minutes of the market's open or close."""
    if not buffer_min:
        return True
    m = MARKETS.get(market)
    if not m:
        return True
    local = _utc(now).astimezone(ZoneInfo(m["tz"]))
    o = datetime.combine(local.date(), datetime.strptime(m["open"], "%H:%M").time(), local.tzinfo)
    c = datetime.combine(local.date(), datetime.strptime(m["close"], "%H:%M").time(), local.tzinfo)
    b = timedelta(minutes=buffer_min)
    return o + b <= local <= c - b


def update_state(pf, prices, fx, now: datetime, cfg: dict) -> float:
    """Track the equity peak (drawdown brake) and expire old cooldowns. Returns equity."""
    eq = pf.equity_sek(prices, fx)
    if not getattr(pf, "peak_equity_sek", None) or eq > pf.peak_equity_sek:
        pf.peak_equity_sek = eq
    cd = float(params(cfg).get("cooldown_hours") or 0)
    pf.recent_exits = {t: ts for t, ts in (getattr(pf, "recent_exits", None) or {}).items()
                       if _hours_since(ts, now) < max(cd, 0)}
    return eq


def note_exit(pf, ticker: str, now: datetime) -> None:
    if getattr(pf, "recent_exits", None) is None:
        pf.recent_exits = {}
    pf.recent_exits[ticker] = _utc(now).isoformat(timespec="seconds")


def _asset_vol(r) -> float:
    """Annualised vol estimate of one instrument: the higher of 20- and 60-day realised vol
    (reacts fast to turbulence, remembers it for a quarter). 40 % if unknown."""
    v = [x for x in (_f(r.get("vol20")), _f(r.get("vol60"))) if x > 0]
    return max(max(v), 0.05) if v else 0.40


def target_gross_pct(vols: list[float], s: dict) -> float:
    """Gross exposure (% of equity) at which a book of `max_positions` equally sized names with
    the given vols and a constant pairwise correlation `vol_target_corr` has an expected vol
    of `vol_target_pct`:  sigma_p = G * mean(vol) * sqrt(rho + (1 - rho) / N).
    Constant correlation is a deliberately conservative stand-in for a covariance matrix
    (it does not fall in calm markets). Clipped to [vol_target_min_gross_pct, max_gross]."""
    hi = float(s["max_gross_exposure_pct"])
    target = _f(s.get("vol_target_pct"))
    if math.isnan(target) or target <= 0 or not vols:
        return hi
    rho = float(np.clip(_f(s.get("vol_target_corr")) if not math.isnan(_f(s.get("vol_target_corr"))) else 0.5, 0, 1))
    n = max(int(s.get("max_positions") or 1), 1)
    unit = float(np.mean(vols)) * math.sqrt(rho + (1 - rho) / n)
    g = target / unit if unit > 0 else hi
    lo = min(float(s.get("vol_target_min_gross_pct") or 0), hi)
    return float(np.clip(g, lo, hi))


# Diagnostics of the last run_cycle (logged by bot.run)
LAST_RISK: dict = {}


# ---------------------------------------------------------------------- trading cycle

def _rank_key(ind: pd.DataFrame, how: str) -> pd.Series:
    """Cross-sectional ordering key for long candidates (higher = better)."""
    def col(c):
        return pd.to_numeric(ind[c], errors="coerce") if c in ind else pd.Series(np.nan, index=ind.index)
    vol = col("vol60").fillna(col("vol20")).clip(lower=0.05)
    m12 = col("mom12_1") / vol
    m6 = ((1 + col("mom120")) / (1 + col("mom20")) - 1) / vol
    near = col("dist_52w_high")
    if how == "mom12_1_vol":
        k = m12
    elif how == "mom6_vol":
        k = m6
    elif how == "near_high":
        k = near
    elif how == "low_vol":
        k = -vol
    elif how == "blend":  # average rank of 12-1 momentum and closeness to the 52-week high
        k = m12.rank(pct=True).add(near.rank(pct=True), fill_value=0) / 2
    else:
        raise ValueError(f"unknown rank_by {how!r}")
    return k.replace([np.inf, -np.inf], np.nan)


def run_cycle(pf, ind: pd.DataFrame, scores: pd.DataFrame, fx: dict, open_mkts: set[str],
              cfg: dict, now: datetime) -> list[dict]:
    """Exits (stops, score flip, max hold) then entries. Returns executed trade dicts."""
    s = params(cfg)
    prices = ind["price"] if ind is not None and "price" in ind else pd.Series(dtype=float)
    atrs = ind["atr_pct"] if ind is not None and "atr_pct" in ind else pd.Series(dtype=float)
    score_s = scores["score"] if scores is not None and "score" in scores else pd.Series(dtype=float)
    core_s = scores["core"] if scores is not None and "core" in scores else score_s
    trades: list[dict] = []
    exited: set[str] = set()

    def px(t):
        v = _f(prices.get(t)) if t in prices else math.nan
        return v if v > 0 else math.nan

    def atr(t):
        v = _f(atrs.get(t)) if t in atrs else math.nan
        return v if v > 0 else math.nan

    def fx_ok(cur):
        return cur == "SEK" or (_f((fx or {}).get(cur)) > 0)

    pf.update_marks(prices)
    equity = update_state(pf, prices, fx, now, cfg)

    # ---- exits
    for t in sorted(pf.positions):
        pos = pf.positions[t]
        if pos["market"] not in open_mkts:
            continue  # stop waits until market opens
        p = px(t)
        if math.isnan(p):
            continue
        sc = _f(score_s.get(t)) if t in score_s else math.nan
        why = _exit_reason(pos, p, sc, _hours_since(pos.get("entry_time"), now), s, atr(t), t)
        if why:
            side = "SELL" if pos["qty"] > 0 else "COVER"
            trades.append(pf.trade(side, t, abs(pos["qty"]), p, fx, now, why))
            exited.add(t)
            note_exit(pf, t, now)
    for t, pos in pf.positions.items():  # visible stop for the dashboard
        pos["stop_price"] = round(stop_level(pos, s, atr(t))[0], 6)

    # ---- rotation: when full, swap the weakest long for a clearly stronger candidate
    if s.get("rotate_margin") and len(pf.positions) >= s["max_positions"] and not score_s.empty:
        held = []
        for t, pos in pf.positions.items():
            if pos["qty"] <= 0 or pos["market"] not in open_mkts or math.isnan(px(t)):
                continue
            if _hours_since(pos.get("entry_time"), now) < float(s.get("rotate_min_hold_days") or 0) * 24:
                continue
            held.append((_f(score_s.get(t)) if t in score_s else math.nan, t))
        held = [h for h in held if not math.isnan(h[0])]
        recent = getattr(pf, "recent_exits", None) or {}
        best = math.nan
        for t, sc in score_s.dropna().sort_values(ascending=False).items():
            inst = INSTRUMENTS.get(t)
            if (inst is None or t in pf.positions or t in exited or inst["market"] not in open_mkts
                    or (t in recent and s.get("cooldown_hours")) or inst["type"] == "cfd"):
                continue
            core = _f(core_s.get(t)) if t in core_s else sc
            if sc >= s["entry_score"] and core >= s["core_min"]:
                best = sc
                break
        if held and not math.isnan(best):
            w_sc, w_t = min(held)
            if best - w_sc >= float(s["rotate_margin"]):
                pos = pf.positions[w_t]
                trades.append(pf.trade("SELL", w_t, abs(pos["qty"]), px(w_t), fx, now,
                                       f"Byter mot starkare kandidat (score {w_sc:+.2f} mot {best:+.2f})"))
                exited.add(w_t)
                note_exit(pf, w_t, now)

    # ---- entries
    equity = pf.equity_sek(prices, fx)
    if equity <= 0 or score_s.empty:
        return trades
    costs = cfg["costs"]
    slip = costs["slippage_pct"] / 100
    reasons = scores["reason"] if "reason" in scores else pd.Series(dtype=str)

    # ---- portfolio volatility target -> gross exposure budget and size multiplier k
    rows = ind if ind is not None else pd.DataFrame()
    def vol_of(t):
        return _asset_vol(rows.loc[t]) if t in rows.index else 0.40
    vt_on = bool(s.get("vol_target_pct"))
    gross_pct = float(s["max_gross_exposure_pct"])
    k = 1.0
    if vt_on:
        held = list(pf.positions)
        room = max(int(s["max_positions"]) - len(held), 0)
        cand = [t for t, v in score_s.dropna().abs().sort_values(ascending=False, kind="mergesort").items()
                if t not in pf.positions and t in INSTRUMENTS and v >= min(s["entry_score"], -s["short_entry_score"])][:room]
        book = held + cand
        gross_pct = target_gross_pct([vol_of(t) for t in book], s)
        k = gross_pct / 100.0
        if s.get("vol_target_trim") and held:
            hold_pct = target_gross_pct([vol_of(t) for t in held], s)
            now_gross = pf.gross_exposure_sek(prices, fx)
            if now_gross > equity * hold_pct / 100 * (1 + float(s.get("vol_target_band") or 0)):
                f = 1 - equity * hold_pct / 100 / now_gross  # share of every position to sell
                for t in sorted(pf.positions):
                    pos = pf.positions[t]
                    p = px(t)
                    if pos["market"] not in open_mkts or math.isnan(p):
                        continue
                    q = abs(pos["qty"]) * f
                    q = round(q, 4) if INSTRUMENTS.get(t, {}).get("type") == "cfd" else int(q)
                    if q <= 0 or q >= abs(pos["qty"]):
                        continue
                    side = "SELL" if pos["qty"] > 0 else "COVER"
                    trades.append(pf.trade(side, t, q, p, fx, now,
                                           f"Volatilitetsmål: minskar exponeringen till {hold_pct:.0f} %"))
                equity = pf.equity_sek(prices, fx)
    max_gross = equity * gross_pct / 100
    # buying on margin only when the vol target allows more than 100 % gross
    cash_floor = equity * (1 - gross_pct / 100) if vt_on and gross_pct > 100 else 0.0

    breadth = market_breadth(ind)
    weak = s.get("regime_breadth") is not None and not math.isnan(breadth) and breadth < s["regime_breadth"]
    LAST_RISK.clear()
    LAST_RISK.update({"gross_target_pct": round(gross_pct, 1), "size_mult": round(k, 3),
                      "breadth": None if math.isnan(breadth) else round(breadth, 3), "weak": weak})
    peak = getattr(pf, "peak_equity_sek", None) or equity
    dd = equity / peak - 1 if peak > 0 else 0.0
    dd_scale = s["drawdown_scale"] if s.get("drawdown_brake_pct") and dd <= -s["drawdown_brake_pct"] / 100 else 1.0
    group_cnt: dict[str, int] = {}
    group_dir: dict[str, int] = {}
    for t, pos in pf.positions.items():
        for g, _ in _groups(t, s):
            group_cnt[g] = group_cnt.get(g, 0) + 1
            group_dir[g] = _direction(t, 1 if pos["qty"] > 0 else -1)
    cooldown = getattr(pf, "recent_exits", None) or {}
    n_new = 0

    cands = score_s.dropna()
    cands = cands.reindex(cands.abs().sort_values(ascending=False, kind="mergesort").index)
    rank_by = s.get("rank_by") or "score"
    if rank_by != "score" and ind is not None and not ind.empty:
        key = _rank_key(ind, rank_by).reindex(cands.index)
        longs = cands[(cands >= s["entry_score"])]
        longs = longs.reindex(key.reindex(longs.index).fillna(-np.inf)
                              .sort_values(ascending=False, kind="mergesort").index)
        cands = pd.concat([longs, cands.drop(longs.index)])
    for t, sc in cands.items():
        if len(pf.positions) >= s["max_positions"]:
            break
        if s.get("max_entries_per_cycle") and n_new >= s["max_entries_per_cycle"]:
            break
        inst = INSTRUMENTS.get(t)
        if inst is None or t in pf.positions or t in exited or inst["market"] not in open_mkts:
            continue
        if t in cooldown and s.get("cooldown_hours"):
            continue
        if s.get("allowed_types") and inst["type"] not in s["allowed_types"]:
            continue
        core = _f(core_s.get(t)) if t in core_s else sc
        if sc >= s["entry_score"] and core >= s["core_min"]:
            side = "BUY"
        elif (sc <= s["short_entry_score"] and core <= -s["core_min"] and s.get("allow_short", False)
              and inst["type"] != "lev_etf" and _short_ok(inst["type"], s.get("short_stocks"), weak)
              and (inst["market"] != "CMD" or s.get("short_commodities", True))):
            side = "SHORT"
        else:
            continue
        direction = _direction(t, 1 if side == "BUY" else -1)
        if weak and side == "BUY" and inst["type"] == "lev_etf" and direction > 0:
            continue  # no leveraged longs in a weak market
        grps = _groups(t, s)
        if any(group_cnt.get(g, 0) >= lim or group_dir.get(g, direction) != direction for g, lim in grps):
            continue
        if not _session_ok(inst["market"], now, s.get("entry_buffer_min") or 0):
            continue
        p = px(t)
        if math.isnan(p) or not fx_ok(inst["currency"]):
            continue
        rate = 1.0 if inst["currency"] == "SEK" else float(fx[inst["currency"]])
        unit = p * (1 + slip if side == "BUY" else 1 - slip) * rate
        cap_pct = s["lev_etf_size_pct"] if inst["type"] == "lev_etf" else (s.get("max_position_pct") or s["position_size_pct"])
        a = atr(t)
        if s.get("risk_per_position_pct") and s.get("stop_atr") and not math.isnan(a):
            pct = min(cap_pct, s["risk_per_position_pct"] / (s["stop_atr"] * a))
        else:
            pct = s["lev_etf_size_pct"] if inst["type"] == "lev_etf" else s["position_size_pct"]
        # vol target scales every size (k); in a weak regime longs get the smaller of k and
        # regime_long_scale, so turbulence is not penalised twice (k = 1 without vol target)
        pct *= min(k, s.get("regime_long_scale", 1.0)) if weak and direction > 0 else k
        pct *= dd_scale
        budget = equity * pct / 100
        budget = min(budget, max_gross - pf.gross_exposure_sek(prices, fx))
        if side == "BUY":
            # keep room for fees (courtage + fx fee, generous bound)
            fee_pct = (costs["foreign_courtage_pct"] + costs["fx_fee_pct"]) / 100
            budget = min(budget, (pf.cash_sek - cash_floor - costs["courtage_min_sek"]) / (1 + fee_pct))
        if budget <= 0 or budget < equity * 0.01:
            continue  # skip dust positions
        # CFDs (FX/commodities) can be traded in fractional units; stocks in whole shares
        qty = round(budget / unit, 4) if inst["type"] == "cfd" else int(budget // unit)
        if qty <= 0 or (inst["type"] != "cfd" and qty < 1):
            continue
        if inst["type"] != "cfd" and s.get("min_trade_sek") and qty * unit < s["min_trade_sek"]:
            continue  # too small: the minimum courtage would eat the edge
        reason = str(reasons.get(t, "")) if t in reasons else ""
        trades.append(pf.trade(side, t, qty, p, fx, now, reason))
        n_new += 1
        pos = pf.positions[t]
        if not math.isnan(a):
            pos["entry_atr_pct"] = round(a, 6)
        pos["stop_price"] = round(stop_level(pos, s, a)[0], 6)
        for g, _ in grps:
            group_cnt[g] = group_cnt.get(g, 0) + 1
            group_dir[g] = direction
    return trades
