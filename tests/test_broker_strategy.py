import csv
import json
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

import bot.config
from bot import broker, strategy
from bot.broker import Portfolio

NOW = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
FX = {"SEK": 1.0, "USD": 10.0, "EUR": 11.0, "NOK": 1.0, "DKK": 1.5}


def make_cfg(**strat):
    s = {"max_positions": 6, "position_size_pct": 20, "lev_etf_size_pct": 10,
         "max_gross_exposure_pct": 150, "allow_short": True, "entry_score": 0.55,
         "short_entry_score": -0.55, "exit_score": 0.0, "stop_loss_pct": 7,
         "trailing_stop_pct": 10, "min_hold_hours": 20,
         "weights": {"trend": 0.3, "momentum": 0.3, "news": 0.3, "macro": 0.1}}
    s.update(strat)
    return {"starting_capital_sek": 100000, "strategy": s,
            "costs": {"nordic_courtage_pct": 0.069, "foreign_courtage_pct": 0.15,
                      "courtage_min_sek": 1, "fx_fee_pct": 0.25, "slippage_pct": 0.05,
                      "short_borrow_fee_pct_per_year": 3.0}}


@pytest.fixture(autouse=True)
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setattr(bot.config, "DATA_DIR", tmp_path)
    return tmp_path


def ind_for(prices: dict) -> pd.DataFrame:
    return pd.DataFrame({"price": pd.Series(prices, dtype=float)})


def scores_for(scores: dict) -> pd.DataFrame:
    return pd.DataFrame({"score": pd.Series(scores, dtype=float),
                         "reason": pd.Series({t: "test" for t in scores})})


# ------------------------------------------------------------------ broker

def test_buy_sell_pnl_with_fees_and_fx():
    pf = Portfolio(make_cfg())
    b = pf.buy("NVDA", 10, 100.0, FX, NOW, "in")
    # fill 100.05 * 10 sh * fx 10 = 10005; fee = 0.15% + 0.25% fx
    assert b["value_sek"] == pytest.approx(10005)
    assert b["fee_sek"] == pytest.approx(10005 * 0.004, abs=0.01)
    assert b["pnl_sek"] is None
    assert pf.cash_sek == pytest.approx(100000 - 10005 - 40.02)
    s = pf.sell("NVDA", 10, 110.0, {**FX, "USD": 11.0}, NOW, "ut")
    sell_val = 10 * 110 * 0.9995 * 11
    expected = sell_val - 10005 - sell_val * 0.004 - 10005 * 0.004
    assert s["pnl_sek"] == pytest.approx(expected, abs=0.01)
    assert pf.positions == {}
    assert pf.cash_sek == pytest.approx(100000 + expected, abs=0.01)
    assert pf.fees_paid_sek == pytest.approx(10005 * 0.004 + sell_val * 0.004)


def test_nordic_fee_no_fx_fee_and_min_courtage():
    pf = Portfolio(make_cfg())
    t = pf.buy("VOLV-B.ST", 10, 300.0, FX, NOW)
    assert t["fee_sek"] == pytest.approx(3001.5 * 0.00069, abs=0.01)
    t2 = pf.buy("ERIC-B.ST", 1, 10.0, FX, NOW)
    assert t2["fee_sek"] == 1.0  # min courtage


def test_short_cover_pnl():
    pf = Portfolio(make_cfg())
    sh = pf.short("TSLA", 10, 200.0, FX, NOW, "blanka")
    assert pf.positions["TSLA"]["qty"] == -10
    assert pf.cash_sek == pytest.approx(100000 + 19990 - 79.96)
    # equity drops only by costs
    assert pf.equity_sek(pd.Series({"TSLA": 200.0}), FX) == pytest.approx(100000 - 10 - 79.96)
    cv = pf.cover("TSLA", 10, 180.0, FX, NOW, "täck")
    assert cv["pnl_sek"] == pytest.approx(19990 - 18009 - 79.96 - 72.036, abs=0.01)
    assert pf.cash_sek == pytest.approx(100000 + cv["pnl_sek"], abs=0.01)
    with pytest.raises(ValueError):
        pf.cover("TSLA", 1, 180.0, FX, NOW)


def test_borrow_fee_once_per_day():
    pf = Portfolio(make_cfg())
    pf.short("TSLA", 10, 200.0, FX, NOW)
    prices = pd.Series({"TSLA": 200.0})
    daily = 20000 * 0.03 / 365
    assert pf.accrue_borrow_fees(prices, FX, NOW) == pytest.approx(daily)
    assert pf.accrue_borrow_fees(prices, FX, NOW + timedelta(hours=3)) == 0.0
    assert pf.accrue_borrow_fees(prices, FX, NOW + timedelta(days=1)) == pytest.approx(daily)
    # weekend gap charges every elapsed day
    assert pf.accrue_borrow_fees(prices, FX, NOW + timedelta(days=4)) == pytest.approx(3 * daily)
    assert pf.borrow_fees_sek == pytest.approx(5 * daily)


def test_state_round_trip_and_trades_csv(tmp_data):
    cfg = make_cfg()
    pf = Portfolio.load(cfg)
    assert pf.cash_sek == 100000 and pf.positions == {}
    pf.buy("NVDA", 5, 100.0, FX, NOW, "köp")
    pf.short("SAP.DE", 3, 200.0, FX, NOW, "blanka")
    pf.save()
    assert not (tmp_data / "state.json.tmp").exists()
    pf2 = Portfolio.load(cfg)
    assert pf2.to_dict() == json.loads(json.dumps(pf.to_dict()))
    assert pf2.positions["SAP.DE"]["qty"] == -3
    rows = list(csv.DictReader((tmp_data / "trades.csv").open()))
    assert [r["side"] for r in rows] == ["BUY", "SHORT"]
    assert list(rows[0].keys()) == broker.TRADE_COLUMNS
    assert rows[0]["pnl_sek"] == ""


def test_snapshot_format():
    pf = Portfolio(make_cfg())
    pf.buy("NVDA", 10, 100.0, FX, NOW)
    pf.short("TSLA", 10, 200.0, FX, NOW)
    prices = pd.Series({"NVDA": 110.0, "TSLA": 190.0})
    snap = pf.snapshot(prices, FX, NOW)
    eq = pf.equity_sek(prices, FX)
    assert snap["equity_sek"] == pytest.approx(eq, abs=0.01)
    assert snap["long_sek"] == pytest.approx(11000)
    assert snap["short_sek"] == pytest.approx(19000)
    byt = {p["ticker"]: p for p in snap["positions"]}
    assert byt["TSLA"]["side"] == "short" and byt["TSLA"]["value_sek"] == pytest.approx(-19000)
    assert byt["TSLA"]["weight_pct"] == pytest.approx(19000 / eq * 100, abs=0.01)
    assert byt["NVDA"]["region"] == "USA" and byt["NVDA"]["pnl_sek"] > 0
    assert byt["TSLA"]["pnl_sek"] > 0
    assert snap["fx"]["USD"] == 10.0


# ------------------------------------------------------------------ strategy: exits

def test_stop_loss_long_and_short():
    cfg = make_cfg()
    pf = Portfolio(cfg)
    pf.buy("NVDA", 10, 100.0, FX, NOW)
    pf.short("TSLA", 10, 100.0, FX, NOW)
    sc = scores_for({"NVDA": 0.9, "TSLA": -0.9})
    # small moves: nothing
    assert strategy.run_cycle(pf, ind_for({"NVDA": 95.0, "TSLA": 105.0}), sc, FX, {"US"}, cfg, NOW) == []
    tr = strategy.run_cycle(pf, ind_for({"NVDA": 92.0, "TSLA": 107.0}), sc, FX, {"US"}, cfg, NOW)
    assert {(t["side"], t["ticker"]) for t in tr} == {("SELL", "NVDA"), ("COVER", "TSLA")}
    assert all("Stop loss" in t["reason"] for t in tr)
    assert pf.positions == {}  # and not re-entered in the same cycle


def test_trailing_stop_long_and_short():
    cfg = make_cfg()
    pf = Portfolio(cfg)
    pf.buy("NVDA", 10, 100.0, FX, NOW)
    pf.short("TSLA", 10, 100.0, FX, NOW)
    sc = scores_for({"NVDA": 0.9, "TSLA": -0.9})
    assert strategy.run_cycle(pf, ind_for({"NVDA": 130.0, "TSLA": 80.0}), sc, FX, {"US"}, cfg, NOW) == []
    assert pf.positions["NVDA"]["peak"] == 130.0 and pf.positions["TSLA"]["trough"] == 80.0
    assert strategy.run_cycle(pf, ind_for({"NVDA": 118.0, "TSLA": 87.0}), sc, FX, {"US"}, cfg, NOW) == []
    tr = strategy.run_cycle(pf, ind_for({"NVDA": 116.0, "TSLA": 89.0}), sc, FX, {"US"}, cfg, NOW)
    assert {(t["side"], t["ticker"]) for t in tr} == {("SELL", "NVDA"), ("COVER", "TSLA")}
    assert all("Trailing" in t["reason"] for t in tr)
    assert all(t["pnl_sek"] > 0 for t in tr)


def test_closed_market_skips_exits_and_entries():
    cfg = make_cfg()
    pf = Portfolio(cfg)
    pf.buy("NVDA", 10, 100.0, FX, NOW)
    sc = scores_for({"NVDA": 0.9, "AAPL": 0.9, "VOLV-B.ST": 0.9})
    ind = ind_for({"NVDA": 80.0, "AAPL": 200.0, "VOLV-B.ST": 300.0})
    tr = strategy.run_cycle(pf, ind, sc, FX, {"SE"}, cfg, NOW)
    assert [t["ticker"] for t in tr] == ["VOLV-B.ST"]  # NVDA stop waits, AAPL not bought
    assert "NVDA" in pf.positions
    tr = strategy.run_cycle(pf, ind, sc, FX, {"US"}, cfg, NOW)
    assert ("SELL", "NVDA") in {(t["side"], t["ticker"]) for t in tr}


def test_score_flip_after_min_hold():
    cfg = make_cfg()
    pf = Portfolio(cfg)
    pf.buy("NVDA", 10, 100.0, FX, NOW - timedelta(hours=5))
    sc = scores_for({"NVDA": -0.1})
    ind = ind_for({"NVDA": 100.0})
    assert strategy.run_cycle(pf, ind, sc, FX, {"US"}, cfg, NOW) == []
    tr = strategy.run_cycle(pf, ind, sc, FX, {"US"}, cfg, NOW + timedelta(hours=16))
    assert tr[0]["side"] == "SELL" and "vände" in tr[0]["reason"]


# ------------------------------------------------------------------ strategy: entries

def test_entries_respect_max_positions_and_sizes():
    cfg = make_cfg(max_positions=2)
    pf = Portfolio(cfg)
    sc = scores_for({"NVDA": 0.9, "AAPL": 0.8, "MSFT": 0.7, "TSLA": 0.3})
    ind = ind_for({"NVDA": 100.0, "AAPL": 200.0, "MSFT": 400.0, "TSLA": 300.0})
    tr = strategy.run_cycle(pf, ind, sc, FX, {"US"}, cfg, NOW)
    assert [t["ticker"] for t in tr] == ["NVDA", "AAPL"]
    for t in tr:
        assert t["value_sek"] <= 20000 and t["value_sek"] > 18000
        assert float(t["qty"]).is_integer()


def test_short_entries_and_no_short_lev_etf():
    cfg = make_cfg()
    pf = Portfolio(cfg)
    sc = scores_for({"SQQQ": -0.95, "TSLA": -0.8, "TQQQ": 0.9})
    ind = ind_for({"SQQQ": 20.0, "TSLA": 300.0, "TQQQ": 50.0})
    tr = strategy.run_cycle(pf, ind, sc, FX, {"US"}, cfg, NOW)
    sides = {t["ticker"]: t["side"] for t in tr}
    assert sides == {"TSLA": "SHORT", "TQQQ": "BUY"}
    assert sides and pf.positions["TSLA"]["qty"] < 0
    # lev_etf uses the smaller size
    tq = next(t for t in tr if t["ticker"] == "TQQQ")
    assert 9000 < tq["value_sek"] <= 10000
    cfg2 = make_cfg(allow_short=False)
    pf2 = Portfolio(cfg2)
    assert strategy.run_cycle(pf2, ind, sc, FX, {"US"}, cfg2, NOW)[0]["ticker"] == "TQQQ"


def test_gross_exposure_and_cash_limits():
    cfg = make_cfg(position_size_pct=60, max_gross_exposure_pct=100)
    pf = Portfolio(cfg)
    sc = scores_for({"NVDA": 0.9, "AAPL": 0.8, "MSFT": 0.7})
    ind = ind_for({"NVDA": 100.0, "AAPL": 100.0, "MSFT": 100.0})
    strategy.run_cycle(pf, ind, sc, FX, {"US"}, cfg, NOW)
    gross = pf.gross_exposure_sek(ind["price"], FX)
    assert gross <= pf.equity_sek(ind["price"], FX) * 1.0 + 1
    assert pf.cash_sek >= 0
    assert set(pf.positions) == {"NVDA", "AAPL"}
    # longs limited by cash even if gross limit allows more
    cfg = make_cfg(position_size_pct=80, max_gross_exposure_pct=300)
    pf = Portfolio(cfg)
    strategy.run_cycle(pf, ind, sc, FX, {"US"}, cfg, NOW)
    assert pf.cash_sek >= 0


# ------------------------------------------------------------------ scoring

def test_score_instruments():
    ind = pd.DataFrame({
        "price": [120, 80, 100, 130, 100],
        "sma20": [110, 90, 100, 110, float("nan")],
        "sma50": [100, 100, 100, 100, float("nan")],
        "sma200": [90, 110, 100, 90, float("nan")],
        "rsi14": [65, 35, 50, 90, float("nan")],
        "mom5": [0.04, -0.04, 0.0, 0.08, float("nan")],
        "mom20": [0.12, -0.12, 0.0, 0.25, float("nan")],
        "mom60": [0.25, -0.25, 0.0, 0.40, float("nan")],
        "vol20": [0.3, 0.3, 0.3, 0.3, float("nan")],
        "vol_ratio": [1.6, 1.6, 1.0, 1.0, float("nan")],
    }, index=["NVDA", "TSLA", "AAPL", "AMD", "MSFT"])
    news = {"signals": {"NVDA": {"score": 0.8, "confidence": 0.9, "summary": ""}},
            "macro": {"score": 0.5, "summary": ""}}
    cfg = make_cfg(rsi_dampen=True)
    sc = strategy.score_instruments(ind, news, cfg)
    assert list(sc.columns) == ["score", "trend", "momentum", "news", "macro", "reason", "core"]
    for c in ["score", "trend", "momentum", "news", "macro"]:
        assert sc[c].between(-1, 1).all()
    assert sc.loc["NVDA", "score"] > 0.55
    assert sc.loc["TSLA", "score"] < 0
    assert sc.loc["NVDA", "news"] == pytest.approx(0.72)
    assert sc.loc["TSLA", "news"] == 0
    assert sc.loc["AMD", "reason"].endswith("överköpt (RSI 90)")
    assert "nyheter" in sc.loc["NVDA", "reason"]
    assert sc.loc["MSFT", "trend"] == 0  # NaN-safe
    # inverse ETF gets flipped macro
    sq = strategy.score_instruments(ind_for({"SQQQ": 10.0}), news, cfg)
    assert sq.loc["SQQQ", "macro"] == -0.5
    # deterministic
    pd.testing.assert_frame_equal(sc, strategy.score_instruments(ind, news, cfg))
