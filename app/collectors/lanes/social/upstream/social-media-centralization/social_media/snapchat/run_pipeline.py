import subprocess
import sys

from datetime import datetime

from apscheduler.schedulers.blocking import (
    BlockingScheduler
)

from apscheduler.events import (
    EVENT_JOB_ERROR,
    EVENT_JOB_MISSED,
    EVENT_JOB_MAX_INSTANCES
)


from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


SCRAPER_TIMEOUT_MINUTES = 45


def run_full_pipeline():

    print(
        f"[{datetime.now()}] "
        f"Starting Snapchat scheduled run...",
        flush=True
    )

    try:

        result = subprocess.run(
            [
                sys.executable,
                "-u",
                "-m",
                "snapchat.collectors.snap_search_scraper"
            ],
            cwd=str(BASE_DIR.parent),
            timeout=SCRAPER_TIMEOUT_MINUTES * 60
        )

        print(
            f"Scraper exit code: {result.returncode}",
            flush=True
        )

        if result.returncode == 0:
            
            print(
                f"[{datetime.now()}] "
                f"Snapchat scheduled run completed.",
                flush=True
            )

        else:

            print(
                f"[{datetime.now()}] "
                f"Snapchat scheduled run failed "
                f"(exit code {result.returncode}).",
                flush=True
            )

    except subprocess.TimeoutExpired:

        print(
            f"[{datetime.now()}] "
            f"Snapchat scheduled run timed out after "
            f"{SCRAPER_TIMEOUT_MINUTES} minutes.",
            flush=True
        )

    except Exception as e:

        print(
            f"[{datetime.now()}] Scheduler error: {e}",
            flush=True
        )


def scheduler_listener(event):
    
    if event.code == EVENT_JOB_MAX_INSTANCES:

        print(
            "[SCHEDULER] Maximum number of running instances reached.",
            flush=True
        )

    elif event.code == EVENT_JOB_MISSED:

        print(
            "[SCHEDULER] Scheduled run missed.",
            flush=True
        )

    elif event.code == EVENT_JOB_ERROR:

        print(
            "[SCHEDULER] Scheduled job error.",
            flush=True
        )


if __name__ == "__main__":

    scheduler = BlockingScheduler(
        timezone="UTC"
    )

    scheduler.add_listener(
        scheduler_listener,
        EVENT_JOB_ERROR
        |
        EVENT_JOB_MISSED
        |
        EVENT_JOB_MAX_INSTANCES
    )

    scheduler.add_job(
        run_full_pipeline,
        trigger="interval",
        minutes=15,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=120
    )

    print(
        "Search scheduler started."
    )

    print(
        "Search pipeline runs every 15 minutes."
    )

    run_full_pipeline()

    scheduler.start()