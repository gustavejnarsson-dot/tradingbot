"""Tradable instruments and market definitions. Shared by every module.

Stocks come from two places:
- ``_CORE``: a small hand-picked list (the original universe). Always present, so held
  positions, correlation groups and news aliases keep working even without the data file.
- ``bot/universe_data.json``: the broad, liquidity-filtered stock universe (S&P 500,
  STOXX Europe 600 on supported markets, Nordic large/mid caps), generated offline by
  ``python scripts/build_universe.py``. Read from disk only – no network at runtime.

Leveraged ETFs and FX/commodity CFDs are defined here (``_DERIVATIVES``).
Every instrument has: ticker, name, market, type, currency, region, sector
(GICS-style sector name, see SECTORS; None if unknown) and industry (finer source
classification or None).
"""
from __future__ import annotations

import json
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

DATA_FILE = Path(__file__).with_name("universe_data.json")

# market -> timezone, local trading hours, currency
MARKETS = {
    "SE": {"name": "Stockholm", "tz": "Europe/Stockholm", "open": "09:05", "close": "17:25", "currency": "SEK"},
    "NO": {"name": "Oslo", "tz": "Europe/Oslo", "open": "09:05", "close": "16:15", "currency": "NOK"},
    "DK": {"name": "Köpenhamn", "tz": "Europe/Copenhagen", "open": "09:05", "close": "16:55", "currency": "DKK"},
    "FI": {"name": "Helsingfors", "tz": "Europe/Helsinki", "open": "10:05", "close": "18:25", "currency": "EUR"},
    "DE": {"name": "Frankfurt", "tz": "Europe/Berlin", "open": "09:05", "close": "17:25", "currency": "EUR"},
    "FR": {"name": "Paris", "tz": "Europe/Paris", "open": "09:05", "close": "17:25", "currency": "EUR"},
    "NL": {"name": "Amsterdam", "tz": "Europe/Amsterdam", "open": "09:05", "close": "17:25", "currency": "EUR"},
    "BE": {"name": "Bryssel", "tz": "Europe/Brussels", "open": "09:05", "close": "17:25", "currency": "EUR"},
    "IT": {"name": "Milano", "tz": "Europe/Rome", "open": "09:05", "close": "17:25", "currency": "EUR"},
    "ES": {"name": "Madrid", "tz": "Europe/Madrid", "open": "09:05", "close": "17:25", "currency": "EUR"},
    "CH": {"name": "Zürich", "tz": "Europe/Zurich", "open": "09:05", "close": "17:15", "currency": "CHF"},
    "US": {"name": "New York", "tz": "America/New_York", "open": "09:35", "close": "15:55", "currency": "USD"},
    # FX and commodity futures trade nearly around the clock on weekdays (traded as CFDs)
    "FX": {"name": "Valuta", "tz": "UTC", "open": "00:05", "close": "21:55", "currency": "USD"},
    "CMD": {"name": "Råvaror", "tz": "UTC", "open": "00:05", "close": "21:55", "currency": "USD"},
}

REGIONS = {"SE": "Norden", "NO": "Norden", "DK": "Norden", "FI": "Norden",
           "DE": "Europa", "FR": "Europa", "NL": "Europa", "BE": "Europa", "IT": "Europa",
           "ES": "Europa", "CH": "Europa", "US": "USA",
           "FX": "Valuta", "CMD": "Råvaror"}

# Yahoo suffix per stock market (used by scripts/build_universe.py)
SUFFIXES = {"SE": ".ST", "NO": ".OL", "DK": ".CO", "FI": ".HE", "DE": ".DE", "FR": ".PA",
            "NL": ".AS", "BE": ".BR", "IT": ".MI", "ES": ".MC", "CH": ".SW", "US": ""}

BENCHMARKS = {
    "OMXS30": "^OMX",
    "S&P 500": "^GSPC",
    "Euro Stoxx 50": "^STOXX50E",
}

FX_TICKERS = {"USD": "USDSEK=X", "EUR": "EURSEK=X", "NOK": "NOKSEK=X", "DKK": "DKKSEK=X",
              "CHF": "CHFSEK=X"}

# GICS sectors used in the "sector" field (stocks). Non-stocks use the last three.
SECTORS = ["Communication Services", "Consumer Discretionary", "Consumer Staples", "Energy",
           "Financials", "Health Care", "Industrials", "Information Technology", "Materials",
           "Real Estate", "Utilities", "Leveraged ETF", "Currency", "Commodity"]

# (ticker, name, market[, currency])  – the original hand-picked stocks, always included
_CORE = [
    # Sverige
    ("ABB.ST", "ABB", "SE"), ("ADDT-B.ST", "Addtech", "SE"),
    ("ALFA.ST", "Alfa Laval", "SE"), ("ASSA-B.ST", "Assa Abloy", "SE"),
    ("ATCO-A.ST", "Atlas Copco", "SE"), ("AZN.ST", "AstraZeneca", "SE"),
    ("BOL.ST", "Boliden", "SE"), ("EPI-A.ST", "Epiroc", "SE"),
    ("ERIC-B.ST", "Ericsson", "SE"), ("ESSITY-B.ST", "Essity", "SE"),
    ("EVO.ST", "Evolution", "SE"), ("GETI-B.ST", "Getinge", "SE"),
    ("HEXA-B.ST", "Hexagon", "SE"), ("HM-B.ST", "H&M", "SE"),
    ("INVE-B.ST", "Investor", "SE"), ("LIFCO-B.ST", "Lifco", "SE"),
    ("NDA-SE.ST", "Nordea", "SE"), ("NIBE-B.ST", "NIBE", "SE"),
    ("SAAB-B.ST", "Saab", "SE"), ("SAND.ST", "Sandvik", "SE"),
    ("SEB-A.ST", "SEB", "SE"), ("SHB-A.ST", "Handelsbanken", "SE"),
    ("SKF-B.ST", "SKF", "SE"), ("SWED-A.ST", "Swedbank", "SE"),
    ("TEL2-B.ST", "Tele2", "SE"), ("TELIA.ST", "Telia", "SE"),
    ("VOLV-B.ST", "Volvo", "SE"), ("SINCH.ST", "Sinch", "SE"),
    ("EMBRAC-B.ST", "Embracer", "SE"), ("SBB-B.ST", "SBB", "SE"),
    # Norge, Danmark, Finland
    ("EQNR.OL", "Equinor", "NO"), ("DNB.OL", "DNB", "NO"),
    ("NHY.OL", "Norsk Hydro", "NO"), ("KOG.OL", "Kongsberg Gruppen", "NO"),
    ("NOVO-B.CO", "Novo Nordisk", "DK"), ("DSV.CO", "DSV", "DK"),
    ("VWS.CO", "Vestas", "DK"), ("MAERSK-B.CO", "Maersk", "DK"),
    ("NOKIA.HE", "Nokia", "FI"), ("NESTE.HE", "Neste", "FI"),
    ("KNEBV.HE", "Kone", "FI"),
    # Europa
    ("SAP.DE", "SAP", "DE"), ("SIE.DE", "Siemens", "DE"),
    ("RHM.DE", "Rheinmetall", "DE"), ("ALV.DE", "Allianz", "DE"),
    ("DTE.DE", "Deutsche Telekom", "DE"), ("IFX.DE", "Infineon", "DE"),
    ("MC.PA", "LVMH", "FR"), ("TTE.PA", "TotalEnergies", "FR"),
    ("AIR.PA", "Airbus", "FR"), ("SU.PA", "Schneider Electric", "FR"),
    ("ASML.AS", "ASML", "NL"), ("ADYEN.AS", "Adyen", "NL"),
    # USA
    ("AAPL", "Apple", "US"), ("MSFT", "Microsoft", "US"),
    ("NVDA", "Nvidia", "US"), ("AMZN", "Amazon", "US"),
    ("GOOGL", "Alphabet", "US"), ("META", "Meta", "US"),
    ("TSLA", "Tesla", "US"), ("AVGO", "Broadcom", "US"),
    ("AMD", "AMD", "US"), ("NFLX", "Netflix", "US"),
    ("PLTR", "Palantir", "US"), ("COIN", "Coinbase", "US"),
    ("MSTR", "Strategy (MSTR)", "US"), ("SMCI", "Super Micro", "US"),
    ("CRWD", "CrowdStrike", "US"), ("SHOP", "Shopify", "US"),
    ("UBER", "Uber", "US"), ("JPM", "JPMorgan", "US"),
    ("LLY", "Eli Lilly", "US"), ("XOM", "Exxon Mobil", "US"),
    ("MU", "Micron", "US"), ("ARM", "Arm Holdings", "US"),
    ("HOOD", "Robinhood", "US"), ("RKLB", "Rocket Lab", "US"),
]
CORE_TICKERS = [r[0] for r in _CORE]

# (ticker, name, market, type[, currency])   type: "lev_etf" | "cfd"
_DERIVATIVES = [
    # Hävstångs-ETF:er (USA)
    ("TQQQ", "Nasdaq 100 3x", "US", "lev_etf"), ("SQQQ", "Nasdaq 100 -3x", "US", "lev_etf"),
    ("SOXL", "Halvledare 3x", "US", "lev_etf"), ("SOXS", "Halvledare -3x", "US", "lev_etf"),
    ("UPRO", "S&P 500 3x", "US", "lev_etf"), ("SPXU", "S&P 500 -3x", "US", "lev_etf"),
    # Valuta (pris i quote-valutan, 1 st = 1 enhet basvaluta)
    ("EURUSD=X", "EUR/USD", "FX", "cfd"), ("GBPUSD=X", "GBP/USD", "FX", "cfd"),
    ("AUDUSD=X", "AUD/USD", "FX", "cfd"),
    ("USDSEK=X", "USD/SEK", "FX", "cfd", "SEK"), ("EURSEK=X", "EUR/SEK", "FX", "cfd", "SEK"),
    # Råvaror (terminer, USD per enhet)
    ("GC=F", "Guld", "CMD", "cfd"), ("SI=F", "Silver", "CMD", "cfd"),
    ("PL=F", "Platina", "CMD", "cfd"), ("HG=F", "Koppar", "CMD", "cfd"),
    ("CL=F", "Råolja WTI", "CMD", "cfd"), ("BZ=F", "Råolja Brent", "CMD", "cfd"),
]


def _inst(ticker: str, name: str, market: str, typ: str, currency: str | None = None,
          sector: str | None = None, industry: str | None = None) -> dict:
    return {"ticker": ticker, "name": name, "market": market, "type": typ,
            "currency": currency or MARKETS[market]["currency"], "region": REGIONS[market],
            "sector": sector, "industry": industry}


def load_stock_data(path: Path = DATA_FILE) -> list[dict]:
    """Stocks from universe_data.json (empty list if the file is missing or broken).
    Rows with an unknown market or a currency that does not match the market are skipped."""
    try:
        rows = json.loads(Path(path).read_text(encoding="utf-8")).get("instruments", [])
    except (OSError, ValueError, AttributeError):
        return []
    out = []
    for r in rows if isinstance(rows, list) else []:
        try:
            t, m = str(r["ticker"]), str(r["market"])
            if m not in SUFFIXES or r.get("currency", MARKETS[m]["currency"]) != MARKETS[m]["currency"]:
                continue
            out.append(_inst(t, str(r.get("name") or t), m, "stock", None,
                             r.get("sector") or None, r.get("industry") or None))
        except (KeyError, TypeError):
            continue
    return out


def _build() -> dict[str, dict]:
    extra = {i["ticker"]: i for i in load_stock_data()}
    out: dict[str, dict] = {}
    for t, name, m, *rest in _CORE:  # core keeps its short name; sector comes from the data file
        e = extra.get(t, {})
        out[t] = _inst(t, name, m, "stock", rest[0] if rest else None, e.get("sector"), e.get("industry"))
    for t, i in extra.items():
        out.setdefault(t, i)
    for t, name, m, typ, *rest in _DERIVATIVES:
        sector = "Leveraged ETF" if typ == "lev_etf" else "Currency" if m == "FX" else "Commodity"
        out[t] = _inst(t, name, m, typ, rest[0] if rest else None, sector)
    return out


INSTRUMENTS = _build()


def is_open(market: str, now: datetime | None = None) -> bool:
    m = MARKETS[market]
    local = (now or datetime.now(ZoneInfo("UTC"))).astimezone(ZoneInfo(m["tz"]))
    if local.weekday() >= 5:
        return False
    return time.fromisoformat(m["open"]) <= local.time() <= time.fromisoformat(m["close"])


def open_markets(now: datetime | None = None) -> set[str]:
    return {m for m in MARKETS if is_open(m, now)}
