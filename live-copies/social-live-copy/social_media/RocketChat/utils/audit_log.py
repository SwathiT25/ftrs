"""Audit logging in the format the dashboard's log viewer parses.

    2026-11-13 19:40:12 | INFO | [1a2b3c4d] [COLLECTION] message text

Every record from every module (root logger) is written, so tracebacks from
logger.exception(...) follow their ERROR line and are shown in the UI.
"""
import logging
import sys
from pathlib import Path

LOG_FORMAT = "%(asctime)s | %(levelname)s | [%(run_id)s] %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_HANDLER_FLAG = "_audit_handler"


class _RunIdFilter(logging.Filter):
    def __init__(self, run_id: str):
        super().__init__()
        self.run_id = run_id

    def filter(self, record: logging.LogRecord) -> bool:
        record.run_id = self.run_id
        return True


def setup_audit_logging(log_file: Path, run_id, console: bool = True) -> logging.Logger:
    """Attach the audit file handler (and a console handler) to the root logger."""
    log_file = Path(log_file)
    log_file.parent.mkdir(parents=True, exist_ok=True)

    short_id = str(run_id)[:8]
    root = logging.getLogger()
    root.setLevel(logging.INFO)

    # remove handlers from a previous call so reruns in one process do not duplicate lines
    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_FLAG, False):
            root.removeHandler(handler)
            handler.close()

    formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)
    run_filter = _RunIdFilter(short_id)

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    file_handler.addFilter(run_filter)
    setattr(file_handler, _HANDLER_FLAG, True)
    root.addHandler(file_handler)

    if console:
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setFormatter(formatter)
        console_handler.addFilter(run_filter)
        setattr(console_handler, _HANDLER_FLAG, True)
        root.addHandler(console_handler)

    return logging.getLogger("rocketchat")


def audit(logger: logging.Logger, tag: str, message: str, level: int = logging.INFO):
    """Log "[TAG] message" - tags map to friendly labels in the UI."""
    one_line = " ".join(str(message).split())
    logger.log(level, f"[{tag}] {one_line}")
