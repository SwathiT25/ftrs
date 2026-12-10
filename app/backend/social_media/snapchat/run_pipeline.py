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

from avatar_manager import (
    log_avatar_event,
    load_avatars,
    save_avatars
)


SCRAPER_TIMEOUT_MINUTES = 45


def release_in_use_avatars():

    data = load_avatars()

    changed = False

    for avatar in data["avatars"]:

        if (
            avatar.get("platform")
            ==
            "snapchat"
            and
            avatar.get("status")
            ==
            "in_use"
        ):

            avatar["status"] = "active"

            avatar["last_selected_at"] = None

            changed = True

    if changed:

        save_avatars(data)

        print(
            "[SCHEDULER] Released stuck avatars.",
            flush=True
        )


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
                "collectors.snap_search_scraper"
            ],
            timeout=SCRAPER_TIMEOUT_MINUTES * 60
        )

        if result.returncode == 0:

            print(
                f"[{datetime.now()}] "
                f"Snapchat scheduled run completed.",
                flush=True
            )

        else:

            log_avatar_event(
                "job_failed",
                reason=(
                    f"Snapchat scraper exited "
                    f"with code "
                    f"{result.returncode}"
                )
            )

    except subprocess.TimeoutExpired:

        release_in_use_avatars()

        log_avatar_event(
            "timeout",
            reason=(
                f"Snapchat scheduled run "
                f"timed out after "
                f"{SCRAPER_TIMEOUT_MINUTES} minutes"
            )
        )

    except Exception as e:

        release_in_use_avatars()

        log_avatar_event(
            "job_failed",
            reason=str(e)
        )


def scheduler_listener(event):

    if event.code == EVENT_JOB_MAX_INSTANCES:

        log_avatar_event(
            "scheduler_overlap",
            reason=(
                "Maximum number of running "
                "instances reached"
            )
        )

    elif event.code == EVENT_JOB_MISSED:

        log_avatar_event(
            "scheduler_missed",
            reason="Scheduled run missed"
        )

    elif event.code == EVENT_JOB_ERROR:

        log_avatar_event(
            "job_failed",
            reason="Scheduled job error"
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
        minutes=30,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=120
    )

    print(
        "Search scheduler started."
    )

    print(
        "Search pipeline runs every 30 minutes."
    )

    run_full_pipeline()

    scheduler.start()