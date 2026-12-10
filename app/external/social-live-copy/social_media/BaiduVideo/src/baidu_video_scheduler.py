"""
APScheduler wrapper: runs src/baidu_video_data.py every 6 hours.

Review 6 fixes
--------------
* uses sys.executable (the interpreter/venv running the scheduler), not a
  bare "python" from PATH
* hard timeout (SCRAPER_TIMEOUT_MINUTES, default 300): a hung browser/search run is
  killed instead of blocking every future run
* child stdout/stderr are captured and logged to logs/baidu_video_scheduler.log
  (tail on failure) instead of vanishing
* exit codes are interpreted: 0 ok, 3 partial/truncated (logged as WARNING,
  needs attention), anything else = failure
* max_instances=1 + coalesce, and the first run goes through the scheduler
  rather than blocking before it starts
"""

import logging
import os
import subprocess
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from apscheduler.schedulers.blocking import BlockingScheduler

BASE_DIR = Path(__file__).resolve().parent.parent
SCRIPT = BASE_DIR / "src" / "baidu_video_data.py"
LOG_DIR = BASE_DIR / "logs"

INTERVAL_HOURS = 6
TIMEOUT_MINUTES = int(os.getenv("SCRAPER_TIMEOUT_MINUTES", "300"))
TAIL_LINES = 40

EXIT_OK, EXIT_PARTIAL = 0, 3

log = logging.getLogger("BaiduVideoScheduler")


def _setup_logging():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log.setLevel(logging.INFO)
    log.handlers.clear()
    fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = RotatingFileHandler(LOG_DIR / "baidu_video_scheduler.log", maxBytes=2_000_000,
                             backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    log.addHandler(fh)
    log.addHandler(ch)


def _tail(text, n=TAIL_LINES):
    lines = (text or "").strip().splitlines()
    return "\n".join(lines[-n:])


def run_baidu_video_scraper():
    log.info("Starting %s with %s (timeout %d min)", SCRIPT.name, sys.executable, TIMEOUT_MINUTES)
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    try:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT)], cwd=str(BASE_DIR), env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=TIMEOUT_MINUTES * 60,
        )
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        log.error("TIMEOUT after %d min -- child was killed. Last output:\n%s", TIMEOUT_MINUTES, _tail(out))
        return
    except Exception:
        log.exception("Could not launch the scraper")
        return

    if proc.returncode == EXIT_OK:
        log.info("Scraper finished OK")
    elif proc.returncode == EXIT_PARTIAL:
        log.warning("Scraper finished PARTIAL/TRUNCATED (exit 3) -- data incomplete or some rows failed. "
                    "Last output:\n%s", _tail(proc.stdout))
    else:
        log.error("Scraper FAILED (exit %s).\n--- stdout (tail) ---\n%s\n--- stderr (tail) ---\n%s",
                  proc.returncode, _tail(proc.stdout), _tail(proc.stderr))


if __name__ == "__main__":
    _setup_logging()
    scheduler = BlockingScheduler()

    # Every keyword is searched every run; the 24h window means a 6h cadence never misses a video.
    scheduler.add_job(
        run_baidu_video_scraper, "interval", hours=INTERVAL_HOURS,
        next_run_time=datetime.now(),      # first run immediately, via the scheduler
        max_instances=1, coalesce=True, misfire_grace_time=3600,
    )
    log.info("Baidu Video APScheduler started; running every %d hours.", INTERVAL_HOURS)

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        log.info("Scheduler stopped.")
