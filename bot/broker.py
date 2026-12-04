"""Paper broker: portfolio state, order execution with costs, persistence.

All monetary bookkeeping is in SEK. Instrument prices are in local currency and
converted with an fx dict (currency -> SEK per unit). Paths are read from
bot.config at call time so tests can redirect DATA_DIR.
"""
from __future__ import annotations

import csv
import json
import math
import os
from datetime import date, datetime, timezone

import pandas as pd

from bot import config as _config
from bot.universe import INSTRUMENTS

NORDIC = {"SE", "NO", "DK", "FI"}
CFD_MARKETS = {"FX", "CMD"}
TRADE_COLUMNS = ["time", "side", "ticker", "name", "market", "qty", "price", "currency",
                 "fx", "value_sek", "fee_sek", "pnl_sek", "reason"]


def _state_path():
    return _config.DATA_DIR / "state.json"


def _trades_path():
    return _config.DATA_DIR / "trades.csv"


def _valid(x) -> bool:
    try:
        return x is not None and math.isfinite(float(x)) and float(x) > 0
    except (TypeError, ValueError):
        return False


def _iso(now: datetime) -> str:
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.isoformat(timespec="seconds")


class Portfolio:
    def __init__(self, cfg: dict, state: dict | None = None):
        self.cfg = cfg
        if state is None:
            cap = float(cfg.get("starting_capital_sek", 100000))
            state = {"started": _iso(datetime.now(timezone.utc)), "starting_capital_sek": cap,
                     "cash_sek": cap, "last_fee_accrual": None, "fees_paid_sek": 0.0,
                     "borrow_fees_sek": 0.0, "positions": {}}
        self.started: str = state.get("started")
        self.starting_capital_sek = float(state.get("starting_capital_sek", 0))
        self.cash_sek = float(state.get("cash_sek", 0))
        self.last_fee_accrual: str | None = state.get("last_fee_accrual")
        self.fees_paid_sek = float(state.get("fees_paid_sek", 0))
        self.borrow_fees_sek = float(state.get("borrow_fees_sek", 0))
        self.positions: dict[str, dict] = state.get("positions", {}) or {}
        # optional strategy state (absent in older state.json files)
        peak = state.get("peak_equity_sek")
        self.peak_equity_sek: float | None = float(peak) if peak else None
        self.recent_exits: dict[str, str] = dict(state.get("recent_exits") or {})
        self.margin_interest_sek = float(state.get("margin_interest_sek") or 0)

    # ------------------------------------------------------------------ persistence
    @classmethod
    def load(cls, cfg: dict) -> "Portfolio":
        p = _state_path()
        if p.exists():
            return cls(cfg, json.loads(p.read_text()))
        return cls(cfg)

    def to_dict(self) -> dict:
        return {"started": self.started, "starting_capital_sek": self.starting_capital_sek,
                "cash_sek": round(self.cash_sek, 4), "last_fee_accrual": self.last_fee_accrual,
                "fees_paid_sek": round(self.fees_paid_sek, 4),
                "borrow_fees_sek": round(self.borrow_fees_sek, 4),
                "peak_equity_sek": None if self.peak_equity_sek is None else round(self.peak_equity_sek, 2),
                "recent_exits": self.recent_exits,
                "margin_interest_sek": round(self.margin_interest_sek, 4),
                "positions": self.positions}

    def save(self) -> None:
        p = _state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False))
        os.replace(tmp, p)

    def _append_trade(self, row: dict) -> None:
        p = _trades_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        new = not p.exists() or p.stat().st_size == 0
        with p.open("a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=TRADE_COLUMNS, extrasaction="ignore")
            if new:
                w.writeheader()
            w.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in TRADE_COLUMNS})

    # ------------------------------------------------------------------ valuation
    def price_of(self, ticker: str, prices: pd.Series | dict | None) -> float:
        """Current local price; falls back to last known / entry price."""
        pos = self.positions.get(ticker, {})
        if prices is not None and ticker in prices and _valid(prices[ticker]):
            return float(prices[ticker])
        return float(pos.get("last_price") or pos.get("entry_price") or 0.0)

    def fx_of(self, currency: str, fx: dict, fallback: float | None = None) -> float:
        if currency == "SEK":
            return 1.0
        if fx and _valid(fx.get(currency)):
            return float(fx[currency])
        if fallback is not None:
            return float(fallback)
        raise KeyError(f"FX saknas för {currency}")

    def position_value_sek(self, ticker: str, prices, fx) -> float:
        pos = self.positions[ticker]
        return pos["qty"] * self.price_of(ticker, prices) * self.fx_of(pos["currency"], fx, pos.get("entry_fx"))

    def market_value_sek(self, prices, fx) -> float:
        return sum(self.position_value_sek(t, prices, fx) for t in self.positions)

    def gross_exposure_sek(self, prices, fx) -> float:
        return sum(abs(self.position_value_sek(t, prices, fx)) for t in self.positions)

    def equity_sek(self, prices, fx) -> float:
        return self.cash_sek + self.market_value_sek(prices, fx)

    def update_marks(self, prices) -> None:
        """Update last_price and peak (high since entry) / trough (low since entry)."""
        for t, pos in self.positions.items():
            if prices is not None and t in prices and _valid(prices[t]):
                px = float(prices[t])
                pos["last_price"] = px
                pos["peak"] = max(float(pos.get("peak", px)), px)
                pos["trough"] = min(float(pos.get("trough", px)), px)

    # ------------------------------------------------------------------ costs
    def fee_sek(self, market: str, currency: str, value_sek: float) -> float:
        c = self.cfg["costs"]
        if market in CFD_MARKETS:  # FX and commodities trade as CFDs: spread only, no courtage
            return abs(value_sek) * c.get("cfd_spread_pct", 0.05) / 100
        pct = c["nordic_courtage_pct"] if market in NORDIC else c["foreign_courtage_pct"]
        fee = max(float(c["courtage_min_sek"]), abs(value_sek) * pct / 100)
        if currency != "SEK":
            fee += abs(value_sek) * c["fx_fee_pct"] / 100
        return fee

    def fill_price(self, side: str, price: float) -> float:
        slip = self.cfg["costs"]["slippage_pct"] / 100
        return price * (1 + slip) if side in ("BUY", "COVER") else price * (1 - slip)

    # ------------------------------------------------------------------ trading
    def trade(self, side: str, ticker: str, qty: int, price: float, fx: dict,
              now: datetime, reason: str = "") -> dict:
        """Execute BUY/SELL/SHORT/COVER of `qty` (>0) shares at market `price` (local).

        BUY/SHORT open (or add to) a position in that direction; SELL/COVER close
        (fully or partly) an existing long/short. Returns the trade dict.
        """
        side = side.upper()
        qty = round(float(qty), 4)  # fractional units allowed for FX/commodity CFDs
        if qty == int(qty):
            qty = int(qty)
        if qty <= 0:
            raise ValueError("qty måste vara > 0")
        if not _valid(price):
            raise ValueError(f"ogiltigt pris för {ticker}: {price}")
        inst = INSTRUMENTS[ticker]
        market, currency = inst["market"], inst["currency"]
        pos = self.positions.get(ticker)
        rate = self.fx_of(currency, fx, pos.get("entry_fx") if pos else None)
        fill = self.fill_price(side, price)
        value = qty * fill * rate
        fee = self.fee_sek(market, currency, value)
        pnl = None
        ts = _iso(now)

        if side in ("BUY", "SHORT"):
            sign = 1 if side == "BUY" else -1
            if pos and (pos["qty"] > 0) != (sign > 0):
                raise ValueError(f"{side} {ticker}: motsatt position finns redan")
            if side == "BUY":
                self.cash_sek -= value + fee
            else:
                self.cash_sek += value - fee
            if pos:
                old = abs(pos["qty"])
                tot = old + qty
                pos["entry_price"] = (pos["entry_price"] * old + fill * qty) / tot
                pos["entry_fx"] = (pos["entry_fx"] * old + rate * qty) / tot
                pos["qty"] = sign * tot
                pos["entry_fee_sek"] = pos.get("entry_fee_sek", 0.0) + fee
                pos["peak"] = max(pos.get("peak", price), price)
                pos["trough"] = min(pos.get("trough", price), price)
            else:
                self.positions[ticker] = {
                    "qty": sign * qty, "entry_price": fill, "entry_fx": rate,
                    "currency": currency, "market": market, "entry_time": ts,
                    "peak": price, "trough": price, "reason": reason,
                    "entry_fee_sek": fee, "last_price": price}
        elif side in ("SELL", "COVER"):
            if not pos or (side == "SELL") != (pos["qty"] > 0):
                raise ValueError(f"{side} {ticker}: ingen matchande position")
            held = abs(pos["qty"])
            if qty > held + 1e-6:
                raise ValueError(f"{side} {ticker}: {qty} > innehav {held}")
            if qty >= held - 1e-6:  # float remnant of a fractional (CFD) position
                qty = held
            frac = qty / held
            entry_fee_part = pos.get("entry_fee_sek", 0.0) * frac
            entry_val = qty * pos["entry_price"] * pos["entry_fx"]
            if side == "SELL":
                self.cash_sek += value - fee
                gross = value - entry_val
            else:
                self.cash_sek -= value + fee
                gross = entry_val - value
            pnl = gross - fee - entry_fee_part
            if qty == held:
                del self.positions[ticker]
            else:
                rest = round(held - qty, 4)
                pos["qty"] = (int(rest) if rest == int(rest) else rest) * (1 if pos["qty"] > 0 else -1)
                pos["entry_fee_sek"] = pos.get("entry_fee_sek", 0.0) - entry_fee_part
        else:
            raise ValueError(f"okänd side {side}")

        self.fees_paid_sek += fee
        row = {"time": ts, "side": side, "ticker": ticker, "name": inst["name"], "market": market,
               "qty": qty, "price": round(fill, 6), "currency": currency, "fx": round(rate, 6),
               "value_sek": round(value, 2), "fee_sek": round(fee, 2),
               "pnl_sek": None if pnl is None else round(pnl, 2), "reason": reason}
        self._append_trade(row)
        return row

    def buy(self, *a, **k):
        return self.trade("BUY", *a, **k)

    def sell(self, *a, **k):
        return self.trade("SELL", *a, **k)

    def short(self, *a, **k):
        return self.trade("SHORT", *a, **k)

    def cover(self, *a, **k):
        return self.trade("COVER", *a, **k)

    # ------------------------------------------------------------------ fees
    def accrue_borrow_fees(self, prices, fx, now: datetime) -> float:
        """Charge short borrow fee once per calendar day for every day since last accrual,
        plus margin interest (costs.margin_interest_pct_per_year, default 6 %) on negative
        cash, i.e. long exposure financed on credit (only possible with the vol target)."""
        today = now.date()
        last = date.fromisoformat(self.last_fee_accrual) if self.last_fee_accrual else None
        if last is not None and last >= today:
            return 0.0
        days = (today - last).days if last else 1
        short_mv = sum(-self.position_value_sek(t, prices, fx)
                       for t, p in self.positions.items() if p["qty"] < 0)
        rate = self.cfg["costs"]["short_borrow_fee_pct_per_year"] / 100
        fee = short_mv * rate / 365 * days
        self.cash_sek -= fee
        self.borrow_fees_sek += fee
        margin = 0.0
        if self.cash_sek < 0:
            mrate = float(self.cfg["costs"].get("margin_interest_pct_per_year", 6.0)) / 100
            margin = -self.cash_sek * mrate / 365 * days
            self.cash_sek -= margin
            self.margin_interest_sek += margin
        self.last_fee_accrual = today.isoformat()
        return fee + margin

    # ------------------------------------------------------------------ snapshot
    def snapshot(self, prices, fx, now: datetime) -> dict:
        equity = self.equity_sek(prices, fx)
        rows, long_sek, short_sek = [], 0.0, 0.0
        for t, pos in self.positions.items():
            inst = INSTRUMENTS.get(t, {})
            px = self.price_of(t, prices)
            rate = self.fx_of(pos["currency"], fx, pos.get("entry_fx"))
            value = pos["qty"] * px * rate
            entry_val = abs(pos["qty"]) * pos["entry_price"] * pos["entry_fx"]
            # market P&L only (price + FX move); the entry fee is reported separately so the
            # percentage matches the visible price change
            pnl = pos["qty"] * (px * rate - pos["entry_price"] * pos["entry_fx"])
            if value >= 0:
                long_sek += value
            else:
                short_sek += -value
            rows.append({
                "ticker": t, "name": inst.get("name", t), "market": pos["market"],
                "region": inst.get("region", ""), "side": "long" if pos["qty"] > 0 else "short",
                "qty": pos["qty"], "entry_price": round(pos["entry_price"], 4),
                "last_price": round(px, 4), "currency": pos["currency"],
                "value_sek": round(value, 2), "pnl_sek": round(pnl, 2),
                "fee_sek": round(pos.get("entry_fee_sek", 0.0), 2),
                "pnl_pct": round(pnl / entry_val * 100, 2) if entry_val else 0.0,
                "weight_pct": round(abs(value) / equity * 100, 2) if equity > 0 else 0.0,
                "entry_time": pos.get("entry_time"), "reason": pos.get("reason", "")})
        rows.sort(key=lambda r: -abs(r["value_sek"]))
        return {"time": _iso(now), "equity_sek": round(equity, 2), "cash_sek": round(self.cash_sek, 2),
                "long_sek": round(long_sek, 2), "short_sek": round(short_sek, 2),
                "positions": rows, "fx": {k: v for k, v in (fx or {}).items() if k != "SEK"}}
