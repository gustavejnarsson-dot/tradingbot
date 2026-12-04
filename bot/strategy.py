"""Signal scoring and the trading cycle (exits, then entries). Deterministic, no network."""
from __future__ import annotations

import math
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from bot.universe import INSTRUMENTS

# Inverse leveraged ETFs (short exposure); the macro view is flipped for them.
INVERSE = {t for t, i in INSTRUMENTS.items() if i["type"] == "lev_etf" and "-" in i["name"]}

DEFAULT_WEIGHTS = {"trend": 0.30, "momentum": 0.30, "news": 0.30, "macro": 0.10}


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


def _momentum_raw(r) -> float:
    vol = _f(r.get("vol20"))
    if math.isnan(vol) or vol <= 0:
        vol = 0.40
    vol = max(vol, 0.05)
    parts = []
    for col, days, w in (("mom5", 5, 0.2), ("mom20", 20, 0.4), ("mom60", 60, 0.4)):
        m = _f(r.get(col))
        z = m / (vol * math.sqrt(days / 252)) if not math.isnan(m) else math.nan
        parts.append((z, w))
    raw = math.tanh(_wavg(parts) / 1.5)
    vr, m5 = _f(r.get("vol_ratio")), _f(r.get("mom5"))
    if not math.isnan(vr):
        if vr >= 1.5 and not math.isnan(m5) and np.sign(m5) == np.sign(raw):
            raw *= 1.2  # volume confirms the move
        elif vr < 0.7:
            raw *= 0.85  # thin volume, weaker conviction
    return float(np.clip(raw, -1, 1))


def score_instruments(ind: pd.DataFrame, news: dict) -> pd.DataFrame:
    """Score every ticker in `ind` on -1..1. Columns: score, trend, momentum, news, macro, reason."""
    from bot.config import load_config
    try:
        weights = load_config()["strategy"]["weights"]
    except Exception:
        weights = DEFAULT_WEIGHTS
    news = news or {}
    signals = news.get("signals", {}) or {}
    macro = _f((news.get("macro") or {}).get("score"))
    macro = 0.0 if math.isnan(macro) else float(np.clip(macro, -1, 1))

    cols = ["score", "trend", "momentum", "news", "macro", "reason"]
    if ind is None or ind.empty:
        return pd.DataFrame(columns=cols)

    trend = {t: _trend(r) for t, r in ind.iterrows()}
    mom_raw = pd.Series({t: _momentum_raw(r) for t, r in ind.iterrows()}, dtype=float)
    if len(mom_raw) >= 5:  # blend in cross-sectional rank (-1..1)
        rank = (mom_raw.rank(pct=True) - 0.5) * 2
        mom = (0.7 * mom_raw + 0.3 * rank).clip(-1, 1)
    else:
        mom = mom_raw

    rows = {}
    for t, r in ind.iterrows():
        sig = signals.get(t) or {}
        ns = _f(sig.get("score")) * _f(sig.get("confidence", 1.0))
        ns = 0.0 if math.isnan(ns) else float(np.clip(ns, -1, 1))
        mc = -macro if t in INVERSE else macro
        if INSTRUMENTS.get(t, {}).get("type") == "cfd":
            mc = 0.0  # risk-on/off has no fixed sign for FX pairs and commodities (gold is a haven)
        comp = {"trend": trend[t], "momentum": float(mom[t]), "news": ns, "macro": mc}
        score = sum(weights.get(k, 0) * v for k, v in comp.items())
        if not sig:  # no news on this ticker: don't let the missing component drag the score to 0
            score /= max(1e-9, 1 - weights.get("news", 0))
        rsi = _f(r.get("rsi14"))
        note = ""
        if score > 0 and rsi > 80:
            score *= 0.6
            note = f"överköpt (RSI {rsi:.0f})"
        elif score < 0 and rsi < 20:
            score *= 0.6
            note = f"översåld (RSI {rsi:.0f})"
        score = float(np.clip(score, -1, 1))
        rows[t] = {**comp, "score": score, "reason": _reason(comp, weights, note)}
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


# ---------------------------------------------------------------------- trading cycle

def _hours_since(ts: str | None, now: datetime) -> float:
    if not ts:
        return math.inf
    t = datetime.fromisoformat(ts)
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    n = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    return (n - t).total_seconds() / 3600


def _exit_reason(pos: dict, price: float, score: float, held_h: float, s: dict) -> str | None:
    entry = pos["entry_price"]
    stop, trail = s["stop_loss_pct"] / 100, s["trailing_stop_pct"] / 100
    exit_score, min_hold = s.get("exit_score", 0.0), s.get("min_hold_hours", 0)
    if pos["qty"] > 0:
        if price <= entry * (1 - stop):
            return f"Stop loss ({price / entry - 1:+.1%})"
        peak = pos.get("peak", entry)
        if price <= peak * (1 - trail):
            return f"Trailing stop ({price / peak - 1:+.1%} från topp)"
        if held_h >= min_hold and not math.isnan(score) and score < exit_score:
            return f"Signalen vände (score {score:+.2f})"
    else:
        if price >= entry * (1 + stop):
            return f"Stop loss blankning ({price / entry - 1:+.1%})"
        trough = pos.get("trough", entry)
        if price >= trough * (1 + trail):
            return f"Trailing stop blankning ({price / trough - 1:+.1%} från botten)"
        if held_h >= min_hold and not math.isnan(score) and score > -exit_score:
            return f"Signalen vände (score {score:+.2f})"
    return None


def run_cycle(pf, ind: pd.DataFrame, scores: pd.DataFrame, fx: dict, open_mkts: set[str],
              cfg: dict, now: datetime) -> list[dict]:
    """Exits (stops, score flip) then entries. Returns executed trade dicts."""
    s = cfg["strategy"]
    prices = ind["price"] if ind is not None and "price" in ind else pd.Series(dtype=float)
    score_s = scores["score"] if scores is not None and "score" in scores else pd.Series(dtype=float)
    trades: list[dict] = []
    exited: set[str] = set()

    def px(t):
        v = _f(prices.get(t)) if t in prices else math.nan
        return v if v > 0 else math.nan

    def fx_ok(cur):
        return cur == "SEK" or (_f((fx or {}).get(cur)) > 0)

    pf.update_marks(prices)

    # ---- exits
    for t in sorted(pf.positions):
        pos = pf.positions[t]
        if pos["market"] not in open_mkts:
            continue  # stop waits until market opens
        p = px(t)
        if math.isnan(p):
            continue
        sc = _f(score_s.get(t)) if t in score_s else math.nan
        why = _exit_reason(pos, p, sc, _hours_since(pos.get("entry_time"), now), s)
        if why:
            side = "SELL" if pos["qty"] > 0 else "COVER"
            trades.append(pf.trade(side, t, abs(pos["qty"]), p, fx, now, why))
            exited.add(t)

    # ---- entries
    equity = pf.equity_sek(prices, fx)
    if equity <= 0 or score_s.empty:
        return trades
    costs = cfg["costs"]
    slip = costs["slippage_pct"] / 100
    max_gross = equity * s["max_gross_exposure_pct"] / 100
    reasons = scores["reason"] if "reason" in scores else pd.Series(dtype=str)

    cands = score_s.dropna()
    cands = cands.reindex(cands.abs().sort_values(ascending=False, kind="mergesort").index)
    for t, sc in cands.items():
        if len(pf.positions) >= s["max_positions"]:
            break
        inst = INSTRUMENTS.get(t)
        if inst is None or t in pf.positions or t in exited or inst["market"] not in open_mkts:
            continue
        if sc >= s["entry_score"]:
            side = "BUY"
        elif sc <= s["short_entry_score"] and s.get("allow_short", False) and inst["type"] != "lev_etf":
            side = "SHORT"
        else:
            continue
        p = px(t)
        if math.isnan(p) or not fx_ok(inst["currency"]):
            continue
        rate = 1.0 if inst["currency"] == "SEK" else float(fx[inst["currency"]])
        unit = p * (1 + slip if side == "BUY" else 1 - slip) * rate
        pct = s["lev_etf_size_pct"] if inst["type"] == "lev_etf" else s["position_size_pct"]
        budget = equity * pct / 100
        budget = min(budget, max_gross - pf.gross_exposure_sek(prices, fx))
        if side == "BUY":
            # keep room for fees (courtage + fx fee, generous bound)
            fee_pct = (costs["foreign_courtage_pct"] + costs["fx_fee_pct"]) / 100
            budget = min(budget, (pf.cash_sek - costs["courtage_min_sek"]) / (1 + fee_pct))
        if budget <= 0:
            continue
        # CFDs (FX/commodities) can be traded in fractional units; stocks in whole shares
        qty = round(budget / unit, 4) if inst["type"] == "cfd" else int(budget // unit)
        if qty <= 0 or (inst["type"] != "cfd" and qty < 1):
            continue
        reason = str(reasons.get(t, "")) if t in reasons else ""
        trades.append(pf.trade(side, t, qty, p, fx, now, reason))
    return trades
