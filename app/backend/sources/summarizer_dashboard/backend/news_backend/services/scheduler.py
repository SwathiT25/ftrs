"""Daily digest scheduler.

One APScheduler cron job that, once a day at the configured time, searches
today's articles for the saved keyword (search_and_summarize with
date_from == date_to == today, reusing the same dateline-based "real
article date" logic the report generator already uses) and emails the
result. The job is rescheduled in place (reschedule()) whenever the API
saves new settings, so changing the time doesn't require restarting the
process.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from . import digest_store
from .emailer import EmailError, send_digest_email
from .summarizer_service import search_and_summarize

logger = logging.getLogger("backend.scheduler")

_JOB_ID = "daily_digest"
_DEFAULT_HOUR = 7
_DEFAULT_MINUTE = 0
_DEFAULT_TZ = "Asia/Kolkata"

_scheduler: AsyncIOScheduler | None = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_hhmm(value: str) -> tuple[int, int]:
    hour_str, minute_str = value.split(":")
    return int(hour_str), int(minute_str)


def _run_digest_job(*, force: bool = False) -> dict | None:
    """`force=True` (the "send test now" path) runs even if disabled or if
    it's not the scheduled time -- everything else about the run is
    identical to the real scheduled job, so a test send exercises the exact
    same code path."""
    settings = digest_store.load_settings()
    if not settings or (not force and not settings.get("enabled")):
        logger.info("daily digest skipped: not configured or disabled")
        return None

    keyword = settings["keyword"]
    today = date.today().isoformat()
    countries = settings.get("countries") or []
    root_codes = settings.get("root_codes") or []
    event_codes = settings.get("event_codes") or []
    logger.info(
        "running daily digest: keyword=%r date=%s countries=%s root_codes=%s event_codes=%s force=%s",
        keyword, today, countries, root_codes, event_codes, force,
    )

    entry = {"date": today, "keyword": keyword, "sent_at": _now_iso(), "count": 0}
    try:
        result = search_and_summarize(
            keyword, today, today, limit=20,
            countries=countries, root_codes=root_codes, event_codes=event_codes,
        )
    except Exception as exc:
        logger.exception("daily digest search failed for keyword=%r", keyword)
        entry.update(status="failed", error=str(exc))
        return digest_store.append_history(entry)

    entry["count"] = result["count"]
    if result["count"] == 0:
        entry["status"] = "no_results"
        logger.info("daily digest: no matching articles today for %r", keyword)
        return digest_store.append_history(entry)

    try:
        send_digest_email(
            to_email=settings["email"],
            keyword=keyword,
            report_date=today,
            summary=result["summary"],
            events=result["events"],
        )
        entry["status"] = "sent"
    except EmailError as exc:
        entry["status"] = "failed"
        entry["error"] = str(exc)

    return digest_store.append_history(entry)


def start() -> None:
    global _scheduler
    if _scheduler is not None:
        return
    settings = digest_store.load_settings()
    if settings:
        hour, minute = _parse_hhmm(settings.get("send_time", f"{_DEFAULT_HOUR:02d}:{_DEFAULT_MINUTE:02d}"))
        tz = settings.get("timezone", _DEFAULT_TZ)
    else:
        hour, minute, tz = _DEFAULT_HOUR, _DEFAULT_MINUTE, _DEFAULT_TZ

    _scheduler = AsyncIOScheduler()
    _scheduler.add_job(
        _run_digest_job,
        trigger=CronTrigger(hour=hour, minute=minute, timezone=tz),
        id=_JOB_ID,
        replace_existing=True,
    )
    _scheduler.start()
    logger.info("daily digest scheduler started: %02d:%02d %s", hour, minute, tz)


def stop() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None


def reschedule(send_time: str, timezone_name: str) -> None:
    """Called by the settings API after every save so the next run reflects
    whatever time the user just picked."""
    if _scheduler is None:
        return
    hour, minute = _parse_hhmm(send_time)
    _scheduler.reschedule_job(_JOB_ID, trigger=CronTrigger(hour=hour, minute=minute, timezone=timezone_name))
    logger.info("daily digest rescheduled: %02d:%02d %s", hour, minute, timezone_name)


def run_now() -> dict | None:
    """Synchronous and potentially slow (live search + rerank + LLM call +
    SMTP) -- callers on the async request path must run this in a thread
    (see routers/digest.py)."""
    return _run_digest_job(force=True)
