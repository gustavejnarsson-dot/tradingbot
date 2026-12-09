"""12-1 momentum factor, portfolio vol target, margin, sector groups and the daily-bar cache."""
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

import bot.config
from bot import data, strategy
from bot.broker import Portfolio

NOW = datetime(2026, 12, 4, 17, 0, tzinfo=timezone.utc)  # US session open
FX = {"SEK": 1.0, "USD": 10.0, "EUR": 11.0, "NOK": 1.0, "DKK": 1.5}
US = ["AAPL", "MSFT", "AMZN", "GOOGL", "META", "NFLX", "JPM", "LLY", "UBER", "SHOP"]


def cfg(**strat):
    s = {"max_positions": 8, "position_size_pct": 20, "max_position_pct": 20, "lev_etf_size_pct": 10,
         "max_gross_exposure_pct": 150, "allow_short": True, "entry_score": 0.4,
         "short_entry_score": -0.4, "exit_score": 0.0, "stop_loss_pct": 7, "trailing_stop_pct": 10,
         "min_hold_hours": 20, "risk_per_position_pct": 3.0, "stop_atr": 4.5,
         "weights": {"trend": 0.5, "momentum": 0.0, "long_trend": 0.5, "news": 0.2, "macro": 0.05}}
    s.update(strat)
    return {"starting_capital_sek": 100000, "strategy": s,
            "costs": {"nordic_courtage_pct": 0.069, "foreign_courtage_pct": 0.15,
                      "courtage_min_sek": 1, "fx_fee_pct": 0.25, "slippage_pct": 0.05,
                      "cfd_spread_pct": 0.05, "short_borrow_fee_pct_per_year": 3.0,
                      "margin_interest_pct_per_year": 6.0}}


@pytest.fixture(autouse=True)
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setattr(bot.config, "DATA_DIR", tmp_path)
    return tmp_path


def book(tickers, vol=0.2, atr=0.01):
    df = pd.DataFrame({"price": 100.0, "atr_pct": atr, "vol20": vol, "vol60": vol}, index=tickers)
    sc = pd.DataFrame({"score": 0.8, "core": 0.8, "reason": "test"}, index=tickers)
    return df, sc


# ------------------------------------------------------------------ 12-1 momentum factor

def test_xs_momentum_is_vol_adjusted_rank_and_nan_neutral():
    t = US[:6]
    ind = pd.DataFrame({"mom12_1": [0.50, 0.30, 0.10, -0.10, 0.60, np.nan],
                        "vol60": [0.20, 0.20, 0.20, 0.20, 1.00, 0.20]}, index=t)
    xs = strategy._xs_momentum(ind)
    assert xs[t[0]] == 1.0 and xs[t[3]] == -1.0          # best / worst risk-adjusted
    assert xs[t[4]] < xs[t[1]]                           # +60 % at 100 % vol < +30 % at 20 % vol
    assert xs[t[5]] == 0.0                               # too little history -> neutral
    assert xs.between(-1, 1).all()


def test_xs_weight_moves_core_score():
    ind = pd.DataFrame({"price": 100.0, "sma20": 100.0, "sma50": 100.0, "sma200": 100.0,
                        "dist_52w_high": -0.1, "vol20": 0.2, "vol60": 0.2,
                        "mom12_1": np.linspace(-0.3, 0.6, 6)}, index=US[:6])
    off = strategy.score_instruments(ind, {}, cfg())
    on = strategy.score_instruments(ind, {}, cfg(weights={"trend": 0.5, "long_trend": 0.5, "momentum": 0.0,
                                                          "xs_mom": 0.5, "news": 0.2, "macro": 0.05}))
    assert off["core"].nunique() == 1
    assert on["core"].is_monotonic_increasing and on["core"].iloc[-1] > off["core"].iloc[-1]


# ------------------------------------------------------------------ vol target

def test_target_gross_pct_bounds_and_nan_safety():
    s = strategy.params(cfg(vol_target_pct=25, vol_target_corr=0.5, vol_target_min_gross_pct=30))
    assert strategy.target_gross_pct([0.10] * 8, s) == 150          # calm -> max gross
    assert strategy.target_gross_pct([2.0] * 8, s) == 30            # turbulent -> floor
    mid = strategy.target_gross_pct([0.30] * 8, s)
    assert mid == pytest.approx(25 / (0.30 * np.sqrt(0.5 + 0.5 / 8)) , rel=1e-6)
    assert strategy.target_gross_pct([], s) == 150
    assert strategy.target_gross_pct([0.3], strategy.params(cfg())) == 150   # off
    assert strategy._asset_vol({"vol20": np.nan, "vol60": None}) == 0.40
    assert strategy._asset_vol({"vol20": 0.3, "vol60": 0.5}) == 0.5


def test_vol_target_levers_up_in_calm_market_with_margin(tmp_data):
    c = cfg(vol_target_pct=25, max_positions=8, max_entries_per_cycle=None)
    pf = Portfolio(c)
    ind, sc = book(US[:8], vol=0.10, atr=0.01)
    strategy.run_cycle(pf, ind, sc, FX, {"US"}, c, NOW)
    eq = pf.equity_sek(ind["price"], FX)
    gross = pf.gross_exposure_sek(ind["price"], FX)
    assert 1.2 * eq < gross <= 1.5 * 100000 + 1                      # > 100 %, capped at 150 %
    assert pf.cash_sek < 0 and strategy.LAST_RISK["gross_target_pct"] == 150
    cash = pf.cash_sek
    pf.accrue_borrow_fees(ind["price"], FX, NOW)                      # margin interest on credit
    assert pf.margin_interest_sek == pytest.approx(-cash * 0.06 / 365)


def test_vol_target_cuts_size_in_turbulence_and_no_margin_without_it(tmp_data):
    ind, sc = book(US[:8], vol=0.80, atr=0.01)
    c = cfg(vol_target_pct=25)
    pf = Portfolio(c)
    strategy.run_cycle(pf, ind, sc, FX, {"US"}, c, NOW)
    g_turb = pf.gross_exposure_sek(ind["price"], FX)
    assert g_turb < 0.5 * 100000
    c0 = cfg()
    pf0 = Portfolio(c0)
    strategy.run_cycle(pf0, *book(US[:8], vol=0.10, atr=0.01), FX, {"US"}, c0, NOW)
    assert pf0.cash_sek >= 0                                         # status quo: no credit


def test_weak_regime_not_penalised_twice(tmp_data, monkeypatch):
    monkeypatch.setattr(strategy, "market_breadth", lambda ind: 0.2)
    ind, sc = book(["AAPL"], vol=0.90, atr=0.01)
    c = cfg(vol_target_pct=25, regime_breadth=0.4, regime_long_scale=0.5)
    pf = Portfolio(c)
    strategy.run_cycle(pf, ind, sc, FX, {"US"}, c, NOW)
    k = strategy.LAST_RISK["size_mult"]
    assert k < 0.5
    # size = cap 20 % * min(k, 0.5) = 20 % * k, not 20 % * k * 0.5
    assert pf.gross_exposure_sek(ind["price"], FX) == pytest.approx(100000 * 0.20 * k, abs=1001)  # whole shares of 1000 SEK


# ------------------------------------------------------------------ sector limit / broker

def test_sector_limit_optional(tmp_data, monkeypatch):
    for t in US[:4]:
        monkeypatch.setitem(strategy.INSTRUMENTS[t], "sector", "Tech")
    ind, sc = book(US[:4], vol=0.2, atr=0.02)
    c = cfg(max_per_sector=2)
    pf = Portfolio(c)
    strategy.run_cycle(pf, ind, sc, FX, {"US"}, c, NOW)
    assert len(pf.positions) == 2
    c2 = cfg()  # no sector limit configured -> all four
    pf2 = Portfolio(c2)
    strategy.run_cycle(pf2, ind, sc, FX, {"US"}, c2, NOW)
    assert len(pf2.positions) == 4


def test_fractional_cfd_remnant_can_be_closed():
    c = cfg()
    pf = Portfolio(c)
    pf.trade("BUY", "GC=F", 0.6762, 2000.0, FX, NOW)
    pf.trade("SELL", "GC=F", 0.3381, 2000.0, FX, NOW)
    assert pf.positions["GC=F"]["qty"] == 0.3381
    pf.trade("SELL", "GC=F", 0.3381, 2000.0, FX, NOW)
    assert "GC=F" not in pf.positions


# ------------------------------------------------------------------ daily cache / quotes

def _yf_frame(tickers, dates, scale=None):
    scale = scale or {}
    cols = {}
    for i, t in enumerate(tickers):
        base = (100 + i) * scale.get(t, 1.0) * (1 + (dates - pd.Timestamp("2025-01-01")).days.values / 1000)
        for f, m in (("Close", 1.0), ("High", 1.01), ("Low", 0.99), ("Volume", 1000.0)):
            cols[(f, t)] = base * m
    return pd.DataFrame(cols, index=pd.DatetimeIndex(dates))


def test_daily_cache_incremental_and_adjustment_refetch(tmp_data, monkeypatch):
    tickers = ["AAPL", "MSFT", "SAP.DE"]
    days = pd.bdate_range("2025-01-01", "2026-12-04")
    calls = []
    scale = {}

    def fake(tks, period=None, interval=None, **kw):
        calls.append((tuple(tks), period, interval))
        d = days if period == "2y" else days[-22:]
        return _yf_frame(list(tks), d, scale)

    monkeypatch.setattr(data, "_download", fake)
    out = data.load_daily(tickers, NOW)
    assert calls[-1][1] == "2y" and (tmp_data / data.CACHE_FILE).exists()
    cached = pd.read_csv(tmp_data / data.CACHE_FILE)
    assert cached["date"].max() < "2026-12-04"                  # today's partial bar not cached
    assert len(out["close"]) == len(days)

    calls.clear()
    mtime = (tmp_data / data.CACHE_FILE).stat().st_mtime_ns
    fast = data.load_daily(tickers, NOW + timedelta(hours=1))["close"]
    assert len(fast) == data.CACHE_ROWS and fast.index[-1] == pd.Timestamp("2026-12-03")
    assert calls == []                                           # fresh cache: no download at all
    later = NOW + timedelta(days=1)                               # next UTC day
    out2 = data.load_daily(tickers, later)
    assert [c[1] for c in calls] == ["1mo"]                      # incremental only
    # yesterday's (now completed) bar was appended
    assert pd.read_csv(tmp_data / data.CACHE_FILE)["date"].max() == "2026-12-04"
    mtime = (tmp_data / data.CACHE_FILE).stat().st_mtime_ns
    calls.clear()
    data.load_daily(tickers, later + timedelta(hours=5))
    assert calls == [] and (tmp_data / data.CACHE_FILE).stat().st_mtime_ns == mtime  # once a day
    np.testing.assert_allclose(out2["close"].values[-300:], out["close"].values[-300:], rtol=1e-5)
    assert len(out2["close"]) >= 300                             # enough for 12-1 momentum

    calls.clear()
    scale["MSFT"] = 0.5                                          # split: history no longer matches
    data.load_daily(tickers + ["NVDA"], later)                   # + a new ticker
    assert [c[1] for c in calls] == ["1mo", "2y"]
    assert set(calls[1][0]) == {"MSFT", "NVDA"}

    monkeypatch.setattr(data, "_download", lambda *a, **k: pd.DataFrame())
    out3 = data.load_daily(tickers, later + timedelta(days=1))    # outage: recent cache is used
    assert set(out3["close"].columns) == set(tickers)
    with pytest.raises(data.DataUnavailable):                     # ... but not a stale one
        data.load_daily(tickers, later + timedelta(days=9))


def test_latest_prices_only_live_tickers_downloaded(monkeypatch):
    calls = []
    days = pd.bdate_range("2026-11-20", "2026-12-03")
    daily_close = pd.DataFrame({"AAPL": 100.0, "SAP.DE": 200.0}, index=days)

    def fake(tks, period=None, interval=None, **kw):
        calls.append((tuple(tks), period, interval))
        idx = pd.date_range("2026-12-04 16:30", periods=6, freq="5min", tz="UTC")
        return pd.DataFrame({("Close", t): 101.0 for t in tks}, index=idx)

    monkeypatch.setattr(data, "_download", fake)
    px = data.fetch_latest_prices(["AAPL", "SAP.DE"], NOW, daily_close=daily_close, intraday={"AAPL"})
    assert calls == [(("AAPL",), "2d", "5m")]
    assert px["AAPL"] == 101.0 and px["SAP.DE"] == 200.0


def test_month_odds_percentiles_and_probabilities():
    import numpy as np
    import pandas as pd
    from bot.backtest import month_odds
    idx = pd.bdate_range("2022-01-03", periods=300)
    eq = pd.Series(100 * 1.001 ** np.arange(300), index=idx)  # steady +0.1 %/day
    bench = pd.Series(100.0, index=idx, name="OMXS30")        # flat index
    o = month_odds(eq, bench, horizon=21)
    assert o["n_windows"] == 300 - 21
    assert len(o["quantiles"]) == 22 and all(len(q) == 99 for q in o["quantiles"])
    assert o["quantiles"][0] == [0.0] * 99
    assert o["quantiles"][21][49] == pytest.approx((1.001 ** 21 - 1) * 100, abs=0.01)
    assert o["p_positive"] == 100.0 and o["p_beat_bench"] == 100.0 and o["bench_p_positive"] == 0.0
