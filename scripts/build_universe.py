"""Build bot/universe_data.json – the broad, liquidity-filtered stock universe.

Run offline (needs network), review the diff, commit the JSON. The bot itself never
downloads constituent lists; it only reads the committed file.

    .venv/bin/python scripts/build_universe.py            # build + write
    .venv/bin/python scripts/build_universe.py --dry-run  # build, print summary only

Sources (Wikipedia constituent tables, fetched at build time):
- S&P 500                       -> US  (GICS sector + sub-industry)
- STOXX Europe 600              -> SE, NO, DK, FI, DE, FR, NL, BE, IT, ES, CH (ICB supersector)
- OMXS30, OMX Helsinki 25       -> SE, FI (GICS sector)
- Oslo Børs company list        -> NO (GICS industry)
- EXTRA_NORDIC below            -> well-known Stockholm/Helsinki/Copenhagen mid caps that
                                   are not in STOXX 600 (validated like everything else)
- bot.universe core list        -> always kept (held positions, groups, news aliases)
UK (.L, priced in GBp) and Warsaw/Athens/Vienna are skipped on purpose.

Validation per ticker (yfinance, one batched 1y daily download + currency metadata):
- at least MIN_BARS daily closes in the last year and a bar in the last 7 days
- quote currency equals the market's currency
- median daily turnover (close x volume, last year) >= MIN_TURNOVER_SEK
Then the most liquid names are kept per region (CAPS), share-class / cross-listing
duplicates removed (highest turnover kept, core tickers win). Core tickers bypass the
filters (they are only reported if they would fail).
"""
from __future__ import annotations

import argparse
import io
import json
import re
import ssl
import sys
import time
import urllib.request
import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bot.universe import CORE_TICKERS, DATA_FILE, FX_TICKERS, MARKETS, REGIONS, SUFFIXES, _CORE  # noqa: E402

warnings.filterwarnings("ignore")

MIN_BARS = 230
MIN_TURNOVER_SEK = 5e6
# max stocks per region after filtering, most liquid first (core tickers come on top)
CAPS = {"USA": 200, "Europa": 150, "Norden": 140}
WIKI = "https://en.wikipedia.org/wiki/"
UA = {"User-Agent": "trading-bot-universe-builder/1.0 (research script)"}

# ICB supersector (STOXX 600) -> GICS sector
ICB_TO_GICS = {
    "Industrial Goods and Services": "Industrials", "Construction and Materials": "Industrials",
    "Banks": "Financials", "Financial Services": "Financials", "Insurance": "Financials",
    "Healthcare": "Health Care", "Technology": "Information Technology",
    "Utilities": "Utilities", "Real Estate": "Real Estate", "Energy": "Energy",
    "Consumer Products and Services": "Consumer Discretionary", "Travel and Leisure": "Consumer Discretionary",
    "Automobiles and Parts": "Consumer Discretionary", "Retail": "Consumer Discretionary",
    "Food, Beverage and Tobacco": "Consumer Staples", "Personal Care, Drug and Grocery Stores": "Consumer Staples",
    "Basic Resources": "Materials", "Chemicals": "Materials",
    "Telecommunications": "Communication Services", "Media": "Communication Services",
}
# Yahoo's own sector names -> GICS (fallback for tickers without a source sector)
YAHOO_TO_GICS = {
    "Technology": "Information Technology", "Financial Services": "Financials",
    "Healthcare": "Health Care", "Consumer Cyclical": "Consumer Discretionary",
    "Consumer Defensive": "Consumer Staples", "Basic Materials": "Materials",
    "Communication Services": "Communication Services", "Industrials": "Industrials",
    "Energy": "Energy", "Utilities": "Utilities", "Real Estate": "Real Estate",
}
GICS = set(YAHOO_TO_GICS.values())
GICS_FIX = {"Health care": "Health Care", "Information technology": "Information Technology",
            "Consumer discretionary": "Consumer Discretionary", "Consumer staples": "Consumer Staples",
            "Communication services": "Communication Services", "Real estate": "Real Estate",
            "Telecommunication Services": "Communication Services", "Telecommunications": "Communication Services"}

# STOXX 600 "Main listing" (+ country for Euronext) -> market
LISTING = {"Frankfurt Stock Exchange": "DE", "SIX Swiss Exchange": "CH", "Nasdaq Stockholm": "SE",
           "Borsa Italiana": "IT", "Bolsa de Madrid": "ES", "Nasdaq Copenhagen": "DK",
           "Nasdaq Helsinki": "FI"}
EURONEXT_COUNTRY = {"France": "FR", "Netherlands": "NL", "Belgium": "BE", "Norway": "NO"}

# Wikipedia symbol -> Yahoo symbol where they differ
TICKER_FIX = {"MT.PA": "MT.AS", "AKERBP.OL": "AKRBP.OL", "ELEKTA-B.ST": "EKTA-B.ST",
              "SDIPTECH-B.ST": "SDIP-B.ST", "MEDCAP.ST": "MCAP.ST", "HEXPOL-B.ST": "HPOL-B.ST"}
# same company listed on two of our markets: drop the first, keep the second
CROSS_LISTED = {"ABBN.SW": "ABB.ST", "NDA-FI.HE": "NDA-SE.ST", "NDAFI.HE": "NDA-SE.ST"}

EXTRA_NORDIC = {
    "SE": ["HOLM-B", "SCA-B", "SSAB-A", "SKA-B", "NCC-B", "PEAB-B", "JM", "CAST", "FABG", "WALL-B",
           "WIHL", "SAGA-B", "NYF", "LATO-B", "INDU-C", "KINV-B", "TREL-B", "HUSQ-B", "ELUX-B", "AXFO",
           "CLAS-B", "BILL", "SECU-B", "LOOMIS", "AFRY", "SWEC-B", "BEIJ-B", "INDT", "LAGR-B", "NOLA-B",
           "SECT-B", "HPOL-B", "MYCR", "VITR", "BETS-B", "THULE", "DOM", "SOBI", "CAMX", "VOLCAR-B",
           "TRUE-B", "SAVE", "AZA", "EQT", "BURE", "RATO-B", "MTRS", "NCAB", "XVIVO", "BICO", "STOR-B",
           "MTG-B", "BHG", "CIBUS", "PNDX-B", "AAK", "ALIV-SDB", "SAAB-B", "HUFV-A", "ATRLJ-B",
           "SINCH", "EMBRAC-B", "SBB-B", "BALD-B", "ELUX-B", "GRNG", "HEXPOL-B", "INTRUM", "KIND-SDB",
           "LUND-B", "MEDCAP", "NETI-B", "NIBE-B", "OEM-B", "SDIPTECH-B", "SYSR", "TROAX", "VIMIAN",
           "VPLAY-B", "YUBICO", "ACAD", "ARJO-B", "ATT", "BONAV-B", "CATE", "DIOS", "ELEKTA-B", "EVO",
           "FORTNOX", "HMS", "INSTAL", "IPCO", "KAMBI", "MCOV-B", "NEWA-B", "NOBI", "PDX", "RESURS",
           "SCST", "SKIS-B", "SWMA", "TOBII", "WISE"],
    "FI": ["SAMPO", "UPM", "STERV", "WRT1V", "OUT1V", "ORNBV", "METSO", "VALMT", "TIETO", "QTCOM",
           "KOJAMO", "TYRES", "CGCBV", "FSKRS", "NDA-FI", "ELISA", "FORTUM", "KESKOB", "HUH1V", "KCR",
           "MANTA", "TIETO", "OLVAS", "UPONOR", "YIT", "TOKMAN", "PUUILO", "HARVIA", "REG1V", "VALMT",
           "MEKKO", "ALBBV", "INNOFOR", "ANORA", "TAALA", "NOKIA", "NESTE", "KNEBV"],
    "DK": ["NOVO-B", "NSIS-B", "ORSTED", "PNDORA", "GN", "ROCK-B", "JYSK", "SYDB", "TRYG", "RBREW",
           "AMBU-B", "BAVA", "NKT", "ZEAL", "ISS", "DFDS", "NETC", "SCHO", "CHEMM", "ALMB", "TOP",
           "RILBA", "SPNO", "DNORD", "NORDEN", "HLUN-B", "COLO-B", "DEMANT", "GMAB", "CARL-B", "DANSKE",
           "FLS", "MAERSK-B", "DSV", "VWS", "ALK-B", "TRYG", "NTG", "ASTK", "BO", "GUBRA",
           "PAAL-B", "MATAS", "SIM", "FLUG-B", "CBRAIN", "NNIT"],
}


# --------------------------------------------------------------------------- sources

def _ctx() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def wiki_tables(page: str) -> list[pd.DataFrame]:
    url = page if page.startswith("http") else WIKI + page
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), context=_ctx(), timeout=30) as r:
        html = r.read().decode("utf-8")
    return pd.read_html(io.StringIO(html))


def _table(tables: list[pd.DataFrame], *cols: str) -> pd.DataFrame:
    for t in tables:
        names = [str(c) for c in t.columns]
        if all(any(c.lower() in n.lower() for n in names) for c in cols):
            t.columns = names
            return t
    raise RuntimeError(f"no table with columns {cols}")


def _col(t: pd.DataFrame, name: str) -> str:
    return next(c for c in t.columns if name.lower() in c.lower())


def _clean_name(n: str) -> str:
    n = re.sub(r"\[.*?\]|\(.*?\)", "", str(n))
    n = re.sub(r",? (Inc\.?|Corporation|Corp\.?|Company|Co\.|plc|PLC|Ltd\.?|Limited|N\.V\.|NV|S\.A\.|SA|SE|AG|"
               r"ASA|AB|A/S|Oyj|Abp|S\.p\.A\.|SpA|Holdings?|Group|Incorporated|& Co\.?|Holding AG)\b\.?", "", n)
    return re.sub(r"\s+", " ", n).strip(" ,.-") or str(n)


def _yahoo(sym: str, market: str) -> str:
    sym = re.sub(r"^(OSE|OB|CPH|STO|HEL):\s*", "", str(sym).strip()).split()[0:3]
    s = "-".join(sym) if isinstance(sym, list) else sym
    if market == "US":
        return s.replace(".", "-")
    return s + SUFFIXES[market]


def _gics(s) -> str | None:
    if not isinstance(s, str):
        return None
    s = GICS_FIX.get(s.strip(), s.strip())
    return s if s in GICS else None


def candidates() -> list[dict]:
    rows: list[dict] = []

    def add(t, name, market, sector=None, industry=None, src="", key=None):
        t = TICKER_FIX.get(t, t)
        if t in CROSS_LISTED:
            return
        rows.append({"ticker": t, "name": _clean_name(name), "market": market, "sector": sector,
                     "industry": industry if isinstance(industry, str) else None, "source": src,
                     "key": key})

    # S&P 500
    t = _table(wiki_tables("List_of_S%26P_500_companies"), "Symbol", "GICS Sector")
    for _, r in t.iterrows():
        add(_yahoo(r["Symbol"], "US"), r["Security"], "US", _gics(r["GICS Sector"]),
            r[_col(t, "Sub-Industry")], "S&P 500", key=f"cik{r.get('CIK')}")
    # STOXX Europe 600
    t = _table(wiki_tables("STOXX_Europe_600"), "Ticker", "Main listing", "Supersector")
    for _, r in t.iterrows():
        lst, country = str(r["Main listing"]), str(r["Country"])
        m = LISTING.get(lst) or (EURONEXT_COUNTRY.get(country) if lst == "Euronext" else None)
        if not m:
            continue
        sym = str(r["Ticker"]).strip()
        if m == "FI":
            sym = sym.replace(" ", "")  # Helsinki: "KESKO B" -> KESKOB
        add(_yahoo(sym, m), r["Company"], m, ICB_TO_GICS.get(r["Supersector"]), r["Supersector"],
            "STOXX Europe 600", key=f"isin{r.get('ISIN')}")
    # Nordic indices
    for page, m in (("OMX_Stockholm_30", "SE"), ("OMX_Helsinki_25", "FI")):
        t = _table(wiki_tables(page), "Ticker", "Company", "GICS sector")
        for _, r in t.iterrows():
            add(str(r["Ticker"]).strip(), r["Company"], m, _gics(r[_col(t, "GICS sector")]), None, page)
    t = _table(wiki_tables("List_of_companies_listed_on_the_Oslo_Stock_Exchange"), "Company", "Ticker", "GICS")
    for _, r in t.iterrows():
        add(_yahoo(r["Ticker"], "NO"), r["Company"], "NO", None, r[_col(t, "GICS")], "Oslo Børs list")
    for m, syms in EXTRA_NORDIC.items():
        for s in syms:
            add(s + SUFFIXES[m], s, m, None, None, "manual Nordic list")
    return rows


# --------------------------------------------------------------------------- validation

def download(tickers: list[str]) -> pd.DataFrame:
    import yfinance as yf
    frames = []
    for i in range(0, len(tickers), 200):
        chunk = tickers[i:i + 200]
        for attempt in range(3):
            try:
                df = yf.download(chunk, period="1y", interval="1d", auto_adjust=True, progress=False,
                                 group_by="column", threads=True)
                frames.append(df)
                break
            except Exception as e:
                print(f"  download failed ({e}), retrying", file=sys.stderr)
                time.sleep(5 * (attempt + 1))
    return pd.concat(frames, axis=1) if frames else pd.DataFrame()


def quote_meta(tickers: list[str]) -> dict[str, dict]:
    """Quote currency + display name per ticker from Yahoo's chart metadata (no crumb
    needed). Retries with backoff; currency None means unknown (not a mismatch)."""
    import yfinance as yf

    def one(t):
        for attempt in range(4):
            try:
                tk = yf.Ticker(t)
                tk.history(period="5d", raise_errors=True)
                md = tk.history_metadata or {}
                return t, {"currency": md.get("currency"),
                           "name": md.get("shortName") or md.get("longName")}
            except Exception as e:
                if "Rate" not in type(e).__name__ and "429" not in str(e) and attempt >= 1:
                    break  # a real error (delisted etc.), not a rate limit
                time.sleep(3 * 2 ** attempt)
        return t, {"currency": None}
    with ThreadPoolExecutor(max_workers=6) as ex:
        return dict(ex.map(one, tickers))


def yahoo_info(tickers: list[str]) -> dict[str, dict]:
    import yfinance as yf

    def one(t):
        for attempt in range(3):
            try:
                info = yf.Ticker(t).info or {}
                return t, {"sector": YAHOO_TO_GICS.get(info.get("sector")), "industry": info.get("industry"),
                           "name": info.get("shortName") or info.get("longName")}
            except Exception:
                time.sleep(3 * 2 ** attempt)
        return t, {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        return dict(ex.map(one, tickers))


def fx_rates() -> dict[str, float]:
    import yfinance as yf
    df = yf.download(list(FX_TICKERS.values()), period="5d", progress=False, auto_adjust=True)["Close"]
    out = {"SEK": 1.0}
    for c, t in FX_TICKERS.items():
        out[c] = float(df[t].dropna().iloc[-1])
    return out


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", _clean_name(name).lower())


def build(verbose: bool = True) -> dict:
    now = datetime.now(timezone.utc)
    rows = candidates()
    core = {t: (n, m) for t, n, m, *_ in _CORE}
    # merge duplicates of the same ticker: first source wins for name/sector, fill gaps from others
    by_t: dict[str, dict] = {}
    for r in rows:
        if r["market"] not in SUFFIXES:
            continue
        cur = by_t.get(r["ticker"])
        if cur is None:
            by_t[r["ticker"]] = r
        else:
            for k in ("sector", "industry", "key"):
                cur[k] = cur[k] or r[k]
            if cur["source"] == "manual Nordic list":
                cur["name"], cur["source"] = r["name"], r["source"]
    for t, (n, m) in core.items():
        by_t.setdefault(t, {"ticker": t, "name": n, "market": m, "sector": None, "industry": None,
                            "source": "core", "key": None})
        by_t[t]["name"] = n
    tickers = list(by_t)
    print(f"{len(tickers)} candidate tickers from sources", file=sys.stderr)

    t0 = time.time()
    df = download(tickers)
    print(f"daily download {time.time() - t0:.0f}s", file=sys.stderr)
    close, volume = df["Close"], df["Volume"]
    fx = fx_rates()
    recent = pd.Timestamp(now.date() - timedelta(days=7))

    def stats(t):
        c = close[t].dropna() if t in close.columns else pd.Series(dtype=float)
        v = volume[t].reindex(c.index) if t in volume.columns else pd.Series(dtype=float)
        to = (c * v).dropna()
        want = MARKETS[by_t[t]["market"]]["currency"]
        return c, (float(to.median() * fx[want]) if len(to) else 0.0)
    st = {t: stats(t) for t in tickers}

    # currency metadata costs one request per ticker: only ask for the names that can make
    # the cut (enough bars, recent, liquid, within 1.3 x the region cap) + core
    ok = [t for t in tickers if len(st[t][0]) >= MIN_BARS and st[t][1] >= MIN_TURNOVER_SEK
          and pd.Timestamp(st[t][0].index[-1]).tz_localize(None) >= recent]
    ok.sort(key=lambda t: -st[t][1])
    per, ask = {}, []
    for t in ok:
        reg = REGIONS[by_t[t]["market"]]
        per[reg] = per.get(reg, 0) + 1
        if t in core or per[reg] <= CAPS[reg] * 1.3:
            ask.append(t)
    ask += [t for t in core if t not in ask]
    print(f"checking quote currency for {len(ask)} tickers", file=sys.stderr)
    meta = quote_meta(ask)
    unknown = [t for t in ask if not meta.get(t, {}).get("currency")]
    if len(unknown) > 0.05 * max(1, len(ask)):
        raise SystemExit(f"currency unknown for {len(unknown)}/{len(ask)} tickers "
                         "(Yahoo rate limit?) – try again later")
    asked = set(ask)

    kept, dropped = [], {}
    for t in tickers:
        r = by_t[t]
        want = MARKETS[r["market"]]["currency"]
        cur = meta.get(t, {}).get("currency")
        c, turnover = st[t]
        why = None
        if len(c) < MIN_BARS:
            why = f"only {len(c)} bars"
        elif pd.Timestamp(c.index[-1]).tz_localize(None) < recent:
            why = f"stale (last {c.index[-1]:%Y-%m-%d})"
        elif not turnover >= MIN_TURNOVER_SEK:
            why = f"turnover {turnover / 1e6:.1f}M SEK"
        elif t not in asked:
            why = f"below {REGIONS[r['market']]} cap ({turnover / 1e6:.1f}M SEK)"
        elif cur is None:
            why = "currency unknown"
        elif cur != want:
            why = f"currency {cur} != {want}"
        if why and t not in core:
            dropped[t] = why
            continue
        if why:
            print(f"  core ticker {t} would fail: {why} (kept)", file=sys.stderr)
        r = dict(r, currency=want, turnover_msek=round(turnover / 1e6, 1))
        kept.append(r)

    # duplicates: share classes (same CIK/ISIN-less name) and cross-listings, keep core/most liquid
    kept.sort(key=lambda r: (r["ticker"] not in core, -r["turnover_msek"]))
    seen: dict[str, str] = {}
    uniq = []
    for r in kept:
        keys = set() if r["source"] == "manual Nordic list" else {r["market"] + ":" + _norm(r["name"])}
        if r.get("key") and "nan" not in r["key"]:
            keys.add(r["key"])
        hit = next((seen[k] for k in keys if k in seen), None)
        if hit and r["ticker"] not in core:
            dropped[r["ticker"]] = f"duplicate of {hit}"
            continue
        for k in keys:
            seen.setdefault(k, r["ticker"])
        uniq.append(r)

    # caps per region
    final, n_region = [], {}
    for r in uniq:
        reg = REGIONS[r["market"]]
        if r["ticker"] not in core and n_region.get(reg, 0) >= CAPS[reg]:
            dropped[r["ticker"]] = f"below {reg} cap ({r['turnover_msek']}M SEK)"
            continue
        n_region[reg] = n_region.get(reg, 0) + 1
        final.append(r)

    # fill missing sectors from the previous build, then from Yahoo
    try:
        prev = {i["ticker"]: i for i in json.loads(DATA_FILE.read_text())["instruments"]}
    except Exception:
        prev = {}
    for r in final:
        p = prev.get(r["ticker"], {})
        r["sector"] = r["sector"] or p.get("sector")
        r["industry"] = r["industry"] or p.get("industry")
    need = [r["ticker"] for r in final if not r["sector"]]
    info = yahoo_info(need) if need else {}
    for r in final:
        i = info.get(r["ticker"], {})
        r["sector"] = r["sector"] or i.get("sector")
        r["industry"] = r["industry"] or i.get("industry")
        name = meta.get(r["ticker"], {}).get("name") or i.get("name")
        if r["source"] == "manual Nordic list" and name:
            r["name"] = _clean_name(name)

    # possible cross-listings left for manual review (same first name word on two markets)
    first: dict[str, list[str]] = {}
    for r in final:
        w = _norm(r["name"].split(" ")[0]) if r["name"] else ""
        if len(w) >= 4:
            first.setdefault(w, []).append(r["ticker"])
    for w, ts in first.items():
        if len({by_t[t]["market"] for t in ts}) > 1:
            print(f"  review possible duplicate: {w}: {', '.join(ts)}", file=sys.stderr)

    missing = [r["ticker"] for r in final if not r["sector"]]
    if missing:
        print(f"  no sector for {len(missing)}: {', '.join(missing)}", file=sys.stderr)

    order = list(MARKETS)
    final.sort(key=lambda r: (order.index(r["market"]), -r["turnover_msek"]))
    out = {
        "generated": now.isoformat(timespec="seconds"),
        "generator": "scripts/build_universe.py",
        "filters": {"min_bars_1y": MIN_BARS, "min_median_turnover_sek": MIN_TURNOVER_SEK,
                    "caps_per_region": CAPS, "fx_used": {k: round(v, 4) for k, v in fx.items()}},
        "instruments": [{k: r[k] for k in ("ticker", "name", "market", "currency", "sector", "industry",
                                           "turnover_msek", "source")} for r in final],
    }
    if verbose:
        counts = pd.Series([r["market"] for r in final]).value_counts()
        print("kept per market:\n" + counts.to_string(), file=sys.stderr)
        print(f"total {len(final)}; dropped {len(dropped)}", file=sys.stderr)
        reasons = pd.Series([w.split(" ")[0] for w in dropped.values()]).value_counts()
        print("drop reasons:\n" + reasons.to_string(), file=sys.stderr)
        out["dropped"] = dict(sorted(dropped.items()))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--dropped", help="also write the dropped tickers + reasons to this file")
    args = ap.parse_args()
    out = build()
    dropped = out.pop("dropped", {})
    if args.dropped:
        Path(args.dropped).write_text(json.dumps(dropped, indent=1, ensure_ascii=False))
    if args.dry_run:
        return 0
    DATA_FILE.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {DATA_FILE.relative_to(ROOT)} ({len(out['instruments'])} stocks)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
