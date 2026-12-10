"""/api/social-summarizer/alert-sessions/* -- persistent, multi-recipient Social Media Alert
Sessions. Ported from the standalone sm_summarizer/main.py's alert-session endpoints, with one
ownership change: sessions are scoped to the authenticated caller (Depends(require_user)),
matching the News Alert Sessions model, rather than trusting a client-supplied user_id field.
See services/alert_session_runner.py for the window-processing pipeline create/run-now drive.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException

from auth.deps import require_user

from ..schemas.alert_sessions import AlertSessionRequest
from ..services import alert_session_runner as runner
from ..services import alert_session_store as store
from ..services.summarizer_service import _normalize_to_iso_date

logger = logging.getLogger("backend.social_summarizer.alert_sessions_router")

router = APIRouter(prefix="/api/social-summarizer/alert-sessions", tags=["social-summarizer-alert-sessions"],
                    dependencies=[Depends(require_user)])


def _validate_date_window(start_date, end_date) -> None:
    today_str = datetime.now().strftime("%Y-%m-%d")
    if start_date:
        s_d = _normalize_to_iso_date(start_date)
        if s_d > today_str:
            raise HTTPException(status_code=400, detail={"error": "invalid_date", "detail": "Start date cannot be in the future."})
    if end_date:
        e_d = _normalize_to_iso_date(end_date)
        if e_d > today_str:
            raise HTTPException(status_code=400, detail={"error": "invalid_date", "detail": "End date cannot be in the future."})
    if start_date and end_date:
        s_d, e_d = _normalize_to_iso_date(start_date), _normalize_to_iso_date(end_date)
        if s_d > e_d:
            raise HTTPException(status_code=400, detail={"error": "invalid_date_range", "detail": "Start date cannot cross or be after end date."})


def _serialize_session(session: dict) -> dict:
    latest_runs = store.list_runs(session["id"], limit=1)
    latest = latest_runs[0] if latest_runs else None
    tz_name = session.get("timezone", "Asia/Kolkata")
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo("Asia/Kolkata")

    times_min = runner.session_times_minutes(session)
    now_dt = datetime.now(timezone.utc)
    current_w = runner.grid_boundary_at_or_before(now_dt, times_min, tz)
    next_w = runner.next_boundary_after(current_w, times_min, tz)

    return {
        **session,
        "alert_times": runner.daily_alert_times(session),
        "next_run": next_w.isoformat(),
        "current_window": {"window_start": current_w.isoformat(), "window_end": next_w.isoformat()},
        "lookback": session.get("lookback") or "24h",
        "start_date": str(session["start_date"]) if session.get("start_date") else None,
        "end_date": str(session["end_date"]) if session.get("end_date") else None,
        "initial_run_done": bool(session.get("initial_run_done", False)),
        "last_run": (
            {
                "id": latest["id"],
                "run_at": str(latest["run_at"]),
                "status": latest["status"],
                "post_count": latest.get("post_count", 0),
                "window_start": str(latest["window_start"]) if latest.get("window_start") else None,
                "window_end": str(latest["window_end"]) if latest.get("window_end") else None,
            }
            if latest else None
        ),
    }


def _get_owned_session_or_404(session_id: int, user: dict) -> dict:
    """An admin may see/manage every session; a plain user only their own. A non-owner gets the
    same 404 as a nonexistent session, never 403, so this can't probe which session IDs exist."""
    session = store.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail={"error": "not_found", "detail": "No such alert session."})
    if user["role"] != "admin" and session.get("user_id") != user["id"]:
        raise HTTPException(status_code=404, detail={"error": "not_found", "detail": "No such alert session."})
    return session


@router.get("")
async def list_alert_sessions(
    user_id: int | None = None, all_users: bool = False, user: dict = Depends(require_user),
) -> dict:
    """Default: the caller's own sessions. `all_users=true` or a specific `user_id` opts an
    admin into browsing another user's/everyone's sessions; either from a non-admin is rejected."""
    if (all_users or user_id is not None) and user["role"] != "admin":
        raise HTTPException(status_code=403, detail={"error": "admin_required", "detail": "Only admins can view another user's alert sessions."})
    scoped_user_id = None if all_users else (user_id if user_id is not None else user["id"])
    sessions = await asyncio.to_thread(store.list_all_sessions, scoped_user_id)
    result = [await asyncio.to_thread(_serialize_session, s) for s in sessions]
    return {"sessions": result}


@router.post("")
async def create_alert_session(req: AlertSessionRequest, user: dict = Depends(require_user)) -> dict:
    _validate_date_window(req.start_date, req.end_date)
    data = req.model_dump()
    data["user_id"] = user["id"]
    session = await asyncio.to_thread(store.create_session, data)
    return {"status": "success", "session": await asyncio.to_thread(_serialize_session, session)}


@router.get("/{session_id}")
async def get_alert_session(session_id: int, user: dict = Depends(require_user)) -> dict:
    session = await asyncio.to_thread(_get_owned_session_or_404, session_id, user)
    return await asyncio.to_thread(_serialize_session, session)


@router.put("/{session_id}")
async def update_alert_session(session_id: int, req: AlertSessionRequest, user: dict = Depends(require_user)) -> dict:
    await asyncio.to_thread(_get_owned_session_or_404, session_id, user)
    _validate_date_window(req.start_date, req.end_date)
    data = req.model_dump()
    updated = await asyncio.to_thread(store.update_session, session_id, data)
    if not updated:
        raise HTTPException(status_code=404, detail={"error": "not_found", "detail": "No such alert session."})
    return {"status": "success", "session": await asyncio.to_thread(_serialize_session, updated)}


@router.delete("/{session_id}")
async def delete_alert_session(session_id: int, user: dict = Depends(require_user)) -> dict:
    await asyncio.to_thread(_get_owned_session_or_404, session_id, user)
    deleted = await asyncio.to_thread(store.delete_session, session_id)
    if not deleted:
        raise HTTPException(status_code=404, detail={"error": "not_found", "detail": "No such alert session."})
    return {"deleted": True}


@router.post("/{session_id}/run-now")
async def run_alert_session_now(session_id: int, user: dict = Depends(require_user)) -> dict:
    await asyncio.to_thread(_get_owned_session_or_404, session_id, user)
    run = await asyncio.to_thread(runner.run_session_now, session_id)
    if not run:
        raise HTTPException(status_code=500, detail={"error": "run_failed", "detail": "Failed to run alert session."})
    return run


@router.get("/{session_id}/history")
async def get_alert_session_history(session_id: int, limit: int = 50, user: dict = Depends(require_user)) -> list[dict]:
    await asyncio.to_thread(_get_owned_session_or_404, session_id, user)
    return await asyncio.to_thread(store.list_runs, session_id, min(limit, 200))
