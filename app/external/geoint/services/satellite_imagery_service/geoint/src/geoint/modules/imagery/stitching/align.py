"""Photogrammetry stitching sidecar endpoints.

Backs a "Stitch Images" tool: submit a set of overlapping drone/aerial photos
and get back an orthomosaic (and optionally a point cloud / mesh), closing the
platform's one remaining acquisition-side gap the Data Support plan called
out -- turning raw overlapping photos into a single georeferenced map layer,
which none of GeoInt's existing conversion/raster tools do (they all expect
imagery that is already a single stitched raster).

Like ``change_detection.py``, this module never runs any processing itself --
it is a thin reverse-proxy in front of an already-running NodeODM instance
(OpenDroneMap's REST photogrammetry engine, `opendronemap/nodeodm` in
``docker-compose.yml``), reached at a fixed URL. NodeODM owns the actual
queueing, processing, and result storage; this proxy exists so the browser
never needs direct network access to it and so uploads/downloads pass through
the same same-origin ``/sidecar`` path everything else here uses.

Endpoints, matching NodeODM's own REST API one level down:

- ``POST /stitching/tasks`` -- create a task. Transparent multipart
  passthrough to NodeODM's ``/task/new``: the browser's ``images`` files (plus
  an optional GCP file, ``options`` JSON, ``name``) forward unchanged.
- ``GET /stitching/tasks/{uuid}`` -- proxy of ``/task/{uuid}/info`` (status,
  processing stage, progress percentage, and, once done, the output stats).
- ``GET /stitching/tasks/{uuid}/download`` -- proxy of
  ``/task/{uuid}/download/{asset}``, restricted to a known-safe asset
  allowlist (``all.zip`` by default, or ``orthophoto.tif`` to fetch just the
  orthomosaic without the point cloud/mesh/report also in the zip).
- ``POST /stitching/tasks/{uuid}/remove`` -- proxy of ``/task/remove``, to
  free the task's storage on the NodeODM host once its result has been saved.

Configuration:

- ``GEOINT_STITCHING_URL`` -- base URL of the already-running NodeODM
  instance (e.g. ``http://nodeodm-host:3000``).
  Required; when unset, ``GET /stitching/status`` reports
  ``available: false`` and the work endpoints return 503.

All endpoints degrade gracefully: ``GET /stitching/status`` never raises, and
the work endpoints return 503 when the backend URL is unset or unreachable.
"""

from __future__ import annotations

import logging
import os
import urllib.parse
from typing import Any, AsyncIterator, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

logger = logging.getLogger("geoint.stitching")

_EXTERNAL_URL = os.environ.get("GEOINT_STITCHING_URL", "").strip()

# A full ODM reconstruction of even a modest photo set can run for many
# minutes; a genuinely unreachable host should still fail fast, so only the
# read phase (waiting on NodeODM's response) gets the long budget.
_PROXY_TIMEOUT_SECS = 1800

# NodeODM resolves `{asset}` against its own task directory, so an unknown
# value just 404s there -- this allowlist exists to keep the sidecar's own
# API surface small and self-documenting, not as a path-traversal guard.
_DOWNLOAD_ASSETS = {
    "all.zip",  # everything: orthophoto, point cloud, mesh, textures, report
    "orthophoto.tif",
    "orthophoto.png",
    "orthophoto.mbtiles",
    "georeferenced_model.laz",
    "georeferenced_model.ply",
    "textured_model.zip",
    "report.pdf",
}


def _require_httpx():
    """Import httpx lazily so the sidecar runs without the ``ml`` extra.

    Returns:
        The imported ``httpx`` module.

    Raises:
        RuntimeError: If httpx is not installed.
    """
    try:
        import httpx  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover - exercised via status path
        raise RuntimeError(
            "The 'ml' extra is not installed (httpx is required). Install with: "
            "pip install geoint-server[ml]"
        ) from exc
    return httpx


def _backend_error_detail(exc: Exception) -> str:
    """Build an error message that's never just a bare, empty colon.

    `str()` of a timeout/connect error is often the empty string, which
    would otherwise render to the user as "Stitching backend error: " with
    nothing after it.
    """
    message = str(exc) or type(exc).__name__
    return f"Stitching backend error: {message}"


def _redact_url(url: str) -> str:
    """Strip embedded credentials from a URL before surfacing it to clients."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    if not (parsed.username or parsed.password):
        return url
    host = parsed.hostname or ""
    netloc = f"{host}:{parsed.port}" if parsed.port else host
    return urllib.parse.urlunsplit(parsed._replace(netloc=netloc))


def _is_healthy(base_url: str, timeout: float = 3.0) -> Optional[dict[str, Any]]:
    """Return NodeODM's /info payload if it answers, else None."""
    try:
        httpx = _require_httpx()
        resp = httpx.get(f"{base_url}/info", timeout=timeout)
        if resp.status_code != 200:
            return None
        return resp.json()
    except RuntimeError:
        return None
    except Exception as exc:  # noqa: BLE001 - a probe failure means "not healthy"
        logger.debug("Health check for %s failed: %s", _redact_url(base_url), exc)
        return None


def _resolve_base() -> str:
    """Resolve the configured backend URL, mapping absence to a 503."""
    if not _EXTERNAL_URL:
        raise HTTPException(
            status_code=503,
            detail=(
                "Stitching is not configured. Set GEOINT_STITCHING_URL to an "
                "already-running NodeODM instance."
            ),
        )
    return _EXTERNAL_URL.rstrip("/")


async def _forward_streaming(httpx: Any, method: str, url: str, **kwargs: Any) -> Response:
    """Issue the request and stream the response back instead of buffering the
    whole body (an `all.zip` result can be hundreds of MB) fully in memory
    before the first byte reaches the browser."""
    client = httpx.AsyncClient(timeout=httpx.Timeout(connect=5.0, read=_PROXY_TIMEOUT_SECS, write=60.0, pool=5.0))
    try:
        request = client.build_request(method, url, **kwargs)
        upstream = await client.send(request, stream=True)
    except httpx.HTTPError as exc:
        await client.aclose()
        raise HTTPException(status_code=502, detail=_backend_error_detail(exc))

    status_code = upstream.status_code
    media_type = upstream.headers.get("content-type")

    async def body() -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream.aiter_bytes():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(body(), status_code=status_code, media_type=media_type)


class TaskUuidRequest(BaseModel):
    uuid: str


