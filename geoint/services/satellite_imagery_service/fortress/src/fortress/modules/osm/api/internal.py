"""Machine-to-machine routes for the collector (`ingestion_service`). NOT part of the browser API:

 - they live under /internal/v1 (outside every module prefix, so the person-facing access guard does not run on them);
 - every call must carry `Authorization: Bearer <GEOINT_INGEST_TOKEN>`; with no token configured every call is refused (fail closed);
 - the front-end proxy does not forward /internal (and blocks it under /sidecar/), so it is reachable only on the private network.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from starlette.concurrency import run_in_threadpool

from fortress.modules.imagery.feeds.api.machine import MAX_UNITS, Units, collector_only  # noqa: F401  (shared door of the machine routes)
from fortress.modules.osm.application import service

router = APIRouter(prefix="/internal/v1", tags=["osm-internal"], include_in_schema=False)


@router.get("/osm/watch-areas", dependencies=[Depends(collector_only)])
def watch_areas() -> dict[str, Any]:
    return {"areas": service.areas_for_collector()}


@router.post("/ingest/osm-events", dependencies=[Depends(collector_only)])
async def osm_events(body: Units) -> dict[str, Any]:
    return await run_in_threadpool(service.ingest_events, body.units)


@router.post("/ingest/osm-status", dependencies=[Depends(collector_only)])
async def osm_status(body: Units) -> dict[str, Any]:
    results = []
    for u in body.units:
        try:
            payload = u["payload"]
            payload["run_id"] = int(payload["run_id"])
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=f"malformed status unit: {exc}") from exc
        results.append(await run_in_threadpool(service.close_run, payload))
    return {"runs": results}
