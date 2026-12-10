import os
import sys
import subprocess
from datetime import datetime

from apscheduler.schedulers.blocking import BlockingScheduler


SCRIPT_PATH = os.path.join(
    os.path.dirname(__file__),
    "youtube_channel_monitor_updated.py"
)


def run_channel_monitor():

    print(
        f"\n[{datetime.now()}] "
        f"Starting YouTube channel monitor..."
    )

    try:

        result = subprocess.run(
            [sys.executable, SCRIPT_PATH],
            capture_output=False,
            text=True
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