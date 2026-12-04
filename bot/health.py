"""Bot health: summary for the dashboard, log trimming and checks used by the workflows.

Standard library only (the workflow gate runs it before dependencies are installed).

    python -m bot.health summary            # JSON health summary
    python -m bot.health due [minutes]      # prints due=true|false (scheduler de-duplication)
    python -m bot.health check              # prints cycle_ok=/news_ok= + a Swedish report
    python -m bot.health trim-log [lines]   # keep the last N lines of data/bot.log
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone

from bot import config

LOG_KEEP_LINES = 2000
CYCLE_WARN_MIN = 50          # no successful cycle for this long while expected -> warning
CYCLE_ERROR_MIN = 90         # ... -> error
NEWS_WARN_H = 36             # last news analysis older than this -> warning (watchdog alerts)
EXPECTED_HOURS_UTC = (8, 22)  # weekdays, cycles are expected between these UTC hours


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _read_json(name: str):
    try:
        return json.loads((config.DATA_DIR / name).read_text())
    except Exception:
        return None


def _parse(ts) -> datetime | None:
    if not ts:
        return None
    try:
        t = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)
    except ValueError:
        return None


def _age_min(t: datetime | None, now: datetime) -> float | None:
    return None if t is None else round((now - t).total_seconds() / 60, 1)


def _log_lines() -> list[str]:
    try:
        return (config.DATA_DIR / "bot.log").read_text(errors="replace").splitlines()
    except FileNotFoundError:
        return []


_LOG_TS = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (.*)$")


def _last_cycle_log(lines: list[str]) -> dict:
    """Since the last 'Cycle done': the latest ERROR (if any) and data/news warnings."""
    last_ok = max((i for i, l in enumerate(lines) if "Cycle done" in l), default=-1)
    err = None
    for i in range(len(lines) - 1, last_ok, -1):
        m = _LOG_TS.match(lines[i])
        if m and m.group(2).startswith("ERROR"):
            err = {"time": m.group(1), "message": m.group(2)[:300]}
            break
    # data warnings logged during the latest cycle (between the previous and the last 'Cycle done')
    prev_ok = max((i for i, l in enumerate(lines[:last_ok]) if "Cycle done" in l), default=-1) \
        if last_ok >= 0 else -1
    notes = [(_LOG_TS.match(l).group(2) if _LOG_TS.match(l) else l)[:200]
             for l in lines[prev_ok + 1:last_ok] if "data: " in l]
    return {"error": err, "data_notes": notes[-5:]}


def _pending_count() -> int | None:
    try:
        from bot import news  # stdlib-only at import time
        return len(news.pending_items())
    except Exception:
        p = _read_json("news_pending.json")
        return len(p.get("items", [])) if isinstance(p, dict) else None


def _cycles_expected(now: datetime) -> bool:
    return now.weekday() < 5 and EXPECTED_HOURS_UTC[0] <= now.hour < EXPECTED_HOURS_UTC[1]


def summary(now: datetime | None = None) -> dict:
    """Health summary for the dashboard. Never raises. Shape:

    {"status": "ok"|"warning"|"error", "issues": [str (sv)], "checked_at": iso,
     "last_cycle": iso|None, "last_cycle_age_min": float|None, "cycles_expected": bool,
     "last_error": {"time": str, "message": str}|None   # only if newer than the last success
     "data_notes": [str],                                 # data warnings of the latest cycle
     "last_news_analysis": iso|None, "news_age_h": float|None,
     "last_news_fetch": iso|None, "pending_news": int|None}
    """
    now = now or _now()
    try:
        snap = _read_json("snapshot.json") or {}
        news = _read_json("news.json") or {}
        pend = _read_json("news_pending.json") or {}
        last_cycle = _parse(snap.get("time"))
        last_news = _parse(news.get("last_analysis"))
        logi = _last_cycle_log(_log_lines())
        expected = _cycles_expected(now)
        cyc_age = _age_min(last_cycle, now)
        news_age = None if last_news is None else round((now - last_news).total_seconds() / 3600, 1)

        issues, level = [], 0
        if last_cycle is None:
            issues.append("Ingen lyckad körning registrerad ännu.")
            level = max(level, 1)
        elif expected and cyc_age is not None and cyc_age > CYCLE_WARN_MIN:
            issues.append(f"Senaste lyckade körning för {cyc_age:.0f} min sedan.")
            level = max(level, 2 if cyc_age > CYCLE_ERROR_MIN else 1)
        if logi["error"]:
            issues.append(f"Senaste körningen misslyckades: {logi['error']['message'][:120]}")
            level = 2
        if last_news is None:
            issues.append("Ingen nyhetsanalys har gjorts ännu.")
            level = max(level, 1)
        elif news_age is not None and news_age > NEWS_WARN_H:
            issues.append(f"Nyhetsanalysen är {news_age:.0f} h gammal.")
            level = max(level, 1)

        return {
            "status": ("ok", "warning", "error")[level],
            "issues": issues,
            "checked_at": now.isoformat(timespec="seconds"),
            "last_cycle": last_cycle.isoformat(timespec="seconds") if last_cycle else None,
            "last_cycle_age_min": cyc_age,
            "cycles_expected": expected,
            "last_error": logi["error"],
            "data_notes": logi["data_notes"],
            "last_news_analysis": last_news.isoformat(timespec="seconds") if last_news else None,
            "news_age_h": news_age,
            "last_news_fetch": pend.get("last_fetch") if isinstance(pend, dict) else None,
            "pending_news": _pending_count(),
        }
    except Exception as e:  # the dashboard must never break on health
        return {"status": "error", "issues": [f"health: {type(e).__name__}: {e}"],
                "checked_at": now.isoformat(timespec="seconds")}


def trim_log(max_lines: int = LOG_KEEP_LINES) -> int:
    """Keep only the last `max_lines` lines of data/bot.log. Returns lines removed."""
    path = config.DATA_DIR / "bot.log"
    try:
        lines = path.read_text(errors="replace").splitlines(keepends=True)
    except FileNotFoundError:
        return 0
    if len(lines) <= max_lines:
        return 0
    tmp = path.with_suffix(".log.tmp")
    tmp.write_text("".join(lines[-max_lines:]))
    tmp.replace(path)
    return len(lines) - max_lines


def is_due(min_minutes: float, now: datetime | None = None) -> bool:
    """True unless a successful cycle ran less than `min_minutes` ago (lets the workflow
    use a denser cron as a backup for dropped scheduled runs without trading twice)."""
    now = now or _now()
    last = _parse((_read_json("snapshot.json") or {}).get("time"))
    return last is None or (now - last).total_seconds() / 60 >= min_minutes


def check(now: datetime | None = None) -> tuple[bool, bool, str]:
    """(cycle_ok, news_ok, markdown report) for the watchdog workflow."""
    s = summary(now)
    cyc_age = s.get("last_cycle_age_min")
    cycle_ok = cyc_age is not None and not (s.get("cycles_expected") and cyc_age > 2 * CYCLE_ERROR_MIN)
    age = s.get("news_age_h")
    news_ok = age is not None and age <= NEWS_WARN_H
    report = "\n".join([
        f"- Status: **{s.get('status')}**",
        *(f"- {i}" for i in s.get("issues", [])),
        f"- Senaste lyckade körning: {s.get('last_cycle') or '–'} "
        f"({s.get('last_cycle_age_min') if s.get('last_cycle_age_min') is not None else '–'} min sedan)",
        f"- Senaste nyhetsanalys: {s.get('last_news_analysis') or '–'} "
        f"({age if age is not None else '–'} h sedan), {s.get('pending_news')} rubriker väntar",
        f"- Kontrollerad: {s.get('checked_at')}",
    ])
    return cycle_ok, news_ok, report


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "summary"
    if cmd == "summary":
        print(json.dumps(summary(), ensure_ascii=False, indent=1))
    elif cmd == "due":
        print(f"due={'true' if is_due(float(argv[1]) if len(argv) > 1 else 25) else 'false'}")
    elif cmd == "check":
        cycle_ok, news_ok, report = check()
        print(f"cycle_ok={str(cycle_ok).lower()}\nnews_ok={str(news_ok).lower()}")
        print(report, file=sys.stderr)
    elif cmd == "trim-log":
        n = trim_log(int(argv[1]) if len(argv) > 1 else LOG_KEEP_LINES)
        print(f"bot.log: removed {n} old lines")
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
