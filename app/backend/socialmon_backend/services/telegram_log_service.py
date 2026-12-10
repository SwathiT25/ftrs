from socialmon_backend.utils.paths import TELEGRAM_LOGS
from socialmon_backend.utils.log_parser import parse_log_lines
import calendar
from collections import deque
from functools import lru_cache
from pathlib import Path

LOG_ROOT = TELEGRAM_LOGS

PIPELINE_LABELS = {
    "telegram_pipeline": "Telegram Channel Monitor",
    "telegram_channel_monitor": "Telegram Channel Monitor",
}

PAGE_SIZE = 100


def get_log_metadata():
    metadata = {
        "years": [],
        "pipelines": set(["telegram_pipeline"]),
    }

    if not LOG_ROOT.exists():
        return {
            "years": [],
            "pipelines": [
                {
                    "value": "telegram_pipeline",
                    "label": "Telegram Channel Monitor",
                }
            ],
        }

    # Discover log files in LOG_ROOT directly and in YYYY/MM subdirs
    for log_file in LOG_ROOT.glob("**/*.log"):
        metadata["pipelines"].add(log_file.stem)

    for year_dir in sorted(LOG_ROOT.iterdir()):
        if not year_dir.is_dir() or not year_dir.name.isdigit():
            continue

        year = {
            "year": year_dir.name,
            "months": [],
        }

        for month_dir in sorted(year_dir.iterdir()):
            if not month_dir.is_dir() or not month_dir.name.isdigit():
                continue

            try:
                m_num = int(month_dir.name)
                m_label = calendar.month_name[m_num] if 1 <= m_num <= 12 else month_dir.name
            except ValueError:
                m_label = month_dir.name

            month = {
                "value": month_dir.name,
                "label": m_label,
            }

            for file in month_dir.glob("*.log"):
                metadata["pipelines"].add(file.stem)

            year["months"].append(month)

        metadata["years"].append(year)

    metadata["pipelines"] = [
        {
            "value": pipeline,
            "label": PIPELINE_LABELS.get(
                pipeline,
                pipeline.replace("_", " ").title(),
            ),
        }
        for pipeline in sorted(metadata["pipelines"])
    ]

    return metadata


def read_last_lines(path, max_lines=10000):
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return list(deque(f, maxlen=max_lines))


@lru_cache(maxsize=8)
def get_cached_events(log_path, modified_time):
    with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
        lines = f.readlines()
    return parse_log_lines(lines)


def get_logs(
    pipeline: str = "telegram_pipeline",
    year=None,
    month=None,
    day=None,
    hour=None,
    level=None,
    search=None,
    page=1,
):
    if month is not None:
        month = str(month).zfill(2)
    if day is not None:
        day = str(day).zfill(2)

    # Locate log file
    log_file = None
    if year and month:
        candidate = LOG_ROOT / str(year) / str(month) / f"{pipeline}.log"
        if candidate.exists():
            log_file = candidate

    if not log_file:
        candidate = LOG_ROOT / f"{pipeline}.log"
        if candidate.exists():
            log_file = candidate

    if not log_file:
        # Fallback to any log file in LOG_ROOT
        logs = list(LOG_ROOT.glob("*.log"))
        if logs:
            log_file = logs[0]

    if not log_file or not log_file.exists():
        return {
            "pipeline": pipeline,
            "page": 1,
            "page_size": PAGE_SIZE,
            "total_pages": 1,
            "total_events": 0,
            "returned_events": 0,
            "is_truncated": False,
            "events": [],
        }

    if not day and hour is None and not level and not search:
        lines = read_last_lines(log_file, 10000)
        events = parse_log_lines(lines)
    else:
        events = get_cached_events(
            str(log_file),
            log_file.stat().st_mtime,
        )

    if year:
        events = [e for e in events if e.get("date", "").startswith(str(year))]
    if month:
        events = [e for e in events if e.get("date", "")[5:7] == month]
    if day:
        events = [e for e in events if e.get("date", "")[8:10] == day]
    if hour is not None:
        events = [e for e in events if e.get("hour") == hour]
    if level:
        events = [e for e in events if e.get("level") == level]
    if search:
        s = search.lower()
        events = [
            e
            for e in events
            if (
                s in (e.get("message") or "").lower()
                or s in (e.get("friendly_message") or "").lower()
                or s in (e.get("error_type") or "").lower()
            )
        ]

    events.sort(key=lambda e: e.get("timestamp", ""), reverse=True)

    filtered = any([day, hour is not None, level, search])
    total_events = len(events)
    is_truncated = False

    if not filtered:
        if len(events) > 500:
            events = events[:500]
            is_truncated = True
        total_pages = 1
    else:
        start = (page - 1) * PAGE_SIZE
        end = start + PAGE_SIZE
        total_pages = max(1, (total_events + PAGE_SIZE - 1) // PAGE_SIZE)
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
install_db_logs(globals(), "telegram")
