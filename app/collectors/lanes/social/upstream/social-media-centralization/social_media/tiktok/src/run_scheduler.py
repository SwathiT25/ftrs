"""Runs the TikTok keyword scraper on a recurring schedule using
APScheduler, instead of relying on an OS-level scheduler (e.g. Windows
Task Scheduler).

This process must stay running for the schedule to keep firing - closing
this terminal/process stops the scheduling. To survive reboots/logouts,
launch this script once via Task Scheduler ("At startup" or "At log on",
no repeat interval needed - the interval below is handled internally).

Usage (run from the project root, same convention as src/main.py):
    python -m src.run_scheduler
"""

import logging
from datetime import datetime

from apscheduler.schedulers.blocking import BlockingScheduler

from src.main import main

RUN_INTERVAL_MINUTES = 30
BATCH_ARGS = ["--batch-size", "100"]

logging.basicConfig(level=logging.WARNING)


def scrape_job() -> None:
    main(BATCH_ARGS)


def run() -> None:
    scheduler = BlockingScheduler()
    scheduler.add_job(
        scrape_job,
        "interval",
        minutes=RUN_INTERVAL_MINUTES,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(),  # fire immediately, then every RUN_INTERVAL_MINUTES after
    )
    print(
        f"Scheduler started: running 'python -m src.main {' '.join(BATCH_ARGS)}' "
        f"immediately, then every {RUN_INTERVAL_MINUTES} minutes. Press Ctrl+C to stop."
    )
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        print("Scheduler stopped.")


if __name__ == "__main__":
    run()
