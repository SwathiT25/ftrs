"""
utils/logging_setup.py
======================
Audit-log setup, called from main() -- NOT at import time (review §4), so
importing the scraper has no side effects.

* TimedRotatingFileHandler (daily, keeps LOG_RETENTION_MONTHS*30 files)
  replaces the hand-rolled mtime/move rotation.  LOG_RETENTION_MONTHS is now
  actually honoured.
* A console handler, so the scheduler can capture the run's output.
* Every line carries the run_id (the same UUID the DB uses).
"""

import logging
import shutil
import sys
import time
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

LOGGER_NAME = "BaiduVideoScraper"


def setup_logging(run_id, log_dir, level="INFO", retention_months=3):
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.DEBUG)          # handlers decide what is shown
    logger.propagate = False
    for h in list(logger.handlers):         # idempotent (tests / re-entry)
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass

    lvl = getattr(logging, str(level).upper(), logging.INFO)
    fmt = logging.Formatter(f"%(asctime)s | %(levelname)s | [{run_id}] %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S")

    fh = TimedRotatingFileHandler(
        log_dir / "baidu_video_audit.log", when="midnight", interval=1,
        backupCount=max(1, int(retention_months) * 30), encoding="utf-8", delay=True)
    fh.setLevel(lvl)
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    ch = logging.StreamHandler(sys.stdout)
    ch.setLevel(lvl)
    ch.setFormatter(fmt)
    logger.addHandler(ch)
    return logger


def archive_old_manifests(log_dir, retention_months=3):
    """Move run_<id>_keywords.json older than the retention window into
    logs/archive/ (nothing is deleted)."""
    log_dir = Path(log_dir)
    archive = log_dir / "archive"
    cutoff = time.time() - 30 * 86400 * retention_months
    moved = 0
    for p in log_dir.glob("run_*_keywords.json"):
        if p.stat().st_mtime < cutoff:
            archive.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(archive / p.name))
            moved += 1
    return moved
