"""Runs the scraper on a recurring interval using APScheduler, instead of
relying on an external OS-level scheduler (Task Scheduler/cron). This
process must keep running for scheduling to continue — see README's
"Scheduling" section for the tradeoffs.

Usage: python -m src.scheduler  (Ctrl+C to stop)
"""

import datetime
import logging
import os
import sys
from pathlib import Path

from apscheduler.schedulers.blocking import BlockingScheduler
from dotenv import load_dotenv

from .main import main as run_scraper
from .main import setup_logging

PROJECT_ROOT = Path(__file__).resolve().parent.parent

logger = logging.getLogger(__name__)


def job():
    """Runs one scraper invocation. Deliberately swallows everything —
    main() calls sys.exit(1) on startup/config errors (SystemExit does NOT
    inherit from Exception, so it must be caught explicitly), and an
    unexpected crash must not be allowed to propagate either. Either way,
    the scheduler must survive to fire the next scheduled run; the actual
    outcome of this run is already recorded in logs/scraper.log by main()
    itself.
    """
    logger.info("Scheduled run starting...")
    try:
        run_scraper()
    except SystemExit as e:
        logger.error("Scheduled run aborted (exit code %s) — see logs/scraper.log for details", e.code)
    except Exception:
        logger.exception("Scheduled run crashed unexpectedly")
    else:
        logger.info("Scheduled run finished.")


def main():
    setup_logging()
    load_dotenv(PROJECT_ROOT / ".env", override=True)

    try:
        interval_minutes = int(os.environ.get("SCHEDULE_INTERVAL_MINUTES", "30"))
    except ValueError:
        logger.error("SCHEDULE_INTERVAL_MINUTES in .env must be an integer.")
        sys.exit(1)
    if interval_minutes <= 0:
        logger.error("SCHEDULE_INTERVAL_MINUTES in .env must be a positive integer.")
        sys.exit(1)

    scheduler = BlockingScheduler()
    scheduler.add_job(
        job,
        "interval",
        minutes=interval_minutes,
        next_run_time=datetime.datetime.now(),  # fire once immediately, then every interval
        max_instances=1,  # never run two scrapes concurrently; skip a tick if the previous run is still going
    )

    logger.info(
        "Scheduler started: running every %d minute(s) (first run now). Press Ctrl+C to stop. "
        "Changing BATCH_SIZE/MAX_PAGES in .env takes effect on the next run; changing "
        "SCHEDULE_INTERVAL_MINUTES requires restarting this process.",
        interval_minutes,
    )

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Scheduler stopped.")


if __name__ == "__main__":
    main()
