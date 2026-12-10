import os
import sys
import subprocess
from datetime import datetime
from pathlib import Path

from apscheduler.schedulers.blocking import BlockingScheduler


SCRIPT_PATH = os.path.join(
    os.path.dirname(__file__),
    "channel_monitor_v2.py"
)
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def run_channel_monitor():

    print(
        f"\n[{datetime.now()}] "
        f"Starting YouTube channel monitor..."
    )

    try:

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "youtube.scripts.channel_monitor_v2"
            ],
            cwd=str(PROJECT_ROOT),
            check=False
        )

        if result.returncode == 0:

            print(
                f"[{datetime.now()}] "
                f"YouTube channel monitor completed."
            )

        else:

            print(
                f"[{datetime.now()}] "
                f"YouTube channel monitor failed "
                f"with exit code {result.returncode}"
            )

    except Exception as e:

        print(
            f"[{datetime.now()}] "
            f"Error running channel monitor: {e}"
        )


if __name__ == "__main__":

    scheduler = BlockingScheduler()

    print(
        f"[{datetime.now()}] "
        f"YouTube channel scheduler started."
    )

    print(
        "Running once immediately, "
        "then every 24 hours."
    )

    # Immediate run
    run_channel_monitor()

    # Every 24 hours
    scheduler.add_job(
        run_channel_monitor,
        "interval",
        hours=24,
        id="youtube_channel_monitor_job",
        replace_existing=True,
        max_instances=1,
        coalesce=True
    )

    try:

        scheduler.start()

    except (KeyboardInterrupt, SystemExit):

        print(
            f"\n[{datetime.now()}] "
            f"Scheduler stopped."
        )