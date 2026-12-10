"""Configures console + rotating-file logging for the scraper."""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


def setup_logging(logs_dir: str = "logs") -> logging.Logger:
    """Configure the 'tiktok_scraper' logger hierarchy:
    - console handler at INFO level
    - rotating file handler at DEBUG level, appending every run to a single
      logs/scraper.log (rotated by size once it hits maxBytes)
    Returns the root 'tiktok_scraper' logger.
    """
    Path(logs_dir).mkdir(parents=True, exist_ok=True)

    log_file = Path(logs_dir) / "scraper.log"

    logger = logging.getLogger("tiktok_scraper")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    if logger.handlers:
        return logger

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)

    file_handler = RotatingFileHandler(
        log_file, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)

    logger.addHandler(console_handler)
    logger.addHandler(file_handler)

    logger.debug("Logging initialized. File: %s", log_file)
    return logger
