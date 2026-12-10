"""
logger.py
---------
Centralized logging configuration. Every other module does:

    from logger import get_logger
    log = get_logger(__name__)

Logs go both to the console (INFO+) and to a rotating file under
output/logs/ (DEBUG+), so you get a full audit trail of every API
call, retry, and error without cluttering the terminal.
"""

import logging
from logging.handlers import RotatingFileHandler

from config import LOGS_DIR

LOG_FILE = LOGS_DIR / "collector.log"

_FORMATTER = logging.Formatter(
    fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

_configured = False


def _configure_root():
    """Set up handlers once; safe to call multiple times."""
    global _configured
    if _configured:
        return

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(_FORMATTER)

    file_handler = RotatingFileHandler(
        LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(_FORMATTER)

    root.addHandler(console_handler)
    root.addHandler(file_handler)

    _configured = True


def get_logger(name: str) -> logging.Logger:
    """Return a module-level logger, configuring handlers on first use."""
    _configure_root()
    return logging.getLogger(name)
