from socialmon_backend.utils.paths import WHATSAPP_LOGS
from socialmon_backend.utils.whatsapp_log_parser import parse_log_lines
import calendar
from collections import deque
from functools import lru_cache

LOG_ROOT = WHATSAPP_LOGS

PIPELINE_LABELS = {

    "whatsapp_channel_monitor": "WhatsApp Channel Monitor",

}

PAGE_SIZE = 100


def get_log_metadata():

    metadata = {

        "years": [],

        "pipelines": set(),

    }

    if not LOG_ROOT.exists():

        return {

            "years": [],

            "pipelines": [],

        }

    #
    # Iterate through years
    #

    for year_dir in sorted(LOG_ROOT.iterdir()):

        if not year_dir.is_dir():

            continue

        year = {

            "year": year_dir.name,

            "months": [],

        }

        #
        # Iterate through months
        #

        for month_dir in sorted(year_dir.iterdir()):

            if not month_dir.is_dir():

                continue

            month = {

                "value": month_dir.name,

                "label": calendar.month_name[int(month_dir.name)],

            }

            #
            # Discover pipelines
            #

            for file in month_dir.glob("*.log"):

                metadata["pipelines"].add(file.stem)

            year["months"].append(month)

        metadata["years"].append(

            year

        )

    metadata["pipelines"] = [
        {
            "value": pipeline,

            "label": PIPELINE_LABELS.get(

                pipeline,

                pipeline.replace("_", " ").title(),

            ),

        }

        for pipeline in sorted(

            metadata["pipelines"]

        )

    ]

    return metadata


def get_latest_log_folder():

    years = sorted(

        [

            d

            for d in LOG_ROOT.iterdir()

            if d.is_dir()

        ]

    )

    latest_year = years[-1]

    months = sorted(

        [

            d

            for d in latest_year.iterdir()

            if d.is_dir()

        ]

    )

    latest_month = months[-1]

    return latest_year.name, latest_month.name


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

    if year is None or month is None:

        if not LOG_ROOT.exists() or not any(LOG_ROOT.iterdir()):

            return {

                "pipeline": pipeline,

                "lines": [],

            }

        year, month = get_latest_log_folder()

    log_file = (

        LOG_ROOT
        / year
        / month
        / f"{pipeline}.log"

    )

    if not log_file.exists():

        return {

            "pipeline": pipeline,

            "lines": [],

        }

    #
    # Read log file
    #

    if (
        not day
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

                s in (e.get("friendly_message") or "").lower()

                or

                s in (e.get("error_type") or "").lower()

                or

                s in (e.get("channel") or "").lower()

            )

        ]

    events.sort(

        key=lambda e: e["timestamp"],

        reverse=True,

    )

    filtered = any(
        [
            day,
            hour is not None,
            level,
            search,
        ]
    )

    total_events = len(events)

    is_truncated = False

    #
    # Home view (Month only)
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
install_db_logs(globals(), "whatsapp")
