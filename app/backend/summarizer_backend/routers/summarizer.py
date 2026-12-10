"""GET /api/summarizer/date-bounds, POST /api/summarizer/summarize (+ /summarize/{id}/cancel).

Standalone, these two lived at /api/news/date-bounds and /api/news/summarize.
Inside the unified backend /api/news/* already belongs to news_backend
(GET /api/news/recent), so the whole summarizer surface moved under its own
/api/summarizer prefix -- see unified_api's _pick_child.
"""

from __future__ import annotations

import asyncio
import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Request

from auth.deps import require_user

from ..schemas.summarizer import (
    DateBoundsResponse,
    SendReportRequest,
    SendReportResponse,
    SummarizeRequest,
    SummarizeResponse,
)
from ..services import gdelt_filters, summarizer_service, taxonomy_v4
from ..services.cancel import CancelToken, SummarizeCancelled, registry
from ..services.emailer import EmailError, send_report_email
from ..services.summarizer_service import SummarizerError

logger = logging.getLogger("backend.summarizer_router")
# Any signed-in user, not just admins -- the News Media Dashboard nav item is
# no longer hidden from plain users on the frontend, and this dependency is
# what actually gates the API either way.
router = APIRouter(prefix="/api/summarizer", tags=["summarizer"], dependencies=[Depends(require_user)])


@router.get("/date-bounds", response_model=DateBoundsResponse)
async def get_date_bounds() -> DateBoundsResponse:
    bounds = await asyncio.to_thread(summarizer_service.fetch_date_bounds)
    return DateBoundsResponse(**bounds)


@router.get("/taxonomy")
async def get_taxonomy() -> dict:
    """The v4 event taxonomy (Domain -> Topic -> Category -> Sub-Topic, with each sub-topic's
    BM25 keywords) -- shared by the Report Generator, Daily Digest and Alert Sessions pickers."""
    return {**taxonomy_v4.get_tree(), "max_leaves": taxonomy_v4.MAX_LEAVES}


@router.get("/countries")
async def get_countries() -> list[dict]:
    """[{code, name}] for the country selectors on all three pages."""
    try:
        return await asyncio.to_thread(gdelt_filters.get_country_options)
    except gdelt_filters.FilterDataError as exc:
        raise HTTPException(status_code=503, detail={"error": "countries_unavailable", "detail": str(exc)}) from exc


def _owner(user: dict) -> object:
    return user.get("id") if isinstance(user, dict) else None


async def _run_cancellable(call, token: CancelToken, http_request: Request, poll_seconds: float = 1.0):
    """Runs ``call`` in a thread; while it runs, polls for client disconnect
    (~1 s) and cancels ``token`` when the client is gone. Returns
    ``(result, disconnected)``; SummarizeCancelled/SummarizerError propagate."""
    task = asyncio.ensure_future(asyncio.to_thread(call))
    disconnected = False
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=poll_seconds)
            if done:
                break
            if not disconnected and await http_request.is_disconnected():
                disconnected = True
                token.cancel("client_disconnected")
        return task.result(), disconnected
    except asyncio.CancelledError:
        # Server-side task cancellation (e.g. shutdown): stop the thread too.
        token.cancel("task_cancelled")
        raise


@router.post("/summarize", response_model=SummarizeResponse)
async def post_summarize(
    request: SummarizeRequest, http_request: Request, user: dict = Depends(require_user)
) -> SummarizeResponse:
    if request.date_from > request.date_to:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_date_range", "detail": "date_from must not be after date_to"},
        )
    unknown = taxonomy_v4.unknown_codes(request.taxonomy_codes)
    if unknown:
        raise HTTPException(
            status_code=400,
            detail={"error": "unknown_taxonomy_code", "detail": f"Unknown taxonomy code(s): {unknown}"},
        )
    unknown_countries = await asyncio.to_thread(gdelt_filters.unknown_country_codes, request.countries)
    if unknown_countries:
        raise HTTPException(
            status_code=400,
            detail={"error": "unknown_country", "detail": f"Unknown country code(s): {unknown_countries}"},
        )
    country_names = await asyncio.to_thread(gdelt_filters.country_names, request.countries)
    taxonomy_queries, truncated = taxonomy_v4.search_specs(request.taxonomy_codes)
    if not summarizer_service._split_keywords(request.keyword) and not taxonomy_queries:
        raise HTTPException(
            status_code=400,
            detail={"error": "invalid_keyword", "detail": "enter a keyword or select a taxonomy topic"},
        )
    token = CancelToken()
    request_id = request.request_id
    if request_id:
        registry.register(request_id, _owner(user), token)
    started = time.monotonic()
    try:
        result, disconnected = await _run_cancellable(
            lambda: summarizer_service.search_and_summarize(
                request.keyword,
                request.date_from,
                request.date_to,
                request.limit,
                depth=request.depth,
                taxonomy_queries=taxonomy_queries,
                focus_countries=country_names, focus_country_codes=request.countries,
                sources=request.sources,
                cancel=token,
            ),
            token,
            http_request,
        )
    except SummarizeCancelled:
        logger.info(
            "summarize cancelled request_id=%s reason=%s elapsed=%.1fs keyword=%r",
            request_id, token.reason, time.monotonic() - started, request.keyword,
        )
        if token.reason == "client_disconnected":
            # Client is gone; nobody reads this body. 499 = nginx's "client closed request".
            raise HTTPException(status_code=499, detail={"error": "client_closed_request"})
        raise HTTPException(status_code=409, detail={"error": "summarize_cancelled"})
    except SummarizerError as exc:
        logger.exception("summarize failed keyword=%r date_from=%s date_to=%s", request.keyword, request.date_from, request.date_to)
        raise HTTPException(
            status_code=502,
            detail={"error": "summarize_failed", "detail": str(exc)},
        ) from exc
    finally:
        if request_id:
            registry.remove(request_id, token)

    if disconnected or token.cancelled:
        # Finished racing a cancel: never return it as a normal result.
        logger.info("summarize cancelled (late) request_id=%s elapsed=%.1fs", request_id, time.monotonic() - started)
        raise HTTPException(
            status_code=499 if token.reason == "client_disconnected" else 409,
            detail={"error": "summarize_cancelled"},
        )

    logger.info(
        "summarize ok request_id=%s keyword=%r date_from=%s date_to=%s count=%d elapsed=%.1fs",
        request_id, request.keyword, request.date_from, request.date_to, result["count"],
        time.monotonic() - started,
    )
    label_parts = [p for p in (request.keyword.strip(), taxonomy_v4.describe(request.taxonomy_codes, limit=6)) if p]
    query_label = " + ".join(label_parts) + (f" — {', '.join(country_names)}" if country_names else "")
    if request.sources != ["all"]:
        query_label += f" — Sources: {', '.join(request.sources)}"
    return SummarizeResponse(**result, taxonomy_truncated=truncated, query_label=query_label)


@router.get("/sources")
async def get_sources(user: dict = Depends(require_user)) -> dict:
    """The Source picker's options with counts and latest dates (cached a few minutes)."""
    from ..services import source_stats

    return {"sources": await asyncio.to_thread(source_stats.get_source_stats)}


@router.post("/summarize/{request_id}/cancel")
async def post_summarize_cancel(request_id: str, user: dict = Depends(require_user)) -> dict:
    """Signals a running summarize to stop at its next checkpoint. Registry is
    process-local and owner-scoped (user id); 404 if unknown, finished, or
    owned by someone else (indistinguishable on purpose)."""
    if not registry.cancel(request_id, _owner(user)):
        raise HTTPException(status_code=404, detail={"error": "unknown_request_id"})
    logger.info("summarize cancel requested request_id=%s", request_id)
    return {"cancelled": True}


@router.post("/send-report", response_model=SendReportResponse)
async def post_send_report(request: SendReportRequest) -> SendReportResponse:
    """Emails an already-generated report verbatim -- does not re-run the
    search, so what the recipient gets is exactly what the analyst saw on
    screen when they picked a recipient and pressed Send."""
    try:
        await asyncio.to_thread(
            send_report_email,
            to_emails=request.to_emails,
            keyword=request.keyword,
            date_from=request.date_from,
            date_to=request.date_to,
            summary=request.summary,
            events=[event.model_dump() for event in request.events],
            summary_sources=[source.model_dump() for source in request.summary_sources],
            all_sources=[source.model_dump() for source in request.all_sources],
        )
    except EmailError as exc:
        logger.exception("send-report failed to=%s keyword=%r", request.to_emails, request.keyword)
        raise HTTPException(
            status_code=502,
            detail={"error": "send_failed", "detail": str(exc)},
        ) from exc

    logger.info("report emailed to=%s keyword=%r date_from=%s date_to=%s", request.to_emails, request.keyword, request.date_from, request.date_to)
    return SendReportResponse(sent=True)
