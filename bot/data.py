"""Market data via yfinance: daily bars, latest prices, FX, benchmarks and indicators."""
from __future__ import annotations

import time
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf

from bot.config import log
from bot.universe import BENCHMARKS, FX_TICKERS, INSTRUMENTS, MARKETS

FIELDS = {"close": "Close", "high": "High", "low": "Low", "volume": "Volume"}
RETRIES = 3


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


def fetch_daily(tickers: list[str], period: str = "1y") -> dict[str, pd.DataFrame]:
    df = _download(tickers, period=period, interval="1d")
    out = {k: _field(df, v) for k, v in FIELDS.items()}
    close = out["close"].dropna(axis=1, how="all")
    dropped = [t for t in tickers if t not in close.columns]
    if dropped:
        log(f"data: no daily data for {', '.join(dropped)} – dropped")
    keep = list(close.columns)
    for k, v in out.items():
        v = v.reindex(columns=keep)
        v.index = pd.DatetimeIndex(v.index).tz_localize(None).normalize()
        out[k] = v.groupby(level=0).last()
    return out


def _last_valid(df: pd.DataFrame) -> pd.Series:
    return df.ffill().iloc[-1].dropna() if not df.empty else pd.Series(dtype=float)


def fetch_latest_prices(tickers: list[str]) -> pd.Series:
    """Latest traded price per ticker (5-min intraday, falling back to last daily close)."""
    prices = _last_valid(_field(_download(tickers, period="5d", interval="5m"), "Close"))
    missing = [t for t in tickers if t not in prices.index]
    if missing:
        daily = _last_valid(_field(_download(missing, period="10d", interval="1d"), "Close"))
        prices = pd.concat([prices, daily])
        still = [t for t in missing if t not in daily.index]
        if still:
            log(f"data: no latest price for {', '.join(still)}")
    prices = prices[prices > 0]
    return prices.reindex([t for t in tickers if t in prices.index]).astype(float)


def fetch_fx() -> dict[str, float]:
    px = fetch_latest_prices(list(FX_TICKERS.values()))
    fx = {"SEK": 1.0}
    for cur, t in FX_TICKERS.items():
        if t in px.index:
            fx[cur] = float(px[t])
        else:
            log(f"data: FX rate missing for {cur} ({t})")
    return fx


def fetch_benchmarks() -> dict[str, float]:
    px = fetch_latest_prices(list(BENCHMARKS.values()))
    return {name: float(px[t]) for name, t in BENCHMARKS.items() if t in px.index}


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


def compute_indicators(daily: dict, latest: pd.Series, now: datetime | None = None) -> pd.DataFrame:
    now = now or datetime.now(ZoneInfo("UTC"))
    rows: dict[str, dict[str, float]] = {}
    for t in daily["close"].columns:
        close = daily["close"][t].dropna()
        if close.empty:
            continue
        high = daily["high"].get(t, pd.Series(dtype=float)).reindex(close.index)
        low = daily["low"].get(t, pd.Series(dtype=float)).reindex(close.index)
        volume = daily["volume"].get(t, pd.Series(dtype=float)).reindex(close.index)
        price = float(latest[t]) if t in latest.index and pd.notna(latest[t]) else float(close.iloc[-1])
        today, opened = _today_session_started(t, now)
        if close.index[-1] == today:
            close.iloc[-1] = price
        elif opened and close.index[-1] < today and not np.isclose(price, close.iloc[-1], rtol=1e-9):
            close.loc[today] = price  # today's bar not published yet
            for s in (high, low, volume):
                s.loc[today] = np.nan
        try:
            rows[t] = _ticker_indicators(close, high, low, volume, price)
        except Exception as e:  # never let one ticker break the run
            log(f"data: indicators failed for {t}: {e}")
    return pd.DataFrame.from_dict(rows, orient="index", columns=COLUMNS).astype(float)
