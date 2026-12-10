import calendar
from collections import deque
from functools import lru_cache

from socialmon_backend.utils.paths import INSTAGRAM_LOGS
from socialmon_backend.utils.instagram_log_parser import parse_log_lines

# Unlike YOUTUBE_LOGS / LINKEDIN_LOGS, Instagram's AuditLogger does not
# partition logs by year/month — instagram.py and monitor_profiles.py each
# write to one flat, ever-growing file (instagram_audit.log / profile_audit.log)
# directly under logs/. There is no {year}/{month}/ folder structure to walk,
# so "pipeline" here always means one of those two file stems, and year/month
# are applied as content filters on parsed events rather than used to locate
# a folder.
LOG_ROOT = INSTAGRAM_LOGS

PIPELINE_LABELS = {

    "instagram_audit": "Instagram Hashtag Scraper",

    "profile_audit": "Instagram Profile Scraper",

}

PAGE_SIZE = 100


def read_last_lines(path, max_lines=10000):
    """
    Read only the last N lines of a log file.
    """
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return list(deque(f, maxlen=max_lines))


@lru_cache(maxsize=8)
def get_cached_events(log_path, modified_time):
    """
    Parse the entire log file once and cache the result until
    the file changes.
    """
    with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
        lines = f.readlines()

    return parse_log_lines(lines)


def get_log_metadata():

    if not LOG_ROOT.exists():

        return {

            "years": [],

            "pipelines": [],

        }

    pipeline_files = sorted(LOG_ROOT.glob("*.log"))

    #
    # No year/month folders exist on disk for Instagram, so the available
    # years/months are derived from the actual timestamps inside the log
    # files instead of directory names.
    #

    years_seen = {}

    for log_file in pipeline_files:

        events = get_cached_events(
            str(log_file),
            log_file.stat().st_mtime,
        )

        for event in events:

            year = event["date"][:4]
            month = event["date"][5:7]

            years_seen.setdefault(year, set()).add(month)

    years = [

        {

            "year": year,

            "months": [

                {

                    "value": month,

                    "label": calendar.month_name[int(month)],

                }

                for month in sorted(months)

            ],

        }

        for year, months in sorted(years_seen.items())

    ]

    pipelines = [

        {

            "value": log_file.stem,

            "label": PIPELINE_LABELS.get(

                log_file.stem,

                log_file.stem.replace("_", " ").title(),

            ),

        }

        for log_file in pipeline_files

    ]

    return {

        "years": years,

        "pipelines": pipelines,

    }


def get_logs(

    pipeline,

    year=None,

    month=None,

    day=None,

    hour=None,

    level=None,

    search=None,

    page=1,

):

    #
    # Normalize filters
    #

    if month is not None:
        month = str(month).zfill(2)

    if day is not None:
        day = str(day).zfill(2)

    log_file = LOG_ROOT / f"{pipeline}.log"

    if not log_file.exists():

        return {

            "pipeline": pipeline,

            "lines": [],

        }

    #
    # Read log file — there's only ever one file per pipeline (no
    # year/month folder to pick), so year/month act as post-parse content
    # filters here rather than as a file selector.
    #

    if (
        not year
        and not month
        and not day
        and hour is None
        and not level
        and not search
    ):
        lines = read_last_lines(log_file, 10000)
        events = parse_log_lines(lines)
    else:
        events = get_cached_events(
            str(log_file),
            log_file.stat().st_mtime,
        )

    #
    # Apply filters
    #

    if year:

        events = [

            e

            for e in events

            if e["date"].startswith(year)

        ]

    if month:

        events = [

            e

            for e in events

            if e["date"][5:7] == month

        ]

    if day:

        events = [

            e

            for e in events

            if e["date"][8:10] == day

        ]

    if hour is not None:

        events = [

            e

            for e in events

            if e["hour"] == hour

        ]

    if level:

        events = [

            e

            for e in events

            if e["level"] == level

        ]

    if search:

        s = search.lower()

        events = [

            e

            for e in events

            if (

                s in (e.get("message") or "").lower()

                or

                s in (e.get("execution_id") or "").lower()

                or

                s in (e.get("module") or "").lower()

            )

        ]

    events.sort(

        key=lambda e: e["timestamp"],

        reverse=True,

    )

    #
    # Unlike YOUTUBE/LINKEDIN (where year/month only ever picked a folder,
    # so specifying them alone still meant "show the default view of that
    # file"), here year/month are real content filters over one big file —
    # so they count towards "filtered" the same as day/hour/level/search.
    #

    filtered = any(
        [
            year,
            month,
            day,
            hour is not None,
            level,
            search,
        ]
    )

    total_events = len(events)

    is_truncated = False

    #
    # Home view (no filters)
    #

    if not filtered:

        if len(events) > 500:

            events = events[:500]

            is_truncated = True

        total_pages = 1

    else:

        start = (page - 1) * PAGE_SIZE

        end = start + PAGE_SIZE

        total_pages = max(
            1,
            (total_events + PAGE_SIZE - 1) // PAGE_SIZE,
        )

        events = events[start:end]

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


# Logs come from the database (platform_log_entries), where every scraper writes, wherever it runs; the log files
# are only read when the DB holds nothing for this platform. Controlled by LOGS_SOURCE=db|files|auto (db_log_reader.py).
# Without this the Logs page needed the scraper's log files on this server and answered 500 when they were absent.
from socialmon_backend.services.db_log_reader import install_db_logs  # noqa: E402
install_db_logs(globals(), "instagram")
