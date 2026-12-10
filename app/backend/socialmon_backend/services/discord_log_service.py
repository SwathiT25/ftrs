"""Log viewer backend for Discord.

Reads the scraper's monthly log (social_media/.../logs/scrape_YYYY-MM.log) and
the older discord_audit.log files.  File discovery lives in
services/discord_paths.py (override with DISCORD_LOG_DIR).

The parser accepts several line layouts:
    2026-11-03 14:02:11 | INFO | [run123] [SERVER] message
    2026-11-03 14:02:11,123 - INFO - message
    2026-11-03 14:02:11 [INFO] message
    2026-11-03 14:02:11 message            (level guessed from the text)
Lines that do not start with a timestamp are attached to the previous event
as traceback / continuation text.
"""
import calendar
import re
from datetime import datetime
from functools import lru_cache

from socialmon_backend.services.discord_paths import log_files

PIPELINE = "discord_keyword_scraper"
PIPELINE_LABELS = {PIPELINE: "Discord Keyword Scraper"}
PAGE_SIZE = 100

PIPE_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})[ T](?P<time>\d{2}:\d{2}:\d{2})(?:[.,]\d+)? \| "
    r"(?P<level>[A-Za-z]+) \| (?:\[(?P<run>run[\w\-]*|[0-9a-fA-F\-]{6,36})\] )?(?P<message>.*)$"
)
LEVEL_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})[ T](?P<time>\d{2}:\d{2}:\d{2})(?:[.,]\d+)?"
    r"\s*[|\-:]*\s*\[?(?P<level>DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL|FATAL)\]?"
    r"\s*[|\-:]*\s*(?P<message>.*)$",
    re.IGNORECASE,
)
PLAIN_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})[ T](?P<time>\d{2}:\d{2}:\d{2})(?:[.,]\d+)?"
    r"\s*[|\-:]*\s*(?P<message>.*)$"
)
RUN_RE = re.compile(r"^\[(?P<run>run[\w\-]*|[0-9a-fA-F\-]{6,36})\]\s*(?P<rest>.*)$")
TAG_RE = re.compile(r"^\[(?P<tag>[A-Z_]+)\]\s*(?P<rest>.*)$")

LEVEL_ALIASES = {"WARN": "WARNING", "FATAL": "CRITICAL"}
FRIENDLY = {
    "EXECUTION": "Run lifecycle",
    "CONFIG": "Configuration",
    "LOGIN": "Discord login",
    "SERVER": "Server",
    "CHANNEL": "Channel",
    "LIMIT": "Rate limit",
    "COLLECTION": "Collection",
    "MATCH": "Keyword matching",
    "FILTER": "Filter summary",
    "DEDUPE": "Dedupe",
    "SAVED": "New message saved",
    "COVERAGE": "Keyword coverage",
    "PERSIST": "Database write",
    "DB_ERROR": "Database error",
    "POST_ERROR": "Malformed message skipped",
    "PERFORMANCE": "Performance",
}


def _split_line(line: str):
    """Return (date, time, level, run, message) or None for a continuation line."""
    m = PIPE_RE.match(line)
    if m:
        level = m["level"].upper()
        return m["date"], m["time"], LEVEL_ALIASES.get(level, level), m["run"] or "", m["message"]

    m = LEVEL_RE.match(line)
    if m:
        level = m["level"].upper()
        level = LEVEL_ALIASES.get(level, level)
        message, run = m["message"], ""
        r = RUN_RE.match(message)
        if r:
            run, message = r["run"], r["rest"]
        return m["date"], m["time"], level, run, message

    m = PLAIN_RE.match(line)
    if m:
        message, run = m["message"], ""
        r = RUN_RE.match(message)
        if r:
            run, message = r["run"], r["rest"]
        low = message.lower()
        if re.search(r"\b(error|exception|traceback|failed)\b", low):
            level = "ERROR"
        elif re.search(r"\b(warn|warning)\b", low):
            level = "WARNING"
        else:
            level = "INFO"
        return m["date"], m["time"], level, run, message
    return None


def _parse_lines(lines):
    events = []
    for raw in lines:
        line = raw.rstrip("\r\n")
        parts = _split_line(line)
        if parts is None:
            # traceback / continuation line -> attach to the previous event
            if events and line.strip():
                events[-1]["traceback"] = (events[-1]["traceback"] or "") + line + "\n"
            continue

        date, time_, level, run, message = parts
        try:
            ts = datetime.strptime(f"{date} {time_}", "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue

        tag = TAG_RE.match(message)
        label = FRIENDLY.get(tag["tag"]) if tag else None
        is_error = level in ("ERROR", "CRITICAL")
        events.append({
            "timestamp": ts.isoformat(),
            "date": date,
            "hour": ts.hour,
            "level": level,
            "run_id": run,
            "message": message,
            "friendly_message": f"{label}: {tag['rest']}" if label and tag else message,
            "error_type": (tag["tag"] if tag else level) if is_error else None,
            "traceback": None,
        })

    # Errors with no traceback lines still show their message in the red box
    for e in events:
        if e["level"] in ("ERROR", "CRITICAL") and not e["traceback"]:
            e["traceback"] = e["message"]
    return events


@lru_cache(maxsize=8)
def _cached_events(signature):
    """signature = tuple of (path, mtime, size) so the cache refreshes on change."""
    events = []
    for path, _mtime, _size in signature:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            events.extend(_parse_lines(f.readlines()))
    return events


def _all_events():
    files = log_files()
    if not files:
        return []
    signature = tuple((str(p), p.stat().st_mtime, p.stat().st_size) for p in files)
    return list(_cached_events(signature))


def get_log_metadata():
    events = _all_events()
    years = {}
    for e in events:
        y, mo = e["date"][:4], e["date"][5:7]
        years.setdefault(y, set()).add(mo)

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
        # always list the pipeline so the dropdown is never empty
        "pipelines": [{"value": PIPELINE, "label": PIPELINE_LABELS[PIPELINE]}],
    }


def _clean(value):
    """UI placeholders such as '', 'all', 'null' mean 'no filter'."""
    if value is None:
        return None
    value = str(value).strip()
    return None if value.lower() in ("", "all", "null", "undefined", "none") else value


def _to_int(value, default=None):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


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
    hour = _to_int(_clean(hour))          # UI sends "14"; events store int 14
    page = max(1, _to_int(page, 1))

    if month is not None:
        month = str(month).zfill(2)
    if day is not None:
        day = str(day).zfill(2)

    if level:
        level = level.upper()
        level = LEVEL_ALIASES.get(level, level)

    # Default to the most recent month in the logs
    if (year is None or month is None) and events:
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
            if s in e["message"].lower() or s in e["friendly_message"].lower()
        ]

    events.sort(key=lambda e: e["timestamp"], reverse=True)

    filtered = any([day, hour is not None, level, search])
    total_events = len(events)
    is_truncated = False

    if not filtered:
        if total_events > 500:
            events, is_truncated = events[:500], True
        total_pages = 1
    else:
        start = (page - 1) * PAGE_SIZE
        total_pages = max(1, (total_events + PAGE_SIZE - 1) // PAGE_SIZE)
        events = events[start:start + PAGE_SIZE]

    return {
        "pipeline": pipeline,
        "page": page,
        "page_size": PAGE_SIZE,
        "total_pages": total_pages,
        "total_events": total_events,
        "returned_events": len(events),
        "is_truncated": is_truncated,
        "events": events,
    }


# Logs now come from the database (platform_log_entries); falls back to the log files when the
# DB holds nothing for this platform. Controlled by LOGS_SOURCE=db|files|auto.
from socialmon_backend.services.db_log_reader import install_db_logs  # noqa: E402
install_db_logs(globals(), "discord")
