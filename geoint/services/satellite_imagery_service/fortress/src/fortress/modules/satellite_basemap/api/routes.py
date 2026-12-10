"""FastAPI routes proxying local Sentinel-2 TileServer-GL (:8088) under /fortress/satellite-basemap."""
from __future__ import annotations

import base64
import gzip
import json
import os
import re
import urllib.error
import urllib.request
from typing import Any

from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

router = APIRouter(prefix="/fortress/satellite-basemap", tags=["fortress-satellite-basemap"])

_TRANSPARENT_PNG_1X1: bytes = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
_SOURCE_RE = re.compile(r"^[a-z0-9_-]{1,64}$", re.IGNORECASE)
_EXT_RE = re.compile(r"^(webp|png|jpg|jpeg)$", re.IGNORECASE)


def upstream_url() -> str:
    return os.environ.get("FORTRESS_SATELLITE_TILES_URL", "").strip().rstrip("/")


def _native_max_zoom() -> int:
    """Highest zoom the Sentinel-2 archives really contain (they are built Z0-Z14)."""
    try:
        return max(0, min(22, int(os.environ.get("FORTRESS_SATELLITE_NATIVE_MAX_ZOOM", "14"))))
    except ValueError:
        return 14


def _view_max_zoom() -> int:
    """Zoom up to which the satellite picture stays visible: past the native zoom the last real tile is stretched (MapLibre over-zoom) instead of the map going blank."""
    try:
        return max(_native_max_zoom(), min(24, int(os.environ.get("FORTRESS_SATELLITE_VIEW_MAX_ZOOM", "20"))))
    except ValueError:
        return 20


def _allow_overzoom(style: dict[str, Any]) -> None:
    """The upstream style stops every layer at its last real zoom (14), so the map fell back to the white OSM base. Keep the layers drawing and tell the
    sources their real maximum so MapLibre re-uses the last tile instead of asking for ones that do not exist."""
    native, view = _native_max_zoom(), _view_max_zoom()
    for name, src in (style.get("sources") or {}).items():
        if isinstance(src, dict) and src.get("type") == "raster" and str(name).startswith("src_"):
            src.setdefault("maxzoom", native)
    for layer in style.get("layers") or []:
        if isinstance(layer, dict) and layer.get("type") == "raster" and str(layer.get("source", "")).startswith("src_"):
            layer["maxzoom"] = view


def _public_origin(request: Request) -> str:
    fwd_host = request.headers.get("x-forwarded-host")
    if fwd_host:
        proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
        return f"{proto}://{fwd_host}".rstrip("/")
    ref = request.headers.get("origin") or request.headers.get("referer")
    if ref:
        parsed = urlparse(ref)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    proto = request.url.scheme or "http"
    host = request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}".rstrip("/")


def _rewrite_upstream_path(url_val: str, origin: str) -> str:
    # Rewrite http(s)://host:8088/data/... or /styles/... -> {origin}/fortress/satellite-basemap/...
    for marker in ("/data/", "/styles/"):
        idx = url_val.find(marker)
        if idx >= 0:
            rewritten = f"{origin}/fortress/satellite-basemap{url_val[idx:]}"
            if "{z}" in rewritten and "?" not in rewritten:
                return f"{rewritten}?v=2"
            return rewritten
    return url_val


def _fetch_bytes(url: str, accept: str, timeout: float = 10.0) -> tuple[int, bytes, str]:
    req = urllib.request.Request(url, headers={"Accept": accept, "Accept-Encoding": "identity"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            raw = resp.read()
            if resp.headers.get("Content-Encoding", "").lower() == "gzip" or raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            return resp.status, raw, resp.headers.get("Content-Type", "application/octet-stream")
    except urllib.error.HTTPError as exc:
        return exc.code, b"", "application/octet-stream"
    except (urllib.error.URLError, TimeoutError, OSError):
        return 502, b"", "application/octet-stream"


def _osm_light_raster_tile_url() -> str:
    """OSM static light raster tiles used as the always-present base under satellite imagery."""
    base = _osm_tileserver_url()
    if base:
        return f"{base}/styles/basic-preview/{{z}}/{{x}}/{{y}}.png"
    return "https://tile.openstreetmap.org/{z}/{x}/{y}.png"


@router.get("/style.json")
async def satellite_style_json(request: Request) -> dict[str, Any]:
    """Serve rewritten MapLibre style.json pointing all TileJSON sources to /fortress/satellite-basemap/data/*."""
    base = upstream_url()
    if not base:
        return {
            "version": 8,
            "name": "Sentinel-2 satellite (unconfigured)",
            "sources": {},
            "layers": [{"id": "background", "type": "background", "paint": {"background-color": "#0b1220"}}],
        }
    status, raw, _ = await run_in_threadpool(_fetch_bytes, f"{base}/styles/satellite-preview/style.json", "application/json", 8.0)
    if status != 200 or not raw:
        raise HTTPException(status_code=502, detail="Upstream Sentinel-2 style.json unavailable")
    style = json.loads(raw.decode("utf-8"))
    origin = _public_origin(request)
    for src in (style.get("sources") or {}).values():
        if isinstance(src, dict) and isinstance(src.get("url"), str):
            src["url"] = _rewrite_upstream_path(src["url"], origin)
        if isinstance(src, dict) and isinstance(src.get("tiles"), list):
            src["tiles"] = [_rewrite_upstream_path(t, origin) for t in src["tiles"] if isinstance(t, str)]
    # OSM static light base underneath Sentinel so gaps/ocean show OSM, not black.
    sources = dict(style.get("sources") or {})
    sources["osm-light-base"] = {
        "type": "raster",
        "tiles": [_osm_light_raster_tile_url()],
        "tileSize": 256,
        "maxzoom": 19,
        "attribution": '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    }
    style["sources"] = sources
    _allow_overzoom(style)
    layers = list(style.get("layers") or [])
    # Keep any background first, then OSM base, then Sentinel layers.
    bg_layers = [l for l in layers if isinstance(l, dict) and l.get("type") == "background"]
    other_layers = [l for l in layers if not (isinstance(l, dict) and l.get("type") == "background")]
    if not bg_layers:
        bg_layers = [{"id": "satellite-bg", "type": "background", "paint": {"background-color": "#0b1220"}}]
    style["layers"] = [
        *bg_layers,
        {"id": "osm-light-base", "type": "raster", "source": "osm-light-base"},
        *other_layers,
    ]
    return style


@router.get("/data/{source_id}.json")
async def satellite_tilejson(source_id: str, request: Request) -> dict[str, Any]:
    """Proxy TileJSON metadata with tile template URLs rewritten to /fortress/satellite-basemap/data/*."""
    if not _SOURCE_RE.match(source_id):
        raise HTTPException(status_code=400, detail="Invalid source id")
    base = upstream_url()
    if not base:
        raise HTTPException(status_code=503, detail="FORTRESS_SATELLITE_TILES_URL is not configured")
    status, raw, _ = await run_in_threadpool(_fetch_bytes, f"{base}/data/{source_id}.json", "application/json", 8.0)
    if status != 200 or not raw:
        raise HTTPException(status_code=502, detail=f"Upstream TileJSON unavailable for {source_id}")
    tj = json.loads(raw.decode("utf-8"))
    origin = _public_origin(request)
    if isinstance(tj.get("tiles"), list):
        tj["tiles"] = [_rewrite_upstream_path(t, origin) for t in tj["tiles"] if isinstance(t, str)]
    return tj


_OSM_LABEL_TYPES = {"symbol"}
_OSM_LINE_KEEP = ("boundary", "admin", "road", "bridge", "tunnel", "aeroway")


def _osm_tileserver_url() -> str:
    return os.environ.get("GEOINT_OSM_TILESERVER_URL", "").strip().rstrip("/")


async def _fetch_osm_style() -> dict[str, Any] | None:
    base = _osm_tileserver_url()
    if not base:
        return None
    status, raw, _ = await run_in_threadpool(_fetch_bytes, f"{base}/styles/basic-preview/style.json", "application/json", 10.0)
    if status != 200 or not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


@router.get("/hybrid-style.json")
async def satellite_hybrid_style_json(request: Request) -> dict[str, Any]:
    """Sentinel-2 satellite base with OSM labels/lines on top (hybrid)."""
    base_style = await satellite_style_json(request)
    osm = await _fetch_osm_style()
    if not osm:
        return base_style
    sources = dict(base_style.get("sources") or {})
    for name, src in (osm.get("sources") or {}).items():
        if isinstance(src, dict):
            sources[f"osm_{name}"] = src
    layers = list(base_style.get("layers") or [])
    for layer in (osm.get("layers") or []):
        if not isinstance(layer, dict):
            continue
        ltype = layer.get("type")
        lid = str(layer.get("id") or "")
        if ltype == "background" or ltype == "fill" or ltype == "fill-extrusion" or ltype == "raster":
            continue
        if ltype not in _OSM_LABEL_TYPES and not (ltype == "line" and any(k in lid.lower() for k in _OSM_LINE_KEEP)):
            continue
        merged = dict(layer)
        merged["id"] = f"osm_{lid}"
        src = merged.get("source")
        if isinstance(src, str):
            merged["source"] = f"osm_{src}"
        layers.append(merged)
    out = dict(base_style)
    out["name"] = "Sentinel-2 satellite + OSM labels"
    if osm.get("glyphs"):
        out["glyphs"] = osm["glyphs"]
    if osm.get("sprite"):
        out["sprite"] = osm["sprite"]
    out["sources"] = sources
    out["layers"] = layers
    return out


@router.get("/data/{source_id}/{z}/{x}/{y}.{ext}")
async def satellite_tile(source_id: str, z: int, x: int, y: int, ext: str) -> Response:
    """Stream Sentinel-2 WebP/PNG tiles from upstream TileServer-GL with transparent fallback for ocean/empty tiles."""
    if not _SOURCE_RE.match(source_id) or not _EXT_RE.match(ext) or not (0 <= z <= 22):
        raise HTTPException(status_code=400, detail="Invalid tile parameters")
    base = upstream_url()
    if not base:
        return Response(content=_TRANSPARENT_PNG_1X1, media_type="image/png", headers={"X-Satellite-Tile": "UNCONFIGURED"})
    status, raw, ctype = await run_in_threadpool(
        _fetch_bytes,
        f"{base}/data/{source_id}/{z}/{x}/{y}.{ext}",
        "image/webp,image/png,*/*",
        10.0,
    )
    if status == 200 and raw:
        return Response(
            content=raw,
            media_type=ctype or f"image/{ext.lower()}",
            headers={"Cache-Control": "public, max-age=86400, stale-while-revalidate=604800", "X-Satellite-Tile": "HIT"},
        )
    return Response(
        content=_TRANSPARENT_PNG_1X1,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=3600", "X-Satellite-Tile": "EMPTY"},
    )


@router.get("/styles/{style_id}/{z}/{x}/{y}.{ext}")
async def satellite_style_tile(style_id: str, z: int, x: int, y: int, ext: str) -> Response:
    """Proxy TileServer-GL style raster tiles (e.g. satellite-preview) through Fortress."""
    if not _SOURCE_RE.match(style_id) or not _EXT_RE.match(ext) or not (0 <= z <= 22):
        raise HTTPException(status_code=400, detail="Invalid tile parameters")
    base = upstream_url()
    if not base:
        return Response(content=_TRANSPARENT_PNG_1X1, media_type="image/png", headers={"X-Satellite-Tile": "UNCONFIGURED"})
    status, raw, ctype = await run_in_threadpool(
        _fetch_bytes,
        f"{base}/styles/{style_id}/{z}/{x}/{y}.{ext}",
        "image/webp,image/png,image/jpeg,*/*",
        12.0,
    )
    if status == 200 and raw:
        return Response(
            content=raw,
            media_type=ctype or f"image/{ext.lower()}",
            headers={"Cache-Control": "public, max-age=86400, stale-while-revalidate=604800", "X-Satellite-Tile": "HIT"},
        )
    return Response(
        content=_TRANSPARENT_PNG_1X1,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=3600", "X-Satellite-Tile": "EMPTY"},
    )
