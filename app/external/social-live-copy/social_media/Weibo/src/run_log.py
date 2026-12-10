"""Flat, per-line structured logging for logs/scraper.log: one self-contained
line per event, each tagged with this invocation's run id and a category,
fields joined as `Key=value | Key2=value2`. Deliberately flat (no nesting, no
wrapping header/footer block) so every line is independently greppable and
in natural chronological order, including warnings/errors as they happen.

This is separate from console logging (the module-level `logging.getLogger`
calls elsewhere), which stays real-time, per-keyword, human-prose, and is
unaffected by any of this.
"""

import logging
import secrets
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)


def new_run_id():
    # Shared with output/run_summary.jsonl's "run_id" field (see
    # src/run_summary.py), so a logs/scraper.log entry and its summary row
    # are trivially correlatable by the same id — UTC, matching the format
    # other pipelines' own run-summary files already use, with a short
    # random suffix (rather than microsecond precision) for uniqueness
    # between two invocations starting in the same second.
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{timestamp}-{secrets.token_hex(3)}"


class RunLogger(logging.LoggerAdapter):
    """Prefixes every message with this run's id: "[<run_id>] [CATEGORY] ..."."""

    def process(self, msg, kwargs):
        return f"[{self.extra['run_id']}] {msg}", kwargs


def _rotate_if_new_month(path):
    """Archives logs/scraper.log if its last write was in a previous
    calendar month, so the active file holds at most one month of content.
    Archives are named scraper.log.YYYY-MM and are never deleted
    automatically.

    Calendar-month rotation isn't something logging.handlers offers
    natively (TimedRotatingFileHandler only supports fixed intervals —
    seconds/minutes/hours/days/weekday — since a "month" isn't a fixed
    number of seconds), so this does the equivalent check by hand, once per
    invocation, matching this project's existing one-handler-per-run
    pattern.

    Safe under a race with another process: on Windows, renaming a file
    that another process currently has open for writing raises
    PermissionError (verified directly), not silently corrupting anything.
    That, and a source file that's already gone (another invocation beat
    this one to the rename), are both treated as "nothing to do" —
    rotation is simply retried on the next invocation rather than failing
    the run over a missed rotation.
    """
    if not path.exists() or path.stat().st_size == 0:
        return

    last_modified = datetime.fromtimestamp(path.stat().st_mtime)
    now = datetime.now()
    if (last_modified.year, last_modified.month) == (now.year, now.month):
        return  # still the current month, nothing to rotate

    archive_path = path.with_name(f"{path.name}.{last_modified.strftime('%Y-%m')}")
    suffix = 2
    while archive_path.exists():
        archive_path = path.with_name(f"{path.name}.{last_modified.strftime('%Y-%m')}-{suffix}")
        suffix += 1

    try:
        path.rename(archive_path)
    except OSError as e:
        logger.warning(
            "Could not rotate %s to %s (%s); will retry on the next run.",
            path, archive_path, e,
        )
    else:
        logger.info("Rotated log file: %s -> %s", path, archive_path)


def create_run_logger(log_path, run_id):
    """Returns (run_logger, file_handler). Caller must call file_handler.close()
    when done (e.g. in a finally block) to flush and release the file.

    Uses logging.Logger(name) directly rather than logging.getLogger(name).
    getLogger() caches and returns the *same* object for a repeated name —
    if two invocations ever computed the same run_id, both would attach
    their own handler to that one shared logger, doubling every log line.
    getLogger()'s cache also never releases entries, which would otherwise
    leak a little memory on every invocation for the lifetime of a
    long-running process (e.g. src/scheduler.py). A directly-constructed
    Logger is never shared and never registered anywhere, so neither
    problem is reachable regardless of run_id collisions. (Logger.manager
    is a class attribute set once by the logging module itself, so this
    still works correctly — verified directly, not just assumed.)
    """
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _rotate_if_new_month(path)

    base_logger = logging.Logger(f"weibo_scraper.run_log.{run_id}")
    base_logger.setLevel(logging.INFO)
    base_logger.propagate = False  # never mix into the console handler

    handler = logging.FileHandler(path, mode="a", encoding="utf-8")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    ))
    base_logger.addHandler(handler)

    return RunLogger(base_logger, {"run_id": run_id}), handler


def fmt(**fields):
    """Joins fields into 'Key=value | Key2=value2' form, in call order."""
    return " | ".join(f"{key}={value}" for key, value in fields.items())
