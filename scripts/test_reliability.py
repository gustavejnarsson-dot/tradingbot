"""Offline tests for the reliability layer: data sanity (bot.data), news filtering/decay
(bot.news) and health (bot.health). Run with `python -m pytest -q`."""
import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

import bot.config
from bot import data, health, news

# Wednesday 15:00 UTC: Stockholm (16:00) and New York (10:00) are open
NOW = datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setattr(bot.config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(news, "NEWS_PATH", tmp_path / "news.json")
    monkeypatch.setattr(news, "PENDING_PATH", tmp_path / "news_pending.json")
    return tmp_path


def _frame(series: dict[str, pd.Series]) -> pd.DataFrame:
    """MultiIndex (field, ticker) frame like yf.download(group_by='column')."""
    cols = {("Close", t): s for t, s in series.items()}
    return pd.DataFrame(cols)


def fake_market(monkeypatch, intraday: dict, daily: dict):
    def _download(tickers, period=None, interval=None, **kw):
        src = intraday if interval == "5m" else daily
        got = {t: src[t] for t in tickers if t in src}
        return _frame(got) if got else pd.DataFrame()
    monkeypatch.setattr(data, "_download", _download)


def bars(end: datetime, prices: list[float]) -> pd.Series:
    idx = pd.date_range(end=end, periods=len(prices), freq="5min", tz="UTC")
    return pd.Series(prices, index=idx, dtype=float)


def days(values: list[float], last: str = "2026-12-01") -> pd.Series:
    return pd.Series(values, index=pd.date_range(end=last, periods=len(values), freq="D"), dtype=float)


# ------------------------------------------------------------------ data sanity

def test_fresh_price_is_used(monkeypatch):
    fake_market(monkeypatch, {"NVDA": bars(NOW - timedelta(minutes=5), [100, 101, 102])},
                {"NVDA": days([99, 100])})
    px = data.fetch_latest_prices(["NVDA"], now=NOW)
    assert px["NVDA"] == 102


def test_stale_price_on_open_market_is_nan(monkeypatch):
    fake_market(monkeypatch, {"NVDA": bars(NOW - timedelta(hours=20), [100, 101])},
                {"NVDA": days([99, 101])})
    px = data.fetch_latest_prices(["NVDA"], now=NOW)
    assert "NVDA" in px.index and np.isnan(px["NVDA"])


def test_closed_market_last_close_is_not_stale(monkeypatch):
    sat = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    fake_market(monkeypatch, {"NVDA": bars(sat - timedelta(hours=20), [100, 101])},
                {"NVDA": days([99, 101], last="2026-12-04")})
    assert data.fetch_latest_prices(["NVDA"], now=sat)["NVDA"] == 101


def test_unconfirmed_jump_is_rejected(monkeypatch):
    # one spike bar +60 % vs previous close
    fake_market(monkeypatch, {"VOLV-B.ST": bars(NOW - timedelta(minutes=5), [300, 301, 480])},
                {"VOLV-B.ST": days([298, 300])})
    assert np.isnan(data.fetch_latest_prices(["VOLV-B.ST"], now=NOW)["VOLV-B.ST"])


def test_confirmed_jump_is_accepted(monkeypatch):
    fake_market(monkeypatch, {"VOLV-B.ST": bars(NOW - timedelta(minutes=5), [300, 480, 482, 479, 481])},
                {"VOLV-B.ST": days([298, 300])})
    assert data.fetch_latest_prices(["VOLV-B.ST"], now=NOW)["VOLV-B.ST"] == 481


def test_leveraged_etf_has_wider_jump_limit(monkeypatch):
    fake_market(monkeypatch, {"SOXL": bars(NOW - timedelta(minutes=5), [30, 31, 45])},
                {"SOXL": days([29, 30])})
    assert data.fetch_latest_prices(["SOXL"], now=NOW)["SOXL"] == 45


def test_fx_missing_is_never_one(monkeypatch):
    fake_market(monkeypatch, {"USDSEK=X": bars(NOW, [10.4])}, {})
    fx = data.fetch_fx(now=NOW)
    assert fx["SEK"] == 1.0 and fx["USD"] == pytest.approx(10.4)
    assert "EUR" not in fx and "NOK" not in fx and "DKK" not in fx


def test_fx_implausible_rejected_and_dkk_from_peg(monkeypatch):
    fake_market(monkeypatch, {"USDSEK=X": bars(NOW, [1.0]), "EURSEK=X": bars(NOW, [11.2])}, {})
    fx = data.fetch_fx(now=NOW)
    assert "USD" not in fx
    assert fx["DKK"] == pytest.approx(11.2 / data.DKK_PER_EUR)


def test_fetch_daily_outage_raises(monkeypatch):
    monkeypatch.setattr(data, "_download", lambda *a, **k: pd.DataFrame())
    with pytest.raises(data.DataUnavailable):
        data.fetch_daily(["NVDA", "AAPL"])


def _daily_panel(tickers, n=260, volume=1e6):
    idx = pd.date_range(end="2026-12-01", periods=n, freq="B")
    close = pd.DataFrame({t: np.linspace(100, 120, n) for t in tickers}, index=idx)
    return {"close": close, "high": close * 1.01, "low": close * 0.99,
            "volume": pd.DataFrame({t: volume for t in tickers}, index=idx)}


def test_indicators_exclude_nan_price_and_neutral_cfd_volume():
    d = _daily_panel(["NVDA", "GC=F", "AAPL"])
    latest = pd.Series({"NVDA": np.nan, "GC=F": 121.0, "AAPL": 121.0})
    ind = data.compute_indicators(d, latest, now=NOW)
    assert np.isnan(ind.loc["NVDA", "price"]) and np.isfinite(ind.loc["NVDA", "sma20"])
    assert ind.loc["AAPL", "price"] == 121.0
    assert np.isnan(ind.loc["GC=F", "vol_ratio"])


# ------------------------------------------------------------------ news

def test_signals_decay_when_routine_stops():
    old = (NOW - timedelta(hours=48)).isoformat()
    news._save_json(news.NEWS_PATH, {"last_analysis": old,
                                     "macro": {"score": -0.6, "summary": "x", "updated": old},
                                     "signals": {"NVDA": {"score": 0.8, "confidence": 0.9,
                                                          "summary": "y", "updated": old}},
                                     "items": []})
    news._save_json(news.PENDING_PATH, {"last_fetch": NOW.isoformat(), "items": []})  # no fetch
    out = news.update_news({"news": {"half_life_hours": 48}}, NOW)
    assert out["signals"]["NVDA"]["score"] == pytest.approx(0.4, abs=1e-3)
    assert out["macro"]["score"] == pytest.approx(-0.3, abs=1e-3)
    much_later = news.update_news({"news": {"half_life_hours": 48}}, NOW + timedelta(days=30))
    assert much_later["signals"] == {} and much_later["macro"]["score"] == 0.0


def _item(i, title, hint=(), publisher="Reuters", summary=""):
    return {"id": f"id{i}", "title": title, "summary": summary, "link": "", "publisher": publisher,
            "published": (NOW - timedelta(minutes=i)).isoformat(), "source": "yfinance", "hint": list(hint)}


def test_filter_drops_noise_irrelevant_and_duplicates():
    items = [
        _item(1, "Nvidia shares slide after export curbs on China", ["NVDA"]),
        _item(2, "Nvidia shares slide after new export curbs on China", ["AMD"], publisher="Barrons.com"),
        _item(3, "Is Nvidia Stock a Buy Now?", ["NVDA"], publisher="Motley Fool"),
        _item(4, "Zelestra secures $754m financing for three Texas solar projects", ["META"]),
        _item(5, "Fed signals rate cut in December"),
        _item(6, "3 AI Stocks With Revenue Growth Over 14%", ["ARM"], publisher="Simply Wall St."),
    ]
    kept, dropped = news.filter_items(items)
    ids = {k["id"] for k in kept}
    assert ids == {"id1", "id5"}
    assert dropped == {"noise": 2, "irrelevant": 1, "duplicate": 1}
    assert set(next(k for k in kept if k["id"] == "id1")["hint"]) == {"NVDA", "AMD"}


def test_pending_skips_already_analysed_and_caps():
    items = [_item(i, f"Tesla a{i} b{i} c{i} d{i}", ["TSLA"]) for i in range(150)]
    news._save_json(news.PENDING_PATH, {"last_fetch": NOW.isoformat(), "items": items})
    news._save_json(news.NEWS_PATH, {"last_analysis": NOW.isoformat(), "signals": {}, "items": [],
                                     "analyzed_ids": {"id0": NOW.isoformat()}})
    got = news.pending_items()
    assert len(got) == news.MAX_PENDING and "id0" not in {g["id"] for g in got}


# ------------------------------------------------------------------ health

def test_health_summary_shape_and_due(tmp_data):
    assert health.is_due(25, now=NOW)  # nothing yet
    (tmp_data / "snapshot.json").write_text(json.dumps({"time": (NOW - timedelta(minutes=10)).isoformat()}))
    (tmp_data / "bot.log").write_text("2026-12-02 14:50:00 Cycle done: ok\n"
                                      "2026-12-02 14:55:00 ERROR ValueError: boom\n")
    assert not health.is_due(25, now=NOW) and health.is_due(5, now=NOW)
    s = health.summary(now=NOW)
    for key in ("status", "issues", "checked_at", "last_cycle", "last_cycle_age_min", "cycles_expected",
                "last_error", "data_notes", "last_news_analysis", "news_age_h", "last_news_fetch",
                "pending_news"):
        assert key in s
    assert s["status"] == "error" and s["last_error"]["message"].startswith("ERROR")
    assert s["last_cycle_age_min"] == pytest.approx(10)
    cycle_ok, news_ok, report = health.check(now=NOW)
    assert cycle_ok and not news_ok and "Status" in report


def test_trim_log(tmp_data):
    (tmp_data / "bot.log").write_text("".join(f"line {i}\n" for i in range(2500)))
    assert health.trim_log(2000) == 500
    lines = (tmp_data / "bot.log").read_text().splitlines()
    assert len(lines) == 2000 and lines[-1] == "line 2499"
