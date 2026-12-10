"""GET/PUT /api/summarizer/digest/settings, POST /api/summarizer/digest/run-now,
GET/DELETE /api/summarizer/digest/history, GET /api/summarizer/digest/filters.

Standalone these were /api/digest/*; they moved under the summarizer's own
/api/summarizer prefix so the unified backend can route every path this package
owns with one prefix check.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException

from auth.deps import require_user

from ..schemas.digest import (
    DigestEnabledIn, DigestFiltersResponse, DigestHistoryEntry, DigestSettingsIn, DigestSettingsOut,
)
from ..services import digest_store, gdelt_filters, scheduler
from ..services.gdelt_filters import FilterDataError

logger = logging.getLogger("backend.digest_router")
# Any signed-in user -- same reasoning as summarizer.router.
def _digest_disabled() -> None:
    """DAILY DIGEST DISABLED (2026-10-18). This router is mounted by more than one app (the Summarizer app, which no
    longer includes it, and the ADS-B app's own copy), so the switch lives here: every route answers 404 before auth
    runs, and no ADS-B file has to change. To bring the Daily Digest back, remove this dependency from the router below
    (and see CLAUDE.md for the UI and scheduler lines)."""
    raise HTTPException(status_code=404, detail={"error": "not_found", "detail": "The Daily Digest is switched off."})


router = APIRouter(prefix="/api/summarizer/digest", tags=["digest"],
                   dependencies=[Depends(_digest_disabled), Depends(require_user)])


@router.get("/filters", response_model=DigestFiltersResponse)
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


@router.get("/settings", response_model=DigestSettingsOut | None)
async def get_settings(user: dict = Depends(require_user)) -> DigestSettingsOut | None:
    return await asyncio.to_thread(digest_store.load_settings, user["id"])


@router.put("/settings", response_model=DigestSettingsOut)
async def put_settings(payload: DigestSettingsIn, user: dict = Depends(require_user)) -> DigestSettingsOut:
    settings = payload.model_dump()
    # The thematic root/event code filters are retired (see scheduler._run_digest_job_locked); saving clears any left over.
    settings["root_codes"], settings["event_codes"] = [], []
    settings["updated_at"] = datetime.now(timezone.utc).isoformat()
    await asyncio.to_thread(digest_store.save_settings, user["id"], settings)
    try:
        scheduler.reschedule(user["id"], settings["send_time"], settings["timezone"])
    except Exception:
        # The settings are already saved; a scheduling hiccup must not report the save as
        # failed. The job is re-registered from the saved row on the next restart.
        logger.exception("daily digest reschedule failed for user_id=%s", user["id"])
    return settings


@router.get("/status")
async def get_status(user: dict = Depends(require_user)) -> dict:
    """The status card: state (scheduled / due / retrying / sent / paused ...), next run, retries left, last run, last
    success and counts. Computed from the saved settings and the run history; see scheduler.build_status."""
    settings, history = await asyncio.gather(
        asyncio.to_thread(digest_store.load_settings, user["id"]),
        asyncio.to_thread(digest_store.load_history, user["id"]),
    )
    return scheduler.build_status(settings, history, datetime.now(timezone.utc))


@router.post("/enabled")
async def set_enabled(payload: DigestEnabledIn, user: dict = Depends(require_user)) -> dict[str, bool]:
    """Pause or resume the digest from the status card without saving the rest of the form."""
    changed = await asyncio.to_thread(digest_store.set_enabled, user["id"], payload.enabled)
    if not changed:
        raise HTTPException(
            status_code=400,
            detail={"error": "not_configured", "detail": "Save digest settings before pausing or resuming."},
        )
    return {"enabled": payload.enabled}


@router.post("/run-now", response_model=DigestHistoryEntry)
async def run_now(user: dict = Depends(require_user)) -> DigestHistoryEntry:
    if not await asyncio.to_thread(digest_store.load_settings, user["id"]):
        raise HTTPException(
            status_code=400,
            detail={"error": "not_configured", "detail": "Save digest settings before running a test."},
        )
    # scheduler.run_now() does a live search + rerank + LLM call + SMTP send
    # synchronously -- run it off the event loop so it doesn't block other
    # requests for the several seconds that takes.
    try:
        result = await asyncio.to_thread(scheduler.run_now, user["id"])
    except scheduler.DigestBusyError:
        raise HTTPException(
            status_code=409,
            detail={"error": "already_running",
                    "detail": "Your digest is already being generated (scheduled run or another test). "
                              "Wait a minute and check the history below."},
        )
    if not result:
        raise HTTPException(
            status_code=500,
            detail={"error": "run_failed", "detail": "The digest run did not produce a result."},
        )
    return result


@router.get("/history", response_model=list[DigestHistoryEntry])
async def get_history(user: dict = Depends(require_user)) -> list[DigestHistoryEntry]:
    return await asyncio.to_thread(digest_store.load_history, user["id"])


@router.delete("/history/{entry_id}")
async def delete_history_entry(entry_id: str, user: dict = Depends(require_user)) -> dict[str, bool]:
    deleted = await asyncio.to_thread(digest_store.delete_history_entry, user["id"], entry_id)
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail={"error": "not_found", "detail": f"No history entry with id {entry_id!r}."},
        )
    return {"deleted": True}
