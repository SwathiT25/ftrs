"""Log viewer backend for ChirpWire.

Reads the collector's log:
    social_media/chirpwire/logs/collector.log   (plus rotated collector.log.* files)

Location (first that exists wins):
    1. CHIRPWIRE_LOG_DIR env var (a folder, or the log file itself)
    2. C:\\Users\\kabir\\Downloads\\ChirpWire\\ChirpWire\\logs
    3. utils.paths.CHIRPWIRE_LOGS
    4. social_media/chirpwire/logs next to the project

Line layout written by the collector:
    2026-10-27 22:13:35,272 WARNING  [run=20261027T163947Z-2a2095] chirpwire.collector: message
    2026-10-14 17:53:36,840 INFO     [run=20261014T121610Z-3ffbea] chirpwire: Run summary: status=success ...

Lines that do not start with a timestamp (tracebacks) are attached to the
previous event.  Return shape is identical to discord_log_service so the same
LogViewer component works for both.
"""
import calendar
import os
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path

PIPELINE = "collector"
PIPELINE_LABELS = {PIPELINE: "ChirpWire Collector"}
PAGE_SIZE = 100

# Logger names are lowercase (chirpwire, chirpwire.collector). The scoped
# (?-i:...) keeps "Error: something" in a message from being read as a logger.
LINE_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})[ T](?P<time>\d{2}:\d{2}:\d{2})(?:[.,]\d+)?\s+"
    r"(?P<level>DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL|FATAL)\s+"
    r"(?:\[run=(?P<run>[^\]]*)\]\s*)?"
    r"(?:(?P<logger>(?-i:[a-z_][a-z0-9_]*(?:\.[a-z0-9_]+)*)):\s)?"
    r"(?P<message>.*)$",
    re.IGNORECASE,
)
HASHTAG_RE = re.compile(r"^Hashtag '(?P<tag>.*)' \(id=(?P<id>\d+)\)(?P<rest>.*)$")
KV_RE = re.compile(r"(\w+)=([^\s]+)")

LEVEL_ALIASES = {"WARN": "WARNING", "FATAL": "CRITICAL"}


# ------------------------------------------------------------------ files
DEFAULT_LOG_DIR = Path(r"C:\Users\kabir\Downloads\ChirpWire\ChirpWire\logs")


def _candidate_dirs():
    env = os.getenv("CHIRPWIRE_LOG_DIR")
    if env:
        yield Path(env)
    yield DEFAULT_LOG_DIR
    try:
        from socialmon_backend.utils.paths import CHIRPWIRE_LOGS  # project setting, if present
        yield Path(CHIRPWIRE_LOGS)
    except Exception:
        pass
    here = Path(__file__).resolve()
    for parent in here.parents:
        for rel in ("social_media/chirpwire/logs", "social_media/ChirpWire/logs"):
            yield parent / rel


def _file_order(p: Path):
    """Oldest first: collector.log.10 ... collector.log.1, collector.log."""
    suffix = p.suffix.lstrip(".")
    return (-int(suffix), p.name) if suffix.isdigit() else (0, p.name)


def log_files():
    for base in _candidate_dirs():
        if base.is_file():
            return [base]
        if base.is_dir():
            files = [
                p for p in base.glob("collector.log*")
                if p.is_file() and not p.name.endswith((".gz", ".zip"))
            ]
            if files:
                return sorted(files, key=_file_order)
    return []


# ------------------------------------------------------------------ parsing
def _friendly(logger: str, message: str) -> str:
    m = HASHTAG_RE.match(message)
    if m:
        tag, rest = m["tag"], m["rest"]
        if "returned 0 items" in rest:
            return f"Hashtag {tag}: no results"
        kv = dict(KV_RE.findall(rest))
        if "fetched" in kv:
            parts = [f"fetched {kv['fetched']}", f"{kv.get('new', '0')} new"]
            if kv.get("duplicates", "0") != "0":
                parts.append(f"{kv['duplicates']} duplicates")
            if "duration" in kv:
                parts.append(kv["duration"])
            return f"Hashtag {tag}: " + ", ".join(parts)
        return f"Hashtag {tag}:{rest}"
    if message.startswith("Run summary:"):
        return "Run summary:" + message[len("Run summary:"):]
    if message.startswith("Run complete"):
        return message
    if message.startswith("Starting run"):
        return message
    if "CHIRPWIRE_COOKIE" in message:
        return "Running without a login cookie"
    return message


def _parse_lines(lines):
    events = []
    for raw in lines:
        line = raw.rstrip("\r\n")
        m = LINE_RE.match(line)
        if not m:
            if events and line.strip():
                events[-1]["traceback"] = (events[-1]["traceback"] or "") + line + "\n"
            continue

        level = m["level"].upper()
        level = LEVEL_ALIASES.get(level, level)
        try:
            ts = datetime.strptime(f"{m['date']} {m['time']}", "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue

        logger = m["logger"] or ""
        message = m["message"]
        is_error = level in ("ERROR", "CRITICAL")
        events.append({
            "timestamp": ts.isoformat(),
            "date": m["date"],
            "hour": ts.hour,
            "level": level,
            "run_id": m["run"] or "",
            "logger": logger,
            "event_type": logger or level,
            "message": message,
            "friendly_message": _friendly(logger, message),
            "error_type": (logger or level) if is_error else None,
            "traceback": None,
        })

    for e in events:
        if e["level"] in ("ERROR", "CRITICAL") and not e["traceback"]:
            e["traceback"] = e["message"]
    return events


@lru_cache(maxsize=8)
def _cached_events(signature):
    events = []
    for path, _mtime, _size in signature:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            events.extend(_parse_lines(f.readlines()))
    return events


def _all_events():
    files = log_files()
    if not files:
        return []
    signature = tuple((str(p), p.stat().st_mtime, p.stat().st_size) for p in files)
    # copy each dict so the cache is never mutated; seq keeps file order for
    # events that share the same second
    return [dict(e, _seq=i) for i, e in enumerate(_cached_events(signature))]


# ------------------------------------------------------------------ helpers
def _clean(value):
    if value is None:
        return None
    value = str(value).strip()
    return None if value.lower() in ("", "all", "null", "undefined", "none") else value


def _to_int(value, default=None):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _public(event):
    return {k: v for k, v in event.items() if k != "_seq"}


# ------------------------------------------------------------------ public API
def get_log_metadata():
    events = _all_events()
    years = {}
    for e in events:
        years.setdefault(e["date"][:4], set()).add(e["date"][5:7])

    return {
        "years": [
            {
                "year": y,
                "months": [
                    {"value": mo, "label": calendar.month_name[int(mo)]}
                    for mo in sorted(months)
                ],
            }
            for y, months in sorted(years.items())
        ],
        "pipelines": [{"value": PIPELINE, "label": PIPELINE_LABELS[PIPELINE]}],
    }


def get_logs(pipeline, year=None, month=None, day=None, hour=None,
             level=None, search=None, page=1):
    if pipeline != PIPELINE:
        return {
            "pipeline": pipeline, "page": 1, "page_size": PAGE_SIZE,
            "total_pages": 1, "total_events": 0, "returned_events": 0,
            "is_truncated": False, "events": [],
        }

    events = _all_events()

    year, month, day = _clean(year), _clean(month), _clean(day)
    level, search = _clean(level), _clean(search)
    hour = _to_int(_clean(hour))
    page = max(1, _to_int(page, 1))

    if month is not None:
        month = str(month).zfill(2)
    if day is not None:
        day = str(day).zfill(2)
    if level:
        level = level.upper()
        level = LEVEL_ALIASES.get(level, level)

    # Default to the most recent month with logs, only when the UI gave no
    # year or month at all (a chosen year is no longer overridden).
    if year is None and month is None and events:
        latest = max(e["date"] for e in events)
        year, month = latest[:4], latest[5:7]

    if year:
        events = [e for e in events if e["date"].startswith(year)]
    if month:
        events = [e for e in events if e["date"][5:7] == month]
    if day:
        events = [e for e in events if e["date"][8:10] == day]
    if hour is not None:
        events = [e for e in events if e["hour"] == hour]
    if level:
        events = [e for e in events if e["level"] == level]
    if search:
        s = search.lower()
        events = [
            e for e in events
            if s in e["message"].lower()
            or s in e["friendly_message"].lower()
            or s in e["run_id"].lower()
            or s in (e.get("event_type") or "").lower()
        ]

    # newest first; seq makes events within the same second newest-first too
    events.sort(key=lambda e: (e["timestamp"], e["_seq"]), reverse=True)

    # always paginate, so nothing beyond the first 500 events is unreachable
    total_events = len(events)
    total_pages = max(1, (total_events + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, total_pages)
    start = (page - 1) * PAGE_SIZE
    page_events = [_public(e) for e in events[start:start + PAGE_SIZE]]

    return {
        "pipeline": pipeline,
        "page": page,
        "page_size": PAGE_SIZE,
        "total_pages": total_pages,
        "total_events": total_events,
        "returned_events": len(page_events),
        "is_truncated": False,
        "events": page_events,
    }


if __name__ == "__main__":
    import json
    print(json.dumps({"log_files": [str(p) for p in log_files()]}, indent=2))


# Logs now come from the database (platform_log_entries); falls back to the log files when the
# DB holds nothing for this platform. Controlled by LOGS_SOURCE=db|files|auto.
from socialmon_backend.services.db_log_reader import install_db_logs  # noqa: E402
install_db_logs(globals(), "chirpwire")
