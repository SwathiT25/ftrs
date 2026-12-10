"""
Runs src/mastodon.py on a fixed schedule (every INTERVAL_MINUTES minutes)
until stopped.

This is a supervisor only -- it does not import or alter mastodon.py's own
logic. Each cycle launches `python src/mastodon.py` as its own process,
exactly as if it had been run manually, and relies entirely on mastodon.py's
own lock file (log/collector.lock) to prevent overlapping collection runs if
two schedulers were ever started by mistake.

A run that fails backs off exponentially (15min, 30min, 60min, ... capped at
MAX_BACKOFF_SECONDS) instead of retrying at the normal cadence forever; the
backoff resets the moment a run succeeds again. Each cycle's output is also
scanned for rate-limit warnings so scheduler.log records how much throttling
pressure a run hit, not just whether it succeeded.

Run with:  python src/mastodon_scheduler.py
Stop with: Ctrl+C
"""

import logging
import logging.handlers
import subprocess
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
COLLECTOR_SCRIPT = Path(__file__).resolve().parent / "mastodon.py"
LOG_DIR = BASE_DIR / "log"

INTERVAL_MINUTES = 15
INTERVAL_SECONDS = INTERVAL_MINUTES * 60
MAX_BACKOFF_SECONDS = 4 * 3600  # never wait longer than this between retries after a failure
RATE_LIMIT_MARKER = "Rate limited"  # exact string fetch_hashtag_page() logs on a 429 in mastodon.py


def setup_logging() -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("mastodon_scheduler")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )

    file_handler = logging.handlers.RotatingFileHandler(
        LOG_DIR / "scheduler.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(fmt)
    logger.addHandler(console_handler)

    return logger


def run_once(logger: logging.Logger) -> int:
    """Run src/mastodon.py as its own process, exactly as a manual invocation would.

    Output is captured (not streamed live) so it can be scanned for rate-limit
    warnings -- the trade-off is that mastodon.py's own console lines only
    show up here after the run finishes, instead of live as it progresses.
    scraper.log itself is unaffected either way, since mastodon.py writes
    there directly regardless of how its stdout/stderr are consumed.
    """
    logger.info("Starting collection run (%s)", COLLECTOR_SCRIPT)
    started = time.monotonic()
    result = subprocess.run(
        [sys.executable, str(COLLECTOR_SCRIPT)],
        capture_output=True,
        text=True,
    )
    elapsed = time.monotonic() - started
    rate_limit_hits = result.stdout.count(RATE_LIMIT_MARKER) + result.stderr.count(RATE_LIMIT_MARKER)

    if result.returncode == 0:
        logger.info(
            "Collection run finished OK in %.1fs (%d rate-limit wait(s) hit)",
            elapsed,
            rate_limit_hits,
        )
    else:
        logger.error(
            "Collection run exited with code %d after %.1fs (%d rate-limit wait(s) hit) "
            "-- see log/scraper.log for details",
            result.returncode,
            elapsed,
            rate_limit_hits,
        )
    return result.returncode


def main() -> None:
    logger = setup_logging()
    logger.info(
        "=== Scheduler started: running %s every %d minutes (Ctrl+C to stop) ===",
        COLLECTOR_SCRIPT.name,
        INTERVAL_MINUTES,
    )

    consecutive_failures = 0
    try:
        while True:
            cycle_started = time.monotonic()
            returncode = run_once(logger)
            elapsed = time.monotonic() - cycle_started

            if returncode == 0:
                consecutive_failures = 0
                wait = max(0.0, INTERVAL_SECONDS - elapsed)
                if wait == 0.0:
                    logger.warning(
                        "Run took %.1fs, longer than the %d-minute interval -- "
                        "starting the next cycle immediately.",
                        elapsed,
                        INTERVAL_MINUTES,
                    )
                else:
                    logger.info("Next run in %.1f minutes.", wait / 60)
            else:
                consecutive_failures += 1
                wait = min(INTERVAL_SECONDS * (2**consecutive_failures), MAX_BACKOFF_SECONDS)
                logger.warning(
                    "Run failed (%d consecutive failure(s)) -- backing off, "
                    "next attempt in %.1f minutes.",
                    consecutive_failures,
                    wait / 60,
                )

            time.sleep(wait)
    except KeyboardInterrupt:
        logger.info("=== Scheduler stopped by user ===")


if __name__ == "__main__":
    main()
