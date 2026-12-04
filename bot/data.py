"""Market data via yfinance: daily bars, latest prices, FX, benchmarks and indicators."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf

from bot.config import log
from bot.universe import BENCHMARKS, FX_TICKERS, INSTRUMENTS, MARKETS, is_open

FIELDS = {"close": "Close", "high": "High", "low": "Low", "volume": "Volume"}
RETRIES = 3

# --- data sanity (see fetch_latest_prices) ---------------------------------------------
STALE_MINUTES = 90          # newest bar older than this while the market is open -> stale
JUMP_LIMIT = {"stock": 0.40, "cfd": 0.40, "lev_etf": 1.00}   # |price/prev_close - 1| above -> suspect
CONFIRM_BARS = 3            # a big move counts as real if it held for this many 5-min bars
CONFIRM_TOL = 0.05          # ... and those bars agree within 5 %
MIN_COVERAGE = 0.5          # fetch_daily raises DataUnavailable below this share of tickers
# plausible SEK per unit; anything outside is a bad quote, never a rate (and never 1.0 by default)
FX_BOUNDS = {"USD": (5.0, 20.0), "EUR": (6.0, 20.0), "NOK": (0.5, 2.0), "DKK": (0.8, 2.7)}
DKK_PER_EUR = 7.46          # ERM II peg, used only to derive DKK from EUR if DKKSEK is missing


class DataUnavailable(RuntimeError):
    """Market data provider (yfinance) unreachable or returning too little data.
    bot.run should log it and skip the cycle without trading."""


def _download(tickers: list[str], **kw) -> pd.DataFrame:
    """Batched yf.download with retries for missing tickers. Columns: MultiIndex (field, ticker)."""
    tickers = list(dict.fromkeys(tickers))
    if not tickers:
        return pd.DataFrame()
    frames: list[pd.DataFrame] = []
    missing = tickers
    for attempt in range(RETRIES):
        try:
            df = yf.download(missing, threads=True, auto_adjust=True, progress=False,
                             group_by="column", **kw)
        except Exception as e:  # network errors etc.
            log(f"data: yf.download failed (attempt {attempt + 1}): {e}")
            df = pd.DataFrame()
        if df is not None and not df.empty:
            if not isinstance(df.columns, pd.MultiIndex):  # old single-ticker shape
                df.columns = pd.MultiIndex.from_product([df.columns, missing])
            df = df.dropna(axis=1, how="all")
            frames.append(df)
        got = {t for f in frames for t in f.columns.get_level_values(1)}
        missing = [t for t in tickers if t not in got]
        if not missing:
            break
        if attempt < RETRIES - 1:
            time.sleep(2 ** attempt * 2)
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, axis=1)
    return out.loc[:, ~out.columns.duplicated()].sort_index()


def _field(df: pd.DataFrame, name: str) -> pd.DataFrame:
    if df.empty or name not in df.columns.get_level_values(0):
        return pd.DataFrame()
    return df[name]


def fetch_daily(tickers: list[str], period: str = "1y",
                min_coverage: float = MIN_COVERAGE) -> dict[str, pd.DataFrame]:
    """Daily bars. Raises DataUnavailable if fewer than `min_coverage` of the tickers
    returned any data (yfinance outage / rate limit) so the caller can skip the cycle."""
    df = _download(tickers, period=period, interval="1d")
    out = {k: _field(df, v) for k, v in FIELDS.items()}
    close = out["close"].dropna(axis=1, how="all")
    dropped = [t for t in tickers if t not in close.columns]
    if tickers and len(close.columns) < min_coverage * len(set(tickers)):
        raise DataUnavailable(f"daily data for only {len(close.columns)}/{len(set(tickers))} "
                              "tickers – yfinance unavailable?")
    if dropped:
        log(f"data: no daily data for {', '.join(dropped)} – dropped")
    keep = list(close.columns)
    for k, v in out.items():
        v = v.reindex(columns=keep)
        v.index = pd.DatetimeIndex(v.index).tz_localize(None).normalize()
        out[k] = v.groupby(level=0).last()
    return out


def _utc_index(df: pd.DataFrame) -> pd.DataFrame:
    idx = pd.DatetimeIndex(df.index)
    df = df.copy()
    df.index = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")
    return df


def _local_date(ticker: str, now: datetime):
    m = MARKETS.get(INSTRUMENTS.get(ticker, {}).get("market", ""), {})
    return now.astimezone(ZoneInfo(m.get("tz", "UTC"))).date()


def _market_open(ticker: str, now: datetime) -> bool:
    mkt = INSTRUMENTS.get(ticker, {}).get("market")
    return bool(mkt) and is_open(mkt, now)


def _check_price(t: str, bars: pd.Series, prev_close: float, now: datetime,
                 check_stale: bool, fresh_ts: pd.Timestamp | None) -> str | None:
    """Return a reason string if the latest price of `t` must not be used this cycle."""
    if check_stale and _market_open(t, now):
        if fresh_ts is None or now - fresh_ts.to_pydatetime() > timedelta(minutes=STALE_MINUTES):
            when = "no quote" if fresh_ts is None else f"last quote {fresh_ts:%Y-%m-%d %H:%M} UTC"
            return f"stale ({when}, market open)"
    if not (np.isfinite(prev_close) and prev_close > 0) or bars.empty:
        return None
    kind = INSTRUMENTS.get(t, {}).get("type", "stock")
    limit = JUMP_LIMIT.get(kind, JUMP_LIMIT["stock"])
    price = float(bars.iloc[-1])
    move = price / prev_close - 1
    if abs(move) <= limit:
        return None
    # confirmation: the move held for CONFIRM_BARS consecutive bars that agree with each other
    tail = bars.iloc[-CONFIRM_BARS:]
    held = (len(tail) >= CONFIRM_BARS
            and ((tail / prev_close - 1).abs() > limit).all()
            and np.sign(tail / prev_close - 1).nunique() == 1
            and (tail.max() / tail.min() - 1) <= CONFIRM_TOL)
    if held:
        log(f"data: {t} moved {move:+.0%} vs previous close – confirmed by {CONFIRM_BARS} bars, accepted")
        return None
    return f"suspect tick {price:.4g} ({move:+.0%} vs previous close {prev_close:.4g})"


def fetch_latest_prices(tickers: list[str], now: datetime | None = None,
                        check_stale: bool = True) -> pd.Series:
    """Latest traded price per ticker (5-min intraday, falling back to last daily close).

    Sanity checks (tickers failing them are returned as NaN so they are not traded this
    cycle; bot.broker values held positions at their last known price instead):
    - stale: the ticker's market is open but the newest quote is older than STALE_MINUTES
      (also catches exchange holidays) – only when `check_stale`;
    - bad tick: more than JUMP_LIMIT away from the previous daily close without being
      confirmed by CONFIRM_BARS consecutive intraday bars.
    """
    now = now or datetime.now(timezone.utc)
    tickers = list(dict.fromkeys(tickers))
    intraday = _field(_download(tickers, period="5d", interval="5m"), "Close")
    intraday = _utc_index(intraday) if not intraday.empty else intraday
    daily = _field(_download(tickers, period="10d", interval="1d"), "Close")
    if not daily.empty:
        daily = daily.copy()
        daily.index = pd.DatetimeIndex(daily.index).tz_localize(None).normalize()

    prices: dict[str, float] = {}
    bad: dict[str, str] = {}
    for t in tickers:
        empty = pd.Series(dtype=float, index=pd.DatetimeIndex([]))
        bars = intraday[t].dropna() if t in intraday.columns else empty.tz_localize("UTC")
        bars = bars[bars > 0]
        dbars = daily[t].dropna() if t in daily.columns else empty
        dbars = dbars[dbars > 0]
        today = pd.Timestamp(_local_date(t, now))
        prev = dbars[dbars.index < today]
        prev_close = float(prev.iloc[-1]) if len(prev) else np.nan
        if len(bars):
            fresh_ts = bars.index[-1]
            # only bars from today's session (local market date) can confirm a jump
            tz = ZoneInfo(MARKETS.get(INSTRUMENTS.get(t, {}).get("market", ""), {}).get("tz", "UTC"))
            session = bars[bars.index.tz_convert(tz).date == today.date()]
            series = session if len(session) else bars.iloc[-1:]
        elif len(dbars):
            # daily bar only: it is "fresh" only if it is today's bar
            fresh_ts = pd.Timestamp(now) if dbars.index[-1] >= today else None
            series = dbars.iloc[-1:]
            if dbars.index[-1] < today:
                prev_close = float(dbars.iloc[-2]) if len(dbars) > 1 else np.nan
        else:
            if check_stale and _market_open(t, now):
                bad[t] = "no quote"
            continue
        price = float(series.iloc[-1])
        why = _check_price(t, series, prev_close, now, check_stale, fresh_ts)
        if why:
            bad[t] = why
            prices[t] = np.nan
        else:
            prices[t] = price
    still = [t for t in tickers if t not in prices and t not in bad]
    if still:
        log(f"data: no latest price for {', '.join(still)}")
    if bad:
        log("data: excluded this cycle – " + "; ".join(f"{t}: {w}" for t, w in sorted(bad.items())))
        for t in bad:
            prices.setdefault(t, np.nan)
    out = pd.Series(prices, dtype=float)
    return out.reindex([t for t in tickers if t in out.index])


def _fx_ok(cur: str, rate) -> bool:
    lo, hi = FX_BOUNDS.get(cur, (1e-4, 1e4))
    return rate is not None and np.isfinite(rate) and lo <= rate <= hi


def fetch_fx(now: datetime | None = None) -> dict[str, float]:
    """SEK per 1 unit of each currency. A currency whose rate cannot be fetched (or is
    implausible) is left OUT – never defaulted to 1.0; the broker then falls back to the
    position's entry FX and refuses new trades in that currency."""
    px = fetch_latest_prices(list(FX_TICKERS.values()), now=now, check_stale=False)
    fx = {"SEK": 1.0}
    for cur, t in FX_TICKERS.items():
        rate = float(px[t]) if t in px.index and pd.notna(px[t]) else None
        if _fx_ok(cur, rate):
            fx[cur] = rate
    if "DKK" not in fx and "EUR" in fx:  # DKK is pegged to EUR
        fx["DKK"] = fx["EUR"] / DKK_PER_EUR
        log("data: DKK rate derived from EUR peg")
    missing = [c for c in FX_TICKERS if c not in fx]
    if missing:
        inv = {c: f"SEK{c}=X" for c in missing}
        ipx = fetch_latest_prices(list(inv.values()), now=now, check_stale=False)
        for c, t in inv.items():
            if t in ipx.index and pd.notna(ipx[t]) and ipx[t] > 0 and _fx_ok(c, 1 / float(ipx[t])):
                fx[c] = 1 / float(ipx[t])
                log(f"data: {c} rate taken from inverse quote {t}")
    for c in FX_TICKERS:
        if c not in fx:
            log(f"data: FX rate missing for {c} ({FX_TICKERS[c]}) – no new trades in {c} this cycle")
    return fx


def fetch_benchmarks() -> dict[str, float]:
    px = fetch_latest_prices(list(BENCHMARKS.values()), check_stale=False)
    return {name: float(px[t]) for name, t in BENCHMARKS.items() if t in px.index and pd.notna(px[t])}


def _today_session_started(ticker: str, now: datetime) -> tuple[pd.Timestamp, bool]:
    """Local trading date for the ticker's market and whether today's session has opened."""
    m = MARKETS.get(INSTRUMENTS.get(ticker, {}).get("market", ""), {})
    local = now.astimezone(ZoneInfo(m.get("tz", "UTC")))
    opened = local.weekday() < 5 and local.strftime("%H:%M") >= m.get("open", "00:00")
    return pd.Timestamp(local.date()), opened


def _wilder(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def _last(s: pd.Series) -> float:
    s = s.dropna()
    return float(s.iloc[-1]) if len(s) else np.nan


def _ticker_indicators(close: pd.Series, high: pd.Series, low: pd.Series,
                       volume: pd.Series, price: float) -> dict[str, float]:
    def mom(n: int) -> float:
        return price / close.iloc[-1 - n] - 1 if len(close) > n else np.nan

    def sma(n: int) -> float:
        return float(close.iloc[-n:].mean()) if len(close) >= n else np.nan

    delta = close.diff()
    gain, loss = _wilder(delta.clip(lower=0), 14), _wilder(-delta.clip(upper=0), 14)
    rsi = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    rsi = rsi.where(loss != 0, 100.0).where(gain.notna())

    prev = close.shift()
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1, skipna=False)
    atr = _last(_wilder(tr.dropna(), 14))

    vol = volume.dropna()
    vol_avg = vol.iloc[-21:-1].mean() if len(vol) > 1 else np.nan
    hi52 = np.nanmax([high.iloc[-252:].max(), close.iloc[-252:].max()])

    return {
        "price": price, "sma20": sma(20), "sma50": sma(50), "sma200": sma(200),
        "rsi14": _last(rsi), "mom5": mom(5), "mom20": mom(20), "mom60": mom(60),
        "vol20": float(close.pct_change().iloc[-20:].std() * np.sqrt(252)) if len(close) > 20 else np.nan,
        "atr_pct": atr / price if price else np.nan,
        "vol_ratio": float(vol.iloc[-1] / vol_avg) if len(vol) and vol_avg > 0 else np.nan,
        "dist_52w_high": price / hi52 - 1 if hi52 and np.isfinite(hi52) else np.nan,
    }


COLUMNS = ["price", "sma20", "sma50", "sma200", "rsi14", "mom5", "mom20", "mom60",
           "vol20", "atr_pct", "vol_ratio", "dist_52w_high"]


def _session_fraction(ticker: str, now: datetime) -> float:
    """Share of today's regular session that has elapsed (0..1) for the ticker's market."""
    m = MARKETS.get(INSTRUMENTS.get(ticker, {}).get("market", ""), {})
    if not m:
        return 1.0
    local = now.astimezone(ZoneInfo(m["tz"]))
    o = datetime.combine(local.date(), datetime.strptime(m["open"], "%H:%M").time(), local.tzinfo)
    c = datetime.combine(local.date(), datetime.strptime(m["close"], "%H:%M").time(), local.tzinfo)
    return float(np.clip((local - o) / (c - o), 0.0, 1.0)) if c > o else 1.0


def compute_indicators(daily: dict, latest: pd.Series, now: datetime | None = None) -> pd.DataFrame:
    """Indicators per ticker (see SPEC). A ticker present in `latest` with a NaN price
    (stale / bad tick, see fetch_latest_prices) gets price = NaN, so the strategy does not
    trade it this cycle; the other indicators are still computed from the daily bars.
    vol_ratio is NaN (neutral) for FX/commodity CFDs, whose yfinance volume is meaningless,
    and today's partial volume is pro-rated by the elapsed share of the session."""
    now = now or datetime.now(ZoneInfo("UTC"))
    rows: dict[str, dict[str, float]] = {}
    for t in daily["close"].columns:
        close = daily["close"][t].dropna()
        if close.empty:
            continue
        high = daily["high"].get(t, pd.Series(dtype=float)).reindex(close.index)
        low = daily["low"].get(t, pd.Series(dtype=float)).reindex(close.index)
        volume = daily["volume"].get(t, pd.Series(dtype=float)).reindex(close.index)
        excluded = t in latest.index and pd.isna(latest[t])
        price = float(latest[t]) if t in latest.index and pd.notna(latest[t]) else float(close.iloc[-1])
        today, opened = _today_session_started(t, now)
        if excluded:
            pass  # keep the published daily bars as they are
        elif close.index[-1] == today:
            close.iloc[-1] = price
        elif opened and close.index[-1] < today and not np.isclose(price, close.iloc[-1], rtol=1e-9):
            close.loc[today] = price  # today's bar not published yet
            for s in (high, low, volume):
                s.loc[today] = np.nan
        try:
            r = _ticker_indicators(close, high, low, volume, price)
        except Exception as e:  # never let one ticker break the run
            log(f"data: indicators failed for {t}: {e}")
            continue
        if INSTRUMENTS.get(t, {}).get("type") == "cfd":
            r["vol_ratio"] = np.nan
        else:
            vol = volume.dropna()
            if len(vol) and vol.index[-1] == today and _market_open(t, now):
                frac = _session_fraction(t, now)
                if frac < 0.1 or vol.iloc[-1] <= 0:
                    r["vol_ratio"] = np.nan  # too early in the session to say
                elif np.isfinite(r["vol_ratio"]):
                    r["vol_ratio"] = r["vol_ratio"] / frac
            elif len(vol) and vol.iloc[-1] <= 0:
                r["vol_ratio"] = np.nan
        if excluded:
            r["price"] = np.nan
        rows[t] = r
    return pd.DataFrame.from_dict(rows, orient="index", columns=COLUMNS).astype(float)
