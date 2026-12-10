"""Light inside a chosen area only: the night's light cut to a polygon (a region) or to a set of map tiles (a border corridor), measured and drawn as one transparent picture.

The corridor comes from the platform's own border engine as runs of zoom-15 map tiles `[row, first_x, last_x]` per part, so a night-light corridor is exactly the satellite Border scan's
(same border, same tiles on each side). Nothing outside the area is drawn: that is the point of the picture. The look is the JPSS area frame: log stretch 1 to 100 nW, orange to white.
Answers and pictures are kept on disk (the cache folder) keyed by night, satellite, version and the area.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Optional

import numpy as np

from ..domain import AVERAGE_MAX, LOW_MAX, VALID_MIN
from ..infrastructure import nas_paths
from . import intensity

TILE_ZOOM = 15
MAX_RUNS = 400_000
TOKEN = re.compile(r"^\d{4}-\d{2}-\d{2}_[0-9a-f]{16}$")
_STOPS = ((0.0, (255, 120, 20)), (0.45, (255, 200, 60)), (1.0, (255, 250, 225)))


class TooManyTiles(ValueError):
    pass


def tile_box(x: int, y: int, zoom: int = TILE_ZOOM) -> tuple[float, float, float, float]:
    """(west, south, east, north) of a slippy-map tile."""
    n = 2 ** zoom
    west, east = x / n * 360 - 180, (x + 1) / n * 360 - 180
    north = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    south = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n))))
    return west, south, east, north


def _colorize(a: np.ndarray) -> np.ndarray:
    with np.errstate(invalid="ignore", divide="ignore"):
        lit = np.isfinite(a) & (a >= 1.0)
        t = np.clip((np.log10(np.where(lit, a, 1.0)) - 0.0) / 2.0, 0, 1)
    rgba = np.zeros(a.shape + (4,), dtype=np.uint8)
    for ch in range(3):
        rgba[..., ch] = np.interp(t, [s[0] for s in _STOPS], [s[1][ch] for s in _STOPS]).astype(np.uint8)
    rgba[..., 3] = np.where(lit, (110 + 145 * t).astype(np.uint8), 0)
    return rgba


def _stat(v: np.ndarray) -> dict[str, Any]:
    ok = v[np.isfinite(v) & (v >= VALID_MIN)]
    return {"lit": int(ok.size), "mean": float(ok.mean()) if ok.size else None, "peak": float(ok.max()) if ok.size else None, "sum": float(ok.sum()) if ok.size else 0.0,
            "low": int((ok < LOW_MAX).sum()), "average": int(((ok >= LOW_MAX) & (ok < AVERAGE_MAX)).sum()), "high": int((ok >= AVERAGE_MAX).sum())}


def _render(best: dict[str, Any], data: np.ndarray, tr: Any, mask: np.ndarray, token: str, width: int) -> dict[str, Any]:
    """Draw the lit cells of `mask` (everything else transparent) in Web Mercator over the mask's own extent; keep the picture and its corners."""
    from PIL import Image
    from rasterio.enums import Resampling
    from rasterio.transform import from_bounds
    from rasterio.warp import reproject

    ys, xs = np.nonzero(mask)
    if ys.size == 0:
        raise LookupError("The area holds no cells of this night's raster.")
    r0, r1, c0, c1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    west, north = tr * (c0, r0)
    east, south = tr * (c1, r1)
    sub = np.where(mask[r0:r1, c0:c1], data[r0:r1, c0:c1], np.nan).astype("float32")
    sub_tr = tr * tr.translation(c0, r0)
    xmin, ymin, xmax, ymax = intensity._mercator_box(west, south, east, north)
    width = max(64, min(width, int(max(1, c1 - c0)) * 4))
    height = max(1, int(round(width * (ymax - ymin) / (xmax - xmin))))
    dst = np.full((height, width), np.nan, dtype="float32")
    reproject(source=sub, destination=dst, src_transform=sub_tr, src_crs="EPSG:4326", dst_transform=from_bounds(xmin, ymin, xmax, ymax, width, height), dst_crs="EPSG:3857",
              resampling=Resampling.max, src_nodata=float("nan"), dst_nodata=float("nan"))
    png = intensity.cache_dir() / f"clip_{token}.png"
    tmp = png.with_suffix(".tmp.png")
    Image.fromarray(_colorize(dst), "RGBA").save(tmp, optimize=True)
    tmp.replace(png)
    meta = {"token": token, "date": best["date"], "coordinates": [[west, north], [east, north], [east, south], [west, south]]}
    (intensity.cache_dir() / f"clip_{token}.json").write_text(json.dumps(meta), encoding="utf-8")
    return meta


def _token(best: dict[str, Any], key: Any) -> str:
    h = hashlib.sha1(json.dumps([best["satellite"], best["version"], key], sort_keys=True, default=str).encode()).hexdigest()[:16]
    return f"{best['date']}_{h}"


def clip_file(token: str) -> Path:
    """The kept picture of a token (LookupError when there is none; the token is checked, so no path can be injected)."""
    if not TOKEN.match(token):
        raise LookupError("unknown picture")
    f = intensity.cache_dir() / f"clip_{token}.png"
    if not f.is_file():
        raise LookupError("the picture is not there (measure the area again)")
    return f


def clip_polygon(day, geometry: dict[str, Any], label: str = "area", width: int = 1800) -> dict[str, Any]:
    """The night's light inside a polygon: statistics, a picture and its corners. Kept on disk by night and shape."""
    import rasterio
    from rasterio.features import geometry_mask
    from shapely.geometry import shape

    best = intensity._best(day)
    token = _token(best, geometry)
    done = intensity.cache_dir() / f"clip_{token}.json"
    stat_f = intensity.cache_dir() / f"clip_{token}_stat.json"
    if done.is_file() and stat_f.is_file() and (intensity.cache_dir() / f"clip_{token}.png").is_file():
        return {**json.loads(done.read_text(encoding="utf-8")), "stat": json.loads(stat_f.read_text(encoding="utf-8")), "label": label}
    shp = shape(geometry)
    with rasterio.open(nas_paths.resolve(best["tif"])) as src:
        from rasterio.windows import Window, from_bounds

        w, s, e, n = shp.bounds
        b = src.bounds
        if e < b.left or w > b.right or n < b.bottom or s > b.top:
            raise LookupError("The area is outside the night-light raster.")
        win = from_bounds(max(w, b.left), max(s, b.bottom), min(e, b.right), min(n, b.top), transform=src.transform)
        win = Window(int(np.floor(win.col_off)), int(np.floor(win.row_off)), int(np.ceil(win.width)) + 1, int(np.ceil(win.height)) + 1).intersection(Window(0, 0, src.width, src.height))
        data = src.read(1, window=win, masked=False).astype("float64")
        tr = src.window_transform(win)
        mask = ~geometry_mask([geometry], out_shape=data.shape, transform=tr, all_touched=False)
    if not mask.any():                                    # smaller than one cell: the cell under its centre
        c = shp.representative_point()
        col, row = ~tr * (c.x, c.y)
        mask[min(max(int(row), 0), mask.shape[0] - 1), min(max(int(col), 0), mask.shape[1] - 1)] = True
    meta = _render(best, data, tr, mask, token, width)
    stat = {**_stat(data[mask]), "cells": int(mask.sum())}
    stat_f.write_text(json.dumps(stat), encoding="utf-8")
    return {**meta, "stat": stat, "label": label}


def clip_tiles(day, runs: dict[str, list[list[int]]], zoom: int = TILE_ZOOM, width: int = 2400) -> dict[str, Any]:
    """The night's light inside a set of map tiles, per label (a border and its part: `PAK:india`) and in total, with one picture of the union.

    `runs` maps a label to tile runs `[row, first_x, last_x]`. A corridor beyond MAX_RUNS runs is refused with a sentence (narrow it or pick fewer borders).
    """
    import rasterio
    from rasterio.windows import Window

    n_runs = sum(len(v) for v in runs.values())
    if n_runs == 0:
        raise LookupError("The corridor is empty.")
    if n_runs > MAX_RUNS:
        raise TooManyTiles(f"The corridor is too large to measure ({n_runs:,} tile runs); narrow it or choose fewer borders.")
    best = intensity._best(day)
    token = _token(best, [zoom, {k: v for k, v in sorted(runs.items())}])
    stat_f = intensity.cache_dir() / f"clip_{token}_stat.json"
    meta_f = intensity.cache_dir() / f"clip_{token}.json"
    if stat_f.is_file() and meta_f.is_file() and (intensity.cache_dir() / f"clip_{token}.png").is_file():
        return {**json.loads(meta_f.read_text(encoding="utf-8")), **json.loads(stat_f.read_text(encoding="utf-8"))}
    xs0 = min(r[1] for v in runs.values() for r in v)
    xs1 = max(r[2] for v in runs.values() for r in v)
    ys0 = min(r[0] for v in runs.values() for r in v)
    ys1 = max(r[0] for v in runs.values() for r in v)
    w, _s, _e, n = tile_box(xs0, ys0, zoom)
    _w, s, e, _n = tile_box(xs1, ys1, zoom)
    with rasterio.open(nas_paths.resolve(best["tif"])) as src:
        b = src.bounds
        if e < b.left or w > b.right or n < b.bottom or s > b.top:
            raise LookupError("The corridor is outside the night-light raster.")
        inv = ~src.transform
        c0, r1 = inv * (max(w, b.left), max(s, b.bottom))
        c1, r0 = inv * (min(e, b.right), min(n, b.top))
        win = Window(int(np.floor(c0)), int(np.floor(r0)), int(np.ceil(c1 - c0)) + 1, int(np.ceil(r1 - r0)) + 1).intersection(Window(0, 0, src.width, src.height))
        data = src.read(1, window=win, masked=False).astype("float64")
        tr = src.window_transform(win)
    inv = ~tr
    masks: dict[str, np.ndarray] = {}
    for label, rr in runs.items():
        m = np.zeros(data.shape, dtype=bool)
        for y, x0, x1 in rr:
            west, _so, _ea, north = tile_box(x0, y, zoom)
            _we, south, east, _no = tile_box(x1, y, zoom)
            ca, ra = inv * (west, north)
            cb, rb = inv * (east, south)
            # cells whose centre is inside the run: from the first centre at or after the west / north edge to the last before the east / south edge
            ci0, ci1 = int(math.ceil(min(ca, cb) - 0.5)), int(math.ceil(max(ca, cb) - 0.5))
            ri0, ri1 = int(math.ceil(min(ra, rb) - 0.5)), int(math.ceil(max(ra, rb) - 0.5))
            if ci1 > 0 and ri1 > 0 and ci0 < m.shape[1] and ri0 < m.shape[0]:
                m[max(ri0, 0):ri1, max(ci0, 0):ci1] = True
        masks[label] = m
    union = np.zeros(data.shape, dtype=bool)
    for m in masks.values():
        union |= m
    meta = _render(best, data, tr, union, token, width)
    out = {"total": {**_stat(data[union]), "cells": int(union.sum())}, "parts": {k: {**_stat(data[m]), "cells": int(m.sum())} for k, m in masks.items()}}
    stat_f.write_text(json.dumps(out), encoding="utf-8")
    return {**meta, **out}


def clip_areas(day, areas: dict[str, dict[str, Any]], key: Any, width: int = 2400) -> dict[str, Any]:
    """The night's light inside several labelled polygons (a border corridor's sides, in exact km), per label and in total, with one picture of the union.

    `areas` maps a label (`PAK:india`) to a GeoJSON geometry; `key` identifies the request for the cache (the borders, the distances).
    """
    import rasterio
    from rasterio.features import geometry_mask
    from rasterio.windows import Window, from_bounds
    from shapely.geometry import shape
    from shapely.ops import unary_union

    if not areas:
        raise LookupError("The corridor is empty.")
    best = intensity._best(day)
    token = _token(best, ["areas", key])
    stat_f = intensity.cache_dir() / f"clip_{token}_stat.json"
    meta_f = intensity.cache_dir() / f"clip_{token}.json"
    if stat_f.is_file() and meta_f.is_file() and (intensity.cache_dir() / f"clip_{token}.png").is_file():
        return {**json.loads(meta_f.read_text(encoding="utf-8")), **json.loads(stat_f.read_text(encoding="utf-8"))}
    shapes = {k: shape(g) for k, g in areas.items()}
    w, s, e, n = unary_union(list(shapes.values())).bounds
    with rasterio.open(nas_paths.resolve(best["tif"])) as src:
        b = src.bounds
        if e < b.left or w > b.right or n < b.bottom or s > b.top:
            raise LookupError("The corridor is outside the night-light raster.")
        win = from_bounds(max(w, b.left), max(s, b.bottom), min(e, b.right), min(n, b.top), transform=src.transform)
        win = Window(int(np.floor(win.col_off)), int(np.floor(win.row_off)), int(np.ceil(win.width)) + 1, int(np.ceil(win.height)) + 1).intersection(Window(0, 0, src.width, src.height))
        data = src.read(1, window=win, masked=False).astype("float64")
        tr = src.window_transform(win)
    masks = {k: ~geometry_mask([areas[k]], out_shape=data.shape, transform=tr, all_touched=False) for k in shapes}
    union = np.zeros(data.shape, dtype=bool)
    for m in masks.values():
        union |= m
    meta = _render(best, data, tr, union, token, width)
    out = {"total": {**_stat(data[union]), "cells": int(union.sum())}, "parts": {k: {**_stat(data[m]), "cells": int(m.sum())} for k, m in masks.items()}}
    stat_f.write_text(json.dumps(out), encoding="utf-8")
    return {**meta, **out}
