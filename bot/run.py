"""One trading cycle. Run from repo root: python -m bot.run [--force]"""
import argparse
import csv
import json
import sys
import traceback
from datetime import datetime, timezone

from bot import data, export, news, strategy
from bot.broker import Portfolio
from bot.config import DATA_DIR, load_config, log
from bot.universe import BENCHMARKS, INSTRUMENTS, open_markets


def _write_json(name: str, obj) -> None:
    path = DATA_DIR / name
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=1, ensure_ascii=False, default=str))
    tmp.replace(path)


def _append_equity(row: dict) -> None:
    path = DATA_DIR / "equity.csv"
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(row))
        if new:
            w.writeheader()
        w.writerow(row)


def main(force: bool = False) -> int:
    DATA_DIR.mkdir(exist_ok=True)
    now = datetime.now(timezone.utc)
    cfg = load_config()
    open_mkts = open_markets(now)
    if not open_mkts and not force:
        log("No market open – skipping cycle.")
        return 0
    if force and not open_mkts:
        open_mkts = set()  # evaluate and record, but trade nothing

    tickers = list(INSTRUMENTS)
    try:
        daily = data.fetch_daily(tickers)
    except getattr(data, "DataUnavailable", ()) as e:
        log(f"Kursdata otillgänglig – hoppar över körningen ({e})")
        return 0
    latest = data.fetch_latest_prices(tickers)
    fx = data.fetch_fx()
    bench = data.fetch_benchmarks()
    ind = data.compute_indicators(daily, latest)

    news_sig = news.update_news(cfg, now)
    scores = strategy.score_instruments(ind, news_sig)

    pf = Portfolio.load(cfg)
    prices = ind["price"]
    trades = strategy.run_cycle(pf, ind, scores, fx, open_mkts, cfg, now)
    pf.accrue_borrow_fees(prices, fx, now)
    pf.save()

    snap = pf.snapshot(prices, fx, now)
    _write_json("snapshot.json", snap)
    top = scores.reindex(scores["score"].abs().sort_values(ascending=False).index).head(25)
    _write_json("signals.json", {
        "time": now.isoformat(timespec="seconds"),
        "open_markets": sorted(open_mkts),
        "top": [
            {"ticker": t, "name": INSTRUMENTS[t]["name"], "market": INSTRUMENTS[t]["market"],
             **{k: (round(float(r[k]), 3) if k != "reason" else r[k])
                for k in ("score", "trend", "momentum", "news", "macro", "reason")}}
            for t, r in top.iterrows()
        ],
    })
    _append_equity({
        "time": now.isoformat(timespec="seconds"),
        "equity_sek": round(snap["equity_sek"], 2),
        "cash_sek": round(snap["cash_sek"], 2),
        "long_sek": round(snap["long_sek"], 2),
        "short_sek": round(snap["short_sek"], 2),
        "n_positions": len(snap["positions"]),
        **{name: bench.get(name, "") for name in BENCHMARKS},
    })
    export.build(now)

    start = cfg["starting_capital_sek"]
    log(f"Cycle done: markets {sorted(open_mkts) or '-'}, {len(trades)} trades, "
        f"equity {snap['equity_sek']:,.0f} SEK ({(snap['equity_sek'] / start - 1) * 100:+.2f}%), "
        f"{len(snap['positions'])} positions")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true",
                    help="run even when all markets are closed (no trades are placed)")
    args = ap.parse_args()
    try:
        sys.exit(main(args.force))
    except Exception as e:
        log(f"ERROR {type(e).__name__}: {e}\n{traceback.format_exc()}")
        sys.exit(1)
