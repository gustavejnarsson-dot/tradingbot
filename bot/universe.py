"""Tradable instruments and market definitions. Shared by every module."""
from datetime import datetime, time
from zoneinfo import ZoneInfo

# market -> timezone, local trading hours, currency, benchmark index
MARKETS = {
    "SE": {"name": "Stockholm", "tz": "Europe/Stockholm", "open": "09:05", "close": "17:25", "currency": "SEK"},
    "NO": {"name": "Oslo", "tz": "Europe/Oslo", "open": "09:05", "close": "16:15", "currency": "NOK"},
    "DK": {"name": "Köpenhamn", "tz": "Europe/Copenhagen", "open": "09:05", "close": "16:55", "currency": "DKK"},
    "FI": {"name": "Helsingfors", "tz": "Europe/Helsinki", "open": "10:05", "close": "18:25", "currency": "EUR"},
    "DE": {"name": "Frankfurt", "tz": "Europe/Berlin", "open": "09:05", "close": "17:25", "currency": "EUR"},
    "FR": {"name": "Paris", "tz": "Europe/Paris", "open": "09:05", "close": "17:25", "currency": "EUR"},
    "NL": {"name": "Amsterdam", "tz": "Europe/Amsterdam", "open": "09:05", "close": "17:25", "currency": "EUR"},
    "US": {"name": "New York", "tz": "America/New_York", "open": "09:35", "close": "15:55", "currency": "USD"},
    # FX and commodity futures trade nearly around the clock on weekdays (traded as CFDs)
    "FX": {"name": "Valuta", "tz": "UTC", "open": "00:05", "close": "21:55", "currency": "USD"},
    "CMD": {"name": "Råvaror", "tz": "UTC", "open": "00:05", "close": "21:55", "currency": "USD"},
}

REGIONS = {"SE": "Norden", "NO": "Norden", "DK": "Norden", "FI": "Norden",
           "DE": "Europa", "FR": "Europa", "NL": "Europa", "US": "USA",
           "FX": "Valuta", "CMD": "Råvaror"}

BENCHMARKS = {
    "OMXS30": "^OMX",
    "S&P 500": "^GSPC",
    "Euro Stoxx 50": "^STOXX50E",
}

FX_TICKERS = {"USD": "USDSEK=X", "EUR": "EURSEK=X", "NOK": "NOKSEK=X", "DKK": "DKKSEK=X"}

# (ticker, name, market, type[, currency])   type: "stock" | "lev_etf" | "cfd"
_RAW = [
    # Sverige
    ("ABB.ST", "ABB", "SE", "stock"), ("ADDT-B.ST", "Addtech", "SE", "stock"),
    ("ALFA.ST", "Alfa Laval", "SE", "stock"), ("ASSA-B.ST", "Assa Abloy", "SE", "stock"),
    ("ATCO-A.ST", "Atlas Copco", "SE", "stock"), ("AZN.ST", "AstraZeneca", "SE", "stock"),
    ("BOL.ST", "Boliden", "SE", "stock"), ("EPI-A.ST", "Epiroc", "SE", "stock"),
    ("ERIC-B.ST", "Ericsson", "SE", "stock"), ("ESSITY-B.ST", "Essity", "SE", "stock"),
    ("EVO.ST", "Evolution", "SE", "stock"), ("GETI-B.ST", "Getinge", "SE", "stock"),
    ("HEXA-B.ST", "Hexagon", "SE", "stock"), ("HM-B.ST", "H&M", "SE", "stock"),
    ("INVE-B.ST", "Investor", "SE", "stock"), ("LIFCO-B.ST", "Lifco", "SE", "stock"),
    ("NDA-SE.ST", "Nordea", "SE", "stock"), ("NIBE-B.ST", "NIBE", "SE", "stock"),
    ("SAAB-B.ST", "Saab", "SE", "stock"), ("SAND.ST", "Sandvik", "SE", "stock"),
    ("SEB-A.ST", "SEB", "SE", "stock"), ("SHB-A.ST", "Handelsbanken", "SE", "stock"),
    ("SKF-B.ST", "SKF", "SE", "stock"), ("SWED-A.ST", "Swedbank", "SE", "stock"),
    ("TEL2-B.ST", "Tele2", "SE", "stock"), ("TELIA.ST", "Telia", "SE", "stock"),
    ("VOLV-B.ST", "Volvo", "SE", "stock"), ("SINCH.ST", "Sinch", "SE", "stock"),
    ("EMBRAC-B.ST", "Embracer", "SE", "stock"), ("SBB-B.ST", "SBB", "SE", "stock"),
    # Norge, Danmark, Finland
    ("EQNR.OL", "Equinor", "NO", "stock"), ("DNB.OL", "DNB", "NO", "stock"),
    ("NHY.OL", "Norsk Hydro", "NO", "stock"), ("KOG.OL", "Kongsberg Gruppen", "NO", "stock"),
    ("NOVO-B.CO", "Novo Nordisk", "DK", "stock"), ("DSV.CO", "DSV", "DK", "stock"),
    ("VWS.CO", "Vestas", "DK", "stock"), ("MAERSK-B.CO", "Maersk", "DK", "stock"),
    ("NOKIA.HE", "Nokia", "FI", "stock"), ("NESTE.HE", "Neste", "FI", "stock"),
    ("KNEBV.HE", "Kone", "FI", "stock"),
    # Europa
    ("SAP.DE", "SAP", "DE", "stock"), ("SIE.DE", "Siemens", "DE", "stock"),
    ("RHM.DE", "Rheinmetall", "DE", "stock"), ("ALV.DE", "Allianz", "DE", "stock"),
    ("DTE.DE", "Deutsche Telekom", "DE", "stock"), ("IFX.DE", "Infineon", "DE", "stock"),
    ("MC.PA", "LVMH", "FR", "stock"), ("TTE.PA", "TotalEnergies", "FR", "stock"),
    ("AIR.PA", "Airbus", "FR", "stock"), ("SU.PA", "Schneider Electric", "FR", "stock"),
    ("ASML.AS", "ASML", "NL", "stock"), ("ADYEN.AS", "Adyen", "NL", "stock"),
    # USA
    ("AAPL", "Apple", "US", "stock"), ("MSFT", "Microsoft", "US", "stock"),
    ("NVDA", "Nvidia", "US", "stock"), ("AMZN", "Amazon", "US", "stock"),
    ("GOOGL", "Alphabet", "US", "stock"), ("META", "Meta", "US", "stock"),
    ("TSLA", "Tesla", "US", "stock"), ("AVGO", "Broadcom", "US", "stock"),
    ("AMD", "AMD", "US", "stock"), ("NFLX", "Netflix", "US", "stock"),
    ("PLTR", "Palantir", "US", "stock"), ("COIN", "Coinbase", "US", "stock"),
    ("MSTR", "Strategy (MSTR)", "US", "stock"), ("SMCI", "Super Micro", "US", "stock"),
    ("CRWD", "CrowdStrike", "US", "stock"), ("SHOP", "Shopify", "US", "stock"),
    ("UBER", "Uber", "US", "stock"), ("JPM", "JPMorgan", "US", "stock"),
    ("LLY", "Eli Lilly", "US", "stock"), ("XOM", "Exxon Mobil", "US", "stock"),
    ("MU", "Micron", "US", "stock"), ("ARM", "Arm Holdings", "US", "stock"),
    ("HOOD", "Robinhood", "US", "stock"), ("RKLB", "Rocket Lab", "US", "stock"),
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
    ("NG=F", "Naturgas", "CMD", "cfd"),
]

INSTRUMENTS = {
    t: {"ticker": t, "name": n, "market": m, "type": typ,
        "currency": rest[0] if rest else MARKETS[m]["currency"], "region": REGIONS[m]}
    for t, n, m, typ, *rest in _RAW
}


def is_open(market: str, now: datetime | None = None) -> bool:
    m = MARKETS[market]
    local = (now or datetime.now(ZoneInfo("UTC"))).astimezone(ZoneInfo(m["tz"]))
    if local.weekday() >= 5:
        return False
    return time.fromisoformat(m["open"]) <= local.time() <= time.fromisoformat(m["close"])


def open_markets(now: datetime | None = None) -> set[str]:
    return {m for m in MARKETS if is_open(m, now)}
