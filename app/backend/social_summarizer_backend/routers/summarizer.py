"""POST /api/social-summarizer/generate-report, POST /api/social-summarizer/send-report,
GET/POST/DELETE /api/social-summarizer/handles* -- the Report Generator + handle-library
surface. Ported from the standalone sm_summarizer/main.py.

Two routes from the source app are deliberately NOT ported here:
  * POST /api/download_pdf -- shelled out to a hardcoded /usr/bin/chromium binary. The
    platform's News Report Generator instead builds PDFs client-side with jspdf (already a
    project dependency); the Social Report Generator reuses that same approach, so no server
    route or new container dependency is needed.
  * GET /api/users/alert_users -- a hardcoded 30-entry fake-analyst list plus duplicate live
    lookups against two databases. The platform already has one shared, real roster for this
    exact purpose: GET /api/s2/alerts/users (s2grid_backend). The frontend uses that instead.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException

from auth.deps import require_user

from ..schemas.summarizer import AddHandleRequest, GenerateReportRequest, SendReportRequest
from ..services import handle_store, summarizer_service
from ..services.emailer import EmailError, send_report_email
from ..services.retrieval import RetrievalUnavailable
from ..services.summarizer_service import _normalize_to_iso_date, search_and_summarize

logger = logging.getLogger("backend.social_summarizer.summarizer_router")

router = APIRouter(prefix="/api/social-summarizer", tags=["social-summarizer"], dependencies=[Depends(require_user)])


def _validate_date_window(start_date: str, end_date: str) -> None:
    today_str = datetime.now().strftime("%Y-%m-%d")
    if start_date:
        s_d = _normalize_to_iso_date(start_date)
        if s_d > today_str:
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_date", "detail": "Start date cannot be in the future."},
            )
    if end_date:
        e_d = _normalize_to_iso_date(end_date)
        if e_d > today_str:
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_date", "detail": "End date cannot be in the future."},
            )
    if start_date and end_date:
        s_d = _normalize_to_iso_date(start_date)
        e_d = _normalize_to_iso_date(end_date)
        if s_d > e_d:
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_date_range", "detail": "Start date cannot cross or be after end date."},
            )


@router.get("/platforms")
async def list_platforms() -> list[str]:
    """The 14 platforms the Report Generator / Daily Digest / Alert Sessions can scope to."""
    return summarizer_service.SUPPORTED_PLATFORMS


@router.post("/generate-report")
async def generate_report(req: GenerateReportRequest, _user: dict = Depends(require_user)) -> dict:
    _validate_date_window(req.start_date or "", req.end_date or "")
    report_mode = req.mode or req.depth or "summary"
    try:
        return await asyncio.to_thread(
            search_and_summarize,
            keyword=req.keyword or "",
            start_date=req.start_date or "",
            end_date=req.end_date or "",
            limit=req.limit,
            handles=req.handles,
            channels=req.channels,
            mode=report_mode,
        )
    except RetrievalUnavailable as exc:
        logger.error("generate-report: search unavailable (%s)", exc)
        raise HTTPException(status_code=503, detail={"error": "search_unavailable",
                                                     "detail": "Social media search is unavailable right now. Try again shortly."}) from exc
    except summarizer_service.SummaryError as exc:
        logger.error("generate-report: summary failed (%s)", exc.__cause__ or exc)
        raise HTTPException(status_code=502, detail={"error": "summary_failed",
                                                     "detail": "Posts were found, but the summary could not be generated. Try again."}) from exc
    except Exception as exc:
        logger.exception("generate-report failed")
        raise HTTPException(status_code=500, detail={"error": "internal_server_error",
                                                     "detail": "Report generation failed."}) from exc


@router.post("/send-report")
async def send_report(req: SendReportRequest, _user: dict = Depends(require_user)) -> dict:
    try:
        await asyncio.to_thread(
            send_report_email,
            to_emails=req.to_emails,
            keyword=req.keyword,
            date_from=req.date_from,
            date_to=req.date_to,
            summary=req.summary,
            events=req.events,
            all_sources=req.all_sources,
        )
        return {"sent": True, "message": f"Sent to {', '.join(req.to_emails)}."}
    except EmailError as exc:
        raise HTTPException(status_code=502, detail={"error": "email_failed", "detail": str(exc)}) from exc


# --- HANDLE LIBRARY ---

@router.get("/handles")
async def get_all_handles() -> dict:
    return {"handles": await asyncio.to_thread(handle_store.list_handles, "all")}


@router.get("/handles/{platform}")
async def get_platform_handles(platform: str) -> dict:
    return {"handles": await asyncio.to_thread(handle_store.list_handles, platform)}


@router.post("/handles/custom")
async def add_custom_platform_handle(req: AddHandleRequest, _user: dict = Depends(require_user)) -> dict:
    item = await asyncio.to_thread(
        handle_store.add_custom_handle, req.platform, req.handle, req.display_name, req.category
    )
    return {"status": "success", "handle": item}


@router.delete("/handles/custom/{handle_id}")
async def delete_custom_platform_handle(handle_id: int, _user: dict = Depends(require_user)) -> dict:
    deleted = await asyncio.to_thread(handle_store.delete_handle, handle_id)
    if not deleted:
        raise HTTPException(status_code=404, detail={"error": "not_found", "detail": "Handle not found."})
    return {"deleted": True}
