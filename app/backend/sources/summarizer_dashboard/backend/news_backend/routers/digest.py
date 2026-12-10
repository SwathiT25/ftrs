"""GET/PUT /api/digest/settings, POST /api/digest/run-now,
GET/DELETE /api/digest/history, GET /api/digest/filters."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException

from ..schemas.digest import DigestFiltersResponse, DigestHistoryEntry, DigestSettingsIn, DigestSettingsOut
from ..services import digest_store, gdelt_filters, scheduler
from ..services.gdelt_filters import FilterDataError

logger = logging.getLogger("backend.digest_router")
router = APIRouter(tags=["digest"])


@router.get("/api/digest/filters", response_model=DigestFiltersResponse)
async def get_filters() -> DigestFiltersResponse:
    """Country / thematic root code / thematic event code option lists for
    the Daily Digest settings form. Countries need a live Postgres call
    (ShaktiDB); run both off the event loop and surface a clean 502 instead
    of hanging the request if that database is unreachable."""
    try:
        countries, taxonomy = await asyncio.gather(
            asyncio.to_thread(gdelt_filters.get_countries),
            asyncio.to_thread(gdelt_filters.get_taxonomy),
        )
    except FilterDataError as exc:
        raise HTTPException(
            status_code=502,
            detail={"error": "filters_unavailable", "detail": str(exc)},
        ) from exc
    return {"countries": countries, "roots": taxonomy["roots"], "events": taxonomy["events"]}


@router.get("/api/digest/settings", response_model=DigestSettingsOut | None)
async def get_settings() -> DigestSettingsOut | None:
    return digest_store.load_settings()


@router.put("/api/digest/settings", response_model=DigestSettingsOut)
async def put_settings(payload: DigestSettingsIn) -> DigestSettingsOut:
    settings = payload.model_dump()
    settings["updated_at"] = datetime.now(timezone.utc).isoformat()
    digest_store.save_settings(settings)
    scheduler.reschedule(settings["send_time"], settings["timezone"])
    return settings


@router.post("/api/digest/run-now", response_model=DigestHistoryEntry)
async def run_now() -> DigestHistoryEntry:
    if not digest_store.load_settings():
        raise HTTPException(
            status_code=400,
            detail={"error": "not_configured", "detail": "Save digest settings before running a test."},
        )
    # scheduler.run_now() does a live search + rerank + LLM call + SMTP send
    # synchronously -- run it off the event loop so it doesn't block other
    # requests for the several seconds that takes.
    result = await asyncio.to_thread(scheduler.run_now)
    if not result:
        raise HTTPException(
            status_code=500,
            detail={"error": "run_failed", "detail": "The digest run did not produce a result."},
        )
    return result


@router.get("/api/digest/history", response_model=list[DigestHistoryEntry])
async def get_history() -> list[DigestHistoryEntry]:
    return digest_store.load_history()


@router.delete("/api/digest/history/{entry_id}")
async def delete_history_entry(entry_id: str) -> dict[str, bool]:
    deleted = digest_store.delete_history_entry(entry_id)
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail={"error": "not_found", "detail": f"No history entry with id {entry_id!r}."},
        )
    return {"deleted": True}
