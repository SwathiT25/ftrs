import calendar
from collections import deque
from functools import lru_cache

from socialmon_backend.utils.paths import FACEBOOK_LOGS
from socialmon_backend.utils.facebook_log_parser import parse_log_lines

# Facebook has two scrapers, each writing its own flat, ever-growing file
# directly under logs/ (facebook_audit.log for the keyword scraper,
# facebook_profile_audit.log for the profile scraper) — same two-pipeline
# shape as Instagram's hashtag/profile scrapers, just with different file
# names. No {year}/{month}/ folder structure like YouTube/LinkedIn either
# way. "pipeline" resolves to one of those file stems, and year/month are
# applied as content filters on parsed events rather than used to locate a
# folder — same shape as instagram_log_service.py. get_log_metadata()/
# get_logs() below are already generic over *.log files in LOG_ROOT, so
# adding the second log file needed no changes there — only a PIPELINE_LABELS
# entry, so it gets an explicit label instead of the auto-generated
# ("Facebook Profile Audit") fallback.
LOG_ROOT = FACEBOOK_LOGS

PIPELINE_LABELS = {
    "facebook_profile_scraper": "Facebook Profile Scraper",
    "facebook_keyword_scraper": "Facebook Keyword Scraper",
    "facebook_fallback_scraper": "Facebook Fallback Scraper",
    "facebook_audit": "Facebook Scraper",
    "facebook_profile_audit": "Facebook Profile Scraper",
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
    # No year/month folders exist on disk for Facebook, so the available
    # years/months are derived from the actual timestamps inside the log
    # file instead of directory names.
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
    # Read log file — there's only ever one file for Facebook (no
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
    # year/month are real content filters over one big file here (not a
    # folder selector), so they count towards "filtered" the same as
    # day/hour/level/search — same reasoning as instagram_log_service.py.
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
install_db_logs(globals(), "facebook")
