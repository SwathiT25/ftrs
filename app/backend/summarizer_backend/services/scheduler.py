"""Daily digest scheduler.

A once-a-minute ticker (_tick) reads every user's saved settings from the database and runs the
digests whose send time has arrived in the user's own timezone and that haven't completed today.
Because the schedule is read from the database on every tick, a saved change takes effect in
every process at once, and the cross-process lock in _run_digest_job plus the "already completed
today" check make sure only one process sends each digest. Each run covers the 24 hours before
it fires (see _run_digest_job_locked) and emails the result.
"""
from __future__ import annotations

import logging
import os
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from . import digest_store
from .emailer import EmailError, send_digest_email
from . import gdelt_filters, taxonomy_v4
from .summarizer_service import _DAY_TZ, search_and_summarize

logger = logging.getLogger("backend.scheduler")

_DEFAULT_HOUR = 7
_DEFAULT_MINUTE = 0
_DEFAULT_TZ = "Asia/Kolkata"

_scheduler: AsyncIOScheduler | None = None
# A digest whose fire time is missed (event loop busy, brief restart) still runs within this
# window instead of being silently skipped (APScheduler's default grace is 1 second).
_JOB_DEFAULTS = {"misfire_grace_time": 3600, "coalesce": True, "max_instances": 1}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_hhmm(value: str) -> tuple[int, int]:
    hour_str, minute_str = value.split(":")
    return int(hour_str), int(minute_str)


# Failure categories a run can record (digest_history.error_kind). The UI turns each into a plain-language reason and
# a suggested action; the raw error text is kept next to it for anyone who needs the detail.
_EMAIL_KINDS = {"quota": "smtp_quota", "auth": "smtp_auth", "transient": "smtp_transient",
                "config": "smtp_config", "permanent": "smtp_rejected"}


def classify_error(exc: BaseException | str) -> str:
    """A short machine category for why a run failed: smtp_quota, smtp_auth, smtp_transient, smtp_config,
    smtp_rejected, llm_unavailable, search_unavailable, database, or other."""
    if isinstance(exc, EmailError):
        return _EMAIL_KINDS.get(exc.kind, "smtp_rejected")
    text = str(exc).lower()
    name = type(exc).__name__.lower() if not isinstance(exc, str) else ""
    if "llm" in text or "summarization" in text:
        return "llm_unavailable"
    if "search failed" in text or "opensearch" in text or "elasticsearch" in text:
        return "search_unavailable"
    if "psycopg" in name or "operationalerror" in name or "could not connect" in text or "connection refused" in text:
        return "database"
    return "other"


def _tracking(settings: dict, *, force: bool, send_at: datetime, user_id: int) -> dict:
    """The per-run fields stored beside the outcome: who it was addressed to, which send-time slot it belongs to,
    whether it was scheduled or a test, and which attempt of the slot this is."""
    attempt = None
    if not force:
        try:
            attempt = digest_store.today_attempts(user_id, send_at)[1] + 1
        except Exception:
            logger.exception("daily digest user_id=%s: could not count earlier attempts", user_id)
    return {
        "recipients": list(settings.get("to_emails") or []),
        "scheduled_for": None if force else send_at.isoformat(),
        "run_type": "test" if force else "scheduled",
        "attempt": attempt,
    }


def _run_digest_job(user_id: int, *, force: bool = False) -> dict | None:
    # Every deployment registers this same cron job; only one may send it.
    with digest_store.digest_lock(user_id) as acquired:
        if not acquired:
            logger.info("daily digest for user_id=%s is running in another process; skipping", user_id)
            return None
        return _run_digest_job_locked(user_id, force=force)


def _run_digest_job_locked(user_id: int, *, force: bool = False) -> dict | None:
    """`force=True` (the "send test now" path) runs even if disabled or if
    it's not the scheduled time -- everything else about the run is
    identical to the real scheduled job, so a test send exercises the exact
    same code path."""
    settings = digest_store.load_settings(user_id)
    if not settings or (not force and not settings.get("enabled")):
        logger.info("daily digest skipped for user_id=%s: not configured or disabled", user_id)
        return None

    taxonomy_codes = settings.get("taxonomy_codes") or []
    # Country focus (the "countries" setting): folded into every search query. Empty = no focus.
    try:
        focus_countries = gdelt_filters.country_names(settings.get("countries") or [])
    except Exception:
        logger.exception("daily digest user_id=%s: country list unavailable; running without country focus", user_id)
        focus_countries = []
    taxonomy_queries, _ = taxonomy_v4.search_specs(taxonomy_codes)
    # What this digest is about, for the email subject and history: the typed keywords and/or
    # the selected taxonomy topics, and the country focus.
    keyword = " + ".join(p for p in (settings["keyword"].strip(), taxonomy_v4.describe(taxonomy_codes)) if p)
    if focus_countries:
        keyword += f" — {', '.join(focus_countries)}"
    try:
        user_tz = ZoneInfo(settings.get("timezone") or _DEFAULT_TZ)
    except Exception:
        user_tz = ZoneInfo(_DEFAULT_TZ)
    now = datetime.now(timezone.utc)
    local_now, send_at = _local_send_time(settings, now)
    # The report date is the user's own local date, and the digest covers the 24 hours before
    # it fires. It used to search date.today() (the server's calendar day), so a 07:00 digest
    # covered only the hours since midnight -- and, before the day-timezone fix, only the 1.5 h
    # since UTC midnight -- missing all of yesterday's news. A scheduled run belongs to its send
    # slot's date, which is yesterday's when a late-evening digest is caught up after midnight.
    today = (local_now if force else send_at).date().isoformat()
    # A scheduled digest covers exactly the 24 h ending at its send time, even when it runs a
    # few minutes late (a 12:02 digest that ran at 12:13 used to cover 12:13 -> 12:13).
    # Send Test Now covers the 24 h up to the click.
    window_end = now if force else send_at.astimezone(timezone.utc)
    window = (window_end - timedelta(hours=24), window_end)
    search_from = window[0].astimezone(_DAY_TZ).date().isoformat()
    search_to = window[1].astimezone(_DAY_TZ).date().isoformat()
    if not force:
        if digest_store.already_ran(user_id, send_at):
            logger.info("daily digest for user_id=%s already sent for today's %s run; skipping",
                        user_id, settings.get("send_time"))
            return None
    countries = focus_countries
    # The thematic root/event code filters were removed from the Daily Digest page (2026-10-18). Rows saved before that
    # may still carry codes; honouring them would silently narrow the search with a filter nobody can see or edit.
    root_codes: list[str] = []
    event_codes: list[str] = []
    logger.info(
        "running daily digest for user_id=%s: keyword=%r date=%s countries=%s root_codes=%s "
        "event_codes=%s force=%s",
        user_id, keyword, today, countries, root_codes, event_codes, force,
    )

    entry = {"date": today, "keyword": keyword, "sent_at": _now_iso(), "count": 0,
             **_tracking(settings, force=force, send_at=send_at, user_id=user_id)}
    try:
        result = search_and_summarize(
            settings["keyword"], search_from, search_to, limit=20,
            root_codes=root_codes, event_codes=event_codes,
            time_window=window, taxonomy_queries=taxonomy_queries, focus_countries=focus_countries,
            focus_country_codes=settings.get("countries") or [],
            strict=True,          # an LLM outage fails (and is retried) instead of mailing the placeholder text
        )
    except Exception as exc:
        logger.exception("daily digest search failed for user_id=%s keyword=%r", user_id, keyword)
        entry.update(status="failed", error=str(exc), error_kind=classify_error(exc))
        return digest_store.append_history(user_id, entry)

    entry["count"] = result["count"]
    all_sources = result.get("all_sources") or []
    # Complete mode can turn up a real, sizeable inventory even when the
    # curated/reranked narrative found nothing worth naming (exactly the gap
    # this whole feature exists to close) -- only skip the send when BOTH are
    # empty, not just the narrative's own count.
    if result["count"] == 0 and not all_sources:
        entry["status"] = "no_results"
        logger.info("daily digest: no matching articles today for user_id=%s %r", user_id, keyword)
        return digest_store.append_history(user_id, entry)

    # Send flag (scheduled digests): claimed after the digest exists and before it is mailed, so two processes that both got
    # this far cannot both send it. "Send test now" (force) is a deliberate extra mail and is not claimed.
    claimed_for = None
    if not force:
        claimed_for = send_at
        if not digest_store.claim_send(user_id, claimed_for, f"{socket.gethostname()}:{os.getpid()}"):
            logger.info("daily digest for user_id=%s: today's send already claimed by another process; not sending", user_id)
            return None
    try:
        send_digest_email(
            to_emails=settings["to_emails"],
            keyword=keyword,
            report_date=today,
            summary=result["summary"],
            events=result["events"],
            summary_sources=result.get("summary_sources"),
        )
        entry["status"] = "sent"
    except Exception as exc:
        # Any failure while building or sending the mail, not only EmailError: an unhandled one used to skip the
        # history row AND leave the claim held, so every minute for the next 20 min the whole search + LLM ran again
        # only to lose the claim at the end.
        if not isinstance(exc, EmailError):
            logger.exception("daily digest send failed for user_id=%s keyword=%r", user_id, keyword)
        entry["status"] = "failed"
        entry["error"] = str(exc)
        entry["error_kind"] = classify_error(exc)
        if claimed_for is not None:
            digest_store.release_send(user_id, claimed_for)      # a failed send must stay retryable

    return digest_store.append_history(user_id, entry)


# Digest ticker: every minute, re-read every user's settings from the database and run whichever
# digests are due. This replaced one in-memory CronTrigger per user, registered at process start:
# a Save only rescheduled the job inside the one process that served the request, so every other
# process (other workers, other deployments sharing the database) kept firing at the OLD time
# until it was restarted -- a time changed to 19:45 kept firing at 16:50 and never at 19:45.
_TICK_SECONDS = 60
# A digest whose time passed while no process was ticking still goes out, up to this long after.
_DUE_WINDOW = timedelta(hours=6)
# Failed sends (SMTP down, search outage) are retried, spaced out, a few times a day at most.
_MAX_FAILED_ATTEMPTS = 3
_RETRY_GAP = timedelta(minutes=15)
_TICK_JOB_ID = "daily_digest_ticker"
_WORKERS = 4
_pool: ThreadPoolExecutor | None = None
_in_flight: set[int] = set()
_in_flight_lock = threading.Lock()


def _settings_existed_at(settings: dict, when: datetime) -> bool:
    """False only when the saved settings are provably newer than ``when`` (saved after that slot, so that slot was
    never theirs to send). A row without a readable ``updated_at`` counts as existing."""
    raw = settings.get("updated_at")
    if not raw:
        return True
    try:
        saved = datetime.fromisoformat(raw) if isinstance(raw, str) else raw
        if saved.tzinfo is None:
            saved = saved.replace(tzinfo=timezone.utc)
        return saved <= when
    except Exception:
        return True


def _local_send_time(settings: dict, now: datetime) -> tuple[datetime, datetime]:
    """(now in the user's timezone, the send-time slot this moment belongs to, in that timezone).

    Normally that is today's send time. When today's has not come yet but YESTERDAY's slot is still inside the
    catch-up window (_DUE_WINDOW) -- a late-evening send time such as 23:50, checked again after local midnight -- it
    is yesterday's, so the retries and the 6 h grace keep working past midnight instead of stopping at 00:00. Settings
    saved after that slot do not inherit it: moving the time to 22:00 at 02:00 must not mail for "yesterday 22:00"."""
    tz = ZoneInfo(settings.get("timezone") or _DEFAULT_TZ)
    local_now = now.astimezone(tz)
    hour, minute = _parse_hhmm(settings.get("send_time") or f"{_DEFAULT_HOUR:02d}:{_DEFAULT_MINUTE:02d}")
    send_at = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if send_at > local_now:
        previous = send_at - timedelta(days=1)
        if local_now < previous + _DUE_WINDOW and _settings_existed_at(settings, previous):
            send_at = previous
    return local_now, send_at


def _is_due(settings: dict, now: datetime) -> bool:
    if not settings.get("enabled"):
        return False
    local_now, send_at = _local_send_time(settings, now)
    if not (send_at <= local_now < send_at + _DUE_WINDOW):
        return False
    done, failed, last_failed_at = digest_store.today_attempts(settings["user_id"], send_at)
    if done or failed >= _MAX_FAILED_ATTEMPTS:
        return False
    return last_failed_at is None or now - last_failed_at >= _RETRY_GAP


def _parse_dt(value) -> datetime | None:
    if not value:
        return None
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _slot_after(settings: dict, slot: datetime) -> datetime:
    """The same wall-clock send time one calendar day after ``slot``, in the user's zone."""
    tz = ZoneInfo(settings.get("timezone") or _DEFAULT_TZ)
    hour, minute = _parse_hhmm(settings.get("send_time") or f"{_DEFAULT_HOUR:02d}:{_DEFAULT_MINUTE:02d}")
    nxt = slot.astimezone(tz) + timedelta(days=1)
    return nxt.replace(hour=hour, minute=minute, second=0, microsecond=0)


def build_status(settings: dict | None, history: list[dict], now: datetime) -> dict:
    """Where this user's daily digest stands right now, for the status card. Pure: the saved settings, the run history
    (newest first, as digest_store.load_history returns it) and the current time in, a plain dict out.

    ``state`` is one of: not_configured, paused, scheduled (waiting for today's send time), due (send time has passed,
    first attempt about to run), retrying (an attempt failed, the next is waiting out the retry gap), sent (this send
    time is done: sent, or nothing matched), gave_up (the failed-attempt cap was hit), missed (the catch-up window
    ended with nothing sent). It mirrors _is_due, so the card never promises a run the ticker will not make."""
    scheduled = [e for e in history if (e.get("run_type") or "scheduled") != "test"]
    totals = {"sent": 0, "failed": 0, "no_results": 0, "tests": len(history) - len(scheduled)}
    for e in scheduled:
        if e.get("status") in totals:
            totals[e["status"]] += 1
    failures_in_a_row = 0
    for e in scheduled:                                   # newest first
        if e.get("status") != "failed":
            break
        failures_in_a_row += 1
    out = {
        "configured": bool(settings), "state": "not_configured", "enabled": False,
        "now": now.isoformat(), "slot": None, "next_run": None, "next_retry_at": None,
        "attempts_in_slot": 0, "max_attempts": _MAX_FAILED_ATTEMPTS, "retry_gap_minutes": int(_RETRY_GAP.total_seconds() // 60),
        "catch_up_hours": int(_DUE_WINDOW.total_seconds() // 3600),
        "totals": totals, "failures_in_a_row": failures_in_a_row,
        "last_run": history[0] if history else None,
        "last_success": next((e for e in history if e.get("status") == "sent"), None),
        "settings": None,
    }
    if not settings:
        return out
    out["enabled"] = bool(settings.get("enabled"))
    out["settings"] = {k: settings.get(k) for k in (
        "keyword", "taxonomy_codes", "countries", "to_emails", "send_time", "timezone", "enabled", "updated_at")}
    local_now, slot = _local_send_time(settings, now)
    out["slot"] = slot.isoformat()
    in_slot = [e for e in scheduled if (_parse_dt(e.get("sent_at")) or datetime.min.replace(tzinfo=timezone.utc)) >= slot]
    done = any(e.get("status") in ("sent", "no_results") for e in in_slot)
    failed = [e for e in in_slot if e.get("status") == "failed"]
    out["attempts_in_slot"] = len(failed)
    next_slot = _slot_after(settings, slot)

    if not out["enabled"]:
        out["state"] = "paused"
    elif done:
        out["state"], out["next_run"] = "sent", next_slot.isoformat()
    elif local_now < slot:
        out["state"], out["next_run"] = "scheduled", slot.isoformat()
    elif local_now >= slot + _DUE_WINDOW:
        out["state"], out["next_run"] = "missed", next_slot.isoformat()
    elif len(failed) >= _MAX_FAILED_ATTEMPTS:
        out["state"], out["next_run"] = "gave_up", next_slot.isoformat()
    elif not failed:
        out["state"], out["next_run"] = "due", now.isoformat()
    else:
        last_failed = max(filter(None, (_parse_dt(e.get("sent_at")) for e in failed)), default=None)
        retry_at = max(now, last_failed + _RETRY_GAP) if last_failed else now
        out["state"], out["next_retry_at"], out["next_run"] = "retrying", retry_at.isoformat(), retry_at.isoformat()
    return out


def _tick() -> None:
    now = datetime.now(timezone.utc)
    try:
        all_settings = digest_store.list_all_settings()
    except Exception:
        logger.exception("daily digest ticker: could not load settings")
        return
    for settings in all_settings:
        user_id = settings["user_id"]
        try:
            if not _is_due(settings, now):
                continue
        except Exception:
            # One user's bad row must not stop everyone else's digest.
            logger.exception("daily digest ticker: user_id=%s could not be checked", user_id)
            continue
        with _in_flight_lock:
            if user_id in _in_flight:
                continue  # still running from an earlier tick
            _in_flight.add(user_id)
        # In parallel: each digest takes 1-2 min (search + LLM + mail), so running them one after
        # another inside the tick delayed every user who shares a send time.
        _pool.submit(_run_due_digest, user_id)


def _run_due_digest(user_id: int) -> None:
    try:
        _run_digest_job(user_id)
    except Exception:
        logger.exception("daily digest ticker: user_id=%s failed", user_id)
    finally:
        with _in_flight_lock:
            _in_flight.discard(user_id)


def start() -> None:
    global _scheduler, _pool
    if _scheduler is not None:
        return
    _pool = ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix="daily-digest")
    _scheduler = AsyncIOScheduler(job_defaults=_JOB_DEFAULTS)
    _scheduler.add_job(_tick, trigger=IntervalTrigger(seconds=_TICK_SECONDS), id=_TICK_JOB_ID,
                       replace_existing=True)
    _scheduler.start()
    logger.info("daily digest ticker started: checking every %ds", _TICK_SECONDS)


def stop() -> None:
    global _scheduler, _pool
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
    if _pool is not None:
        _pool.shutdown(wait=False)
        _pool = None


def reschedule(user_id: int, send_time: str, timezone_name: str) -> None:
    """Kept for the settings API: nothing to do any more -- the ticker reads the saved settings
    from the database every minute, in every process, so a save takes effect everywhere."""
    logger.info("daily digest settings saved for user_id=%s: %s %s", user_id, send_time, timezone_name)


class DigestBusyError(RuntimeError):
    """This user's digest is already being run by another request/process."""


def run_now(user_id: int) -> dict | None:
    """Synchronous and potentially slow (live search + rerank + LLM call +
    SMTP) -- callers on the async request path must run this in a thread
    (see routers/digest.py). Runs immediately regardless of send time, the enabled flag or
    whether today's digest already went out."""
    with digest_store.digest_lock(user_id) as acquired:
        if not acquired:
            raise DigestBusyError(f"daily digest for user_id={user_id} is already running")
        return _run_digest_job_locked(user_id, force=True)
