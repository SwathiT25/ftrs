"""HTTP routes (thin handlers). The logic lives in geoint.modules.imagery.stitching.align."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from typing import Any
from fastapi.responses import Response
import urllib.parse
from geoint.modules.imagery.stitching import align as svc

router = APIRouter(prefix="/stitching", tags=["stitching"])

@router.get("/status")
def stitching_status() -> dict[str, Any]:
    """Report whether the stitching (NodeODM) backend is available.

    Returns:
        A dict with ``available``, a human ``message``, the resolved ``url``
        when known, and (when reachable) NodeODM's own version/capacity info.
    """
    if not svc._EXTERNAL_URL:
        return {
            "available": False,
            "message": (
                "Stitching is not configured. Set GEOINT_STITCHING_URL to an "
                "already-running NodeODM instance."
            ),
        }

    base = svc._EXTERNAL_URL.rstrip("/")
    info = svc._is_healthy(base)
    if info is None:
        return {
            "available": False,
            "message": (
                f"GEOINT_STITCHING_URL is set to {svc._redact_url(base)} but the "
                "server is not responding."
            ),
            "url": svc._redact_url(base),
        }
    return {
        "available": True,
        "message": "Stitching backend is ready.",
        "url": svc._redact_url(base),
        "version": info.get("version"),
        "engine": info.get("engine"),
        "engine_version": info.get("engineVersion"),
        "task_queue_count": info.get("taskQueueCount"),
        "max_parallel_tasks": info.get("maxParallelTasks"),
        "max_images": info.get("maxImages"),
    }


@router.post("/tasks")
async def create_task(request: Request) -> Response:
    """Create a stitching task: transparent multipart passthrough to NodeODM's
    ``/task/new``. The browser's ``images`` files, optional GCP file, ``name``,
    and ``options`` (a JSON array of ``{name, value}`` processing options --
    see ``GET /stitching/options``) all forward exactly as sent, streamed
    through rather than buffered whole in the sidecar's memory.
    """
    base = svc._resolve_base()
    httpx = svc._require_httpx()
    headers = {}
    content_type = request.headers.get("content-type")
    if content_type:
        headers["content-type"] = content_type

    async def _body_iter():
        async for chunk in request.stream():
            if chunk:
                yield chunk

    return await svc._forward_streaming(
        httpx, "POST", f"{base}/task/new", content=_body_iter(), headers=headers
    )


@router.get("/options")
async def processing_options() -> Response:
    """Proxy NodeODM's ``/options``: every processing option this ODM engine
    accepts (name, type, default, help text) -- lets the "Stitch Images"
    dialog build its advanced-options form from the engine's own schema
    instead of hardcoding a copy that could drift from the installed version.
    """
    base = svc._resolve_base()
    httpx = svc._require_httpx()
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(f"{base}/options")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=svc._backend_error_detail(exc))
    return Response(
        content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type")
    )


@router.get("/tasks/{task_uuid}")
async def task_info(task_uuid: str) -> Response:
    """Proxy ``/task/{uuid}/info``: status, processing stage, progress
    percentage, and (once completed) output statistics. Poll this to track a
    submitted task."""
    base = svc._resolve_base()
    httpx = svc._require_httpx()
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(f"{base}/task/{urllib.parse.quote(task_uuid)}/info")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=svc._backend_error_detail(exc))
    return Response(
        content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type")
    )


@router.get("/tasks/{task_uuid}/download")
async def download_task_asset(task_uuid: str, asset: str = "all.zip") -> Response:
    """Proxy ``/task/{uuid}/download/{asset}``, streamed. Defaults to the full
    ``all.zip`` (orthophoto + point cloud + mesh + report); pass
    ``?asset=orthophoto.tif`` to fetch just the orthomosaic."""
    if asset not in svc._DOWNLOAD_ASSETS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown asset {asset!r}. Expected one of: {sorted(svc._DOWNLOAD_ASSETS)}",
        )
    base = svc._resolve_base()
    httpx = svc._require_httpx()
    return await svc._forward_streaming(
        httpx,
        "GET",
        f"{base}/task/{urllib.parse.quote(task_uuid)}/download/{urllib.parse.quote(asset)}",
    )


@router.post("/tasks/{task_uuid}/remove")
async def remove_task(task_uuid: str) -> Response:
    """Proxy ``/task/remove``: delete a task and its output from the NodeODM
    host once its result has been fetched/saved elsewhere."""
    base = svc._resolve_base()
    httpx = svc._require_httpx()
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(f"{base}/task/remove", data={"uuid": task_uuid})
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=svc._backend_error_detail(exc))
    return Response(
        content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type")
    )


@router.post("/tasks/{task_uuid}/cancel")
async def cancel_task(task_uuid: str) -> Response:
    """Proxy ``/task/cancel``: stop a task that is still queued or running."""
    base = svc._resolve_base()
    httpx = svc._require_httpx()
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(f"{base}/task/cancel", data={"uuid": task_uuid})
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=svc._backend_error_detail(exc))
    return Response(
        content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type")
    )
