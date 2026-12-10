"""Lit spots at sea for one night (VIIRS DNB) compared with logged AIS positions.

Maritime = inside the sea-only EEZ polygons. Each lit cell is classed:
  platform - within PLATFORM_KM of a listed offshore rig
  ais      - an AIS report within MATCH_KM was logged on that UTC date
  no_ais   - lit, no AIS report nearby (NOT proof of anything: AIS coverage is partial)
  unknown  - there is no AIS log for that date, so no comparison is possible
AIS history only exists from the day logging started, so older nights return "unknown".
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BBOX = (45.0, -5.0, 105.0, 30.0)          # W, S, E, N  (same as the AIS box)
GRID_W, GRID_N, PX_PER_DEG, FACTOR = 25.0, 75.0, 240, 6   # raster grid; 6x6 px (~2.7 km) cells
MATCH_KM, PLATFORM_KM = 10.0, 3.0
_cache: dict[tuple, dict[str, Any]] = {}
_CACHE_MAX = 16   # bounded: oldest entry is evicted (dicts keep insertion order)


def _tifs(date: str) -> list[Path]:
    y, m, d = date.split("-")
    base = PROJECT_ROOT / "outputs/nightly" / y / m
    return [p for n in (20, 21) if (p := base / f"vnl_noaa{n}_{y}{m}{d}_radiance.tif").is_file()]


def _cells(tifs: list[Path], threshold: float) -> np.ndarray:
    import rasterio
    w, s, e, n = BBOX
    r0, r1 = int((GRID_N - n) * PX_PER_DEG), int((GRID_N - s) * PX_PER_DEG)
    c0, c1 = int((w - GRID_W) * PX_PER_DEG), int((e - GRID_W) * PX_PER_DEG)
    srcs = [rasterio.open(p) for p in tifs]
    out = []
    try:
        for r in range(r0, r1, 768):
            rows = min(768, r1 - r) // FACTOR * FACTOR
            if rows <= 0:
                break
            win = rasterio.windows.Window(c0, r, (c1 - c0) // FACTOR * FACTOR, rows)
            strip = None
            for src in srcs:
                a = src.read(1, window=win).astype(np.float32)
                a[~np.isfinite(a) | (a < 0)] = 0
                strip = a if strip is None else np.maximum(strip, a)
            blk = strip.reshape(rows // FACTOR, FACTOR, -1, FACTOR).max(axis=(1, 3))
            ii, jj = np.nonzero(blk >= threshold)
            lat = GRID_N - (r + (ii + 0.5) * FACTOR) / PX_PER_DEG
            lon = GRID_W + (c0 + (jj + 0.5) * FACTOR) / PX_PER_DEG
            out.append(np.column_stack([lat, lon, blk[ii, jj]]))
    finally:
        for src in srcs:
            src.close()
    return np.vstack(out) if out else np.empty((0, 3))


def _in_sea(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    import shapely
    from shapely.geometry import shape
    data = json.loads((PROJECT_ROOT / "service/assets/eez_south_asia.geojson").read_text(encoding="utf-8"))
    sea = shapely.union_all([shape(f["geometry"]) for f in data["features"]])
    shapely.prepare(sea)
    return shapely.contains_xy(sea, lon, lat)


def _km(lat1, lon1, lat2, lon2):
    p = np.pi / 180
    a = np.sin((lat2 - lat1) * p / 2) ** 2 + np.cos(lat1 * p) * np.cos(lat2 * p) * np.sin((lon2 - lon1) * p / 2) ** 2
    return 12742 * np.arcsin(np.sqrt(a))


def _nearest_km(lat, lon, plat, plon):
    if len(plat) == 0:
        return np.full(len(lat), np.inf)
    out = np.empty(len(lat))
    for i in range(0, len(lat), 500):
        d = _km(lat[i:i + 500, None], lon[i:i + 500, None], plat[None, :], plon[None, :])
        out[i:i + 500] = d.min(axis=1)
    return out


def _ais_points(date: str):
    f = PROJECT_ROOT / "outputs/maritime/ais_history" / f"{date}.jsonl"
    if not f.is_file():
        return None
    rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
    return np.array([r["lat"] for r in rows], float), np.array([r["lon"] for r in rows], float), len({r["mmsi"] for r in rows})


def lit_vs_ais(date: str, threshold: float = 5.0) -> dict[str, Any]:
    tifs = _tifs(date)
    if not tifs:
        return {"status": "error", "message": f"No DNB raster for {date}"}
    ais = _ais_points(date)
    key = (date, threshold, ais[2] if ais else 0, len(ais[0]) if ais else 0)
    if key in _cache:
        return _cache[key]
    cells = _cells(tifs, threshold)
    if len(cells):
        cells = cells[_in_sea(cells[:, 0], cells[:, 1])]
    rigs = json.loads((PROJECT_ROOT / "service/assets/india_offshore_rigs.geojson").read_text(encoding="utf-8"))["features"]
    rlat = np.array([f["properties"]["LAT_DD"] for f in rigs], float)
    rlon = np.array([f["properties"]["LON_DD"] for f in rigs], float)
    d_rig = _nearest_km(cells[:, 0], cells[:, 1], rlat, rlon) if len(cells) else np.array([])
    d_ais = _nearest_km(cells[:, 0], cells[:, 1], ais[0], ais[1]) if (len(cells) and ais) else np.full(len(cells), np.inf)
    classes = np.where(d_rig <= PLATFORM_KM, "platform",
                       np.where(ais is None, "unknown", np.where(d_ais <= MATCH_KM, "ais", "no_ais")))
    counts = {c: int((classes == c).sum()) for c in ("platform", "ais", "no_ais", "unknown")}
    order = np.argsort(-cells[:, 2])[:400] if len(cells) else []
    result = {
        "status": "success", "date": date, "threshold_nW": threshold,
        "ais_available": ais is not None, "ais_reports": len(ais[0]) if ais else 0, "ais_vessels": ais[2] if ais else 0,
        "match_km": MATCH_KM, "total": int(len(cells)), "counts": counts,
        "note": ("AIS history is logged only while the server is running; this date has none, so lit spots are 'unknown', not 'dark'."
                 if ais is None else "'no_ais' is not evidence of illegal activity: AIS is terrestrial and partial, small boats often carry none."),
        "candidates": [{"lat": round(float(cells[i, 0]), 4), "lon": round(float(cells[i, 1]), 4),
                        "radiance": round(float(cells[i, 2]), 1), "class": str(classes[i])} for i in order],
    }
    _cache[key] = result
    while len(_cache) > _CACHE_MAX:
        _cache.pop(next(iter(_cache)))
    return result
