"""Window-scoped processing pipeline for Alert Sessions.

Zero changes to summarizer_service.py -- this module reuses search_and_summarize() completely
as-is (the same function the existing Daily Digest calls) and narrows its output client-side,
here only. There is no article-level topic classifier anywhere in this codebase (see
taxonomy_store.py's module docstring): a selected topic code turns into a search query built
from that topic's own `keywords` column, exactly the same retrieval mechanism as a session's
free-text keywords -- just a second, independently-sourced term set. The two are always merged
into ONE search_and_summarize call (every keyword and every topic-derived term as its own BM25 +
vector search, results unioned, one real LLM report over the combined pool) -- there used to be
a per-session AND/OR choice that instead ran the two sets as separate searches and intersected
the results, but that produced no real narrative summary for the intersection (re-summarizing an
already-intersected set isn't something search_and_summarize's signature supports) and needed
every article to appear in both searches to survive at all. Removed in favor of always
considering the full union of keyword-side and topic-side articles in one genuine report.

Grid: windows run from one set alert time to the next, in the session's own timezone, at the
times-of-day session_times_minutes() returns for that session -- either an even preset step
(interval_hours, one of 6/8/12/24) or an arbitrary sorted custom_times list ("HH:MM" strings).
Both modes reduce to the same sorted-minutes-since-midnight representation, so
grid_boundary_at_or_before()/next_boundary_after() below are the single source of truth for
boundary math regardless of which mode produced the times. `last_window_end` is the persistent
watermark; process_due_windows() below loops through every elapsed-but-unprocessed boundary one
at a time (never merging several missed windows into one, never advancing past a failed window)
so a period of downtime self-heals into a sequence of individually-recorded runs on the next
tick, exactly matching what was live at each boundary.
"""

from __future__ import annotations

import logging
import os
import re
import socket
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import alert_session_store as store
from . import taxonomy_store
from . import gdelt_filters, satp_lane, taxonomy_v4
from .emailer import EmailError, send_session_alert_email
from .summarizer_service import _DAY_TZ, search_and_summarize

logger = logging.getLogger("backend.alert_session_runner")

# Generous candidate pool before the precise window filter below narrows it -- search_and_
# summarize's own top-N rank cap must not silently drop window-relevant articles before this
# module's filter even sees them (a whole day's top 20 might contain none from a 6h slice).
_CANDIDATE_LIMIT = 200
# What actually goes in the run/email once window-filtered.
_DISPLAY_LIMIT = 20
# At most this many overdue windows are processed per call; the rest continue on the next tick,
# so one session's long backlog can't monopolise the ticker for every other session.
_MAX_WINDOWS_PER_CALL = int(os.environ.get("ALERT_SESSION_MAX_WINDOWS_PER_TICK", "4"))
# Failed-window retry back-off: 5, 10, 20, 40, 60, 60 ... minutes after each failed attempt.
_RETRY_BASE_MINUTES = 5
_RETRY_MAX_MINUTES = 60
# Failed deliveries are retried (no new search, same stored run) for this long after the run,
# at most once per gap.
_DELIVERY_RETRY_MAX_AGE_HOURS = int(os.environ.get("ALERT_DELIVERY_RETRY_HOURS", "6"))
_DELIVERY_RETRY_GAP_MINUTES = int(os.environ.get("ALERT_DELIVERY_RETRY_GAP_MINUTES", "30"))
# A Run now report never covers less than this (see adhoc_window_start).
_MIN_ADHOC_WINDOW = timedelta(minutes=1)


def _parse_hhmm(value: str) -> int:
    """"HH:MM" -> minutes since midnight."""
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def session_times_minutes(session: dict) -> list[int]:
    """The session's alert times as a sorted, deduped list of minutes-since-midnight -- either
    its custom_times (custom mode) or the even preset expansion of interval_hours (preset mode).
    Exactly one of the two is set per the DB CHECK (alert_sessions_schedule_mode_check).

    Only the times the user actually set. Each window runs from the previous set time to the
    next one -- with a single daily time that is a full 24 h (yesterday 15:00 -> today 15:00).
    Custom mode used to add midnight as a hidden extra boundary, which sent an alert at 12:00 AM
    that nobody had set (18 of 44 runs in one 36 h audit). Preset intervals (6/8/12/24 h) start
    at 00:00 by definition, and that is what the UI lists for them."""
    custom_times = session.get("custom_times")
    if custom_times:
        return sorted({_parse_hhmm(t) for t in custom_times})
    interval_hours = session["interval_hours"]
    return list(range(0, 24 * 60, interval_hours * 60))


def grid_boundary_at_or_before(dt: datetime, times_minutes: list[int], tz: ZoneInfo) -> datetime:
    """The most recent grid boundary at or before `dt`: the latest entry in `times_minutes` (local
    midnight in `tz`, plus that many minutes) that doesn't exceed `dt`'s own calendar day and
    time-of-day -- wrapping to the previous day's last entry if `dt` falls before today's first
    one. The single source of truth for every boundary -- both this module and the API's "current
    window"/"next run" display call it, so they can never disagree."""
    local = dt.astimezone(tz)
    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    elapsed_minutes = (local - day_start).total_seconds() / 60
    candidates = [m for m in times_minutes if m <= elapsed_minutes]
    if candidates:
        return day_start + timedelta(minutes=max(candidates))
    return day_start - timedelta(days=1) + timedelta(minutes=max(times_minutes))


def next_boundary_after(boundary: datetime, times_minutes: list[int], tz: ZoneInfo) -> datetime:
    """The next grid boundary strictly after `boundary` (which is assumed to already sit exactly
    on one of `times_minutes`) -- the next later entry the same calendar day, or the first entry
    of the following day once the day's last one has passed."""
    local = boundary.astimezone(tz)
    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    elapsed_minutes = (local - day_start).total_seconds() / 60
    later = [m for m in times_minutes if m > elapsed_minutes]
    if later:
        return day_start + timedelta(minutes=min(later))
    return day_start + timedelta(days=1) + timedelta(minutes=min(times_minutes))


def window_start_for(boundary: datetime, times_minutes: list[int], tz: ZoneInfo) -> datetime:
    """Start of the scheduled window that closes at `boundary`: the previous SET time. With a
    single daily time that is exactly 24 h earlier; with several it is the set time before.

    Derived from the alert times alone -- never from when the previous run actually happened --
    so a run delayed by downtime, a Run now, or an edited schedule (12:05 changed to 12:36) can't
    shrink a window: the 12:36 alert still covers yesterday 12:36 -> today 12:36, not the 31
    minutes since the old 12:05 run."""
    return grid_boundary_at_or_before(boundary - timedelta(microseconds=1), times_minutes, tz)


def adhoc_window_start(moment: datetime, times_minutes: list[int], tz: ZoneInfo) -> datetime:
    """Start of a Run now report ending at `moment`: the previous 24 h for a single daily time;
    with several times, the most recent set time (one window further back if that was less than
    a minute ago)."""
    if len(times_minutes) == 1:
        return moment - timedelta(days=1)
    start = grid_boundary_at_or_before(moment, times_minutes, tz)
    if moment - start < _MIN_ADHOC_WINDOW:
        start = grid_boundary_at_or_before(start - timedelta(microseconds=1), times_minutes, tz)
    return start


def daily_alert_times(session: dict) -> list[str]:
    """["00:00", "06:00", "12:00", "18:00"]-style list of every alert time in one day for this
    session -- the direct answer to "at what times will I get alerts," for either preset or
    custom mode."""
    return [f"{m // 60:02d}:{m % 60:02d}" for m in session_times_minutes(session)]


def _parse_published_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _filter_to_window(result: dict, window_start: datetime, window_end: datetime, limit: int) -> dict:
    """Keep only events whose published_time falls in [window_start, window_end). An event with
    no resolvable published_time (the dateline-regex/trusted-source fallback tiers, which carry
    no time-of-day signal upstream at all -- see summarizer_service._resolve_hit_time) is
    EXCLUDED, not guessed into the window: "articles from previous windows must never be
    included" requires excluding rather than guessing when precision is insufficient to place
    an article one way or the other."""
    kept = []
    for event in result.get("events", []):
        ts = _parse_published_time(event.get("published_time"))
        if ts is not None and window_start <= ts < window_end:
            kept.append(event)
    matched_total = len(kept)
    kept = kept[:limit]
    covered = [
        e for e in result.get("summary_sources") or result.get("events", [])
        if (ts := _parse_published_time(e.get("published_time"))) is not None and window_start <= ts < window_end
    ]
    # The narrative summary text above was generated over the UNFILTERED day-level candidate
    # set -- it can (and, in practice, does) describe articles that didn't survive the window
    # filter at all. Once no events remain, that narrative is actively misleading (it reads as
    # "here's what happened" for a window that in fact matched nothing), so it must not be kept
    # verbatim -- only the article list, never the prose summary, is safe to reuse unfiltered.
    summary = result.get("summary", "") if kept else "No matching articles were published in this time window."
    return {
        "summary": summary,
        "count": len(kept),
        "matched_total": max(matched_total, len(covered)),
        "events": kept,
        # Every in-window article the summary covers, in its citation numbering.
        "summary_sources": covered if kept else [],
        "all_sources": result.get("all_sources", []),
        "all_sources_complete": result.get("all_sources_complete", False),
    }


def _search_window(session: dict, topic_terms: list[str], window_start: datetime, window_end: datetime) -> dict:
    """Every keyword and every topic-derived term is its own BM25 + vector search inside
    search_and_summarize (see that function's own per-term loop) -- passing keywords and
    topic_terms in as ONE merged, comma-joined term list is what makes that happen, not a
    combined phrase. All of those individual searches' hits are unioned by doc_id into a single
    candidate pool, which is what the rerank + LLM report below actually runs over -- the full
    union of keyword-side and topic-side articles, not a subset of either."""
    keywords = (session.get("keywords") or "").strip()
    topic_query = ", ".join(topic_terms)  # legacy (pre-v4) taxonomy selections
    # v4 taxonomy selections: each selected sub-topic is searched BM25 + dense (taxonomy_v4).
    # Country focus: folded into every query (see search_and_summarize). Empty = no focus.
    try:
        focus_countries = gdelt_filters.country_names(session.get("countries") or [])
    except Exception:
        logger.exception("alert session %s: country list unavailable; running without country focus",
                         session.get("id"))
        focus_countries = []
    taxonomy_queries, _ = taxonomy_v4.search_specs(session.get("taxonomy_codes") or [])
    # search_and_summarize's dates are calendar days in its own day timezone (IST), not the
    # session's local dates and not UTC: take the days this window touches in that zone.
    # window_end is exclusive, hence the microsecond. The exact [start, end) cut is then made
    # on each article's publish time via time_window, before the LLM summary is written.
    date_from = window_start.astimezone(_DAY_TZ).date().isoformat()
    date_to = (window_end - timedelta(microseconds=1)).astimezone(_DAY_TZ).date().isoformat()

    combined_terms = [t for t in (keywords, topic_query) if t]
    if not combined_terms and not taxonomy_queries:
        return {"summary": "No keywords or topics selected for this session.",
                "count": 0, "events": [], "all_sources": [], "all_sources_complete": False}
    # Source filter (services/sources.py): what the session picked; SATP records already delivered by an earlier run of
    # this session are skipped, since SATP dates are whole days and a window is 6-24 h.
    sources = list(session.get("sources") or ["all"])
    delivered_satp: frozenset[str] = frozenset()
    if "all" in sources or "satp" in sources:
        try:
            delivered_satp = frozenset(store.delivered_article_urls(session["id"], satp_lane.SATP_URL_PREFIX))
        except Exception:
            logger.exception("alert session %s: could not read delivered SATP urls", session.get("id"))
    combined = search_and_summarize(
        ", ".join(combined_terms), date_from, date_to,
        sources=sources, exclude_urls=delivered_satp,
        limit=_CANDIDATE_LIMIT,
        # Summarize only what falls inside the window: the narrative used to be written over the
        # whole day's pool, so it described articles the alert didn't contain and its "#N"
        # references pointed past the end of the list.
        time_window=(window_start, window_end), require_time=True,
        taxonomy_queries=taxonomy_queries, focus_countries=focus_countries,
        focus_country_codes=session.get("countries") or [],
        # An LLM outage must fail this window (retried with back-off) rather than mail the "summarization is
        # unavailable" placeholder as the alert and move the watermark past it.
        strict=True,
    )

    return _filter_to_window(combined, window_start, window_end, limit=_DISPLAY_LIMIT)


def _best_matching_topic(event: dict, topic_keywords: dict[str, list[str]]) -> str | None:
    """Best-effort attribution of one surviving article to the topic whose keywords it actually
    contains -- for display only (alert_session_run_articles.matched_topic_code), never a
    filtering decision."""
    text = f"{event.get('headline', '')} {event.get('snippet', '')}".lower()
    best_code, best_hits = None, 0
    # Deterministic order, whole-word matches ("pok" must not match "spoke"), and the topic with
    # the most distinct matching keywords wins -- a single generic keyword shared by several
    # topics ("terror") used to hand the article to whichever topic the DB returned first.
    for topic_code in sorted(topic_keywords):
        hits = sum(
            1 for kw in set(topic_keywords[topic_code])
            if kw and re.search(r"(?<!\w)" + re.escape(kw.lower()) + r"(?!\w)", text)
        )
        if hits > best_hits:
            best_code, best_hits = topic_code, hits
    return best_code


def _build_config_snapshot(session: dict, topic_codes: set[str], topic_keywords: dict[str, list[str]]) -> dict:
    return {
        "name": session["name"],
        "keywords": session.get("keywords") or "",
        "mode": session.get("mode") or "current",
        "domain_codes": sorted(session.get("domain_codes") or []),
        "category_codes": sorted(session.get("category_codes") or []),
        "topic_codes": sorted(topic_codes),
        "topic_keywords": topic_keywords,
        "taxonomy_codes": sorted(session.get("taxonomy_codes") or []),
        "countries": sorted(session.get("countries") or []),
        "sources": list(session.get("sources") or ["all"]),
        "recipients": sorted(session.get("recipients") or []),
        "interval_hours": session["interval_hours"],
        "custom_times": session.get("custom_times"),
        "timezone": session["timezone"],
    }


def _retry_due(session_id: int, window_start: datetime, window_end: datetime, now: datetime) -> bool:
    """False while a previously-failed window is still inside its back-off delay."""
    attempts, last_failed_at = store.failed_attempts(session_id, window_start, window_end)
    if attempts == 0 or last_failed_at is None:
        return True
    delay = min(_RETRY_BASE_MINUTES * 2 ** (attempts - 1), _RETRY_MAX_MINUTES)
    return now >= last_failed_at + timedelta(minutes=delay)


def _send_to_recipients(run: dict, recipients: list[str], *, session_name: str, tz_name: str,
                        window_start: datetime, window_end: datetime, summary: str,
                        events: list[dict], summary_sources: list[dict] | None = None) -> bool:
    """Emails each recipient, recording each outcome; returns True if any failed. Stops early
    once the mail account reports its daily limit -- every further attempt would fail the same
    way (and can extend Gmail's block); those recipients are recorded as failed and picked up by
    the delivery retry later."""
    any_failed = False
    quota_error: EmailError | None = None
    for email in recipients:
        if quota_error is not None:
            store.record_delivery(run["id"], email, "failed", str(quota_error))
            continue
        try:
            send_session_alert_email(
                to_email=email, session_name=session_name,
                window_start=window_start, window_end=window_end,
                summary=summary, events=events, timezone_name=tz_name,
                summary_sources=summary_sources,
            )
            store.record_delivery(run["id"], email, "sent")
        except EmailError as exc:
            any_failed = True
            logger.warning("alert session %s run %s: delivery to %s failed (%s): %s",
                           run["session_id"], run["id"], email, getattr(exc, "kind", "?"), exc)
            store.record_delivery(run["id"], email, "failed", str(exc))
            if getattr(exc, "kind", None) == "quota":
                quota_error = exc
    return any_failed


def _holder() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def _process_one_window(session: dict, window_start: datetime, window_end: datetime,
                        *, adhoc: bool = False) -> dict | None:
    """Returns the run for this window, or None when the window is in a retry back-off after an
    earlier failure (nothing done, watermark unchanged).

    adhoc=True is a "Run now" extra report: it is processed and mailed the same way but never
    moves the watermark, so the next scheduled alert still covers its full normal window."""
    session_id = session["id"]

    existing = store.find_non_failed_run(session_id, window_start, window_end)
    if existing is not None:
        logger.info("session %s window %s..%s already processed (run %s); skipping",
                    session_id, window_start, window_end, existing["id"])
        if not adhoc:
            store.advance_watermark(session_id, window_end)  # a crash after finalize must not leave it behind
        return existing

    # Wall clock, not the grid's `now`: failed rows' run_at is the database's real time.
    if not adhoc and not _retry_due(session_id, window_start, window_end, datetime.now(timezone.utc)):
        logger.info("session %s window %s..%s: waiting for retry back-off after a failed attempt",
                    session_id, window_start, window_end)
        return None

    topic_codes = taxonomy_store.expand_to_topic_codes(
        session.get("domain_codes"), session.get("category_codes"), session.get("topic_codes"),
    )
    topic_keywords = taxonomy_store.get_topic_keywords(topic_codes)
    topic_terms = sorted({kw for kws in topic_keywords.values() for kw in kws})
    config_snapshot = _build_config_snapshot(session, topic_codes, topic_keywords)
    config_snapshot["trigger"] = "run_now" if adhoc else "schedule"

    try:
        result = _search_window(session, topic_terms, window_start, window_end)
    except Exception as exc:
        logger.exception("alert session %s window %s..%s processing failed",
                          session_id, window_start, window_end)
        run, _ = store.create_run(
            session_id=session_id, window_start=window_start, window_end=window_end,
            status="failed", error=str(exc), config_snapshot=config_snapshot,
        )
        return run

    events = result["events"]
    # The run keeps every article the summary covers (in its citation numbering), not only the
    # first 20 shown as full cards in the email.
    covered = result.get("summary_sources") or events
    article_count = len(covered)
    initial_status = "no_results" if article_count == 0 else "sent"
    # How many in-window articles matched before the display cap -- "20 articles" alone hid that.
    config_snapshot["matched_total"] = result.get("matched_total", article_count)

    # Run state machine (a window is DONE only once its mail was sent or legitimately skipped):
    #   pending  = a row with status 'failed' and error _PENDING_ERROR. The status CHECK has no 'generating'
    #              value and the unique window index only covers non-failed rows, so 'failed' is the one state
    #              that is safe to leave behind: a crash anywhere below leaves a retryable window (find_non_failed_run
    #              ignores it, failed_attempts/_retry_due back it off, the next tick redoes the window).
    #   pending -> sent / partial / no_results   store.finalize_run(), only AFTER articles are stored and the mail
    #              was sent (or skipped: no recipients / nothing found / mail claimed by another process). The
    #              watermark advances right after, never before.
    #   pending -> failed(error)                 any exception before the mail claim: fail_run(), watermark unchanged.
    #   exception AFTER claim_run_mail won       mail may have gone out, so the window must NOT be redone (that would
    #              mail twice): unsent recipients are recorded as failed deliveries, the run is finalised 'partial'
    #              and retry_failed_deliveries() resends from the stored articles.
    # claim_run_mail is the single-sender guarantee across deployments: one claim per WINDOW (session + window bounds),
    # serialised by an advisory lock, not one per run row -- each process owns its own pending row, so a per-row flag
    # would let every process claim its own. Losing the claim never finalises this run as 'sent': to a finished run
    # it is 'superseded'; to an unfinished one this attempt fails and is retried. A claim whose run never finished
    # after CLAIM_STALE_MINUTES was a crash and is taken over, skipping recipients already delivered.
    run, created = store.create_run(
        session_id=session_id, window_start=window_start, window_end=window_end,
        status="failed", error=_PENDING_ERROR, article_count=article_count, summary=result["summary"],
        matched_topic_codes=sorted(topic_codes), config_snapshot=config_snapshot,
    )
    if not created:
        # Another process stored this window first -- it owns the articles and the emails.
        logger.info("session %s window %s..%s already stored by another process (run %s); "
                    "not attaching articles or sending mail", session_id, window_start, window_end, run["id"])
        return run
    run_id = run["id"]
    rival = store.find_non_failed_run(session_id, window_start, window_end)
    if rival is not None:
        # A copy of the older code (no session lock, writes its final row at once) finished the window meanwhile.
        _safe_fail_run(run_id, "superseded by run %s" % rival["id"])
        logger.info("session %s window %s..%s completed by run %s while this one searched; not sending",
                    session_id, window_start, window_end, rival["id"])
        return rival

    recipients = config_snapshot["recipients"]
    todo = list(recipients)             # who this run still has to mail; narrowed after a takeover (see below)
    claimed = False
    final_status = initial_status
    try:
        if covered:
            store.create_run_articles(run_id, [
                {
                    "article_url": e.get("url") or "",
                    "headline": e.get("headline", ""),
                    "source": e.get("source", ""),
                    "published_at": _parse_published_time(e.get("published_time")),
                    "matched_topic_code": _best_matching_topic(e, topic_keywords),
                }
                for e in covered
            ])
        if events and recipients:
            # Mail flag: claimed after the report exists and before anything is sent. A process that loses the claim
            # (another copy of this code got there first) sends nothing.
            claimed = store.claim_run_mail(run_id, _holder())
            if not claimed:
                # Another run holds this window's mail. This window must NOT be finalised 'sent' here: nothing was
                # sent by this run, and finalising would also move the watermark past a window whose recipients may
                # never be mailed (the holder can have died after claiming).
                rival = store.find_non_failed_run(session_id, window_start, window_end)
                if rival is not None:
                    # The holder finished meanwhile: the window is done and delivered; this attempt is redundant.
                    _safe_fail_run(run_id, "superseded by run %s" % rival["id"])
                    logger.info("session %s window %s..%s run %s: mail already sent by run %s; not sending",
                                session_id, window_start, window_end, run_id, rival["id"])
                    return rival
                # The holder has not finished: still sending, or died. Leave the window open; it is retried with
                # back-off, and a claim that is still unfinished after CLAIM_STALE_MINUTES is taken over.
                reason = ("mail for this window is claimed by another run that has not finished; "
                          "retried, and taken over if that run never finishes")
                _safe_fail_run(run_id, reason)
                run["status"], run["error"] = "failed", reason
                logger.warning("session %s window %s..%s run %s: %s", session_id, window_start, window_end, run_id, reason)
                return run
            # Won the claim. If an earlier sender took the claim and died part way, skip whoever it already reached.
            todo = _not_yet_delivered(session_id, window_start, window_end, recipients)
            if todo and _send_to_recipients(
                run, todo, session_name=config_snapshot["name"], tz_name=session["timezone"],
                window_start=window_start, window_end=window_end,
                summary=result["summary"], events=events, summary_sources=covered,
            ):
                final_status = "partial"
    except Exception as exc:
        logger.exception("alert session %s window %s..%s run %s: failed %s the mail claim",
                         session_id, window_start, window_end, run_id, "after" if claimed else "before")
        if not claimed:
            _safe_fail_run(run_id, str(exc))
            run["status"], run["error"] = "failed", str(exc)
            return run
        _record_interrupted_deliveries(run_id, todo, exc)
        final_status = "partial"

    if not _finalize_with_retry(run_id, final_status):
        other = store.find_non_failed_run(session_id, window_start, window_end)
        if other is not None:
            return other
        # Could not mark the window done. Only reachable when nothing was mailed (a claimed run's finalize is retried);
        # it stays 'failed' and is redone after the back-off.
        run["status"], run["error"] = "failed", "could not finalize run"
        return run
    run["status"], run["error"] = final_status, None

    # The watermark advances on ANY completed outcome, including no_results -- a window with zero matching
    # articles was still correctly, fully processed. Never for a Run now extra.
    if not adhoc:
        store.advance_watermark(session_id, window_end)
    return run


_PENDING_ERROR = "in progress (not finished; retried if it stays here)"


def _safe_fail_run(run_id: int, error: str) -> None:
    try:
        store.fail_run(run_id, error)
    except Exception:
        logger.exception("run %s: could not record failure", run_id)


def _finalize_with_retry(run_id: int, status: str, attempts: int = 3) -> bool:
    for attempt in range(attempts):
        try:
            return bool(store.finalize_run(run_id, status))
        except Exception:
            logger.exception("run %s: finalize to %s failed (attempt %s/%s)", run_id, status, attempt + 1, attempts)
    return False


def _not_yet_delivered(session_id: int, window_start: datetime, window_end: datetime,
                       recipients: list[str]) -> list[str]:
    """``recipients`` minus anyone with a recorded successful delivery for this window on another run. Normally that is
    nobody; it matters only after a takeover of a crashed sender's claim. If the lookup itself fails the whole list is
    returned: a rare duplicate is better than an alert nobody receives."""
    try:
        done = store.delivered_emails(session_id, window_start, window_end)
    except Exception:
        logger.exception("session %s window %s..%s: could not look up earlier deliveries; sending to everyone",
                         session_id, window_start, window_end)
        return list(recipients)
    todo = [r for r in recipients if r.lower() not in done]
    if len(todo) != len(recipients):
        logger.info("session %s window %s..%s: %d recipient(s) already received this window from an earlier run; skipped",
                    session_id, window_start, window_end, len(recipients) - len(todo))
    return todo


def _record_interrupted_deliveries(run_id: int, recipients: list[str], exc: Exception) -> None:
    """After a crash mid-send: every recipient without a recorded 'sent' becomes a failed delivery, so the delivery
    retry (not a new run) resends it."""
    try:
        sent = {d["email"] for d in (store.get_run(run_id) or {}).get("deliveries", []) if d.get("status") == "sent"}
        for email in recipients:
            if email not in sent:
                store.record_delivery(run_id, email, "failed", f"interrupted: {exc}")
    except Exception:
        logger.exception("run %s: could not record interrupted deliveries", run_id)


def retry_failed_deliveries(session: dict) -> int:
    """Re-sends a recent run's failed deliveries from what is already stored (no new search or
    LLM call); a run whose last failure clears goes from 'partial' to 'sent'. Returns the number
    of deliveries attempted."""
    pending = store.list_retryable_deliveries(
        session["id"], max_age_hours=_DELIVERY_RETRY_MAX_AGE_HOURS,
        min_gap_minutes=_DELIVERY_RETRY_GAP_MINUTES,
    )
    if not pending:
        return 0
    by_run: dict[int, list[str]] = {}
    for row in pending:
        by_run.setdefault(row["run_id"], []).append(row["email"])
    attempted = 0
    for run_id, emails in by_run.items():
        run = store.get_run(run_id)
        if run is None or not run.get("articles"):
            continue
        # Only addresses that are still recipients of the session get a retry.
        emails = [e for e in emails if e in (session.get("recipients") or [])]
        if not emails:
            continue
        events = [
            {"url": a["article_url"], "headline": a["headline"], "source": a["source"],
             "published_time": a["published_at"].isoformat() if a.get("published_at") else None,
             "snippet": ""}
            for a in run["articles"]
        ]
        attempted += len(emails)
        _send_to_recipients(
            run, emails, session_name=run["config_snapshot"].get("name", session["name"]),
            tz_name=session["timezone"], window_start=run["window_start"], window_end=run["window_end"],
            summary=run.get("summary") or "", events=events[:_DISPLAY_LIMIT], summary_sources=events,
        )
        if run["status"] == "partial" and store.count_failed_deliveries(run_id) == 0:
            store.update_run_status(run_id, "sent")
    return attempted


def process_due_windows(session: dict, *, force: bool = False, now: datetime | None = None) -> list[dict]:
    """The entry point for both the scheduler tick and "Run Now" -- identical function,
    identical idempotency/watermark logic either way, so a manual run can never skip or
    duplicate a window the scheduler would otherwise have processed (or vice versa)."""
    if session["status"] == "deleted":
        raise ValueError(f"alert session {session['id']} is deleted")
    if session["status"] != "active" and not force:
        return []

    # One process per session at a time, across every deployment sharing this database --
    # otherwise each one searched, stored and emailed the same window.
    with store.session_lock(session["id"]) as acquired:
        if not acquired:
            logger.info("alert session %s is being processed by another process; skipping", session["id"])
            return []
        results = _process_due_windows_locked(session, force=force, now=now)
        try:
            retry_failed_deliveries(session)
        except Exception:
            logger.exception("alert session %s: delivery retry failed", session["id"])
        return results


def _process_due_windows_locked(session: dict, *, force: bool, now: datetime | None) -> list[dict]:
    tz = ZoneInfo(session["timezone"])
    now = (now or datetime.now(timezone.utc)).astimezone(tz)
    times_minutes = session_times_minutes(session)

    watermark = session.get("last_window_end")
    if watermark is None:
        # First-ever tick for this session: starts clean from the current in-progress boundary
        # rather than backfilling all history (below, next_boundary_after(watermark) > now, so
        # nothing fires yet this call) -- but that boundary must be PERSISTED as the watermark
        # right now, or it is never written anywhere (advance_watermark is only ever called from
        # inside the loop below, which doesn't run this time), so every later tick re-derives
        # "now's current boundary" fresh from a still-NULL last_window_end and this session would
        # never fire, on any day, no matter how much real time passes.
        # Anchored to when the session was CREATED, not to whenever this tick happens to run, so
        # the window the session was created in is still delivered at its next alert time.
        anchor = session.get("created_at") or now
        watermark = grid_boundary_at_or_before(min(anchor, now), times_minutes, tz)
        store.advance_watermark(session["id"], watermark)
    else:
        watermark = watermark.astimezone(tz)

    if session["status"] != "active":
        # "Run Now" on a paused session: only the most recently completed window, not every
        # window since it was paused (that sent one email per missed window in one burst).
        current = grid_boundary_at_or_before(now, times_minutes, tz)
        previous = grid_boundary_at_or_before(current - timedelta(microseconds=1), times_minutes, tz)
        if watermark < previous:
            watermark = previous
            store.advance_watermark(session["id"], watermark)

    results: list[dict] = []
    next_boundary = next_boundary_after(watermark, times_minutes, tz)
    while next_boundary <= now and len(results) < _MAX_WINDOWS_PER_CALL:
        # The watermark only says which set times have been handled; each window itself always
        # spans previous set time -> this set time (see window_start_for).
        run = _process_one_window(session, window_start_for(next_boundary, times_minutes, tz), next_boundary)
        if run is None:
            break  # still backing off after a failure; retried on a later tick
        results.append(run)
        if run["status"] == "failed":
            # Stop the catch-up loop here -- last_window_end stays at `watermark`, so the SAME
            # missed window is retried first on the next tick, never skipped past.
            break
        watermark = next_boundary
        next_boundary = next_boundary_after(watermark, times_minutes, tz)
    return results


class RunInProgressError(RuntimeError):
    """Another request/process is already processing this session."""




def run_now(session: dict, *, now: datetime | None = None) -> list[dict]:
    """"Run now": mail a report immediately, whatever the alert times are.

    Any scheduled windows that have already closed are processed first, exactly as the ticker
    would (they are due anyway). Otherwise an extra report ending at this moment is generated and
    mailed now -- the previous 24 h for a single daily time, otherwise since the most recent set
    time (adhoc_window_start). It does NOT move the schedule:
    the next scheduled alert still goes out at its set time with its full normal window, so its
    articles can repeat what this Run now already sent."""
    if session["status"] == "deleted":
        raise ValueError(f"alert session {session['id']} is deleted")
    with store.session_lock(session["id"]) as acquired:
        if not acquired:
            raise RunInProgressError(f"alert session {session['id']} is already being processed")
        results = _process_due_windows_locked(session, force=True, now=now)
        if not results:
            tz = ZoneInfo(session["timezone"])
            current = store.get_session(session["id"]) or session
            moment = (now or datetime.now(timezone.utc)).astimezone(tz)
            start = adhoc_window_start(moment, session_times_minutes(current), tz)
            run = _process_one_window(current, start, moment, adhoc=True)
            if run is not None:
                results.append(run)
        try:
            retry_failed_deliveries(session)
        except Exception:
            logger.exception("alert session %s: delivery retry failed", session["id"])
        return results
