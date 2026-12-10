"""/api/summarizer/alert-sessions/* -- persistent, multi-topic, multi-recipient Daily News Alert
Sessions, additive alongside (not replacing) the existing single-config Daily Digest at
/api/summarizer/digest/*. See services/alert_session_runner.py for the processing pipeline this
API's create/edit/run-now actions ultimately drive."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException

from auth.deps import require_user
from auth.user_store import user_store

from ..schemas.alert_sessions import AlertSessionIn, AlertSessionPatch
from ..services import alert_session_runner as runner
from ..services import alert_session_scheduler as scheduler
from ..services import alert_session_store as store
from ..services import gdelt_filters, taxonomy_store

logger = logging.getLogger("backend.alert_sessions_router")
router = APIRouter(
    prefix="/api/summarizer/alert-sessions", tags=["alert-sessions"],
    dependencies=[Depends(require_user)],
)


def _iso(value):
    return value.isoformat() if value is not None else None


def _validate_taxonomy_selection(domain_codes, category_codes, topic_codes) -> None:
    tree = taxonomy_store.get_taxonomy_tree()
    known_domains = {d["code"] for d in tree["domains"]}
    known_categories = {c["code"] for d in tree["domains"] for c in d["categories"]}
    known_topics = {t["code"] for d in tree["domains"] for c in d["categories"] for t in c["topics"]}
    unknown = (
        [c for c in domain_codes if c not in known_domains]
        + [c for c in category_codes if c not in known_categories]
        + [c for c in topic_codes if c not in known_topics]
    )
    if unknown:
        raise HTTPException(
            status_code=400,
            detail={"error": "unknown_taxonomy_code", "detail": f"Unknown taxonomy code(s): {unknown!r}"},
        )


def _in_progress_window(session: dict) -> dict | None:
    """The window currently accumulating articles (last boundary -> next boundary), not the
    last run's window, which is what this field used to show."""
    try:
        tz = ZoneInfo(session["timezone"])
        times = runner.session_times_minutes(session)
        start = runner.grid_boundary_at_or_before(datetime.now(timezone.utc), times, tz)
        end = runner.next_boundary_after(start, times, tz)
    except Exception:
        return None
    return {"window_start": _iso(start), "window_end": _iso(end)}


def _safe_next_run(session: dict) -> str | None:
    # A row saved before timezone validation existed may hold an invalid zone name -- it must
    # degrade this one field, not 500 the caller's whole session list.
    try:
        return scheduler.next_run(session)
    except Exception:
        logger.warning("alert session %s: cannot compute next run (timezone=%r)",
                       session.get("id"), session.get("timezone"))
        return None


_FETCH = object()


def _serialize_session(session: dict, latest=_FETCH) -> dict:
    # List views pass `latest` from one store.latest_runs() query instead of a query per session.
    if latest is _FETCH:
        latest_runs = store.list_runs(session["id"], limit=1)
        latest = latest_runs[0] if latest_runs else None
    creator = user_store.get_by_id(session["created_by"])
    return {
        **session,
        "created_by_name": (creator.get("full_name") or creator.get("username")) if creator else None,
        "created_at": _iso(session["created_at"]),
        "updated_at": _iso(session["updated_at"]),
        "alert_times": runner.daily_alert_times(session),
        "current_window": _in_progress_window(session),
        "last_run": (
            {"id": latest["id"], "run_at": _iso(latest["run_at"]), "status": latest["status"],
             "article_count": latest["article_count"]}
            if latest else None
        ),
        "next_run": _safe_next_run(session),
    }


def _serialize_run(run: dict) -> dict:
    return {
        **run,
        "run_at": _iso(run["run_at"]),
        "window_start": _iso(run["window_start"]),
        "window_end": _iso(run["window_end"]),
    }


def _serialize_run_detail(run: dict) -> dict:
    serialized = _serialize_run(run)
    serialized["articles"] = [
        {**a, "published_at": _iso(a.get("published_at"))} for a in run.get("articles", [])
    ]
    serialized["deliveries"] = [
        {**d, "sent_at": _iso(d.get("sent_at"))} for d in run.get("deliveries", [])
    ]
    return serialized


def _get_owned_session_or_404(session_id: int, user: dict) -> dict:
    """Alert sessions are private to their creator -- an admin may see/manage every session,
    but a plain user only their own. A non-owner gets the same 404 as a nonexistent session,
    never a 403, so this can't be used to probe which session IDs exist."""
    session = store.get_session(session_id)
    if session is None or session["status"] == "deleted":
        raise HTTPException(status_code=404, detail={"error": "not_found", "detail": "No such alert session."})
    if user["role"] != "admin" and session["created_by"] != user["id"]:
        raise HTTPException(status_code=404, detail={"error": "not_found", "detail": "No such alert session."})
    return session


@router.get("/taxonomy")
async def get_taxonomy() -> dict:
    return await asyncio.to_thread(taxonomy_store.get_taxonomy_tree)


@router.get("")
async def list_sessions(
    user_id: int | None = None, all_users: bool = False, user: dict = Depends(require_user),
) -> list[dict]:
    """Default (no query params): the caller's own sessions, admin or not -- alerts are private
    by default. `all_users=true` or a specific `user_id` opts an admin into browsing another
    user's/everyone's sessions; either param from a non-admin is rejected outright."""
    if (all_users or user_id is not None) and user["role"] != "admin":
        raise HTTPException(
            status_code=403,
            detail={"error": "admin_required", "detail": "Only admins can view another user's alert sessions."},
        )
    created_by = None if all_users else (user_id if user_id is not None else user["id"])
    sessions = await asyncio.to_thread(store.list_sessions, created_by=created_by)
    latest_by_session = await asyncio.to_thread(store.latest_runs, [s["id"] for s in sessions])
    return [await asyncio.to_thread(_serialize_session, s, latest_by_session.get(s["id"])) for s in sessions]


def _validate_countries(codes) -> None:
    unknown = gdelt_filters.unknown_country_codes(codes or [])
    if unknown:
        raise HTTPException(
            status_code=400,
            detail={"error": "unknown_country", "detail": f"Unknown country code(s): {unknown}"},
        )


@router.post("")
async def create_session(body: AlertSessionIn, user: dict = Depends(require_user)) -> dict:
    await asyncio.to_thread(_validate_countries, body.countries)
    await asyncio.to_thread(
        _validate_taxonomy_selection, body.domain_codes, body.category_codes, body.topic_codes
    )
    session = await asyncio.to_thread(
        store.create_session,
        name=body.name, keywords=body.keywords,
        mode=body.mode, interval_hours=body.interval_hours, custom_times=body.custom_times,
        timezone=body.timezone,
        domain_codes=body.domain_codes, category_codes=body.category_codes,
        topic_codes=body.topic_codes, recipients=body.recipients, created_by=user["id"],
        taxonomy_codes=body.taxonomy_codes, countries=body.countries, sources=body.sources,
    )
    # Anchor the session's first window now, at creation: the window in progress (from its last
    # alert boundary) is delivered at the next alert time. This used to be left to whichever
    # process's 5-minute tick first saw the session -- a tick landing just after the next alert
    # time skipped that whole window (created 19:45 for a 19:46 alert, first seen 19:46:14 ->
    # nothing until midnight).
    boundary = runner.grid_boundary_at_or_before(
        datetime.now(timezone.utc), runner.session_times_minutes(session), ZoneInfo(session["timezone"]),
    )
    await asyncio.to_thread(store.advance_watermark, session["id"], boundary)
    session = await asyncio.to_thread(store.get_session, session["id"])
    return await asyncio.to_thread(_serialize_session, session)


@router.get("/{session_id}")
async def get_session(session_id: int, user: dict = Depends(require_user)) -> dict:
    session = await asyncio.to_thread(_get_owned_session_or_404, session_id, user)
    return await asyncio.to_thread(_serialize_session, session)


@router.put("/{session_id}")
async def update_session(session_id: int, body: AlertSessionPatch, user: dict = Depends(require_user)) -> dict:
    existing = await asyncio.to_thread(_get_owned_session_or_404, session_id, user)
    fields = body.model_dump(exclude_unset=True)
    if fields.get("countries"):
        await asyncio.to_thread(_validate_countries, fields["countries"])
    # Exactly one schedule type is stored (DB CHECK): sending just one of them switches to it.
    if fields.get("interval_hours") is not None and "custom_times" not in fields:
        fields["custom_times"] = None
    if fields.get("custom_times") is not None and "interval_hours" not in fields:
        fields["interval_hours"] = None
    for key in ("domain_codes", "category_codes", "topic_codes", "taxonomy_codes", "countries", "sources"):
        if key in fields and fields[key] is None:
            fields[key] = []
    if "keywords" in fields and fields["keywords"] is None:
        fields["keywords"] = ""
    if any(k in fields for k in ("domain_codes", "category_codes", "topic_codes")):
        current = store.get_session(session_id)
        await asyncio.to_thread(
            _validate_taxonomy_selection,
            fields.get("domain_codes", current["domain_codes"]),
            fields.get("category_codes", current["category_codes"]),
            fields.get("topic_codes", current["topic_codes"]),
        )
    session = await asyncio.to_thread(store.update_session, session_id, **fields)
    if session is None:
        raise HTTPException(status_code=404, detail={"error": "not_found", "detail": "No such alert session."})
    if existing["status"] == "paused" and session["status"] == "active":
        # Resuming starts from the current window. Without this the next tick back-filled every
        # window missed while paused, one search + one email each, in a single burst.
        boundary = runner.grid_boundary_at_or_before(
            datetime.now(timezone.utc), runner.session_times_minutes(session), ZoneInfo(session["timezone"]),
        )
        await asyncio.to_thread(store.advance_watermark, session_id, boundary)
        session = await asyncio.to_thread(store.get_session, session_id)
    return await asyncio.to_thread(_serialize_session, session)


@router.delete("/{session_id}")
async def delete_session(session_id: int, user: dict = Depends(require_user)) -> dict:
    """Soft delete only -- status='deleted'. Never a SQL DELETE, so the session's historical
    runs (alert_session_runs, still FK'd to this row) are always preserved, per requirement #5."""
    await asyncio.to_thread(_get_owned_session_or_404, session_id, user)
    await asyncio.to_thread(store.update_session, session_id, status="deleted")
    return {"deleted": True}


@router.post("/{session_id}/run-now")
async def run_now(session_id: int, user: dict = Depends(require_user)) -> list[dict]:
    await asyncio.to_thread(_get_owned_session_or_404, session_id, user)
    # Live search + rerank + LLM call(s) + SMTP per recipient -- run off the event loop, same
    # reasoning as the digest's own run-now.
    try:
        runs = await asyncio.to_thread(scheduler.run_now, session_id)
    except runner.RunInProgressError:
        raise HTTPException(
            status_code=409,
            detail={"error": "already_running",
                    "detail": "This session is already being processed (a scheduled run or another Run now). "
                              "Check the run history in a minute."},
        )
    return [_serialize_run(r) for r in runs]


@router.get("/{session_id}/runs")
async def list_runs(session_id: int, limit: int = 50, user: dict = Depends(require_user)) -> list[dict]:
    await asyncio.to_thread(_get_owned_session_or_404, session_id, user)
    runs = await asyncio.to_thread(store.list_runs, session_id, limit=min(limit, 200))
    return [_serialize_run(r) for r in runs]


@router.get("/{session_id}/runs/{run_id}")
async def get_run(session_id: int, run_id: int, user: dict = Depends(require_user)) -> dict:
    await asyncio.to_thread(_get_owned_session_or_404, session_id, user)
    run = await asyncio.to_thread(store.get_run, run_id)
    if run is None or run["session_id"] != session_id:
        raise HTTPException(status_code=404, detail={"error": "not_found", "detail": "No such run."})
    return _serialize_run_detail(run)
