"""Admin-only live-user tracking: GET /api/auth/sessions/*.

Feeds the admin-only /admin-usermanagement-tracking dashboard: who's online
right now (and whether the same credentials are logged in from more than one
place), which raw sessions make up that count, the login/logout history feed,
and which module/page each account has navigated to. Read-only monitoring --
no endpoint here can force-close another session.

``require_admin`` is declared on the router itself, same pattern as
``routers/users.py``, so every route here is admin-only by construction.
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from app.config import AUTH
from auth import session_store
from auth.deps import require_admin

from ..schemas.sessions import (
    ActiveSessionOut,
    ActiveSessionsResponse,
    ChatActivityEventOut,
    ChatActivityResponse,
    ChatLiveCountOut,
    ChatLiveCountsResponse,
    ChatUsageDailyEntryOut,
    ChatUsageDailyResponse,
    ChatUsageSummaryOut,
    ChatUsageSummaryResponse,
    HistoryEventOut,
    HistoryResponse,
    ModuleActivityEventOut,
    ModuleActivityResponse,
    ModuleTimeEntryOut,
    ModuleTimeSummaryResponse,
    RosterResponse,
    UserStatusOut,
)

logger = logging.getLogger("backend.sessions")
router = APIRouter(tags=["sessions"], dependencies=[Depends(require_admin)])


def _default_date_range(date_from: str | None, date_to: str | None) -> tuple[str, str]:
    """Last 7 days when neither bound is given -- an unbounded time-spent computation
    has no natural cutoff (see module_time_breakdown), so the export/summary routes
    always resolve to *some* concrete range rather than silently scanning everything."""
    today = datetime.now(timezone.utc).date()
    return (
        date_from or (today - timedelta(days=7)).isoformat(),
        date_to or today.isoformat(),
    )


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _validate_date(value: str | None, param_name: str) -> str | None:
    """Every date filter on this router ends up either interpolated into a SQL
    ``::date`` cast or a CSV export's filename -- rejecting anything that isn't a bare
    YYYY-MM-DD up front (rather than letting a malformed value reach either) is what
    keeps a query param from ever doubling as a header-injection or SQL-cast-error
    vector."""
    if value is None:
        return None
    if not _DATE_RE.fullmatch(value):
        raise HTTPException(status_code=400, detail=f"{param_name} must be YYYY-MM-DD")
    return value


def _csv_response(rows: list[dict], fieldnames: list[str], filename: str) -> Response:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/api/auth/sessions/roster", response_model=RosterResponse)
async def get_roster() -> RosterResponse:
    rows = await asyncio.to_thread(session_store.list_roster, AUTH.active_window_seconds)
    return RosterResponse(count=len(rows), users=[UserStatusOut(**r) for r in rows])


@router.get("/api/auth/sessions/active", response_model=ActiveSessionsResponse)
async def get_active_sessions() -> ActiveSessionsResponse:
    rows = await asyncio.to_thread(
        session_store.list_active_sessions, AUTH.active_window_seconds
    )
    return ActiveSessionsResponse(count=len(rows), sessions=[ActiveSessionOut(**r) for r in rows])


@router.get("/api/auth/sessions/history", response_model=HistoryResponse)
async def get_history(
    # 2000, not 500: the unfiltered dashboard poll only ever asks for 50, but
    # UserDetailView's per-user/date-range timeline (potentially weeks of one
    # busy account's history) needs real headroom -- CSV export uses its own,
    # much higher EXPORT_ROW_LIMIT and never goes through this cap at all.
    limit: int = Query(100, ge=1, le=2000, description="Maximum number of events to return"),
    user_id: int | None = Query(None, description="Scope to one account's own history"),
    date_from: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
    date_to: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
) -> HistoryResponse:
    """All three filters are optional and independent; omitting all of them is exactly
    today's unfiltered, fast-polled dashboard feed. Given with user_id, this is the
    per-user login/logout timeline (see the admin dashboard's per-user detail view)."""
    date_from = _validate_date(date_from, "date_from")
    date_to = _validate_date(date_to, "date_to")
    rows = await asyncio.to_thread(
        session_store.list_history_filtered,
        user_id=user_id,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        active_window_seconds=AUTH.active_window_seconds,
    )
    return HistoryResponse(count=len(rows), events=[HistoryEventOut(**r) for r in rows])


@router.get("/api/auth/sessions/module-activity", response_model=ModuleActivityResponse)
async def get_module_activity(
    limit: int = Query(100, ge=1, le=2000, description="Maximum number of events to return"),
    user_id: int | None = Query(None, description="Scope to one account's own navigation log"),
    date_from: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
    date_to: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
) -> ModuleActivityResponse:
    """Which module/page each account has navigated to, newest first.

    Fed by the frontend router's self-reported ping (POST
    /api/auth/sessions/activity) -- distinct from ActiveSessionOut's
    current_module, which is only ever the *latest* location per open
    session; this is the full navigation log.

    All three filters are optional and independent, same as get_history above.
    """
    date_from = _validate_date(date_from, "date_from")
    date_to = _validate_date(date_to, "date_to")
    rows = await asyncio.to_thread(
        session_store.list_module_activity_filtered,
        user_id=user_id,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
    )
    return ModuleActivityResponse(
        count=len(rows), events=[ModuleActivityEventOut(**r) for r in rows]
    )


@router.get("/api/auth/sessions/module-time-summary", response_model=ModuleTimeSummaryResponse)
async def get_module_time_summary(
    user_id: int | None = Query(None, description="Scope to one account; omit for every account"),
    date_from: str | None = Query(None, description="YYYY-MM-DD, inclusive; defaults to 7 days back"),
    date_to: str | None = Query(None, description="YYYY-MM-DD, inclusive; defaults to today"),
) -> ModuleTimeSummaryResponse:
    """Minutes spent per module per day, derived from the navigation log -- see
    session_store.module_time_breakdown for how a raw point-event log turns into a
    duration. date_from/date_to default to the last 7 days when omitted."""
    d_from, d_to = _default_date_range(
        _validate_date(date_from, "date_from"), _validate_date(date_to, "date_to")
    )
    rows = await asyncio.to_thread(
        session_store.module_time_breakdown, user_id=user_id, date_from=d_from, date_to=d_to
    )
    return ModuleTimeSummaryResponse(count=len(rows), entries=[ModuleTimeEntryOut(**r) for r in rows])


@router.get("/api/auth/sessions/chat-activity", response_model=ChatActivityResponse)
async def get_chat_activity(
    limit: int = Query(100, ge=1, le=500, description="Maximum number of events to return"),
) -> ChatActivityResponse:
    """Recent questions asked through any module's embedded chatbot, newest
    first -- fed by ChatbotPanel.jsx's ping on every successful send."""
    rows = await asyncio.to_thread(session_store.list_chat_activity, limit)
    return ChatActivityResponse(count=len(rows), events=[ChatActivityEventOut(**r) for r in rows])


@router.get("/api/auth/sessions/chat-usage-summary", response_model=ChatUsageSummaryResponse)
async def get_chat_usage_summary() -> ChatUsageSummaryResponse:
    """Per-chatbot question counts -- today's and all-time -- plus the most recent
    question."""
    rows = await asyncio.to_thread(session_store.chat_usage_summary)
    return ChatUsageSummaryResponse(chatbots=[ChatUsageSummaryOut(**r) for r in rows])


@router.get("/api/auth/sessions/chat-usage-history", response_model=ChatUsageDailyResponse)
async def get_chat_usage_history(
    chatbot: str = Query(..., description="Chatbot name, as it appears in chat_usage_summary"),
    date_from: str | None = Query(None, description="YYYY-MM-DD, inclusive; defaults to 7 days back"),
    date_to: str | None = Query(None, description="YYYY-MM-DD, inclusive; defaults to today"),
) -> ChatUsageDailyResponse:
    """Query count per day for one chatbot -- the "view history" drill-down behind the
    chat usage panel's per-chatbot totals. date_from/date_to default to the last 7 days
    when omitted, same as module-time-summary."""
    d_from, d_to = _default_date_range(
        _validate_date(date_from, "date_from"), _validate_date(date_to, "date_to")
    )
    rows = await asyncio.to_thread(
        session_store.chat_usage_daily, chatbot=chatbot, date_from=d_from, date_to=d_to
    )
    return ChatUsageDailyResponse(count=len(rows), entries=[ChatUsageDailyEntryOut(**r) for r in rows])


@router.get("/api/auth/sessions/chat-live-counts", response_model=ChatLiveCountsResponse)
async def get_chat_live_counts() -> ChatLiveCountsResponse:
    """How many questions are in flight (asked, not yet answered) per
    chatbot, right now -- the "N people live on News Media chat" count."""
    rows = await asyncio.to_thread(session_store.chat_live_counts)
    return ChatLiveCountsResponse(chatbots=[ChatLiveCountOut(**r) for r in rows])


# ---------------------------------------------------------------------------------
# CSV export. Each route reuses the exact same store function its on-screen JSON
# counterpart calls above, so a downloaded file always matches what the dashboard
# shows for the same filters -- never a second, drifting implementation of the same
# query. `user_id` omitted exports every account for the given range; `date_from`/
# `date_to` omitted exports full history (module-time.csv still defaults its own
# range to the last 7 days, same as its JSON counterpart, since it has no
# "unbounded" mode -- see module_time_breakdown).
# ---------------------------------------------------------------------------------

EXPORT_ROW_LIMIT = 100_000  # generous cap so an export is never silently truncated
                            # under any realistic account/date-range combination


def _export_scope(user_id: int | None) -> str:
    return f"user{user_id}" if user_id is not None else "all-users"


@router.get("/api/auth/sessions/export/login-history.csv")
async def export_login_history(
    user_id: int | None = Query(None, description="Omit to export every account"),
    date_from: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
    date_to: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
) -> Response:
    date_from = _validate_date(date_from, "date_from")
    date_to = _validate_date(date_to, "date_to")
    rows = await asyncio.to_thread(
        session_store.list_history_filtered,
        user_id=user_id,
        date_from=date_from,
        date_to=date_to,
        limit=EXPORT_ROW_LIMIT,
        active_window_seconds=AUTH.active_window_seconds,
    )
    fieldnames = [
        "user_id", "username", "full_name", "session_seq", "ip_address", "user_agent",
        "login_at", "last_seen_at", "logged_out_at", "is_active",
    ]
    filename = f"login-history_{_export_scope(user_id)}_{date_from or 'all'}_to_{date_to or 'now'}.csv"
    return _csv_response(rows, fieldnames, filename)


@router.get("/api/auth/sessions/export/navigation-log.csv")
async def export_navigation_log(
    user_id: int | None = Query(None, description="Omit to export every account"),
    date_from: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
    date_to: str | None = Query(None, description="YYYY-MM-DD, inclusive"),
) -> Response:
    date_from = _validate_date(date_from, "date_from")
    date_to = _validate_date(date_to, "date_to")
    rows = await asyncio.to_thread(
        session_store.list_module_activity_filtered,
        user_id=user_id,
        date_from=date_from,
        date_to=date_to,
        limit=EXPORT_ROW_LIMIT,
    )
    fieldnames = [
        "user_id", "username", "full_name", "session_id", "session_seq",
        "module", "path", "visited_at",
    ]
    filename = f"navigation-log_{_export_scope(user_id)}_{date_from or 'all'}_to_{date_to or 'now'}.csv"
    return _csv_response(rows, fieldnames, filename)


@router.get("/api/auth/sessions/export/module-time.csv")
async def export_module_time(
    user_id: int | None = Query(None, description="Omit to export every account"),
    date_from: str | None = Query(None, description="YYYY-MM-DD, inclusive; defaults to 7 days back"),
    date_to: str | None = Query(None, description="YYYY-MM-DD, inclusive; defaults to today"),
) -> Response:
    d_from, d_to = _default_date_range(
        _validate_date(date_from, "date_from"), _validate_date(date_to, "date_to")
    )
    rows = await asyncio.to_thread(
        session_store.module_time_breakdown, user_id=user_id, date_from=d_from, date_to=d_to
    )
    fieldnames = ["user_id", "username", "date", "module", "minutes"]
    filename = f"module-time_{_export_scope(user_id)}_{d_from}_to_{d_to}.csv"
    return _csv_response(rows, fieldnames, filename)
