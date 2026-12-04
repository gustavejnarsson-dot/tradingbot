"""Market data via yfinance: daily bars, latest prices, FX, benchmarks and indicators."""
from __future__ import annotations

import json
import os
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
CHUNK = 150                 # tickers per yf.download call

# --- daily-bar cache (see load_daily) ---------------------------------------------------
CACHE_FILE = "cache/daily.csv"      # under DATA_DIR; plain CSV so git stores daily deltas
CACHE_META = "cache/daily_meta.json"
CACHE_ROWS = 300            # union-calendar rows kept (>= 253 sessions for 12-1 momentum, sma200)
CACHE_FULL_REFRESH_DAYS = 30  # full re-download this often (small dividend adjustments < ADJ_TOL)
ADJ_TOL = 0.005             # overlap mismatch above this -> ticker re-downloaded (split/dividend)
CACHE_RECHECK_HOURS = 4     # minimum gap between last-month refreshes; also at most once per UTC day
CACHE_MAX_AGE_DAYS = 5      # a cache older than this is not used if the refresh fails

# --- data sanity (see fetch_latest_prices) ---------------------------------------------
STALE_MINUTES = 90          # newest bar older than this while the market is open -> stale
JUMP_LIMIT = {"stock": 0.40, "cfd": 0.40, "lev_etf": 1.00}   # |price/prev_close - 1| above -> suspect
CONFIRM_BARS = 3            # a big move counts as real if it held for this many 5-min bars
CONFIRM_TOL = 0.05          # ... and those bars agree within 5 %
MIN_COVERAGE = 0.5          # fetch_daily raises DataUnavailable below this share of tickers
# plausible SEK per unit; anything outside is a bad quote, never a rate (and never 1.0 by default)
FX_BOUNDS = {"USD": (5.0, 20.0), "EUR": (6.0, 20.0), "NOK": (0.5, 2.0), "DKK": (0.8, 2.7),
             "CHF": (8.0, 16.0)}
DKK_PER_EUR = 7.46          # ERM II peg, used only to derive DKK from EUR if DKKSEK is missing


class DataUnavailable(RuntimeError):
    """Market data provider (yfinance) unreachable or returning too little data.
    bot.run should log it and skip the cycle without trading."""


def _download(tickers: list[str], **kw) -> pd.DataFrame:
    """Batched yf.download with retries for missing tickers. Columns: MultiIndex (field, ticker).
    Large lists are split into chunks of CHUNK tickers so one rate-limited request does not
    lose the whole universe."""
    tickers = list(dict.fromkeys(tickers))
    if not tickers:
        return pd.DataFrame()
    if len(tickers) > CHUNK:
        parts = [_download(tickers[i:i + CHUNK], **kw) for i in range(0, len(tickers), CHUNK)]
        parts = [p for p in parts if not p.empty]
        if not parts:
            return pd.DataFrame()
        out = pd.concat(parts, axis=1)
        return out.loc[:, ~out.columns.duplicated()].sort_index()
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
            time.sleep(5 * (attempt + 1) ** 2)  # 5 s, 20 s: rate limits need a real pause
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, axis=1)
    return out.loc[:, ~out.columns.duplicated()].sort_index()


def _field(df: pd.DataFrame, name: str) -> pd.DataFrame:
    if df.empty or name not in df.columns.get_level_values(0):
        return pd.DataFrame()
    return df[name]


def _fields(df: pd.DataFrame, keep: list[str] | None = None) -> dict[str, pd.DataFrame]:
    """yf.download frame -> {"close","high","low","volume"} with a naive daily DatetimeIndex."""
    out = {k: _field(df, v) for k, v in FIELDS.items()}
    if keep is None:
        keep = list(out["close"].dropna(axis=1, how="all").columns)
    for k, v in out.items():
        v = v.reindex(columns=keep)
        if len(v.index):
            v.index = pd.DatetimeIndex(v.index).tz_localize(None).normalize()
            v = v.groupby(level=0).last()
        out[k] = v
    return out


def fetch_daily(tickers: list[str], period: str = "2y",
                min_coverage: float = MIN_COVERAGE) -> dict[str, pd.DataFrame]:
    """Daily bars. Raises DataUnavailable if fewer than `min_coverage` of the tickers
    returned any data (yfinance outage / rate limit) so the caller can skip the cycle.
    Default period 2y: 12-1 momentum needs > 252 sessions."""
    df = _download(tickers, period=period, interval="1d")
    out = _fields(df)
    close = out["close"]
    dropped = [t for t in tickers if t not in close.columns]
    if tickers and len(close.columns) < min_coverage * len(set(tickers)):
        raise DataUnavailable(f"daily data for only {len(close.columns)}/{len(set(tickers))} "
                              "tickers – yfinance unavailable?")
    if dropped:
        log(f"data: no daily data for {', '.join(dropped)} – dropped")
    return out


# ---------------------------------------------------------------------- daily-bar cache

def _cache_paths():
    from bot import config as _config  # read at call time (tests redirect DATA_DIR)
    return _config.DATA_DIR / CACHE_FILE, _config.DATA_DIR / CACHE_META


def _read_cache() -> tuple[dict[str, pd.DataFrame] | None, dict]:
    path, mpath = _cache_paths()
    meta = {}
    try:
        meta = json.loads(mpath.read_text()) if mpath.exists() else {}
    except Exception:
        meta = {}
    if not path.exists():
        return None, meta
    try:
        long = pd.read_csv(path, parse_dates=["date"])
        out = {k: long.pivot(index="date", columns="ticker", values=k).sort_index() for k in FIELDS}
        return out, meta
    except Exception as e:  # corrupt / partial file: rebuild
        log(f"data: daily cache unreadable ({e}) – rebuilding")
        return None, {}


def _write_cache(daily: dict[str, pd.DataFrame], before: pd.Timestamp, meta: dict) -> None:
    """Completed sessions only (date < `before`), newest CACHE_ROWS rows, long format sorted
    by date so each day's commit is a small append-and-trim diff."""
    path, mpath = _cache_paths()
    close = daily["close"]
    close = close[close.index < before].dropna(how="all").iloc[-CACHE_ROWS:]
    if close.empty:
        return
    idx = close.index
    long = pd.concat({k: daily[k].reindex(index=idx, columns=close.columns).stack(future_stack=True)
                      for k in FIELDS}, axis=1)
    long.index.names = ["date", "ticker"]
    long = long.dropna(subset=["close"]).reset_index()
    long["date"] = long["date"].dt.strftime("%Y-%m-%d")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".csv.tmp")
    long.to_csv(tmp, index=False, float_format="%.6g")
    os.replace(tmp, path)
    mpath.write_text(json.dumps(meta, indent=1))


def load_daily(tickers: list[str], now: datetime | None = None,
               min_coverage: float = MIN_COVERAGE) -> dict[str, pd.DataFrame]:
    """Daily bars like fetch_daily(period="2y"), served from a cache in data/cache/.

    Completed daily bars change once a day, so the cache is refreshed once per UTC day
    (the first cycle of the day): the last month is downloaded for all tickers (one batched request
    per CHUNK tickers) and merged onto the cached history. In between, the cached bars are
    used as they are and today's price comes from fetch_latest_prices (compute_indicators
    appends it as today's bar). A ticker is re-downloaded in full
    when it is new or its overlapping closes moved by more than ADJ_TOL (split / dividend
    adjustment); everything is re-downloaded every CACHE_FULL_REFRESH_DAYS days or when the
    cache is missing (fresh checkout without it). The cache holds completed sessions only
    (date < today UTC) and is rewritten only when that set changes, i.e. about once a day,
    so the bot commits it daily as a small diff (plain CSV sorted by date: git stores the
    appended rows as a delta, unlike a .gz). If the refresh fails, a cache younger than
    CACHE_MAX_AGE_DAYS is used and the refresh is retried next cycle; otherwise
    DataUnavailable is raised (as fetch_daily) and the cycle is skipped."""
    now = now or datetime.now(timezone.utc)
    today = pd.Timestamp(now.astimezone(timezone.utc).date())
    tickers = list(dict.fromkeys(tickers))
    cache, meta = _read_cache()
    last_full = meta.get("full_refresh")
    full_due = (cache is None or not last_full
                or (today - pd.Timestamp(last_full)).days >= CACHE_FULL_REFRESH_DAYS)
    if full_due:
        try:
            out = fetch_daily(tickers, period="2y", min_coverage=min_coverage)
        except DataUnavailable:
            if cache is None:
                raise
            out = None
            log("data: full daily refresh failed – using the cache")
    if full_due and out is not None:
        try:
            _write_cache(out, today, {"full_refresh": str(today.date()),
                                      "checked": pd.Timestamp(now).isoformat(timespec="seconds")})
        except Exception as e:
            log(f"data: could not write daily cache: {e}")
        return out

    cc = cache["close"]
    known = [t for t in tickers if t in cc.columns and cc[t].notna().any()]
    checked = pd.Timestamp(meta.get("checked") or "2000-01-01T00:00:00+00:00")
    age_h = (pd.Timestamp(now) - checked).total_seconds() / 3600
    cache_age = (today - cc.dropna(how="all").index[-1]).days if len(cc.dropna(how="all")) else 999
    fresh = age_h < CACHE_RECHECK_HOURS or checked.date() == today.date()  # once per UTC day
    if fresh and len(known) == len(tickers):
        return {k: cache[k].reindex(columns=known) for k in FIELDS}

    recent = _fields(_download(tickers, period="1mo", interval="1d"))
    rc = recent["close"]
    if tickers and len(rc.columns) < min_coverage * len(tickers):
        msg = f"daily data for only {len(rc.columns)}/{len(tickers)} tickers – yfinance unavailable?"
        if cache_age <= CACHE_MAX_AGE_DAYS and len(known) >= min_coverage * len(tickers):
            log(f"data: {msg} – using the cached daily bars ({cache_age} d old)")
            return {k: cache[k].reindex(columns=known) for k in FIELDS}
        raise DataUnavailable(msg)
    refetch = [t for t in tickers if t not in cc.columns or cc[t].dropna().empty]
    common = [t for t in rc.columns if t in cc.columns and t not in refetch]
    if common:
        a = rc[common][rc.index < today]
        b = cc[common].reindex(a.index)
        diff = (a / b - 1).abs().max()
        refetch += [t for t in common if diff.get(t, 0) > ADJ_TOL]
    full = {k: pd.DataFrame() for k in FIELDS}
    if refetch:
        log(f"data: full daily history for {len(refetch)} ticker(s): {', '.join(refetch[:10])}"
            + (" …" if len(refetch) > 10 else ""))
        full = _fields(_download(refetch, period="2y", interval="1d"))
    out = {}
    for k in FIELDS:
        base = cache[k].drop(columns=[t for t in refetch if t in cache[k].columns])
        merged = recent[k].combine_first(full[k]) if not full[k].empty else recent[k]
        merged = merged.combine_first(base)
        out[k] = merged.reindex(columns=[t for t in tickers if t in merged.columns]).sort_index()
    out = {k: v.reindex(columns=list(out["close"].dropna(axis=1, how="all").columns)) for k, v in out.items()}
    dropped = [t for t in tickers if t not in out["close"].columns]
    if dropped:
        log(f"data: no daily data for {', '.join(dropped)} – dropped")
    done = out["close"][out["close"].index < today].dropna(how="all")
    meta = {**meta, "checked": pd.Timestamp(now).isoformat(timespec="seconds")}
    try:
        if len(done) and (refetch or done.index[-1] > cc.dropna(how="all").index[-1]):
            _write_cache(out, today, {**meta, "updated": str(today.date())})
        else:
            _cache_paths()[1].write_text(json.dumps(meta, indent=1))
    except Exception as e:
        log(f"data: could not write daily cache: {e}")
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
                        check_stale: bool = True, daily_close: pd.DataFrame | None = None,
                        intraday: set[str] | None = None) -> pd.Series:
    """Latest traded price per ticker (5-min intraday, falling back to last daily close).

    For a large universe pass `daily_close` (date x ticker, e.g. from load_daily) – it is
    used for previous closes and as the price of tickers without intraday bars, so no extra
    daily download is made – and `intraday`, the tickers that need a live quote (those
    whose market is open plus held positions); the others get their last daily close.
    `intraday=None` fetches intraday bars for every ticker (small lists: FX, benchmarks).

    Sanity checks (tickers failing them are returned as NaN so they are not traded this
    cycle; bot.broker values held positions at their last known price instead):
    - stale: the ticker's market is open but the newest quote is older than STALE_MINUTES
      (also catches exchange holidays) – only when `check_stale`;
    - bad tick: more than JUMP_LIMIT away from the previous daily close without being
      confirmed by CONFIRM_BARS consecutive intraday bars.
    """
    now = now or datetime.now(timezone.utc)
    tickers = list(dict.fromkeys(tickers))
    live = tickers if intraday is None else [t for t in tickers if t in intraday]
    period = "5d" if intraday is None else "2d"
    intraday = _field(_download(live, period=period, interval="5m"), "Close")
    intraday = _utc_index(intraday) if not intraday.empty else intraday
    if daily_close is not None:
        daily = daily_close.reindex(columns=[t for t in tickers if t in daily_close.columns]).iloc[-10:]
    else:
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

    rets = close.pct_change()
    # 12-1 momentum: return from t-252 to t-21 (the latest month is skipped)
    mom12_1 = close.iloc[-22] / close.iloc[-253] - 1 if len(close) > 252 else np.nan

    return {
        "price": price, "sma20": sma(20), "sma50": sma(50), "sma200": sma(200),
        "rsi14": _last(rsi), "mom5": mom(5), "mom20": mom(20), "mom60": mom(60),
        "mom120": mom(120), "mom252": mom(252), "mom12_1": mom12_1,
        "vol20": float(rets.iloc[-20:].std() * np.sqrt(252)) if len(close) > 20 else np.nan,
        "vol60": float(rets.iloc[-60:].std() * np.sqrt(252)) if len(close) > 60 else np.nan,
        "atr_pct": atr / price if price else np.nan,
        "vol_ratio": float(vol.iloc[-1] / vol_avg) if len(vol) and vol_avg > 0 else np.nan,
        "dist_52w_high": price / hi52 - 1 if hi52 and np.isfinite(hi52) else np.nan,
    }


COLUMNS = ["price", "sma20", "sma50", "sma200", "rsi14", "mom5", "mom20", "mom60",
           "mom120", "mom252", "mom12_1", "vol20", "vol60", "atr_pct", "vol_ratio", "dist_52w_high"]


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
