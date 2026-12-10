"""GET/PUT /api/social-summarizer/digest/settings, POST /api/social-summarizer/digest/enabled,
POST /api/social-summarizer/digest/run-now, GET/DELETE /api/social-summarizer/digest/history.

Ported from the standalone sm_summarizer/main.py's digest endpoints. Settings/history are
scoped to the authenticated caller (Depends(require_user)) rather than a client-supplied
user_id field -- the source app trusted {"user_id": 1} from the request body; this backend
follows the same per-caller ownership model as the News Daily Digest instead.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException

from auth.deps import require_user

from ..schemas.digest import DigestEnabledIn, DigestSettingsIn
from ..services import digest_store, scheduler

logger = logging.getLogger("backend.social_summarizer.digest_router")

router = APIRouter(prefix="/api/social-summarizer/digest", tags=["social-summarizer-digest"],
                    dependencies=[Depends(require_user)])

_DEFAULT_SETTINGS = {
    "enabled": True,
    "keyword": "",
    "handles": [],
    "channels": ["twitter", "instagram", "facebook", "youtube", "reddit"],
    "to_emails": [],
    "send_time": "08:00",
    "timezone": "Asia/Kolkata",
    "mode": "summary",
}


@router.get("/settings")
async def get_settings(user: dict = Depends(require_user)) -> dict:
    settings = await asyncio.to_thread(digest_store.load_settings, user["id"])
    if not settings:
        return {"user_id": user["id"], **_DEFAULT_SETTINGS}
    return settings


@router.put("/settings")
async def put_settings(payload: DigestSettingsIn, user: dict = Depends(require_user)) -> dict:
    data = payload.model_dump()
    saved = await asyncio.to_thread(digest_store.save_settings, user["id"], data)
    try:
        await asyncio.to_thread(scheduler.reschedule, user["id"], saved)
    except Exception:
        # Settings are already saved; a scheduling hiccup must not report the save as failed --
        # the job is re-registered from the saved row on the next process restart.
        logger.exception("social summarizer digest reschedule failed for user_id=%s", user["id"])
    return {"status": "success", "settings": saved}


@router.post("/enabled")
async def set_enabled(payload: DigestEnabledIn, user: dict = Depends(require_user)) -> dict:
    changed = await asyncio.to_thread(digest_store.set_enabled, user["id"], payload.enabled)
    if not changed:
        raise HTTPException(
            status_code=400,
            detail={"error": "not_configured", "detail": "Save digest settings before pausing or resuming."},
        )
    return {"enabled": payload.enabled}


@router.post("/run-now")
async def run_digest_now(user: dict = Depends(require_user)) -> dict:
    result = await asyncio.to_thread(scheduler.run_now, user["id"])
    if not result:
        raise HTTPException(
            status_code=400,
            detail={"error": "not_configured", "detail": "Save digest settings before running a test."},
        )
    return result


@router.get("/history")
async def get_digest_history(user: dict = Depends(require_user)) -> list[dict]:
    return await asyncio.to_thread(digest_store.load_history, user["id"])


@router.delete("/history/{entry_id}")
async def delete_digest_history(entry_id: str, user: dict = Depends(require_user)) -> dict:
    deleted = await asyncio.to_thread(digest_store.delete_history_entry, user["id"], entry_id)
    if not deleted:
        raise HTTPException(status_code=404, detail={"error": "not_found", "detail": "History entry not found."})
    return {"deleted": True}
