"""
scheduler.py
------------
Always-on background runner. Calls the full pipeline in main.py once every
RUN_INTERVAL_HOURS (see config.py / .env), forever, until stopped.

This is the file you actually run on the server:

    nohup python3 scheduler.py > output/logs/nohup.out 2>&1 &

  (or just use the provided start.sh / stop.sh, which wrap this for you
  and manage the PID file automatically.)

Behavior:
    - Logs a clear "cycle started / cycle finished" banner every run,
      to both the console and output/logs/collector.log.
    - One bad cycle (network outage, quota exhausted, bug, etc.) is caught
      and logged -- the daemon keeps running and simply tries again next
      interval. It never crashes the whole process.
    - Accounts for how long the pipeline itself took, so a 3-hour interval
      means "3 hours between run starts", not "3 hours of idle + N minutes
      of running".
    - Responds to Ctrl+C (SIGINT) or `kill` (SIGTERM) by finishing the
      current cycle and then exiting cleanly -- so `stop.sh` / a service
      manager can shut it down without corrupting an in-progress write.

To change how often it runs: edit RUN_INTERVAL_HOURS in .env (or
config.py) -- no other code needs to change.
"""

import time
import signal
from datetime import datetime, timedelta

from config import RUN_INTERVAL_HOURS, RUN_IMMEDIATELY_ON_START
from logger import get_logger
import main as pipeline

log = get_logger("scheduler")

_stop_requested = False


def _handle_stop_signal(signum, _frame):
    global _stop_requested
    log.info(
        "Received signal %s -- will stop after the current cycle finishes "
        "(not killing mid-run).",
        signum,
    )
    _stop_requested = True


signal.signal(signal.SIGTERM, _handle_stop_signal)
signal.signal(signal.SIGINT, _handle_stop_signal)


def _run_one_cycle() -> None:
    cycle_start = datetime.now()
    log.info("=" * 70)
    log.info("CYCLE START  %s", cycle_start.strftime("%Y-%m-%d %H:%M:%S"))
    log.info("=" * 70)

    try:
        pipeline.main()
    except Exception:
        # main() already catches per-username errors; this is a last-resort
        # net for anything unexpected (bad config, disk full, etc.) so the
        # scheduler survives and just retries next interval.
        log.exception("Cycle raised an unhandled error -- will retry next interval.")

    cycle_end = datetime.now()
    elapsed = (cycle_end - cycle_start).total_seconds()
    log.info("-" * 70)
    log.info(
        "CYCLE END    %s  (took %.1f min)",
        cycle_end.strftime("%Y-%m-%d %H:%M:%S"),
        elapsed / 60,
    )
    log.info("-" * 70)


def _sleep_until_next_cycle(elapsed_seconds: float) -> None:
    interval_seconds = RUN_INTERVAL_HOURS * 3600
    sleep_for = max(interval_seconds - elapsed_seconds, 0)
    next_run_at = datetime.now() + timedelta(seconds=sleep_for)
    log.info(
        "Sleeping ~%.1f min. Next cycle starts around %s.",
        sleep_for / 60,
        next_run_at.strftime("%Y-%m-%d %H:%M:%S"),
    )

    # Sleep in short chunks (instead of one long time.sleep) so a stop
    # signal is honored within seconds instead of waiting out the interval.
    slept = 0.0
    chunk = 5.0
    while slept < sleep_for and not _stop_requested:
        time.sleep(min(chunk, sleep_for - slept))
        slept += chunk


def run_forever() -> None:
    log.info(
        "### Scheduler starting -- pipeline will run every %.2f hour(s) ###",
        RUN_INTERVAL_HOURS,
    )

    if not RUN_IMMEDIATELY_ON_START:
        log.info("RUN_IMMEDIATELY_ON_START is false -- waiting one full interval before the first run.")
        _sleep_until_next_cycle(elapsed_seconds=0)

    while not _stop_requested:
        cycle_start = time.monotonic()
        _run_one_cycle()
        elapsed = time.monotonic() - cycle_start

        if _stop_requested:
            break

        _sleep_until_next_cycle(elapsed)

    log.info("### Scheduler stopped cleanly ###")


if __name__ == "__main__":
    run_forever()
