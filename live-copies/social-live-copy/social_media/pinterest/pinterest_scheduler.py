import subprocess
import sys
from datetime import datetime
from pathlib import Path

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_MISSED, EVENT_JOB_MAX_INSTANCES


def run_full_pipeline():
    print(f"[{datetime.now()}] Starting Pinterest scheduled run...", flush=True)
    BASE_DIR = Path(__file__).resolve().parent

    try:
        result = subprocess.run(
            [
                sys.executable,
                "-u",
                str(BASE_DIR / "pinterest_daily_scraper_v2.py")
            ],
            cwd=str(BASE_DIR),
            timeout=25 * 60,
        )

        if result.returncode == 0:
            print(f"[{datetime.now()}] Pinterest scheduled run completed.", flush=True)
        else:
            print(
                f"[{datetime.now()}] Pinterest scraper exited with code {result.returncode}.",
                flush=True,
            )

    except subprocess.TimeoutExpired:
        print(
            f"[{datetime.now()}] Pinterest run timed out after 25 minutes.",
            flush=True,
        )

    except Exception as e:
        print(f"[{datetime.now()}] Pinterest scheduled run failed: {e}", flush=True)


def scheduler_listener(event):
    if event.code == EVENT_JOB_MAX_INSTANCES:
        print(
            f"[{datetime.now()}] Pinterest scheduler overlap: max_instances reached.",
            flush=True,
        )

    elif event.code == EVENT_JOB_MISSED:
        print(f"[{datetime.now()}] Pinterest scheduled run missed.", flush=True)

    elif event.code == EVENT_JOB_ERROR:
        print(f"[{datetime.now()}] Pinterest scheduled job error.", flush=True)


if __name__ == "__main__":
    scheduler = BlockingScheduler()

    scheduler.add_listener(
        scheduler_listener,
        EVENT_JOB_ERROR | EVENT_JOB_MISSED | EVENT_JOB_MAX_INSTANCES,
    )

    scheduler.add_job(
        run_full_pipeline,
        "interval",
        minutes=15,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=120,
    )

    print(f"[{datetime.now()}] Pinterest scheduler started. Running every 15 minutes.", flush=True)
    print("Press Ctrl+C to stop.", flush=True)

    run_full_pipeline()
    scheduler.start()
