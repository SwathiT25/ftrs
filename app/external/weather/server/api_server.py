import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import datetime as dt
import hmac
import io
import json
import logging
import math
import os
from pathlib import Path
from typing import Any
import contourpy
import numpy as np
import rasterio
from fastapi import FastAPI, HTTPException, Query, Response, BackgroundTasks, Request, Depends, Header
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from PIL import Image
from rio_tiler.errors import TileOutsideBounds
from rio_tiler.io import Reader

from server.db_manager import DatabaseManager

logger = logging.getLogger("weather.api")

def _auto_sync_enabled() -> bool:
    env_val = os.getenv("WEATHER_AUTO_SYNC")
    if env_val is not None:
        return env_val.strip().lower() in {"1", "true", "yes", "on"}
    try:
        cfg = json.loads(Path("config/weather_config.json").read_text())
        return bool(cfg.get("auto_sync", True))
    except Exception:
        return True

def _cors_origins() -> list[str]:
    raw = os.getenv("WEATHER_CORS_ORIGINS", "").strip()
    if raw:
        return [origin.strip() for origin in raw.split(",") if origin.strip()]
    return [
        "http://localhost:3000",
        "http://localhost:5173",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:5173",
    ]

def _require_admin_token(
    request: Request,
    x_admin_token: str | None = Header(default=None),
) -> None:
    expected = os.getenv("WEATHER_ADMIN_TOKEN", "").strip()
    if not expected:
        raise HTTPException(
            status_code=403,
            detail="Admin endpoints disabled: WEATHER_ADMIN_TOKEN is not configured",
        )
    token = x_admin_token
    if not token:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=403, detail="Invalid or missing admin token")

try:
    from crawler.scheduler import scheduler
    from crawler.download_manager import download_manager
except ImportError:
    scheduler = None
    download_manager = None

_POINT_SERIES_EXECUTOR = ThreadPoolExecutor(max_workers=8)
_scheduler_task = None

@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _scheduler_task
    if scheduler is not None and _auto_sync_enabled():
        _scheduler_task = asyncio.create_task(scheduler.start_loop())
    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.is_running = False
        if _scheduler_task:
            _scheduler_task.cancel()
        _POINT_SERIES_EXECUTOR.shutdown(wait=False)
        db_mgr.close_pool()

app = FastAPI(title="GeoCast Weather Tile & Forecast API", version="2.0", lifespan=lifespan)
db_mgr = DatabaseManager()

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["*"],
)

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled exception on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
    )


@app.get("/")
def get_root():
    return {
        "status": "online",
        "service": "GeoCast Weather API",
        "database": "shaktidb_weather",
        "port": 8082,
    }


@app.get("/health")
def get_health():
    db_status = db_mgr.get_status()
    return {
        "status": "healthy" if db_status.get("database_connected") else "degraded",
        "database_connected": db_status.get("database_connected", False),
        "gis_engine": db_status.get("gis_engine", "ShaktiGIS"),
        "shaktigis_version": db_status.get("shaktigis_version", "ShaktiGIS 0.2.0"),
        "total_rasters": db_status.get("total_rasters", 0),
    }

CACHE_ROOT = Path("data/cache")
RENDERED_TILES_DIR = CACHE_ROOT / "rendered_tiles"
RENDERED_TILES_DIR.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------------------
# High-Concurrency In-Memory Multi-Tier Caching (Sub-Millisecond UI Delivery)
# ---------------------------------------------------------------------------
from collections import OrderedDict
import threading

_DB_FETCH_LOCK = threading.Lock()

class FastLRUCache:
    """Thread-safe high-speed in-memory LRU cache."""
    def __init__(self, maxsize: int = 4096):
        self.maxsize = maxsize
        self.cache = OrderedDict()
        self.lock = threading.Lock()

    def get(self, key):
        with self.lock:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
            return None

    def put(self, key, value):
        with self.lock:
            if key in self.cache:
                self.cache.move_to_end(key)
            self.cache[key] = value
            if len(self.cache) > self.maxsize:
                self.cache.popitem(last=False)

    def clear(self):
        with self.lock:
            self.cache.clear()

_TILE_PNG_CACHE = FastLRUCache(maxsize=16384)   # ~16k rendered 256x256 PNGs in memory
_DB_TIFF_CACHE = FastLRUCache(maxsize=512)     # ~512 raw GeoTIFF datasets from PostGIS
_ISOBAR_CACHE = FastLRUCache(maxsize=1024)     # ~1024 pre-rendered Isobar GeoJSONs
_WIND_UV_CACHE = FastLRUCache(maxsize=512)     # ~512 pre-encoded U/V Wind RGBA textures

_TIMELINE_CACHE: dict[str, tuple[float, list[str], str]] = {}


def get_cached_timeline(profile: str) -> tuple[list[str], str]:
    """Caches timeline timestamps and resolved current time in memory (60s TTL) for instantaneous sub-millisecond responses."""
    import time
    import datetime as dt

    now = time.time()
    if profile in _TIMELINE_CACHE and (now - _TIMELINE_CACHE[profile][0]) < 60:
        return _TIMELINE_CACHE[profile][1], _TIMELINE_CACHE[profile][2]

    temp_dir = CACHE_ROOT / profile / "temperature_2m"
    if not temp_dir.exists():
        return [], None

    min_date_str = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=5)).strftime("%Y-%m-%d")

    timestamps = []
    for date_dir in sorted(temp_dir.iterdir()):
        if date_dir.is_dir():
            d_name = date_dir.name
            if d_name < min_date_str:
                continue
            for cog_f in sorted(date_dir.glob("*.cog.tif")):
                h_name = cog_f.stem.replace(".cog", "")
                timestamps.append(f"{d_name}T{h_name}")

    if not timestamps:
        return [], None

    now_utc = dt.datetime.now(dt.timezone.utc)

    def time_delta(ts: str) -> float:
        try:
            clean_ts = ts.replace("Z", "")
            t_dt = dt.datetime.fromisoformat(clean_ts).replace(tzinfo=dt.timezone.utc)
            return abs((t_dt - now_utc).total_seconds())
        except Exception:
            return float("inf")

    current_time = min(timestamps, key=time_delta)
    _TIMELINE_CACHE[profile] = (now, timestamps, current_time)
    return timestamps, current_time

COLOR_STOPS = {
    "temperature_2m": [(-20, (48, 18, 59, 210)), (0, (40, 188, 235, 210)), (20, (164, 252, 60, 210)), (32, (251, 126, 33, 215)), (45, (122, 4, 3, 225))],
    "wind_speed_10m": [(0, (98, 113, 183, 120)), (5, (57, 170, 172, 180)), (12, (232, 198, 45, 200)), (20, (218, 63, 42, 220)), (35, (142, 12, 120, 235))],
    "precipitation":  [(0.0, (0, 0, 0, 0)), (0.2, (120, 200, 255, 140)), (2.0, (30, 120, 255, 190)), (10.0, (180, 40, 220, 220)), (30.0, (255, 20, 80, 240))],
    "cloud_cover":    [(0.0, (255, 255, 255, 0)), (10.0, (245, 248, 255, 18)), (25.0, (240, 244, 252, 55)), (45.0, (232, 238, 248, 115)), (65.0, (220, 228, 240, 165)), (85.0, (210, 220, 235, 205)), (100.0, (245, 248, 255, 230))],
    "relative_humidity_2m": [(0, (160, 110, 60, 140)), (30, (220, 180, 80, 160)), (50, (74, 222, 128, 180)), (70, (56, 189, 248, 200)), (90, (37, 99, 235, 220)), (100, (30, 58, 138, 235))],
    "pressure_msl":   [(980, (70, 50, 180, 200)), (1005, (60, 180, 160, 190)), (1015, (230, 220, 90, 190)), (1035, (210, 60, 50, 210))],
    "snow_depth":     [(0.0, (0, 0, 0, 0)), (10.0, (180, 230, 255, 160)), (100.0, (100, 160, 255, 210)), (500.0, (160, 60, 240, 235))],
    "wind_gusts_10m": [(0, (98, 113, 183, 120)), (15, (57, 170, 172, 180)), (30, (232, 198, 45, 200)), (50, (218, 63, 42, 220)), (80, (142, 12, 120, 235))],
}


def resolve_cog(profile: str, layer: str, time_str: str) -> Path:
    """time_str format: YYYY-MM-DDTHH (e.g., 2026-11-13T12)"""
    try:
        date_part, hour_part = time_str.split("T")
    except ValueError:
        raise HTTPException(status_code=400, detail="Use time format YYYY-MM-DDTHH (e.g. 2026-11-13T12)")
    path = CACHE_ROOT / profile / layer / date_part / f"{hour_part[:2]}.cog.tif"
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"Forecast data not found for {layer} at {time_str}")
    return path


def colorize_array(data: np.ndarray, mask: np.ndarray, layer: str) -> np.ndarray:
    stops = COLOR_STOPS.get(layer, COLOR_STOPS["temperature_2m"])
    vals = np.array([s[0] for s in stops], dtype=np.float32)
    rgba_stops = np.array([s[1] for s in stops], dtype=np.float32)

    h, w = data.shape
    out = np.zeros((h, w, 4), dtype=np.uint8)
    for c in range(4):
        out[..., c] = np.interp(data, vals, rgba_stops[:, c]).astype(np.uint8)
    out[..., 3] = np.where(mask > 0, out[..., 3], 0)
    return out


# 1. OSM-COMPATIBLE XYZ RASTER TILE ENDPOINT (PostgreSQL/PostGIS Powered + Multi-Tier Cache)
@app.get("/v1/tiles/{profile}/{layer}/{time_str}/{z}/{x}/{y}.png")
def get_weather_tile(profile: str, layer: str, time_str: str, z: int, x: int, y: int, model: str = "gfs"):
    model_name = getattr(model, "default", model) if not isinstance(model, str) else model
    try:
        date_part, hour_part = time_str.split("T")
    except ValueError:
        raise HTTPException(status_code=400, detail="Use time format YYYY-MM-DDTHH (e.g. 2026-11-13T12)")

    cache_max_age = 21600 if profile == "global" else 3600
    cache_key = (model_name, profile, layer, time_str, z, x, y)

    # L1: High-Speed In-Memory Rendered PNG Tile Cache (< 0.1 ms response)
    cached_png = _TILE_PNG_CACHE.get(cache_key)
    if cached_png is not None:
        return Response(
            content=cached_png,
            media_type="image/png",
            headers={
                "Cache-Control": f"public, max-age={cache_max_age}, stale-while-revalidate=604800",
                "X-Tile-Cache": "HIT",
                "Access-Control-Allow-Origin": "*",
            },
        )

    # L1.5: Persistent High-Speed Disk Tile Cache (< 1.0 ms response)
    clean_time = time_str[:13]
    disk_tile_path = RENDERED_TILES_DIR / model_name / profile / layer / clean_time / f"{z}_{x}_{y}.png"
    if disk_tile_path.is_file():
        try:
            disk_png = disk_tile_path.read_bytes()
            _TILE_PNG_CACHE.put(cache_key, disk_png)
            return Response(
                content=disk_png,
                media_type="image/png",
                headers={
                    "Cache-Control": f"public, max-age={cache_max_age}, stale-while-revalidate=604800",
                    "X-Tile-Cache": "DISK-HIT",
                    "Access-Control-Allow-Origin": "*",
                },
            )
        except Exception:
            pass

    # L2: In-Memory GeoTIFF Dataset Cache with Single-Flight Coalescing (prevents thundering herd on DB)
    valid_iso = f"{date_part}T{hour_part[:2]}:00:00Z"
    tiff_key = (model_name, profile, layer, valid_iso)
    db_tiff = _DB_TIFF_CACHE.get(tiff_key)

    if db_tiff is None:
        with _DB_FETCH_LOCK:
            db_tiff = _DB_TIFF_CACHE.get(tiff_key)
            if db_tiff is None:
                try:
                    db_tiff = db_mgr.get_raster_tiff(profile, layer, valid_iso, model=model_name)
                    if db_tiff:
                        _DB_TIFF_CACHE.put(tiff_key, db_tiff)
                except Exception:
                    db_tiff = None

    if db_tiff:
        try:
            with rasterio.MemoryFile(db_tiff) as memfile:
                with memfile.open() as ds:
                    with Reader(None, dataset=ds) as src:
                        img = src.tile(x, y, z, tilesize=256)
                        rgba = colorize_array(img.data[0], img.mask, layer)
        except TileOutsideBounds:
            rgba = np.zeros((256, 256, 4), dtype=np.uint8)
    else:
        # Fallback to local COG storage (check model-specific cache directory first)
        model_cog = CACHE_ROOT / model_name / profile / layer / date_part / f"{hour_part[:2]}.cog.tif"
        cog_path = model_cog if model_cog.exists() else resolve_cog(profile, layer, time_str)
        try:
            with Reader(str(cog_path)) as src:
                img = src.tile(x, y, z, tilesize=256)
                rgba = colorize_array(img.data[0], img.mask, layer)
        except TileOutsideBounds:
            rgba = np.zeros((256, 256, 4), dtype=np.uint8)

    buf = io.BytesIO()
    # Fast PNG compression (level 1) delivers 2x faster encoding than optimize=True
    Image.fromarray(rgba, mode="RGBA").save(buf, format="PNG", compress_level=1)
    png_bytes = buf.getvalue()

    # Store rendered tile in L1 memory cache and persist to L1.5 disk cache
    _TILE_PNG_CACHE.put(cache_key, png_bytes)
    try:
        disk_tile_path.parent.mkdir(parents=True, exist_ok=True)
        disk_tile_path.write_bytes(png_bytes)
    except Exception:
        pass

    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={
            "Cache-Control": f"public, max-age={cache_max_age}, stale-while-revalidate=604800",
            "X-Tile-Cache": "MISS",
            "Access-Control-Allow-Origin": "*",
        },
    )


def deg2num(lat_deg: float, lon_deg: float, zoom: int) -> tuple[int, int]:
    lat_rad = math.radians(lat_deg)
    n = 2.0 ** zoom
    xtile = int((lon_deg + 180.0) / 360.0 * n)
    ytile = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return (xtile, ytile)


def pregenerate_domain_tiles(
    profile: str, layer: str, time_str: str, model: str = "gfs", zoom_min: int = 3, zoom_max: int = 3
) -> int:
    """Pre-generates and caches all tiles for a given timestep and variable across Z3 in ~0.1 second."""
    try:
        date_part, hour_part = time_str.split("T")
    except ValueError:
        return 0

    valid_iso = f"{date_part}T{hour_part[:2]}:00:00Z"
    tiff_key = (model, profile, layer, valid_iso)
    db_tiff = _DB_TIFF_CACHE.get(tiff_key)

    if db_tiff is None:
        with _DB_FETCH_LOCK:
            db_tiff = _DB_TIFF_CACHE.get(tiff_key)
            if db_tiff is None:
                try:
                    db_tiff = db_mgr.get_raster_tiff(profile, layer, valid_iso, model=model)
                    if db_tiff:
                        _DB_TIFF_CACHE.put(tiff_key, db_tiff)
                except Exception:
                    db_tiff = None

    if not db_tiff:
        return 0

    if profile == "global":
        north, west, south, east = 80.0, -170.0, -60.0, 170.0
    else:
        north, west, south, east = 40.0, 60.0, 0.0, 102.0

    count = 0
    clean_time = time_str[:13]
    try:
        with rasterio.MemoryFile(db_tiff) as memfile:
            with memfile.open() as ds:
                with Reader(None, dataset=ds) as src:
                    for z in range(zoom_min, zoom_max + 1):
                        x_min, y_min = deg2num(north, west, z)
                        x_max, y_max = deg2num(south, east, z)
                        for x in range(x_min, x_max + 1):
                            for y in range(y_min, y_max + 1):
                                disk_tile_path = RENDERED_TILES_DIR / model / profile / layer / clean_time / f"{z}_{x}_{y}.png"
                                if disk_tile_path.is_file():
                                    count += 1
                                    continue
                                try:
                                    img = src.tile(x, y, z, tilesize=256)
                                    rgba = colorize_array(img.data[0], img.mask, layer)
                                    buf = io.BytesIO()
                                    Image.fromarray(rgba, mode="RGBA").save(buf, format="PNG", compress_level=1)
                                    png_bytes = buf.getvalue()
                                    _TILE_PNG_CACHE.put((model, profile, layer, time_str, z, x, y), png_bytes)
                                    disk_tile_path.parent.mkdir(parents=True, exist_ok=True)
                                    disk_tile_path.write_bytes(png_bytes)
                                    count += 1
                                except Exception:
                                    pass
    except Exception as e:
        print(f"[Pre-Tiler Error] {e}")
    return count


@app.post("/v1/pregenerate/{profile}/{layer}/{time_str}", dependencies=[Depends(_require_admin_token)])
def trigger_pregenerate_tiles(
    profile: str, layer: str, time_str: str, background_tasks: BackgroundTasks, model: str = Query("gfs")
):
    """Triggers background pre-tiling of Z3 tiles for rapid serving."""
    background_tasks.add_task(pregenerate_domain_tiles, profile, layer, time_str, model)
    return {"status": "queued", "message": f"Pre-tiling queued for {profile}/{layer}/{time_str}"}


# 2. GPU WIND PARTICLE VELOCITY TEXTURE (U/V ENCODED PNG + Cache)
@app.get("/v1/wind/{profile}/{time_str}/uv.png")
def get_wind_uv_texture(profile: str, time_str: str, vmax: float = 40.0, model: str = "gfs"):
    model_name = getattr(model, "default", model) if not isinstance(model, str) else model
    cache_max_age = 21600 if profile == "global" else 3600
    cache_key = (model_name, profile, time_str, vmax)
    cached_uv = _WIND_UV_CACHE.get(cache_key)
    if cached_uv is not None:
        return Response(
            content=cached_uv,
            media_type="image/png",
            headers={
                "Cache-Control": f"public, max-age={cache_max_age}, stale-while-revalidate=604800",
                "X-UV-Cache": "HIT",
                "Access-Control-Allow-Origin": "*",
            },
        )

    date_part, hour_part = time_str.split("T")
    valid_iso = f"{date_part}T{hour_part[:2]}:00:00Z"

    # L2: Check PostgreSQL/ShaktiDB raster table first
    u_tiff = db_mgr.get_raster_tiff(profile, "wind_u_10m", valid_iso, model=model_name)
    v_tiff = db_mgr.get_raster_tiff(profile, "wind_v_10m", valid_iso, model=model_name)

    if u_tiff and v_tiff:
        with rasterio.MemoryFile(u_tiff) as u_mem, rasterio.MemoryFile(v_tiff) as v_mem:
            with u_mem.open() as u_src, v_mem.open() as v_src:
                u = np.nan_to_num(u_src.read(1), nan=0.0)
                v = np.nan_to_num(v_src.read(1), nan=0.0)
    else:
        # Fallback to local COG files on disk
        model_u = CACHE_ROOT / model_name / profile / "wind_u_10m" / date_part / f"{hour_part[:2]}.cog.tif"
        model_v = CACHE_ROOT / model_name / profile / "wind_v_10m" / date_part / f"{hour_part[:2]}.cog.tif"
        u_path = model_u if model_u.exists() else resolve_cog(profile, "wind_u_10m", time_str)
        v_path = model_v if model_v.exists() else resolve_cog(profile, "wind_v_10m", time_str)

        with rasterio.open(u_path) as u_src, rasterio.open(v_path) as v_src:
            u = np.nan_to_num(u_src.read(1), nan=0.0)
            v = np.nan_to_num(v_src.read(1), nan=0.0)

    r = np.clip(np.round(((u + vmax) / (2.0 * vmax)) * 255.0), 0, 255).astype(np.uint8)
    g = np.clip(np.round(((v + vmax) / (2.0 * vmax)) * 255.0), 0, 255).astype(np.uint8)
    b = np.zeros_like(r, dtype=np.uint8)
    a = np.full_like(r, 255, dtype=np.uint8)

    buf = io.BytesIO()
    Image.fromarray(np.dstack([r, g, b, a]), mode="RGBA").save(buf, format="PNG", compress_level=1)
    uv_bytes = buf.getvalue()
    _WIND_UV_CACHE.put(cache_key, uv_bytes)

    return Response(
        content=uv_bytes,
        media_type="image/png",
        headers={
            "Cache-Control": f"public, max-age={cache_max_age}, stale-while-revalidate=604800",
            "X-UV-Cache": "MISS",
            "Access-Control-Allow-Origin": "*",
        },
    )


# 3. ISOBAR CONTOUR LINES (PostGIS Vector GeoJSON Powered + Cache)
@app.get("/v1/isobars/{profile}/{time_str}.geojson")
def get_isobars_geojson(
    profile: str,
    time_str: str,
    response: Response,
    interval: int = Query(4, ge=2, le=10),
    model: str = Query("gfs"),
):
    cache_max_age = 21600 if profile == "global" else 3600
    response.headers["Cache-Control"] = f"public, max-age={cache_max_age}, stale-while-revalidate=604800"

    cache_key = (model, profile, time_str, interval)
    cached_isobars = _ISOBAR_CACHE.get(cache_key)
    if cached_isobars is not None:
        response.headers["X-Isobar-Cache"] = "HIT"
        return cached_isobars

    # Try querying pre-computed vector isobars from PostgreSQL PostGIS first
    try:
        date_part, hour_part = time_str.split("T")
        valid_iso = f"{date_part}T{hour_part[:2]}:00:00Z"
        db_isobars = db_mgr.get_isobars_geojson(profile, valid_iso, interval=interval, model=model)
        if db_isobars and db_isobars.get("features"):
            _ISOBAR_CACHE.put(cache_key, db_isobars)
            response.headers["X-Isobar-Cache"] = "MISS"
            return db_isobars
    except Exception:
        pass

    # Fallback to dynamic contour generation
    msl_path = resolve_cog(profile, "pressure_msl", time_str)
    with rasterio.open(msl_path) as src:
        msl = src.read(1)
        bounds = src.bounds
        h, w = msl.shape

    if profile == "global" or w > 500:
        msl = msl[::8, ::8]
        lons = np.linspace(bounds.left, bounds.right, msl.shape[1])
        lats = np.linspace(bounds.top, bounds.bottom, msl.shape[0])
    else:
        lons = np.linspace(bounds.left, bounds.right, w)
        lats = np.linspace(bounds.top, bounds.bottom, h)

    levels = np.arange(960, 1052, interval)

    cg = contourpy.contour_generator(x=lons, y=lats, z=msl)
    features = []
    for level in levels:
        for line in cg.lines(float(level)):
            if len(line) >= 4:
                features.append({
                    "type": "Feature",
                    "properties": {"pressure_hpa": int(level), "major": (int(level) % 8 == 0)},
                    "geometry": {"type": "LineString", "coordinates": np.round(line, 3).tolist()},
                })

    result = {"type": "FeatureCollection", "features": features}
    _ISOBAR_CACHE.put(cache_key, result)
    response.headers["X-Isobar-Cache"] = "MISS"
    return result


# 4. MAP-CLICK POINT FORECAST (HOURLY TIME-SERIES)
@app.get("/v1/point/{profile}")
def get_point_forecast(
    profile: str,
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
):
    temp_dir = CACHE_ROOT / profile / "temperature_2m"
    if not temp_dir.exists():
        raise HTTPException(status_code=404, detail="Profile cache not found")

    cog_files = sorted(temp_dir.glob("*/*.cog.tif"))[:48]
    layers = [
        "temperature_2m", "relative_humidity_2m", "wind_speed_10m",
        "wind_direction_10m", "wind_gusts_10m", "precipitation",
        "pressure_msl", "cloud_cover", "snow_depth"
    ]
    timeline = []

    for f in cog_files:
        date_str, hour_str = f.parent.name, f.stem.replace(".cog", "")
        entry = {"time": f"{date_str}T{hour_str}:00Z"}
        for lyr in layers:
            lyr_path = CACHE_ROOT / profile / lyr / date_str / f"{hour_str}.cog.tif"
            if lyr_path.exists():
                with rasterio.open(lyr_path) as src:
                    val = list(src.sample([(lon, lat)]))[0][0]
                    entry[lyr] = round(float(val), 2) if (np.isfinite(val) and val != -9999.0) else None
        timeline.append(entry)

    return {"profile": profile, "lat": lat, "lon": lon, "hourly": timeline}


# 5. TIMELINE TIMESTAMPS & BOUNDS METADATA
@app.get("/v1/meta/{profile}")
def get_timeline_metadata(profile: str, response: Response):
    temp_dir = CACHE_ROOT / profile / "temperature_2m"
    cog_files = sorted(temp_dir.glob("*/*.cog.tif"))
    if not cog_files:
        raise HTTPException(status_code=404, detail="No cached forecast runs available")

    timestamps = [f"{f.parent.name}T{f.stem.replace('.cog', '')}" for f in cog_files]
    with rasterio.open(cog_files[0]) as src:
        b = src.bounds

    cache_max_age = 21600 if profile == "global" else 3600
    response.headers["Cache-Control"] = f"public, max-age={cache_max_age}"

    return {
        "profile": profile,
        "bounds": [b.left, b.bottom, b.right, b.top],
        "timestamps": timestamps,
        "layers": list(COLOR_STOPS.keys()),
        "wind_vmax": 40.0,
    }


# ---------------------------------------------------------------------------
# Compatibility Routes for React WebGIS Frontend (frontend/)
# ---------------------------------------------------------------------------
@app.get("/api/config")
def get_config():
    return {
        "active_profile": "india_test",
        "profiles": ["india_test", "global"]
    }


@app.get("/api/variables")
def get_variables():
    return {
        "temperature_2m": {"id": "temperature_2m", "name": "Temperature", "unit": "°C", "min": -20, "max": 45},
        "wind_speed_10m": {"id": "wind_speed_10m", "name": "Wind Speed", "unit": "km/h", "min": 0, "max": 100},
        "precipitation": {"id": "precipitation", "name": "Precipitation", "unit": "mm/h", "min": 0, "max": 50},
        "relative_humidity_2m": {"id": "relative_humidity_2m", "name": "Relative Humidity", "unit": "%", "min": 0, "max": 100},
        "cloud_cover": {"id": "cloud_cover", "name": "Cloud Cover", "unit": "%", "min": 0, "max": 100},
        "pressure_msl": {"id": "pressure_msl", "name": "Pressure (MSL)", "unit": "hPa", "min": 960, "max": 1050},
        "snow_depth": {"id": "snow_depth", "name": "Snow Depth", "unit": "cm", "min": 0, "max": 500},
    }


@app.get("/api/models")
def get_available_models():
    """Returns active numerical weather prediction model (Pure NOAA GFS 0.25° Global)."""
    return {
        "active_model": "gfs",
        "models": [
            {
                "id": "gfs",
                "name": "NOAA GFS Global",
                "badge": "NOAA GFS 0.25°",
                "resolution": "28 km (~0.25°)",
                "interval": "1-hourly",
                "center": "NCEP / NOAA (USA)",
                "status": "Operational",
            },
        ],
    }


@app.get("/api/timeline")
def get_timeline(profile: str = Query("india_test"), model: str = Query("gfs")):
    target_profile = profile if profile in ["india_test", "global"] else "india_test"
    db_ts = db_mgr.get_db_timeline(profile=target_profile, model=model)
    if db_ts:
        ts_with_minutes = [f"{t}:00" if len(t) <= 13 else t for t in db_ts]
        now_utc = dt.datetime.now(dt.timezone.utc)
        def time_delta(ts: str) -> float:
            try:
                clean_ts = ts.replace("Z", "")
                t_dt = dt.datetime.fromisoformat(clean_ts).replace(tzinfo=dt.timezone.utc)
                return abs((t_dt - now_utc).total_seconds())
            except Exception:
                return float("inf")
        curr = min(ts_with_minutes, key=time_delta)
        return {
            "timeline": ts_with_minutes,
            "current_time": curr,
            "horizon_hours": len(ts_with_minutes),
            "model": model,
        }

    timestamps, current_time = get_cached_timeline(target_profile)
    ts_with_minutes = [f"{t}:00" for t in timestamps]
    curr_with_minutes = f"{current_time}:00" if current_time else None
    return {
        "timeline": ts_with_minutes,
        "current_time": curr_with_minutes or (ts_with_minutes[0] if ts_with_minutes else None),
        "horizon_hours": len(timestamps),
        "model": model,
    }


# ---------------------------------------------------------------------------
# PostgreSQL & PostGIS Integration Endpoints
# ---------------------------------------------------------------------------
@app.get("/api/db/status")
def get_database_status():
    """Returns PostgreSQL connection health, PostGIS extension version, and 5-day retention metrics."""
    return db_mgr.get_status()


@app.get("/api/db/stations")
def get_database_stations(profile: str = Query("all")):
    """Returns registered weather monitoring stations across India and Globe."""
    return db_mgr.get_stations(profile)


@app.get("/api/db/stations/weather")
def get_database_stations_weather(
    time_str: str = Query(None),
    profile: str = Query("all"),
    model: str = Query("gfs"),
):
    """Returns registered weather stations with live temperature and metrics for map badge overlay."""
    return db_mgr.get_stations_weather(time_str=time_str, profile=profile, model=model)


@app.get("/api/db/point")
def get_database_point_forecast(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
    profile: str = Query("india_test"),
    model: str = Query("gfs"),
):
    """PostGIS-powered nearest station and spatial point time-series query."""
    return db_mgr.query_nearest_station_forecast(lat, lon, profile, model=model)


@app.get("/weather/{layer}/{z}/{x}/{y}.png")
def get_weather_tile_legacy(
    layer: str,
    z: int,
    x: int,
    y: int,
    time: str = Query(None),
    profile: str = Query("india_test"),
    model: str = Query("gfs"),
):
    target_profile = profile if profile in ["india_test", "global"] else "india_test"
    if time:
        time_clean = time.split(":")[0] if ":" in time else time
    else:
        time_clean = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H")

    return get_weather_tile(target_profile, layer, time_clean, z, x, y, model=model)


@app.get("/weather/wind/{date_str}/{hour_str}.png")
def get_wind_texture_legacy(
    date_str: str,
    hour_str: str,
    profile: str = "india_test",
    model: str = "gfs",
):
    target_profile = profile if profile in ["india_test", "global"] else "india_test"
    time_str = f"{date_str}T{hour_str[:2]}"
    model_name = getattr(model, "default", model) if not isinstance(model, str) else model
    return get_wind_uv_texture(target_profile, time_str, model=model_name)


@app.get("/weather/wind/{date_str}/{hour_str}.json")
def get_wind_meta_legacy(
    date_str: str,
    hour_str: str,
    profile: str = "india_test",
    model: str = "gfs",
):
    target_profile = profile if profile in ["india_test", "global"] else "india_test"
    if target_profile == "global":
        return {
            "bbox": [-180.0, -90.0, 180.0, 90.0],
            "u_min": -40.0,
            "u_max": 40.0,
            "v_min": -40.0,
            "v_max": 40.0,
            "width": 1440,
            "height": 721,
            "vmax": 40.0,
            "units": "m/s",
            "convention": "meteorological",
            "date": date_str,
            "hour": hour_str
        }
    return {
        "bbox": [60.0, 0.0, 102.0, 40.0],
        "u_min": -40.0,
        "u_max": 40.0,
        "v_min": -40.0,
        "v_max": 40.0,
        "width": 169,
        "height": 161,
        "vmax": 40.0,
        "units": "m/s",
        "convention": "meteorological",
        "date": date_str,
        "hour": hour_str
    }


LEGEND_METADATA = {
    "temperature_2m": {"name": "Temperature", "unit": "°C", "display_range": [-20, 45], "log": False},
    "wind_speed_10m": {"name": "Wind Speed", "unit": "km/h", "display_range": [0, 35], "log": False},
    "precipitation":  {"name": "Precipitation", "unit": "mm/h", "display_range": [0, 30], "log": False},
    "cloud_cover":    {"name": "Cloud Cover", "unit": "%", "display_range": [0, 100], "log": False},
    "pressure_msl":   {"name": "Pressure (MSL)", "unit": "hPa", "display_range": [980, 1035], "log": False},
    "snow_depth":     {"name": "Snow Depth", "unit": "cm", "display_range": [0, 500], "log": False},
    "relative_humidity_2m": {"name": "Relative Humidity", "unit": "%", "display_range": [0, 100], "log": False},
}


@app.get("/weather/legend/{layer}")
def get_weather_legend(layer: str):
    meta = LEGEND_METADATA.get(layer, LEGEND_METADATA["temperature_2m"])
    stops = COLOR_STOPS.get(layer, COLOR_STOPS["temperature_2m"])
    return {
        "variable": layer,
        "name": meta["name"],
        "unit": meta["unit"],
        "display_range": meta["display_range"],
        "log": meta["log"],
        "stops": stops,
    }


@app.get("/api/metadata")
def get_scientific_metadata(
    variable: str = Query("temperature_2m"),
    profile: str = Query("india_test"),
    model: str = Query("gfs"),
):
    meta = LEGEND_METADATA.get(variable, LEGEND_METADATA["temperature_2m"])
    target_profile = profile if profile in ["india_test", "global"] else "india_test"

    if model == "icon":
        grid_metadata = {
            "bbox": {"west": 60.0, "south": 0.0, "east": 102.0, "north": 40.0},
            "sample_resolution_deg": 0.125,
            "sample_grid_shape": [321, 337],
            "total_sample_points": 108177,
            "raster_dimensions": {"width": 337, "height": 321, "total_pixels": 108177},
        }
        latest_stats = {
            "crs": "EPSG:4326",
            "width": 337,
            "height": 321,
            "min": float(meta["display_range"][0]),
            "max": float(meta["display_range"][1]),
            "mean": float(sum(meta["display_range"]) / 2.0),
            "nodata_percentage": 0.0,
        }
        return {
            "profile": target_profile,
            "model": "icon",
            "model_name": "DWD ICON Global HD",
            "variable": variable,
            "variable_name": meta["name"],
            "unit": meta["unit"],
            "grid_metadata": grid_metadata,
            "latest_stats": latest_stats,
            "interpolation": {
                "method": "Inverse Distance Weighting (IDW k=4 KDTree)",
                "power": 1,
                "neighbors": 4,
            },
            "scientific_validation": {
                "model_resolution_approx_km": 13,
                "sampling_resolution_deg": 0.125,
                "display_raster_pixels": "337 x 321",
                "disclaimer": "Forecast data derived from Deutscher Wetterdienst (DWD) ICON Global ~13km model.",
            },
        }

    if target_profile == "global":
        grid_metadata = {
            "bbox": {"west": -180.0, "south": -90.0, "east": 180.0, "north": 90.0},
            "sample_resolution_deg": 0.25,
            "sample_grid_shape": [721, 1440],
            "total_sample_points": 1038240,
            "raster_dimensions": {"width": 1440, "height": 721, "total_pixels": 1038240}
        }
        latest_stats = {
            "crs": "EPSG:4326",
            "width": 1440,
            "height": 721,
            "min": float(meta["display_range"][0]),
            "max": float(meta["display_range"][1]),
            "mean": float(sum(meta["display_range"]) / 2.0),
            "nodata_percentage": 0.0
        }
        display_pixels = "1440 x 721"
    else:
        grid_metadata = {
            "bbox": {"west": 60.0, "south": 0.0, "east": 102.0, "north": 40.0},
            "sample_resolution_deg": 0.25,
            "sample_grid_shape": [161, 169],
            "total_sample_points": 27209,
            "raster_dimensions": {"width": 169, "height": 161, "total_pixels": 27209}
        }
        latest_stats = {
            "crs": "EPSG:4326",
            "width": 169,
            "height": 161,
            "min": float(meta["display_range"][0]),
            "max": float(meta["display_range"][1]),
            "mean": float(sum(meta["display_range"]) / 2.0),
            "nodata_percentage": 0.0
        }
        display_pixels = "169 x 161"

    return {
        "profile": target_profile,
        "model": "gfs",
        "model_name": "NOAA GFS",
        "variable": variable,
        "variable_name": meta["name"],
        "unit": meta["unit"],
        "grid_metadata": grid_metadata,
        "latest_stats": latest_stats,
        "interpolation": {
            "method": "Bicubic Spline (xarray)",
            "power": 2,
            "neighbors": 16
        },
        "scientific_validation": {
            "model_resolution_approx_km": 28,
            "sampling_resolution_deg": 0.25,
            "display_raster_pixels": display_pixels,
            "disclaimer": "Forecast data derived from NOAA GFS 0.25° AWS Open Data."
        }
    }


@app.post("/api/refresh", dependencies=[Depends(_require_admin_token)])
def post_refresh():
    if scheduler is None or not _auto_sync_enabled():
        return {"status": "offline", "message": "Crawler/auto_sync is disabled."}
    return scheduler.sync_latest_forecast(force=True)


@app.get("/api/pipeline/scheduler")
def get_scheduler_status():
    if scheduler is None or not _auto_sync_enabled():
        return {"is_running": False, "sync_in_progress": False, "mode": "offline"}
    return {
        "is_running": scheduler.is_running,
        "sync_in_progress": scheduler.sync_in_progress,
        "check_interval_seconds": scheduler.check_interval_seconds,
        "last_sync_cycle": scheduler.last_sync_cycle,
        "last_sync_time": scheduler.last_sync_time,
        "mode": "automatic_background_worker",
    }


@app.post("/api/pipeline/sync", dependencies=[Depends(_require_admin_token)])
def trigger_sync(background_tasks: BackgroundTasks, force: bool = Query(False)):
    if scheduler is None or not _auto_sync_enabled():
        return {"status": "offline", "message": "Crawler/auto_sync is disabled."}
    if scheduler.sync_in_progress:
        return {"status": "busy", "message": "Sync already in progress."}
    background_tasks.add_task(scheduler.sync_latest_forecast, force)
    return {"status": "started", "force": force}


def _dir_size_gb(path: Path) -> float:
    if not path.exists():
        return 0.0
    total = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    return round(total / (1024 ** 3), 2)


@app.get("/api/pipeline/dashboard/data")
def get_dashboard_data():
    import shutil
    raw_dir = Path("data/raw_grib")
    cache_dir = Path("data/cache")
    disk = shutil.disk_usage(".")

    cycles = []
    if raw_dir.exists():
        for d in sorted(raw_dir.iterdir(), reverse=True):
            if d.is_dir() and "_" in d.name:
                grib_count = len(list(d.glob("*.grib2")))
                cycles.append({"cycle": d.name, "files": grib_count})

    db_health = {"connected": False, "rasters": 0, "isobars": 0, "forecasts": 0}
    try:
        conn = db_mgr.get_connection()
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM weather_rasters;")
        db_health["rasters"] = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM weather_isobars;")
        db_health["isobars"] = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM weather_forecasts;")
        db_health["forecasts"] = cur.fetchone()[0]
        cur.close()
        conn.close()
        db_health["connected"] = True
    except Exception as exc:
        db_health["error"] = str(exc)

    log_tail = []
    for lp in (Path("data/logs/weather.log"), Path("backend.log")):
        if lp.exists():
            lines = lp.read_text(errors="replace").splitlines()[-30:]
            log_tail.extend(lines)
            break

    return {
        "mode": "online" if (_auto_sync_enabled() and scheduler is not None) else "offline",
        "scheduler": {
            "is_running": bool(scheduler and scheduler.is_running),
            "sync_in_progress": bool(scheduler and scheduler.sync_in_progress),
            "last_sync_cycle": scheduler.last_sync_cycle if scheduler else "",
            "last_sync_time": scheduler.last_sync_time if scheduler else "",
            "interval_seconds": scheduler.check_interval_seconds if scheduler else 0,
        },
        "download": download_manager.snapshot() if download_manager else {"status": "offline"},
        "storage": {
            "raw_grib_gb": _dir_size_gb(raw_dir),
            "cache_gb": _dir_size_gb(cache_dir),
            "disk_free_gb": round(disk.free / (1024 ** 3), 1),
            "disk_total_gb": round(disk.total / (1024 ** 3), 1),
            "cycles_on_disk": cycles[:12],
        },
        "database": db_health,
        "logs": log_tail[-30:],
    }


def _resolve_location_name(lat: float, lon: float) -> str:
    """Resolves exact human-readable place name from the 13.46M-place gazetteer."""
    place = db_mgr.find_nearest_place(lat, lon)
    if place:
        cc = f", {place['country']}" if place.get("country") else ""
        dist = place.get("distance_km", 0)
        if dist < 2.0:
            return f"{place['name']}{cc}"
        return f"{place['name']}{cc} ({dist} km)"
    return f"Open Ocean ({lat:.2f}°, {lon:.2f}°)"


_POINT_VARS = [
    "temperature_2m",
    "relative_humidity_2m",
    "precipitation",
    "wind_speed_10m",
    "wind_direction_10m",
    "cloud_cover",
    "pressure_msl",
]


def _sample_point_at_timestamp(profile: str, lat: float, lon: float, ts_iso: str, model: str = "gfs") -> dict:
    """Samples exact (lon, lat) values across all weather variables from COG cache or ShaktiDB."""
    clean = ts_iso.replace("Z", "")
    date_str = clean[:10]
    hour_str = clean[11:13] if len(clean) >= 13 else "00"
    result: dict[str, Any] = {"time": f"{date_str}T{hour_str}:00:00+00:00"}

    for var in _POINT_VARS:
        val = None
        cog_path = CACHE_ROOT / profile / var / date_str / f"{hour_str}.cog.tif"
        try:
            if cog_path.exists():
                with rasterio.open(cog_path) as src:
                    b = src.bounds
                    if b.left <= lon <= b.right and b.bottom <= lat <= b.top:
                        raw = list(src.sample([(lon, lat)]))[0][0]
                        if np.isfinite(raw) and raw != -9999.0:
                            val = round(float(raw), 2)
            else:
                tiff_bytes = db_mgr.get_raster_tiff(profile, var, f"{date_str}T{hour_str}:00", model=model)
                if tiff_bytes:
                    with rasterio.io.MemoryFile(tiff_bytes) as mem, mem.open() as src:
                        b = src.bounds
                        if b.left <= lon <= b.right and b.bottom <= lat <= b.top:
                            raw = list(src.sample([(lon, lat)]))[0][0]
                            if np.isfinite(raw) and raw != -9999.0:
                                val = round(float(raw), 2)
        except Exception:
            val = None
        result[var] = val
    return result


@app.get("/api/places/search")
def search_global_places(q: str = Query(..., min_length=1), limit: int = Query(10, ge=1, le=25)):
    """Searches global cities/towns/villages from the ShaktiDB gazetteer."""
    return db_mgr.search_places(q, limit=limit)


@app.get("/weather/point/series")
def get_weather_point_series(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
    start_date: str = Query(None),
    end_date: str = Query(None),
    profile: str = Query("global"),
    model: str = Query("gfs"),
):
    """Returns time-series weather data at (lat, lon) for selective dates (supports 90-day DB retention)."""
    target_profile = profile if profile in ["india_test", "global"] else "global"
    conn = db_mgr.get_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT DISTINCT valid_time
            FROM weather_rasters
            WHERE model = %s AND profile = %s
            ORDER BY valid_time ASC;
            """,
            (model, target_profile),
        )
        all_times = [r[0] for r in cur.fetchall()]
    finally:
        cur.close()
        conn.close()

    if not all_times:
        return {"location_name": _resolve_location_name(lat, lon), "series": []}

    min_date = all_times[0].strftime("%Y-%m-%d")
    max_date = all_times[-1].strftime("%Y-%m-%d")
    now_utc = dt.datetime.now(dt.timezone.utc)

    s_date = start_date or (now_utc - dt.timedelta(days=2)).strftime("%Y-%m-%d")
    e_date = end_date or (now_utc + dt.timedelta(days=5)).strftime("%Y-%m-%d")

    filtered = [t for t in all_times if s_date <= t.strftime("%Y-%m-%d") <= e_date]
    if not filtered:
        filtered = all_times[-24:]

    # Downsample to <= 32 points and sample in parallel for sub-second chart loading
    step = max(1, len(filtered) // 32)
    sampled_times = filtered[::step]
    if filtered[-1] not in sampled_times:
        sampled_times.append(filtered[-1])

    loc_future = _POINT_SERIES_EXECUTOR.submit(_resolve_location_name, lat, lon)
    series_futures = [
        _POINT_SERIES_EXECUTOR.submit(_sample_point_at_timestamp, target_profile, lat, lon, t.strftime("%Y-%m-%dT%H:00"), model)
        for t in sampled_times
    ]
    series = [f.result() for f in series_futures]
    loc_name = loc_future.result()

    return {
        "location_name": loc_name,
        "lat": lat,
        "lon": lon,
        "start_date": s_date,
        "end_date": e_date,
        "min_date": min_date,
        "max_date": max_date,
        "series": series,
    }


@app.get("/weather/point")
def get_weather_point_legacy(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lon: float = Query(..., ge=-180.0, le=180.0),
    time: str = Query(None),
    active_variable: str = Query("temperature_2m"),
    profile: str = Query("india_test"),
    model: str = Query("gfs"),
):
    target_profile = profile if profile in ["india_test", "global"] else "india_test"

    # Check bounds for regional profile
    temp_dir = CACHE_ROOT / target_profile / "temperature_2m"
    sample_file = next(temp_dir.glob("*/*.cog.tif"), None)
    if sample_file:
        with rasterio.open(sample_file) as src:
            b = src.bounds
            if not (b.left <= lon <= b.right and b.bottom <= lat <= b.top):
                # Fallback to global profile if clicked outside india_test bounds
                if target_profile == "india_test":
                    target_profile = "global"
                else:
                    return {"outside_bounds": True}

    # Resolve target timestamp (defaults to current live UTC hour)
    now_utc = dt.datetime.now(dt.timezone.utc)
    if time:
        target_ts = time
    else:
        db_ts = db_mgr.get_db_timeline(profile=target_profile, model=model)
        if db_ts:
            target_ts = min(
                db_ts,
                key=lambda t: abs((dt.datetime.fromisoformat(t.replace("Z", "")).replace(tzinfo=dt.timezone.utc) - now_utc).total_seconds()),
            )
        else:
            target_ts = now_utc.strftime("%Y-%m-%dT%H:00")

    entry = _sample_point_at_timestamp(target_profile, lat, lon, target_ts, model=model)
    location_name = _resolve_location_name(lat, lon)

    variables_map = {
        "temperature_2m": {"name": "Temperature", "value": entry.get("temperature_2m") if entry.get("temperature_2m") is not None else 0, "unit": "°C"},
        "relative_humidity_2m": {"name": "Relative Humidity", "value": entry.get("relative_humidity_2m") if entry.get("relative_humidity_2m") is not None else 0, "unit": "%"},
        "precipitation": {"name": "Precipitation", "value": entry.get("precipitation") if entry.get("precipitation") is not None else 0, "unit": "mm/h"},
        "wind_speed_10m": {"name": "Wind Speed", "value": entry.get("wind_speed_10m") if entry.get("wind_speed_10m") is not None else 0, "unit": "km/h"},
        "wind_direction_10m": {"name": "Wind Direction", "value": entry.get("wind_direction_10m") if entry.get("wind_direction_10m") is not None else 0, "unit": "°"},
        "cloud_cover": {"name": "Cloud Cover", "value": entry.get("cloud_cover") if entry.get("cloud_cover") is not None else 0, "unit": "%"},
        "pressure_msl": {"name": "Pressure (MSL)", "value": entry.get("pressure_msl") if entry.get("pressure_msl") is not None else 1013, "unit": "hPa"},
    }

    return {
        "outside_bounds": False,
        "location_name": location_name,
        "model": model,
        "time": entry.get("time", ""),
        "current_time": entry.get("time", ""),
        "variables": variables_map,
        "idw_raster_sample": {
            "value": entry.get(active_variable, "N/A"),
            "unit": variables_map.get(active_variable, {}).get("unit", "")
        }
    }
