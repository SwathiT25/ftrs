"""GET /api/news/date-bounds, POST /api/news/summarize."""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, HTTPException

from ..schemas.summarizer import DateBoundsResponse, SummarizeRequest, SummarizeResponse
from ..services import summarizer_service
from ..services.summarizer_service import SummarizerError

logger = logging.getLogger("backend.summarizer_router")
router = APIRouter(tags=["summarizer"])


@router.get("/api/news/date-bounds", response_model=DateBoundsResponse)
async def get_date_bounds() -> DateBoundsResponse:
    bounds = await asyncio.to_thread(summarizer_service.fetch_date_bounds)
    return DateBoundsResponse(**bounds)


@router.post("/api/news/summarize", response_model=SummarizeResponse)
async def post_summarize(request: SummarizeRequest) -> SummarizeResponse:
    if request.date_from > request.date_to:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_date_range", "detail": "date_from must not be after date_to"},
        )
    try:
        result = await asyncio.to_thread(
            summarizer_service.search_and_summarize,
            request.keyword,
            request.date_from,
            request.date_to,
            request.limit,
        )
    except SummarizerError as exc:
        logger.exception("summarize failed keyword=%r date_from=%s date_to=%s", request.keyword, request.date_from, request.date_to)
        raise HTTPException(
            status_code=502,
            detail={"error": "summarize_failed", "detail": str(exc)},
        ) from exc

    logger.info(
        "summarize ok keyword=%r date_from=%s date_to=%s count=%d",
        request.keyword, request.date_from, request.date_to, result["count"],
    )
    return SummarizeResponse(**result)
