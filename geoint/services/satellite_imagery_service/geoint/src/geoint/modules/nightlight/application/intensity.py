"""What a whole night looks like: the share of lit cells in each brightness class, and a transparent picture of one class (the Low / Average / High layers of the map).

Both read the night's GeoTIFF block by block (never the whole 21600 x 37200 grid) and keep the answer on disk, keyed by night, satellite and version, so a re-delivered night is
measured again and an unchanged one never is. The cache folder is the only place this module writes.
"""
from __future__ import annotations

import json
import math
import os
import threading
from pathlib import Path
from typing import Any, Optional

import numpy as np

from ..domain import AVERAGE_MAX, LOW_MAX, VALID_MIN
from ..infrastructure import nas_paths, repository

TIERS = ("low", "average", "high")
TIER_RGB = {"low": (56, 189, 248), "average": (250, 204, 21), "high": (239, 68, 68)}
DECIMATION = 6                 # the statistics read every 6th cell each way (a 36th of the grid): shares and percentiles are what they show, not exact counts
EARTH = 6378137.0


def cache_dir() -> Path:
    """Return a writable cache directory, falling back to /tmp/nightlight-cache when the main path is not writable."""
    main = Path(os.environ.get("GEOINT_NIGHTLIGHT_CACHE", "/data/workspace/nightlight-cache"))
    try:
        main.mkdir(parents=True, exist_ok=True)
        probe = main / ".write_probe"
        probe.touch()
        probe.unlink(missing_ok=True)
        return main
    except OSError:
        fallback = Path("/tmp/nightlight-cache")
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def _best(day, satellite: Optional[str] = None) -> dict[str, Any]:
    from . import pick_product

    best = pick_product(repository.get_night(day), satellite)
    if not best:
        raise LookupError(f"no night {day.isoformat()}" + (f" ({satellite})" if satellite else ""))
    return best


def _stem(best: dict[str, Any]) -> str:
    return f"{best['date']}_{best['satellite']}_{best['version']}"


def _thr_tag(low_max: float, avg_max: float, median_filter: bool = False, min_neighbors: int = 1) -> str:
    parts: list[str] = []
    if not (abs(low_max - LOW_MAX) < 1e-6 and abs(avg_max - AVERAGE_MAX) < 1e-6):
        parts.append(f"t{low_max:g}-{avg_max:g}")
    if median_filter:
        parts.append("med")
    if int(min_neighbors) > 1:
        parts.append(f"n{int(min_neighbors)}")
    return ("_" + "_".join(parts)) if parts else ""


def night_stats(
    day,
    satellite: Optional[str] = None,
    low_max: float = LOW_MAX,
    avg_max: float = AVERAGE_MAX,
    median_filter: bool = False,
    min_neighbors: int = 1,
) -> dict[str, Any]:
    """Shares of the lit cells in Low / Average / High, and the mean, median, p90 and peak, over a thinned read of the night (kept on disk)."""
    from . import filters

    best = _best(day, satellite)
    tag = _thr_tag(low_max, avg_max, median_filter, min_neighbors)
    f = cache_dir() / f"{_stem(best)}_stats{tag}.json"
    if f.is_file():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    import rasterio

    with rasterio.open(nas_paths.resolve(best["tif"])) as src:
        data = src.read(1, out_shape=(max(1, src.height // DECIMATION), max(1, src.width // DECIMATION)), masked=False).astype("float64")
    if median_filter or int(min_neighbors) > 1:
        data = filters.apply_clean_filters(data, median_filter=median_filter, min_neighbors=min_neighbors)
    ok = data[np.isfinite(data) & (data >= VALID_MIN)]
    n = int(ok.size)
    out: dict[str, Any] = {"date": best["date"], "satellite": best["satellite"], "version": best["version"], "sampled_cells": n, "sampling": f"1 in {DECIMATION * DECIMATION} cells",
                           "accepted_cells": int(best["valid_cells"]), "low_max": float(low_max), "avg_max": float(avg_max),
                           "median_filter": bool(median_filter), "min_neighbors": int(min_neighbors),
                           "classes": {k: {"cells": 0, "share": 0.0} for k in TIERS}, "mean": None, "median": None, "p90": None, "max": None}
    if n:
        counts = {"low": int((ok < low_max).sum()), "average": int(((ok >= low_max) & (ok < avg_max)).sum()), "high": int((ok >= avg_max).sum())}
        out["classes"] = {k: {"cells": v, "share": round(100.0 * v / n, 2)} for k, v in counts.items()}
        out.update(mean=float(ok.mean()), median=float(np.median(ok)), p90=float(np.percentile(ok, 90)), max=float(ok.max()))
    f.write_text(json.dumps(out), encoding="utf-8")
    return out


def _mercator_box(west: float, south: float, east: float, north: float) -> tuple[float, float, float, float]:
    y = lambda lat: EARTH * math.log(math.tan(math.pi / 4 + math.radians(max(-85.0, min(85.0, lat))) / 2))
    return EARTH * math.radians(west), y(south), EARTH * math.radians(east), y(north)


def _warp_night(best: dict[str, Any], width: int) -> np.ndarray:
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.transform import from_bounds
    from rasterio.vrt import WarpedVRT

    src_path = nas_paths.resolve(best["tif"])
    if not src_path.is_file():
        raise LookupError(f"raster for {best['date']} is not on the volume")
    with rasterio.open(src_path) as src:
        b = src.bounds
        xmin, ymin, xmax, ymax = _mercator_box(b.left, b.bottom, b.right, b.top)
        height = max(1, int(round(width * (ymax - ymin) / (xmax - xmin))))
        with WarpedVRT(src, crs="EPSG:3857", resampling=Resampling.max, width=width, height=height, transform=from_bounds(xmin, ymin, xmax, ymax, width, height), nodata=float("nan")) as vrt:
            return vrt.read(1, out_shape=(height, width), masked=False)       # max keeps the brightest cell under each picture pixel, so a small light is never dropped


def _save_rgba(rgba: np.ndarray, f: Path) -> Path:
    from PIL import Image

    tmp = f.with_suffix(".tmp.png")
    Image.fromarray(rgba, "RGBA").save(tmp, optimize=True)
    tmp.replace(f)
    return f


def tier_png(
    day,
    tier: str,
    width: int = 3100,
    satellite: Optional[str] = None,
    low_max: float = LOW_MAX,
    avg_max: float = AVERAGE_MAX,
    median_filter: bool = False,
    min_neighbors: int = 1,
) -> Path:
    """A transparent PNG, in Web Mercator over the raster's extent (the footprint the map already has), where only the cells of one brightness class are coloured."""
    from . import filters

    if tier not in TIERS:
        raise LookupError(f"unknown class {tier!r}")
    best = _best(day, satellite)
    tag = _thr_tag(low_max, avg_max, median_filter, min_neighbors)
    f = cache_dir() / f"{_stem(best)}_{tier}{tag}_{width}.png"
    if f.is_file():
        return f
    data = _warp_night(best, width)
    if median_filter or int(min_neighbors) > 1:
        data = filters.apply_clean_filters(data, median_filter=median_filter, min_neighbors=min_neighbors)
    with np.errstate(invalid="ignore"):
        lit = np.isfinite(data) & (data >= VALID_MIN)
        pick = {"low": lit & (data < low_max), "average": lit & (data >= low_max) & (data < avg_max), "high": lit & (data >= avg_max)}[tier]
    rgba = np.zeros((*data.shape, 4), dtype=np.uint8)
    rgba[pick] = (*TIER_RGB[tier], 235)
    return _save_rgba(rgba, f)


def bright_png(day, width: int = 3100) -> Path:
    """Fallback JPSS bright overlay (Web Mercator PNG in orange-to-cream) built from the GeoTIFF when no pre-rendered PNG exists."""
    best = _best(day)
    f = cache_dir() / f"{_stem(best)}_bright_{width}.png"
    if f.is_file():
        return f
    data = _warp_night(best, width)
    with np.errstate(invalid="ignore"):
        lit = np.isfinite(data) & (data >= max(VALID_MIN, 2.0))
        t = np.clip((np.log10(np.maximum(data[lit], 2.0)) - math.log10(2.0)) / (math.log10(100.0) - math.log10(2.0)), 0.0, 1.0)
    rgba = np.zeros((*data.shape, 4), dtype=np.uint8)
    if np.any(lit):
        rgba[lit, 0] = 255
        rgba[lit, 1] = np.clip(140.0 + t * 110.0, 0, 255).astype(np.uint8)
        rgba[lit, 2] = np.clip(30.0 + t * 195.0, 0, 255).astype(np.uint8)
        rgba[lit, 3] = np.clip(165.0 + t * 90.0, 0, 255).astype(np.uint8)
    return _save_rgba(rgba, f)


def display_png(
    day,
    width: int = 4800,
    satellite: Optional[str] = None,
    min_rad: float = 2.0,
    max_rad: float = 100.0,
    gamma: float = 1.0,
    pct_stretch: bool = False,
    median_filter: bool = False,
    min_neighbors: int = 1,
) -> Path:
    """Web Mercator JPSS-look PNG synthesised from the night's radiance GeoTIFF."""
    from . import filters

    best = _best(day, satellite)
    if int(best.get("valid_cells") or 0) <= 0:
        raise LookupError(f"no display picture for {day.isoformat()}")
    tif = nas_paths.resolve(best["tif"])
    if not tif.is_file():
        raise LookupError(f"the radiance raster of {day.isoformat()} is not on the volume")

    rng_tag = "_pct" if pct_stretch else f"_r{min_rad:g}-{max_rad:g}"
    gam_tag = f"_g{gamma:g}" if abs(gamma - 1.0) > 1e-4 else ""
    flt_tag = ("_med" if median_filter else "") + (f"_n{int(min_neighbors)}" if int(min_neighbors) > 1 else "")
    f = cache_dir() / f"{_stem(best)}_display_{width}{rng_tag}{gam_tag}{flt_tag}.png"
    if f.is_file():
        return f
    import rasterio
    from PIL import Image
    from rasterio.enums import Resampling
    from rasterio.transform import from_bounds
    from rasterio.vrt import WarpedVRT

    with rasterio.open(tif) as src:
        b = src.bounds
        xmin, ymin, xmax, ymax = _mercator_box(b.left, b.bottom, b.right, b.top)
        height = max(1, int(round(width * (ymax - ymin) / (xmax - xmin))))
        with WarpedVRT(src, crs="EPSG:3857", resampling=Resampling.max, width=width, height=height, transform=from_bounds(xmin, ymin, xmax, ymax, width, height), nodata=float("nan")) as vrt:
            data = vrt.read(1, out_shape=(height, width), masked=False)
    if median_filter or int(min_neighbors) > 1:
        data = filters.apply_clean_filters(data.astype("float64"), median_filter=median_filter, min_neighbors=min_neighbors)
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
    tmp = f.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp.png")
    Image.fromarray(rgba, "RGBA").save(tmp, optimize=True)
    tmp.replace(f)
    return f
