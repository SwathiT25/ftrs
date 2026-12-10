"""Administrator routes under /fortress/feeds: see and trigger every ingestor (OSM, imagery catalog, annotations, Planet, ...) through the ingestion container.

A thin pass-through: the container owns the feeds, their options and their rules; this only adds who may call it (the Access Engine, administrators only)
and keeps the control token on the server. Everything a caller sends is validated here for shape and again by the container for meaning.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, Query
from starlette.concurrency import run_in_threadpool

from geoint.sdk import scope as _scope
from fortress.modules.imagery.feeds.infrastructure import control_client as cc

logger = logging.getLogger("geoint.fortress.feeds.api")
router = APIRouter(prefix="/fortress/feeds", tags=["fortress-feeds"])
_FEED = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


def _feed(name: str) -> str:
    if not _FEED.match(name):
        raise HTTPException(status_code=404, detail="Unknown feed")
    return name


def _actor() -> str:
    return _scope.current_actor("api") or "api"


async def _go(method: str, path: str, **kw: Any) -> Any:
    try:
        return await run_in_threadpool(lambda: cc.call(method, path, actor=_actor(), **kw))
    except cc.IngestionRefused as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
    except cc.IngestionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("")
async def list_feeds() -> dict[str, Any]:
    if not cc.configured():
        return {"connected": False, "reason": "The ingestion service is not connected (GEOINT_INGEST_CONTROL_URL / GEOINT_INGEST_CONTROL_TOKEN are not set).", "feeds": []}
    out = await _go("GET", "/feeds")
    return {"connected": True, "reason": None, **out}


@router.post("/{feed}/run", status_code=202)
async def run_feed(feed: str, body: dict[str, Any] = Body(default_factory=dict)) -> Any:
    options = body.get("options") if isinstance(body, dict) else None
    if options is not None and not isinstance(options, dict):
        raise HTTPException(status_code=422, detail="options must be an object")
    logger.info("feed run requested: %s options=%s by %s", feed, options, _actor())
    return await _go("POST", f"/feeds/{_feed(feed)}/run", json={"options": options or {}})


@router.post("/{feed}/backfill", status_code=202)
async def backfill(feed: str, days: float = Query(30, gt=0, le=366), quiet: bool = True) -> Any:
    logger.info("feed back-fill requested: %s days=%s quiet=%s by %s", feed, days, quiet, _actor())
    return await _go("POST", f"/feeds/{_feed(feed)}/backfill", params={"days": days, "quiet": str(quiet).lower()})


@router.post("/{feed}/pause")
async def pause(feed: str) -> Any:
    logger.info("feed paused: %s by %s", feed, _actor())
    return await _go("POST", f"/feeds/{_feed(feed)}/pause")


@router.post("/{feed}/resume")
async def resume(feed: str) -> Any:
    logger.info("feed resumed: %s by %s", feed, _actor())
    return await _go("POST", f"/feeds/{_feed(feed)}/resume")


@router.get("/requests/{request_id}")
async def get_request(request_id: int) -> Any:
    return await _go("GET", f"/requests/{int(request_id)}")


@router.post("/requests/{request_id}/cancel")
async def cancel_request(request_id: int) -> Any:
    logger.info("feed request %s cancel by %s", request_id, _actor())
    return await _go("POST", f"/requests/{int(request_id)}/cancel")


@router.get("/runs")
async def runs(feed: Optional[str] = None, limit: int = Query(50, ge=1, le=500)) -> Any:
    return await _go("GET", "/runs", params={"limit": limit, **({"feed": _feed(feed)} if feed else {})})


@router.get("/runs/{run_id}")
async def get_run(run_id: int) -> Any:
    return await _go("GET", f"/runs/{int(run_id)}")


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: int) -> Any:
    logger.info("feed run %s cancel by %s", run_id, _actor())
    return await _go("POST", f"/runs/{int(run_id)}/cancel")


@router.get("/dead-letters")
async def dead_letters(feed: Optional[str] = None) -> Any:
    return await _go("GET", "/dead-letters", params={"feed": _feed(feed)} if feed else None)


@router.post("/dead-letters/{dl_id}/retry")
async def retry_dead_letter(dl_id: int) -> Any:
    logger.info("dead letter %s retry by %s", dl_id, _actor())
    return await _go("POST", f"/dead-letters/{int(dl_id)}/retry")
