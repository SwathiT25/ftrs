"""HTTP routes (thin handlers). The logic lives in geoint.modules.imagery.application.ml_ops."""

from __future__ import annotations

from fastapi import APIRouter, Request
from geoint.modules.imagery.application import ml_ops as svc

router = APIRouter(prefix="/ml", tags=["ml"])

@router.get("/status")
def ml_status():
    """Report whether the segmentation backend is available.

    Cheap by design: it never loads models. It probes an external/already
    running server, or reports whether ``samgeo-api`` can be launched on demand.

    Returns:
        A dict with ``available``, a human ``message``, the resolved ``url``
        when known, ``default_model``, and (when a server is reachable) the
        backend ``version`` and available ``models``.
    """
    payload: dict = {"available": False, "default_model": svc.DEFAULT_MODEL}

    # 1) A reachable server (external URL or an already-launched child). Read the
    # child URL under the lock so a concurrent stop_child_server() cannot null
    # it mid-read.
    if svc._EXTERNAL_URL:
        base = svc._EXTERNAL_URL.rstrip("/")
    else:
        with svc._child_lock:
            base = svc._child.get("url")
    if base and svc._is_healthy(base):
        try:
            httpx = svc._require_httpx()
            version = httpx.get(f"{base}/health", timeout=5).json().get("version")
            models = httpx.get(f"{base}/models", timeout=5).json().get("models", {})
        except Exception:  # noqa: BLE001
            version, models = None, {}
        payload.update(
            available=True,
            message="Segmentation backend (samgeo-api) is ready.",
            url=svc._redact_url(base),
            version=version,
            models=models,
        )
        return payload

    if svc._EXTERNAL_URL:
        payload["message"] = (
            f"GEOINT_ML_SAMGEO_URL is set to {svc._redact_url(svc._EXTERNAL_URL)} but "
            "the server is not responding."
        )
        return payload

    # 2) No server running yet: can we launch one on demand?
    try:
        svc._require_httpx()
    except svc.RuntimeBootstrapError as exc:
        payload["message"] = str(exc)
        return payload

    if svc._launch_command() is not None:
        payload.update(
            available=True,
            message="samgeo-api is installed and will start on first use.",
        )
        return payload

    payload["message"] = (
        "Segmentation backend is unavailable. Install it with: "
        "pip install segment-geospatial[api,samgeo3], or set "
        "GEOINT_ML_SAMGEO_URL to an existing samgeo-api server."
    )
    return payload


@router.get("/models")
async def ml_models():
    """Proxy the backend model catalogue (available + loaded models)."""
    return await svc._forward_get("/models")


@router.post("/segment/automatic")
async def segment_automatic(request: Request):
    """Automatic mask generation (proxied to samgeo-api /segment/automatic)."""
    return await svc._forward_segment(request, "/segment/automatic")


@router.post("/segment/predict")
async def segment_predict(request: Request):
    """Box/point prompt segmentation (proxied to /segment/predict)."""
    return await svc._forward_segment(request, "/segment/predict")


@router.post("/segment/text")
async def segment_text(request: Request):
    """Text-prompt segmentation (proxied to /segment/text)."""
    return await svc._forward_segment(request, "/segment/text")
