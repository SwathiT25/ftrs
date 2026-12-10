# Hard wall-clock ceiling on how long any single SearchQuery may run before
# being auto-stopped. Nothing previously called request_job_stop() except a
# manual UI "Stop" click or a crash -- a job that was simply *slow* (a
# full-dump/keyword-mode run across all 61 sources with large archives, no
# recency cap) had no ceiling at all and could legitimately run for a full
# day or more (documented in CLAUDE.md's 2026-08-22 checkpoint), silently
# accumulating resource pressure the whole time. Confirmed live 2026-08-25:
# a single such run (search_id 744) ran for 22+ hours across a server
# restart, spawning fresh Selenium/Chrome processes the entire time, and
# was the direct cause of a full OS hang.
#
# This does NOT touch crawl/discovery logic at all -- it only calls the
# existing, already-plumbed-everywhere cooperative stop signal
# (request_job_stop / is_job_stopped, checked at dozens of sites throughout
# queue_manager.py) once a job has been "processing" longer than
# KS_MAX_JOB_DURATION_SECONDS. The graceful-abort path it triggers (final
# blocking sync, then status="aborted") already exists and is already used
# by the manual Stop button.
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from backend.database import SessionLocal
from backend.models import SearchQuery

_stop_event = threading.Event()
_watchdog_thread = None

_ALREADY_FLAGGED: set = set()  # search_ids we've already called request_job_stop() on this process


def _env_float(name: str, default: float) -> float:
    import os
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _max_job_duration_seconds() -> float:
    # 7h 45m: safety ceiling aligned just inside the 8-hour continuous scheduler
    # cadence so legitimate full-dump runs complete or hand off gracefully at the
    # 8-hour boundary without running indefinitely.
    return _env_float("KS_MAX_JOB_DURATION_SECONDS", 7.75 * 3600.0)


def _poll_interval_seconds() -> float:
    return _env_float("KS_JOB_DURATION_WATCHDOG_INTERVAL_SECONDS", 120.0)


def _check_once():
    from backend.queue_manager import request_job_stop

    max_age = timedelta(seconds=_max_job_duration_seconds())
    cutoff = datetime.now(timezone.utc) - max_age

    db = SessionLocal()
    try:
        stuck = db.scalars(
            select(SearchQuery).where(SearchQuery.status == "processing")
        ).all()
        for job in stuck:
            started = job.created_at
            if started is not None and started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            if started is None or started > cutoff:
                continue
            if job.id in _ALREADY_FLAGGED:
                continue
            _ALREADY_FLAGGED.add(job.id)
            msg = (
                f"Auto-stopped: exceeded the {max_age.total_seconds() / 3600:.1f}h "
                f"maximum job duration (KS_MAX_JOB_DURATION_SECONDS). This run was "
                f"still in progress but ran far longer than expected -- see "
                f"CLAUDE.md's job_watchdog notes if this recurs."
            )
            print(f"[JobDurationWatchdog] search_id={job.id}: {msg}")
            job.status_message = msg
            db.commit()
            request_job_stop(job.id)
    except Exception as e:
        print(f"[JobDurationWatchdog] Check failed (non-fatal): {e}")
    finally:
        db.close()


def _watchdog_loop():
    interval = _poll_interval_seconds()
    while not _stop_event.wait(interval):
        _check_once()


def start_job_duration_watchdog():
    global _watchdog_thread
    if _watchdog_thread and _watchdog_thread.is_alive():
        return
    _stop_event.clear()
    _watchdog_thread = threading.Thread(target=_watchdog_loop, name="JobDurationWatchdog", daemon=True)
    _watchdog_thread.start()


def stop_job_duration_watchdog():
    _stop_event.set()
