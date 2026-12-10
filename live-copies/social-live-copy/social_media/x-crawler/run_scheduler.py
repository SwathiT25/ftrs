"""Run main.py repeatedly, targeting a five-minute start-to-start interval.

Usage: python run_scheduler.py
Stop with Ctrl+C. A crawl is never overlapped with another crawl.
"""
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
INTERVAL_SECONDS = max(60, int(os.getenv("CRAWL_INTERVAL_SECONDS", "300")))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)

def main():
    logging.info("Starting x-crawler monitor; interval=%s seconds", INTERVAL_SECONDS)
    try:
        while True:
            started = time.monotonic()
            logging.info("Starting monitoring pass")
            try:
                result = subprocess.run(
                    [sys.executable, "main.py", *sys.argv[1:]],
                    cwd=PROJECT_DIR,
                    check=False,
                )
                if result.returncode == 0:
                    logging.info("Monitoring pass completed successfully")
                else:
                    logging.error("Monitoring pass failed with exit code %s", result.returncode)
            except Exception:
                logging.exception("Could not launch main.py")

            delay = max(0, INTERVAL_SECONDS - (time.monotonic() - started))
            logging.info("Next pass in %.0f seconds", delay)
            time.sleep(delay)
    except KeyboardInterrupt:
        logging.info("Monitor stopped by user")


if __name__ == "__main__":
    main()
