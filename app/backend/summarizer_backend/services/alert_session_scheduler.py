"""Alert Session scheduler.

Deliberately NOT one APScheduler job per session (which would fight the "arbitrary downtime
must self-heal via a catch-up loop" requirement -- an exact-fire-time trigger has nothing useful
to do differently after a missed fire). Instead: its own AsyncIOScheduler instance, fully
decoupled from services/scheduler.py's Daily Digest scheduler, running one ticker job every
minute. Each tick hands every session with a closed window to a small worker pool; any windows
missed while the process was down are caught up the same way, as
alert_session_runner.process_due_windows documents.

Every minute and in parallel because the old 5-minute, one-session-after-another tick sent
alerts a median 5 and up to 59 minutes after their set time: each session's search + LLM + mail
takes 1-2 minutes, so at a busy boundary (many sessions at the same time) the last ones waited
for all the others.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from . import alert_session_runner as runner
from . import alert_session_store as store
from . import taxonomy_store

logger = logging.getLogger("backend.alert_session_scheduler")

_JOB_ID = "alert_sessions_ticker"
_TICK_SECONDS = 60
_WORKERS = 4
# Every Nth tick every active session is handed to the pool even if nothing is due, so failed
# deliveries get retried and backed-off failed windows get their retry.
_FULL_PASS_EVERY = 5

_scheduler: AsyncIOScheduler | None = None
_pool: ThreadPoolExecutor | None = None
_in_flight: set[int] = set()
_in_flight_lock = threading.Lock()
_tick_count = 0


def _is_due(session: dict, now: datetime) -> bool:
    """A scheduled window has closed (or the session has never been anchored yet)."""
    watermark = session.get("last_window_end")
    if watermark is None:
        return True
    try:
        tz = ZoneInfo(session["timezone"])
        times = runner.session_times_minutes(session)
        return runner.next_boundary_after(watermark.astimezone(tz), times, tz) <= now
    except Exception:
        return True  # let process_due_windows log the real problem


def _process(session: dict) -> None:
    try:
        runs = runner.process_due_windows(session)
        if runs:
            logger.info("alert session %s: processed %d window(s)", session["id"], len(runs))
    except Exception:
        # One session's bug must not stop the others.
        logger.exception("alert session %s: tick failed", session.get("id"))
    finally:
        with _in_flight_lock:
            _in_flight.discard(session["id"])


def _ensure_schema() -> bool:
    """The alert_sessions schema and the taxonomy rows, ensured once per process (ensure_taxonomy_loaded is a no-op
    after its first success). Called at start AND from every tick: a database that is down when the process boots must
    delay the scheduler, not kill it for the life of the process."""
    try:
        taxonomy_store.ensure_taxonomy_loaded()
        return True
    except Exception:
        logger.exception("alert session scheduler: schema/taxonomy not ready yet; will retry on the next tick")
        return False


def _tick() -> None:
    global _tick_count
    _tick_count += 1
    full_pass = _tick_count % _FULL_PASS_EVERY == 0
    if not _ensure_schema():
        return
    try:
        sessions = store.list_active_sessions()
    except Exception:
        logger.exception("alert session ticker: failed to list active sessions")
        return
    now = datetime.now(timezone.utc)
    for session in sessions:
        if not (full_pass or _is_due(session, now)):
            continue
        with _in_flight_lock:
            if session["id"] in _in_flight:
                continue  # still being processed from an earlier tick
            _in_flight.add(session["id"])
        _pool.submit(_process, session)


def start() -> None:
    global _scheduler, _pool
    if _scheduler is not None:
        return
    # Not fatal: when the database is unreachable at boot this used to raise, the caller logged it, and _scheduler
    # stayed None -- alert sessions then never ran until someone restarted the process.
    _ensure_schema()
    _pool = ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix="alert-session")
    _scheduler = AsyncIOScheduler()
    _scheduler.add_job(
        _tick, trigger=IntervalTrigger(seconds=_TICK_SECONDS), id=_JOB_ID, replace_existing=True,
        max_instances=1, coalesce=True,
    )
    _scheduler.start()
    logger.info("alert session scheduler started: ticking every %ds, %d workers", _TICK_SECONDS, _WORKERS)


def stop() -> None:
    global _scheduler, _pool
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
    if _pool is not None:
        _pool.shutdown(wait=False)
        _pool = None


def run_now(session_id: int) -> list[dict]:
    """Synchronous, potentially slow (live search + rerank + LLM call + SMTP per recipient) --
    callers on the async request path must run this in a thread (see routers/alert_sessions.py).
    Delivers immediately (see alert_session_runner.run_now): closed windows are processed as
    the ticker would, otherwise the window in progress is sent now and the next scheduled alert
    continues from this moment -- nothing is sent twice or skipped."""
    session = store.get_session(session_id)
    if session is None:
        raise ValueError(f"no such alert session: {session_id}")
    return runner.run_now(session)


def next_run(session: dict) -> str | None:
    """Pure computed value -- there is no per-session APScheduler job to query anymore. None for
    a non-active session (a paused/deleted session has no scheduled next run)."""
    if session["status"] != "active":
        return None
    tz = ZoneInfo(session["timezone"])
    now = datetime.now(timezone.utc).astimezone(tz)
    times_minutes = runner.session_times_minutes(session)
    boundary = runner.grid_boundary_at_or_before(now, times_minutes, tz)
    return runner.next_boundary_after(boundary, times_minutes, tz).isoformat()
