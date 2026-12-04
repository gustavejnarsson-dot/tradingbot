"""News fetching + cached sentiment signals.

Contract (SPEC.md):
    update_news(cfg, now) -> {"signals": {ticker: {"score", "confidence", "summary"}},
                              "macro": {"score", "summary"}}

The trading cycle only fetches headlines (yfinance ``Ticker.news`` + RSS) into
data/news_pending.json and returns cached, time-decayed signals from data/news.json.
No LLM API is called here: a scheduled Claude Code routine (see NEWS_ROUTINE.md)
analyses pending items and applies the result with the CLI:

    python -m bot.news pending              # list pending items + instruments
    python -m bot.news schema               # analysis file schema + example
    python -m bot.news apply analysis.json  # validate + merge into news.json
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
from bot.universe import INSTRUMENTS

NEWS_PATH = DATA_DIR / "news.json"
PENDING_PATH = DATA_DIR / "news_pending.json"
MAX_STORED_ITEMS = 300
MAX_AGE_DAYS = 3
MIN_DECAY = 0.05            # drop signals whose decay factor fell below this
NEW_WEIGHT = 1.0            # weight of a fresh signal when merging
OLD_WEIGHT = 0.5            # base weight of the (decayed) existing signal
PER_TICKER_CAP = 4          # max items per ticker in the first pass of a batch
MAX_PENDING = 150
FETCH_EVERY_MINUTES = 30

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


def fetch_headlines(now: datetime) -> tuple[list[dict], dict[str, int]]:
    """Fetch, dedupe and age-filter headlines. Returns (items, per-source counts)."""
    jobs = [("yf", t) for t in INSTRUMENTS] + [("rss", n) for n in RSS_FEEDS]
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
    """Newest first, but cap items per hinted ticker so one name cannot hog the batch."""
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
    ordered = sorted(by_id.values(), key=lambda x: x.get("published") or "", reverse=True)
    kept = _select_batch(ordered, MAX_PENDING)
    kept.sort(key=lambda x: x.get("published") or "", reverse=True)
    out = {"last_fetch": now.isoformat(), "items": kept}
    _save_json(PENDING_PATH, out)
    log("news: headlines " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
        + f" -> {len(items)} unique, {added} new, {len(kept)} pending")
    return out


# --------------------------------------------------------------------------- analysis file

_TICKERS = list(INSTRUMENTS)

ANALYSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "ticker": {"anyOf": [{"type": "string", "enum": _TICKERS}, {"type": "null"}]},
                "score": {"type": "number", "description": "-1..1 expected price impact next 1-5 days"},
                "summary_sv": {"type": "string"},
            },
            "required": ["id", "ticker", "score", "summary_sv"],
        }},
        "tickers": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "ticker": {"type": "string", "enum": _TICKERS},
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
        if tk is not None and tk not in INSTRUMENTS:
            warn.append(f"{w}: unknown ticker {tk!r} -> null")
            tk = None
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
        if tk not in INSTRUMENTS:
            warn.append(f"{w}: unknown ticker {tk!r} -> dropped")
            continue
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

def _print_pending() -> None:
    p = _load_pending()
    items = p["items"]
    print(f"# {len(items)} pending headlines (last fetch {p.get('last_fetch')})")
    print("# id | hint tickers | published (UTC) | publisher | title || summary")
    for i in items:
        summ = (i.get("summary") or "")
        if summ and _norm_title(summ) != _norm_title(i.get("title", "")):
            summ = " || " + summ[:160]
        else:
            summ = ""
        print(f"{i.get('id')} | {','.join(i.get('hint') or []) or '-'} | "
              f"{(i.get('published') or '')[:16]} | {i.get('publisher', '')} | {i.get('title', '')}{summ}")
    if items:
        print("\n# instruments: ticker | name | market (lev_etf = leveraged ETF; negative factor = inverse)")
        for t, i in INSTRUMENTS.items():
            print(f"{t} | {i['name']} | {i['market']}{' | lev_etf' if i['type'] == 'lev_etf' else ''}")


def main(argv: list[str] | None = None) -> int:
    import sys
    from bot.config import load_config
    argv = sys.argv[1:] if argv is None else argv
    cmd = argv[0] if argv else ""
    if cmd == "pending":
        _print_pending()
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
    print("usage: python -m bot.news {pending | schema | apply <analysis.json>}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
