"""RGB temporal composite: three nights of a region in one picture, so a change between them shows as colour.

A port of the JPSS project's RGB composite onto the nightly GeoTIFFs. The earliest night goes to red, the middle to green, the latest to blue. Each night is the brighter of the two satellites,
cells under the lowest light that counts are no data, then log10; ONE stretch (2nd to 99.5th percentile of all three nights together) is applied to every channel, so equal light on all three
nights is grey or white and no light is black. The "change intensity" view is the per-cell spread (standard deviation) of the three log values, drawn with a heat ramp capped at its 99th percentile.

  white / grey   no change            red     bright only on the earliest night       blue    bright only on the latest night
  yellow         bright, then dark     cyan    dark, then bright                       green / magenta   a change in the middle night only

Nights usable over the region are those where at least 40% of the cells were seen. Sliding triplets (night i, i+1, i+2) over the newest 12 usable nights are offered.
"""
from __future__ import annotations

import json
from datetime import date
from typing import Any, Optional

import numpy as np

from ..domain import VALID_MIN
from . import intensity
from .clip import _token
from .spikes import MAX_SPAN_DEG, TooBig, _read_night

MIN_COVERAGE = 0.40
MAX_NIGHTS = 12
N_RANDOM = 8
SEED = 42
MAX_STACK_CELLS = 40_000_000
WIDTH = 1600
LEGEND = [("White or grey", "no change: the same light on all three nights"), ("Red", "bright only on the red (first) night"), ("Blue", "bright only on the blue (third) night"),
          ("Yellow", "bright on the red and green nights, then dark"), ("Cyan", "dark on the red night, bright after"), ("Green or magenta", "a change on the green (middle) night only")]
LEGEND_COLOURS = ["#e5e5e5", "#ff3b30", "#3b6bff", "#f5d34a", "#35d6e0", "#6fdc6f"]


def _bounds(geometry: dict[str, Any]) -> tuple[float, float, float, float]:
    from shapely.geometry import shape

    w, s, e, n = shape(geometry).bounds
    if (e - w) > MAX_SPAN_DEG or (n - s) > MAX_SPAN_DEG:
        raise TooBig(f"The region is wider than {MAX_SPAN_DEG:g} degrees; a composite is made over a region, draw a smaller one.")
    return w, s, e, n


def rgb_plan(geometry: dict[str, Any], min_coverage: float = MIN_COVERAGE) -> dict[str, Any]:
    """The nights of this region and which are usable (how much of the region was seen), and the sliding triplets over the newest usable ones."""
    bounds = _bounds(geometry)
    seen: dict[str, dict[str, Any]] = {}
    from . import dates as _dates

    cov_thr = max(0.0, min(1.0, float(min_coverage)))
    for d in _dates():
        day = date.fromisoformat(d["date"])
        a, _ = _read_night(day, bounds)
        if a is None:
            continue
        cov = float(np.isfinite(a).mean())
        seen[d["date"]] = {"date": d["date"], "coverage": round(cov, 3), "usable": cov >= cov_thr and d["state"] == "accepted"}
    nights = sorted(seen.values(), key=lambda r: r["date"])
    usable = [n["date"] for n in nights if n["usable"]][-MAX_NIGHTS:]
    triplets = [usable[i:i + 3] for i in range(len(usable) - 2)]
    return {"nights": nights, "usable": usable, "triplets": triplets, "random": random_triplets(usable), "min_coverage": cov_thr}


def random_triplets(usable: list[str], count: int = N_RANDOM, seed: int = SEED) -> list[list[str]]:
    """Seeded random sets of three usable nights (each in date order), so the same region always offers the same ones; sets that are plain neighbours (already in the sliding list) are left out."""
    import itertools
    import random

    if len(usable) < 4:
        return []
    sliding = {tuple(usable[i:i + 3]) for i in range(len(usable) - 2)}
    pool = [c for c in itertools.combinations(usable, 3) if c not in sliding]
    random.Random(seed).shuffle(pool)
    return [list(c) for c in sorted(pool[:count])]


def _heat(u: np.ndarray) -> np.ndarray:
    stops = [(0.0, (0, 0, 0)), (0.35, (180, 30, 20)), (0.7, (255, 170, 30)), (1.0, (255, 255, 230))]
    rgb = np.stack([np.interp(u, [s[0] for s in stops], [s[1][c] for s in stops]) for c in range(3)], axis=-1).astype(np.uint8)
    return rgb


def _smooth(a: np.ndarray, sigma: float) -> np.ndarray:
    """Validity-weighted Gaussian smoothing of a night (cells with no data are not blurred in), kept only where the night had data: it calms cell-to-cell speckle without inventing light anywhere."""
    if sigma <= 0:
        return a
    from scipy.ndimage import gaussian_filter

    ok = np.isfinite(a) & (a >= VALID_MIN)
    num = gaussian_filter(np.where(ok, a, 0.0), sigma, mode="nearest")
    den = gaussian_filter(ok.astype("float64"), sigma, mode="nearest")
    with np.errstate(invalid="ignore", divide="ignore"):
        out = np.where(ok & (den > 0.05), num / den, np.nan)
    return out


def _render(
    geometry: dict[str, Any],
    days: list[date],
    view: str,
    smooth: float = 0.0,
    median_filter: bool = False,
    min_neighbors: int = 1,
) -> dict[str, Any]:
    """The pixels of a composite: the three nights as log10 over the region, and the picture (RGB or the change heat map) with its transparency, plus the stretch used."""
    from . import filters

    bounds = _bounds(geometry)
    stack, tr, coverage = [], None, []
    for d in days:
        a, t = _read_night(d, bounds)
        if a is None:
            raise LookupError(f"The region is outside the raster on {d.isoformat()}.")
        if tr is None:
            tr = t
        if stack and a.shape != stack[0].shape:
            raise LookupError("The nights do not share a grid over this region.")
        if a.size > MAX_STACK_CELLS:
            raise TooBig("The region has too many cells for a composite; draw a smaller one.")
        coverage.append(round(float(np.isfinite(a).mean()), 3))
        if median_filter or int(min_neighbors) > 1:
            a = filters.apply_clean_filters(a, median_filter=median_filter, min_neighbors=min_neighbors)
        a = _smooth(a, smooth)
        with np.errstate(invalid="ignore", divide="ignore"):
            a = np.where(a >= VALID_MIN, a, np.nan)
            stack.append(np.log10(a))
    logs = np.stack(stack)                                           # 3 x H x W
    finite = logs[np.isfinite(logs)]
    if finite.size == 0:
        raise LookupError("There is no light over this region on these nights.")
    lo, hi = float(np.percentile(finite, 2)), float(np.percentile(finite, 99.5))
    hi = hi if hi > lo else lo + 1e-6
    if view == "rgb":
        unit = np.clip((logs - lo) / (hi - lo), 0, 1)
        rgb = (np.nan_to_num(unit, nan=0.0) * 255).astype(np.uint8)       # no light = black
        img = np.moveaxis(rgb, 0, -1)                                     # first night -> R, second -> G, third -> B
        alpha = np.where(np.isfinite(logs).any(axis=0), 255, 0).astype(np.uint8)
    else:
        with np.errstate(invalid="ignore"):
            sd = np.where(np.isfinite(logs).all(axis=0), np.std(logs, axis=0), np.nan)
        top = np.nanpercentile(sd, 99) if np.isfinite(sd).any() else 1.0
        u = np.clip(np.nan_to_num(sd, nan=0.0) / (top if top > 0 else 1.0), 0, 1)
        img = _heat(u)
        alpha = np.where(np.isfinite(sd), 255, 0).astype(np.uint8)
    return {"img": img, "alpha": alpha, "tr": tr, "coverage": coverage, "logs": logs, "stretch": (lo, hi), "bounds": bounds}


def _check(days: list[date], view: str, keep_order: bool) -> list[date]:
    if len(days) != 3 or len(set(days)) != 3:
        raise ValueError("Choose three different nights.")
    if view not in ("rgb", "change"):
        raise ValueError("view must be rgb or change")
    return list(days) if keep_order else sorted(days)


def rgb_composite(
    geometry: dict[str, Any],
    days: list[date],
    view: str = "rgb",
    width: int = WIDTH,
    keep_order: bool = False,
    smooth: float = 0.0,
    median_filter: bool = False,
    min_neighbors: int = 1,
) -> dict[str, Any]:
    """The composite (or the change-intensity picture) of three nights over a region: a picture token, its corners, and how much of the region was seen on each night.
    By default the nights are put in date order; with ``keep_order`` the first night is red, the second green, the third blue."""
    days = _check(days, view, keep_order)
    _bounds(geometry)
    best = intensity._best(sorted(days)[-1])
    token = _token(best, ["rgb", view, [d.isoformat() for d in days], geometry, round(float(smooth), 2), bool(median_filter), int(min_neighbors)])
    meta_f = intensity.cache_dir() / f"clip_{token}.json"
    if meta_f.is_file() and (intensity.cache_dir() / f"clip_{token}.png").is_file():
        return {**json.loads(meta_f.read_text(encoding="utf-8")), "view": view, "dates": [d.isoformat() for d in days], "legend": LEGEND}
    r = _render(geometry, days, view, smooth, median_filter=median_filter, min_neighbors=min_neighbors)
    meta = _warp_png(best, r["img"], r["alpha"], r["tr"], token, width)
    meta_f.write_text(json.dumps(meta), encoding="utf-8")
    return {**meta, "view": view, "dates": [d.isoformat() for d in days], "coverage": r["coverage"], "legend": LEGEND}


def _warp_png(best: dict[str, Any], img: np.ndarray, alpha: np.ndarray, tr: Any, token: str, width: int) -> dict[str, Any]:
    from PIL import Image
    from rasterio.enums import Resampling
    from rasterio.transform import from_bounds
    from rasterio.warp import reproject

    h, w = alpha.shape
    west, north = tr * (0, 0)
    east, south = tr * (w, h)
    xmin, ymin, xmax, ymax = intensity._mercator_box(west, south, east, north)
    width = max(64, min(width, w * 4))
    height = max(1, int(round(width * (ymax - ymin) / (xmax - xmin))))
    dst_tr = from_bounds(xmin, ymin, xmax, ymax, width, height)
    out = np.zeros((height, width, 4), dtype=np.uint8)
    for ch in range(3):
        d = np.zeros((height, width), dtype="float32")
        reproject(source=img[..., ch].astype("float32"), destination=d, src_transform=tr, src_crs="EPSG:4326", dst_transform=dst_tr, dst_crs="EPSG:3857", resampling=Resampling.bilinear)
        out[..., ch] = np.clip(d, 0, 255).astype(np.uint8)
    a = np.zeros((height, width), dtype="float32")
    reproject(source=alpha.astype("float32"), destination=a, src_transform=tr, src_crs="EPSG:4326", dst_transform=dst_tr, dst_crs="EPSG:3857", resampling=Resampling.nearest)
    out[..., 3] = np.clip(a, 0, 255).astype(np.uint8)
    png = intensity.cache_dir() / f"clip_{token}.png"
    tmp = png.with_suffix(".tmp.png")
    Image.fromarray(out, "RGBA").save(tmp, optimize=True)
    tmp.replace(png)
    return {"token": token, "date": best["date"], "coordinates": [[west, north], [east, north], [east, south], [west, south]]}
