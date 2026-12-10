"""Render and measure individual orbital passes (`pass_XX_<date>_<HHMM>IST_<sat>`) from VIIRS DNB + GEO + Cloud NetCDF granules.

Uses GDAL/rasterio NetCDF subdatasets (no netCDF4/h5py dependency required) and caches the gridded GeoTIFFs,
Web Mercator PNGs, and statistics JSONs in a writable cache directory.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
from datetime import date
from pathlib import Path
from typing import Any, Optional

import numpy as np

from ..domain import AVERAGE_MAX, LOW_MAX, VALID_MIN
from ..infrastructure import nas_paths

# JPSS quality thresholds matching NightLight_JPSS_Live/scripts/region_night_quality.py
SZA_NIGHT = 108.0
VZA_MAX = 60.0
MOON_ILLUM_MAX = 8.0
MOON_ZEN_MIN = 90.0
PASS_RES_DEG = 0.005  # ~500m VIIRS DNB grid
EARTH = 6378137.0

PASS_NAME_RE = re.compile(r"^pass_\d+_\d{4}-\d{2}-\d{2}_\d{4}IST_[a-z0-9]+$")


def _cache_dir() -> Path:
    """Return a writable pass-cache directory, falling back to /tmp/nightlight-cache/passes."""
    base = Path(os.environ.get("GEOINT_NIGHTLIGHT_CACHE", "/data/workspace/nightlight-cache")) / "passes"
    try:
        base.mkdir(parents=True, exist_ok=True)
        probe = base / ".write_probe"
        probe.touch()
        probe.unlink(missing_ok=True)
        return base
    except OSError:
        fb = Path("/tmp/nightlight-cache/passes")
        fb.mkdir(parents=True, exist_ok=True)
        return fb


def _pass_dir(day: date, pass_folder: str) -> Path:
    if not PASS_NAME_RE.match(pass_folder):
        raise LookupError(f"invalid pass folder name {pass_folder!r}")
    pdir = nas_paths.root() / "nights" / f"{day.year:04d}" / day.isoformat() / "passes" / pass_folder
    if not pdir.is_dir():
        raise LookupError(f"pass folder {pass_folder} not found for {day.isoformat()}")
    return pdir


def _filter_tag(
    *,
    cloud_mask: bool = False,
    moon_filter: bool = False,
    sza_filter: bool = False,
    vza_filter: bool = False,
    median_filter: bool = False,
    min_neighbors: int = 1,
) -> str:
    parts: list[str] = []
    if cloud_mask:
        parts.append("cm")
    if moon_filter:
        parts.append("mf")
    if sza_filter:
        parts.append("sz")
    if vza_filter:
        parts.append("vz")
    if median_filter:
        parts.append("med")
    if int(min_neighbors) > 1:
        parts.append(f"n{int(min_neighbors)}")
    return ("_" + "_".join(parts)) if parts else ""


def _read_nc_var(nc_path: Path, var_path: str) -> Optional[np.ndarray]:
    import rasterio

    uri = f'netcdf:"{nc_path}":{var_path}'
    try:
        with rasterio.open(uri) as src:
            return src.read(1, masked=False).astype("float64")
    except Exception:
        return None


def ensure_pass_geotiff(
    day: date,
    pass_folder: str,
    *,
    cloud_mask: bool = False,
    moon_filter: bool = False,
    sza_filter: bool = False,
    vza_filter: bool = False,
    median_filter: bool = False,
    min_neighbors: int = 1,
) -> Path:
    """Grid the orbital pass granules onto EPSG:4326 GeoTIFF (nW/cm^2/sr) with optional JPSS quality & median filters."""
    import rasterio
    from rasterio.transform import from_bounds
    from . import filters

    tag = _filter_tag(
        cloud_mask=cloud_mask,
        moon_filter=moon_filter,
        sza_filter=sza_filter,
        vza_filter=vza_filter,
        median_filter=median_filter,
        min_neighbors=min_neighbors,
    )
    cdir = _cache_dir()
    out_tif = cdir / f"{day.isoformat()}_{pass_folder}{tag}.tif"
    if out_tif.is_file():
        return out_tif

    pdir = _pass_dir(day, pass_folder)
    dnb_files = sorted(pdir.glob("*_dnb.nc"))
    if not dnb_files:
        raise LookupError(f"pass folder {pass_folder} has no *_dnb.nc files")

    lats_all: list[np.ndarray] = []
    lons_all: list[np.ndarray] = []
    vals_all: list[np.ndarray] = []

    for dnb_path in dnb_files:
        stem = dnb_path.name[: -len("_dnb.nc")]
        geo_path = pdir / f"{stem}_geo.nc"
        if not geo_path.is_file():
            continue

        dnb = _read_nc_var(dnb_path, "/observation_data/DNB_observations")
        lat = _read_nc_var(geo_path, "/geolocation_data/latitude")
        lon = _read_nc_var(geo_path, "/geolocation_data/longitude")
        if dnb is None or lat is None or lon is None or dnb.shape != lat.shape or dnb.shape != lon.shape:
            continue

        # Convert W/cm^2/sr to nW/cm^2/sr when values are in raw NASA W units
        rad = np.where(np.isfinite(dnb) & (dnb > 0) & (dnb < 0.01), dnb * 1e9, dnb)
        keep = np.isfinite(rad) & np.isfinite(lat) & np.isfinite(lon) & (lat >= -85.0) & (lat <= 85.0) & (lon >= -180.0) & (lon <= 180.0) & (rad >= 0.0) & (rad < 1e6)

        if sza_filter:
            sza = _read_nc_var(geo_path, "/geolocation_data/solar_zenith")
            if sza is not None and sza.shape == dnb.shape:
                keep &= np.isfinite(sza) & (sza >= SZA_NIGHT)

        if vza_filter:
            vza = _read_nc_var(geo_path, "/geolocation_data/sensor_zenith")
            if vza is not None and vza.shape == dnb.shape:
                keep &= np.isfinite(vza) & (np.abs(vza) <= VZA_MAX)

        if moon_filter:
            lza = _read_nc_var(geo_path, "/geolocation_data/lunar_zenith")
            mil = _read_nc_var(geo_path, "/geolocation_data/moon_illumination_fraction")
            if lza is not None and mil is not None and lza.shape == dnb.shape and mil.shape == dnb.shape:
                moon_bad = (lza < MOON_ZEN_MIN) & (mil > MOON_ILLUM_MAX)
                keep &= ~moon_bad

        if cloud_mask:
            cloud_path = pdir / f"{stem}_cloud.nc"
            if cloud_path.is_file():
                cm = _read_nc_var(cloud_path, "/geophysical_data/Integer_Cloud_Mask")
                if cm is not None and cm.shape == dnb.shape:
                    # 0 = confident clear, 1 = probably clear
                    keep &= np.isfinite(cm) & (cm <= 1.0)

        if np.any(keep):
            lats_all.append(lat[keep])
            lons_all.append(lon[keep])
            vals_all.append(rad[keep])

    if not vals_all:
        raise LookupError(f"pass folder {pass_folder} has no valid DNB/GEO pixels after filtering")

    lat_v = np.concatenate(lats_all)
    lon_v = np.concatenate(lons_all)
    rad_v = np.concatenate(vals_all)

    west = float(np.floor(lon_v.min() / PASS_RES_DEG) * PASS_RES_DEG)
    east = float(np.ceil(lon_v.max() / PASS_RES_DEG) * PASS_RES_DEG)
    south = float(np.floor(lat_v.min() / PASS_RES_DEG) * PASS_RES_DEG)
    north = float(np.ceil(lat_v.max() / PASS_RES_DEG) * PASS_RES_DEG)

    width = max(16, min(12000, int(round((east - west) / PASS_RES_DEG))))
    height = max(16, min(12000, int(round((north - south) / PASS_RES_DEG))))

    col = np.clip(((lon_v - west) / (east - west) * width).astype(np.int64), 0, width - 1)
    row = np.clip(((north - lat_v) / (north - south) * height).astype(np.int64), 0, height - 1)

    grid_sum = np.zeros((height, width), dtype=np.float64)
    grid_cnt = np.zeros((height, width), dtype=np.int32)
    flat_idx = row * width + col
    np.add.at(grid_sum.ravel(), flat_idx, rad_v)
    np.add.at(grid_cnt.ravel(), flat_idx, 1)

    grid = np.full((height, width), np.nan, dtype=np.float32)
    has = grid_cnt > 0
    grid[has] = (grid_sum[has] / grid_cnt[has]).astype(np.float32)

    if median_filter or int(min_neighbors) > 1:
        cleaned = filters.apply_clean_filters(grid.astype("float64"), median_filter=median_filter, min_neighbors=min_neighbors)
        if median_filter:
            # Median scrub of uninhabited dark background & residual noise < 1.5 nW
            dark = np.isfinite(cleaned) & (cleaned <= 4.5)
            if np.any(dark):
                bg_med = float(np.median(cleaned[dark]))
                cleaned = np.where(np.isfinite(cleaned) & (cleaned < max(1.5, bg_med * 1.15)), np.nan, cleaned)
        grid = cleaned.astype(np.float32)

    tmp = out_tif.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp.tif")
    transform = from_bounds(west, south, east, north, width, height)
    with rasterio.open(
        tmp,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=transform,
        nodata=float("nan"),
        compress="deflate",
    ) as dst:
        dst.write(grid, 1)
    tmp.replace(out_tif)
    return out_tif


def pass_bbox(day: date, pass_folder: str) -> dict[str, Any]:
    """Footprint of an orbital pass GeoTIFF."""
    import rasterio

    tif = ensure_pass_geotiff(day, pass_folder)
    with rasterio.open(tif) as src:
        b = src.bounds
    bounds = {"west": float(b.left), "south": float(b.bottom), "east": float(b.right), "north": float(b.top)}
    return {
        "date": day.isoformat(),
        "pass_folder": pass_folder,
        "bounds": bounds,
        "coordinates": [
            [bounds["west"], bounds["north"]],
            [bounds["east"], bounds["north"]],
            [bounds["east"], bounds["south"]],
            [bounds["west"], bounds["south"]],
        ],
    }


def pass_stats(
    day: date,
    pass_folder: str,
    *,
    low_max: float = LOW_MAX,
    avg_max: float = AVERAGE_MAX,
    cloud_mask: bool = False,
    moon_filter: bool = False,
    sza_filter: bool = False,
    vza_filter: bool = False,
    median_filter: bool = False,
    min_neighbors: int = 1,
) -> dict[str, Any]:
    """Measure valid cells, brightness classes, and radiance stats for an orbital pass."""
    import rasterio

    tif = ensure_pass_geotiff(
        day,
        pass_folder,
        cloud_mask=cloud_mask,
        moon_filter=moon_filter,
        sza_filter=sza_filter,
        vza_filter=vza_filter,
        median_filter=median_filter,
        min_neighbors=min_neighbors,
    )
    tag = _filter_tag(
        cloud_mask=cloud_mask,
        moon_filter=moon_filter,
        sza_filter=sza_filter,
        vza_filter=vza_filter,
        median_filter=median_filter,
        min_neighbors=min_neighbors,
    )
    stats_file = _cache_dir() / f"{day.isoformat()}_{pass_folder}_stats{tag}_t{low_max:g}-{avg_max:g}.json"
    if stats_file.is_file():
        try:
            return json.loads(stats_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass

    with rasterio.open(tif) as src:
        data = src.read(1, masked=False).astype("float64")
    ok = data[np.isfinite(data) & (data >= VALID_MIN)]
    n = int(ok.size)
    out: dict[str, Any] = {
        "date": day.isoformat(),
        "pass_folder": pass_folder,
        "satellite": pass_folder.split("_")[-1],
        "sampled_cells": n,
        "sampling": "full pass grid",
        "accepted_cells": n,
        "low_max": float(low_max),
        "avg_max": float(avg_max),
        "median_filter": bool(median_filter),
        "min_neighbors": int(min_neighbors),
        "classes": {k: {"cells": 0, "share": 0.0} for k in ("low", "average", "high")},
        "mean": None,
        "median": None,
        "p90": None,
        "max": None,
    }
    if n:
        counts = {
            "low": int((ok < low_max).sum()),
            "average": int(((ok >= low_max) & (ok < avg_max)).sum()),
            "high": int((ok >= avg_max).sum()),
        }
        out["classes"] = {k: {"cells": v, "share": round(100.0 * v / n, 2)} for k, v in counts.items()}
        out.update(
            mean=float(ok.mean()),
            median=float(np.median(ok)),
            p90=float(np.percentile(ok, 90)),
            max=float(ok.max()),
        )
    stats_file.write_text(json.dumps(out), encoding="utf-8")
    return out


def _mercator_box(west: float, south: float, east: float, north: float) -> tuple[float, float, float, float]:
    y = lambda lat: EARTH * math.log(math.tan(math.pi / 4 + math.radians(max(-85.0, min(85.0, lat))) / 2))
    return EARTH * math.radians(west), y(south), EARTH * math.radians(east), y(north)


def pass_display_png(
    day: date,
    pass_folder: str,
    *,
    width: int = 3200,
    min_rad: float = 2.0,
    max_rad: float = 100.0,
    gamma: float = 1.0,
    pct_stretch: bool = False,
    cloud_mask: bool = False,
    moon_filter: bool = False,
    sza_filter: bool = False,
    vza_filter: bool = False,
    median_filter: bool = False,
    min_neighbors: int = 1,
) -> Path:
    """Render Web Mercator JPSS-look RGBA PNG for a single orbital pass."""
    import rasterio
    from PIL import Image
    from rasterio.enums import Resampling
    from rasterio.transform import from_bounds
    from rasterio.vrt import WarpedVRT

    tif = ensure_pass_geotiff(
        day,
        pass_folder,
        cloud_mask=cloud_mask,
        moon_filter=moon_filter,
        sza_filter=sza_filter,
        vza_filter=vza_filter,
        median_filter=median_filter,
        min_neighbors=min_neighbors,
    )
    tag = _filter_tag(
        cloud_mask=cloud_mask,
        moon_filter=moon_filter,
        sza_filter=sza_filter,
        vza_filter=vza_filter,
        median_filter=median_filter,
        min_neighbors=min_neighbors,
    )
    rng_tag = "_pct" if pct_stretch else f"_r{min_rad:g}-{max_rad:g}"
    gam_tag = f"_g{gamma:g}" if abs(gamma - 1.0) > 1e-4 else ""
    out_png = _cache_dir() / f"{day.isoformat()}_{pass_folder}_display_{width}{tag}{rng_tag}{gam_tag}.png"
    if out_png.is_file():
        return out_png

    with rasterio.open(tif) as src:
        b = src.bounds
        xmin, ymin, xmax, ymax = _mercator_box(b.left, b.bottom, b.right, b.top)
        height = max(1, int(round(width * (ymax - ymin) / (xmax - xmin))))
        with WarpedVRT(
            src,
            crs="EPSG:3857",
            resampling=Resampling.max,
            width=width,
            height=height,
            transform=from_bounds(xmin, ymin, xmax, ymax, width, height),
            nodata=float("nan"),
        ) as vrt:
            data = vrt.read(1, out_shape=(height, width), masked=False)

    with np.errstate(invalid="ignore"):
        lit = np.isfinite(data) & (data >= max(VALID_MIN, min_rad))
        norm = np.zeros_like(data, dtype=np.float32)
        if lit.any():
            vals = np.log10(np.maximum(data[lit], max(min_rad, 0.1)))
            if pct_stretch and vals.size > 16:
                lo, hi = float(np.percentile(vals, 2.0)), float(np.percentile(vals, 99.5))
                if hi <= lo:
                    hi = lo + 1.0
            else:
                lo = math.log10(max(min_rad, 0.1))
                hi = math.log10(max(max_rad, min_rad + 1.0))
            raw = np.clip((vals - lo) / (hi - lo), 0.0, 1.0)
            if abs(gamma - 1.0) > 1e-4:
                raw = np.power(raw, gamma)
            norm[lit] = raw

    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    if np.any(lit):
        rgba[lit, 0] = 255
        rgba[lit, 1] = np.clip(140.0 + norm[lit] * 115.0, 0, 255).astype(np.uint8)
        rgba[lit, 2] = np.clip(np.power(norm[lit], 1.6) * 220.0, 0, 255).astype(np.uint8)
        rgba[lit, 3] = np.clip(80.0 + norm[lit] * 175.0, 60, 255).astype(np.uint8)

    tmp = out_png.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp.png")
    Image.fromarray(rgba, "RGBA").save(tmp, optimize=True)
    tmp.replace(out_png)
    return out_png
