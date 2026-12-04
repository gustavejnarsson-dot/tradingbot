"""Generate realistic fake bot data for testing the dashboard.

    python3 scripts/make_sample_data.py OUT_DIR [--days 21] [--seed 7] [--end ISO]

Writes state.json, trades.csv, equity.csv, snapshot.json, signals.json, news.json,
news_pending.json and price_history.json (formats per SPEC.md) plus a sample backtest.json
(format of docs/data/backtest.json) into OUT_DIR only. Refuses to write into the repo's
data/ or docs/data/ directories.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bot.universe import BENCHMARKS, INSTRUMENTS, MARKETS, is_open  # noqa: E402

BASE_PRICES = {
    "VOLV-B.ST": 285, "ERIC-B.ST": 88, "SAAB-B.ST": 245, "EVO.ST": 760, "ABB.ST": 610,
    "NDA-SE.ST": 152, "HM-B.ST": 168, "SINCH.ST": 31, "NOVO-B.CO": 340, "EQNR.OL": 255,
    "NOKIA.HE": 5.4, "RHM.DE": 1680, "ASML.AS": 840, "SAP.DE": 212, "MC.PA": 610,
    "NVDA": 182, "TSLA": 410, "PLTR": 172, "COIN": 268, "AMD": 215, "META": 640,
    "MSTR": 205, "LLY": 1010, "TQQQ": 104, "SQQQ": 15.2, "SOXL": 41, "SOXS": 4.6,
    "EURUSD=X": 1.082, "GBPUSD=X": 1.27, "USDSEK=X": 9.42, "GC=F": 2650, "SI=F": 31.2, "CL=F": 71.5,
    "HG=F": 4.3,
}
VOL = {"lev_etf": 0.95, "stock": 0.45, "fx": 0.09, "cmd": 0.30}
CLASS_PICK = ["stock", "stock", "stock", "lev_etf", "fx", "cmd"]


def klass(t: str) -> str:
    inst = INSTRUMENTS[t]
    if inst["type"] == "cfd":
        return "fx" if inst["market"] == "FX" else "cmd"
    return inst["type"]
FX0 = {"SEK": 1.0, "USD": 9.42, "EUR": 10.95, "NOK": 0.93, "DKK": 1.468}
BENCH0 = {"OMXS30": 2712.0, "S&P 500": 6815.0, "Euro Stoxx 50": 5690.0}
BENCH_MKT = {"OMXS30": "SE", "S&P 500": "US", "Euro Stoxx 50": "DE"}

LONG_REASONS = [
    "Stark trend över SMA50/200 och positiv momentum (20d {m:+.0%}); nyhetsflödet positivt.",
    "Bryter upp mot 52-veckorshögsta med hög volym; RSI {r:.0f}.",
    "Positiva analytikerhöjningar och stark rapport, momentum {m:+.0%}.",
    "Makrobilden stödjer cykliska bolag; trend och nyheter samstämmiga.",
]
SHORT_REASONS = [
    "Fallande trend under SMA50, negativ momentum ({m:+.0%}) och svaga nyheter.",
    "Vinstvarning och sänkta riktkurser; RSI {r:.0f} utan stöd.",
    "Svag sektor och negativt nyhetsflöde; blankar med hård stopp.",
]
EXIT_REASONS = {  # same wording as bot/strategy.py
    "stop": "Stop loss ({p:+.1%})",
    "trail": "Trailing stop ({p:+.1%} från topp)",
    "flip": "Signalen vände (score {s:+.2f})",
}
NEWS = [
    ("NVDA", "Nvidia beats estimates as data-center revenue surges", 0.7,
     "Nvidia slog förväntningarna; datacenterintäkterna fortsätter att växa kraftigt."),
    ("TSLA", "Tesla deliveries miss expectations in Europe", -0.5,
     "Teslas leveranser i Europa blev lägre än väntat, vilket pressar sentimentet."),
    ("SAAB-B.ST", "Saab wins major order for Gripen fighters", 0.8,
     "Saab har fått en stor order på Gripen, ett tydligt positivt besked för orderboken."),
    ("ERIC-B.ST", "Ericsson warns of weaker network demand", -0.6,
     "Ericsson varnar för svagare efterfrågan på nätutrustning under kommande kvartal."),
    ("NOVO-B.CO", "Novo Nordisk cuts outlook amid price pressure", -0.7,
     "Novo Nordisk sänker prognosen på grund av prispress i USA."),
    ("RHM.DE", "Rheinmetall raises guidance on defence spending", 0.6,
     "Rheinmetall höjer prognosen tack vare ökade försvarsbudgetar i Europa."),
    ("ASML.AS", "ASML sees strong 2027 orders from AI chipmakers", 0.5,
     "ASML räknar med starka order 2027 från tillverkare av AI-chip."),
    ("PLTR", "Palantir lands new US government contract", 0.4,
     "Palantir har fått ett nytt kontrakt med amerikanska staten."),
    ("COIN", "Bitcoin slides below key level, crypto stocks fall", -0.5,
     "Bitcoin föll under en viktig nivå och kryptorelaterade aktier sjönk."),
    ("VOLV-B.ST", "Volvo truck orders rise more than expected", 0.4,
     "Volvos lastbilsorder ökade mer än väntat, främst i Europa."),
    ("EVO.ST", "Evolution faces new regulatory scrutiny", -0.4,
     "Evolution granskas av ytterligare en tillsynsmyndighet, vilket skapar osäkerhet."),
    ("AMD", "AMD unveils new AI accelerator, shares climb", 0.5,
     "AMD presenterade en ny AI-accelerator och aktien steg."),
    ("META", "Meta increases capex guidance again", 0.1,
     "Meta höjer investeringsprognosen igen; marknaden är kluven."),
    ("HM-B.ST", "H&M sales flat in November", -0.2,
     "H&M:s försäljning var oförändrad i november, något svagare än väntat."),
    (None, "Fed signals pause as inflation cools", 0.4,
     "Fed signalerar paus i räntehöjningarna när inflationen svalnar."),
    (None, "Riksbanken lämnar räntan oförändrad", 0.1,
     "Riksbanken lämnar styrräntan oförändrad och ser ingen brådska att sänka."),
    (None, "European PMI falls to lowest in six months", -0.4,
     "Inköpschefsindex i euroområdet föll till den lägsta nivån på ett halvår."),
    (None, "Oil jumps on Middle East supply fears", -0.2,
     "Oljepriset steg på oro för utbudet från Mellanöstern."),
    (None, "US jobs report stronger than forecast", 0.3,
     "Den amerikanska arbetsmarknadsrapporten var starkare än väntat."),
    ("MSTR", "MicroStrategy buys more bitcoin", 0.2,
     "MicroStrategy har köpt mer bitcoin, vilket ökar exponeringen mot kryptopriset."),
]
PUBLISHERS = ["Reuters", "Bloomberg", "CNBC", "Yahoo Finance", "Dagens Industri", "Financial Times"]


def run_times(end: datetime, days: int) -> list[datetime]:
    start = (end - timedelta(days=days)).replace(hour=7, minute=0, second=0, microsecond=0)
    out, t = [], start
    while t <= end:
        if t.weekday() < 5 and 7 <= t.hour < 21 or (t.hour == 21 and t.minute == 0 and t.weekday() < 5):
            out.append(t)
        t += timedelta(minutes=30)
    return out


def last_run_before(now: datetime) -> datetime:
    t = now.replace(second=0, microsecond=0, minute=0 if now.minute < 30 else 30)
    while not (t.weekday() < 5 and (7 <= t.hour < 21 or (t.hour == 21 and t.minute == 0))):
        t -= timedelta(minutes=30)
    return t


def fee(cfg_costs: dict, market: str, currency: str, value_sek: float) -> float:
    """Same model as broker.Portfolio.fee_sek."""
    if market in ("FX", "CMD"):
        return abs(value_sek) * cfg_costs.get("cfd_spread_pct", 0.05) / 100
    pct = cfg_costs["nordic_courtage_pct"] if market in ("SE", "NO", "DK", "FI") else cfg_costs["foreign_courtage_pct"]
    f = max(cfg_costs["courtage_min_sek"], abs(value_sek) * pct / 100)
    if currency != "SEK":
        f += abs(value_sek) * cfg_costs["fx_fee_pct"] / 100
    return f


def _series_stats(vals: list[float], dates: list[datetime], per_year: int) -> dict:
    rets = [b / a - 1 for a, b in zip(vals, vals[1:])]
    years = max((dates[-1] - dates[0]).days / 365.25, 1e-9)
    total = vals[-1] / vals[0] - 1
    cagr = (vals[-1] / vals[0]) ** (1 / years) - 1
    m = sum(rets) / len(rets)
    sd = math.sqrt(sum((r - m) ** 2 for r in rets) / (len(rets) - 1))
    dsd = math.sqrt(sum(min(r, 0) ** 2 for r in rets) / len(rets))
    peak, mdd = vals[0], 0.0
    for v in vals:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    return {"total_return_pct": round(total * 100, 2), "cagr_pct": round(cagr * 100, 2),
            "max_drawdown_pct": round(mdd * 100, 2), "volatility_pct": round(sd * math.sqrt(per_year) * 100, 2),
            "sharpe": round(m * per_year / (sd * math.sqrt(per_year)), 2) if sd else None,
            "sortino": round(m * per_year / (dsd * math.sqrt(per_year)), 2) if dsd else None,
            "calmar": round(cagr / abs(mdd), 2) if mdd < 0 else None}


def write_backtest(out: Path, rnd: random.Random, end: datetime, cfg: dict) -> None:
    """Sample docs/data/backtest.json (same shape as bot/backtest.py writes), weekly points."""
    cap = float(cfg["starting_capital_sek"])
    d = (end - timedelta(days=3 * 365)).replace(hour=0, minute=0, second=0, microsecond=0)
    d += timedelta(days=(4 - d.weekday()) % 7)  # Fridays
    dates, curves = [], {"strategy": [cap], "OMXS30": [cap], "S&P 500": [cap]}
    mu = {"strategy": 0.20, "OMXS30": 0.08, "S&P 500": 0.13}
    sig = {"strategy": 0.32, "OMXS30": 0.18, "S&P 500": 0.17}
    dates.append(d)
    while d + timedelta(days=7) <= end:
        d += timedelta(days=7)
        dates.append(d)
        z = rnd.gauss(0, 1)
        for k, c in curves.items():
            e = 0.6 * z + 0.8 * rnd.gauss(0, 1) if k != "strategy" else 0.35 * z + 0.94 * rnd.gauss(0, 1)
            if k == "strategy" and len(dates) > 0.6 * 156:
                e -= 0.08  # out-of-sample a bit weaker than in-sample, as is typical
            c.append(c[-1] * math.exp((mu[k] - sig[k] ** 2 / 2) / 52 + sig[k] / math.sqrt(52) * e))
    split = int(len(dates) * 0.6)
    trades_full = {"round_trips": 412, "win_rate_pct": 46.8, "profit_factor": 1.38, "avg_win_sek": 1850,
                   "avg_loss_sek": -1190, "avg_hold_days": 6.4, "turnover_x_per_year": 38.2, "fees_sek": 21450,
                   "avg_gross_exposure_pct": 92.5, "avg_net_exposure_pct": 41.3, "time_in_market_pct": 96.1,
                   "avg_positions": 4.7}

    def ev(a: int, b: int, trade_scale: float) -> dict:
        res = {}
        for k, c in curves.items():
            st = _series_stats(c[a:b], dates[a:b], 52)
            if k == "strategy":
                st.update({x: (round(v * trade_scale) if isinstance(v, int) and x in ("round_trips", "fees_sek") else v)
                           for x, v in trades_full.items()})
            res[k] = st
        return res

    s = cfg["strategy"]
    params = {k: v for k, v in s.items() if k != "weights"}
    params["weights"] = s.get("weights")
    params["fill"] = "next_open"
    doc = {
        "generated": end.isoformat(timespec="seconds"),
        "period": {"start": dates[0].date().isoformat(), "end": dates[-1].date().isoformat()},
        "method": "EXEMPELDATA. Dagliga kurser, samma strategi- och mäklarkod som boten, nyheter = 0. "
                  "Parametrar valda på första 60 % (in-sample), resten är orört test.",
        "params": params,
        "stats": ev(0, len(dates), 1.0),
        "stats_in_sample": ev(0, split + 1, 0.6),
        "stats_out_of_sample": ev(split, len(dates), 0.4),
        "equity": [{"date": dt.date().isoformat(), **{k: round(c[i], 0) for k, c in curves.items()}}
                   for i, dt in enumerate(dates)],
        "in_sample_end": dates[split].date().isoformat(),
    }
    (out / "backtest.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False))


def main(out: Path, days: int, seed: int, end: datetime) -> None:
    out = out.resolve()
    for guarded in (ROOT / "data", ROOT / "docs" / "data"):
        if out == guarded.resolve() or guarded.resolve() in out.parents:
            sys.exit(f"Refusing to write sample data into {guarded.relative_to(ROOT)}/")
    out.mkdir(parents=True, exist_ok=True)
    rnd = random.Random(seed)
    cfg = json.loads((ROOT / "config.json").read_text())
    costs, start_cap = cfg["costs"], float(cfg["starting_capital_sek"])
    tickers = [t for t in BASE_PRICES if t in INSTRUMENTS]
    price = dict(BASE_PRICES)
    drift = {t: rnd.gauss(0, 0.6) for t in tickers}      # annual drift per instrument
    fx, bench = dict(FX0), dict(BENCH0)
    bench_drift = {"OMXS30": 0.10, "S&P 500": 0.18, "Euro Stoxx 50": 0.04}
    dt = 1 / (252 * 16)  # one 30-min step as a fraction of a trading year

    cash, fees_paid, borrow = start_cap, 0.0, 0.0
    pos: dict[str, dict] = {}
    trades, equity_rows = [], []
    hist: dict[str, list] = {}
    times = run_times(end, days)
    started = times[0]
    last_fee_day = started.date()

    def value_sek(t):
        p = pos[t]
        return p["qty"] * price[t] * fx[INSTRUMENTS[t]["currency"]]

    def trade(now, side, t, qty, reason, pnl=None, entry_fee=0.0):
        nonlocal cash, fees_paid
        inst = INSTRUMENTS[t]
        slip = 1 + costs["slippage_pct"] / 100 * (1 if side in ("BUY", "COVER") else -1)
        px = price[t] * slip
        val = abs(qty) * px * fx[inst["currency"]]
        f = fee(costs, inst["market"], inst["currency"], val)
        fees_paid += f
        cash += (-val if side in ("BUY", "COVER") else val) - f
        trades.append({
            "time": now.isoformat(timespec="seconds"), "side": side, "ticker": t, "name": inst["name"],
            "market": inst["market"], "qty": abs(qty), "price": round(px, 4), "currency": inst["currency"],
            "fx": fx[inst["currency"]], "value_sek": round(val, 2), "fee_sek": round(f, 2),
            "pnl_sek": "" if pnl is None else round(pnl - f - entry_fee, 2), "reason": reason,
        })
        return px, f

    for now in times:
        opened = {m for m in MARKETS if is_open(m, now)}
        # prices move only while their market is open
        for t in tickers:
            if INSTRUMENTS[t]["market"] in opened:
                s = VOL[klass(t)]
                price[t] *= math.exp((drift[t] - s * s / 2) * dt + s * math.sqrt(dt) * rnd.gauss(0, 1))
        for b in bench:
            if BENCH_MKT[b] in opened or (b == "Euro Stoxx 50" and "FR" in opened):
                bench[b] *= math.exp(bench_drift[b] * dt + 0.15 * math.sqrt(dt) * rnd.gauss(0, 1))
        for c in ("USD", "EUR", "NOK", "DKK"):
            fx[c] *= math.exp(0.06 * math.sqrt(dt) * rnd.gauss(0, 1))
        for p in pos.values():
            p["peak"], p["trough"] = max(p["peak"], price[p["t"]]), min(p["trough"], price[p["t"]])
            hist.setdefault(p["t"], []).append([now.isoformat(timespec="seconds"), round(price[p["t"]], 4)])

        # daily borrow fee on shorts
        if now.date() != last_fee_day:
            for t, p in pos.items():
                if p["qty"] < 0:
                    borrow += abs(value_sek(t)) * costs["short_borrow_fee_pct_per_year"] / 100 / 365
            cash -= sum(abs(value_sek(t)) * costs["short_borrow_fee_pct_per_year"] / 100 / 365
                        for t, p in pos.items() if p["qty"] < 0)
            last_fee_day = now.date()

        # exits
        for t in list(pos):
            p = pos[t]
            if INSTRUMENTS[t]["market"] not in opened:
                continue
            short = p["qty"] < 0
            ch = (price[t] / p["entry_price"] - 1) * (-1 if short else 1)
            from_peak = (price[t] / p["trough"] - 1) if short else (1 - price[t] / p["peak"])
            held_h = (now - p["entry_time"]).total_seconds() / 3600
            why = None
            if ch < -0.07:
                why = EXIT_REASONS["stop"].format(p=price[t] / p["entry_price"] - 1)
            # (sample uses a tighter trail than config so that the demo shows some trailing exits)
            elif from_peak > 0.05 * (0.4 if klass(t) == "fx" else 1) and (
                    (p["trough"] / p["entry_price"] < 0.96) if short else (p["peak"] / p["entry_price"] > 1.04)):
                why = EXIT_REASONS["trail"].format(p=-from_peak)
                if short:
                    why = f"Trailing stop blankning ({from_peak:+.1%} från botten)"
            elif held_h > 20 and rnd.random() < 0.012:
                why = EXIT_REASONS["flip"].format(s=rnd.uniform(-0.3, 0.1) * (-1 if short else 1))
            if why:
                px_now = price[t] * fx[INSTRUMENTS[t]["currency"]]
                pnl = (px_now - p["entry_price"] * p["entry_fx"]) * p["qty"]
                trade(now, "COVER" if short else "SELL", t, abs(p["qty"]), why, pnl, p["entry_fee"])
                del pos[t]
                hist.pop(t, None)

        # entries
        candidates = [t for t in tickers if INSTRUMENTS[t]["market"] in opened and t not in pos]
        want = rnd.choice(CLASS_PICK)
        held_classes = {klass(x) for x in pos}
        final = now in times[-5:-2]
        if final:  # make sure the final portfolio shows every asset class
            want = next((c for c in ("fx", "cmd") if c not in held_classes), want)
        pool = [t for t in candidates if klass(t) == want] or candidates
        force = final and want not in held_classes
        gross_now = sum(abs(value_sek(x)) for x in pos)
        eq_now = cash + sum(value_sek(x) for x in pos)
        if force and (len(pos) >= cfg["strategy"]["max_positions"]
                      or gross_now > eq_now * (cfg["strategy"]["max_gross_exposure_pct"] - 15) / 100):
            victims = [x for x in pos if klass(x) in ("stock", "lev_etf") and INSTRUMENTS[x]["market"] in opened]
            victim = max(victims, key=lambda x: abs(value_sek(x))) if victims else None
            if victim:
                vp = pos[victim]
                pnl = (price[victim] * fx[INSTRUMENTS[victim]["currency"]] - vp["entry_price"] * vp["entry_fx"]) * vp["qty"]
                trade(now, "COVER" if vp["qty"] < 0 else "SELL", victim, abs(vp["qty"]),
                      EXIT_REASONS["flip"].format(s=rnd.uniform(-0.2, 0.0)), pnl, vp["entry_fee"])
                del pos[victim]
                hist.pop(victim, None)
        if pool and len(pos) < cfg["strategy"]["max_positions"] and (force or rnd.random() < 0.12):
            t = rnd.choice(pool)
            inst = INSTRUMENTS[t]
            short = inst["type"] in ("stock", "cfd") and rnd.random() < 0.3
            eq = cash + sum(value_sek(x) for x in pos)
            gross = sum(abs(value_sek(x)) for x in pos)
            size_pct = cfg["strategy"]["lev_etf_size_pct" if inst["type"] == "lev_etf" else "position_size_pct"]
            size = min(eq * size_pct / 100, eq * cfg["strategy"]["max_gross_exposure_pct"] / 100 - gross)
            if size > 2000:
                units = size / (price[t] * fx[inst["currency"]])
                qty = round(units, 2) if inst["type"] == "cfd" else max(1, int(units))
                qty = -qty if short else qty
                tmpl = rnd.choice(SHORT_REASONS if short else LONG_REASONS)
                reason = tmpl.format(m=rnd.uniform(-0.2, -0.04) if short else rnd.uniform(0.04, 0.25),
                                     r=rnd.uniform(25, 45) if short else rnd.uniform(55, 72))
                px, f = trade(now, "SHORT" if short else "BUY", t, qty, reason)
                pos[t] = {"t": t, "qty": qty, "entry_price": px, "entry_fx": fx[inst["currency"]],
                          "entry_time": now, "peak": px, "trough": px, "reason": reason, "entry_fee": f}
                hist[t] = [[now.isoformat(timespec="seconds"), round(price[t], 4)]]
                # sample data should look like a bot with some edge
                drift[t] = abs(drift[t]) * (-1 if short else 1) * rnd.uniform(0.6, 1.6) + (-0.3 if short else 0.3)

        long_sek = sum(value_sek(t) for t in pos if pos[t]["qty"] > 0)
        short_sek = sum(value_sek(t) for t in pos if pos[t]["qty"] < 0)
        equity_rows.append({
            "time": now.isoformat(timespec="seconds"), "equity_sek": round(cash + long_sek + short_sek, 2),
            "cash_sek": round(cash, 2), "long_sek": round(long_sek, 2), "short_sek": round(short_sek, 2),
            "n_positions": len(pos), **{b: round(bench[b], 2) for b in BENCHMARKS},
        })

    now = times[-1]
    long_sek = sum(value_sek(t) for t in pos if pos[t]["qty"] > 0)
    short_sek = sum(value_sek(t) for t in pos if pos[t]["qty"] < 0)
    equity = cash + long_sek + short_sek

    with (out / "trades.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["time", "side", "ticker", "name", "market", "qty", "price", "currency",
                                          "fx", "value_sek", "fee_sek", "pnl_sek", "reason"])
        w.writeheader()
        w.writerows(trades)
    with (out / "equity.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(equity_rows[0]))
        w.writeheader()
        w.writerows(equity_rows)

    state = {
        "started": started.isoformat(timespec="seconds"), "starting_capital_sek": start_cap,
        "cash_sek": round(cash, 2), "last_fee_accrual": now.date().isoformat(),
        "fees_paid_sek": round(fees_paid, 2), "borrow_fees_sek": round(borrow, 2),
        "positions": {t: {"qty": p["qty"], "entry_price": round(p["entry_price"], 4), "entry_fx": p["entry_fx"],
                          "currency": INSTRUMENTS[t]["currency"], "market": INSTRUMENTS[t]["market"],
                          "entry_time": p["entry_time"].isoformat(timespec="seconds"),
                          "peak": round(p["peak"], 4), "trough": round(p["trough"], 4), "reason": p["reason"],
                          "entry_fee_sek": round(p["entry_fee"], 4), "last_price": round(price[t], 4)}
                      for t, p in pos.items()},
    }
    (out / "state.json").write_text(json.dumps(state, indent=1, ensure_ascii=False))

    snap_pos = []
    for t, p in pos.items():
        inst = INSTRUMENTS[t]
        v = value_sek(t)
        cost = p["entry_price"] * p["entry_fx"] * p["qty"]
        fee_entry = round(p["entry_fee"], 2)
        snap_pos.append({
            "ticker": t, "name": inst["name"], "market": inst["market"], "region": inst["region"],
            "side": "short" if p["qty"] < 0 else "long", "qty": p["qty"], "entry_price": round(p["entry_price"], 4),
            "last_price": round(price[t], 4), "currency": inst["currency"], "value_sek": round(v, 2),
            "pnl_sek": round(v - cost, 2), "pnl_pct": round((v - cost) / abs(cost) * 100, 3), "fee_sek": fee_entry,
            "weight_pct": round(abs(v) / equity * 100, 2), "entry_time": p["entry_time"].isoformat(timespec="seconds"),
            "reason": p["reason"],
        })
    (out / "snapshot.json").write_text(json.dumps({
        "time": now.isoformat(timespec="seconds"), "equity_sek": round(equity, 2), "cash_sek": round(cash, 2),
        "long_sek": round(long_sek, 2), "short_sek": round(short_sek, 2), "positions": snap_pos,
        "fx": {k: round(v, 4) for k, v in fx.items() if k != "SEK"},
    }, indent=1, ensure_ascii=False))

    top = []
    for t in rnd.sample(list(INSTRUMENTS), 25):
        tr, mo, ne, ma = (rnd.uniform(-1, 1) for _ in range(4))
        sc = max(-1, min(1, 0.3 * tr + 0.3 * mo + 0.3 * ne + 0.1 * ma))
        top.append({"ticker": t, "name": INSTRUMENTS[t]["name"], "market": INSTRUMENTS[t]["market"],
                    "score": round(sc, 3), "trend": round(tr, 3), "momentum": round(mo, 3), "news": round(ne, 3),
                    "macro": round(ma, 3), "reason": ("Positiv trend och momentum" if sc > 0 else
                                                      "Negativ trend och svagt nyhetsflöde")})
    top.sort(key=lambda x: -abs(x["score"]))
    (out / "signals.json").write_text(json.dumps({
        "time": now.isoformat(timespec="seconds"), "open_markets": sorted(m for m in MARKETS if is_open(m, now)),
        "top": top}, indent=1, ensure_ascii=False))

    items, signals = [], {}
    for i in range(90):
        tk, title, sc, summ = NEWS[i % len(NEWS)]
        pub = now - timedelta(hours=i * 5.3 + rnd.uniform(0, 3))
        sc = max(-1, min(1, sc + rnd.uniform(-0.15, 0.15)))
        items.append({"id": f"sample-{i}", "ticker": tk, "title": title, "publisher": rnd.choice(PUBLISHERS),
                      "link": f"https://example.com/news/{i}", "published": pub.isoformat(timespec="seconds"),
                      "score": round(sc, 2), "summary": summ})
        if tk and tk not in signals:
            signals[tk] = {"score": round(sc * 0.8, 3), "confidence": round(rnd.uniform(0.4, 0.9), 2),
                           "summary": summ, "updated": pub.isoformat(timespec="seconds")}
    (out / "news.json").write_text(json.dumps({
        "last_analysis": (now - timedelta(minutes=40)).isoformat(timespec="seconds"),
        "macro": {"score": 0.15, "summary": "Svalnande inflation i USA och en avvaktande Riksbank ger ett "
                                            "försiktigt positivt makroläge, men svag europeisk industri tynger."},
        "signals": signals, "items": items}, indent=1, ensure_ascii=False))
    (out / "price_history.json").write_text(json.dumps(
        {t: v[-200:] for t, v in hist.items() if t in pos}, ensure_ascii=False))
    (out / "news_pending.json").write_text(json.dumps({
        "last_fetch": now.isoformat(timespec="seconds"),
        "items": [{"id": f"pending-{i}", "title": "Exempelnyhet som väntar på analys", "ticker": None,
                   "published": now.isoformat(timespec="seconds")} for i in range(7)]}, ensure_ascii=False))
    write_backtest(out, rnd, now, cfg)
    print(f"Wrote {len(equity_rows)} equity rows, {len(trades)} trades, {len(pos)} positions to {out}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out_dir", type=Path)
    ap.add_argument("--days", type=int, default=21)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--end", help="ISO time of the last run (default: latest run slot before now)")
    a = ap.parse_args()
    end = datetime.fromisoformat(a.end) if a.end else datetime.now(timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    main(a.out_dir, a.days, a.seed, last_run_before(end.astimezone(timezone.utc)))
