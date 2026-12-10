"""Auto-transition feedback items between development statuses.

Each status in ``feedback_statuses`` may define:
  * ``auto_after_hours`` — hours spent in that status before moving
  * ``auto_next_status_id`` — destination status
  * ``auto_developer_remarks`` — remarks written on the transition

A single interval ticker applies due transitions. Missed windows while the
process was down are caught on the next tick (same pattern as alert sessions).
"""

from __future__ import annotations

import logging
import threading

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from . import customer_store

logger = logging.getLogger("backend.feedback.auto_status")

_JOB_ID = "feedback_auto_status_ticker"
_TICK_SECONDS = 300  # 5 minutes

_scheduler: AsyncIOScheduler | None = None
_lock = threading.Lock()
_running = False


def _tick() -> None:
    global _running
    with _lock:
        if _running:
            return
        _running = True
    try:
        result = customer_store.apply_due_auto_status_transitions()
        moved = int(result.get("moved") or 0)
        if moved:
            logger.info("auto-status: moved %d item(s)", moved)
    except Exception:
        logger.exception("auto-status tick failed")
    finally:
        with _lock:
            _running = False


def start() -> None:
    global _scheduler
    if _scheduler is not None:
        return
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        _tick,
        IntervalTrigger(seconds=_TICK_SECONDS),
        id=_JOB_ID,
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    _scheduler = scheduler
    logger.info("feedback auto-status scheduler started (every %ss)", _TICK_SECONDS)
    # Catch up anything already due without waiting for the first interval.
    try:
        _tick()
    except Exception:
        logger.exception("auto-status startup catch-up failed")


def stop() -> None:
    global _scheduler
    if _scheduler is None:
        return
    try:
        _scheduler.shutdown(wait=False)
    except Exception:
        logger.exception("feedback auto-status scheduler stop failed")
    _scheduler = None
    logger.info("feedback auto-status scheduler stopped")
