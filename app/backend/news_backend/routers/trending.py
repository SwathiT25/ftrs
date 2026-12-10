"""Trending News: GET /api/news/trending_meta, /api/news/bell, /api/news/bell_votes, POST /api/news/bell_feedback.

Ported from news-engine-handover (api/news_api.py + scripts/lib/news_*.py, vendored verbatim under
backend/trending_backend/) onto this app's own process instead of iframing a separately-run service.
NewsAPI's methods are synchronous (psycopg2/requests) -- run via asyncio.to_thread, same as news_service.py.
"""

from __future__ import annotations

import asyncio
import logging
import threading

from fastapi import APIRouter, Body, Depends, HTTPException, Query

from auth.deps import require_user
from trending_backend.news_api import ApiError, NewsAPI

logger = logging.getLogger("backend.trending_router")
router = APIRouter(tags=["trending-news"], dependencies=[Depends(require_user)])

_api = NewsAPI()
# _v2_data (the ranking dataset trending_meta/bell both need) is built from scratch on first use and
# cached after -- with the data volume here that first build can take minutes, long enough to look
# hung to whoever's unlucky enough to trigger it. keep_warm() (news_api.py) builds it once up front in
# this background thread and rebuilds it whenever the engine publishes new data, so no request ever
# pays that cost.
threading.Thread(target=_api.keep_warm, name="trending-news-keep-warm", daemon=True).start()


def _raise(exc: ApiError) -> None:
    raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@router.get("/api/news/trending_meta")
async def trending_meta():
    try:
        return await asyncio.to_thread(_api.trending_meta)
    except ApiError as exc:
        _raise(exc)


@router.get("/api/news/bell")
async def bell(
    country: str | None = Query(None),
    tax: str | None = Query(None),
    keyword: str | None = Query(None),
    window: str | None = Query(None),
    n: str | None = Query(None),
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
    summaries: str | None = Query("1"),
):
    try:
        return await asyncio.to_thread(
            _api.bell, country, tax, keyword, window, n, date_from, date_to,
            summaries not in ("0", "false"),
        )
    except ApiError as exc:
        _raise(exc)


@router.get("/api/news/bell_votes")
async def bell_votes(ids: str = Query(""), current_user: dict = Depends(require_user)):
    # Same identity rule as bell_feedback below: always the signed-in account, never a query param,
    # so one user can't read another's votes by passing a different "user" value.
    user = f"u{current_user['id']}"
    try:
        return await asyncio.to_thread(_api.feedback_votes, user, [i for i in ids.split(",") if i])
    except ApiError as exc:
        _raise(exc)


@router.post("/api/news/bell_feedback")
async def bell_feedback(body: dict = Body(...), current_user: dict = Depends(require_user)):
    # The signed-in account is the feedback identity -- the client-supplied "user" (an anonymous
    # localStorage id in the original standalone page) is ignored here, never trusted for who voted.
    body = {**body, "user": f"u{current_user['id']}"}
    try:
        return await asyncio.to_thread(_api.feedback, body)
    except ApiError as exc:
        _raise(exc)
