"""Phase 2 FastAPI service: CMR catalogue, token memory, and dry-run Plan window."""

from __future__ import annotations

import asyncio
import csv
import json
import math
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

# --- load .env (EARTHDATA_TOKEN / credentials) into the environment; real env vars win ---------------------------
def _load_dotenv(*paths):
    for _p in paths:
        try:
            for _l in Path(_p).read_text().splitlines():
                _l = _l.strip()
                if _l and not _l.startswith("#") and "=" in _l:
                    _k, _v = _l.split("=", 1)
                    os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))
        except OSError:
            pass
_load_dotenv(Path(__file__).parents[2] / ".env")

# --- memory hygiene: must run before numpy / polars / rasterio are imported -------------------------------------
# On a many-core host every native library spawns one thread per core and glibc creates up to 8*cores malloc
# arenas, so freed memory is never returned to the OS and RSS looks like a leak. Keep both small.
for _var, _val in (("OMP_NUM_THREADS", "4"), ("OPENBLAS_NUM_THREADS", "4"), ("MKL_NUM_THREADS", "4"),
                   ("NUMEXPR_NUM_THREADS", "4"), ("POLARS_MAX_THREADS", "4"), ("GDAL_NUM_THREADS", "2"),
                   ("MALLOC_ARENA_MAX", "2")):
    os.environ.setdefault(_var, _val)
try:  # also applies when the env var was not set before the interpreter started
    import ctypes as _ctypes
    _LIBC = _ctypes.CDLL("libc.so.6")
    _LIBC.mallopt(-8, 2)  # M_ARENA_MAX
except (OSError, AttributeError):
    _LIBC = None

import pandas as pd

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from rasterio.features import bounds as geometry_bounds
from rasterio.features import rasterize
from rasterio.transform import from_origin

from .auth import RuntimeToken
from .catalog import write_products_verified
from .cmr import CMRSearchError, discover_products_cmr
from .config import load_config, satellite_names
from .downloader import DownloadCancelled, download_plan
from .logging_utils import configure_logging
from .planner import plan_download_cmr
from .storage import output_path, output_root
from .observation_quality import QUALITY_VERSION


PROJECT_ROOT = Path(os.environ.get("JPSS_PROJECT_ROOT", Path(__file__).parents[2]))
CONFIG_PATH = PROJECT_ROOT / "service/config/config.yaml"
# The web UI is a separate service (frontend/, nginx). The backend only keeps the few map assets its own analysis code reads.
ASSETS_DIR = PROJECT_ROOT / "service/assets"


def _log_path() -> Path:
    try:
        configured = load_config(CONFIG_PATH)
        target = output_root(configured) / "logs" / "jpss_ui.jsonl"
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8"):
            pass
        return target
    except (OSError, KeyError, TypeError, ValueError):
        fallback = PROJECT_ROOT / "data" / "logs" / "jpss_ui.jsonl"
        fallback.parent.mkdir(parents=True, exist_ok=True)
        return fallback


LOG_PATH = _log_path()
LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
LOGGER = configure_logging(LOG_PATH)
# ---- Fotress night-light store (downloader, database, naming convention): used only when JPSS_STORE=fotress is set for this service; with it off nothing below changes ----
try:
    from jpss_live import fotress_store as _fstore
    from jpss_live.fotress_store import bridge as _fbridge
except Exception:  # noqa: BLE001 - the package is optional
    _fstore = None
    _fbridge = None


def _fotress_on() -> bool:
    return bool(_fstore and _fstore.enabled())


app = FastAPI(title="NightLight JPSS Live", version="0.1.0")
# ---- Watching (Fotress night-light monitoring: watched places, outage / surge verdicts, reviewer feedback): additive routes under /api/v1/watch; needs the optional `duckdb` package ----
try:
    from jpss_live.fotress_store.watch_api import make_router as _make_watch_router
    app.include_router(_make_watch_router(PROJECT_ROOT / "outputs"))
except Exception as _exc:  # noqa: BLE001 - optional: the ui runs without it
    LOGGER.warning("watch routes not mounted: %s", _exc)
app.add_middleware(GZipMiddleware, minimum_size=1000)
_session_token: RuntimeToken | None = None


# --- bounded memory for heavy endpoints -----------------------------------------------------------------------
# Each heavy request (parquet / raster crunching) peaks at ~1-1.5 GB. The UI fires several at once and the
# threadpool allows 40, so peak memory used to scale with the number of simultaneous requests. Allow only a
# few at a time (default 1: a map request now peaks at 2-4 GB); extra requests wait (and get 503 if the queue is too long) instead of exhausting memory.
HEAVY_MAX_CONCURRENT = int(os.environ.get("JPSS_HEAVY_CONCURRENCY", "1"))
HEAVY_WAIT_S = float(os.environ.get("JPSS_HEAVY_WAIT_S", "120"))
_HEAVY_SLOTS = threading.BoundedSemaphore(HEAVY_MAX_CONCURRENT)


def heavy_slot():
    """FastAPI dependency: hold one of HEAVY_MAX_CONCURRENT slots for the life of the request, then give memory back."""
    if not _HEAVY_SLOTS.acquire(timeout=HEAVY_WAIT_S):
        raise HTTPException(status_code=503, detail="Server busy with other heavy requests; retry shortly",
                            headers={"Retry-After": "10"})
    try:
        yield
    finally:
        _HEAVY_SLOTS.release()
        if _LIBC is not None:
            try:
                _LIBC.malloc_trim(0)  # hand freed arena memory back to the OS
            except Exception:
                pass


def cache_for(seconds: int):
    """Dependency factory: let browsers reuse this GET response for `seconds` (reloads stop re-hitting the server)."""
    def _dep(response: Response) -> None:
        response.headers["Cache-Control"] = f"private, max-age={seconds}"
    return _dep


class BoundedCache:
    """Tiny thread-safe LRU keyed cache with a hard entry limit (used for deterministic, re-requested responses)."""

    def __init__(self, max_entries: int):
        from collections import OrderedDict
        self._d: "OrderedDict[Any, Any]" = OrderedDict()
        self._max = max_entries
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            if key in self._d:
                self._d.move_to_end(key)
                return self._d[key]
        return None

    def put(self, key, value) -> None:
        with self._lock:
            self._d[key] = value
            self._d.move_to_end(key)
            while len(self._d) > self._max:
                self._d.popitem(last=False)


def _prune_finished_jobs(jobs: dict, lock: threading.Lock, keep: int = 20) -> None:
    """Job registries were never trimmed; keep every running job but only the newest `keep` finished ones."""
    with lock:
        finished = [k for k, j in jobs.items() if j.snapshot()["status"] not in {"queued", "running"}]
        for k in finished[:-keep] if len(finished) > keep else []:
            jobs.pop(k, None)


class TokenRequest(BaseModel):
    token: str = Field(min_length=1)


class ThresholdUpdate(BaseModel):
    thresholds_log10: list[float]


class DownloadStartRequest(BaseModel):
    destination: str = ""
    nas_username: str = ""
    nas_password: str = ""
    nas_domain: str = ""
    include_supporting_products: bool = False


class PlanRequest(BaseModel):
    """Optional study-window overrides supplied by the dynamic download UI."""

    start_date: str | None = None
    end_date: str | None = None
    west: float | None = 24.1
    south: float | None = -26.7
    east: float | None = 208.6
    north: float | None = 79.2
    include_supporting_products: bool = False
    selected_dates: list[str] | None = None


class PatternRequest(BaseModel):
    thresholds_log10: list[float] | None = None


class PatternEngineRunRequest(BaseModel):
    thresholds_log10: list[float] | None = None
    h_log10: float | None = None
    f: float | None = None


def _json_safe(value: Any) -> Any:
    """Convert NumPy/Python NaN values to JSON-safe values for the UI."""
    if value is None:
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if hasattr(value, "item"):
        return _json_safe(value.item())
    return value


@lru_cache(maxsize=8)
def _read_quality_report(path: str, modified: int) -> dict[str, Any]:
    report = json.loads(Path(path).read_text())
    if report.get("quality_version") != QUALITY_VERSION or report.get("status") != "COMPLETE":
        raise HTTPException(status_code=503, detail="Corrected quality products are not ready; unfiltered radiance is never used as a fallback")
    return report


def _quality_root() -> Path:
    cfg = config()
    root = Path(cfg.get("quality_display_root") or output_root(cfg) / "data/quality_v2")
    report = root / "quality_report.json"
    if not report.is_file():
        raise HTTPException(status_code=503, detail="Quality-filtered DNB products are being rebuilt")
    _read_quality_report(str(report), report.stat().st_mtime_ns)
    return root


def _quality_report() -> dict[str, Any]:
    path = _quality_root() / "quality_report.json"
    return _read_quality_report(str(path), path.stat().st_mtime_ns)


def _read_analysis_paths(night_id: str) -> list[Path]:
    root = _quality_root()
    if night_id == "range":
        paths = [root / "data/tables/range_composite.parquet"]
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", night_id):
        paths = list((root / "data/tables/intensity").glob(f"night_id={night_id}/satellite=*/part-*.parquet"))
    else:
        raise HTTPException(status_code=400, detail="night_id must be range or YYYY-MM-DD")
    paths = [path for path in paths if path.is_file()]
    if not paths:
        raise HTTPException(status_code=404, detail="Intensity table is not available for this night")
    return paths


def _border_processed_root() -> Path:
    return _quality_root() / "data/processed"


@lru_cache(maxsize=1)
def _india_boundary_shapes() -> tuple[tuple[dict[str, Any], ...], tuple[float, float, float, float]]:
    boundary_path = ASSETS_DIR / "india_boundary_web.geojson"
    if not boundary_path.is_file():
        raise HTTPException(status_code=404, detail="India boundary asset is unavailable")
    document = json.loads(boundary_path.read_text(encoding="utf-8"))
    shapes = tuple(feature["geometry"] for feature in document.get("features", []) if feature.get("geometry"))
    if not shapes:
        raise HTTPException(status_code=404, detail="India boundary geometry is empty")
    bounds = [geometry_bounds(shape) for shape in shapes]
    return shapes, (min(item[0] for item in bounds), min(item[1] for item in bounds), max(item[2] for item in bounds), max(item[3] for item in bounds))


NEIGHBOR_COUNTRIES: dict[int, dict[str, str]] = {
    1: {"name": "Pakistan", "code": "PAK"},
    2: {"name": "China / Tibet", "code": "CHN"},
    3: {"name": "Afghanistan", "code": "AFG"},
    4: {"name": "Nepal", "code": "NPL"},
    5: {"name": "Bhutan", "code": "BTN"},
    6: {"name": "Myanmar", "code": "MMR"},
    7: {"name": "Bangladesh", "code": "BGD"},
}
NEIGHBOR_NAME_TO_ID: dict[str, int] = {
    "Pakistan": 1,
    "China": 2,
    "Tibet": 2,
    "China / Tibet": 2,
    "Afghanistan": 3,
    "Nepal": 4,
    "Bhutan": 5,
    "Myanmar": 6,
    "Bangladesh": 7,
}


@lru_cache(maxsize=1)
def _neighbor_boundary_shapes() -> tuple[tuple[tuple[dict[str, Any], int], ...], tuple[float, float, float, float]]:
    boundary_path = ASSETS_DIR / "neighboring_countries.geojson"
    if not boundary_path.is_file():
        raise HTTPException(status_code=404, detail="Neighboring countries boundary asset is unavailable")
    document = json.loads(boundary_path.read_text(encoding="utf-8"))
    shapes_with_ids = []
    bounds = []
    for feature in document.get("features", []):
        geom = feature.get("geometry")
        name = feature.get("properties", {}).get("name")
        if geom and name in NEIGHBOR_NAME_TO_ID:
            cid = NEIGHBOR_NAME_TO_ID[name]
            shapes_with_ids.append((geom, cid))
            bounds.append(geometry_bounds(geom))
    if not shapes_with_ids:
        raise HTTPException(status_code=404, detail="Neighboring countries boundary geometry is empty")
    return tuple(shapes_with_ids), (
        min(item[0] for item in bounds),
        min(item[1] for item in bounds),
        max(item[2] for item in bounds),
        max(item[3] for item in bounds),
    )


@lru_cache(maxsize=1)
def _india_map_mask() -> tuple[float, float, float, Any]:
    """Build a cached geographic mask so map cells outside India are excluded."""
    shapes, _ = _india_boundary_shapes()
    resolution = MAP_BOUNDARY_RESOLUTION_DEG
    west = MAP_STUDY_BOUNDS["west"]
    south = MAP_STUDY_BOUNDS["south"]
    east = MAP_STUDY_BOUNDS["east"]
    north = MAP_STUDY_BOUNDS["north"]
    width = int(math.ceil((east - west) / resolution))
    height = int(math.ceil((north - south) / resolution))
    transform = from_origin(west, north, resolution, resolution)
    mask = rasterize(
        shapes,
        out_shape=(height, width),
        transform=transform,
        fill=0,
        default_value=1,
        dtype="uint8",
    ).astype(bool)
    return west, north, resolution, mask


def _map_radiance_breaks() -> dict[str, float]:
    """Use the same absolute radiance classes across dates and map regions."""
    intensity = config().get("intensity_classes", {}) or {}
    return {
        "noise_min": float(intensity.get("noise_min_nW", 0.5)),
        "low_max": float(intensity.get("low_max_nW", 5.0)),
        "high_min": float(intensity.get("average_max_nW", 30.0)),
    }


def _classify_map_radiance(frame: Any, breaks: dict[str, float], already_filtered: bool = False) -> Any:
    import polars as pl

    if not already_filtered:                     # (a caller that has already dropped non-finite and below-noise cells skips this full copy of the table)
        frame = frame.filter(pl.col("rad_nW").is_finite() & (pl.col("rad_nW") >= breaks["noise_min"]))
    return frame.with_columns(
        pl.when(pl.col("rad_nW") < breaks["low_max"])
        .then(pl.lit("low"))
        .when(pl.col("rad_nW") >= breaks["high_min"])
        .then(pl.lit("high"))
        .otherwise(pl.lit("average"))
        .alias("brightness")
    )


def _balanced_map_sample(classified: Any, limit: int) -> Any:
    """Keep a deterministic, geographically balanced sample for Leaflet."""
    import polars as pl

    targets = {label: max(1, limit // 3) for label in ("low", "average", "high")}
    samples = []
    sample_bin_degrees = 0.5
    for label in ("low", "average", "high"):
        group = classified.filter(pl.col("brightness") == label)
        target = min(targets[label], group.height)
        if target == 0:
            continue
        if group.height > target:
            if label in {"average", "high"}:
                # Average and high radiance should follow visible light
                # structures. Keep their strongest pixels so yellow points
                # gather around bright cores and red points mark the hottest
                # cores instead of both classes appearing evenly scattered.
                samples.append(group.sort("rad_nW", descending=True).head(target))
                continue
            # Pick at most one deterministic representative from each
            # half-degree geographic bin before filling any remaining quota.
            binned = group.with_columns(
                (((pl.col("lon") - MAP_STUDY_BOUNDS["west"]) / sample_bin_degrees).floor().cast(pl.Int32)).alias("_map_lon_bin"),
                (((pl.col("lat") - MAP_STUDY_BOUNDS["south"]) / sample_bin_degrees).floor().cast(pl.Int32)).alias("_map_lat_bin"),
            )
            spatial = (
                binned.sort(
                    ["_map_lon_bin", "_map_lat_bin", "rad_nW", "cell_id"],
                    descending=[False, False, True, False],
                )
                .unique(subset=["_map_lon_bin", "_map_lat_bin"], maintain_order=True)
            )
            if spatial.height >= target:
                # Preserve geographic coverage for low/average classes, but
                # make the high class carry the strongest pixel from each
                # occupied bin so major hotspots are visibly red.
                selected = spatial.sort("rad_nW", descending=True).head(target) if label == "high" else spatial.head(target)
                group = selected.drop(["_map_lon_bin", "_map_lat_bin"])
            else:
                # Sparse source coverage does not fill every geographic bin;
                # use a deterministic stride only for the remaining quota.
                remaining = binned.join(spatial.select("cell_id"), on="cell_id", how="anti")
                need = target - spatial.height
                stride = max(1, math.ceil(remaining.height / need))
                fill = (
                    remaining.with_row_index("_map_index")
                    .filter((pl.col("_map_index") % stride) == 0)
                    .head(need)
                    .drop("_map_index")
                )
                if fill.height < need:
                    extra = (
                        remaining.join(fill.select("cell_id"), on="cell_id", how="anti")
                        .head(need - fill.height)
                    )
                    fill = pl.concat([fill, extra], how="vertical")
                group = pl.concat([spatial, fill], how="vertical").drop(["_map_lon_bin", "_map_lat_bin"])
        samples.append(group)
    if not samples:
        return classified.head(0)
    return pl.concat(samples, how="vertical").sort("cell_id").head(limit)


@lru_cache(maxsize=8)
def _outer_neighbor_border_mask(buffer_km: float, origin_lon: float, origin_lat: float, resolution_deg: float) -> tuple[int, int, np.ndarray]:
    """Rasterize an outer-border corridor strictly in neighboring countries (outside India)."""
    import numpy as np
    from scipy.ndimage import binary_dilation

    shapes_india, (west, south, east, north) = _india_boundary_shapes()
    shapes_neigh, _ = _neighbor_boundary_shapes()

    cell_m = 111320.0 * resolution_deg
    steps = max(1, int(math.ceil(float(buffer_km) * 1000.0 / cell_m)))
    margin = steps * 2

    min_col = max(0, int(math.floor((west - origin_lon) / resolution_deg)) - margin)
    max_col = int(math.ceil((east - origin_lon) / resolution_deg)) + margin
    min_row = max(0, int(math.floor((origin_lat - north) / resolution_deg)) - margin)
    max_row = int(math.ceil((origin_lat - south) / resolution_deg)) + margin
    height = max_row - min_row + 1
    width = max_col - min_col + 1
    transform = from_origin(origin_lon + min_col * resolution_deg, origin_lat - min_row * resolution_deg, resolution_deg, resolution_deg)

    inside_india = rasterize(shapes_india, out_shape=(height, width), transform=transform, fill=0, default_value=1, dtype="uint8").astype(bool)
    dilated = binary_dilation(inside_india, iterations=steps, border_value=0)
    outer_corridor = dilated & ~inside_india

    country_raster = rasterize(shapes_neigh, out_shape=(height, width), transform=transform, fill=0, dtype="uint8")
    outer_country_grid = np.where(outer_corridor, country_raster, 0).astype(np.uint8)
    return min_row, min_col, outer_country_grid


@lru_cache(maxsize=8)
def _india_border_mask(buffer_km: float, origin_lon: float, origin_lat: float, resolution_deg: float) -> tuple[int, int, np.ndarray]:
    """Rasterize an outer-border corridor at the native P5 grid (backward compatible)."""
    min_row, min_col, country_grid = _outer_neighbor_border_mask(buffer_km, origin_lon, origin_lat, resolution_deg)
    return min_row, min_col, country_grid > 0


def _border_night_path(night_id: str) -> Path:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", night_id):
        raise HTTPException(status_code=400, detail="night_id must be YYYY-MM-DD")
    root = _border_processed_root()
    for satellite in ("NOAA21", "NOAA20"):
        path = root / f"{satellite}_{night_id}.nc"
        if path.is_file():
            return path
    raise HTTPException(status_code=404, detail=f"Quality-filtered NOAA-20/21 night grid is not available for {night_id}")


def _read_csv_records(path: Path) -> list[dict[str, Any]]:
    import csv

    if not path.is_file():
        return []
    with path.open(newline="", encoding="utf-8") as handle:
        records = []
        for row in csv.DictReader(handle):
            records.append({key: _json_safe(value) for key, value in row.items()})
        return records


def _pattern_runs_root() -> Path:
    return PROJECT_ROOT / "data/patterns"


def _latest_pattern_run() -> Path | None:
    runs = [path for path in _pattern_runs_root().iterdir() if path.is_dir() and (path / "run_manifest.json").is_file()] if _pattern_runs_root().is_dir() else []
    return max(runs, key=lambda path: path.name) if runs else None


@dataclass
class DownloadJob:
    status: str = "queued"
    messages: list[str] = field(default_factory=list)
    stats: dict[str, int] | None = None
    error: str = ""
    cancel_requested: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add_message(self, message: str) -> None:
        with self.lock:
            self.messages = (self.messages + [message])[-500:]

    def cancelled(self) -> bool:
        with self.lock:
            return self.cancel_requested

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "status": self.status,
                "messages": list(self.messages),
                "stats": self.stats,
                "error": self.error,
            }


DOWNLOAD_JOBS: dict[str, DownloadJob] = {}
DOWNLOAD_JOBS_LOCK = threading.Lock()
ANALYSIS_JOBS: dict[str, DownloadJob] = {}
ANALYSIS_JOBS_LOCK = threading.Lock()

# The interactive map is intended to explain the India study area. The source
# swaths cover a much larger region, so sampling the full source extent makes
# the India view look sparse even when the analysis table contains coverage.
MAP_STUDY_BOUNDS = {
    "west": 65.7,
    "south": 4.9,
    "east": 99.9,
    "north": 38.8,
}
MAP_EXTENDED_BOUNDS = {
    "west": 60.0,
    "south": -12.0,
    "east": 105.0,
    "north": 42.0,
}
MAP_REGIONAL_BOUNDS = {
    "west": 60.0,
    "south": 4.9,
    "east": 105.0,
    "north": 42.0,
}
MAP_BOUNDARY_RESOLUTION_DEG = 0.01


@app.middleware("http")
async def request_logging(request, call_next):
    started = time.monotonic()
    try:
        response = await call_next(request)
        # default: never cache analysis/ui responses, unless the endpoint set its own policy (cache_for)
        if request.url.path.startswith(("/analysis/", "/ui/")) and "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        return response
    finally:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        # Do not log query strings or request bodies: they can contain credentials.
        LOGGER.info(
            "request method=%s path=%s status=%s elapsed_ms=%s",
            request.method,
            request.url.path,
            getattr(locals().get("response"), "status_code", "error"),
            elapsed_ms,
        )


def config() -> dict[str, Any]:
    return load_config(CONFIG_PATH)


def _planning_config(request: PlanRequest) -> dict[str, Any]:
    """Build a per-plan config without overwriting the saved project config."""
    cfg = config()
    configured_dates = cfg.get("dates", {}) or {}
    selected_dates = sorted(set(request.selected_dates or []))
    if selected_dates:
        try:
            parsed_selected_dates = [date.fromisoformat(value) for value in selected_dates]
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="selected_dates must use YYYY-MM-DD format") from exc
        start_text = min(parsed_selected_dates).isoformat()
        end_text = max(parsed_selected_dates).isoformat()
    else:
        parsed_selected_dates = []
        start_text = request.start_date or str(configured_dates.get("start", ""))
        end_text = request.end_date or str(configured_dates.get("end", ""))
    try:
        start = date.fromisoformat(start_text)
        end = date.fromisoformat(end_text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Dates must use YYYY-MM-DD format") from exc
    if start > end:
        raise HTTPException(status_code=400, detail="Start date must not be after end date")

    configured_bbox = cfg.get("region_bbox", [24.1, -26.7, -151.4, 79.2])
    bbox_values = [request.west, request.south, request.east, request.north]
    if any(value is not None for value in bbox_values):
        if any(value is None for value in bbox_values):
            raise HTTPException(status_code=400, detail="West, south, east, and north are all required")
        bbox = [float(value) for value in bbox_values]
    else:
        bbox = [float(value) for value in configured_bbox]
    if len(bbox) != 4:
        raise HTTPException(status_code=400, detail="A four-value region bbox is required")
    west, south, east, north = bbox
    if east > 180:
        east = ((east + 180) % 360) - 180
        bbox[2] = east
    if not (-180 <= west <= 180 and -180 <= east <= 180 and -90 <= south < north <= 90):
        raise HTTPException(status_code=400, detail="Invalid region bounds")

    cfg["dates"] = {"start": start.isoformat(), "end": end.isoformat()}
    if parsed_selected_dates:
        cfg["selected_dates"] = [value.isoformat() for value in parsed_selected_dates]
    cfg["region_bbox"] = bbox
    switch_text = str((cfg.get("download", {}) or {}).get("noaa21_start_date", "2022-11-10"))
    try:
        noaa21_start = date.fromisoformat(switch_text)
    except ValueError as exc:
        raise HTTPException(status_code=500, detail="Configured NOAA-21 start date is invalid") from exc
    if end < noaa21_start:
        cfg["satellites"] = ["NOAA20"]
    elif start >= noaa21_start:
        cfg["satellites"] = ["NOAA21"]
    else:
        cfg["satellites"] = ["NOAA20", "NOAA21"]
    return cfg


def active_token() -> RuntimeToken | None:
    global _session_token
    if _session_token is not None:
        return _session_token
    return RuntimeToken.from_environment()


def _active_download() -> bool:
    with DOWNLOAD_JOBS_LOCK:
        return any(job.snapshot()["status"] in {"queued", "running"} for job in DOWNLOAD_JOBS.values())


def _run_download(job_id: str, request: DownloadStartRequest, token: RuntimeToken | None, rows: list[dict[str, Any]]) -> None:
    job = DOWNLOAD_JOBS[job_id]
    with job.lock:
        job.status = "running"
    try:
        cfg = config()
        download_cfg = cfg.get("download", {}) or {}
        destination = request.destination.strip() or str(download_cfg.get("destination", "")).strip()
        if not destination:
            destination = str(output_path(cfg, "data/raw"))
        job.add_message(f"FETCH NASA: starting {len(rows)} planned files")
        max_attempts = max(1, int(download_cfg.get("auto_resume_attempts", 5)))
        resume_backoff_s = max(0.0, float(download_cfg.get("auto_resume_backoff_s", 10)))
        aggregate = {
            "found": len(rows),
            "downloaded": 0,
            "skipped": 0,
            "failed": 0,
            "attempts": 0,
        }
        pass_stats: dict[str, int] = {"found": len(rows), "downloaded": 0, "skipped": 0, "failed": 0}
        for attempt in range(1, max_attempts + 1):
            if job.cancelled():
                raise DownloadCancelled("Download cancelled by user")
            if attempt > 1:
                job.add_message(
                    f"AUTO-RESUME: pass {attempt}/{max_attempts}; completed files will be skipped"
                )
                remaining = resume_backoff_s
                while remaining > 0:
                    if job.cancelled():
                        raise DownloadCancelled("Download cancelled by user")
                    time.sleep(min(1.0, remaining))
                    remaining -= 1.0
            pass_stats = download_plan(
                rows=rows,
                token=token.value if token is not None else "",
                destination=destination,
                manifest_path=output_path(cfg, "manifests/download_manifest.csv"),
                retries=int(download_cfg.get("retries", 5)),
                backoff_s=float(download_cfg.get("backoff_s", 5)),
                nas_username=request.nas_username,
                nas_password=request.nas_password,
                nas_domain=request.nas_domain,
                progress=job.add_message,
                cancelled=job.cancelled,
                stop_on_failure=True,
            )
            aggregate["downloaded"] += pass_stats["downloaded"]
            aggregate["skipped"] += pass_stats["skipped"]
            aggregate["failed"] = pass_stats["failed"]
            aggregate["attempts"] = attempt
            if pass_stats["failed"] == 0:
                break
            if attempt < max_attempts:
                job.add_message(
                    f"AUTO-RESUME: pass {attempt} stopped after a failure; retrying remaining files"
                )
        if aggregate["failed"]:
            job.add_message(
                f"DOWNLOAD STOPPED: {aggregate['failed']} file still failed after {aggregate['attempts']} passes; start again to resume"
            )
        with job.lock:
            job.stats = aggregate
            job.status = "completed" if aggregate["failed"] == 0 else "failed"
        LOGGER.info("download complete found=%s downloaded=%s skipped=%s failed=%s attempts=%s", aggregate["found"], aggregate["downloaded"], aggregate["skipped"], aggregate["failed"], aggregate["attempts"])
    except DownloadCancelled:
        job.add_message("Download cancelled by user")
        with job.lock:
            job.status = "cancelled"
    except Exception as exc:
        job.add_message(f"ERROR: {exc}")
        with job.lock:
            job.error = str(exc)
            job.status = "failed"
        LOGGER.warning("download failed: %s", str(exc))


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "token_configured": active_token() is not None,
        "catalogue": "NASA CMR provider LAADS",
        "token_check": "disabled; token is used only for download",
    }


@app.post("/auth/token")
def set_token(request: TokenRequest) -> dict[str, Any]:
    global _session_token
    _session_token = RuntimeToken(request.token)
    LOGGER.info("runtime Earthdata token stored in memory")
    return {
        "status": "token_ready",
        "masked": _session_token.masked,
        "message": "Token stored in server memory only; it will be used when downloading files.",
    }


@app.get("/catalog")
def catalog() -> dict[str, Any]:
    try:
        products = discover_products_cmr(satellite_names(config()))
    except CMRSearchError as exc:
        LOGGER.warning("CMR catalogue failed: %s", str(exc))
        raise HTTPException(status_code=503, detail=str(exc))
    write_products_verified(output_path(config(), "manifests/products_verified.json"), products)
    LOGGER.info("CMR catalogue verified satellites=%s", ",".join(satellite_names(config())))
    return products


@app.post("/plan")
def plan(request: PlanRequest | None = None) -> dict[str, Any]:
    try:
        plan_request = request or PlanRequest()
        cfg = _planning_config(plan_request)
        products = discover_products_cmr(cfg["satellites"], include_supporting=plan_request.include_supporting_products)
        write_products_verified(output_path(cfg, "manifests/products_verified.json"), products)
        result = plan_download_cmr(cfg, products)
        result["satellites"] = cfg["satellites"]
        result["include_supporting_products"] = plan_request.include_supporting_products
        output_path(cfg, "manifests/plan.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        LOGGER.info("CMR plan complete planned_files=%s", result["planned_files"])
        return result
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=f"config.yaml is missing the setting {exc}") from exc
    except CMRSearchError as exc:
        LOGGER.warning("CMR plan failed: %s", str(exc))
        raise HTTPException(status_code=503, detail=str(exc))


@app.post("/download/start")
def start_download(request: DownloadStartRequest) -> dict[str, str]:
    if _active_download():
        raise HTTPException(status_code=409, detail="A download is already running")
    plan_path = output_path(config(), "manifests/plan.json")
    if not plan_path.is_file():
        raise HTTPException(status_code=409, detail="Run Plan download before starting the download")
    try:
        plan_payload = json.loads(plan_path.read_text(encoding="utf-8"))
        rows = plan_payload.get("rows", [])
        if not isinstance(rows, list) or not rows:
            raise ValueError("The saved plan contains no files")
        token = active_token()
        needs_token = any(bool(row.get("requires_token", True)) for row in rows if isinstance(row, dict))
        if needs_token and token is None:
            raise HTTPException(status_code=401, detail="Save the Earthdata token before starting the download")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=409, detail=f"Cannot read the saved plan: {exc}") from exc
    job_id = secrets.token_urlsafe(10)
    job = DownloadJob()
    _prune_finished_jobs(DOWNLOAD_JOBS, DOWNLOAD_JOBS_LOCK)
    with DOWNLOAD_JOBS_LOCK:
        DOWNLOAD_JOBS[job_id] = job
    thread = threading.Thread(
        target=_run_download,
        args=(job_id, request, token, rows),
        name=f"jpss-download-{job_id}",
        daemon=True,
    )
    thread.start()
    LOGGER.info("download job started files=%s", len(rows))
    return {"job_id": job_id}


@app.get("/download/status/{job_id}")
def download_status(job_id: str) -> dict[str, Any]:
    with DOWNLOAD_JOBS_LOCK:
        job = DOWNLOAD_JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown download job")
    return job.snapshot()


@app.post("/download/cancel")
def cancel_download(payload: dict[str, Any]) -> dict[str, bool]:
    job_id = str(payload.get("job_id", ""))
    with DOWNLOAD_JOBS_LOCK:
        job = DOWNLOAD_JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown download job")
    with job.lock:
        job.cancel_requested = True
    job.add_message("Cancellation requested; the current file will finish first")
    return {"ok": True}


# -----------------------------------------------------------------------------
# Standalone NightLight Granule Download Pipeline Engine (nightlight_pipeline)
# -----------------------------------------------------------------------------
PIPELINE_DIR = PROJECT_ROOT / "download"

class DownloadPipelineRunner:
    def __init__(self):
        self.process: subprocess.Popen | None = None
        self.running: bool = False
        self.command: list[str] = []
        self.started_at: datetime | None = None
        self.finished_at: datetime | None = None
        self.exit_code: int | None = None
        self.logs: list[str] = []
        self.max_log_lines: int = 4000
        self.listeners: list[asyncio.Queue] = []
        self.progress: dict[str, Any] = {
            "status": "idle",
            "total_files": 0,
            "completed_files": 0,
            "pending_files": 0,
            "errors": 0,
            "current_file": "",
        }
        self._lock = threading.Lock()

    def start(self, cmd: list[str]):
        with self._lock:
            if self.running and self.process and self.process.poll() is None:
                raise RuntimeError("A download job is already in progress.")
            self.running = True
            self.command = cmd
            self.started_at = datetime.now()
            self.finished_at = None
            self.exit_code = None
            self.logs = [f"[{self.started_at.strftime('%Y-%m-%d %H:%M:%S')}] Launching: {' '.join(cmd)}\n"]
            self.progress = {
                "status": "running",
                "total_files": 0,
                "completed_files": 0,
                "pending_files": 0,
                "errors": 0,
                "current_file": "",
            }

            run_env = dict(os.environ)
            run_env["PYTHONUNBUFFERED"] = "1"
            if "-m" in cmd:                               # `python -m jpss_live...`: this project's src folder, as an absolute path (the working directory is download/)
                run_env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1]) + (os.pathsep + run_env["PYTHONPATH"] if run_env.get("PYTHONPATH") else "")
            self.process = subprocess.Popen(
                cmd,
                cwd=str(PIPELINE_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=run_env,
            )

        def _reader():
            try:
                for line in iter(self.process.stdout.readline, ""):
                    if not line:
                        break
                    with self._lock:
                        self.logs.append(line)
                        if len(self.logs) > self.max_log_lines:
                            self.logs.pop(0)

                        if "[download-progress]" in line:
                            try:
                                parts = line.split("[download-progress]")[1].strip().split()
                                pdict = {}
                                for p in parts:
                                    if "=" in p:
                                        k, v = p.split("=", 1)
                                        pdict[k] = v
                                if "status" in pdict:
                                    self.progress["status"] = pdict["status"]
                                if "total" in pdict:
                                    self.progress["total_files"] = int(pdict["total"])
                                if "completed" in pdict:
                                    self.progress["completed_files"] = int(pdict["completed"])
                                if "pending" in pdict:
                                    self.progress["pending_files"] = int(pdict["pending"])
                                if "errors" in pdict:
                                    self.progress["errors"] = int(pdict["errors"])
                                if "current" in pdict:
                                    self.progress["current_file"] = pdict["current"]
                            except Exception:
                                pass

                        listeners_copy = list(self.listeners)
                    for q in listeners_copy:
                        try:
                            q.put_nowait(line)
                        except Exception:
                            pass
            finally:
                self.process.stdout.close()
                code = self.process.wait()
                self._after_download(code)                 # with JPSS_STORE=fotress + JPSS_PROCESS_AFTER_DOWNLOAD=1: process, copy to the NAS convention folder, register (nothing otherwise)
                with self._lock:
                    self.exit_code = code
                    self.running = False
                    self.finished_at = datetime.now()
                    self.progress["status"] = "completed" if code == 0 else "failed"
                    end_msg = f"\n[Job completed with exit code {self.exit_code} at {self.finished_at.strftime('%Y-%m-%d %H:%M:%S')}]\n"
                    self.logs.append(end_msg)
                    listeners_copy = list(self.listeners)
                for q in listeners_copy:
                    try:
                        q.put_nowait(end_msg)
                    except Exception:
                        pass

        t = threading.Thread(target=_reader, daemon=True)
        t.start()

    def _say(self, line: str) -> None:
        with self._lock:
            self.logs.append(line + "\n")
            if len(self.logs) > self.max_log_lines:
                self.logs.pop(0)
            listeners_copy = list(self.listeners)
        for q in listeners_copy:
            try:
                q.put_nowait(line + "\n")
            except Exception:
                pass

    def _after_download(self, code: int) -> None:
        """The chain that follows a successful (not dry-run) Fotress download of this job: process the night(s), copy them to the NAS convention folder, register them. Never raises."""
        try:
            from jpss_live.fotress_store import chain as _fchain
            cmd = self.command or []
            if code != 0 or not _fchain.enabled() or "--dry-run" in cmd or not any("fotress_store.download_cli" in str(c) for c in cmd):
                return
            nights = _fchain.nights_from_cmd(cmd)
            with self._lock:
                self.progress["status"] = "processing"
            self._say(f"\n[Download finished: processing {', '.join(nights)}, then copying to the NAS convention folder and registering]")
            res = _fchain.run(nights, self._say, PROJECT_ROOT, sys.executable)
            self._say(f"[Chain finished: processed={res['processed']} copied={res['copied']} registered={res['registered'][-4:]} errors={res['errors']}]")
        except Exception as exc:  # noqa: BLE001
            self._say(f"[Chain after download failed: {type(exc).__name__}: {str(exc)[:160]}]")

    def stop(self) -> bool:
        with self._lock:
            if self.process and self.process.poll() is None:
                try:
                    self.process.terminate()
                    time.sleep(0.5)
                    if self.process.poll() is None:
                        self.process.kill()
                    self.running = False
                    self.finished_at = datetime.now()
                    self.progress["status"] = "stopped"
                    msg = f"\n[Job cancelled by user at {self.finished_at.strftime('%Y-%m-%d %H:%M:%S')}]\n"
                    self.logs.append(msg)
                    for q in list(self.listeners):
                        try:
                            q.put_nowait(msg)
                        except Exception:
                            pass
                    return True
                except Exception:
                    pass
        return False

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            if self.process and self.running:
                poll = self.process.poll()
                if poll is not None:
                    self.running = False
                    self.exit_code = poll
                    if not self.finished_at:
                        self.finished_at = datetime.now()
            duration = None
            if self.started_at:
                end = self.finished_at or datetime.now()
                duration = round((end - self.started_at).total_seconds(), 1)
            return {
                "running": self.running,
                "command": self.command,
                "started_at": self.started_at.isoformat() if self.started_at else None,
                "finished_at": self.finished_at.isoformat() if self.finished_at else None,
                "duration_seconds": duration,
                "exit_code": self.exit_code,
                "log_lines": len(self.logs),
                "progress": self.progress,
            }

download_pipeline_runner = DownloadPipelineRunner()


class DownloadRunRequest(BaseModel):
    mode: str = "live_download"  # 'live_download', 'all_data' or 'download' (screened & ranked)
    start_date: str | None = None
    end_date: str | None = None
    latest: bool = False
    dry_run: bool = False
    no_fire: bool = False
    products: list[str] | None = None
    satellites: list[str] | None = None
    west: float | None = None
    south: float | None = None
    east: float | None = None
    north: float | None = None
    polygon: Any = None


GEOJSON_COUNTRIES_PATH = PROJECT_ROOT / "data/geojson/world-administrative-boundaries.geojson"
INDIA_BOUNDARY_PATH = ASSETS_DIR / "india_boundary_web.geojson"


@app.get("/api/aoi/countries")
def get_aoi_countries():
    if not GEOJSON_COUNTRIES_PATH.exists():
        raise HTTPException(status_code=404, detail="Countries GeoJSON not found")
    with open(GEOJSON_COUNTRIES_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    countries = []
    for f in data.get("features", []):
        props = f.get("properties", {})
        name = props.get("name")
        if name:
            countries.append({
                "name": name,
                "iso3": props.get("iso3"),
                "continent": props.get("continent"),
                "region": props.get("region"),
                "status": props.get("status")
            })
    countries.sort(key=lambda x: x["name"])
    return countries


@app.get("/api/aoi/countries/geojson")
def get_aoi_countries_geojson(names: str | None = None):
    if not GEOJSON_COUNTRIES_PATH.exists():
        raise HTTPException(status_code=404, detail="Countries GeoJSON not found")
    with open(GEOJSON_COUNTRIES_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)

    india_features = []
    if INDIA_BOUNDARY_PATH.exists():
        with open(INDIA_BOUNDARY_PATH, "r", encoding="utf-8") as f:
            india_data = json.load(f)
            india_features = india_data.get("features", [])

    if not names:
        # All countries: replace erroneous India feature with correct baselayer India features
        other_features = [f for f in data.get("features", []) if f.get("properties", {}).get("name") != "India"]
        return {
            "type": "FeatureCollection",
            "features": other_features + india_features
        }

    target_names = set(n.strip() for n in names.split(",") if n.strip())
    filtered_features = [
        f for f in data.get("features", [])
        if f.get("properties", {}).get("name") in target_names and f.get("properties", {}).get("name") != "India"
    ]
    if "India" in target_names:
        filtered_features.extend(india_features)

    return {
        "type": "FeatureCollection",
        "features": filtered_features
    }


@app.get("/api/download/config")
def get_download_config():
    cfg = config()
    domain = cfg.get("domain", {})
    return {
        "default_bbox": {
            "west": float(domain.get("lon_min", 67.5)),
            "south": float(domain.get("lat_min", 5.5)),
            "east": float(domain.get("lon_max", 98.5)),
            "north": float(domain.get("lat_max", 38.0)),
        },
        "region_name": cfg.get("project", {}).get("region", "India (Mainland, Islands, EEZ)"),
    }


@app.post("/api/download/run")
def trigger_download_run(req: DownloadRunRequest):
    py_exec = sys.executable
    script_path = str(PIPELINE_DIR / "download.py")

    cmd = [py_exec, script_path]
    if _fotress_on():                                     # the Fotress downloader, with the same flags (jpss_live/fotress_store/download_cli.py)
        cmd = [py_exec, "-m", "jpss_live.fotress_store.download_cli"]

    # Use default BBOX from config if coordinates are not provided
    cfg = config()
    domain = cfg.get("domain", {})
    def_w = float(domain.get("lon_min", 67.5))
    def_s = float(domain.get("lat_min", 5.5))
    def_e = float(domain.get("lon_max", 98.5))
    def_n = float(domain.get("lat_max", 38.0))

    w = req.west if req.west is not None else def_w
    s = req.south if req.south is not None else def_s
    e = req.east if req.east is not None else def_e
    n = req.north if req.north is not None else def_n
    if e > 180:
        e = ((e + 180) % 360) - 180
    cmd.extend(["--aoi", str(w), str(s), str(e), str(n)])

    if req.polygon:
        cmd.extend(["--polygon", json.dumps(req.polygon)])

    if req.mode in ("all_data", "live_download"):
        cmd.append("--all-data")
        if req.latest:
            cmd.append("--latest")
        elif req.start_date:
            cmd.extend(["--start", req.start_date])
            if req.end_date:
                cmd.extend(["--end", req.end_date])
        if req.dry_run:
            cmd.append("--dry-run")
        if req.products:
            cmd.extend(["--products", ",".join(req.products)])
        if req.satellites:
            cmd.extend(["--satellites", ",".join(req.satellites)])
    else:  # 'download' / preprocessed screened mode
        if req.latest:
            cmd.append("--latest")
        elif req.start_date:
            cmd.extend(["--start", req.start_date])
            if req.end_date:
                cmd.extend(["--end", req.end_date])
        if req.dry_run:
            cmd.append("--dry-run")
        if req.no_fire:
            cmd.append("--no-fire")

    try:
        download_pipeline_runner.start(cmd)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))

    return {
        "status": "started",
        "command": cmd,
        "job": download_pipeline_runner.get_status(),
    }


@app.get("/api/download/status")
def get_download_job_status():
    return download_pipeline_runner.get_status()


@app.post("/api/download/stop")
def stop_download_job():
    stopped = download_pipeline_runner.stop()
    return {"stopped": stopped, "job": download_pipeline_runner.get_status()}


# -----------------------------------------------------------------------------
# Master End-to-End Processing Pipeline Engine (service/viirs_india/run_pipeline.py)
# -----------------------------------------------------------------------------
class MasterPipelineRunner:
    def __init__(self):
        self.process: subprocess.Popen | None = None
        self.running: bool = False
        self.command: list[str] = []
        self.started_at: datetime | None = None
        self.finished_at: datetime | None = None
        self.exit_code: int | None = None
        self.logs: list[str] = []
        self.max_log_lines: int = 5000
        self.listeners: list[asyncio.Queue] = []
        self.stage_number: int = 0
        self.current_stage: str = "IDLE"
        self.total_stages: int = 7
        self._lock = threading.Lock()

    def start(self, cmd: list[str], cwd: Path | None = None):
        with self._lock:
            if self.running and self.process and self.process.poll() is None:
                raise RuntimeError("A pipeline execution job is already in progress.")
            self.running = True
            self.command = cmd
            self.started_at = datetime.now()
            self.finished_at = None
            self.exit_code = None
            self.stage_number = 0
            self.current_stage = "STARTING"
            self.logs = [f"[{self.started_at.strftime('%Y-%m-%d %H:%M:%S')}] Launching: {' '.join(cmd)}\n"]

            run_env = dict(os.environ)
            run_env["PYTHONUNBUFFERED"] = "1"
            run_env["PYTHONPATH"] = "service"
            self.process = subprocess.Popen(
                cmd,
                cwd=str(cwd or PROJECT_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=run_env,
            )

        def _reader():
            try:
                for line in iter(self.process.stdout.readline, ""):
                    if not line:
                        break
                    with self._lock:
                        self.logs.append(line)
                        if len(self.logs) > self.max_log_lines:
                            self.logs.pop(0)
                        if "[PIPELINE_STAGE" in line:
                            try:
                                part = line.split("[PIPELINE_STAGE")[1]
                                stage_info, stage_name = part.split("]", 1)
                                curr_st, tot_st = stage_info.strip().split("/")
                                self.stage_number = int(curr_st)
                                self.total_stages = int(tot_st)
                                self.current_stage = stage_name.strip()
                            except Exception:
                                pass
                        elif "[PIPELINE_COMPLETE]" in line:
                            self.current_stage = "COMPLETED"
                            self.stage_number = self.total_stages
                        listeners_copy = list(self.listeners)
                    for q in listeners_copy:
                        try:
                            q.put_nowait(line)
                        except Exception:
                            pass
            finally:
                self.process.stdout.close()
                code = self.process.wait()
                self._after_download(code)                 # with JPSS_STORE=fotress + JPSS_PROCESS_AFTER_DOWNLOAD=1: process, copy to the NAS convention folder, register (nothing otherwise)
                with self._lock:
                    self.exit_code = code
                    self.running = False
                    self.finished_at = datetime.now()
                    if code == 0:
                        self.current_stage = "COMPLETED"
                        self.stage_number = self.total_stages
                    else:
                        self.current_stage = "FAILED"
                    end_msg = f"\n[Pipeline job finished with exit code {self.exit_code} at {self.finished_at.strftime('%Y-%m-%d %H:%M:%S')}]\n"
                    self.logs.append(end_msg)
                    listeners_copy = list(self.listeners)
                for q in listeners_copy:
                    try:
                        q.put_nowait(end_msg)
                    except Exception:
                        pass

        t = threading.Thread(target=_reader, daemon=True)
        t.start()

    def stop(self) -> bool:
        with self._lock:
            if self.process and self.process.poll() is None:
                try:
                    self.process.terminate()
                    time.sleep(0.5)
                    if self.process.poll() is None:
                        self.process.kill()
                    self.running = False
                    self.current_stage = "STOPPED"
                    self.finished_at = datetime.now()
                    msg = f"\n[Pipeline cancelled by user at {self.finished_at.strftime('%Y-%m-%d %H:%M:%S')}]\n"
                    self.logs.append(msg)
                    for q in list(self.listeners):
                        try:
                            q.put_nowait(msg)
                        except Exception:
                            pass
                    return True
                except Exception:
                    pass
        return False

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            if self.process and self.running:
                poll = self.process.poll()
                if poll is not None:
                    self.running = False
                    self.exit_code = poll
                    if not self.finished_at:
                        self.finished_at = datetime.now()
            duration = None
            if self.started_at:
                end = self.finished_at or datetime.now()
                duration = round((end - self.started_at).total_seconds(), 1)
            return {
                "running": self.running,
                "stage": self.current_stage,
                "stage_number": self.stage_number,
                "total_stages": self.total_stages,
                "command": self.command,
                "started_at": self.started_at.isoformat() if self.started_at else None,
                "finished_at": self.finished_at.isoformat() if self.finished_at else None,
                "duration_seconds": duration,
                "exit_code": self.exit_code,
                "log_lines": len(self.logs),
            }

master_pipeline_runner = MasterPipelineRunner()


class PipelineTriggerRequest(BaseModel):
    west: float | None = None
    south: float | None = None
    east: float | None = None
    north: float | None = None
    polygon: Any = None
    scan: bool = False


GEOJSON_COUNTRIES_PATH = PROJECT_ROOT / "data/geojson/world-administrative-boundaries.geojson"
INDIA_BOUNDARY_PATH = ASSETS_DIR / "india_boundary_web.geojson"


@app.get("/api/aoi/countries")
def get_aoi_countries():
    if not GEOJSON_COUNTRIES_PATH.exists():
        raise HTTPException(status_code=404, detail="Countries GeoJSON not found")
    with open(GEOJSON_COUNTRIES_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    countries = []
    for f in data.get("features", []):
        props = f.get("properties", {})
        name = props.get("name")
        if name:
            countries.append({
                "name": name,
                "iso3": props.get("iso3"),
                "continent": props.get("continent"),
                "region": props.get("region"),
                "status": props.get("status")
            })
    countries.sort(key=lambda x: x["name"])
    return countries


@app.get("/api/aoi/countries/geojson")
def get_aoi_countries_geojson(names: str | None = None):
    if not GEOJSON_COUNTRIES_PATH.exists():
        raise HTTPException(status_code=404, detail="Countries GeoJSON not found")
    with open(GEOJSON_COUNTRIES_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)

    india_features = []
    if INDIA_BOUNDARY_PATH.exists():
        with open(INDIA_BOUNDARY_PATH, "r", encoding="utf-8") as f:
            india_data = json.load(f)
            india_features = india_data.get("features", [])

    if not names:
        # All countries: replace erroneous India feature with correct baselayer India features
        other_features = [f for f in data.get("features", []) if f.get("properties", {}).get("name") != "India"]
        return {
            "type": "FeatureCollection",
            "features": other_features + india_features
        }

    target_names = set(n.strip() for n in names.split(",") if n.strip())
    filtered_features = [
        f for f in data.get("features", [])
        if f.get("properties", {}).get("name") in target_names and f.get("properties", {}).get("name") != "India"
    ]
    if "India" in target_names:
        filtered_features.extend(india_features)

    return {
        "type": "FeatureCollection",
        "features": filtered_features
    }


@app.post("/api/pipeline/run")
def trigger_master_pipeline(req: PipelineTriggerRequest):
    py_exec = sys.executable
    script_path = str(PROJECT_ROOT / "service/viirs_india/run_pipeline.py")

    cmd = [py_exec, script_path]

    cfg = config()
    domain = cfg.get("domain", {})
    def_w = float(domain.get("lon_min", 67.5))
    def_s = float(domain.get("lat_min", 5.5))
    def_e = float(domain.get("lon_max", 98.5))
    def_n = float(domain.get("lat_max", 38.0))

    w = req.west if req.west is not None else def_w
    s = req.south if req.south is not None else def_s
    e = req.east if req.east is not None else def_e
    n = req.north if req.north is not None else def_n
    if e > 180:
        e = ((e + 180) % 360) - 180

    cmd.extend(["--aoi", str(w), str(s), str(e), str(n)])

    if req.polygon:
        cmd.extend(["--polygon", json.dumps(req.polygon)])

    if req.scan:
        cmd.append("--scan")

    try:
        master_pipeline_runner.start(cmd, cwd=PROJECT_ROOT)
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))

    return {
        "status": "started",
        "command": cmd,
        "job": master_pipeline_runner.get_status(),
    }


@app.get("/api/pipeline/status")
def get_master_pipeline_status():
    return master_pipeline_runner.get_status()


@app.post("/api/pipeline/stop")
def stop_master_pipeline():
    stopped = master_pipeline_runner.stop()
    return {"stopped": stopped, "job": master_pipeline_runner.get_status()}


@app.get("/api/pipeline/logs")
def get_pipeline_logs(tail: int = 200):
    lines = master_pipeline_runner.logs[-tail:] if tail else master_pipeline_runner.logs
    return Response(content="".join(lines), media_type="text/plain")


@app.get("/api/pipeline/logs/stream")
async def stream_pipeline_logs(request: Request):
    queue: asyncio.Queue = asyncio.Queue()
    master_pipeline_runner.listeners.append(queue)

    async def event_generator():
        initial = "".join(master_pipeline_runner.logs[-100:])
        if initial:
            yield f"data: {json.dumps({'text': initial})}\n\n"

        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    line = await asyncio.wait_for(queue.get(), timeout=1.0)
                    yield f"data: {json.dumps({'text': line})}\n\n"
                except asyncio.TimeoutError:
                    yield f": heartbeat\n\n"
        finally:
            if queue in master_pipeline_runner.listeners:
                master_pipeline_runner.listeners.remove(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/pipeline/outputs")
def get_pipeline_outputs():
    outputs_dir = PROJECT_ROOT / "outputs"
    docs_dir = PROJECT_ROOT / "docs"

    nightly_files = list((outputs_dir / "nightly").glob("**/*.tif")) if (outputs_dir / "nightly").exists() else []
    composites = [p.name for p in (outputs_dir / "composites").glob("*.tif")] if (outputs_dir / "composites").exists() else []
    calib_csv = outputs_dir / "calibration" / "calibration_table.csv"
    fire_csv = outputs_dir / "vnf" / "vnf_hotspot_catalog.csv"
    vbd_csv = outputs_dir / "maritime" / "vbd_detections.csv"
    diwali_csv = outputs_dir / "reports" / "diwali_festival_impact.csv"
    pilot_report = docs_dir / "PILOT_REPORT.md"
    inventory_doc = docs_dir / "data_inventory.md"

    return {
        "ready": len(composites) > 0 and calib_csv.exists(),
        "nightly_tifs_count": len(nightly_files),
        "composites": composites,
        "calibration_table": calib_csv.exists(),
        "fire_catalog": fire_csv.exists(),
        "vbd_detections": vbd_csv.exists(),
        "diwali_impact": diwali_csv.exists(),
        "pilot_report": pilot_report.exists(),
        "inventory_report": inventory_doc.exists(),
        "generated_at": datetime.fromtimestamp(pilot_report.stat().st_mtime).isoformat() if pilot_report.exists() else None,
    }


@app.get("/api/download/logs/stream")
async def stream_download_logs(request: Request):
    queue: asyncio.Queue = asyncio.Queue()
    download_pipeline_runner.listeners.append(queue)

    async def event_generator():
        initial = "".join(download_pipeline_runner.logs[-100:])
        if initial:
            yield f"data: {json.dumps({'text': initial})}\n\n"

        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    line = await asyncio.wait_for(queue.get(), timeout=1.0)
                    yield f"data: {json.dumps({'text': line})}\n\n"
                except asyncio.TimeoutError:
                    yield f": heartbeat\n\n"
        finally:
            if queue in download_pipeline_runner.listeners:
                download_pipeline_runner.listeners.remove(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/download/candidates")
def get_download_candidates():
    base_data = Path(os.environ.get("DATA_DIR", "/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data"))
    search_dirs = [
        base_data / "preprocessed",
        base_data / "raw",
        PROJECT_ROOT / "download" / "nightlight_data" / "preprocessed",
        PROJECT_ROOT / "download" / "nightlight_data" / "raw",
    ]

    candidates = []
    manifest = []
    seen_cand_keys = set()
    seen_man_keys = set()

    for rdir in search_dirs:
        cand_csv = rdir / "candidates_log.csv"
        if cand_csv.is_file():
            try:
                with open(cand_csv, "r", encoding="utf-8") as f:
                    for row in csv.DictReader(f):
                        k = (row.get("sat"), row.get("night"), row.get("key"))
                        if k not in seen_cand_keys:
                            seen_cand_keys.add(k)
                            candidates.append(row)
            except Exception:
                pass

        # Also search for manifest.csv and any fallback manifest_*.csv
        for man_csv in sorted(rdir.glob("manifest*.csv")):
            if man_csv.is_file():
                try:
                    with open(man_csv, "r", encoding="utf-8") as f:
                        for row in csv.DictReader(f):
                            k = (row.get("sat"), row.get("night"), row.get("key"))
                            if k not in seen_man_keys:
                                seen_man_keys.add(k)
                                manifest.append(row)
                except Exception:
                    pass

    return {
        "candidates": candidates[-200:],
        "manifest": manifest[-200:],
    }


@app.get("/api/download/account-status")
def get_download_account_status():
    user = os.environ.get("EARTHDATA_USERNAME", "")
    has_pass = bool(os.environ.get("EARTHDATA_PASSWORD"))
    netrc_path = Path.home() / ".netrc"
    has_netrc = netrc_path.is_file()
    data_dir = Path(os.environ.get("DATA_DIR", "/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data"))
    return {
        "configured": bool(os.environ.get("EARTHDATA_TOKEN")) or bool(user and has_pass) or has_netrc,
        "username": user if user else ("API token (EARTHDATA_TOKEN)" if os.environ.get("EARTHDATA_TOKEN") else ("Configured via ~/.netrc" if has_netrc else "")),
        "storage_dir": str(data_dir),
        "raw_dir": str(data_dir / "raw"),
        "preprocessed_dir": str(data_dir / "preprocessed"),
    }


@app.post("/api/download/test-login")
def test_download_login():
    try:
        import earthaccess
        for strategy in ("environment", "netrc"):
            try:
                auth = earthaccess.login(strategy=strategy)
                if getattr(auth, "authenticated", False):
                    return {
                        "success": True,
                        "strategy": strategy,
                        "message": f"Successfully authenticated with NASA Earthdata ({strategy})",
                    }
            except Exception:
                pass
        return {
            "success": False,
            "message": "NASA Earthdata authentication failed. Please verify credentials in .env.",
        }
    except Exception as exc:
        return {"success": False, "message": f"Earthaccess error: {str(exc)}"}


# -----------------------------------------------------------------------------
# Automated Daily Ingestion & Processing Pipeline
# -----------------------------------------------------------------------------
class AutoPipelineToggleRequest(BaseModel):
    enabled: bool


class AutoPipelineRunRequest(BaseModel):
    date: str | None = None


class RetentionDecisionRequest(BaseModel):
    date: str
    action: str  # "delete" | "keep"


class RetentionBulkDecisionRequest(BaseModel):
    action: str  # "delete_all" | "keep_all"


from .auto_pipeline import auto_pipeline_manager
from .retention import nas_retention_manager


@app.on_event("startup")
def _start_background_scheduler() -> None:
    """Only the running API server starts the daily scheduler (importing this module elsewhere does not)."""
    auto_pipeline_manager.start_scheduler()


@app.get("/api/v1/auto-pipeline/status")
def get_auto_pipeline_status() -> dict[str, Any]:
    """Return status of automated daily downloading & processing to NAS."""
    return auto_pipeline_manager.get_status()


@app.post("/api/v1/auto-pipeline/toggle")
def toggle_auto_pipeline(req: AutoPipelineToggleRequest) -> dict[str, Any]:
    """Enable or disable automated daily ingestion."""
    return auto_pipeline_manager.toggle(req.enabled)


@app.post("/api/v1/auto-pipeline/run-now")
def run_auto_pipeline_now(req: AutoPipelineRunRequest) -> dict[str, Any]:
    """Trigger an immediate daily raw download & processing cycle to NAS."""
    return auto_pipeline_manager.run_daily_cycle(req.date)


@app.post("/api/v1/auto-pipeline/stop")
def stop_auto_pipeline(req: AutoPipelineRunRequest | None = None) -> dict[str, Any]:
    """Safely stop an active auto-pipeline job and prevent automatic restart of that job."""
    return auto_pipeline_manager.stop(req.date if req else None)


@app.get("/api/v1/pipeline-health")
def get_pipeline_health(night: Optional[str] = None, refresh: bool = False) -> dict[str, Any]:
    """Read-only health of the daily pipeline for the Data Hub dashboard (stage checks run in a background process)."""
    from .pipeline_health import snapshot
    if night is not None:
        from datetime import date as _date
        try:
            night = _date.fromisoformat(night).isoformat()      # a real YYYY-MM-DD only: it is used in file paths
        except ValueError:
            raise HTTPException(status_code=400, detail="night must be YYYY-MM-DD")
    return snapshot(night, refresh)


class AoiBuildRequest(BaseModel):
    latlngs: list[list[float]]


class AoiMonitorRequest(BaseModel):
    id: str
    name: str


def _aoi_call(fn, *args):
    from . import aoi_monitor
    try:
        return fn(*args)
    except aoi_monitor.AoiError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/v1/aoi/heat/build")
def aoi_heat_build(req: AoiBuildRequest) -> dict[str, Any]:
    """Change Detection > Custom Draw: build the heat map of the drawn AOI (a draft: NO alerts). Poll /api/v1/aoi/heat/{id}/status."""
    from . import aoi_monitor
    entry = _aoi_call(aoi_monitor.create_draft, req.latlngs)
    st = _aoi_call(aoi_monitor.start_build, entry["id"]) if not (aoi_monitor.WEB / "heat" / f"{entry['id']}_aoi.json").exists() else _aoi_call(aoi_monitor.status, entry["id"])
    return {"id": entry["id"], "monitor": bool(entry.get("monitor")), "name": entry.get("name") or "", "status": st}


@app.get("/api/v1/aoi/heat/{aoi_id}/status")
def aoi_heat_status(aoi_id: str) -> dict[str, Any]:
    from . import aoi_monitor
    return _aoi_call(aoi_monitor.status, aoi_id)


@app.post("/api/v1/aoi/monitors")
def aoi_monitor_add(req: AoiMonitorRequest) -> dict[str, Any]:
    """Add a built AOI to the daily monitors under a name: its heat map is rebuilt with alerts and the daily run keeps it up to date."""
    from . import aoi_monitor
    return _aoi_call(aoi_monitor.promote, req.id, req.name)


@app.get("/api/v1/aoi/monitors")
def aoi_monitor_list() -> dict[str, Any]:
    from . import aoi_monitor
    return {"monitors": aoi_monitor.monitors()}


@app.delete("/api/v1/aoi/monitors/{aoi_id}")
def aoi_monitor_delete(aoi_id: str) -> dict[str, Any]:
    from . import aoi_monitor
    return _aoi_call(aoi_monitor.delete, aoi_id)


class ChangeDetectionCreateRequest(BaseModel):
    id: str | None = None
    user_id: str = "default"
    name: str
    type: str = Field(default="aoi", pattern=r"^(region|aoi)$")
    parent_region_id: str | None = None
    geometry: dict[str, Any]
    use_custom_aoi: bool = True
    is_daily_monitor: bool = False
    status: str = Field(default="active", pattern=r"^(active|paused)$")


class ChangeDetectionUpdateRequest(BaseModel):
    name: str | None = None
    parent_region_id: str | None = None
    geometry: dict[str, Any] | None = None
    use_custom_aoi: bool | None = None
    is_daily_monitor: bool | None = None
    status: str | None = Field(default=None, pattern=r"^(active|paused)$")


@app.get("/api/v1/change-detection")
def list_change_detection(
    user_id: str | None = None,
    type: str | None = None,
    is_daily_monitor: bool | None = None,
) -> dict[str, Any]:
    from . import change_detection_store
    return {"items": change_detection_store.list_items(user_id=user_id, item_type=type, is_daily_monitor=is_daily_monitor)}


@app.post("/api/v1/change-detection")
def create_change_detection(req: ChangeDetectionCreateRequest) -> dict[str, Any]:
    from . import change_detection_store
    try:
        item = change_detection_store.upsert_item(
            item_id=req.id,
            user_id=req.user_id,
            name=req.name,
            item_type=req.type,
            parent_region_id=req.parent_region_id,
            geometry=req.geometry,
            use_custom_aoi=req.use_custom_aoi,
            is_daily_monitor=req.is_daily_monitor,
            status=req.status,
        )
        return {"status": "success", "item": item}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.patch("/api/v1/change-detection/{item_id}")
def update_change_detection(item_id: str, req: ChangeDetectionUpdateRequest) -> dict[str, Any]:
    from . import change_detection_store
    patch = {k: v for k, v in req.model_dump().items() if v is not None}
    try:
        item = change_detection_store.update_item(item_id, patch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not item:
        raise HTTPException(status_code=404, detail="Not found")
    return {"status": "success", "item": item}


@app.delete("/api/v1/change-detection/{item_id}")
def delete_change_detection(item_id: str) -> dict[str, Any]:
    from . import change_detection_store
    ok = change_detection_store.delete_item(item_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Not found")
    return {"status": "success", "deleted": True, "id": item_id}


@app.get("/api/v1/pipeline-health/calendar")
def get_pipeline_health_calendar(month: str) -> dict[str, Any]:
    """Per-day processing state of one month (YYYY-MM) for the health calendar."""
    import re as _re
    if not _re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise HTTPException(status_code=400, detail="month must be YYYY-MM")
    from .pipeline_health import calendar
    return calendar(month)


@app.get("/api/v1/auto-pipeline/logs")
def get_auto_pipeline_logs() -> dict[str, Any]:
    """Return recent logs from the automated pipeline manager."""
    return {"logs": auto_pipeline_manager.logs[-200:]}


# -----------------------------------------------------------------------------
# 20-Day Retention & NAS Storage Lifecycle Policy
# -----------------------------------------------------------------------------
@app.get("/api/v1/retention/status")
def get_retention_status() -> dict[str, Any]:
    """Return summary of NAS data retention across all observation dates."""
    return nas_retention_manager.get_summary()


@app.get("/api/v1/retention/alerts")
def get_retention_alerts() -> dict[str, Any]:
    """Return all pending alerts for observation dates exceeding 90 days in NAS."""
    summary = nas_retention_manager.get_summary()
    return {
        "pending_alerts": summary.get("pending_alerts", []),
        "pending_count": summary.get("pending_count", 0),
        "threshold_days": summary.get("threshold_days", 90),
        "summary": summary,
    }


@app.post("/api/v1/retention/scan")
def trigger_retention_scan() -> dict[str, Any]:
    """Trigger a fast rescan of NAS data dates and storage ages."""
    return nas_retention_manager.scan_dates(force_refresh_sizes=False)


@app.post("/api/v1/retention/decision")
def submit_retention_decision(req: RetentionDecisionRequest) -> dict[str, Any]:
    """User choice on 20-day alert: 'delete' (Yes, delete from NAS) or 'keep' (No, keep in NAS)."""
    try:
        return nas_retention_manager.decide(req.date, req.action)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/v1/retention/decision-all")
def submit_retention_bulk_decision(req: RetentionBulkDecisionRequest) -> dict[str, Any]:
    """Bulk decision across all pending alerts: 'delete_all' or 'keep_all'."""
    try:
        return nas_retention_manager.bulk_decide(req.action)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))




def _active_analysis() -> bool:
    with ANALYSIS_JOBS_LOCK:
        return any(job.snapshot()["status"] in {"queued", "running"} for job in ANALYSIS_JOBS.values())


def _run_analysis(job_id: str, kind: str, thresholds: list[float] | None = None) -> None:
    with ANALYSIS_JOBS_LOCK:
        job = ANALYSIS_JOBS[job_id]
    with job.lock:
        job.status = "running"
    try:
        cfg = config()
        if kind == "preprocess":
            # Rebuild the local/NAS inventory and pairings on every explicit
            # preprocessing run.  This keeps NOAA-20 and NOAA-21 discovery in
            # sync with files added to either configured root and performs no
            # network download or raw-file deletion.
            from .inventory import build_nas_manifest
            from .pairing import PAIRING_FIELDS, QUALITY_FIELDS, build_pairings, compute_quality, load_downloaded_granules, write_csv
            from .preprocess import run_preprocess
            from .table import run_table
            data_root = output_root(cfg)
            build_nas_manifest(cfg, data_root / "manifests/download_manifest.csv")
            granules = load_downloaded_granules(data_root / "manifests/download_manifest.csv", cfg)
            pairings = build_pairings(granules)
            write_csv(data_root / "manifests/pairing_manifest.csv", pairings, PAIRING_FIELDS)
            quality_path = data_root / "data/tables/granule_quality.csv"
            if quality_path.is_file():
                # The quality report is diagnostic only and the existing report
                # remains valid for the unchanged local granule inventory. Do
                # not read every large NetCDF array a second time before the
                # requested preprocessing run.
                job.add_message("Reusing existing granule quality report")
            else:
                write_csv(quality_path, compute_quality(pairings), QUALITY_FIELDS)
            job.add_message(f"Discovered {len(granules)} local NOAA-20/NOAA-21 granules and rebuilt pairings")
            from tools.build_quality_display import build_quality_release
            result = build_quality_release(cfg, progress=job.add_message)
        elif kind == "growth":
            from .growth import run_growth_pipeline
            result = run_growth_pipeline(PROJECT_ROOT, cfg, progress=job.add_message)
        else:
            from .patterns import run_patterns
            result = run_patterns(PROJECT_ROOT, cfg, thresholds=thresholds)
        with job.lock:
            job.stats = {"result": result} if isinstance(result, dict) else {}
            job.status = "completed"
        LOGGER.info("analysis job complete kind=%s", kind)
    except Exception as exc:
        job.add_message(f"ERROR: {exc}")
        with job.lock:
            job.error = str(exc)
            job.status = "failed"
        LOGGER.warning("analysis job failed kind=%s: %s", kind, str(exc))


def _start_analysis(kind: str, thresholds: list[float] | None = None) -> dict[str, str]:
    if _active_analysis():
        raise HTTPException(status_code=409, detail="An analysis job is already running")
    job_id = secrets.token_urlsafe(10)
    job = DownloadJob()
    _prune_finished_jobs(ANALYSIS_JOBS, ANALYSIS_JOBS_LOCK)
    with ANALYSIS_JOBS_LOCK:
        ANALYSIS_JOBS[job_id] = job
    thread = threading.Thread(target=_run_analysis, args=(job_id, kind, thresholds), name=f"jpss-{kind}-{job_id}", daemon=True)
    thread.start()
    return {"job_id": job_id}


@app.post("/preprocess")
def start_preprocess() -> dict[str, str]:
    return _start_analysis("preprocess")


@app.post("/growth/run")
def start_growth() -> dict[str, str]:
    """Build cached dual-satellite monthly/yearly growth products locally."""
    return _start_analysis("growth")


@app.post("/patterns")
def start_patterns(request: PatternRequest) -> dict[str, str]:
    thresholds = request.thresholds_log10
    if thresholds is not None and any(not isinstance(value, (int, float)) or not math.isfinite(float(value)) for value in thresholds):
        raise HTTPException(status_code=400, detail="thresholds must be finite numbers")
    return _start_analysis("patterns", [float(value) for value in thresholds] if thresholds is not None else None)


@app.get("/jobs/{job_id}")
def analysis_status(job_id: str) -> dict[str, Any]:
    with ANALYSIS_JOBS_LOCK:
        job = ANALYSIS_JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown analysis job")
    return job.snapshot()


@app.get("/growth/summary")
def growth_summary() -> dict[str, Any]:
    root = output_root(config()) / "data/growth"
    manifest_path = root / "growth_manifest.json"
    if not manifest_path.is_file():
        raise HTTPException(status_code=404, detail="Growth trend has not been generated yet")
    result = json.loads(manifest_path.read_text(encoding="utf-8"))
    for key, filename in (("calibration", "calibration_report.json"), ("threshold_validation", "threshold_validation.json")):
        path = root / filename
        if path.is_file():
            result[key] = json.loads(path.read_text(encoding="utf-8"))
    return result


@app.get("/growth/map")
def growth_map(limit: int = Query(6000, ge=1, le=20000)) -> dict[str, Any]:
    import numpy as np

    from .growth import GrowthError, _grid_shape as _growth_grid_shape, load_growth_records

    cfg = config()
    try:
        records = load_growth_records(cfg)
    except GrowthError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    order = np.argsort(np.nan_to_num(records["slope_nW_per_year"], nan=-np.inf))[::-1]
    if order.size > limit:
        # Preserve both growth and decline extremes in the browser sample.
        half = max(1, limit // 2)
        tail = np.argsort(np.nan_to_num(records["slope_nW_per_year"], nan=np.inf))[:half]
        order = np.unique(np.concatenate([order[:limit - half], tail]))
    _height, width, resolution, origin_lon, origin_lat = _growth_grid_shape(cfg)
    rows = []
    for index in order:
        cell = int(records["cell_id"][index])
        row = cell // width
        col = cell % width
        rows.append({
            "cell_id": cell,
            "lon": origin_lon + (col + 0.5) * resolution,
            "lat": origin_lat - (row + 0.5) * resolution,
            "slope_nW_per_year": _json_safe(float(records["slope_nW_per_year"][index])),
            "yoy_difference_nW": _json_safe(float(records["yoy_difference_nW"][index])),
            "pct_change": _json_safe(float(records["pct_change"][index])),
            "growth_class": int(records["growth_class"][index]),
            "transition_up": bool(records["transition_up"][index]),
            "valid_years": int(records["valid_years"][index]),
            "latest_valid_nights": int(records["latest_valid_nights"][index]),
            "source": {0: "both", 20: "NOAA20", 21: "NOAA21"}.get(int(records["latest_source"][index]), "unknown"),
        })
    yearly_root = output_root(cfg) / "data/growth/yearly/MERGED"
    years = sorted(int(path.stem) for path in yearly_root.glob("*.npz") if path.stem.isdigit())
    return {"status": "COMPLETE", "rows": rows, "total": int(records["cell_id"].size), "years": years, "legend": {"3": "Strong growth", "2": "Moderate growth", "1": "Stable", "4": "Decline", "0": "Unreliable"}}


@app.get("/analysis/summary", dependencies=[Depends(cache_for(120))])
def analysis_summary() -> dict[str, Any]:
    cfg = config()
    root = output_root(cfg)
    result: dict[str, Any] = {"config": cfg, "nights": [], "pattern": None}
    summary_path = _quality_root() / "data/tables/night_summary.csv"
    result["nights"] = _read_csv_records(summary_path)
    pattern_path = root / "data/patterns/pattern_manifest.json"
    if pattern_path.is_file():
        result["pattern"] = json.loads(pattern_path.read_text(encoding="utf-8"))
    return result


def _project_area_records(cfg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Return validated project bboxes from config in a UI-friendly shape."""
    configured = (cfg or config()).get("project_areas", {}) or {}
    if not isinstance(configured, dict):
        return []
    records: list[dict[str, Any]] = []
    for name, raw_bbox in configured.items():
        try:
            bbox = [float(value) for value in raw_bbox]
        except (TypeError, ValueError):
            LOGGER.warning("Ignoring invalid project bbox for %s", name)
            continue
        if len(bbox) != 4 or bbox[0] >= bbox[2] or bbox[1] >= bbox[3]:
            LOGGER.warning("Ignoring invalid project bbox for %s", name)
            continue
        records.append({"id": str(name), "name": str(name), "bbox": bbox})
    return records


def _processed_night_ids(cfg: dict[str, Any] | None = None) -> list[str]:
    """Discover dates represented by local intensity parquet partitions."""
    root = output_root(cfg or config()) / "data/tables/intensity"
    night_ids = {
        match.group(1)
        for path in root.glob("night_id=*/satellite=*/part-*.parquet")
        if (match := re.fullmatch(r"night_id=(\d{4}-\d{2}-\d{2})", path.parent.parent.name))
    }
    # Keep the summary as a fallback for installations that write the summary
    # before partition files, but only expose valid ISO dates to the timeline.
    summary_path = output_root(cfg or config()) / "data/tables/night_summary.csv"
    for row in _read_csv_records(summary_path):
        night_id = str(row.get("night_id", ""))
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", night_id):
            night_ids.add(night_id)
    return sorted(night_ids)


def _raw_night_ids(cfg: dict[str, Any] | None = None) -> list[str]:
    """Discover dates already present in configured local raw NAS roots."""
    configured = (cfg or config()).get("nas_input_roots", {}) or {}
    if not isinstance(configured, dict):
        return []
    night_ids: set[str] = set()
    product_pattern = re.compile(r"VJ(?:102|103|202|203)DNB\.A(\d{4})(\d{3})\.")
    for raw_root in configured.values():
        root = Path(str(raw_root)).expanduser()
        if not root.is_dir():
            continue
        for path in root.rglob("VJ*DNB.A*.nc"):
            match = product_pattern.search(path.name)
            if not match:
                continue
            year, doy = int(match.group(1)), int(match.group(2))
            try:
                night_ids.add((date(year, 1, 1) + timedelta(days=doy - 1)).isoformat())
            except ValueError:
                continue
    return sorted(night_ids)


def _nonempty_file(path: Path | None) -> bool:
    """Return True when path exists, is a regular file (or symlink to one), and has >0 bytes."""
    try:
        return bool(path and path.is_file() and path.stat().st_size > 0)
    except OSError:
        return False


def _available_dnb_dates() -> list[str]:
    """Only advertise complete daily products that can actually be displayed."""
    dates: set[str] = set()
    outputs_dir = PROJECT_ROOT / "outputs"
    nightly_root = outputs_dir / "nightly"
    if nightly_root.is_dir():
        for path in nightly_root.glob("**/*.tif"):
            m = re.search(r"(\d{4})(\d{2})(\d{2})", path.name)
            if m and _nonempty_file(path):
                dates.add(f"{m.group(1)}-{m.group(2)}-{m.group(3)}")
    cat_csv = outputs_dir / "nightly_catalogue.csv"
    if cat_csv.is_file():
        import csv
        try:
            with open(cat_csv, "r") as f:
                for row in csv.DictReader(f):
                    if row.get("date"):
                        dates.add(row["date"])
        except Exception:
            pass
    return sorted(dates, reverse=True)


@lru_cache(maxsize=16)
def _cached_project_dnb_series(bbox: tuple[float, ...], fingerprint: tuple, thresholds: tuple) -> tuple[dict[str, Any], ...]:
    """Summarise the same DNB pixels as the map; invalidate on raster/config changes."""
    rows = []
    for night_id, *_ in fingerprint:
        result = _analysis_map_dnb(night_id, 1, "source", bbox, summary_only=True)
        if result["observed_cells"]:
            rows.append({"night_id": night_id, "pixels": result["total"],
                         "observed_cells": result["observed_cells"],
                         "class_counts": result["class_counts"], **result["stats"]})
    return tuple(rows)


@app.get("/analysis/projects", dependencies=[Depends(cache_for(300))])
def analysis_projects() -> dict[str, Any]:
    dates = _available_dnb_dates()
    years = sorted({int(value[:4]) for value in dates})
    return {
        "areas": _project_area_records(), "timeline_years": years,
        "available_dates": dates,
        "dates_by_year": {str(year): [value for value in dates if value.startswith(f"{year}-")] for year in years},
        "source": "quality_filtered_dnb", "radiance_breaks": _map_radiance_breaks(),
    }


@app.get("/analysis/project-timeline")
def analysis_project_timeline(area: str) -> dict[str, Any]:
    selected = next((record for record in _project_area_records() if record["id"] == area), None)
    if selected is None:
        raise HTTPException(status_code=404, detail="Unknown project area")
    fingerprint = tuple((night_id, str(path := _dnb_map_path(night_id)), path.stat().st_mtime_ns, path.stat().st_size)
                        for night_id in _available_dnb_dates())
    trend = list(_cached_project_dnb_series(tuple(selected["bbox"]), fingerprint, tuple(_map_radiance_breaks().items())))
    return {"area": selected["name"], "bbox": selected["bbox"], "source": "quality_filtered_dnb",
            "available_dates": [row["night_id"] for row in trend], "trend": trend,
            "radiance_breaks": _map_radiance_breaks(),
            "note": "Dates without quality-accepted DNB observations in this bbox are omitted. Rejected or missing data is not interpreted as Low light."}


@app.get("/analysis/project-area", dependencies=[Depends(heavy_slot)])
def analysis_project_area(area: str, period: str = Query(...), limit: int = Query(1000, ge=1, le=12000)) -> dict[str, Any]:
    selected = next((record for record in _project_area_records() if record["id"] == area), None)
    if selected is None:
        raise HTTPException(status_code=404, detail="Unknown project area")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", period):
        raise HTTPException(status_code=400, detail="Choose an available daily DNB date (YYYY-MM-DD)")
    # Economic Boom changes the spatial window, not the detection source,
    # thresholds, or sampling/cluster algorithm used by the normal DNB map.
    result = _analysis_map_dnb(period, limit, "source", tuple(selected["bbox"]))
    return {**result, "area": selected["name"], "bbox": selected["bbox"], "period": period,
            "available": bool(result["observed_cells"]), "total_cells": result["total"]}


@app.get("/table", dependencies=[Depends(heavy_slot)])
def table(night_id: str = Query("range"), limit: int = Query(200, ge=1, le=2000), offset: int = Query(0, ge=0)) -> dict[str, Any]:
    import polars as pl
    paths = _read_analysis_paths(night_id)
    # Lazy scan: only the requested page is materialised (the row count comes from parquet metadata) instead of
    # loading every row of every column (~1 GB for the range composite) just to slice `limit` rows.
    lazy = pl.scan_parquet([str(path) for path in paths])
    total = lazy.select(pl.len()).collect().item()
    frame = lazy.slice(offset, limit).collect()
    return {
        "night_id": night_id,
        "total": total,
        "columns": frame.columns,
        "rows": [{key: _json_safe(value) for key, value in row.items()} for row in frame.to_dicts()],
    }


def _dnb_map_path(night_id: str) -> Path:
    if night_id in {"range", "merged"}:
        comp = PROJECT_ROOT / "outputs/composites/vnl_stable_lights_avg.tif"
        if comp.is_file():
            return comp
        try:
            root = _quality_root() / "data/overlays"
            path = root / "original_dnb_range.tif"
            if path.is_file():
                return path
        except Exception:
            pass
        raise HTTPException(status_code=404, detail="Composite radiance raster is not available")
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", night_id):
        parts = night_id.split("-")
        date_clean = "".join(parts)
        for sat in ["noaa21", "noaa20"]:
            p = PROJECT_ROOT / "outputs/nightly" / parts[0] / parts[1] / f"vnl_{sat}_{date_clean}_radiance.tif"
            if _nonempty_file(p):
                return p
        try:
            root = _quality_root() / "data/overlays"
            path = root / "daily" / night_id / "original_dnb_range.tif"
            if path.is_file():
                return path
        except Exception:
            pass
        raise HTTPException(status_code=404, detail=f"No radiance raster available for {night_id}")
    else:
        raise HTTPException(status_code=400, detail="night_id must be range, merged, or YYYY-MM-DD")


def _analysis_map_dnb(
    night_id: str,
    limit: int,
    region: str,
    bbox: tuple[float, float, float, float] | None = None,
    summary_only: bool = False,
) -> dict[str, Any]:
    """Classify the shared quality-accepted radiance surface for both views."""
    import numpy as np
    import polars as pl
    import rasterio
    from rasterio.transform import xy
    from rasterio.warp import transform, transform_bounds
    from rasterio.windows import Window, from_bounds
    from rasterio.errors import WindowError

    path = _dnb_map_path(night_id)
    breaks = _map_radiance_breaks()
    overlay_root = _quality_root() / "data/overlays"
    metadata_path = overlay_root / "original_dnb_range.json" if night_id == "range" else overlay_root / "daily" / night_id / "night_light_basemap.json"
    source_satellite = "NOAA20+NOAA21"
    if metadata_path.is_file():
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            source_satellite = "+".join(metadata.get("satellites") or []) or source_satellite
        except (OSError, TypeError, ValueError):
            pass
    region_label = "selected project BBOX" if bbox is not None else {
        "india": "India boundary",
        "regional": "India, Pakistan, and China regional extent",
        "extended": "expanded India border and Indian Ocean study region",
        "source": "source extent",
    }[region]
    with rasterio.open(path) as raster:
        if bbox is not None:
            west, south, east, north = bbox
        elif region in {"india", "regional", "extended"}:
            bounds = MAP_STUDY_BOUNDS if region == "india" else MAP_REGIONAL_BOUNDS if region == "regional" else MAP_EXTENDED_BOUNDS
            west = bounds["west"]
            south = bounds["south"]
            east = bounds["east"]
            north = bounds["north"]
        else:
            west, south, east, north = transform_bounds(raster.crs, "EPSG:4326", *raster.bounds)
        projected_bounds = transform_bounds("EPSG:4326", raster.crs, west, south, east, north)
        requested = from_bounds(*projected_bounds, transform=raster.transform)
        col_start, row_start = math.floor(requested.col_off), math.floor(requested.row_off)
        window = Window(col_start, row_start,
                        math.ceil(requested.col_off + requested.width) - col_start,
                        math.ceil(requested.row_off + requested.height) - row_start)
        # Reads clip windows to the raster extent. Clip the transform's
        # window too, otherwise daily rasters get coordinates hundreds of
        # kilometres northwest of the pixels actually read.
        try:
            window = window.intersection(Window(0, 0, raster.width, raster.height))
        except WindowError:
            window = Window(0, 0, 0, 0)
        values = raster.read(1, window=window, masked=True)
        window_transform = raster.window_transform(window)
        data32 = values.filled(np.nan)               # float32 as stored: no float64 copy of the whole window
        del values
        # Memory fix: this used to turn EVERY valid cell of the window (up to ~12 million) into lon / lat through Python lists before dropping the cells under the noise floor
        # (3-4 GB and 25-30 s per call). The same arithmetic now runs in row blocks, and only the cells that are inside the box and above the noise floor are kept. Results are identical.
        finite_pos = np.isfinite(data32) & (data32 > 0)
        scale = 1.0
        if finite_pos.any() and float(np.max(data32[finite_pos])) < 0.01:
            scale = 1e9                              # radiance stored in W/cm2/sr: to nW
        del finite_pos
        geographic = raster.crs is not None and raster.crs.to_epsg() == 4326
        noise_min = breaks["noise_min"]
        observed_cells = 0
        rad_parts, lon_parts, lat_parts, id_parts = [], [], [], []
        for r0 in range(0, data32.shape[0], 1024):
            blk = data32[r0:r0 + 1024]
            local_row, source_col = np.nonzero(np.isfinite(blk) & (blk > 0))
            if not local_row.size:
                continue
            source_row = local_row + r0
            if geographic:                           # EPSG:4326: pixel centre -> lon / lat is the affine itself (what rasterio's xy() + transform() computed, without the Python lists)
                lon = (source_col + 0.5) * window_transform.a + (source_row + 0.5) * window_transform.b + window_transform.c
                lat = (source_col + 0.5) * window_transform.d + (source_row + 0.5) * window_transform.e + window_transform.f
            else:
                x, y = xy(window_transform, source_row, source_col, offset="center")
                lon, lat = transform(raster.crs, "EPSG:4326", x, y)
                lon = np.asarray(lon, dtype=np.float64)
                lat = np.asarray(lat, dtype=np.float64)
            keep = (lon >= west) & (lon <= east) & (lat >= south) & (lat <= north)
            radiance_blk = blk[local_row, source_col].astype(np.float64)
            if scale != 1.0:
                radiance_blk = radiance_blk * scale
            observed_cells += int(np.count_nonzero(keep))
            sel = keep & (radiance_blk >= noise_min)
            if sel.any():
                rad_parts.append(radiance_blk[sel])
                lon_parts.append(lon[sel])
                lat_parts.append(lat[sel])
                id_parts.append(((source_row[sel] + int(window.row_off)) * raster.width + source_col[sel] + int(window.col_off)).astype(np.int64))
        del data32
        empty = np.array([], dtype=np.float64)
        radiance = np.concatenate(rad_parts) if rad_parts else empty
        lon = np.concatenate(lon_parts) if lon_parts else empty
        lat = np.concatenate(lat_parts) if lat_parts else empty
        pixel_ids = np.concatenate(id_parts) if id_parts else np.array([], dtype=np.int64)
        del rad_parts, lon_parts, lat_parts, id_parts

    total = int(radiance.size)
    stats = {
        "mean_nW": float(np.mean(radiance)) if total else None,
        "median_nW": float(np.median(radiance)) if total else None,
        "p90_nW": float(np.quantile(radiance, 0.9)) if total else None,
        "max_nW": float(np.max(radiance)) if total else None,
        "sum_nW": float(np.sum(radiance)),
    }
    if summary_only:
        return {
            "night_id": night_id, "total": total, "observed_cells": observed_cells,
            "stats": stats, "radiance_breaks": breaks,
            "class_counts": {
                "low": int(np.count_nonzero(radiance < breaks["low_max"])),
                "average": int(np.count_nonzero((radiance >= breaks["low_max"]) & (radiance < breaks["high_min"]))),
                "high": int(np.count_nonzero(radiance >= breaks["high_min"])),
            },
        }
    if not total:
        return {
            "night_id": night_id,
            "region": region,
            "source": "quality_filtered_dnb",
            "quality_version": QUALITY_VERSION,
            "total": 0,
            "observed_cells": observed_cells,
            "stats": stats,
            "displayed": 0,
            "class_counts": {"low": 0, "average": 0, "high": 0},
            "radiance_breaks": breaks,
            "radiance_range": {"min": None, "max": None},
            "columns": ["night_id", "satellite", "cell_id", "lon", "lat", "rad_nW", "log10_rad", "brightness", "hotspot"],
            "rows": [],
            "clusters": [],
            "note": f"No quality-accepted DNB observations are available in the {region_label}. This is missing valid data, not evidence of darkness.",
        }

    # Memory: the table of up to ~20 million lit cells is built without the two constant text columns (night_id, satellite), which are added to the returned rows only; the numpy
    # arrays are released once it exists; the cells are already above the noise floor, so the classifier does not copy the table again; classes are counted in one pass.
    radiance_range = {"min": float(np.min(radiance)), "max": float(np.max(radiance))}
    frame = pl.DataFrame({
        "cell_id": pixel_ids,
        "lon": lon.astype(np.float32),
        "lat": lat.astype(np.float32),
        "rad_nW": radiance,
        "log10_rad": np.log10(np.maximum(radiance, 0.01)).astype(np.float32),
    })
    del radiance, lon, lat, pixel_ids
    classified = _classify_map_radiance(frame, breaks, already_filtered=True)
    del frame
    class_counts = {"low": 0, "average": 0, "high": 0}
    for label, count in classified.group_by("brightness").len().iter_rows():
        class_counts[label] = int(count)
    # Markers and images use the same quality-accepted raster; a display
    # cap limits only the summaries sent to Leaflet, never the QA decision.
    clusters = _regional_intensity_clusters(classified, limit_per_class=1200)
    sampled = _balanced_map_sample(classified, limit)
    sampled = sampled.with_columns(pl.lit(night_id).alias("night_id"), pl.lit(source_satellite).alias("satellite")).select(["night_id", "satellite", *[c for c in sampled.columns]])
    rows = [{key: _json_safe(value) for key, value in row.items()} for row in sampled.to_dicts()]
    for row in rows:
        row["hotspot"] = None
    return {
        "night_id": night_id,
        "region": region,
        "source": "quality_filtered_dnb",
        "quality_version": QUALITY_VERSION,
        "total": total,
        "observed_cells": observed_cells,
        "stats": stats,
        "displayed": len(rows),
        "class_counts": class_counts,
        "radiance_breaks": breaks,
        "classification_method": "fixed_radiance",
        "radiance_range": radiance_range,
        "cluster_resolution_deg": 0.05,
        "cluster_limit_per_class": 1200,
        "clusters": clusters,
        "columns": list(sampled.columns) + ["hotspot"],
        "rows": rows,
        "note": f"Quality-accepted {source_satellite} DNB radiance in the {region_label}. Cloud/uncertain, unmatched cloud geolocation, bright-moon, invalid QA and below-noise observations are excluded before compositing and classification. Rejected areas remain unknown, never Low or Average.",
    }


def _regional_intensity_clusters(classified: Any, resolution_deg: float = 0.05, limit_per_class: int = 600) -> list[dict[str, Any]]:
    """Aggregate a complete radiance surface into low/average/high clusters.

    The browser receives cluster summaries rather than a pixel sample. Each
    cluster is one geographic cell of approximately 5 km at the equator,
    grouped separately for low, average, and high radiance. The score used to
    retain the visible summaries is the class-specific sum of radiance, so a
    bright, spatially concentrated area remains visible even when the source
    table contains millions of cells.
    """
    import polars as pl

    grouped = (
        classified.with_columns(
            (pl.col("lon") / resolution_deg).floor().cast(pl.Int64).alias("_cluster_x"),
            (pl.col("lat") / resolution_deg).floor().cast(pl.Int64).alias("_cluster_y"),
            (pl.col("lon") * pl.col("rad_nW")).alias("_weighted_lon"),
            (pl.col("lat") * pl.col("rad_nW")).alias("_weighted_lat"),
        )
        .group_by(["brightness", "_cluster_x", "_cluster_y"])
        .agg(
            pl.len().alias("cell_count"),
            pl.col("rad_nW").mean().alias("mean_rad_nW"),
            pl.col("rad_nW").max().alias("max_rad_nW"),
            pl.col("rad_nW").sum().alias("sum_rad_nW"),
            pl.col("lon").sort_by("rad_nW", descending=True).first().alias("peak_lon"),
            pl.col("lat").sort_by("rad_nW", descending=True).first().alias("peak_lat"),
            pl.col("_weighted_lon").sum().alias("_weighted_lon_sum"),
            pl.col("_weighted_lat").sum().alias("_weighted_lat_sum"),
        )
        .with_columns(
            (pl.col("_weighted_lon_sum") / pl.col("sum_rad_nW")).alias("center_lon"),
            (pl.col("_weighted_lat_sum") / pl.col("sum_rad_nW")).alias("center_lat"),
            (pl.col("_cluster_x") * resolution_deg).alias("west"),
            ((pl.col("_cluster_x") + 1) * resolution_deg).alias("east"),
            (pl.col("_cluster_y") * resolution_deg).alias("south"),
            ((pl.col("_cluster_y") + 1) * resolution_deg).alias("north"),
        )
        .sort(["brightness", "sum_rad_nW"], descending=[False, True])
        .group_by("brightness", maintain_order=True)
        .head(limit_per_class)
    )
    records: list[dict[str, Any]] = []
    class_index = {"low": 0, "average": 0, "high": 0}
    for row in grouped.iter_rows(named=True):
        brightness = str(row["brightness"])
        class_index[brightness] += 1
        records.append({
            "cluster_id": f"{brightness}-{class_index[brightness]}",
            "brightness": brightness,
            "cell_count": int(row["cell_count"]),
            "mean_rad_nW": _json_safe(float(row["mean_rad_nW"])),
            "max_rad_nW": _json_safe(float(row["max_rad_nW"])),
            "sum_rad_nW": _json_safe(float(row["sum_rad_nW"])),
            "center_lon": _json_safe(float(row["center_lon"])),
            "center_lat": _json_safe(float(row["center_lat"])),
            "peak_lon": _json_safe(float(row["peak_lon"])),
            "peak_lat": _json_safe(float(row["peak_lat"])),
            "west": _json_safe(float(row["west"])),
            "east": _json_safe(float(row["east"])),
            "south": _json_safe(float(row["south"])),
            "north": _json_safe(float(row["north"])),
        })
    return records


_ANALYSIS_MAP_CACHE = BoundedCache(max_entries=48)  # 21 nights x 2 sources + range; the old 6 thrashed and recomputed 2-4 GB each time


def _analysis_map_stamp(night_id: str, source: str) -> tuple | None:
    """Fingerprint (path, mtime, size) of the files a map response is built from; None -> do not cache."""
    try:
        files = [_dnb_map_path(night_id)] if source == "dnb" else list(_read_analysis_paths(night_id))
        hotspot = output_path(config(), "data/patterns/hotspots.tif")
        files += [hotspot] if hotspot.is_file() else []
        return tuple((str(f), f.stat().st_mtime_ns, f.stat().st_size) for f in files)
    except Exception:
        return None


MAP_DISK_CACHE_DIR = PROJECT_ROOT / "outputs" / "map_cache"


def _map_disk_path(night_id: str, limit: int, region: str, source: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{source}_{region}_{limit}_{night_id}")
    return MAP_DISK_CACHE_DIR / f"{safe}.json"


def _map_disk_get(night_id: str, limit: int, region: str, source: str, stamp: tuple) -> dict[str, Any] | None:
    """Saved map result, only if it was built from exactly the same input files (stamp)."""
    try:
        with open(_map_disk_path(night_id, limit, region, source), encoding="utf-8") as f:
            saved = json.load(f)
        if json.dumps(saved.get("stamp")) == json.dumps(stamp):
            return saved["result"]
    except Exception:
        pass
    return None


def _map_disk_put(night_id: str, limit: int, region: str, source: str, stamp: tuple, result: dict[str, Any]) -> None:
    try:
        MAP_DISK_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path = _map_disk_path(night_id, limit, region, source)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"stamp": stamp, "result": result}), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as exc:  # caching is best-effort
        LOGGER.warning("map disk cache not written: %s", exc)


@app.get("/analysis/map", dependencies=[Depends(heavy_slot), Depends(cache_for(300))])
def analysis_map(
    night_id: str = Query("range"),
    limit: int = Query(6000, ge=1, le=10000),
    region: str = Query("india"),
    source: str = Query("quality"),
    west: float | None = Query(None),
    south: float | None = Query(None),
    east: float | None = Query(None),
    north: float | None = Query(None),
) -> dict[str, Any]:
    """Return balanced India map samples with full-dataset brightness classes.

    Lookup order: in-memory LRU -> on-disk copy (outputs/map_cache, survives restarts and is prebuilt by
    tools/precompute_map_cache.py) -> compute. Every level is invalidated by the input files' mtime/size.
    """
    stamp = _analysis_map_stamp(night_id, source)
    key = (night_id, limit, region, source, west, south, east, north, stamp)
    use_disk = stamp is not None and all(v is None for v in (west, south, east, north))
    if stamp is not None:
        hit = _ANALYSIS_MAP_CACHE.get(key)
        if hit is not None:
            return hit
        if use_disk:
            hit = _map_disk_get(night_id, limit, region, source, stamp)
            if hit is not None:
                _ANALYSIS_MAP_CACHE.put(key, hit)
                return hit
    result = _analysis_map_compute(night_id, limit, region, source, west, south, east, north)
    if stamp is not None:
        _ANALYSIS_MAP_CACHE.put(key, result)
        if use_disk:
            _map_disk_put(night_id, limit, region, source, stamp, result)
    return result


def _analysis_map_compute(night_id: str, limit: int, region: str, source: str,
                          west: float | None, south: float | None, east: float | None, north: float | None) -> dict[str, Any]:
    import polars as pl

    if region not in {"india", "regional", "extended", "source"}:
        raise HTTPException(status_code=400, detail="region must be india, regional, extended, or source")
    if source not in {"quality", "dnb"}:
        raise HTTPException(status_code=400, detail="source must be quality or dnb")
    bbox_values = (west, south, east, north)
    if any(value is not None for value in bbox_values):
        if any(value is None for value in bbox_values):
            raise HTTPException(status_code=400, detail="west, south, east, and north must be supplied together")
        if not (float(west) < float(east) and float(south) < float(north)):
            raise HTTPException(status_code=400, detail="Invalid BBOX coordinates")
        requested_bbox = (float(west), float(south), float(east), float(north))
    else:
        requested_bbox = None
    if source == "dnb":
        return _analysis_map_dnb(night_id, limit, region, requested_bbox)
    quality_region_label = {
        "india": "India boundary",
        "regional": "India, Pakistan, and China regional extent",
        "extended": "expanded India border and Indian Ocean study region",
        "source": "source extent",
    }[region]
    paths = _read_analysis_paths(night_id)
    lazy = pl.scan_parquet([str(path) for path in paths])
    if region in {"india", "regional", "extended"}:
        bounds = MAP_STUDY_BOUNDS if region == "india" else MAP_REGIONAL_BOUNDS if region == "regional" else MAP_EXTENDED_BOUNDS
        # filter is pushed into the parquet scan, so rows outside the study area are never loaded or sorted
        lazy = lazy.filter(
            pl.col("lon").is_between(bounds["west"], bounds["east"])
            & pl.col("lat").is_between(bounds["south"], bounds["north"])
        )
    full = lazy.sort("cell_id").collect()
    if region in {"india", "regional", "extended"}:
        # Full study extent: preserve all valid data points (including maritime and regional swaths)
        pass

    breaks = _map_radiance_breaks()
    full = _classify_map_radiance(full, breaks)
    total = full.height
    if not total:
        return {
            "night_id": night_id,
            "region": region,
            "total": 0,
            "displayed": 0,
            "class_counts": {"low": 0, "average": 0, "high": 0},
            "radiance_breaks": breaks,
            "radiance_range": {"min": None, "max": None},
            "columns": list(full.columns) + ["hotspot"],
            "rows": [],
            "clusters": [],
            "note": f"No quality-filtered cells are available in the {quality_region_label}.",
        }

    classified = full
    class_counts = {
        label: classified.filter(pl.col("brightness") == label).height
        for label in ("low", "average", "high")
    }
    clusters = _regional_intensity_clusters(classified)

    # Keep the complete dataset in the classification/counts above, but send
    # a geographically balanced sample to Leaflet so the browser remains
    # responsive.
    frame = _balanced_map_sample(classified, limit)
    rows = [{key: _json_safe(value) for key, value in row.items()} for row in frame.to_dicts()]
    hotspot_path = output_path(config(), "data/patterns/hotspots.tif")
    if hotspot_path.is_file() and rows:
        try:
            import rasterio

            with rasterio.open(hotspot_path) as raster:
                for row in rows:
                    if row.get("lon") is None or row.get("lat") is None:
                        row["hotspot"] = None
                        continue
                    r, c = raster.index(float(row["lon"]), float(row["lat"]))
                    if 0 <= r < raster.height and 0 <= c < raster.width:
                        value = raster.read(1, window=((r, r + 1), (c, c + 1)))[0, 0]
                        row["hotspot"] = _json_safe(float(value))
                    else:
                        row["hotspot"] = None
        except Exception as exc:
            LOGGER.warning("hotspot map overlay unavailable: %s", str(exc))
            for row in rows:
                row["hotspot"] = None
    else:
        for row in rows:
            row["hotspot"] = None
    return {
        "night_id": night_id,
        "region": region,
        "total": total,
        "displayed": len(rows),
        "class_counts": class_counts,
        "radiance_breaks": breaks,
        "classification_method": "fixed_radiance",
        "radiance_range": {"min": float(full["rad_nW"].min()), "max": float(full["rad_nW"].max())},
        "cluster_resolution_deg": 0.05,
        "clusters": clusters,
        "columns": list(frame.columns) + ["hotspot"],
        "rows": rows,
        "note": f"All quality-filtered cells in the {quality_region_label} are classified and aggregated into complete-surface intensity clusters. Pixel rows remain a geographically balanced detail sample. Unobserved, cloudy, and unlit cells remain transparent.",
    }


@app.get("/analysis/patterns")
def analysis_patterns() -> dict[str, Any]:
    """Return the current pattern tables without exposing GeoPackage geometry blobs."""
    root = output_root(config())
    metrics = _read_csv_records(root / "data/patterns/metrics_by_threshold.csv")
    radial = _read_csv_records(root / "data/patterns/radial_profiles.csv")
    patches: list[dict[str, Any]] = []
    path = root / "data/patterns/patches.gpkg"
    if path.is_file():
        columns = (
            "threshold", "patch_id", "area_m2", "perimeter_m", "shape_index", "compactness",
            "mean_log10", "median_log10", "p90_log10", "max_log10", "sum_rad_nW", "core_area_m2",
            "periphery_area_m2", "centre_lon", "centre_lat", "nearest_neighbour_m", "local_maxima_count",
            "largest_patch_index", "edge_density", "rank_size_slope",
        )
        try:
            connection = sqlite3.connect(path)
            connection.row_factory = sqlite3.Row
            rows = connection.execute(f"SELECT {', '.join(columns)} FROM patches ORDER BY threshold, patch_id").fetchall()
            patches = [{key: _json_safe(row[key]) for key in columns} for row in rows]
        finally:
            connection.close()
    return {"metrics": metrics, "radial": radial, "patches": patches}


@app.get("/pattern/runs")
def pattern_runs() -> dict[str, Any]:
    """List completed pattern-engine runs stored inside the project."""
    runs = []
    root = _pattern_runs_root()
    if root.is_dir():
        for run_root in sorted((path for path in root.iterdir() if path.is_dir()), reverse=True):
            manifest_path = run_root / "complete_manifest.json"
            if not manifest_path.is_file():
                manifest_path = run_root / "run_manifest.json"
            if manifest_path.is_file():
                record = json.loads(manifest_path.read_text(encoding="utf-8"))
                record["run_id"] = run_root.name
                runs.append(record)
    return {"runs": runs, "latest_run_id": runs[0]["run_id"] if runs else None}


@app.post("/pattern/run")
def start_pattern_engine(request: PatternEngineRunRequest) -> dict[str, Any]:
    """Start the complete PE1-PE9 engine as a detached project-local job."""
    overrides = {key: value for key, value in {"thresholds_log10": request.thresholds_log10, "h_log10": request.h_log10, "f": request.f}.items() if value is not None}
    command = [os.environ.get("PYTHON", sys.executable), "tools/run_pattern_engine_all.py"]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT_ROOT / "service")
    if overrides:
        (PROJECT_ROOT / "data/patterns").mkdir(parents=True, exist_ok=True)
        (PROJECT_ROOT / "data/patterns/pattern_engine_overrides.json").write_text(json.dumps(overrides, indent=2) + "\n", encoding="utf-8")
    log_path = PROJECT_ROOT / "data/logs/pattern_engine.log"
    log_handle = log_path.open("a", encoding="utf-8")
    process = subprocess.Popen(command, cwd=PROJECT_ROOT, env=env, stdout=log_handle, stderr=subprocess.STDOUT, start_new_session=True)
    return {"status": "started", "pid": process.pid, "log": str(log_path), "overrides": overrides}


@app.get("/pattern/layers/{run_id}/{layer:path}")
def pattern_layer(run_id: str, layer: str) -> FileResponse:
    """Serve a whitelisted raster/metadata layer from a project-local run."""
    root = (_pattern_runs_root() / run_id).resolve()
    path = (root / layer).resolve()
    allowed_suffixes = {".tif", ".nc", ".json", ".csv", ".gpkg"}
    if root not in path.parents or path.suffix.lower() not in allowed_suffixes or not path.is_file():
        raise HTTPException(status_code=404, detail="Pattern layer is unavailable")
    return FileResponse(path, filename=path.name)


@app.get("/pattern/patches")
def pattern_patches(run_id: str | None = None, limit: int = Query(5000, ge=1, le=50000)) -> dict[str, Any]:
    run_root = _pattern_runs_root() / run_id if run_id else _latest_pattern_run()
    if run_root is None:
        raise HTTPException(status_code=404, detail="No pattern-engine runs are available")
    path = run_root / "PE8_confidence/patches_confidence.csv"
    if not path.is_file():
        path = run_root / "PE5_PE6_metrics/patches_metrics.csv"
    rows = _read_csv_records(path)[:limit]
    return {"run_id": run_root.name, "rows": rows, "count": len(rows)}


@app.get("/pattern/stats")
def pattern_stats(run_id: str | None = None) -> dict[str, Any]:
    run_root = _pattern_runs_root() / run_id if run_id else _latest_pattern_run()
    if run_root is None:
        raise HTTPException(status_code=404, detail="No pattern-engine runs are available")
    paths = [run_root / "PE7_spatial_stats/spatial_stats.json", run_root / "PE4_validation/validation.json", run_root / "PE2_centres/centres_sensitivity.csv"]
    result: dict[str, Any] = {"run_id": run_root.name}
    if paths[0].is_file():
        result["spatial"] = json.loads(paths[0].read_text(encoding="utf-8"))
    if paths[1].is_file():
        result["validation"] = json.loads(paths[1].read_text(encoding="utf-8"))
    result["centre_sensitivity"] = _read_csv_records(paths[2])
    return result


@app.get("/analysis/dnb-overlay")
def analysis_dnb_overlay() -> dict[str, Any]:
    """Return the NAS-backed original NOAA-21 DNB overlay metadata."""
    root = _quality_root() / "data/overlays"
    metadata_path = root / "original_dnb_range.json"
    image_path = root / "original_dnb_range.png"
    if not metadata_path.is_file() or not image_path.is_file():
        raise HTTPException(status_code=404, detail="Original DNB overlay has not been generated")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["url"] = "/exports/original_dnb_range.png"
    metadata["metadata_url"] = "/exports/original_dnb_range.json"
    metadata["geotiff_url"] = "/exports/original_dnb_range.tif"
    return metadata


@app.get("/analysis/dnb-basemap", dependencies=[Depends(cache_for(120))])
def analysis_dnb_basemap() -> dict[str, Any]:
    """Return the night-light basemap built from VIIRS DNB radiance."""
    comp_png = PROJECT_ROOT / "outputs/pngs/merged.png"
    comp_tif = PROJECT_ROOT / "outputs/composites/vnl_stable_lights_avg.tif"
    if comp_png.is_file() or comp_tif.is_file():
        return {
            "name": "VIIRS NOAA-20 + NOAA-21 Multi-Night Stabilized Composite",
            "night_id": "range",
            "bounds": [67.5, 5.5, 98.5, 38.0],
            "crs": "EPSG:4326",
            "satellites": ["NOAA-20", "NOAA-21"],
            "quality_filtered": True,
            "projection_version": QUALITY_VERSION,
            "url": "/api/v1/intensity/dnb/merged.png",
            "geotiff_url": "/outputs/composites/vnl_stable_lights_avg.tif"
        }
    root = _quality_root() / "data/overlays"
    metadata_path = root / "night_light_basemap.json"
    image_path = root / "night_light_basemap.png"
    if not metadata_path.is_file() or not image_path.is_file():
        raise HTTPException(status_code=404, detail="DNB night-light basemap has not been generated")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["projection_version"] = QUALITY_VERSION
    metadata["url"] = "/exports/night_light_basemap.png"
    metadata["metadata_url"] = "/exports/night_light_basemap.json"
    metadata["geotiff_url"] = "/exports/original_dnb_range.tif"
    return metadata


def _daily_dnb_metadata(night_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", night_id):
        raise HTTPException(status_code=400, detail="night_id must be YYYY-MM-DD")
    if night_id not in _available_dnb_dates():
        raise HTTPException(status_code=404, detail="No quality-accepted observations for this date")
    root = _quality_root() / "data/overlays/daily" / night_id
    metadata_path = root / "night_light_basemap.json"
    image_path = root / "night_light_basemap.png"
    if metadata_path.is_file() and image_path.is_file():
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        metadata["projection_version"] = QUALITY_VERSION
        metadata["url"] = f"/api/v1/intensity/dnb/{night_id}.png"
        metadata["metadata_url"] = f"/exports/daily/{night_id}/night_light_basemap.json"
        metadata["geotiff_url"] = f"/exports/daily/{night_id}/original_dnb_range.tif"
        return metadata

    parts = night_id.split("-")
    date_clean = "".join(parts)
    p21 = PROJECT_ROOT / "outputs/nightly" / parts[0] / parts[1] / f"vnl_noaa21_{date_clean}_radiance.tif"
    p20 = PROJECT_ROOT / "outputs/nightly" / parts[0] / parts[1] / f"vnl_noaa20_{date_clean}_radiance.tif"
    tif_path = p21 if _nonempty_file(p21) else p20
    sat = "NOAA-21" if "noaa21" in tif_path.name else "NOAA-20"
    return {
        "name": f"{sat} DNB radiance night-light basemap · {night_id}",
        "night_id": night_id,
        "bounds": [67.5, 5.5, 98.5, 38.0],
        "crs": "EPSG:4326",
        "satellites": [sat],
        "quality_filtered": True,
        "projection_version": QUALITY_VERSION,
        "url": f"/api/v1/intensity/dnb/{night_id}.png",
        "geotiff_url": f"/outputs/nightly/{parts[0]}/{parts[1]}/{tif_path.name}"
    }


@app.get("/analysis/quality-report")
def analysis_quality_report(night_id: str | None = None) -> dict[str, Any]:
    report = _quality_report()
    records = [r for r in report["granules"] if night_id is None or r["night_id"] == night_id]
    reasons = {name: sum(r.get("rejected_by_reason", {}).get(name, 0) for r in records) for name in report["rejection_flags"]}
    return {"quality_version": QUALITY_VERSION, "night_id": night_id, "rejected_by_reason": reasons,
            "applied_filters": report.get("applied_filters", {}),
            "accepted_source_observations": sum(r["accepted"] for r in records),
            "available_dates": report["available_dates"], "excluded_dates": report["excluded_dates"],
            "note": "Reason counts can overlap. Source-pixel rejection masks are retained on disk; rejected observations are excluded before radiance classification."}


@app.get("/analysis/dnb-basemap/daily", dependencies=[Depends(heavy_slot), Depends(cache_for(120))])
def analysis_dnb_basemap_daily() -> dict[str, Any]:
    """Return the available daily NOAA-21 DNB basemaps."""
    nights = []
    for night_id in _available_dnb_dates():
        try:
            nights.append(_daily_dnb_metadata(night_id))
        except Exception:
            pass
    return {"nights": nights}


@app.get("/analysis/dnb-basemap/daily/{night_id}")
def analysis_dnb_basemap_day(night_id: str) -> dict[str, Any]:
    """Return one daily NOAA-21 DNB basemap metadata record."""
    return _daily_dnb_metadata(night_id)


def _inspection_folder(night_id: str, raw: bool = False) -> Path:
    if night_id != "range" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", night_id):
        raise HTTPException(status_code=400, detail="night_id must be YYYY-MM-DD or range")
    if raw:
        root = output_root(config()) / "data/overlays"
        return root if night_id == "range" else root / "daily" / night_id
    root = _quality_root() / "data/quality_layers"
    return root / "range" if night_id == "range" else root / "daily" / night_id


@app.get("/analysis/inspection-layers", dependencies=[Depends(cache_for(120))])
def analysis_inspection_dates() -> dict[str, Any]:
    """Keep rejected dates inspectable without adding them to accepted timelines."""
    report = _quality_report()
    clean = set(_available_dnb_dates())
    dates = sorted({record["night_id"] for record in report["granules"]})
    return {"nights": [{"night_id":night,
                        "raw_available":(_inspection_folder(night,True)/"night_light_basemap.png").is_file(),
                        "clean_available":night in clean,
                        "masks_available":(_inspection_folder(night)/"metadata.json").is_file()}
                       for night in dates],
            "note":"All source dates are inspectable. Economic Boom playback includes only accepted observations in its bbox."}


@app.get("/analysis/inspection-layers/{night_id}")
def analysis_inspection_layers(night_id: str) -> dict[str, Any]:
    raw_root, mask_root = _inspection_folder(night_id,True), _inspection_folder(night_id)
    result: dict[str, Any] = {"night_id":night_id,"raw_dnb":None,"cloud":None,"noise":None,
                              "clean_available":night_id == "range" or night_id in _available_dnb_dates()}
    if (raw_root/"night_light_basemap.json").is_file() and (raw_root/"night_light_basemap.png").is_file():
        metadata = json.loads((raw_root/"night_light_basemap.json").read_text())
        metadata.update(night_id=night_id, quality_filtered=False,
                        url=f"/exports/inspection/{night_id}/raw_dnb.png",
                        geotiff_url=f"/exports/inspection/{night_id}/raw_dnb.tif")
        result["raw_dnb"] = metadata
    if (mask_root/"metadata.json").is_file():
        metadata = json.loads((mask_root/"metadata.json").read_text())
        result.update(legend=metadata["legend"],note=metadata["note"],rejected_by_reason=metadata["rejected_by_reason"])
        for kind in ("cloud","noise"):
            result[kind] = dict(metadata,url=f"/exports/inspection/{night_id}/{kind}_mask.png",
                                geotiff_url=f"/exports/inspection/{night_id}/quality_flags.tif")
    else:
        result["note"] = "Rejection inspection masks are not available for this date. This does not mean clear sky."
    from .cloud_confidence import cloud_root
    folder = cloud_root(config()) / ("range" if night_id == "range" else f"daily/{night_id}")
    if (folder / "metadata.json").is_file():
        metadata = json.loads((folder / "metadata.json").read_text())
        result["cloud"] = dict(metadata, url=f"/exports/inspection/{night_id}/cloud_classes.png",
                               geotiff_url=f"/exports/inspection/{night_id}/cloud_classes.tif")
        result["cloud_legend"] = metadata["legend"]
    from .qa_fractions import qa_root
    folder = qa_root(config()) / ("range" if night_id == "range" else f"daily/{night_id}")
    result["qa"] = None
    if (folder / "metadata.json").is_file():
        metadata = json.loads((folder / "metadata.json").read_text())
        for name, category in metadata["categories"].items():
            category["url"] = f"/exports/inspection/{night_id}/qa_{name}.png"
        result["qa"] = dict(metadata, geotiff_url=f"/exports/inspection/{night_id}/qa_counts.tif")
    return result


@app.get("/analysis/qa-fractions/{night_id}/cell")
def analysis_qa_cell(night_id: str, lon: float = Query(..., ge=-180, le=180),
                     lat: float = Query(..., ge=-90, le=90)) -> dict[str, Any]:
    import rasterio
    from rasterio.warp import transform
    from .qa_fractions import qa_root, CATEGORIES
    _inspection_folder(night_id)
    path = qa_root(config()) / ("range" if night_id == "range" else f"daily/{night_id}") / "qa_counts.tif"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="QA fractions are not available for this date")
    with rasterio.open(path) as ds:
        xs, ys = transform("EPSG:4326", ds.crs, [lon], [lat])
        counts = next(ds.sample([(xs[0], ys[0])]))
    total = int(counts[0])
    return {"night_id": night_id, "observations": total, "categories": {
        name: {"label": category["label"], "affected_observations": int(counts[band]),
               "affected_percent": 100 * int(counts[band]) / total if total else None}
        for band, (name, category) in enumerate(CATEGORIES.items(), 1)}}


@app.get("/exports/inspection/{night_id}/{name}")
def inspection_export(night_id: str, name: str) -> FileResponse:
    raw = {"raw_dnb.png":"night_light_basemap.png","raw_dnb.tif":"original_dnb_range.tif"}
    masks = {"cloud_mask.png","noise_mask.png","quality_flags.tif"}
    if name in raw:
        path = _inspection_folder(night_id,True)/raw[name]
    elif name in masks:
        path = _inspection_folder(night_id)/name
    elif name in {"cloud_classes.png", "cloud_classes.tif"}:
        from .cloud_confidence import cloud_root
        _inspection_folder(night_id)  # Validate the date before constructing paths.
        path = cloud_root(config()) / ("range" if night_id == "range" else f"daily/{night_id}") / name
    elif name in {"qa_counts.tif", "qa_instrument.png", "qa_moon.png", "qa_geometry.png", "qa_threshold.png", "qa_metadata.png"}:
        from .qa_fractions import qa_root
        _inspection_folder(night_id)
        path = qa_root(config()) / ("range" if night_id == "range" else f"daily/{night_id}") / name
    else:
        raise HTTPException(status_code=404,detail="Unknown inspection export")
    if not path.is_file():
        raise HTTPException(status_code=404,detail="Inspection layer is not available for this date")
    return FileResponse(path,filename=name)


def _candidate_manifests(night_id: str) -> list[tuple[Path, dict[str, Any]]]:
    from .light_candidates import candidate_root, VERSION
    if night_id != "range" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", night_id):
        raise HTTPException(status_code=400, detail="night_id must be YYYY-MM-DD or range")
    root = candidate_root(config())
    paths = sorted(root.glob("????-??-??/manifest.json")) if night_id == "range" else [root / night_id / "manifest.json"]
    result = []
    for path in paths:
        if path.is_file():
            manifest = json.loads(path.read_text())
            if manifest.get("status") == "COMPLETE" and manifest.get("version") == VERSION:
                result.append((path.parent, manifest))
    return result


@app.get("/analysis/light-candidates")
def analysis_candidate_dates() -> dict[str, Any]:
    from .cloud_confidence import POLICY_NOTE
    nights = []
    for folder, m in _candidate_manifests("range"):
        path = folder / "map.parquet"
        counts = _screened_candidate_counts(str(path), path.stat().st_mtime_ns) if path.is_file() else {}
        nights.append({"night_id": m["night_id"], "observations": sum(counts.values()), "counts": counts,
                       "threshold_nW": m["threshold_nW"], "archived_observations": m["observations"]})
    return {"nights": nights, "cloud_policy": "clear_or_probably_clear", "note": POLICY_NOTE}


@lru_cache(maxsize=128)
def _screened_candidate_counts(path: str, modified: int):
    import polars as pl
    from .light_candidates import STATUSES
    frame = pl.scan_parquet(path).filter(pl.col("cloud_confidence").is_in([2, 3])).group_by("status").agg(pl.col("observations").sum()).collect()
    counts = {name: 0 for name in STATUSES.values()}
    for code, n in frame.iter_rows(): counts[STATUSES[code]] = n
    return counts


def _candidate_query(night_id, bbox, status, brightness, native=False, cloud_policy="clear_or_probably_clear"):
    import polars as pl
    from .light_candidates import STATUSES
    from .cloud_confidence import POLICIES
    if cloud_policy not in POLICIES:
        raise HTTPException(status_code=400, detail="Unknown cloud screening policy")
    if status != "all" and status not in STATUSES.values():
        raise HTTPException(status_code=400, detail="Unknown candidate status")
    if brightness not in {"all", "low", "average", "high"}:
        raise HTTPException(status_code=400, detail="Unknown brightness class")
    bounds = None
    if bbox:
        try:
            bounds = [float(v) for v in bbox.split(",")]
            if len(bounds) != 4 or not all(math.isfinite(v) for v in bounds) or not (-180 <= bounds[0] < bounds[2] <= 180 and -90 <= bounds[1] < bounds[3] <= 90):
                raise ValueError()
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="bbox must be west,south,east,north")
    manifests = _candidate_manifests(night_id)
    paths = []
    for folder, manifest in manifests:
        if native:
            paths.extend(folder / r["path"] for r in manifest["granules"] if r.get("path"))
        elif (folder / "map.parquet").is_file():
            paths.append(folder / "map.parquet")
    if not paths:
        return None, manifests
    frame = pl.scan_parquet(paths)
    # This uses the native observation's geolocated cloud confidence, not
    # radiance brightness or the displayed cloud cell's aggregate color.
    frame = frame.filter(pl.col("cloud_confidence").is_in(POLICIES[cloud_policy]))
    if bounds:
        west, south, east, north = bounds
        frame = frame.filter(pl.col("lon").is_between(west, east) & pl.col("lat").is_between(south, north))
    if status != "all":
        code = next(k for k, name in STATUSES.items() if name == status)
        frame = frame.filter(pl.col("status") == code)
    if brightness != "all":
        frame = frame.filter(pl.col("brightness") == brightness)
    return frame, manifests


def _candidate_rows(frame):
    from .light_candidates import STATUSES, CLOUD_CONFIDENCE
    from .observation_quality import REJECTION_FLAGS
    rows = []
    for row in frame.iter_rows(named=True):
        row = {k: _json_safe(v) for k, v in row.items()}
        row["status"] = STATUSES[row["status"]]
        row["cloud_label"] = CLOUD_CONFIDENCE.get(row["cloud_confidence"], "Unknown / unmatched")
        row["qa_reasons"] = [name for name, bit in REJECTION_FLAGS.items() if row["rejection_flags"] & bit]
        row["dnb_qa_reasons"] = [name for bit, name in ((1, "Substitute calibration"), (8, "Temperature not nominal"), (16, "Stray light")) if row["qa_flags"] & bit]
        row["download_url"] = f"/exports/light-candidates/{row['night_id']}/{row['satellite']}/{row['match_key']}.parquet"
        rows.append(row)
    return rows


@app.get("/analysis/light-candidates/{night_id}")
def analysis_light_candidates(night_id: str, bbox: str | None = None, status: str = "all",
                              brightness: str = "all", limit: int = Query(6000, ge=1, le=12000),
                              cloud_policy: str = "clear_or_probably_clear") -> dict[str, Any]:
    import numpy as np
    import polars as pl
    from .light_candidates import STATUSES, RESOLUTION
    from .cloud_confidence import POLICY_NOTE
    query, manifests = _candidate_query(night_id, bbox, status, brightness, cloud_policy=cloud_policy)
    frame = query.collect() if query is not None else pl.DataFrame()
    counts = {name: 0 for name in STATUSES.values()}
    if frame.height:
        for code, observations in frame.group_by("status").agg(pl.col("observations").sum()).iter_rows():
            counts[STATUSES[code]] = observations
    # Balance statuses/classes and space so cloud-affected candidates are not
    # hidden behind the far more numerous accepted or moonlit observations.
    samples = []
    groups = frame.partition_by(["status", "brightness"]) if frame.height else []
    allowance = max(1, limit // max(1, len(groups)))
    for group in groups:
        group = group.sort(["night_id", "display_cell"])
        indices = np.linspace(0, group.height - 1, min(allowance, group.height), dtype=int)
        samples.append(group[indices])
    sampled = pl.concat(samples).head(limit) if samples else pl.DataFrame()
    return {"night_id": night_id, "available": bool(manifests), "source": "unverified_dnb_candidates",
            "observations": sum(counts.values()), "counts": counts, "summary_cells": frame.height,
            "displayed": sampled.height, "rows": _candidate_rows(sampled), "note": POLICY_NOTE, "cloud_policy": cloud_policy,
            "available_dates": [m["night_id"] for _, m in manifests],
            "display_resolution_deg": RESOLUTION, "bbox_counts": "Counts refer to summaries whose measured peak is inside the bbox; use native observations for exact bbox counts."}


@app.get("/analysis/light-candidates/{night_id}/observations")
def analysis_candidate_observations(night_id: str, bbox: str | None = None, status: str = "all",
                                    brightness: str = "all", limit: int = Query(200, ge=1, le=2000),
                                    offset: int = Query(0, ge=0), cloud_policy: str = "clear_or_probably_clear") -> dict[str, Any]:
    import polars as pl
    from .cloud_confidence import POLICY_NOTE
    query, manifests = _candidate_query(night_id, bbox, status, brightness, native=True, cloud_policy=cloud_policy)
    total = query.select(pl.len()).collect().item() if query is not None else 0
    rows = query.slice(offset, limit).collect() if total else pl.DataFrame()
    return {"night_id": night_id, "available": bool(manifests), "total": total, "offset": offset,
            "rows": _candidate_rows(rows), "note": POLICY_NOTE, "cloud_policy": cloud_policy}


@app.get("/exports/light-candidates/{night_id}/{satellite}/{filename}")
def candidate_export(night_id: str, satellite: str, filename: str) -> FileResponse:
    if night_id == "range":
        raise HTTPException(status_code=404, detail="Choose a source date")
    for folder, manifest in _candidate_manifests(night_id):
        for record in manifest["granules"]:
            if record.get("path") and record["satellite"] == satellite and filename == record["match_key"] + ".parquet":
                path = folder / record["path"]
                if path.is_file():
                    return FileResponse(path, filename=filename)
    raise HTTPException(status_code=404, detail="Candidate source not available")


@app.get("/analysis/border-light", dependencies=[Depends(heavy_slot)])
def analysis_border_light(
    night_id: str,
    buffer_km: float | None = Query(None, ge=0.5, le=50.0),
) -> dict[str, Any]:
    """Return every positive-radiance P5 pixel in the outer neighboring border corridor (Pakistan, China/Tibet, Afghanistan, Nepal, Bhutan, Myanmar, Bangladesh; outside India only)."""
    import numpy as np
    from netCDF4 import Dataset

    cfg = config()
    configured_buffer = float(cfg.get("border_light", {}).get("buffer_km", 5.0))
    if buffer_km is not None and isinstance(buffer_km, (int, float, str)):
        try:
            corridor_km = float(buffer_km)
        except (ValueError, TypeError):
            corridor_km = configured_buffer
    else:
        corridor_km = configured_buffer

    path = _border_night_path(night_id)
    with Dataset(str(path), "r") as dataset:
        required = ("row", "col", "lon", "lat", "rad_nW", "cloud_clear_frac", "below_noise_floor", "edge_flag", "quality_flag")
        missing = [name for name in required if name not in dataset.variables]
        if missing:
            raise HTTPException(status_code=500, detail=f"Processed grid is missing required variables: {missing}")
        row = np.asarray(dataset.variables["row"][:], dtype=np.int64)
        col = np.asarray(dataset.variables["col"][:], dtype=np.int64)
        lon = np.asarray(dataset.variables["lon"][:], dtype=np.float64)
        lat = np.asarray(dataset.variables["lat"][:], dtype=np.float64)
        radiance = np.asarray(dataset.variables["rad_nW"][:], dtype=np.float64)
        clear = np.asarray(dataset.variables["cloud_clear_frac"][:], dtype=np.float64)
        below_noise = np.asarray(dataset.variables["below_noise_floor"][:], dtype=np.int8)
        edge = np.asarray(dataset.variables["edge_flag"][:], dtype=np.int8)
        quality = np.asarray(dataset.variables["quality_flag"][:])
        origin_lon = float(getattr(dataset, "grid_origin_lon"))
        origin_lat = float(getattr(dataset, "grid_origin_lat"))
        resolution = float(getattr(dataset, "grid_resolution_deg"))
        min_row, min_col, outer_country_grid = _outer_neighbor_border_mask(corridor_km, origin_lon, origin_lat, resolution)

    local_row = row - min_row
    local_col = col - min_col
    in_window = (local_row >= 0) & (local_row < outer_country_grid.shape[0]) & (local_col >= 0) & (local_col < outer_country_grid.shape[1])
    country_ids = np.zeros(row.shape, dtype=np.uint8)
    valid_window = np.flatnonzero(in_window)
    country_ids[valid_window] = outer_country_grid[local_row[valid_window], local_col[valid_window]]
    border = country_ids > 0

    breaks = _map_radiance_breaks()
    selected = border & np.isfinite(radiance) & (radiance >= breaks["noise_min"]) & (quality == 1) & (below_noise == 0) & (clear >= 1.0)
    indices = np.flatnonzero(selected)
    country_names = [NEIGHBOR_COUNTRIES[i]["name"] for i in range(1, 8)]
    if indices.size == 0:
        return {
            "night_id": night_id,
            "buffer_km": corridor_km,
            "scope": "outer_border",
            "countries": country_names,
            "source": str(path),
            "count": 0,
            "total_observed_pixels": int(radiance.size),
            "border_pixel_count": 0,
            "rows": [],
            "country_counts": {name: 0 for name in country_names},
            "country_summary": {name: {"count": 0, "low": 0, "average": 0, "high": 0, "mean_rad": 0.0, "max_rad": 0.0} for name in country_names},
            "radiance_breaks": {**breaks, "average_max": breaks["high_min"]},
            "classification_method": "fixed_radiance",
            "note": "Outer border light strictly outside India across 7 neighboring countries (Pakistan, China / Tibet, Afghanistan, Nepal, Bhutan, Myanmar, Bangladesh).",
        }

    rows: list[dict[str, Any]] = []
    country_counts: dict[str, int] = {name: 0 for name in country_names}
    for index in indices:
        value = float(radiance[index])
        if value < breaks["low_max"]:
            brightness = "low"
        elif value < breaks["high_min"]:
            brightness = "average"
        else:
            brightness = "high"
        cid = int(country_ids[index])
        cinfo = NEIGHBOR_COUNTRIES.get(cid, {"name": "Neighbor", "code": ""})
        cname = cinfo["name"]
        country_counts[cname] = country_counts.get(cname, 0) + 1
        rows.append({
            "night_id": night_id,
            "cell_id": int(index),
            "row": int(row[index]),
            "col": int(col[index]),
            "lon": float(lon[index]),
            "lat": float(lat[index]),
            "country": cname,
            "country_code": cinfo["code"],
            "rad_nW": value,
            "log10_rad": float(math.log10(value)),
            "brightness": brightness,
            "cloud_clear_frac": _json_safe(float(clear[index])),
            "below_noise_floor": int(below_noise[index]),
            "edge_flag": int(edge[index]),
            "quality_flag": _json_safe(quality[index]),
        })

    country_summary = {}
    for cid, cinfo in NEIGHBOR_COUNTRIES.items():
        cname = cinfo["name"]
        c_rows = [r for r in rows if r["country"] == cname]
        c_rads = [r["rad_nW"] for r in c_rows]
        country_summary[cname] = {
            "count": len(c_rows),
            "code": cinfo["code"],
            "low": sum(1 for r in c_rows if r["brightness"] == "low"),
            "average": sum(1 for r in c_rows if r["brightness"] == "average"),
            "high": sum(1 for r in c_rows if r["brightness"] == "high"),
            "mean_rad": float(np.mean(c_rads)) if c_rads else 0.0,
            "max_rad": float(np.max(c_rads)) if c_rads else 0.0,
        }

    return {
        "night_id": night_id,
        "buffer_km": corridor_km,
        "scope": "outer_border",
        "countries": country_names,
        "source": str(path),
        "count": len(rows),
        "total_observed_pixels": int(radiance.size),
        "border_pixel_count": int(len(rows)),
        "country_counts": country_counts,
        "country_summary": country_summary,
        "radiance_breaks": {**breaks, "average_max": breaks["high_min"]},
        "classification_method": "fixed_radiance",
        "rows": rows,
        "note": "Outer border light strictly outside India across 7 neighboring countries (Pakistan, China / Tibet, Afghanistan, Nepal, Bhutan, Myanmar, Bangladesh) within the configured corridor.",
    }


@app.get("/manifest")
def manifest() -> dict[str, Any]:
    result: dict[str, Any] = {}
    root = output_root(config())
    for name in ("pairing_manifest.csv", "plan.json", "products_verified.json"):
        path = root / "manifests" / name
        if path.is_file():
            result[name] = path.read_text(encoding="utf-8") if path.suffix == ".csv" else json.loads(path.read_text(encoding="utf-8"))
    return result


@app.get("/exports/daily/{night_id}/{name}")
def daily_export_file(night_id: str, name: str) -> FileResponse:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", night_id):
        raise HTTPException(status_code=400, detail="night_id must be YYYY-MM-DD")
    if night_id not in _available_dnb_dates():
        raise HTTPException(status_code=404, detail="No quality-accepted observations for this date")
    allowed_names = {
        "night_light_basemap.png",
        "night_light_basemap.json",
        "original_dnb_range.png",
        "original_dnb_range.tif",
    }
    if name not in allowed_names:
        raise HTTPException(status_code=404, detail="Daily export is not available")
    path = _quality_root() / "data/overlays/daily" / night_id / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Daily export is not available")
    return FileResponse(path, filename=path.name)


@app.get("/exports/{name}")
def export_file(name: str) -> FileResponse:
    root = output_root(config())
    quality = _quality_root()
    allowed = {
        "patches.gpkg": root / "data/patterns/patches.gpkg",
        "metrics_by_threshold.csv": root / "data/patterns/metrics_by_threshold.csv",
        "hotspots.tif": root / "data/patterns/hotspots.tif",
        "radial_profiles.csv": root / "data/patterns/radial_profiles.csv",
        "range_composite.parquet": quality / "data/tables/range_composite.parquet",
        "night_summary.csv": quality / "data/tables/night_summary.csv",
        "original_dnb_range.png": quality / "data/overlays/original_dnb_range.png",
        "original_dnb_range.tif": quality / "data/overlays/original_dnb_range.tif",
        "original_dnb_range.json": quality / "data/overlays/original_dnb_range.json",
        "night_light_basemap.png": quality / "data/overlays/night_light_basemap.png",
        "night_light_basemap.json": quality / "data/overlays/night_light_basemap.json",
        "growth_manifest.json": root / "data/growth/growth_manifest.json",
        "calibration_report.json": root / "data/growth/calibration_report.json",
        "threshold_validation.json": root / "data/growth/threshold_validation.json",
        "growth_slope_nW_per_year.tif": root / "data/growth/trend/slope_nW_per_year.tif",
        "growth_yoy_difference_nW.tif": root / "data/growth/trend/yoy_difference_nW.tif",
        "growth_pct_change.tif": root / "data/growth/trend/pct_change.tif",
        "growth_class.tif": root / "data/growth/trend/growth_class.tif",
        "growth_transition_up.tif": root / "data/growth/trend/transition_up.tif",
    }
    path = allowed.get(name)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="Export is not available")
    return FileResponse(path, filename=path.name)


@app.get("/config")
def get_config() -> dict[str, Any]:
    return config()


@app.put("/config")
def update_thresholds(request: ThresholdUpdate) -> dict[str, Any]:
    import math
    import yaml

    if any(not math.isfinite(value) for value in request.thresholds_log10):
        raise HTTPException(status_code=400, detail="thresholds must be finite numbers")
    path = CONFIG_PATH
    parsed = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    parsed["thresholds_log10"] = request.thresholds_log10
    path.write_text(yaml.safe_dump(parsed, sort_keys=False), encoding="utf-8")
    return {"status": "updated", "thresholds_log10": request.thresholds_log10}


# =========================================================================
# VIIRS India Master Specification Endpoints (Maritime, Analytics & QA)
# =========================================================================

@app.get("/api/v1/maritime/eez")
def maritime_eez() -> dict[str, Any]:
    from . import maritime
    return maritime.get_eez_summary()


@app.get("/api/v1/maritime/mpa")
def maritime_mpa() -> dict[str, Any]:
    from . import maritime
    return maritime.get_mpa_summary()


@app.get("/api/v1/maritime/vessels")
def maritime_vessels(query: str = Query(default="india", min_length=1)) -> dict[str, Any]:
    from . import maritime
    return maritime.search_gfw_vessels(query=query)


@app.get("/api/v1/maritime/ais-live")
def maritime_ais_live() -> dict[str, Any]:
    from . import ais_stream
    return ais_stream.refresh()


@app.get("/api/v1/maritime/lit-vs-ais", dependencies=[Depends(heavy_slot)])
def maritime_lit_vs_ais(date: str = Query(pattern=r"^\d{4}-\d{2}-\d{2}$"), threshold: float = Query(default=5.0, ge=1.0, le=200.0)) -> dict[str, Any]:
    from . import maritime_lights
    return maritime_lights.lit_vs_ais(date, threshold)


class AoiTimelineRequest(BaseModel):
    geometry: dict[str, Any]
    start_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


@app.get("/api/v1/aoi/dates")
def aoi_available_dates() -> dict[str, Any]:
    """Return all sorted nightly dates available for AOI temporal analysis."""
    from . import aoi_timeline
    dates = [d for d, _ in aoi_timeline._nights()]
    return {"dates": dates, "total": len(dates)}


@app.post("/api/v1/aoi/intensity-timeline", dependencies=[Depends(heavy_slot)])
def aoi_intensity_timeline(req: AoiTimelineRequest) -> dict[str, Any]:
    from . import aoi_timeline
    return aoi_timeline.timeline(req.geometry, start_date=req.start_date, end_date=req.end_date)


class AoiPixelRequest(BaseModel):
    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)
    start_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


@app.post("/api/v1/aoi/pixel-timeline", dependencies=[Depends(heavy_slot)])
def aoi_pixel_timeline(req: AoiPixelRequest) -> dict[str, Any]:
    from . import aoi_timeline
    return aoi_timeline.pixel_timeline(req.lat, req.lon, start_date=req.start_date, end_date=req.end_date)


class AoiFrameRequest(BaseModel):
    geometry: dict[str, Any]
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


@app.post("/api/v1/aoi/dnb-frame", dependencies=[Depends(heavy_slot)])
def aoi_dnb_frame(req: AoiFrameRequest):
    from fastapi.responses import Response
    from . import aoi_timeline
    try:
        png, (s, w, n, e) = aoi_timeline.dnb_frame(req.geometry, req.date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return Response(png, media_type="image/png", headers={"X-Bounds": f"{s},{w},{n},{e}", "Cache-Control": "no-store"})


@app.get("/api/v1/change/region-alerts", dependencies=[Depends(cache_for(60))])
def get_region_change_alerts() -> dict[str, Any]:
    """Light-change alerts for the 20 monitored regions (written by tools/region_change_alerts.py)."""
    path = PROJECT_ROOT / "outputs/change/region_alerts.json"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="No alert file yet - run tools/region_change_alerts.py")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Alert file unreadable: {exc}")


@app.get("/api/v1/change/moonlit-nights", dependencies=[Depends(cache_for(60))])
def get_moonlit_nights() -> dict[str, Any]:
    """Region-nights where the whole box is washed out by moonlight (flagged, not analysed); written by tools/region_change_alerts.py."""
    path = PROJECT_ROOT / "outputs/change/moonlit_nights.json"
    if not path.is_file():
        return {"rule": None, "regions": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Moonlit file unreadable: {exc}")


@app.post("/api/v1/aoi/raw-timeline", dependencies=[Depends(heavy_slot)])
def aoi_raw_timeline(req: AoiTimelineRequest) -> dict[str, Any]:
    """Per-night statistics of the RAW (unfiltered) DNB inside the geometry's bbox - every night, nothing dropped."""
    from shapely.geometry import shape
    from . import aoi_timeline, raw_dnb
    minx, miny, maxx, maxy = shape(req.geometry).bounds
    if maxx - minx > 6.0 or maxy - miny > 6.0:
        raise HTTPException(status_code=400, detail="Raw DNB view is limited to region boxes under 6 degrees")
    dates = [
        d for d, _ in aoi_timeline._nights()
        if (not req.start_date or d >= req.start_date) and (not req.end_date or d <= req.end_date)
    ]
    rows = raw_dnb.raw_timeline((miny, minx, maxy, maxx), dates)
    km2 = (maxx - minx) * 111.32 * (maxy - miny) * 111.32 * __import__("math").cos(__import__("math").radians((miny + maxy) / 2))
    return {"status": "success", "raw": True, "nights": rows, "approx_area_km2": round(km2, 1), "observed_known": True, "min_observed": 0,
            "note": "RAW DNB: every pixel of every overlapping granule, no cloud / moon / solar / quality filtering."}


@app.post("/api/v1/aoi/raw-dnb-frame", dependencies=[Depends(heavy_slot)])
def aoi_raw_dnb_frame(req: AoiFrameRequest):
    """RAW (unprocessed) DNB for one night inside the bbox of the geometry."""
    from fastapi.responses import Response
    from shapely.geometry import shape
    from . import raw_dnb
    minx, miny, maxx, maxy = shape(req.geometry).bounds
    if maxx - minx > 6.0 or maxy - miny > 6.0:
        raise HTTPException(status_code=400, detail="Raw DNB view is limited to region boxes under 6 degrees")
    out = raw_dnb.raw_frame((miny, minx, maxy, maxx), req.date)
    if out is None:
        raise HTTPException(status_code=404, detail="No raw DNB granule covers this region on this night")
    png, (s, w, n, e) = out
    return Response(png, media_type="image/png", headers={"X-Bounds": f"{s},{w},{n},{e}", "Cache-Control": "no-store"})


@app.post("/api/v1/aoi/thick-cloud-frame", dependencies=[Depends(heavy_slot)])
def aoi_thick_cloud_frame(req: AoiFrameRequest):
    """Thick-cloud overlay (cloud class 0) for one night inside the bbox of the geometry; built by tools/build_region_thick_cloud.py."""
    from fastapi.responses import Response
    from shapely.geometry import shape
    from . import raw_dnb
    minx, miny, maxx, maxy = shape(req.geometry).bounds
    if maxx - minx > 6.0 or maxy - miny > 6.0:
        raise HTTPException(status_code=400, detail="Thick-cloud layer is limited to region boxes under 6 degrees")
    f = raw_dnb.CACHE / f"{raw_dnb._key((miny, minx, maxy, maxx), req.date)}_thick.png"
    if not f.is_file():
        raise HTTPException(status_code=404, detail="No thick-cloud layer built for this region and night")
    return Response(f.read_bytes(), media_type="image/png", headers={"X-Bounds": f"{miny},{minx},{maxy},{maxx}", "Cache-Control": "no-store"})


class AoiExportImageRequest(BaseModel):
    geometry: dict[str, Any]
    date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    mode: str = Field(default="raw", pattern=r"^(raw|processed)$")
    format: str = Field(default="png", pattern=r"^(png|jpeg|jpg)$")
    basemap_style: str = Field(default="dark-preview", pattern=r"^(dark-preview|basic-preview)$")
    region_name: str = Field(default="AOI Region", max_length=120)


@app.get("/api/v1/aoi/acquisition")
def aoi_acquisition(date: str = Query(pattern=r"^\d{4}-\d{2}-\d{2}$"), west: float = Query(), south: float = Query(), east: float = Query(), north: float = Query()):
    """Satellite passes (IST + UTC) that covered a region box on a night, from data/manifest.csv."""
    from . import aoi_timeline
    info = aoi_timeline.acquisition_info((south, west, north, east), date)
    info["lines"] = aoi_timeline.acquisition_lines(info)
    return info


@app.post("/api/v1/aoi/export-image", dependencies=[Depends(heavy_slot)])
def aoi_export_image(req: AoiExportImageRequest):
    """Export active AOI/BBOX map + DNB nightlight frame + outline as downloadable PNG or JPEG."""
    from fastapi.responses import Response
    from . import aoi_timeline
    try:
        data, mime, filename = aoi_timeline.export_bbox_image(
            req.geometry,
            date=req.date,
            mode=req.mode,
            fmt=req.format,
            basemap_style=req.basemap_style,
            region_name=req.region_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return Response(
        data,
        media_type=mime,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/v1/maritime/fishing-bans")
def maritime_fishing_bans() -> dict[str, Any]:
    from . import maritime
    return maritime.get_fishing_ban_status()


@app.get("/api/v1/analysis/timeseries")
def analysis_timeseries(region: str = Query(default="Maharashtra")) -> dict[str, Any]:
    from . import analytics
    return analytics.get_timeseries_data(region=region)


@app.get("/api/v1/analysis/change")
def analysis_change() -> dict[str, Any]:
    from . import analytics
    return analytics.get_change_detection_data()


@app.get("/api/v1/analysis/outages")
def analysis_outages() -> dict[str, Any]:
    from . import analytics
    return analytics.get_power_outage_events()


@app.get("/api/v1/analysis/flares")
def analysis_flares() -> dict[str, Any]:
    from . import analytics
    return analytics.get_fire_flare_catalog()


@app.get("/api/v1/analysis/electrification")
def analysis_electrification() -> dict[str, Any]:
    from . import analytics
    return analytics.get_electrification_metrics()


@app.get("/api/v1/analysis/calibration")
def analysis_calibration() -> dict[str, Any]:
    from . import analytics
    return analytics.get_calibration_qa()


def _extract_clusters_from_tif(tif_path: Path, resolution_deg: float = 0.08, decimation: int = 6):
    import rasterio
    import polars as pl
    import numpy as np

    with rasterio.open(tif_path) as src:
        h, w = src.height // decimation, src.width // decimation
        data = src.read(1, out_shape=(h, w), resampling=rasterio.enums.Resampling.nearest)
        transform = src.transform * src.transform.scale(decimation, decimation)
        finite = np.isfinite(data) & (data >= 0.5)
        rows, cols = np.nonzero(finite)
        if len(rows) == 0:
            return {
                "low": {"count": 0, "cluster_count": 0, "clusters": []},
                "average": {"count": 0, "cluster_count": 0, "clusters": []},
                "high": {"count": 0, "cluster_count": 0, "clusters": []}
            }, 0, 0.0, 0.0, 0.0, [float(src.bounds.bottom), float(src.bounds.left), float(src.bounds.top), float(src.bounds.right)]
        rad = data[rows, cols]
        lons = transform.c + (cols + 0.5) * transform.a
        lats = transform.f + (rows + 0.5) * transform.e

    df = pl.DataFrame({"lon": lons, "lat": lats, "rad_nW": rad})
    df = df.with_columns(
        pl.when(pl.col("rad_nW") < 5.0).then(pl.lit("low"))
        .when(pl.col("rad_nW") < 30.0).then(pl.lit("average"))
        .otherwise(pl.lit("high")).alias("brightness")
    )

    grouped = (
        df.with_columns(
            (pl.col("lon") / resolution_deg).floor().cast(pl.Int64).alias("_cx"),
            (pl.col("lat") / resolution_deg).floor().cast(pl.Int64).alias("_cy"),
        )
        .group_by(["brightness", "_cx", "_cy"])
        .agg(
            pl.len().alias("count"),
            pl.col("rad_nW").mean().alias("mean_rad"),
            pl.col("rad_nW").max().alias("max_rad"),
            pl.col("lon").mean().alias("lon"),
            pl.col("lat").mean().alias("lat"),
        )
        .sort(["brightness", "count"], descending=[False, True])
    )

    categories = {}
    for cat in ["low", "average", "high"]:
        sub = grouped.filter(pl.col("brightness") == cat)
        total_cat_points = int(df.filter(pl.col("brightness") == cat).height)
        clusters = []
        for r in sub.head(2000).iter_rows(named=True):
            clusters.append({
                "lat": round(float(r["lat"]), 4),
                "lon": round(float(r["lon"]), 4),
                "count": int(r["count"]),
                "mean_rad": round(float(r["mean_rad"]), 2),
                "max_rad": round(float(r["max_rad"]), 2),
                "bounds": [
                    round(float(r["_cy"] * resolution_deg), 4),
                    round(float(r["_cx"] * resolution_deg), 4),
                    round(float((r["_cy"] + 1) * resolution_deg), 4),
                    round(float((r["_cx"] + 1) * resolution_deg), 4),
                ]
            })
        categories[cat] = {
            "count": total_cat_points,
            "cluster_count": len(clusters),
            "clusters": clusters
        }
    raster_bounds = [float(src.bounds.bottom), float(src.bounds.left), float(src.bounds.top), float(src.bounds.right)]
    return categories, len(rad), float(np.mean(rad)), float(np.median(rad)), float(np.max(rad)), raster_bounds


_OVERPASS_CACHE: dict[str, Any] = {"mtime": None, "data": {}}


def _overpass_summary() -> dict[str, dict[str, Any]]:
    """Per date / satellite: satellite overpass times over India (UTC + IST) from data/manifest.csv.

    Consecutive 6-minute granules are merged into one orbit pass; gaps between passes give the revisit frequency.
    """
    import csv
    path = PROJECT_ROOT / "data" / "manifest.csv"
    if not path.is_file():
        return {}
    mtime = path.stat().st_mtime
    if _OVERPASS_CACHE["mtime"] == mtime:
        return _OVERPASS_CACHE["data"]
    ist = timezone(timedelta(hours=5, minutes=30))

    def parse(v: str) -> datetime:
        return datetime.fromisoformat(v.replace("Z", "+00:00"))

    def fmt(dt: datetime, tz) -> str:
        return dt.astimezone(tz).strftime("%Y-%m-%d %H:%M")

    rows: dict[tuple[str, str], list[tuple[datetime, datetime]]] = {}
    try:
        with open(path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if str(r.get("overlaps_india")).lower() != "true" or str(r.get("is_night")).lower() != "true":
                    continue
                if not r.get("t_start") or not r.get("t_end"):
                    continue
                sat = r["satellite"].upper().replace("NOAA", "NOAA-")
                rows.setdefault((r["date"], sat), []).append((parse(r["t_start"]), parse(r["t_end"])))
    except Exception:
        return {}

    out: dict[str, dict[str, Any]] = {}
    for (d, sat), segs in rows.items():
        segs.sort()
        passes: list[list[Any]] = []
        for a, b in segs:
            if passes and a <= passes[-1][1]:
                passes[-1][1] = max(passes[-1][1], b)
                passes[-1][2] += 1
            else:
                passes.append([a, b, 1])
        plist = [{
            "start_utc": fmt(a, timezone.utc), "end_utc": fmt(b, timezone.utc),
            "start_ist": fmt(a, ist), "end_ist": fmt(b, ist),
            "granules": n,
        } for a, b, n in passes]
        gaps = [round((passes[i + 1][0] - passes[i][1]).total_seconds() / 60) for i in range(len(passes) - 1)]
        out.setdefault(d, {})[sat] = {
            "pass_count": len(plist),
            "granule_count": sum(n for _, _, n in passes),
            "first_utc": plist[0]["start_utc"], "last_utc": plist[-1]["end_utc"],
            "first_ist": plist[0]["start_ist"], "last_ist": plist[-1]["end_ist"],
            "avg_gap_min": round(sum(gaps) / len(gaps)) if gaps else None,
            "passes": plist,
        }
    _OVERPASS_CACHE.update(mtime=mtime, data=out)
    return out


_NIGHTLY_DATES_CACHE: "dict[str, Any]" = {"at": 0.0, "root": None, "dates": set()}


def _nightly_tif_dates(nightly_root: Path, ttl: float = 120.0) -> "set[str]":
    """Dates that have a non-empty radiance GeoTIFF under outputs/nightly. That folder is on the NAS (a stat costs ~0.3 s), so the scan is cached for `ttl` seconds."""
    c = _NIGHTLY_DATES_CACHE
    if c["root"] == str(nightly_root) and time.time() - c["at"] < ttl:
        return set(c["dates"])
    found: "set[str]" = set()
    if nightly_root.is_dir():
        for path in nightly_root.glob("**/*.tif"):
            m = re.search(r"(\d{4})(\d{2})(\d{2})", path.name)
            if m and _nonempty_file(path):
                found.add(f"{m.group(1)}-{m.group(2)}-{m.group(3)}")
    c.update(at=time.time(), root=str(nightly_root), dates=found)
    return set(found)


def _live_cloud_counts(raw_root: Path, date_str: str) -> tuple[Optional[int], int] | None:
    """Count finished cloud .nc files and provisional .nrt. cloud masks on disk for one night."""
    total, nrt, seen = 0, 0, False
    for sat in ("NOAA20", "NOAA21"):
        folder = raw_root / "cloud" / sat / date_str
        try:
            names = [x for x in os.listdir(folder) if x.endswith(".nc")]
        except OSError:
            continue
        seen = True
        total += len(names)
        nrt += sum(1 for x in names if ".nrt." in x.lower())
    return (total, nrt) if seen else None


def _cloud_status_by_date(dates: "list[str] | None" = None) -> "dict[str, dict[str, Any]]":
    """Per night: did NASA's cloud masks reach the processed result? full (>= 90% of the DNB granules) | partial | none; absent = unknown (older nights). From the scheduler's saved state + live NRT check."""
    try:
        cfg = json.loads((PROJECT_ROOT / "data" / "auto_pipeline_config.json").read_text(encoding="utf-8"))
        ns = cfg.get("night_state") or {}
    except (OSError, ValueError):
        return {}
    raw_root = Path(cfg.get("target_nas_raw") or Path(os.environ.get("DATA_DIR", "/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data")) / "raw")
    out: "dict[str, dict[str, Any]]" = {}
    for d, st in ns.items():
        n_dnb, n_cld = st.get("n_dnb"), st.get("n_cld")
        if n_dnb is None or n_cld is None:
            continue
        nrt = int(st.get("cloud_nrt", 0) or 0)
        # If saved state still shows provisional NRT masks or incomplete cloud coverage, verify live disk state so replaced standard masks clear the flag immediately.
        if nrt > 0 or n_cld < 0.9 * n_dnb:
            live = _live_cloud_counts(raw_root, d)
            if live is not None:
                n_cld, nrt = live
        status = "none" if n_cld == 0 else "full" if n_cld >= 0.9 * n_dnb else "partial"
        out[d] = {"status": status, "n_cloud": n_cld, "n_dnb": n_dnb, "checked_at": st.get("cloud_checked_at") or st.get("last_attempt"),
                  "processed_with": st.get("processed_n_cld"), "nrt": nrt}
    # nights the scheduler's saved state does not know (processed before it recorded cloud counts): count the files on the NAS in the background (cached, never waited for)
    missing = [d for d in (dates or []) if d not in out]
    if missing:
        try:
            from .pipeline_health import _raw_cached
            raw = Path(cfg.get("target_nas_raw") or "")
            for d, rc in _raw_cached(raw if str(raw) else None, missing).items():
                n_dnb, n_cld = rc.get("dnb"), rc.get("cloud")
                if n_dnb and n_cld is not None:
                    out[d] = {"status": "none" if n_cld == 0 else "full" if n_cld >= 0.9 * n_dnb else "partial", "n_cloud": n_cld, "n_dnb": n_dnb, "checked_at": None,
                              "processed_with": None, "nrt": 0}
        except Exception:  # noqa: BLE001 - the date list must never fail because of this extra
            pass
    return out


@app.get("/api/v1/intensity/dates", dependencies=[Depends(cache_for(60))])
def get_intensity_dates() -> dict[str, Any]:
    """Return all available dates from the processed datasets, latest first, plus merged composite."""
    outputs_dir = PROJECT_ROOT / "outputs"
    cat_csv = outputs_dir / "nightly_catalogue.csv"
    cache_path = outputs_dir / "intensity_cache.json"
    cache = {}
    if cache_path.is_file():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    cat_meta: dict[str, Any] = {}
    if cat_csv.is_file():
        import csv
        try:
            with open(cat_csv, "r") as f:
                for row in csv.DictReader(f):
                    d = row["date"]
                    if d not in cat_meta:
                        cat_meta[d] = {"date": d, "satellites": set(), "valid_cells": 0, "mean_radiance": 0.0}
                    cat_meta[d]["satellites"].add(row["satellite"].upper())
                    cat_meta[d]["valid_cells"] = max(cat_meta[d]["valid_cells"], int(row.get("valid_cells", 0)))
                    cat_meta[d]["mean_radiance"] = max(cat_meta[d]["mean_radiance"], float(row.get("mean_radiance_nW", 0.0)))
        except Exception:
            pass

    if _fotress_on():                                     # the registered nights (both layouts of the naming convention) win over the catalogue file
        try:
            cat_meta.update(_fbridge.dates_meta(outputs_dir))
        except Exception as exc:  # noqa: BLE001 - the date list is still answered from the catalogue and the folders
            LOGGER.warning("night-light database unavailable, using the catalogue: %s", exc)

    all_dates = set(cat_meta.keys())
    all_dates |= _nightly_tif_dates(outputs_dir / "nightly")

    # Sort descending: latest date first
    sorted_dates = sorted(all_dates, reverse=True)
    if not sorted_dates:
        sorted_dates = ["2026-11-12"]

    latest_date = sorted_dates[0]

    date_entries = []
    overpass_all = _overpass_summary()
    cloud_all = _cloud_status_by_date(sorted_dates)
    for d in sorted_dates:
        cached_info = cache.get(d, {})
        m = cat_meta.get(d, {})
        sats = sorted(m.get("satellites", [])) or ([cached_info.get("satellite")] if cached_info.get("satellite") else ["NOAA-21"])
        total_cells = cached_info.get("total_cells") or m.get("valid_cells", 0)
        mean_rad = cached_info.get("mean_rad_nW") or m.get("mean_radiance", 0.0)
        max_rad = cached_info.get("max_rad_nW", 0.0)
        date_entries.append({
            "date": d,
            "label": f"{d} (Latest)" if d == latest_date else d,
            "is_latest": d == latest_date,
            "satellites": sats,
            "satellite_label": "+".join(sats),
            "overpasses": overpass_all.get(d, {}),
            "cloud": cloud_all.get(d, {"status": "unknown"}),
            "total_cells": total_cells,
            "mean_rad_nW": round(mean_rad, 2),
            "max_rad_nW": round(max_rad, 2),
        })

    merged_info = cache.get("merged", {})
    comp_file = outputs_dir / "composites/vnl_stable_lights_avg.tif"
    merged_data = {
        "id": "merged",
        "label": "12-Day Stabilized Composite (Nov 01–12)",
        "available": comp_file.is_file(),
        "satellites": ["NOAA-20", "NOAA-21"],
        "satellite_label": "NOAA-20+NOAA-21 Multi-Night Composite",
        "total_cells": merged_info.get("total_cells", 218601),
        "mean_rad_nW": merged_info.get("mean_rad_nW", 2.10),
        "max_rad_nW": merged_info.get("max_rad_nW", 269.01),
        "description": "Multi-temporal EOG/NOAA cloud-cleared composite combining all 12 processed dates into a unified spatial light surface. Filters ephemeral flashes and isolates permanent electrified infrastructure."
    }

    breaks = _map_radiance_breaks()
    classes = {
        "low": {
            "name": "Low Intensity",
            "range": f"{breaks['noise_min']:.1f} – <{breaks['low_max']:.1f} nW/cm²/sr",
            "min_val": breaks["noise_min"],
            "max_val": breaks["low_max"],
            "color": "#3b82f6",
            "description": "Small rural settlements & peripheral illumination"
        },
        "average": {
            "name": "Average Intensity",
            "range": f"{breaks['low_max']:.1f} – <{breaks['high_min']:.1f} nW/cm²/sr",
            "min_val": breaks["low_max"],
            "max_val": breaks["high_min"],
            "color": "#f59e0b",
            "description": "Towns, transport corridors, and commercial areas"
        },
        "high": {
            "name": "High Intensity",
            "range": f"≥{breaks['high_min']:.1f} nW/cm²/sr",
            "min_val": breaks["high_min"],
            "max_val": None,
            "color": "#ef4444",
            "description": "Major urban centres, industrial facilities, and flares"
        }
    }

    return {
        "status": "success",
        "total_dates": len(date_entries),
        "latest_date": latest_date,
        "available_dates": date_entries,
        "bounds": [-15.0, 25.0, 75.0, 180.0],
        "merged": merged_data,
        "breaks": breaks,
        "classes": classes
    }


@app.get("/api/v1/intensity/data", dependencies=[Depends(cache_for(300))])
def get_intensity_data(date: str = Query(default="2026-11-12"), category: str = Query(default="all")) -> dict[str, Any]:
    """Retrieve full intensity cluster distribution and statistics for a date or merged composite."""
    outputs_dir = PROJECT_ROOT / "outputs"
    cache_path = outputs_dir / "intensity_cache.json"
    cache = {}
    if cache_path.is_file():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    is_merged = (date == "merged")
    entry = cache.get(date)
    if not entry:
        tif_path = None
        if is_merged:
            tif_path = outputs_dir / "composites/vnl_stable_lights_avg.tif"
        else:
            parts = date.split("-")
            if len(parts) == 3:
                date_clean = "".join(parts)
                nightly_dir = outputs_dir / "nightly" / parts[0] / parts[1]
                p21 = nightly_dir / f"vnl_noaa21_{date_clean}_radiance.tif"
                p20 = nightly_dir / f"vnl_noaa20_{date_clean}_radiance.tif"
                tif_path = p21 if _nonempty_file(p21) else (p20 if _nonempty_file(p20) else None)

        if _fotress_on() and not is_merged:
            try:
                tif_path = _fbridge.tif_path(outputs_dir, date) or tif_path
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning("night-light database unavailable, using the folders: %s", exc)
        if _nonempty_file(tif_path):
            cats, tot, mean_v, med_v, max_v, r_bounds = _extract_clusters_from_tif(tif_path)
            entry = {
                "date": date,
                "satellite": "NOAA-20+NOAA-21 Composite" if is_merged else ("NOAA-21" if "noaa21" in tif_path.name else "NOAA-20"),
                "is_merged": is_merged,
                "total_cells": tot,
                "mean_rad_nW": round(mean_v, 2),
                "median_rad_nW": round(med_v, 2),
                "max_rad_nW": round(max_v, 2),
                "bounds": r_bounds,
                "categories": cats
            }
            cache[date] = entry
            try:
                cache_path.write_text(json.dumps(cache, indent=2))
            except Exception:
                pass

    if not entry:
        raise HTTPException(status_code=404, detail=f"No processed intensity data found for {date}")

    breaks = _map_radiance_breaks()
    res_categories = {}
    cats_data = entry.get("categories", {})

    target_cats = ["low", "average", "high"] if category == "all" else [category]
    for c in target_cats:
        cat_info = cats_data.get(c, {"count": 0, "cluster_count": 0, "clusters": []})
        res_categories[c] = {
            "name": c.capitalize() + " Intensity",
            "color": "#3b82f6" if c == "low" else ("#f59e0b" if c == "average" else "#ef4444"),
            "range": f"0.5 – <5.0 nW" if c == "low" else ("5.0 – <30.0 nW" if c == "average" else "≥30.0 nW"),
            "count": cat_info.get("count", 0),
            "cluster_count": cat_info.get("cluster_count", 0),
            "clusters": cat_info.get("clusters", [])
        }

    return {
        "status": "success",
        "date": date,
        "is_merged": is_merged,
        "satellite": entry.get("satellite", "NOAA-21"),
        "total_cells": entry.get("total_cells", 0),
        "bounds": entry.get("bounds", [-15.0, 25.0, 75.0, 180.0]),
        "stats": {
            "mean_rad_nW": entry.get("mean_rad_nW", 0.0),
            "median_rad_nW": entry.get("median_rad_nW", 0.0),
            "max_rad_nW": entry.get("max_rad_nW", 0.0),
        },
        "breaks": breaks,
        "categories": res_categories
    }


@app.get("/api/v1/intensity/mask/{kind}/{date}.png")
def get_filter_mask_png(kind: str, date: str):
    """Pre-rendered overlay of pixels rejected in preprocessing: kind = cloud | quality."""
    if kind not in {"cloud", "quality"} or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise HTTPException(status_code=400, detail="kind must be cloud|quality and date YYYY-MM-DD")
    path = PROJECT_ROOT / "outputs/pngs_masks" / kind / f"{date}.png"
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"{kind} mask not built for {date}")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-cache"})


_PNG_FALLBACK_LOCK = threading.Lock()  # fallback PNG rendering is CPU/RAM heavy: one at a time


@app.get("/api/v1/intensity/dnb/{date}.png")
def get_intensity_dnb_png(date: str):
    """Serve pre-rendered or dynamically rendered DNB satellite raster PNG for the date or merged composite."""
    from .dnb_render import mercator_png_from_plate
    png_dir = PROJECT_ROOT / "outputs/pngs"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}|merged", date):
        # Preferred: bright, Mercator-aligned render (tools/render_dnb_bright.py).
        bright = PROJECT_ROOT / "outputs/pngs_bright" / f"{date}.png"
        if bright.is_file():
            return FileResponse(bright, media_type="image/png", headers={"Cache-Control": "no-cache"})
    png_path = png_dir / f"{date}.png"
    # Fallback renders are already Web-Mercator, so they live in their own folder (never re-warped as lat/lon plates).
    fb_path = PROJECT_ROOT / "outputs/pngs_fallback" / f"{date}.png"
    if png_path.is_file():
        # Legacy pre-rendered PNGs are plain lat/lon grids; Leaflet draws image overlays in
        # Web Mercator, so serve a Mercator-warped copy (cached next to the source).
        merc_path = mercator_png_from_plate(png_path, png_dir / "mercator" / f"{date}.png")
        return FileResponse(merc_path, media_type="image/png", headers={"Cache-Control": "no-cache"})
    if fb_path.is_file():
        return FileResponse(fb_path, media_type="image/png", headers={"Cache-Control": "no-cache"})

    # Fallback render is heavy: serialise it, and re-check the cache once we hold the lock.
    with _PNG_FALLBACK_LOCK:
        if fb_path.is_file():
            return FileResponse(fb_path, media_type="image/png", headers={"Cache-Control": "no-cache"})
        tif_path = None
        if date in {"merged", "range"}:
            tif_path = PROJECT_ROOT / "outputs/composites/vnl_stable_lights_avg.tif"
        else:
            parts = date.split("-")
            if len(parts) == 3:
                date_clean = "".join(parts)
                nightly_dir = PROJECT_ROOT / "outputs/nightly" / parts[0] / parts[1]
                p21 = nightly_dir / f"vnl_noaa21_{date_clean}_radiance.tif"
                p20 = nightly_dir / f"vnl_noaa20_{date_clean}_radiance.tif"
                tif_path = p21 if _nonempty_file(p21) else (p20 if _nonempty_file(p20) else None)

        if not _nonempty_file(tif_path):
            raise HTTPException(status_code=404, detail=f"DNB raster data not available for {date}")

        import rasterio
        from rasterio.warp import reproject, Resampling, transform_bounds
        from rasterio.transform import from_bounds
        import numpy as np
        from scipy.ndimage import gaussian_filter
        from PIL import Image, ImageFilter

        # Full raster extent (same as the UI overlay bounds and outputs/pngs_bright), rendered in Web Mercator.
        # GDAL resamples straight from the file block by block, so the 3 GB global grid is never held in RAM.
        # Resampling.max keeps the brightest source pixel in each output pixel (nearest would drop small lights).
        sources: list[Path] = []
        if date in {"merged", "range"}:
            comp_path = PROJECT_ROOT / "outputs/composites/vnl_stable_lights_avg.tif"
            if not _nonempty_file(comp_path):
                raise HTTPException(status_code=404, detail=f"DNB composite raster data not available")
            sources = [comp_path]
        else:
            parts = date.split("-")
            if len(parts) == 3:
                date_clean = "".join(parts)
                nightly_dir = PROJECT_ROOT / "outputs/nightly" / parts[0] / parts[1]
                sources = [q for q in (nightly_dir / f"vnl_noaa21_{date_clean}_radiance.tif",
                                       nightly_dir / f"vnl_noaa20_{date_clean}_radiance.tif") if _nonempty_file(q)]
        if not sources:
            raise HTTPException(status_code=404, detail=f"DNB raster data not available for {date}")

        with rasterio.open(sources[0]) as s0:
            bl, bb, br, bt = s0.bounds
            src_crs = s0.crs or "EPSG:4326"
        minx, miny, maxx, maxy = transform_bounds(src_crs, "EPSG:3857", bl, bb, br, bt)
        dst_w = 3100
        dst_h = int(round(dst_w * (maxy - miny) / (maxx - minx)))
        dst_transform = from_bounds(minx, miny, maxx, maxy, width=dst_w, height=dst_h)

        projected = np.full((dst_h, dst_w), np.nan, dtype=np.float32)
        for path in sources:
            layer = np.full((dst_h, dst_w), np.nan, dtype=np.float32)
            # GDAL's default block cache is 5% of system RAM (~6 GB here); cap it for this streaming read.
            with rasterio.Env(GDAL_CACHEMAX=256), rasterio.open(path) as src:
                reproject(
                    source=rasterio.band(src, 1),
                    destination=layer,
                    dst_transform=dst_transform,
                    dst_crs="EPSG:3857",
                    src_nodata=np.nan,
                    dst_nodata=np.nan,
                    resampling=Resampling.max,
                    num_threads=2,
                )
            ok = np.isfinite(layer) & (layer >= 0)
            take = ok & ~(np.isfinite(projected) & (projected >= layer))
            projected[take] = layer[take]  # merge satellites: keep the brighter valid value
            del layer, ok, take

        valid = np.isfinite(projected) & (projected >= 0)
        if not np.any(valid):
            img = Image.new("RGBA", (dst_w, dst_h), (0, 0, 0, 0))
            fb_path.parent.mkdir(parents=True, exist_ok=True)
            img.save(fb_path, "PNG", optimize=True)
            return FileResponse(fb_path, media_type="image/png", headers={"Cache-Control": "no-cache"})

        # Continuous satellite surface synthesis via normalized Gaussian interpolation
        weighted = gaussian_filter(np.where(valid, projected, 0).astype(np.float32), sigma=1.2)
        weights = gaussian_filter(valid.astype(np.float32), sigma=1.2)
        filled = np.zeros_like(projected, dtype=np.float32)
        smooth_mask = weights >= 0.04
        np.divide(weighted, weights, out=filled, where=smooth_mask)
        filled[valid] = np.maximum(filled[valid], projected[valid])

        log_val = np.log1p(filled)

        # Black Marble / VIIRS Nightlight style control points sampled from NASA satellite imagery
        xp = np.array([0.00,  0.34,  0.79,  1.39,  1.95,  2.77,  3.71,  4.80])
        rp = np.array([   4,    10,    26,    72,   178,   232,   252,   255])
        gp = np.array([  10,    18,    36,    58,   122,   182,   226,   255])
        bp = np.array([  26,    46,    72,    82,    75,   102,   148,   252])

        r = np.interp(log_val, xp, rp).astype(np.uint8)
        g = np.interp(log_val, xp, gp).astype(np.uint8)
        b = np.interp(log_val, xp, bp).astype(np.uint8)
        a = np.zeros_like(r, dtype=np.uint8)
        a[smooth_mask] = 255

        rgba = np.stack([r, g, b, a], axis=-1)
        base_img = Image.fromarray(rgba, "RGBA")

        # VIIRS atmospheric bloom for bright urban cores
        if np.any(filled > 3.0):
            glow_a = (np.clip((log_val - 1.4) / 3.0, 0, 1) * 180).astype(np.uint8)
            glow_a[~smooth_mask] = 0
            glow_rgba = np.stack([r, g, b, glow_a], axis=-1)
            glow_img = Image.fromarray(glow_rgba, "RGBA").filter(ImageFilter.GaussianBlur(radius=1.8))
            base_img = Image.alpha_composite(base_img, glow_img)

        fb_path.parent.mkdir(parents=True, exist_ok=True)
        base_img.save(fb_path, "PNG", optimize=True)
        return FileResponse(fb_path, media_type="image/png", headers={"Cache-Control": "no-cache"})



# "/" and "/favicon.ico" are served by the frontend service (nginx), not by the API.

@app.get("/api/v1/pilot/status")
def pilot_status() -> dict[str, Any]:
    calib_csv = PROJECT_ROOT / "outputs/calibration/calibration_table.csv"
    calib_data = {}
    if calib_csv.exists():
        try:
            df_c = pd.read_csv(calib_csv)
            calib_data = df_c.iloc[0].to_dict()
        except Exception:
            pass
            
    cat_csv = PROJECT_ROOT / "outputs/nightly_catalogue.csv"
    n_nights = 0
    if cat_csv.exists():
        try:
            df_n = pd.read_csv(cat_csv)
            n_nights = len(df_n)
        except Exception:
            pass

    return {
        "status": "PILOT_COMPLETE",
        "dates_processed": "2026-11-01 to 2026-11-12",
        "satellites": ["NOAA-20 (JPSS-1)", "NOAA-21 (JPSS-2)"],
        "nightly_products_count": n_nights,
        "intercalibration": calib_data,
        "compositing": {
            "method_a": "EOG Data Range 3x3 (Calibrated from dark references)",
            "method_b": "Adaptive MAD 15x15",
            "stable_lights_composite": "/outputs/composites/vnl_stable_lights_avg_masked_eog_dr.tif",
            "cf_cvg_raster": "/outputs/composites/vnl_stable_lights_cf_cvg.tif"
        }
    }


@app.get("/api/v1/pilot/diwali")
def pilot_diwali() -> list[dict[str, Any]]:
    csv_path = PROJECT_ROOT / "outputs/reports/diwali_festival_impact.csv"
    if csv_path.exists():
        try:
            df = pd.read_csv(csv_path)
            return df.to_dict(orient="records")
        except Exception as e:
            return [{"error": str(e)}]
    return []


@app.get("/api/v1/pilot/fires")
def pilot_fires() -> list[dict[str, Any]]:
    csv_path = PROJECT_ROOT / "outputs/vnf/vnf_hotspot_catalog.csv"
    if csv_path.exists():
        try:
            df = pd.read_csv(csv_path)
            return df.head(100).to_dict(orient="records")
        except Exception as e:
            return [{"error": str(e)}]
    return []


@app.get("/api/v1/pilot/vessels")
def pilot_vessels() -> list[dict[str, Any]]:
    csv_path = PROJECT_ROOT / "outputs/maritime/vbd_detections.csv"
    if csv_path.exists():
        try:
            df = pd.read_csv(csv_path)
            return df.head(200).to_dict(orient="records")
        except Exception as e:
            return [{"error": str(e)}]
    return []


OUTPUTS_DIR = PROJECT_ROOT / "outputs"
DOCS_DIR = PROJECT_ROOT / "docs"
os.makedirs(OUTPUTS_DIR, exist_ok=True)
os.makedirs(DOCS_DIR, exist_ok=True)
# --- RGB temporal composites (built by tools/build_rgb_composites.py) -------
RGB_COMPOSITE_DIR = Path(__file__).resolve().parents[2] / "data" / "rgb_composites"


@app.get("/api/rgb/meta")
def rgb_meta() -> dict[str, Any]:
    path = RGB_COMPOSITE_DIR / "meta.json"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="RGB composites not built yet. Run tools/build_rgb_composites.py")
    return json.loads(path.read_text(encoding="utf-8"))


@app.get("/api/rgb/day/{day}.png")
def rgb_day_png(day: str) -> FileResponse:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise HTTPException(status_code=400, detail="day must be YYYY-MM-DD")
    path = RGB_COMPOSITE_DIR / "day_png" / f"{day}.png"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="No composite layer for this date")
    return FileResponse(path, media_type="image/png")


app.mount("/outputs", StaticFiles(directory=OUTPUTS_DIR, follow_symlink=True), name="outputs")
app.mount("/docs", StaticFiles(directory=DOCS_DIR), name="docs")
# The web UI (/, /ui, scripts, styles, vendor libs) is no longer mounted here: the frontend service serves it.
