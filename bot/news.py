"""News fetching + cached sentiment signals.

Contract (SPEC.md):
    update_news(cfg, now) -> {"signals": {ticker: {"score", "confidence", "summary"}},
                              "macro": {"score", "summary"}}

The trading cycle only fetches headlines (yfinance ``Ticker.news`` + RSS) into
data/news_pending.json and returns cached, time-decayed signals from data/news.json.
No LLM API is called here: a scheduled Claude Code routine (see NEWS_ROUTINE.md)
analyses pending items and applies the result with the CLI:

    python -m bot.news pending              # list pending items + relevant instruments
    python -m bot.news find <text>          # look up any universe ticker by name/ticker/sector
    python -m bot.news schema               # analysis file schema + example
    python -m bot.news apply analysis.json  # validate + merge into news.json

The universe has ~500 instruments, so per-ticker yfinance news is only fetched for a
watch list: held positions + the strongest candidates of the previous cycle
(data/signals.json ``top``), plus the macro RSS feeds.
"""
from __future__ import annotations

import hashlib
import json
import re
import ssl
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from bot.config import DATA_DIR, log
from bot.universe import CORE_TICKERS, INSTRUMENTS

NEWS_PATH = DATA_DIR / "news.json"
PENDING_PATH = DATA_DIR / "news_pending.json"
STATE_PATH = DATA_DIR / "state.json"        # read-only: held positions
SIGNALS_PATH = DATA_DIR / "signals.json"    # read-only: previous cycle's top candidates
WATCH_TOP_N = 40            # per-ticker news for this many top |score| candidates
MAX_WATCH = 60              # hard cap on per-ticker yfinance news requests per fetch
MAX_STORED_ITEMS = 300
MAX_AGE_DAYS = 3
MIN_DECAY = 0.05            # drop signals whose decay factor fell below this
NEW_WEIGHT = 1.0            # weight of a fresh signal when merging
OLD_WEIGHT = 0.5            # base weight of the (decayed) existing signal
PER_TICKER_CAP = 4          # max items per ticker in the first pass of a batch
MAX_PENDING = 100           # queue cap (the routine analyses the whole queue in one go)
FETCH_EVERY_MINUTES = 30
DUP_JACCARD = 0.6           # titles sharing this much of their words are the same story

# Verified working 2026-12-04 (dead ones dropped: Reuters, Yahoo rssindex, Placera,
# Affärsvärlden, Omni, SvD, Cision, Nasdaq; WSJ/MarketWatch-pulse feeds are stale).
RSS_FEEDS = {
    "CNBC Top News": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",
    "CNBC Markets": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258",
    "CNBC Europe": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=19794221",
    "CNBC Tech": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=19854910",
    "MarketWatch": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
    "Investing.com Stocks": "https://www.investing.com/rss/news_25.rss",
    "Investing.com Economy": "https://www.investing.com/rss/news_14.rss",
    "FT Markets": "https://www.ft.com/markets?format=rss",
    "Seeking Alpha": "https://seekingalpha.com/market_currents.xml",
    "Dagens Industri": "https://www.di.se/rss",
    "Federal Reserve": "https://www.federalreserve.gov/feeds/press_all.xml",
    "ECB": "https://www.ecb.europa.eu/rss/press.html",
    "Riksbanken": "https://www.riksbank.se/sv/rss/pressmeddelanden/",
}
_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


# --------------------------------------------------------------------------- utils

def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _parse_time(val) -> datetime | None:
    if val is None or val == "":
        return None
    try:
        if isinstance(val, (int, float)):
            return datetime.fromtimestamp(float(val), tz=timezone.utc)
        s = str(val).strip()
        try:
            return _utc(datetime.fromisoformat(s.replace("Z", "+00:00")))
        except ValueError:
            return _utc(parsedate_to_datetime(s))
    except Exception:
        return None


def _norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9åäö]+", " ", title.lower()).strip()


def _item_id(link: str, title: str) -> str:
    key = (link or "").split("?")[0].rstrip("/") or _norm_title(title)
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def _title_key(title: str) -> str:
    return hashlib.sha1(_norm_title(title).encode()).hexdigest()[:16]


def _clean(text, limit: int) -> str:
    text = re.sub(r"<[^>]+>", " ", str(text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def _clamp(x, lo: float, hi: float) -> float:
    try:
        return max(lo, min(hi, float(x)))
    except (TypeError, ValueError):
        return 0.0


def _decay(updated: str | None, now: datetime, half_life_h: float) -> float:
    t = _parse_time(updated)
    if t is None:
        return 0.0
    age_h = max(0.0, (now - t).total_seconds() / 3600)
    return 0.5 ** (age_h / max(half_life_h, 1e-6))


# --------------------------------------------------------------------------- state

def _empty_state() -> dict:
    return {"last_analysis": None, "macro": {"score": 0.0, "summary": ""},
            "signals": {}, "items": []}


def _load_state() -> dict:
    try:
        state = json.loads(NEWS_PATH.read_text())
        base = _empty_state()
        base.update({k: v for k, v in state.items() if v is not None or k == "last_analysis"})
        return base
    except FileNotFoundError:
        return _empty_state()
    except Exception as e:
        log(f"news: could not read {NEWS_PATH.name} ({e}); starting fresh")
        return _empty_state()


def _decayed_output(state: dict, now: datetime, half_life_h: float) -> dict:
    """Return the contract dict: cached signals with exponential decay on score."""
    signals = {}
    for t, s in (state.get("signals") or {}).items():
        d = _decay(s.get("updated"), now, half_life_h)
        if d < MIN_DECAY:
            continue
        signals[t] = {"score": round(_clamp(s.get("score"), -1, 1) * d, 4),
                      "confidence": round(_clamp(s.get("confidence"), 0, 1), 4),
                      "summary": s.get("summary", "")}
    macro = state.get("macro") or {}
    md = _decay(macro.get("updated") or state.get("last_analysis"), now, half_life_h)
    out_macro = {"score": round(_clamp(macro.get("score"), -1, 1) * md, 4) if md >= MIN_DECAY else 0.0,
                 "summary": macro.get("summary", "") if md >= MIN_DECAY else ""}
    return {"signals": signals, "macro": out_macro}


# --------------------------------------------------------------------------- fetching

def _yf_item(raw: dict, ticker: str) -> dict | None:
    """Parse one yfinance news entry (new nested 'content' shape or legacy flat shape)."""
    if not isinstance(raw, dict):
        return None
    c = raw.get("content") if isinstance(raw.get("content"), dict) else raw
    title = c.get("title") or raw.get("title")
    if not title:
        return None
    link = ""
    for key in ("canonicalUrl", "clickThroughUrl"):
        v = c.get(key)
        if isinstance(v, dict) and v.get("url"):
            link = v["url"]
            break
    link = link or c.get("link") or raw.get("link") or c.get("previewUrl") or ""
    prov = c.get("provider")
    publisher = (prov.get("displayName") if isinstance(prov, dict) else None) \
        or c.get("publisher") or raw.get("publisher") or "Yahoo Finance"
    published = _parse_time(c.get("pubDate") or c.get("displayTime")
                            or raw.get("providerPublishTime"))
    return {"title": _clean(title, 300), "summary": _clean(c.get("summary") or c.get("description"), 400),
            "link": link, "publisher": publisher, "published": published,
            "source": "yfinance", "hint": [ticker]}


def _fetch_yf(ticker: str) -> list[dict]:
    import yfinance as yf
    try:
        news = yf.Ticker(ticker).news or []
    except Exception as e:
        log(f"news: yfinance news failed for {ticker}: {type(e).__name__}: {e}")
        return []
    out = []
    for raw in news if isinstance(news, list) else []:
        try:
            it = _yf_item(raw, ticker)
            if it:
                out.append(it)
        except Exception:
            continue
    return out


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _fetch_rss(name: str, url: str) -> list[dict]:
    import feedparser
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=15, context=_ssl_context()) as r:
            feed = feedparser.parse(r.read())
    except Exception as e:
        log(f"news: RSS {name} failed: {type(e).__name__}: {e}")
        return []
    out = []
    for e in feed.entries:
        title = e.get("title")
        if not title:
            continue
        published = _parse_time(e.get("published") or e.get("updated"))
        if published is None and e.get("published_parsed"):
            try:
                published = datetime(*e.published_parsed[:6], tzinfo=timezone.utc)
            except Exception:
                published = None
        out.append({"title": _clean(title, 300), "summary": _clean(e.get("summary"), 400),
                    "link": e.get("link", ""), "publisher": name, "published": published,
                    "source": name, "hint": []})
    return out


def _read_json(path) -> dict:
    try:
        d = json.loads(path.read_text())
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def held_tickers() -> list[str]:
    return [t for t in (_read_json(STATE_PATH).get("positions") or {}) if t in INSTRUMENTS]


def watch_tickers(top_n: int = WATCH_TOP_N) -> list[str]:
    """Tickers that get per-ticker yfinance news: held positions first, then the previous
    cycle's top candidates by |score| (data/signals.json). Falls back to the core stocks
    if there is no signals file yet."""
    top = _read_json(SIGNALS_PATH).get("top") or []
    ranked = sorted((r for r in top if isinstance(r, dict) and r.get("ticker") in INSTRUMENTS),
                    key=lambda r: -abs(_clamp(r.get("score"), -1, 1)))
    cands = [r["ticker"] for r in ranked[:top_n]] or CORE_TICKERS
    return list(dict.fromkeys(held_tickers() + cands))[:MAX_WATCH]


def fetch_headlines(now: datetime) -> tuple[list[dict], dict[str, int]]:
    """Fetch, dedupe and age-filter headlines (watch-list tickers + RSS feeds).
    Returns (items, per-source counts)."""
    jobs = [("yf", t) for t in watch_tickers()] + [("rss", n) for n in RSS_FEEDS]
    results: list[tuple[str, list[dict]]] = []

    def run(job):
        kind, key = job
        try:
            return ("yfinance" if kind == "yf" else key,
                    _fetch_yf(key) if kind == "yf" else _fetch_rss(key, RSS_FEEDS[key]))
        except Exception as e:
            log(f"news: fetch {key} failed: {e}")
            return (key, [])

    with ThreadPoolExecutor(max_workers=12) as ex:
        results = list(ex.map(run, jobs))

    counts: dict[str, int] = {}
    cutoff = now - timedelta(days=MAX_AGE_DAYS)
    by_id: dict[str, dict] = {}
    title_to_id: dict[str, str] = {}
    for src, items in results:
        counts[src] = counts.get(src, 0) + len(items)
        for it in items:
            pub = it["published"]
            if pub is not None and (pub < cutoff or pub > now + timedelta(hours=1)):
                continue
            iid = _item_id(it["link"], it["title"])
            tk = _title_key(it["title"])
            existing = by_id.get(iid) or by_id.get(title_to_id.get(tk, ""))
            if existing:
                for h in it["hint"]:
                    if h not in existing["hint"]:
                        existing["hint"].append(h)
                continue
            it["id"] = iid
            it["published"] = (pub or now).isoformat()
            by_id[iid] = it
            title_to_id[tk] = iid
    items = sorted(by_id.values(), key=lambda x: x["published"], reverse=True)
    return items, counts


def _select_batch(new_items: list[dict], limit: int) -> list[dict]:
    """Better publishers and newest first, but cap items per hinted ticker so one name
    cannot hog the batch."""
    new_items = sorted(new_items, key=lambda x: (_tier(x), -_ts(x.get("published"))))
    chosen, per = [], {}
    for it in new_items:
        key = it["hint"][0] if it["hint"] else "_macro"
        if per.get(key, 0) < PER_TICKER_CAP:
            chosen.append(it)
            per[key] = per.get(key, 0) + 1
        if len(chosen) >= limit:
            return chosen
    ids = {i["id"] for i in chosen}
    for it in new_items:
        if len(chosen) >= limit:
            break
        if it["id"] not in ids:
            chosen.append(it)
    return chosen


# --------------------------------------------------------------------------- relevance filter
# Cheap heuristics that keep the routine's input small: drop listicles / valuation spam,
# items that mention neither a listed instrument nor anything macro, and near-duplicate
# stories from several publishers.

_NOISE_RE = re.compile("|".join([
    r"\bzacks (rank|analyst blog)\b", r"\bstrong (buy|sell) stocks\b", r"\b(bull|bear) of the day\b",
    r"\btop analyst reports\b", r"\b(is|are) (it|they|\w+( \w+)? stocks?) (a )?(buy|sell)\b",
    r"\bbuy,? sell,? or hold\b", r"\bshould you (buy|sell)\b", r"\bbetter buy\b",
    r"\btoo late to buy\b", r"\bcheap enough to buy\b", r"\btime to buy\b",
    r"\bstocks? to (buy|watch|own|hold)\b", r"^prediction:", r"\bcould (soar|double|triple)\b",
    r"\bonce-in-a-\w+\b", r"\$[\d,.]+k? investment\b", r"\b(millionaire|retire(ment|e)?|social security)\b",
    r"\bdividend (stocks|etfs?)\b", r"\bhigh-yield\b",
    r"\b(\d+|two|three|four|five|six|seven|eight|nine|ten) [\w&\-' ]{0,30}(stocks|etfs|shares)\b",
    r"\b(undervalued|overvalued|fair value|intrinsic value|discount to cash flow)\b",
    r"\bbased on future cash flow\b", r"\bnarrative\b", r"\bearnings call transcript\b",
    r"\b(she|her|he's|i'm|my|i prefer)\b", r"\b\d{2}-year-old\b", r"\bstocking-stuffer\b",
    r"\bdividend yield\b", r"\bwhat (changed|is driving)\b", r"\bdoes the chart agree\b", r"\bscare you\b",
]), re.I)

_MACRO_RE = re.compile("|".join([
    r"\bfed\b", r"\bfomc\b", r"\bpowell\b", r"\becb\b", r"\blagarde\b", r"\briksbank", r"\bcentral bank",
    r"\binterest rates?\b", r"\brate (cut|hike)s?\b", r"\binflation\b", r"\bcpi\b", r"\bpce\b", r"\bppi\b",
    r"\bjobs?\b", r"\bpayrolls?\b", r"\bunemployment\b", r"\bjobless\b", r"\blayoffs?\b", r"\bgdp\b",
    r"\brecession\b", r"\bpmi\b", r"\bretail sales\b", r"\byields?\b", r"\btreasur(y|ies)\b", r"\bbonds?\b",
    r"\btariffs?\b", r"\btrade (war|deal|talks)\b", r"\bsanctions?\b", r"\bstock market\b", r"\bwall street\b",
    r"\bs&p\b", r"\bnasdaq\b", r"\bdow\b", r"\bstoxx\b", r"\bftse\b", r"\bdax\b", r"\bomx", r"\bfutures\b",
    r"\bsell-?off\b", r"\b(stocks|markets|equities|shares) (rise|fall|rally|slide|tumble|drop|climb|gain|sink|jump|open|close|end)",
    r"\bmarket (sell-?off|rally|turmoil|crash|rout)\b", r"\bglobal markets\b",
    r"\bbitcoin\b", r"\bcrypto", r"\bchina\b", r"\btrump\b", r"\bwar\b", r"\bukraine\b", r"\brussia\b",
    r"\bisrael\b", r"\biran\b", r"\bopec\b", r"\boil\b", r"\bcrude\b", r"\bbrent\b", r"\bwti\b",
    r"\bnatural gas\b", r"\blng\b", r"\bgold\b", r"\bsilver\b", r"\bcopper\b", r"\bplatinum\b",
    r"(?<!-)\bdollar\b", r"\beuro\b", r"\bsterling\b", r"\bpound\b", r"\byen\b", r"\bkrona\b", r"\bcurrenc",
    r"\bsemiconductors?\b", r"\bchips?\b", r"\bchipmakers?\b", r"\bai (stocks|bubble|spending|capex)\b",
    r"\bbanks\b", r"\bdefen[cs]e (stocks|spending)\b", r"\bshutdown\b", r"\bdeficit\b", r"\belection\b",
    # Swedish
    r"\bräntan?\b", r"\bstyrräntan?\b", r"\bkpi\b", r"\bbörsen\b", r"\bstockholmsbörsen\b", r"\bkronan\b",
    r"\bjobb", r"\binflationen\b", r"\bkonjunktur", r"\barbetslöshet", r"\bolj", r"\bhormuz",
    r"\bbessent\b", r"\btullar\b", r"\bränte",
]), re.I)

# extra names per ticker (the instrument name and the bare ticker symbol are always used)
_ALIASES = {
    "ATCO-A.ST": ["Atlas Copco"], "INVE-B.ST": ["Investor AB"], "EVO.ST": ["Evolution AB", "Evolution Gaming"],
    "HM-B.ST": ["H&M", "Hennes"], "SBB-B.ST": ["SBB", "Samhällsbyggnadsbolaget"], "NHY.OL": ["Norsk Hydro"],
    "KOG.OL": ["Kongsberg"], "NOVO-B.CO": ["Novo Nordisk", "Novo", "Wegovy", "Ozempic"],
    "MAERSK-B.CO": ["Maersk"], "DTE.DE": ["Deutsche Telekom", "T-Mobile"], "TTE.PA": ["TotalEnergies"],
    "SU.PA": ["Schneider Electric"], "MC.PA": ["LVMH"], "GOOGL": ["Alphabet", "Google", "Waymo"],
    "AMZN": ["Amazon", "AWS"], "TSLA": ["Tesla", "Musk"], "NVDA": ["Nvidia", "Jensen Huang", "Huang"],
    "MSTR": ["MicroStrategy", "Saylor"], "SMCI": ["Super Micro", "Supermicro"], "JPM": ["JPMorgan", "JP Morgan",
    "J.P. Morgan", "Jamie Dimon"], "LLY": ["Eli Lilly", "Lilly", "Zepbound", "Mounjaro"], "XOM": ["Exxon", "ExxonMobil"],
    "ARM": ["Arm Holdings"], "META": ["Meta Platforms", "Facebook", "Instagram", "Zuckerberg"],
    "AAPL": ["Apple", "iPhone"], "MSFT": ["Microsoft", "OpenAI"], "MU": ["Micron"], "COIN": ["Coinbase"],
    "HOOD": ["Robinhood"], "RKLB": ["Rocket Lab"], "CRWD": ["CrowdStrike"], "SHOP": ["Shopify"],
    "AVGO": ["Broadcom"], "NFLX": ["Netflix"], "PLTR": ["Palantir"], "UBER": ["Uber"], "AMD": ["AMD"],
}
_GENERIC_NAMES = {"Investor", "Evolution", "Strategy (MSTR)", "Arm Holdings", "Volvo"}


# Names of the broad universe that are ordinary words: only matched via their ticker symbol.
_COMMON_WORDS = {"Target", "Ball", "Visa", "Block", "Match", "Progressive", "Southern", "General", "Public",
                 "Equity", "Fox", "Gap", "Best", "Global", "Republic", "Snap", "Ross", "Dollar", "Discover",
                 "Orange", "Universal", "Key", "Regions", "Citizens", "Pool", "Mosaic", "Constellation",
                 "Crown", "Edison", "Henry", "Carrier", "Charter", "Dover", "Otis", "Travelers", "Unum",
                 "American", "First", "United", "National", "International", "Digital", "Realty",
                 "Mid", "Norsk", "Svenska", "Investor", "Bure", "Wise", "Royal", "Bavarian", "Nordic",
                 "Aker", "Subsea", "Protector", "Booking", "Apollo", "Ares", "Simon", "Prudential",
                 "Principal", "Mid-America", "Union", "Kinder", "Stanley", "Church", "Hartford", "Fair"}


def _build_alias_res() -> tuple[re.Pattern, re.Pattern, re.Pattern]:
    """(core names, case-insensitive; core bare ticker symbols, case-sensitive;
    broad-universe names + $TICKER / (TICKER) symbols, case-sensitive)."""
    names, symbols, broad = {"Volvo"}, set(), set()
    core = set(CORE_TICKERS) | {t for t, i in INSTRUMENTS.items() if i["type"] != "stock"}
    for t, inst in INSTRUMENTS.items():
        base = t.split(".")[0].split("=")[0]
        if t not in core:
            n = inst["name"]
            if len(n) >= 4 and n not in _COMMON_WORDS and n.split(" ")[0] not in _COMMON_WORDS:
                broad.add(re.escape(n))
            if inst["type"] != "cfd":
                broad.update({r"\$" + re.escape(base), r"\(" + re.escape(base) + r"\)"})
            continue
        if inst["type"] == "stock" and inst["name"] not in _GENERIC_NAMES:
            names.add(re.escape(inst["name"]))
        names.update(re.escape(a) for a in _ALIASES.get(t, []))
        if inst["type"] != "cfd" and len(base) >= 3:
            symbols.update({re.escape(base), re.escape(base.split("-")[0]) if len(base.split("-")[0]) >= 3 else ""})
    symbols.discard("")
    symbols.update({"Arm", "Meta"})  # short names that are only safe case-sensitively

    def rx(words, flags=0):
        return re.compile(r"(?<![\w&])(" + "|".join(sorted(words, key=len, reverse=True)) + r")(?![\w&])", flags)
    broad_rx = re.compile(r"(?<![\w&$])(" + "|".join(sorted(broad, key=len, reverse=True)) + r")(?![\w&])") \
        if broad else re.compile(r"(?!x)x")
    return rx(names, re.I), rx(symbols), broad_rx


_NAME_RE, _SYMBOL_RE, _BROAD_RE = _build_alias_res()
_STOP = set("a an the and or of to in on for at by with from as is are be its it this that after "
            "amid over new says say said will could may why how what stock stocks shares".split())
_LOW_TIER = {"motley fool", "zacks", "simply wall st.", "24/7 wall st.", "tikr", "trefis", "gurufocus.com",
             "marketbeat", "benzinga", "stocktwits", "investorplace", "insider monkey", "benzinga predictions"}
_HIGH_TIER = {"reuters", "bloomberg", "the wall street journal", "barrons.com", "financial times", "ft markets",
              "cnbc", "cnbc top news", "cnbc markets", "cnbc europe", "cnbc tech", "marketwatch",
              "dagens industri", "mt newswires", "investing.com", "investing.com stocks",
              "investing.com economy", "federal reserve", "ecb", "riksbanken", "investor's business daily",
              "associated press finance", "seeking alpha"}
_CENTRAL_BANKS = {"Federal Reserve", "ECB", "Riksbanken"}


def _tier(it: dict) -> int:
    pub = (it.get("publisher") or "").lower()
    return 0 if pub in _HIGH_TIER else 2 if pub in _LOW_TIER else 1


def _text(it: dict) -> str:
    return f"{it.get('title', '')} {it.get('summary', '')}"


def is_noise(it: dict) -> bool:
    """True for listicles / valuation spam / personal finance pieces (title-based)."""
    return bool(_NOISE_RE.search(it.get("title", "")))


def is_relevant(it: dict) -> bool:
    """Mentions a listed instrument or something macro (title + summary), or comes from a
    central bank feed."""
    if it.get("source") in _CENTRAL_BANKS or it.get("publisher") in _CENTRAL_BANKS:
        return True
    # low-quality publishers pad summaries with boilerplate, so only their title counts
    text = it.get("title", "") if _tier(it) == 2 else _text(it)
    return bool(_NAME_RE.search(text) or _SYMBOL_RE.search(text) or _BROAD_RE.search(text)
                or _MACRO_RE.search(text))


def _words(title: str) -> set[str]:
    return {w for w in _norm_title(title).split() if w not in _STOP and len(w) > 1}


def filter_items(items: list[dict]) -> tuple[list[dict], dict[str, int]]:
    """Drop noise, irrelevant items and near-duplicate stories (keeping the best publisher
    and merging hints). Returns (kept, counts of what was dropped)."""
    dropped = {"noise": 0, "irrelevant": 0, "duplicate": 0}
    cands = []
    for it in items:
        if is_noise(it):
            dropped["noise"] += 1
        elif not is_relevant(it):
            dropped["irrelevant"] += 1
        else:
            cands.append(it)
    cands.sort(key=lambda x: (_tier(x), -_ts(x.get("published"))))
    kept: list[tuple[set[str], dict]] = []
    for it in cands:
        w = _words(it.get("title", ""))
        dup = None
        for kw, k in kept:
            inter = len(w & kw)
            if inter >= 4 and inter / max(1, len(w | kw)) >= DUP_JACCARD:
                dup = k
                break
        if dup is not None:
            hints = dup.setdefault("hint", [])
            hints.extend(h for h in it.get("hint") or [] if h not in hints)
            dropped["duplicate"] += 1
        else:
            kept.append((w, it))
    return [k for _, k in kept], dropped


def _ts(val) -> float:
    t = _parse_time(val)
    return t.timestamp() if t else 0.0


# --------------------------------------------------------------------------- pending queue

def _empty_pending() -> dict:
    return {"last_fetch": None, "items": []}


def _load_pending() -> dict:
    try:
        p = json.loads(PENDING_PATH.read_text())
        if not isinstance(p, dict) or not isinstance(p.get("items"), list):
            raise ValueError("bad format")
        return {"last_fetch": p.get("last_fetch"), "items": p["items"]}
    except FileNotFoundError:
        return _empty_pending()
    except Exception as e:
        log(f"news: could not read {PENDING_PATH.name} ({e}); starting fresh")
        return _empty_pending()


def _save_json(path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1))
    tmp.replace(path)


def _analyzed_ids(state: dict) -> set[str]:
    return set((state.get("analyzed_ids") or {}).keys()) | {i.get("id") for i in state.get("items", [])}


def refresh_pending(now: datetime, state: dict) -> dict:
    """Fetch headlines and rebuild the pending queue (unanalysed, <=3 days, fair cap)."""
    items, counts = fetch_headlines(now)
    done = _analyzed_ids(state)
    pending = _load_pending()
    cutoff = (now - timedelta(days=MAX_AGE_DAYS)).isoformat()
    by_id = {}
    for it in pending["items"]:
        if isinstance(it, dict) and it.get("id") and it["id"] not in done \
                and (it.get("published") or "") >= cutoff:
            by_id[it["id"]] = it
    added = 0
    for it in items:
        if it["id"] in done:
            continue
        if it["id"] in by_id:
            hints = by_id[it["id"]].setdefault("hint", [])
            hints.extend(h for h in it["hint"] if h not in hints)
            continue
        by_id[it["id"]] = {k: it[k] for k in ("id", "title", "summary", "link", "publisher",
                                              "published", "source", "hint")}
        added += 1
    useful, dropped = filter_items(list(by_id.values()))
    kept = _select_batch(useful, MAX_PENDING)
    kept.sort(key=lambda x: x.get("published") or "", reverse=True)
    out = {"last_fetch": now.isoformat(), "items": kept}
    _save_json(PENDING_PATH, out)
    log("news: headlines " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
        + f" -> {len(items)} unique, {added} new; dropped "
        + ", ".join(f"{v} {k}" for k, v in dropped.items()) + f"; {len(kept)} pending")
    return out


# --------------------------------------------------------------------------- analysis file

_TICKER_DESC = ("a ticker from the universe (bot.universe.INSTRUMENTS, e.g. 'NVDA', 'VOLV-B.ST'); "
                "`python -m bot.news find <name>` looks one up")
# lenient lookup: upper-case and suffix-less forms ("volv-b.st", "VOLCAR-B") -> universe ticker
_BY_UPPER = {t.upper(): t for t in INSTRUMENTS}
_bases: dict[str, list[str]] = {}
for _t in INSTRUMENTS:
    _bases.setdefault(_t.upper().split(".")[0], []).append(_t)
_BY_BASE = {b: ts[0] for b, ts in _bases.items() if len(ts) == 1}


def resolve_ticker(tk) -> str | None:
    """Universe ticker for `tk` (exact, case-insensitive or unique suffix-less match) or None."""
    if not isinstance(tk, str) or not tk.strip():
        return None
    tk = tk.strip()
    if tk in INSTRUMENTS:
        return tk
    u = tk.upper()
    return _BY_UPPER.get(u) or _BY_BASE.get(u)

ANALYSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "ticker": {"anyOf": [{"type": "string", "description": _TICKER_DESC}, {"type": "null"}]},
                "score": {"type": "number", "description": "-1..1 expected price impact next 1-5 days"},
                "summary_sv": {"type": "string"},
            },
            "required": ["id", "ticker", "score", "summary_sv"],
        }},
        "tickers": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "ticker": {"type": "string", "description": _TICKER_DESC},
                "score": {"type": "number", "description": "-1..1"},
                "confidence": {"type": "number", "description": "0..1"},
                "summary_sv": {"type": "string"},
            },
            "required": ["ticker", "score", "confidence", "summary_sv"],
        }},
        "macro": {
            "type": "object",
            "properties": {"score": {"type": "number", "description": "-1..1, negative = risk-off"},
                           "summary_sv": {"type": "string"}},
            "required": ["score", "summary_sv"],
        },
    },
    "required": ["items", "tickers", "macro"],
}

ANALYSIS_EXAMPLE = {
    "items": [
        {"id": "b1dbc236e7ba830f", "ticker": None, "score": -0.3,
         "summary_sv": "USA:s sysselsättning föll oväntat i november, vilket ökar recessionsoron."},
        {"id": "0f3c9a1d2e4b5c6d", "ticker": "NVDA", "score": -0.4,
         "summary_sv": "Oro för OpenAI:s intäkter pressar AI-relaterade chipaktier."},
    ],
    "tickers": [
        {"ticker": "NVDA", "score": -0.4, "confidence": 0.6,
         "summary_sv": "Svagare AI-sentiment efter oro kring OpenAI:s intäkter."},
        {"ticker": "SOXS", "score": 0.3, "confidence": 0.5,
         "summary_sv": "Inversa halvledar-ETF:en gynnas av fallande chipaktier."},
    ],
    "macro": {"score": -0.2, "summary_sv": "Svaga jobbsiffror i USA och AI-oro ger försiktigt risksentiment."},
}


class AnalysisError(ValueError):
    pass


def _num(v, where: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise AnalysisError(f"{where}: expected a number, got {v!r}")
    return float(v)


def _str(v, where: str) -> str:
    if not isinstance(v, str):
        raise AnalysisError(f"{where}: expected a string, got {v!r}")
    return v.strip()


def validate_analysis(data, pending_ids: set[str]) -> tuple[dict, list[str]]:
    """Validate + clamp an analysis dict. Returns (clean, warnings). Raises AnalysisError."""
    if not isinstance(data, dict):
        raise AnalysisError("top level must be a JSON object")
    for key, typ in (("items", list), ("tickers", list), ("macro", dict)):
        if not isinstance(data.get(key), typ):
            raise AnalysisError(f"'{key}' missing or not a {typ.__name__}")
    warn, items, seen = [], [], set()
    for n, r in enumerate(data["items"]):
        w = f"items[{n}]"
        if not isinstance(r, dict):
            raise AnalysisError(f"{w}: must be an object")
        iid = _str(r.get("id"), f"{w}.id")
        score = _clamp(_num(r.get("score"), f"{w}.score"), -1, 1)
        summary = _str(r.get("summary_sv", ""), f"{w}.summary_sv")
        tk = r.get("ticker")
        if tk is not None and resolve_ticker(tk) is None:
            warn.append(f"{w}: unknown ticker {tk!r} -> null")
        tk = resolve_ticker(tk)
        if iid not in pending_ids:
            warn.append(f"{w}: id {iid} not pending -> dropped")
            continue
        if iid in seen:
            warn.append(f"{w}: duplicate id {iid} -> dropped")
            continue
        seen.add(iid)
        items.append({"id": iid, "ticker": tk, "score": score, "summary_sv": summary})
    if data["items"] and not items:
        raise AnalysisError("none of the item ids are in news_pending.json "
                            "(stale analysis? run `python -m bot.news pending` after git pull)")
    tickers = {}
    for n, r in enumerate(data["tickers"]):
        w = f"tickers[{n}]"
        if not isinstance(r, dict):
            raise AnalysisError(f"{w}: must be an object")
        tk = r.get("ticker")
        score = _clamp(_num(r.get("score"), f"{w}.score"), -1, 1)
        conf = _clamp(_num(r.get("confidence"), f"{w}.confidence"), 0, 1)
        summary = _str(r.get("summary_sv", ""), f"{w}.summary_sv")
        if resolve_ticker(tk) is None:
            warn.append(f"{w}: unknown ticker {tk!r} -> dropped")
            continue
        tk = resolve_ticker(tk)
        tickers[tk] = {"ticker": tk, "score": score, "confidence": conf, "summary_sv": summary}
    m = data["macro"]
    macro = {"score": _clamp(_num(m.get("score"), "macro.score"), -1, 1),
             "summary_sv": _str(m.get("summary_sv", ""), "macro.summary_sv")}
    return {"items": items, "tickers": list(tickers.values()), "macro": macro}, warn


def _merge(state: dict, batch: list[dict], result: dict, now: datetime, half_life_h: float) -> None:
    now_iso = now.isoformat()
    res = {r["id"]: r for r in result.get("items", [])}
    new_items = []
    for it in batch:
        r = res[it["id"]]
        new_items.append({"id": it["id"], "ticker": r["ticker"], "title": it.get("title", ""),
                          "publisher": it.get("publisher", ""), "link": it.get("link", ""),
                          "published": it.get("published", now_iso),
                          "score": round(r["score"], 3), "summary": r["summary_sv"]})
    new_ids = {n["id"] for n in new_items}
    items = new_items + [i for i in state.get("items", []) if i.get("id") not in new_ids]
    items.sort(key=lambda x: x.get("published") or "", reverse=True)
    state["items"] = items[:MAX_STORED_ITEMS]

    # remember analysed ids for the dedupe window even after they fall out of `items`
    cutoff = (now - timedelta(days=MAX_AGE_DAYS + 1)).isoformat()
    ids = {k: v for k, v in (state.get("analyzed_ids") or {}).items() if v >= cutoff}
    ids.update({n["id"]: n["published"] for n in new_items})
    state["analyzed_ids"] = ids

    signals = state.setdefault("signals", {})
    for s in result.get("tickers", []):
        t = s["ticker"]
        score, conf = s["score"], s["confidence"]
        old = signals.get(t)
        if old:
            d = _decay(old.get("updated"), now, half_life_h)
            w_old = OLD_WEIGHT * d * _clamp(old.get("confidence"), 0, 1)
            w_new = NEW_WEIGHT * max(conf, 0.05)
            score = (w_new * score + w_old * _clamp(old.get("score"), -1, 1)) / (w_new + w_old)
            conf = max(conf, _clamp(old.get("confidence"), 0, 1) * d)
        signals[t] = {"score": round(score, 4), "confidence": round(conf, 4),
                      "summary": s["summary_sv"], "updated": now_iso}

    m = result.get("macro")
    if m:
        old = state.get("macro") or {}
        score = m["score"]
        d = _decay(old.get("updated") or state.get("last_analysis"), now, half_life_h)
        if old.get("summary") and d > 0:
            w_old = OLD_WEIGHT * d
            score = (NEW_WEIGHT * score + w_old * _clamp(old.get("score"), -1, 1)) / (NEW_WEIGHT + w_old)
        state["macro"] = {"score": round(score, 4), "summary": m["summary_sv"], "updated": now_iso}


def apply_analysis(data, cfg: dict, now: datetime) -> str:
    """Validate + merge an analysis into news.json, prune pending. Returns a summary line."""
    half_life = float(cfg.get("news", {}).get("half_life_hours", 48))
    now = _utc(now)
    pending = _load_pending()
    by_id = {i["id"]: i for i in pending["items"] if isinstance(i, dict) and i.get("id")}
    clean, warn = validate_analysis(data, set(by_id))
    state = _load_state()
    batch = [by_id[r["id"]] for r in clean["items"]]
    _merge(state, batch, clean, now, half_life)
    state["last_analysis"] = now.isoformat()
    _save_json(NEWS_PATH, state)
    done = {r["id"] for r in clean["items"]}
    pending["items"] = [i for i in pending["items"] if i.get("id") not in done]
    _save_json(PENDING_PATH, pending)
    for w in warn:
        print(f"warning: {w}")
    top = sorted(clean["tickers"], key=lambda s: -abs(s["score"]))[:8]
    return (f"applied {len(clean['items'])} items, {len(clean['tickers'])} ticker signals, "
            f"macro {clean['macro']['score']:+.2f}; {len(pending['items'])} still pending; top: "
            + ", ".join(f"{s['ticker']} {s['score']:+.2f}" for s in top))


# --------------------------------------------------------------------------- entry point

def update_news(cfg: dict, now: datetime) -> dict:
    """Refresh the pending headline queue (at most every 30 min) and return decayed
    cached signals from news.json. Never raises, never calls an LLM."""
    ncfg = cfg.get("news", {}) if isinstance(cfg, dict) else {}
    half_life = float(ncfg.get("half_life_hours", 48))
    state = _empty_state()
    try:
        now = _utc(now)
        state = _load_state()
        last = _parse_time(_load_pending().get("last_fetch"))
        if last is None or now - last >= timedelta(minutes=FETCH_EVERY_MINUTES - 1):
            refresh_pending(now, state)
    except Exception as e:
        log(f"news: fel vid nyhetshämtning ({type(e).__name__}: {e}) – använder cachade signaler")
    try:
        return _decayed_output(state, now, half_life)
    except Exception:
        return {"signals": {}, "macro": {"score": 0.0, "summary": ""}}


# --------------------------------------------------------------------------- CLI

def pending_items(limit: int = MAX_PENDING) -> list[dict]:
    """Pending items still worth analysing: not yet in news.json, filtered, capped."""
    done = _analyzed_ids(_load_state())
    items = [i for i in _load_pending()["items"] if isinstance(i, dict) and i.get("id")
             and i["id"] not in done]
    items, _ = filter_items(items)
    items = _select_batch(items, limit)
    items.sort(key=lambda x: x.get("published") or "", reverse=True)
    return items


def listed_instruments(items: list[dict]) -> list[str]:
    """Compact instrument list for the routine: tickers hinted by or named in the pending
    items, held positions, leveraged ETFs and CFDs (not the whole universe)."""
    out = []
    for i in items:
        out.extend(h for h in i.get("hint") or [] if h in INSTRUMENTS)
    text = " ".join(_text(i) for i in items)
    name_to_t = {}
    for t, inst in INSTRUMENTS.items():
        name_to_t.setdefault(inst["name"].lower(), t)
        for a in _ALIASES.get(t, []):
            name_to_t.setdefault(a.lower(), t)
    for rx in (_NAME_RE, _BROAD_RE):
        for m in rx.finditer(text):
            w = m.group(1)
            t = name_to_t.get(w.lower()) or resolve_ticker(w.strip("$()"))
            if t:
                out.append(t)
    for m in _SYMBOL_RE.finditer(text):
        t = resolve_ticker(m.group(1))
        if t:
            out.append(t)
    out += held_tickers()
    out += [t for t, i in INSTRUMENTS.items() if i["type"] != "stock"]
    return list(dict.fromkeys(out))


def _fmt(t: str) -> str:
    i = INSTRUMENTS[t]
    return f"{t}={i['name']}{'*' if i['type'] == 'lev_etf' else ''}"


def _print_pending() -> None:
    p = _load_pending()
    items = pending_items()
    print(f"# {len(items)} pending headlines (last fetch {(p.get('last_fetch') or '-')[:16]} UTC)")
    if not items:
        return
    print("# id|hints|published UTC|publisher|title || summary")
    for i in items:
        summ = (i.get("summary") or "")
        title = i.get("title", "")
        if summ and not _norm_title(summ).startswith(_norm_title(title)[:40]):
            summ = " || " + summ[:140]
        else:
            summ = ""
        print(f"{i.get('id')}|{','.join(i.get('hint') or []) or '-'}|"
              f"{(i.get('published') or '')[5:16].replace('T', ' ')}|{i.get('publisher', '')}|{title}{summ}")
    tickers = listed_instruments(items)
    print(f"\n# relevant instruments (ticker=name; * = leveraged ETF, inverse ETFs have a minus sign). "
          f"Any of the {len(INSTRUMENTS)} universe tickers is valid: `python -m bot.news find <name>`")
    by_mkt: dict[str, list[str]] = {}
    for t in tickers:
        by_mkt.setdefault(INSTRUMENTS[t]["market"], []).append(_fmt(t))
    for m, lst in by_mkt.items():
        print(f"{m}: " + ", ".join(lst))


def find_instruments(query: str, limit: int = 25) -> list[str]:
    """Universe instruments whose ticker, name, sector or industry contains `query`."""
    q = query.strip().lower()
    if not q:
        return []
    exact = resolve_ticker(query)
    hits = [exact] if exact else []
    for t, i in INSTRUMENTS.items():
        hay = " ".join(str(i.get(k) or "") for k in ("name", "sector", "industry")).lower()
        if q in t.lower() or q in hay:
            hits.append(t)
    return list(dict.fromkeys(hits))[:limit]


def main(argv: list[str] | None = None) -> int:
    import sys
    from bot.config import load_config
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else ""
    if cmd == "pending":
        _print_pending()
        return 0
    if cmd == "find" and len(argv) >= 2:
        hits = find_instruments(" ".join(argv[1:]))
        for t in hits:
            i = INSTRUMENTS[t]
            print(f"{_fmt(t)} | {i['market']} | {i.get('sector') or '-'} | {i.get('industry') or '-'}")
        if not hits:
            print("no match")
        return 0
    if cmd == "schema":
        print("# JSON schema of the analysis file (scores are clamped; unknown ids/tickers dropped)")
        print(json.dumps(ANALYSIS_SCHEMA, ensure_ascii=False, indent=1))
        print("\n# example")
        print(json.dumps(ANALYSIS_EXAMPLE, ensure_ascii=False, indent=1))
        return 0
    if cmd == "apply" and len(argv) == 2:
        try:
            with open(argv[1], encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            print(f"error: cannot read {argv[1]}: {e}", file=sys.stderr)
            return 2
        try:
            print(apply_analysis(data, load_config(), datetime.now(timezone.utc)))
        except AnalysisError as e:
            print(f"error: invalid analysis: {e}", file=sys.stderr)
            return 1
        return 0
    print("usage: python -m bot.news {pending | find <text> | schema | apply <analysis.json>}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
