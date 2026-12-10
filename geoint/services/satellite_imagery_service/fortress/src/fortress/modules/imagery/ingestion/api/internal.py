"""Machine routes of the `imagery_catalog` feed (the ingestion container's NAS scan). Same door as the OSM ones: collector token, fail closed."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from starlette.concurrency import run_in_threadpool

from fortress.modules.imagery.feeds.api.machine import Units, collector_only
from fortress.modules.imagery.ingestion.application import imagery_feed

router = APIRouter(prefix="/internal/v1", tags=["imagery-internal"], include_in_schema=False)


@router.get("/imagery/known-mosaics", dependencies=[Depends(collector_only)])
async def known_mosaics() -> dict[str, Any]:
    return await run_in_threadpool(imagery_feed.known)


@router.post("/ingest/mosaics", dependencies=[Depends(collector_only)])
async def ingest_mosaics(body: Units) -> dict[str, Any]:
    out = await run_in_threadpool(imagery_feed.register, body.units)
    if out["rejected"] and not out["places"]:
        raise HTTPException(status_code=422, detail=f"every unit was rejected: {out['rejected'][:3]}")
    return out


@router.get("/imagery/known-annotations", dependencies=[Depends(collector_only)])
async def known_annotations() -> dict[str, Any]:
    return await run_in_threadpool(imagery_feed.known_annotation_pairs)


@router.post("/ingest/annotations", dependencies=[Depends(collector_only)])
async def ingest_annotations(body: Units) -> dict[str, Any]:
    out = await run_in_threadpool(imagery_feed.register_annotations, body.units)
    if out["rejected"] and not (out["stored"] or out["skipped"] or out["no_place"] or out["no_pictures"]):
        raise HTTPException(status_code=422, detail=f"every unit was rejected: {out['rejected'][:3]}")
    return out
