import calendar
from collections import deque
from functools import lru_cache

from socialmon_backend.utils.paths import TIKTOK_ROOT
from socialmon_backend.utils.tiktok_log_parser import parse_log_lines

# Same shape as mastodon_log_service.py: TikTok has exactly one pipeline
# and src/logger_setup.py's own setup_logging() wraps scraper.log in a
# RotatingFileHandler (maxBytes=5*1024*1024, backupCount=5) -- so the full
# history isn't just scraper.log, it's scraper.log plus whatever of
# scraper.log.1..scraper.log.5 still exist. get_log_metadata()/get_logs()
# below read and merge all of them (see _rotation_files()/_all_events()).
LOG_ROOT = TIKTOK_ROOT / "logs"
LOG_BASENAME = "scraper.log"

# The only pipeline that exists today -- matches
# TikTokPipelineRunLogger.DEFAULT_PIPELINE_NAME exactly (src/main.py's
# scraper writes tiktok_pipeline_run rows under this same name), so a
# future "click a pipeline_run row -> see its logs" feature can use one
# identifier everywhere instead of juggling two different naming schemes.
PIPELINE_NAME = "tiktok_keyword_scraper"
PIPELINE_LABEL = "TikTok Keyword Scraper"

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
    Parse one log file once and cache the result until it changes. Each
    rotation file (scraper.log, scraper.log.1, ...) is cached independently
    under its own (path, mtime) key -- only the live file's mtime actually
    changes between calls, the rotated-out ones are immutable once written.
    """
    with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
        lines = f.readlines()

    return parse_log_lines(lines)


def _rotation_files():
    """scraper.log's rotation set, oldest to newest: scraper.log.5 (oldest
    retained) ... scraper.log.1, then the live scraper.log. A missing file
    (rotation hasn't happened yet, or backupCount hasn't been reached) is
    skipped rather than treated as an error."""

    if not LOG_ROOT.exists():
        return []

    files = []

    for suffix in range(5, 0, -1):
        candidate = LOG_ROOT / f"{LOG_BASENAME}.{suffix}"
        if candidate.exists():
            files.append(candidate)

    live_file = LOG_ROOT / LOG_BASENAME
    if live_file.exists():
        files.append(live_file)

    return files


def _all_events():
    """Every parsed event across every rotation file that currently exists,
    oldest file first. Each file is cached independently (see
    get_cached_events), so re-parsing only happens for a file that actually
    changed since the last call."""

    events = []

    for log_file in _rotation_files():
        events.extend(
            get_cached_events(
                str(log_file),
                log_file.stat().st_mtime,
            )
        )

    return events


def get_log_metadata():

    files = _rotation_files()

    if not files:

        return {

            "years": [],

            "pipelines": [],

        }

    events = _all_events()

    #
    # No year/month folders exist on disk for TikTok either, so the
    # available years/months are derived from the actual timestamps inside
    # the log files, same as mastodon_log_service.py.
    #

    years_seen = {}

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

            "value": PIPELINE_NAME,

            "label": PIPELINE_LABEL,

        }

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

    if pipeline != PIPELINE_NAME or not _rotation_files():

        return {

            "pipeline": pipeline,

            "lines": [],

        }

    #
    # Read log file(s) -- there's only ever one pipeline for TikTok (no
    # pipeline selector needed beyond the exact-match check above), so
    # year/month act as post-parse content filters here rather than as a
    # file selector, same as mastodon_log_service.py. "The log" here can
    # mean several rotation files merged together.
    #

    if (
        not year
        and not month
        and not day
        and hour is None
        and not level
        and not search
    ):
        live_file = LOG_ROOT / LOG_BASENAME
        if live_file.exists():
            lines = read_last_lines(live_file, 10000)
            events = parse_log_lines(lines)
        else:
            events = []
    else:
        events = _all_events()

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

        #
        # Unlike mastodon_log_service.py (no module/execution_id field on
        # its events at all), tiktok_log_parser.py's events DO carry a
        # "module" field (main/scraper/progress/config_loader/flatten, from
        # the real Python logger name in each line) -- same field name
        # facebook_log_service.py's search already uses, so search here
        # checks all three: message, event_type, and module.
        #

        events = [

            e

            for e in events

            if (

                s in (e.get("message") or "").lower()

                or

                s in (e.get("event_type") or "").lower()

                or

                s in (e.get("module") or "").lower()

            )

        ]

    events.sort(

        key=lambda e: e["timestamp"],

        reverse=True,

    )

    #
    # year/month are real content filters over the merged log here (not a
    # folder selector), so they count towards "filtered" the same as
    # day/hour/level/search -- same reasoning as mastodon_log_service.py.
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


# Logs now come from the database (platform_log_entries); falls back to the log files when the
# DB holds nothing for this platform. Controlled by LOGS_SOURCE=db|files|auto.
from socialmon_backend.services.db_log_reader import install_db_logs  # noqa: E402
install_db_logs(
    globals(),
    "tiktok",
    labels={
        "tiktok_keyword_scraper": "TikTok Keyword Scraper",
        "tiktok_fallback_scraper": "TikTok Fallback Scraper",
    },
)
