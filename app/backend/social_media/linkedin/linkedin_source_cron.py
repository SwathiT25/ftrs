import subprocess
import time
from datetime import datetime
import sys

RUN_INTERVAL_HOURS = 24


def run_source_monitor():

    print(
        f"\n[{datetime.now()}] "
        f"Starting LinkedIn source monitor..."
    )

    try:

        result = subprocess.run(
            [sys.executable, "linkedin_source_monitor.py"],
            check=False
        )

        print(
            f"[{datetime.now()}] "
            f"Source monitor finished "
            f"(exit code={result.returncode})"
        )

    except Exception as e:

        print(
            f"[{datetime.now()}] "
            f"Source monitor failed: "
            f"{e}"
        )


def main():

    print(
        f"[{datetime.now()}] "
        f"LinkedIn source scheduler started."
    )

    print(
        f"Running once immediately, "
        f"then every "
        f"{RUN_INTERVAL_HOURS} hours.\n"
    )

    while True:

        run_source_monitor()

        print(
            f"\n[{datetime.now()}] "
            f"Sleeping for "
            f"{RUN_INTERVAL_HOURS} hours..."
        )

        time.sleep(
            RUN_INTERVAL_HOURS * 60 * 60
        )


if __name__ == "__main__":
    main()