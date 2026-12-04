"""Generate realistic fake bot data for testing the dashboard.

    python3 scripts/make_sample_data.py OUT_DIR [--days 21] [--seed 7] [--end ISO]

Writes state.json, trades.csv, equity.csv, snapshot.json, signals.json and news.json
(formats per SPEC.md) into OUT_DIR. Refuses to write into the repo's data/ directory.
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
}
VOL = {"lev_etf": 0.95, "stock": 0.45}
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
EXIT_REASONS = {
    "stop": "Stop loss utlöst ({p:+.1%} sedan köp).",
    "trail": "Trailing stop: föll {p:.1%} från toppen.",
    "flip": "Signalen har vänt (poäng {s:+.2f}); tar hem resultatet.",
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
    if market in ("SE", "NO", "DK", "FI"):
        pct = cfg_costs["nordic_courtage_pct"]
    else:
        pct = cfg_costs["foreign_courtage_pct"] + (cfg_costs["fx_fee_pct"] if currency != "SEK" else 0)
    return max(cfg_costs["courtage_min_sek"], abs(value_sek) * pct / 100)


def main(out: Path, days: int, seed: int, end: datetime) -> None:
    out = out.resolve()
    if out == (ROOT / "data").resolve() or (ROOT / "data").resolve() in out.parents:
        sys.exit("Refusing to write sample data into data/")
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
    times = run_times(end, days)
    started = times[0]
    last_fee_day = started.date()

    def value_sek(t):
        p = pos[t]
        return p["qty"] * price[t] * fx[INSTRUMENTS[t]["currency"]]

    def trade(now, side, t, qty, reason, pnl=None):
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
            "pnl_sek": "" if pnl is None else round(pnl - f, 2), "reason": reason,
        })
        return px

    for now in times:
        opened = {m for m in MARKETS if is_open(m, now)}
        # prices move only while their market is open
        for t in tickers:
            if INSTRUMENTS[t]["market"] in opened:
                s = VOL[INSTRUMENTS[t]["type"]]
                price[t] *= math.exp((drift[t] - s * s / 2) * dt + s * math.sqrt(dt) * rnd.gauss(0, 1))
        for b in bench:
            if BENCH_MKT[b] in opened or (b == "Euro Stoxx 50" and "FR" in opened):
                bench[b] *= math.exp(bench_drift[b] * dt + 0.15 * math.sqrt(dt) * rnd.gauss(0, 1))
        for c in ("USD", "EUR", "NOK", "DKK"):
            fx[c] *= math.exp(0.06 * math.sqrt(dt) * rnd.gauss(0, 1))
        for p in pos.values():
            p["peak"], p["trough"] = max(p["peak"], price[p["t"]]), min(p["trough"], price[p["t"]])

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
                why = EXIT_REASONS["stop"].format(p=ch)
            elif from_peak > 0.10 and ch > 0:
                why = EXIT_REASONS["trail"].format(p=from_peak)
            elif held_h > 20 and rnd.random() < 0.035:
                why = EXIT_REASONS["flip"].format(s=rnd.uniform(-0.3, 0.1) * (-1 if short else 1))
            if why:
                px_now = price[t] * fx[INSTRUMENTS[t]["currency"]]
                pnl = (px_now - p["entry_price"] * p["entry_fx"]) * p["qty"]
                trade(now, "COVER" if short else "SELL", t, p["qty"], why, pnl)
                del pos[t]

        # entries
        candidates = [t for t in tickers if INSTRUMENTS[t]["market"] in opened and t not in pos]
        if candidates and len(pos) < cfg["strategy"]["max_positions"] and rnd.random() < 0.12:
            t = rnd.choice(candidates)
            inst = INSTRUMENTS[t]
            short = inst["type"] == "stock" and rnd.random() < 0.3
            eq = cash + sum(value_sek(x) for x in pos)
            gross = sum(abs(value_sek(x)) for x in pos)
            size_pct = cfg["strategy"]["lev_etf_size_pct" if inst["type"] == "lev_etf" else "position_size_pct"]
            size = min(eq * size_pct / 100, eq * cfg["strategy"]["max_gross_exposure_pct"] / 100 - gross)
            if size > 2000:
                qty = max(1, int(size / (price[t] * fx[inst["currency"]])))
                qty = -qty if short else qty
                tmpl = rnd.choice(SHORT_REASONS if short else LONG_REASONS)
                reason = tmpl.format(m=rnd.uniform(-0.2, -0.04) if short else rnd.uniform(0.04, 0.25),
                                     r=rnd.uniform(25, 45) if short else rnd.uniform(55, 72))
                px = trade(now, "SHORT" if short else "BUY", t, qty, reason)
                pos[t] = {"t": t, "qty": qty, "entry_price": px, "entry_fx": fx[inst["currency"]],
                          "entry_time": now, "peak": px, "trough": px, "reason": reason}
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
                          "peak": round(p["peak"], 4), "trough": round(p["trough"], 4), "reason": p["reason"]}
                      for t, p in pos.items()},
    }
    (out / "state.json").write_text(json.dumps(state, indent=1, ensure_ascii=False))

    snap_pos = []
    for t, p in pos.items():
        inst = INSTRUMENTS[t]
        v = value_sek(t)
        cost = p["entry_price"] * p["entry_fx"] * p["qty"]
        snap_pos.append({
            "ticker": t, "name": inst["name"], "market": inst["market"], "region": inst["region"],
            "side": "short" if p["qty"] < 0 else "long", "qty": p["qty"], "entry_price": round(p["entry_price"], 4),
            "last_price": round(price[t], 4), "currency": inst["currency"], "value_sek": round(v, 2),
            "pnl_sek": round(v - cost, 2), "pnl_pct": round((v - cost) / abs(cost) * 100, 3),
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
