"""Log viewer backend for Element.

Events come from two places, merged and de-duplicated:
  * the collector's SQLite table pipeline_events (kashmirfight.db)
  * every *.log file in <kashmirfight>/logs (run.log, ...)
Log-file line formats understood (all levels: DEBUG INFO WARNING/WARN ERROR CRITICAL):

  new     2026-11-11 15:01:16 | INFO | [run-id] [TAG] message
  old     2026-11-14 15:35:01,353 INFO collect: message          <- run.log
  dashed  2026-11-14 15:35:01,353 - collect - INFO - message
  bare    2026-11-14 15:35:01,353 [INFO] message   /   ... INFO message
Lines that do not start with a timestamp (tracebacks) are attached to the event above.
Files may be UTF-8, UTF-8 with BOM, UTF-16 or cp1252.
"""
import calendar
import re
from datetime import datetime
from functools import lru_cache

from socialmon_backend.services.element_paths import LOG_DIR, SCRAPER_PIPELINE, read_text_file
from socialmon_backend.services.element_sqlite import query

PIPELINE = SCRAPER_PIPELINE
PIPELINE_LABELS = {PIPELINE: "Element Room Scraper"}
PAGE_SIZE = 100

_LEVELS = r"DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL|FATAL|EXCEPTION"
HEAD_RE = re.compile(
    r"^\ufeff?(?P<date>\d{4}-\d{2}-\d{2})[ T](?P<time>\d{2}:\d{2}:\d{2})(?:[,.]\d+)?(?:Z|[+-]\d{2}:?\d{2})?\s*(?P<rest>.*)$"
)
NEW_RE = re.compile(
    rf"^\|\s*(?P<level>{_LEVELS})\s*\|\s*\[(?P<run>[^\]]*)\]\s?(?P<message>.*)$", re.I
)
DASH_RE = re.compile(
    rf"^-\s*(?P<logger>[\w.\-]+)\s*-\s*(?P<level>{_LEVELS})\s*-\s*(?P<message>.*)$", re.I
)
OLD_RE = re.compile(
    rf"^\[?(?P<level>{_LEVELS})\]?\s+(?P<logger>[\w.\-]+):\s?(?P<message>.*)$", re.I
)
BARE_RE = re.compile(
    rf"^\[?(?P<level>{_LEVELS})\]?[:\s]\s*(?P<message>.*)$", re.I
)
TAG_RE = re.compile(r"^\[(?P<tag>[A-Z_]+)\]\s*(?P<rest>.*)$")
LEVEL_ALIASES = {"WARN": "WARNING", "FATAL": "CRITICAL", "EXCEPTION": "ERROR"}

FRIENDLY = {
    "EXECUTION": "Run lifecycle",
    "CONFIG": "Configuration",
    "API": "API call",
    "UI": "Element UI automation",
    "LIMIT": "Rate limit",
    "COLLECTION": "Collection",
    "SAVED": "New message saved",
    "FILTER": "Dedupe / filter summary",
    "MEDIA": "Media download",
    "OUTPUT": "Output file",
    "DB": "Database write",
    "PERFORMANCE": "Performance",
}
LOGGER_LABELS = {
    "main": "Run lifecycle",
    "collect": "Collection",
    "collect_permalinks": "Permalinks",
    "download_media": "Media download",
    "db": "Database write",
    "element_ui": "Element UI automation",
    "element_web": "Element browser automation",
    "pipeline_logger": "Run tracking",
    "element_pipeline": "Run tracking",
    "archive_store": "Archive database",
    "storage": "Message storage",
    "discover": "Room discovery",
}


def _log_files():
    if not LOG_DIR.exists():
        return []
    return sorted(p for p in LOG_DIR.glob("*.log*") if p.is_file())


def _match_line(line):
    """-> (date, time, level, logger, run_id, message) or None if no timestamp/level."""
    head = HEAD_RE.match(line)
    if not head:
        return None
    rest = head["rest"]
    for rx in (NEW_RE, DASH_RE, OLD_RE, BARE_RE):
        m = rx.match(rest)
        if m:
            groups = m.groupdict()
            return (head["date"], head["time"], groups["level"].upper(),
                    groups.get("logger"), groups.get("run"), groups["message"])
    return None


def _parse_lines(lines):
    events = []
    for raw in lines:
        line = raw.rstrip("\r\n")
        parsed = _match_line(line)

        if not parsed:
            # traceback / continuation line -> attach to the previous event
            if events and line.strip():
                events[-1]["traceback"] = (events[-1]["traceback"] or "") + line + "\n"
            continue

        date, time_, raw_level, logger, run, message = parsed
        level = LEVEL_ALIASES.get(raw_level, raw_level)
        ts = datetime.strptime(f"{date} {time_}", "%Y-%m-%d %H:%M:%S")
        is_error = level in ("ERROR", "CRITICAL")

        if logger is not None:  # old / dashed format (run.log)
            label = LOGGER_LABELS.get(logger)
            friendly = f"{label}: {message}" if label else message
            error_type = logger if is_error else None
            run_id = ""
        else:  # new / bare format
            tag = TAG_RE.match(message)
            label = FRIENDLY.get(tag["tag"]) if tag else None
            friendly = f"{label}: {tag['rest']}" if label and tag else message
            error_type = (tag["tag"] if tag else level) if is_error else None
            run_id = run or ""

        events.append({
            "timestamp": ts.isoformat(),
            "date": date,
            "hour": ts.hour,
            "level": level,
            "run_id": run_id,
            "message": message,
            "friendly_message": friendly,
            "error_type": error_type,
            "traceback": None,
        })

    for e in events:
        if e["level"] in ("ERROR", "CRITICAL") and not e["traceback"]:
            e["traceback"] = e["message"]
    return events


@lru_cache(maxsize=4)
def _cached_events(signature):
    events, seen = [], set()
    for path, _mtime, _size in signature:
        try:
            lines = read_text_file(path).splitlines()
        except OSError as exc:
            print(f"[Element] could not read log {path}: {exc}")
            continue
        for e in _parse_lines(lines):
            key = (e["timestamp"], e["level"], e["message"])
            if key in seen:  # same line present in two log files
                continue
            seen.add(key)
            events.append(e)
    events.sort(key=lambda e: e["timestamp"])
    return events


def _sqlite_events():
    rows = query(
        "SELECT run_id, ts, level, logger, message FROM pipeline_events ORDER BY ts, event_id"
    )
    events = []
    for r in rows:
        try:
            ts = datetime.fromisoformat(str(r["ts"]).replace(" ", "T")[:19])
        except ValueError:
            continue
        level = LEVEL_ALIASES.get((r["level"] or "INFO").upper(), (r["level"] or "INFO").upper())
        message = r["message"] or ""
        logger = r["logger"]
        label = LOGGER_LABELS.get(logger)
        is_error = level in ("ERROR", "CRITICAL")
        events.append({
            "timestamp": ts.isoformat(),
            "date": ts.strftime("%Y-%m-%d"),
            "hour": ts.hour,
            "level": level,
            "run_id": str(r["run_id"]),
            "message": message,
            "friendly_message": f"{label}: {message}" if label else message,
            "error_type": (logger or level) if is_error else None,
            "traceback": message if is_error else None,
        })
    return events


def _all_events():
    signature = tuple((str(p), p.stat().st_mtime, p.stat().st_size) for p in _log_files())
    file_events = list(_cached_events(signature)) if signature else []

    merged, seen = [], set()
    for e in _sqlite_events() + file_events:      # SQLite first: it carries the run id
        key = (e["timestamp"], e["level"], e["message"])
        if key in seen:
            continue
        seen.add(key)
        merged.append(e)
    merged.sort(key=lambda e: e["timestamp"])
    return merged


# ============================================================
# Log viewer API
# ============================================================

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


def get_logs(pipeline, year=None, month=None, day=None, hour=None,
             level=None, search=None, page=1):
    if pipeline != PIPELINE:
        return {
            "pipeline": pipeline, "page": 1, "page_size": PAGE_SIZE,
            "total_pages": 1, "total_events": 0, "returned_events": 0,
            "is_truncated": False, "events": [],
        }

    events = _all_events()

    if month is not None:
        month = str(month).zfill(2)
    if day is not None:
        day = str(day).zfill(2)

    # "ALL" from the UI means no level filter; "WARN" is accepted for WARNING
    if level and level.upper() == "ALL":
        level = None
    if level:
        level = LEVEL_ALIASES.get(level.upper(), level.upper())

    # Default to the most recent month in the log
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
install_db_logs(globals(), "element")
