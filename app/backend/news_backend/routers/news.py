"""GET /api/news/recent."""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Query

from auth.deps import require_user

from ..schemas.news import NewsRecentResponse, NewsTopicOut, TimelineEventOut
from ..services.news_service import NewsServiceError, news_service

logger = logging.getLogger("backend.news_router")
router = APIRouter(tags=["news"], dependencies=[Depends(require_user)])


@router.get("/api/news/recent", response_model=NewsRecentResponse)
async def get_recent_news(
    limit: int = Query(20, ge=1, le=50, description="Maximum number of topics to return"),
    country: str | None = Query(None, max_length=100, description="Optional country name/code to filter by"),
) -> NewsRecentResponse:
    try:
        topics = await asyncio.to_thread(news_service.fetch_recent_topics, limit=limit, country=country)
    except NewsServiceError as exc:
        logger.exception("recent news query failed limit=%s country=%r", limit, country)
        raise HTTPException(
            status_code=502,
            detail={"error": "news_query_failed", "detail": str(exc)},
        ) from exc

    logger.info("recent news query ok limit=%s country=%r topics=%d", limit, country, len(topics))
    return NewsRecentResponse(
        count=len(topics),
        topics=[
            NewsTopicOut(
                id=topic["id"],
                headline=topic["headline"],
                snippet=topic["snippet"],
                url=topic["url"],
                source=topic["source"],
                country=topic["country"],
                published_at=topic["published_at"],
                timeline=[TimelineEventOut(**event) for event in topic["timeline"]],
            )
            for topic in topics
        ],
    )
