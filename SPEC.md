# Paper trading bot – spec & module contracts

Paper trading (fictional money, real prices) across Nordic, European and US stocks plus
US leveraged ETFs. Runs on GitHub Actions every 30 min on weekdays 07:00–21:00 UTC,
commits its state (data/) back to the repo, and publishes a static dashboard (docs/)
on GitHub Pages. Base currency SEK. Goal: high return, aggressive risk (long + short,
leveraged ETFs, few concentrated positions, hard stops).

Python 3.12 (Actions) / 3.14 locally. Deps: yfinance, pandas, anthropic, feedparser
(requirements.txt). No other deps without good reason. Run from repo root as
`python -m bot.run [--force]`.

## Shared (already written – do not change signatures)
- `bot/universe.py`: `MARKETS`, `REGIONS`, `BENCHMARKS` (name→ticker), `FX_TICKERS`,
  `INSTRUMENTS` (ticker→{ticker,name,market,type,currency,region}), `is_open()`, `open_markets()`.
- `config.json`: all tunables. Load with `bot.config.load_config()`.
- `bot/config.py`: `ROOT`, `DATA_DIR`, `DOCS_DIR`, `load_config()`, `log(msg)` (prints + appends data/bot.log).

## Module contracts

### bot/data.py  (Data agent)
- `fetch_daily(tickers: list[str], period: str = "1y") -> dict[str, pd.DataFrame]`
  keys "close","high","low","volume"; index = date, columns = tickers (local currency).
  Drop tickers with no data, log them. One batched yfinance call, retries on failure.
- `fetch_latest_prices(tickers: list[str]) -> pd.Series` latest traded price (intraday
  if the market is open, else last close), local currency. Index = ticker.
- `fetch_fx() -> dict[str, float]` currency → SEK per 1 unit; always includes "SEK": 1.0.
- `fetch_benchmarks() -> dict[str, float]` BENCHMARKS name → latest level.
- `compute_indicators(daily: dict, latest: pd.Series) -> pd.DataFrame` index = ticker,
  columns: price, sma20, sma50, sma200, rsi14, mom5, mom20, mom60 (fractions, e.g. 0.05),
  vol20 (annualized stdev, fraction), atr_pct (ATR14 / price), vol_ratio
  (today volume / 20d avg), dist_52w_high (price/52w high - 1). Latest price replaces
  today's close where available. NaN-safe.

### bot/news.py  (News agent)
- `update_news(cfg: dict, now: datetime) -> dict` returns
  `{"signals": {ticker: {"score": -1..1, "confidence": 0..1, "summary": str_sv}}, "macro": {"score": -1..1, "summary": str_sv}}`.
  Fetches headlines (yfinance `Ticker.news` + macro RSS feeds) at most every 30 min and
  queues unanalysed ones in `data/news_pending.json`. No LLM calls: analysis is done by a
  scheduled Claude Code routine (NEWS_ROUTINE.md) which runs `python -m bot.news pending`,
  writes an analysis JSON and applies it with `python -m bot.news apply <file>` (merged into
  `data/news.json`). Returns cached signals with exponential decay (`half_life_hours`). Never raises.

### bot/broker.py + bot/strategy.py  (Strategy agent)
- `broker.Portfolio.load(cfg) -> Portfolio` (reads data/state.json, creates fresh if absent)
- `Portfolio.save()`; `Portfolio.cash_sek`; `Portfolio.positions` (dict, format below)
- `Portfolio.market_value_sek(prices: pd.Series, fx: dict) -> float` signed sum
- `Portfolio.equity_sek(prices, fx) -> float` = cash + signed market value
- `Portfolio.snapshot(prices, fx, now) -> dict` (format of data/snapshot.json)
- `Portfolio.accrue_borrow_fees(prices, fx, now)` daily short borrow fee
- trades: BUY / SELL / SHORT / COVER, applied with costs from cfg["costs"] (Nordic
  markets SE/NO/DK/FI use nordic_courtage_pct; others foreign_courtage_pct + fx_fee_pct
  on non-SEK currency; slippage always against you). Appends to data/trades.csv.
  Shorts: qty negative, proceeds credited to cash.
- `strategy.score_instruments(ind: pd.DataFrame, news: dict) -> pd.DataFrame`
  index ticker, columns: score (-1..1), trend, momentum, news, macro (each -1..1), reason (sv).
- `strategy.run_cycle(pf, ind, scores, fx, open_mkts: set[str], cfg, now) -> list[dict]`
  exits (stop loss, trailing stop, score flip after min_hold_hours) then entries (best
  |score| beyond thresholds, respecting max_positions, sizes, gross exposure, open
  markets only; lev_etf only long — inverse ETFs give short exposure). Returns the
  executed trade dicts. Only trades instruments whose market is in `open_mkts`.

### bot/export.py + docs/  (Dashboard agent)
- `export.build(now) -> None` reads data/* and writes `docs/data/dashboard.json`.
- `docs/index.html` (+ css/js) static dashboard, Swedish UI, reads `data/dashboard.json`.

### bot/run.py  (integration – lead)
load cfg → open_markets (skip if none unless --force) → fetch data/fx/benchmarks →
indicators → update_news → scores → run_cycle → accrue fees → save → append equity.csv,
write snapshot.json + signals.json → export.build.

## Data files (all in data/, committed to git)

`state.json`
```json
{"started": "2026-12-04T13:00:00+00:00", "starting_capital_sek": 100000, "cash_sek": 12345.6,
 "last_fee_accrual": "2026-12-04", "fees_paid_sek": 120.5, "borrow_fees_sek": 3.2,
 "positions": {"NVDA": {"qty": 10, "entry_price": 180.2, "entry_fx": 9.4, "currency": "USD",
   "market": "US", "entry_time": "...", "peak": 185.0, "trough": 178.0, "reason": "..."}}}
```
(`peak`/`trough` in local currency since entry; qty < 0 = short.)

`trades.csv` columns: time, side, ticker, name, market, qty, price, currency, fx,
value_sek, fee_sek, pnl_sek (blank on opening trades), reason

`equity.csv` columns: time, equity_sek, cash_sek, long_sek, short_sek, n_positions,
then one column per BENCHMARKS name (index level).

`snapshot.json`
```json
{"time": "...", "equity_sek": 0, "cash_sek": 0, "long_sek": 0, "short_sek": 0,
 "positions": [{"ticker": "NVDA", "name": "Nvidia", "market": "US", "region": "USA",
   "side": "long", "qty": 10, "entry_price": 0, "last_price": 0, "currency": "USD",
   "value_sek": 0, "pnl_sek": 0, "pnl_pct": 0, "weight_pct": 0, "entry_time": "...", "reason": "..."}],
 "fx": {"USD": 9.4}}
```

`signals.json`: `{"time": "...", "open_markets": ["SE"], "top": [{"ticker","name","market","score","trend","momentum","news","macro","reason"}]}` (top 25 by |score|)

`news.json`
```json
{"last_analysis": "...", "macro": {"score": 0.1, "summary": "..."},
 "signals": {"NVDA": {"score": 0.6, "confidence": 0.8, "summary": "...", "updated": "..."}},
 "items": [{"id": "...", "ticker": "NVDA", "title": "...", "publisher": "...", "link": "...",
   "published": "...", "score": 0.5, "summary": "..."}]}
```
(`items`: newest 300, `ticker` may be null for macro items.)
