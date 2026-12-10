"""FastAPI routes for the native Fortress Weather overlay under /fortress/weather."""
from __future__ import annotations

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from ..application import service

router = APIRouter(prefix="/fortress/weather", tags=["fortress-weather"])

# Rendering a tile or the wind texture is CPU-heavy (raster clip, numpy, PNG encode). Run it on a small dedicated pool, never on the shared request threads:
# a few people scrolling the weather layers used to occupy hundreds of those threads and stall every other page (alerts, scan status, health).
# Extra requests wait in line (cheap asyncio waiting, no thread held). Set FORTRESS_WEATHER_RENDER_WORKERS to tune.
def _workers() -> int:
    try:
        return max(1, min(16, int(os.environ.get("FORTRESS_WEATHER_RENDER_WORKERS", "4"))))
    except ValueError:
        return 4


_POOL = ThreadPoolExecutor(max_workers=_workers(), thread_name_prefix="weather-render")
_GATE: "asyncio.Semaphore | None" = None


async def _render(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    global _GATE
    if _GATE is None:
        _GATE = asyncio.Semaphore(_workers())
    async with _GATE:
        return await asyncio.get_running_loop().run_in_executor(_POOL, lambda: fn(*args, **kwargs))


@router.get("/status")
def weather_status() -> dict[str, Any]:
    """Return weather overlay availability, DB config status, and current UTC hour."""
    return service.status_view()


@router.get("/variables")
def weather_variables() -> dict[str, Any]:
    """Return selectable weather overlay layers."""
    return service.variables_view()


@router.get("/legend/{layer}")
async def weather_legend(layer: str) -> dict[str, Any]:
    """Return color stops and units for a weather variable."""
    try:
        return await run_in_threadpool(service.legend_view, layer)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/timeline")
async def weather_timeline(model: str = Query("gfs", max_length=24)) -> dict[str, Any]:
    """Return available forecast/history hours for the global weather timeline."""
    return await run_in_threadpool(service.timeline_view, model)


@router.get("/point")
async def weather_point(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
    time: str = Query("current", max_length=32),
    model: str = Query("gfs", max_length=24),
) -> dict[str, Any]:
    """Return point weather readout for the selected lat/lon and forecast hour."""
    try:
        return await run_in_threadpool(service.point_view, lat, lon, time, model)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/point/series")
async def weather_point_series(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
    model: str = Query("gfs", max_length=24),
) -> dict[str, Any]:
    """Return multi-day forecast time series for a lat/lon point."""
    try:
        return await run_in_threadpool(service.point_series_view, lat, lon, model)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/isobars/{time_str}.geojson")
async def weather_isobars(
    time_str: str,
    model: str = Query("gfs", max_length=24),
) -> dict[str, Any]:
    """Return mean sea-level pressure isobar contours as GeoJSON."""
    return await run_in_threadpool(service.isobars_view, time_str, model)


@router.get("/wind/{date_str}/{hour_str}.json")
async def weather_wind_meta(
    date_str: str,
    hour_str: str,
    model: str = Query("gfs", max_length=24),
) -> dict[str, Any]:
    """Return global wind field grid metadata for particle animation."""
    return await run_in_threadpool(service.wind_meta_view, date_str, hour_str, model)


@router.get("/wind/{date_str}/{hour_str}.png")
async def weather_wind_png(
    date_str: str,
    hour_str: str,
    model: str = Query("gfs", max_length=24),
) -> Response:
    """Serve encoded R=u, G=v wind field PNG texture for MapLibre particle streamlines."""
    png_bytes, cache_state = await _render(service.wind_uv_png, date_str, hour_str, model)
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={
            "Cache-Control": "public, max-age=1800, stale-while-revalidate=3600",
            "X-Weather-Tile": cache_state,
        },
    )


@router.get("/tiles/{layer}/{z}/{x}/{y}.png")
async def weather_tile_png(
    layer: str,
    z: int,
    x: int,
    y: int,
    time: str = Query("current", max_length=32),
    profile: str = Query("global", max_length=24),
    model: str = Query("gfs", max_length=24),
) -> Response:
    """Serve EPSG:3857 RGBA weather overlay PNG tiles for the active forecast hour."""
    try:
        png_bytes, cache_state = await _render(
            service.tile_png,
            layer=layer,
            z=z,
            x=x,
            y=y,
            time_str=time,
            profile=profile,
            model=model,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={
            "Cache-Control": "public, max-age=1800, stale-while-revalidate=3600",
            "X-Weather-Tile": cache_state,
        },
    )
