"""Tests for the risk/sizing/concentration rules in strategy.run_cycle and the backtester."""
import json
import math
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

import bot.config
from bot import backtest, strategy
from bot.broker import Portfolio

NOW = datetime(2026, 12, 4, 17, 0, tzinfo=timezone.utc)  # US session open (12:00 NY)
FX = {"SEK": 1.0, "USD": 10.0, "EUR": 11.0, "NOK": 1.0, "DKK": 1.5}


def cfg(**strat):
    s = {"max_positions": 8, "position_size_pct": 20, "lev_etf_size_pct": 10,
         "max_gross_exposure_pct": 150, "allow_short": True, "entry_score": 0.4,
         "short_entry_score": -0.4, "exit_score": 0.0, "stop_loss_pct": 7,
         "trailing_stop_pct": 10, "min_hold_hours": 20,
         "weights": {"trend": 0.5, "momentum": 0.0, "long_trend": 0.5, "news": 0.2, "macro": 0.05}}
    s.update(strat)
    return {"starting_capital_sek": 100000, "strategy": s,
            "costs": {"nordic_courtage_pct": 0.069, "foreign_courtage_pct": 0.15,
                      "courtage_min_sek": 1, "fx_fee_pct": 0.25, "slippage_pct": 0.05,
                      "cfd_spread_pct": 0.05, "short_borrow_fee_pct_per_year": 3.0}}


@pytest.fixture(autouse=True)
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setattr(bot.config, "DATA_DIR", tmp_path)
    return tmp_path


def ind(prices: dict, atr: float | dict = 0.02, **cols) -> pd.DataFrame:
    df = pd.DataFrame({"price": pd.Series(prices, dtype=float)})
    df["atr_pct"] = pd.Series(atr, dtype=float) if isinstance(atr, dict) else atr
    for k, v in cols.items():
        df[k] = v
    return df


def scores(sc: dict, core: dict | None = None) -> pd.DataFrame:
    d = {"score": pd.Series(sc, dtype=float), "reason": pd.Series({t: "test" for t in sc})}
    if core is not None:
        d["core"] = pd.Series(core, dtype=float)
    return pd.DataFrame(d)


# ------------------------------------------------------------------ sizing / stops

def test_risk_based_sizing_scales_with_atr():
    c = cfg(risk_per_position_pct=3, stop_atr=4.5, max_position_pct=20)
    pf = Portfolio(c)
    tr = strategy.run_cycle(pf, ind({"AAPL": 10.0, "MSTR": 10.0}, atr={"AAPL": 0.02, "MSTR": 0.06}),
                            scores({"AAPL": 0.9, "MSTR": 0.8}), FX, {"US"}, c, NOW)
    v = {t["ticker"]: t["value_sek"] for t in tr}
    assert v["AAPL"] == pytest.approx(100000 * 0.20, rel=0.02)          # 3/(4.5*2) = 33 % -> capped at 20 %
    assert v["MSTR"] == pytest.approx(100000 * 0.03 / (4.5 * 0.06), rel=0.02)  # ~11 %
    assert pf.positions["MSTR"]["entry_atr_pct"] == 0.06
    assert pf.positions["MSTR"]["stop_price"] == pytest.approx(10.005 * (1 - 0.27), rel=1e-3)


def test_atr_stop_and_trailing_and_legacy_fallback():
    s = cfg(stop_atr=4, trail_atr=5)["strategy"]
    pos = {"qty": 10, "entry_price": 100.0, "peak": 100.0, "entry_atr_pct": 0.02}
    assert strategy.stop_level(pos, s) == (pytest.approx(92.0), "stop")
    pos["peak"] = 120.0
    assert strategy.stop_level(pos, s) == (pytest.approx(120 * 0.90), "trail")
    short = {"qty": -10, "entry_price": 100.0, "trough": 100.0, "entry_atr_pct": 0.02}
    assert strategy.stop_level(short, s) == (pytest.approx(108.0), "stop")
    short["trough"] = 80.0
    assert strategy.stop_level(short, s) == (pytest.approx(88.0), "trail")
    # old position without stored ATR: current ATR, else fixed %
    old = {"qty": 10, "entry_price": 100.0, "peak": 100.0}
    assert strategy.stop_level(old, s, 0.01)[0] == pytest.approx(96.0)
    assert strategy.stop_level(old, s)[0] == pytest.approx(93.0)  # stop_loss_pct 7


def test_live_state_json_still_loads_and_trades(tmp_data):
    """An existing state.json without the new fields works unchanged."""
    # frozen copy of an old-format state.json (no peak_equity_sek / recent_exits / margin
    # fields) – never read the live data/ directory from tests
    state = {"started": "2026-12-04T13:44:12+00:00", "starting_capital_sek": 100000,
             "cash_sek": 50000, "last_fee_accrual": "2026-12-04", "fees_paid_sek": 12.0,
             "borrow_fees_sek": 0.0, "positions": {
                 "TELIA.ST": {"qty": 100, "entry_price": 50.0, "entry_fx": 1.0, "currency": "SEK",
                              "market": "SE", "entry_time": "2026-12-04T13:44:01+00:00",
                              "peak": 50.0, "trough": 50.0, "reason": ""},
                 "NVDA": {"qty": 10, "entry_price": 180.0, "entry_fx": 9.4, "currency": "USD",
                          "market": "US", "entry_time": "2026-12-04T14:00:00+00:00",
                          "peak": 181.0, "trough": 179.0, "reason": "x"}}}
    (tmp_data / "state.json").write_text(json.dumps(state))
    c = cfg(stop_atr=4.5, risk_per_position_pct=3)
    pf = Portfolio.load(c)
    assert pf.peak_equity_sek is None and pf.recent_exits == {}
    prices = {t: p["entry_price"] for t, p in pf.positions.items()}
    strategy.run_cycle(pf, ind(prices), scores({t: 0.5 for t in prices}), FX, set(), c, NOW)
    assert all("stop_price" in p for p in pf.positions.values())
    pf.save()
    again = Portfolio.load(c)
    assert again.peak_equity_sek > 0 and set(again.positions) == set(prices)


# ------------------------------------------------------------------ entry filters

def test_core_must_agree_news_can_only_tilt():
    c = cfg(core_min=0.3)
    pf = Portfolio(c)
    sc = scores({"AAPL": 0.5, "MSFT": 0.5}, core={"AAPL": 0.2, "MSFT": 0.45})
    tr = strategy.run_cycle(pf, ind({"AAPL": 100.0, "MSFT": 100.0}), sc, FX, {"US"}, c, NOW)
    assert [t["ticker"] for t in tr] == ["MSFT"]


def test_score_is_core_plus_news_tilt():
    i = pd.DataFrame({"price": [110.0], "sma20": [105.0], "sma50": [100.0], "sma200": [90.0],
                      "dist_52w_high": [-0.02], "mom5": [0.01], "mom20": [0.05], "mom60": [0.1],
                      "vol20": [0.3]}, index=["AAPL"])
    c = cfg()
    base = strategy.score_instruments(i, {}, c)
    news = {"signals": {"AAPL": {"score": -1.0, "confidence": 1.0}}, "macro": {"score": 0.0}}
    tilted = strategy.score_instruments(i, news, c)
    assert base.loc["AAPL", "score"] == pytest.approx(base.loc["AAPL", "core"])
    assert tilted.loc["AAPL", "score"] == pytest.approx(base.loc["AAPL", "core"] - 0.2)
    assert tilted.loc["AAPL", "core"] == base.loc["AAPL", "core"]


def test_nan_price_and_vol_ratio_are_safe():
    i = pd.DataFrame({"price": [np.nan, 1.08], "sma20": [100.0, 1.07], "sma50": [100.0, 1.06],
                      "sma200": [100.0, 1.05], "vol_ratio": [np.nan, np.nan], "vol20": [0.3, 0.07],
                      "atr_pct": [0.02, 0.005]}, index=["AAPL", "EURUSD=X"])
    c = cfg()
    sc = strategy.score_instruments(i, {}, c)
    assert sc["score"].notna().all()
    pf = Portfolio(c)
    tr = strategy.run_cycle(pf, i, scores({"AAPL": 0.9, "EURUSD=X": 0.1}), FX, {"US", "FX"}, c, NOW)
    assert tr == []


def test_no_stock_or_commodity_shorts_but_fx_shorts_ok():
    c = cfg(short_stocks="never", short_commodities=False)
    pf = Portfolio(c)
    tr = strategy.run_cycle(pf, ind({"TSLA": 100.0, "CL=F": 3.0, "EURUSD=X": 1.1}),
                            scores({"TSLA": -0.9, "CL=F": -0.9, "EURUSD=X": -0.8}), FX, {"US", "CMD", "FX"}, c, NOW)
    assert {(t["ticker"], t["side"]) for t in tr} == {("EURUSD=X", "SHORT")}


def test_short_stocks_only_in_weak_market():
    stocks = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "AVGO", "AMD", "NFLX", "JPM", "TSLA"]
    c = cfg(short_stocks="weak", regime_breadth=0.4, max_per_group=None)
    for above, expect in ((True, False), (False, True)):
        pf = Portfolio(c)
        sma200 = {t: (50.0 if above else 200.0) for t in stocks}
        i = ind({t: 100.0 for t in stocks}, sma200=pd.Series(sma200))
        tr = strategy.run_cycle(pf, i, scores({"TSLA": -0.9}), FX, {"US"}, c, NOW)
        assert bool(tr) is expect


def test_weak_regime_halves_longs_and_blocks_leveraged_longs():
    stocks = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "AVGO", "AMD", "NFLX", "JPM"]
    c = cfg(regime_breadth=0.4, regime_long_scale=0.5, max_per_group=None)
    i = ind({**{t: 10.0 for t in stocks}, "TQQQ": 5.0, "SQQQ": 2.0},
            sma200=pd.Series({t: 200.0 for t in stocks}))
    assert strategy.market_breadth(i) == 0.0
    pf = Portfolio(c)
    tr = strategy.run_cycle(pf, i, scores({"TQQQ": 0.9, "SQQQ": 0.85, "AAPL": 0.8}), FX, {"US"}, c, NOW)
    got = {t["ticker"]: t["value_sek"] for t in tr}
    assert "TQQQ" not in got and "SQQQ" in got  # inverse ETF = short exposure, allowed
    assert got["AAPL"] == pytest.approx(10000, rel=0.02)  # 20 % * 0.5


def test_group_limit_and_no_opposite_exposure():
    c = cfg(max_per_group=2)
    pf = Portfolio(c)
    i = ind({"NVDA": 100.0, "AMD": 100.0, "MU": 100.0, "SOXS": 10.0, "AAPL": 100.0})
    tr = strategy.run_cycle(pf, i, scores({"NVDA": 0.9, "AMD": 0.85, "MU": 0.8, "SOXS": 0.75, "AAPL": 0.5}),
                            FX, {"US"}, c, NOW)
    assert [t["ticker"] for t in tr] == ["NVDA", "AMD", "AAPL"]
    c1 = cfg(max_per_group=3)
    pf = Portfolio(c1)
    tr = strategy.run_cycle(pf, i, scores({"SOXL": 0.0, "NVDA": 0.9, "SOXS": 0.85}), FX, {"US"}, c1, NOW)
    assert [t["ticker"] for t in tr] == ["NVDA"]  # long SOXS = short semis, conflicts with NVDA


def test_min_trade_size_skips_small_stock_buys_but_not_cfds():
    i = ind({"AAPL": 10.0, "EURUSD=X": 1.1})
    sc = scores({"AAPL": 0.9, "EURUSD=X": 0.9})
    c = cfg(position_size_pct=3, min_trade_sek=5000)  # ~3 000 SEK per position
    tr = strategy.run_cycle(Portfolio(c), i, sc, FX, {"US", "FX"}, c, NOW)
    assert [t["ticker"] for t in tr] == ["EURUSD=X"]
    c = cfg(position_size_pct=3, min_trade_sek=2000)
    tr = strategy.run_cycle(Portfolio(c), i, sc, FX, {"US", "FX"}, c, NOW)
    assert sorted(t["ticker"] for t in tr) == ["AAPL", "EURUSD=X"]


def test_cooldown_blocks_reentry_after_exit():
    c = cfg(cooldown_hours=72, stop_atr=None)
    pf = Portfolio(c)
    pf.buy("AAPL", 10, 100.0, FX, NOW - timedelta(days=2))
    sc = scores({"AAPL": 0.9})
    tr = strategy.run_cycle(pf, ind({"AAPL": 90.0}), sc, FX, {"US"}, c, NOW)  # stop loss
    assert [t["side"] for t in tr] == ["SELL"] and "AAPL" in pf.recent_exits
    assert strategy.run_cycle(pf, ind({"AAPL": 95.0}), sc, FX, {"US"}, c, NOW + timedelta(hours=30)) == []
    tr = strategy.run_cycle(pf, ind({"AAPL": 95.0}), sc, FX, {"US"}, c, NOW + timedelta(hours=80))
    assert [t["side"] for t in tr] == ["BUY"]


def test_repeated_intraday_cycles_do_not_churn():
    c = cfg(cooldown_hours=72, max_entries_per_cycle=2, stop_atr=4.5, risk_per_position_pct=3)
    pf = Portfolio(c)
    tick = {"AAPL": 100.0, "MSFT": 100.0, "JPM": 100.0, "LLY": 100.0}
    sc = scores({"AAPL": 0.9, "MSFT": 0.8, "JPM": 0.7, "LLY": 0.6})
    first = strategy.run_cycle(pf, ind(tick), sc, FX, {"US"}, c, NOW)
    assert len(first) == 2
    n = len(first)
    for k in range(1, 8):  # every 30 min, noisy prices and scores around the thresholds
        p = {t: v * (1 + 0.003 * (-1) ** k) for t, v in tick.items()}
        s2 = scores({"AAPL": 0.05 * (-1) ** k, "MSFT": 0.8, "JPM": 0.7, "LLY": 0.6})
        n += len(strategy.run_cycle(pf, ind(p), s2, FX, {"US"}, c, NOW + timedelta(minutes=30 * k)))
    assert n == 4  # two more entries, AAPL not sold before min_hold_hours
    assert set(pf.positions) == set(tick)


def test_entry_buffer_near_open_and_close():
    c = cfg(entry_buffer_min=30)
    sc, i = scores({"AAPL": 0.9}), ind({"AAPL": 100.0})
    ny_open = datetime(2026, 12, 4, 14, 45, tzinfo=timezone.utc)  # 09:45 NY, open 09:35
    assert strategy.run_cycle(Portfolio(c), i, sc, FX, {"US"}, c, ny_open) == []
    late = datetime(2026, 12, 4, 20, 40, tzinfo=timezone.utc)  # 15:40 NY, close 15:55
    assert strategy.run_cycle(Portfolio(c), i, sc, FX, {"US"}, c, late) == []
    assert len(strategy.run_cycle(Portfolio(c), i, sc, FX, {"US"}, c, NOW)) == 1


def test_lev_etf_max_hold_and_drawdown_brake():
    c = cfg(lev_etf_max_hold_days=10, min_hold_hours=1000)
    pf = Portfolio(c)
    pf.buy("TQQQ", 10, 50.0, FX, NOW - timedelta(days=11))
    tr = strategy.run_cycle(pf, ind({"TQQQ": 50.0}), scores({"TQQQ": 0.9}), FX, {"US"}, c, NOW)
    assert tr[0]["side"] == "SELL" and "Max innehavstid" in tr[0]["reason"]

    c = cfg(drawdown_brake_pct=10, drawdown_scale=0.5)
    pf = Portfolio(c)
    pf.peak_equity_sek = 125000  # equity 100k = -20 % from peak
    tr = strategy.run_cycle(pf, ind({"AAPL": 10.0}), scores({"AAPL": 0.9}), FX, {"US"}, c, NOW)
    assert tr[0]["value_sek"] == pytest.approx(10000, rel=0.02)


# ------------------------------------------------------------------ backtester

def _synthetic(n=320, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2023-01-02", periods=n)
    close = pd.Series(100 * np.exp(np.cumsum(rng.normal(0.001, 0.02, n))), index=idx)
    high = close * (1 + rng.uniform(0, 0.02, n))
    low = close * (1 - rng.uniform(0, 0.02, n))
    vol = pd.Series(rng.integers(1000, 5000, n).astype(float), index=idx)
    return close, high, low, vol


def test_backtest_indicators_match_live_definitions():
    from bot import data
    close, high, low, vol = _synthetic()
    hist = backtest.ticker_indicator_history(close, high, low, vol)
    for i in (19, 20, 25, 59, 60, 61, 100, 251, 252, 253, 260, len(close) - 1):
        sub = close.iloc[: i + 1]
        ref = data._ticker_indicators(sub, high.iloc[: i + 1], low.iloc[: i + 1], vol.iloc[: i + 1],
                                      float(sub.iloc[-1]))
        for k, v in ref.items():
            assert np.isclose(v, hist.iloc[i][k], rtol=1e-6, equal_nan=True), (i, k)


def test_backtest_no_lookahead_and_runs_real_code(tmp_data):
    """Changing future bars must not change the decisions made before them."""
    close, high, low, vol = _synthetic(n=300)
    tickers = ["AAPL", "MSFT"]
    def hist_for(c2):
        h = {}
        for f, s in (("close", c2), ("high", high), ("low", low), ("volume", vol), ("open", c2.shift(1).fillna(c2))):
            h[f] = pd.DataFrame({t: s * (1 + 0.1 * k) for k, t in enumerate(tickers)})
            for fx in backtest.FX_TICKERS.values():
                h[f][fx] = 10.0
        return h
    c = cfg(stop_atr=4.5, risk_per_position_pct=3, entry_score=0.2, short_entry_score=-0.2)
    c = backtest.backtest_config(c)
    h1 = hist_for(close)
    shocked = close.copy()
    shocked.iloc[250:] *= 0.5
    h2 = hist_for(shocked)
    r1 = backtest.run_backtest(c, h1, backtest.indicator_panels(h1), "2023-11-01")
    r2 = backtest.run_backtest(c, h2, backtest.indicator_panels(h2), "2023-11-01")
    cut = close.index[249]
    e1, e2 = r1["equity"]["equity"], r2["equity"]["equity"]
    pd.testing.assert_series_equal(e1[e1.index <= cut], e2[e2.index <= cut])
    assert not (tmp_data / "trades.csv").exists()  # wrote to its own temp dir
    st = backtest.series_stats(e1)
    assert {"cagr_pct", "max_drawdown_pct", "sharpe", "sortino"} <= set(st)


def test_rank_by_orders_qualifying_longs_by_key():
    # equal scores; rank_by picks the one with the best vol-adjusted 12-1 momentum first
    i = ind({"AAPL": 10.0, "MSFT": 10.0, "NVDA": 10.0}, mom12_1=[0.1, 0.5, 0.3], vol60=0.3,
            vol20=0.3, mom120=0.2, mom20=0.0, dist_52w_high=[-0.01, -0.2, -0.05])
    sc = scores({"AAPL": 0.9, "MSFT": 0.9, "NVDA": 0.9})
    c = cfg(max_positions=1, rank_by="mom12_1_vol")
    assert [t["ticker"] for t in strategy.run_cycle(Portfolio(c), i, sc, FX, {"US"}, c, NOW)] == ["MSFT"]
    c = cfg(max_positions=1, rank_by="near_high")
    assert [t["ticker"] for t in strategy.run_cycle(Portfolio(c), i, sc, FX, {"US"}, c, NOW)] == ["AAPL"]
    c = cfg(max_positions=1, rank_by="mom12_1_vol", entry_score=0.95)  # rank never bypasses the entry rule
    assert strategy.run_cycle(Portfolio(c), i, sc, FX, {"US"}, c, NOW) == []


def test_rotation_swaps_weakest_for_clearly_stronger():
    c = cfg(max_positions=1, rotate_margin=0.5, rotate_min_hold_days=10)
    pf = Portfolio(c)
    i = ind({"AAPL": 10.0, "MSFT": 10.0})
    strategy.run_cycle(pf, i, scores({"AAPL": 0.9}), FX, {"US"}, c, NOW)
    assert list(pf.positions) == ["AAPL"]
    later = NOW + timedelta(days=5)  # too early to rotate
    tr = strategy.run_cycle(pf, i, scores({"AAPL": 0.3, "MSFT": 0.9}), FX, {"US"}, c, later)
    assert tr == [] and list(pf.positions) == ["AAPL"]
    later = NOW + timedelta(days=11)
    tr = strategy.run_cycle(pf, i, scores({"AAPL": 0.5, "MSFT": 0.9}), FX, {"US"}, c, later)
    assert tr == []  # margin 0.4 < 0.5
    tr = strategy.run_cycle(pf, i, scores({"AAPL": 0.3, "MSFT": 0.9}), FX, {"US"}, c, later)
    assert [t["side"] for t in tr] == ["SELL", "BUY"] and list(pf.positions) == ["MSFT"]
