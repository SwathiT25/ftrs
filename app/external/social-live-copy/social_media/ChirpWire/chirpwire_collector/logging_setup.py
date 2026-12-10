from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import LOG_DIR

LOG_FORMAT = "%(asctime)s %(levelname)-8s [run=%(run_id)s] %(name)s: %(message)s"

MAX_LOG_BYTES = 50 * 1024 * 1024  # rotate once collector.log hits 50 MB
LOG_BACKUP_COUNT = 10  # keep collector.log.1 .. collector.log.10 (~500 MB total)

_current_run_id = "unset"


class _RunIdFilter(logging.Filter):
    """Stamps every record passing through a handler with the current run's
    id. Attached to the handlers (not a specific logger), so it applies to
    every 'chirpwire.*' child logger (collector, client, storage, ...)
    without any of them needing to know about run ids themselves.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        record.run_id = _current_run_id
        return True


def new_run_id() -> str:
    """Generate a new run id (a UTC start-time stamp plus a short random
    suffix, e.g. 20261012T094512Z-a1b2c3 - matching the run_id convention
    already used by twitter_pipeline_runs) and make it the one future log
    records are stamped with. Call this once, before any logging happens for
    the run.
    """
    global _current_run_id
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    suffix = uuid.uuid4().hex[:6]
    _current_run_id = f"{timestamp}-{suffix}"
    return _current_run_id


class RunSummaryHandler(logging.Handler):
    """Collects every WARNING+ record emitted during a run into structured
    lists, for chirpwire_pipeline_runs' warnings/errors/*_messages columns.

    Instantiate fresh per run, attach to the 'chirpwire' logger, and read
    .warning_messages/.error_messages back after the run completes.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.warning_messages: list[dict] = []
        self.error_messages: list[dict] = []

    def emit(self, record: logging.LogRecord) -> None:
        entry = {
            "time": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "hashtag": getattr(record, "hashtag", None),
            "message": record.getMessage(),
        }
        if record.levelno >= logging.ERROR:
            self.error_messages.append(entry)
        else:
            self.warning_messages.append(entry)


def setup_logging(log_dir: Path | None = None) -> logging.Logger:
    """Configure the 'chirpwire' logger to write INFO/WARNING/ERROR to a
    size-rotating file in logs/ and to the console, with every line tagged
    with the current run id.
    """
    log_dir = log_dir or LOG_DIR
    log_dir.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("chirpwire")
    logger.setLevel(logging.INFO)
    if logger.handlers:
        return logger  # already configured

    file_handler = RotatingFileHandler(
        log_dir / "collector.log",
        maxBytes=MAX_LOG_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setFormatter(logging.Formatter(LOG_FORMAT))
    file_handler.setLevel(logging.INFO)
    file_handler.addFilter(_RunIdFilter())

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(logging.Formatter(LOG_FORMAT))
    console_handler.setLevel(logging.INFO)
    console_handler.addFilter(_RunIdFilter())

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    return logger
