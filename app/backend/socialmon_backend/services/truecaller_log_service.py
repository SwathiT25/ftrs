"""Log viewer backend for Truecaller.

Reads the monthly files  Truecaller/logs/truecaller_YYYY-MM.log
(one file per month; only the selected month is parsed).
"""
import calendar
import re
from datetime import datetime
from functools import lru_cache

from socialmon_backend.utils.paths import TRUECALLER_ROOT

LOG_DIR = TRUECALLER_ROOT / "logs"
FILE_RE = re.compile(r"^truecaller_(\d{4})-(\d{2})\.log$")
PIPELINE = "truecaller_phone_scraper"
PIPELINE_LABELS = {PIPELINE: "Truecaller Phone Number Collector"}
PAGE_SIZE = 100

LINE_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2}) (?P<time>\d{2}:\d{2}:\d{2}) \| "
    r"(?P<level>[A-Z]+) \| \[(?P<run>[^\]]*)\] (?P<message>.*)$"
)
TAG_RE = re.compile(r"^\[(?P<tag>[A-Z_]+)\]\s*(?P<rest>.*)$")
FRIENDLY = {
    "EXECUTION": "Run lifecycle",
    "CONFIG": "Configuration",
    "COLLECTION": "Number analysed",
    "SAVED": "New number saved",
    "FILTER": "Dedupe / filter summary",
    "OUTPUT": "Output file",
    "DB": "Database",
    "PERFORMANCE": "Performance",
}


def _parse_lines(lines):
    events = []
    for raw in lines:
        line = raw.rstrip("\n")
        m = LINE_RE.match(line)
        if not m:
            if events and line.strip():
                events[-1]["traceback"] = (events[-1]["traceback"] or "") + line + "\n"
            continue

        message = m["message"]
        tag = TAG_RE.match(message)
        label = FRIENDLY.get(tag["tag"]) if tag else None
        level = m["level"]
        ts = datetime.strptime(f"{m['date']} {m['time']}", "%Y-%m-%d %H:%M:%S")
        is_error = level in ("ERROR", "CRITICAL")
        events.append({
            "timestamp": ts.isoformat(),
            "date": m["date"],
            "hour": ts.hour,
            "level": level,
            "run_id": m["run"],
            "message": message,
            "friendly_message": f"{label}: {tag['rest']}" if label and tag else message,
            "error_type": (tag["tag"] if tag else level) if is_error else None,
            "traceback": None,
        })

    for e in events:
        if e["level"] in ("ERROR", "CRITICAL") and not e["traceback"]:
            e["traceback"] = e["message"]
    return events


@lru_cache(maxsize=8)
def _cached_events(path, mtime):
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return _parse_lines(f.readlines())


def _month_files():
    """{(year, month): Path} for every monthly log file."""
    files = {}
    if LOG_DIR.is_dir():
        for p in LOG_DIR.iterdir():
            m = FILE_RE.match(p.name)
            if m:
                files[(m[1], m[2])] = p
    return files


def _events_for(year, month):
    path = _month_files().get((year, month))
    if not path:
        return []
    return list(_cached_events(str(path), path.stat().st_mtime))


def get_log_metadata():
    years = {}
    for (y, mo) in _month_files():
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

    if month is not None:
        month = str(month).zfill(2)
    if day is not None:
        day = str(day).zfill(2)
    if level and level.upper() == "ALL":
        level = None
    if level:
        level = level.upper()

    # Default to the most recent monthly file
    if year is None or month is None:
        files = _month_files()
        if files:
            year, month = max(files)

    events = _events_for(year, month) if (year and month) else []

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


from socialmon_backend.services.db_log_reader import install_db_logs  # noqa: E402
install_db_logs(globals(), "truecaller")
