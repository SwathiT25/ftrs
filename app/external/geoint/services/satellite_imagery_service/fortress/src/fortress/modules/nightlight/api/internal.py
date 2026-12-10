"""Machine routes of the `nightlight` feed (the ingestion container's deliveries). Same door as the OSM and imagery ones: collector token, fail closed."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from starlette.concurrency import run_in_threadpool

from fortress.modules.imagery.feeds.api.machine import Units, collector_only
from fortress.modules.nightlight.application import service

router = APIRouter(prefix="/internal/v1", tags=["nightlight-internal"], include_in_schema=False)


@router.get("/nightlight/known-nights", dependencies=[Depends(collector_only)])
async def known_nights() -> dict[str, Any]:
    return await run_in_threadpool(service.known)


@router.post("/ingest/nightlight", dependencies=[Depends(collector_only)])
async def ingest_nightlight(body: Units) -> dict[str, Any]:
    out = await run_in_threadpool(service.register, body.units)
    if out["rejected"] and not (out["stored"] or out["skipped"]):
        raise HTTPException(status_code=422, detail=f"every unit was rejected: {out['rejected'][:3]}")
    return out
