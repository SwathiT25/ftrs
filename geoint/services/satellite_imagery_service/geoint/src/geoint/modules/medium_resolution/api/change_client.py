"""HTTP routes (thin handlers). The logic lives in geoint.modules.medium_resolution.change_detection.gpu.client."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from typing import Any
from fastapi.responses import Response
from fastapi.concurrency import run_in_threadpool
from geoint.modules.medium_resolution.change_detection.gpu import client as svc
from geoint.modules.medium_resolution.change_detection.gpu.client import MosaicPairRequest

router = APIRouter(prefix="/changedetect", tags=["change-detection"])

@router.get("/status")
def change_detection_status() -> dict[str, Any]:
    """Report whether the change-detection backend is available.

    Cheap by design: it only probes ``/health``. Never leaks the backend's
    ``weights_dir`` (a local filesystem path on the GPU host) to the browser.

    Returns:
        A dict with ``available``, a human ``message``, the resolved ``url``
        when known, and (when reachable) ``device``, ``gpu``, and
        ``models_loaded``.
    """
    if not svc._EXTERNAL_URL:
        return {
            "available": False,
            "message": (
                "Change detection is not configured. Set GEOINT_CHANGE_DETECTION_URL "
                "to an already-running Change Detection API."
            ),
        }

    base = svc._EXTERNAL_URL.rstrip("/")
    health = svc._is_healthy(base)
    if health is None:
        return {
            "available": False,
            "message": (
                f"GEOINT_CHANGE_DETECTION_URL is set to {svc._redact_url(base)} but "
                "the server is not responding."
            ),
            "url": svc._redact_url(base),
        }
    return {
        "available": True,
        "message": "Change detection backend is ready.",
        "url": svc._redact_url(base),
        "device": health.get("device"),
        "gpu": health.get("gpu"),
        "models_loaded": health.get("models_loaded", []),
    }


@router.get("/models")
async def change_detection_models():
    """Proxy the backend's model catalogue (available + loaded models)."""
    base = svc._resolve_base()
    httpx = svc._require_httpx()
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(f"{base}/models")
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=svc._backend_error_detail(exc))
    return Response(
        content=resp.content,
        status_code=resp.status_code,
        media_type=resp.headers.get("content-type"),
    )


@router.post("/predict/{model_name}")
async def predict(request: Request, model_name: str) -> Response:
    """Any-images mode: transparent multipart passthrough to /predict/{model}.

    Streams the raw request body and content-type through unchanged so the
    "pre"/"post" files and tuning params (threshold, img_size, window_overlap,
    generate_outputs) all forward exactly as the browser sent them, and a
    large upload is never buffered whole in the sidecar's memory. Not cached
    (the inputs are raw uploaded bytes -- no stable cache key without hashing
    the upload).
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
        httpx, "POST", f"{base}/predict/{model_name}", content=_body_iter(), headers=headers
    )


@router.post("/predict_paths/{model_name}")
async def predict_paths(model_name: str, body: MosaicPairRequest) -> Response:
    """Mosaic Timeline mode: resolve two mosaic ids to NAS paths, forward to
    /predict_paths/{model}. The browser only ever supplies mosaic ids — the
    actual filesystem path is resolved here, server-side, so it can never
    smuggle in an arbitrary path.
    """
    # Region scope BEFORE the result cache: a cached result for a pair must never be served to a caller who cannot see it.
    await run_in_threadpool(svc.get_mosaic_path, body.pre_mosaic_id)
    await run_in_threadpool(svc.get_mosaic_path, body.post_mosaic_id)
    cache_key = svc._cache_key(model_name, body)
    cached = svc._cache_get(cache_key)
    if cached is not None:
        return cached

    base = svc._resolve_base()
    httpx = svc._require_httpx()
    # DuckDB path resolution is synchronous file/DB I/O; off the event loop so
    # one change-detection request doesn't stall every other concurrent
    # sidecar request (mosaics browsing, status polls, ...) for its duration.
    pre_path = await run_in_threadpool(svc.get_mosaic_path, body.pre_mosaic_id)
    post_path = await run_in_threadpool(svc.get_mosaic_path, body.post_mosaic_id)
    data = {
        "pre_path": pre_path,
        "post_path": post_path,
        "threshold": body.threshold,
        "window_overlap": body.window_overlap,
        "generate_outputs": body.generate_outputs,
    }
    if body.img_size is not None:
        data["img_size"] = body.img_size
    return await svc._forward_streaming(
        httpx, "POST", f"{base}/predict_paths/{model_name}", data=data, cache_key=cache_key
    )
