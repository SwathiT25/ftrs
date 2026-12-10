"""Log viewer backend for Rocket.Chat.

Reads the scraper's MONTHLY audit logs:
    RocketChat/logs/.logs/rocketchat_audit_YYYY-MM.log
(plus the legacy RocketChat/logs/rocketchat_audit.log if it exists) and merges them.
Line format: "YYYY-MM-DD HH:MM:SS | LEVEL | [run-id] [TAG] message"
"""
import calendar
import re
from datetime import datetime
from functools import lru_cache

from socialmon_backend.utils.paths import ROCKETCHAT_ROOT

LOG_DIR = ROCKETCHAT_ROOT / "logs"
PIPELINE = "rocketchat_channel_scraper"
PIPELINE_LABELS = {PIPELINE: "Rocket.Chat Channel Scraper"}
PAGE_SIZE = 100

LINE_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})[ T](?P<time>\d{2}:\d{2}:\d{2})(?:[.,]\d+)?\s*\|\s*"
    r"(?P<level>[A-Za-z]+)\s*\|\s*"
    r"(?:\[(?P<run>[0-9a-fA-F-]{8,36})\]\s*)?(?P<message>.*)$"
)
TAG_RE = re.compile(r"^\[(?P<tag>[A-Z_]+)\]\s*(?P<rest>.*)$")
FRIENDLY = {
    "EXECUTION": "Run lifecycle",
    "CONFIG": "Configuration",
    "API": "API call",
    "UI": "Element UI automation",
    "LIMIT": "Rate limit",
    "COLLECTION": "Collection",
    "SAVED": "New message saved",
    "FILTER": "Dedupe / filter summary",
    "DEDUP": "Deduplication",
    "MEDIA": "Media download",
    "OUTPUT": "Output file",
    "DB": "Database write",
    "PERFORMANCE": "Performance",
}


def _log_files():
    files = set()
    for folder in (LOG_DIR / ".logs", LOG_DIR):
        if folder.exists():
            files.update(folder.glob("rocketchat_audit*.log"))
    return sorted(files)


def _parse_lines(lines):
    events = []
    for raw in lines:
        line = raw.rstrip("\n")
        m = LINE_RE.match(line)
        if not m:
            # traceback / continuation line -> attach to the previous event
            if events and line.strip():
                events[-1]["traceback"] = (events[-1]["traceback"] or "") + line + "\n"
            continue

        message = m["message"]
        tag = TAG_RE.match(message)
        label = FRIENDLY.get(tag["tag"]) if tag else None
        level = m["level"].upper()
        ts = datetime.strptime(f"{m['date']} {m['time']}", "%Y-%m-%d %H:%M:%S")
        is_error = level in ("ERROR", "CRITICAL")
        events.append({
            "timestamp": ts.isoformat(),
            "date": m["date"],
            "hour": ts.hour,
            "level": level,
            "run_id": m["run"] or "",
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


@lru_cache(maxsize=16)
def _cached_events(path, mtime, size):
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return _parse_lines(f.readlines())


def _all_events():
    events = []
    for path in _log_files():
        try:
            st = path.stat()
            events.extend(_cached_events(str(path), st.st_mtime, st.st_size))
        except OSError:
            continue
    return events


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

    # "ALL" from the UI means no level filter
    if level and level.upper() == "ALL":
        level = None
    if level:
        level = level.upper()

    # Default to the most recent month in the log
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
install_db_logs(globals(), "rocket-chat")
