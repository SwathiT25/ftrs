"""Maritime light: bright lights at sea, and whether a ship (AIS) or a platform explains them; the sea zones; the seasonal fishing bans.

Ported from the JPSS project. Lit-vs-AIS: the night's light over the Indian Ocean is thinned to the brightest cell of every 6 x 6 block (about 2.7 km), blocks at or above a threshold are
kept, those inside a sea zone are classed: `platform` within 3 km of an offshore platform, else `unknown` when no AIS reports were recorded that day, else `ais` when a recorded ship was within
10 km, else `no_ais` (a bright light at sea with no ship reporting there). The sea zones, the platforms and the AIS recordings are handed in (the customer's data); nothing is fetched.
"""
from __future__ import annotations

import json
import math
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

import numpy as np

from ..infrastructure import nas_paths
from . import intensity

BBOX = (45.0, -5.0, 105.0, 30.0)         # west, south, east, north: the Indian Ocean
BLOCK = 6
RIG_KM, SHIP_KM = 3.0, 10.0
TOP = 400
CLASSES = ("platform", "ais", "no_ais", "unknown")

EEZS = [
    {"name": "Indian Exclusive Economic Zone", "sovereign": "India", "iso": "IND", "type": "200NM", "area_km2": 1659500, "region": "Arabian Sea & Bay of Bengal"},
    {"name": "Indian EEZ (Andaman and Nicobar Islands)", "sovereign": "India", "iso": "IND", "type": "200NM", "area_km2": 664448, "region": "Andaman Sea"},
    {"name": "Pakistani Exclusive Economic Zone", "sovereign": "Pakistan", "iso": "PAK", "type": "200NM", "area_km2": 224361, "region": "North Arabian Sea"},
    {"name": "Sri Lankan Exclusive Economic Zone", "sovereign": "Sri Lanka", "iso": "LKA", "type": "200NM", "area_km2": 533559, "region": "Indian Ocean"},
    {"name": "Bangladeshi Exclusive Economic Zone", "sovereign": "Bangladesh", "iso": "BGD", "type": "200NM", "area_km2": 112166, "region": "Bay of Bengal"},
    {"name": "Maldivian Exclusive Economic Zone", "sovereign": "Maldives", "iso": "MDV", "type": "200NM", "area_km2": 923833, "region": "Central Indian Ocean"},
    {"name": "Myanma Exclusive Economic Zone", "sovereign": "Myanmar", "iso": "MMR", "type": "200NM", "area_km2": 497460, "region": "Andaman Sea"},
]


def eez_summary() -> dict[str, Any]:
    return {"count": len(EEZS), "total_marine_area_km2": sum(e["area_km2"] for e in EEZS), "india_eez_total_km2": sum(e["area_km2"] for e in EEZS if e["iso"] == "IND"), "eezs": EEZS}


def fishing_bans(today: Optional[date] = None) -> dict[str, Any]:
    """India's uniform seasonal fishing ban: east coast 15 April to 14 June, west coast 1 June to 31 July. ACTIVE on the day asked (today by default)."""
    d = today or datetime.now().date()
    m, dd = d.month, d.day
    east = (m == 4 and dd >= 15) or m == 5 or (m == 6 and dd <= 14)
    west = m in (6, 7)
    return {
        "date": d.isoformat(),
        "east_coast": {"period": "April 15 to June 14 (61 days)", "states": ["West Bengal", "Odisha", "Andhra Pradesh", "Tamil Nadu", "Puducherry"], "status": "ACTIVE" if east else "INACTIVE",
                       "objective": "Spawning season protection for pelagic and demersal marine species in the Bay of Bengal", "mechanized_trawling": "Banned", "traditional_artisanal": "Permitted within territorial waters"},
        "west_coast": {"period": "June 1 to July 31 (61 days)", "states": ["Kerala", "Karnataka", "Goa", "Maharashtra", "Gujarat", "Daman & Diu"], "status": "ACTIVE" if west else "INACTIVE",
                       "objective": "Monsoon breeding season conservation in the Arabian Sea", "mechanized_trawling": "Banned", "traditional_artisanal": "Permitted with outboard motors under 10 HP"},
    }


def _block_max(src: Any, win: Any, block: int) -> np.ndarray:
    """The brightest cell of every block x block square of the window, read in strips of rows (the Indian Ocean window is about 120 million cells: it is never held whole)."""
    from rasterio.windows import Window

    h, w = int(win.height) // block, int(win.width) // block
    out = np.zeros((h, w), dtype="float32")
    step = 256                                                   # block rows per strip
    for r0 in range(0, h, step):
        rows = min(step, h - r0)
        a = src.read(1, window=Window(int(win.col_off), int(win.row_off) + r0 * block, w * block, rows * block), masked=False).astype("float32")
        a[~np.isfinite(a) | (a < 0)] = 0
        out[r0:r0 + rows] = a.reshape(rows, block, w, block).max(axis=(1, 3))
    return out


def _haversine_min_km(lat: np.ndarray, lon: np.ndarray, plat: np.ndarray, plon: np.ndarray) -> np.ndarray:
    """Distance in km from each (lat, lon) to the nearest of the points, in chunks so a few thousand lights against a few thousand ships stays small."""
    out = np.full(lat.shape, np.inf)
    if plat.size == 0:
        return out
    la, lo = np.radians(lat), np.radians(lon)
    pla, plo = np.radians(plat), np.radians(plon)
    for i in range(0, lat.size, 500):
        a = np.sin((pla[None, :] - la[i:i + 500, None]) / 2) ** 2 + np.cos(la[i:i + 500, None]) * np.cos(pla[None, :]) * np.sin((plo[None, :] - lo[i:i + 500, None]) / 2) ** 2
        out[i:i + 500] = 2 * 6371.0 * np.arcsin(np.sqrt(np.clip(a, 0, 1))).min(axis=1)
    return out


def _rigs(path: Path) -> tuple[np.ndarray, np.ndarray]:
    lat, lon = [], []
    for f in json.loads(Path(path).read_text(encoding="utf-8")).get("features", []):
        p = f.get("properties") or {}
        g = f.get("geometry") or {}
        if "LAT_DD" in p and "LON_DD" in p:
            lat.append(float(p["LAT_DD"])); lon.append(float(p["LON_DD"]))
        elif g.get("type") == "Point":
            lon.append(float(g["coordinates"][0])); lat.append(float(g["coordinates"][1]))
    return np.array(lat), np.array(lon)


def _ais(directory: Optional[Path], day: date) -> Optional[tuple[np.ndarray, np.ndarray, int]]:
    if not directory:
        return None
    f = Path(directory) / f"{day.isoformat()}.jsonl"
    if not f.is_file():
        return None
    lat, lon, ships = [], [], set()
    with open(f, encoding="utf-8") as fh:
        for line in fh:
            try:
                r = json.loads(line)
                lat.append(float(r["lat"])); lon.append(float(r["lon"])); ships.add(r.get("mmsi"))
            except (ValueError, KeyError, TypeError):
                continue
    return np.array(lat), np.array(lon), len(ships)


def _mercator_geoms(paths: list[Path], buffer_deg: float = 0.0) -> list[Any]:
    """Load Polygon/MultiPolygon geometries in EPSG:4326 and convert to EPSG:3857 for crisp Web Mercator masking."""
    import shapely
    from shapely.geometry import shape
    from shapely.ops import transform as shp_transform

    geoms = []
    for p in paths:
        if not p or not Path(p).is_file():
            continue
        for feat in json.loads(Path(p).read_text(encoding="utf-8")).get("features", []):
            g = feat.get("geometry")
            if not g:
                continue
            s = shape(g)
            if not s.is_valid:
                s = s.buffer(0)
            if buffer_deg > 0:
                s = s.buffer(buffer_deg)
            if not s.is_empty:
                geoms.append(s)

    def to_merc(x, y, z=None):
        xr = intensity.EARTH * np.radians(x)
        lat_c = np.clip(y, -85.0, 85.0)
        yr = intensity.EARTH * np.log(np.tan(math.pi / 4.0 + np.radians(lat_c) / 2.0))
        return xr, yr

    return [shp_transform(to_merc, g) for g in geoms]


def water_mask_bbox(day, satellite: Optional[str] = None) -> dict[str, Any]:
    """Footprint of the Indian Ocean ground/water mask overlay."""
    import rasterio

    best = intensity._best(day, satellite)
    with rasterio.open(nas_paths.resolve(best["tif"])) as src:
        b = src.bounds
        w, s, e, n = max(BBOX[0], b.left), max(BBOX[1], b.bottom), min(BBOX[2], b.right), min(BBOX[3], b.top)
        if w >= e or s >= n:
            raise LookupError("The raster does not cover the Indian Ocean.")
    return {"date": best["date"], "bounds": {"west": w, "south": s, "east": e, "north": n}, "coordinates": [[w, n], [e, n], [e, s], [w, s]]}


def water_mask_png(
    day,
    land_paths: list[Path],
    eez_geojson: Optional[Path] = None,
    *,
    mode: str = "both",
    coastal_buffer_km: float = 0.0,
    median_filter: bool = False,
    satellite: Optional[str] = None,
    width: int = 2400,
) -> Path:
    """Render a transparent Web Mercator PNG separating Ground vs Water bodies and highlighting lit water/ground pixels."""
    import rasterio
    from PIL import Image
    from rasterio.enums import Resampling
    from rasterio.features import geometry_mask
    from rasterio.transform import from_bounds
    from rasterio.vrt import WarpedVRT

    from . import filters

    if mode not in ("both", "water", "ground"):
        raise ValueError("mode must be both, water, or ground")
    best = intensity._best(day, satellite)
    buf_tag = f"_b{coastal_buffer_km:g}" if coastal_buffer_km > 0 else ""
    med_tag = "_med" if median_filter else ""
    out = intensity.cache_dir() / f"{intensity._stem(best)}_wmask_{mode}{buf_tag}{med_tag}_{width}.png"
    if out.is_file():
        return out

    src_path = nas_paths.resolve(best["tif"])
    if not src_path.is_file():
        raise LookupError(f"raster for {best['date']} is not on the volume")
    with rasterio.open(src_path) as src:
        b = src.bounds
        w, s, e, n = max(BBOX[0], b.left), max(BBOX[1], b.bottom), min(BBOX[2], b.right), min(BBOX[3], b.top)
        if w >= e or s >= n:
            raise LookupError("The raster does not cover the Indian Ocean.")
        xmin, ymin, xmax, ymax = intensity._mercator_box(w, s, e, n)
        height = max(1, int(round(width * (ymax - ymin) / (xmax - xmin))))
        dst_tr = from_bounds(xmin, ymin, xmax, ymax, width, height)
        with WarpedVRT(src, crs="EPSG:3857", resampling=Resampling.max, width=width, height=height, transform=dst_tr, nodata=float("nan")) as vrt:
            data = vrt.read(1, out_shape=(height, width), masked=False).astype("float64")

    if median_filter:
        data = filters.apply_clean_filters(data, median_filter=True)

    land_geoms = _mercator_geoms(land_paths, buffer_deg=max(0.0, float(coastal_buffer_km)) / 111.32)
    is_land = (~geometry_mask(land_geoms, out_shape=(height, width), transform=dst_tr, all_touched=True)) if land_geoms else np.zeros((height, width), dtype=bool)
    is_water = ~is_land
    lit = np.isfinite(data) & (data >= 1.0)

    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    if mode in ("both", "ground"):
        rgba[is_land] = (22, 101, 52, 55)
        rgba[is_land & lit] = (251, 146, 60, 225)
    if mode in ("both", "water"):
        rgba[is_water] = (14, 116, 144, 50)
        rgba[is_water & lit] = (56, 189, 248, 245)
        rgba[is_water & np.isfinite(data) & (data >= 10.0)] = (250, 204, 21, 255)

    tmp = out.with_suffix(".tmp.png")
    Image.fromarray(rgba, "RGBA").save(tmp, optimize=True)
    tmp.replace(out)
    return out


def lit_vs_ais(
    day,
    eez_geojson: Path,
    rigs_geojson: Path,
    ais_dir: Optional[Path] = None,
    threshold: float = 5.0,
    block: int = BLOCK,
    *,
    land_paths: Optional[list[Path]] = None,
    mask_mode: str = "water",
    coastal_buffer_km: float = 0.0,
    median_filter: bool = False,
    satellite: Optional[str] = None,
) -> dict[str, Any]:
    """Bright lights / boat detections at sea on one night, classed by what explains them."""
    import rasterio
    import shapely
    from rasterio.windows import Window, from_bounds
    from shapely.geometry import shape
    from shapely.ops import unary_union

    from . import filters

    if not 1.0 <= threshold <= 200.0:
        raise ValueError("The threshold must be between 1 and 200 nW/cm2/sr.")
    if mask_mode not in ("water", "eez", "all"):
        mask_mode = "water"
    best = intensity._best(day, satellite)
    with rasterio.open(nas_paths.resolve(best["tif"])) as src:
        b = src.bounds
        w, s, e, n = max(BBOX[0], b.left), max(BBOX[1], b.bottom), min(BBOX[2], b.right), min(BBOX[3], b.top)
        if w >= e or s >= n:
            raise LookupError("The raster does not cover the Indian Ocean.")
        win = from_bounds(w, s, e, n, transform=src.transform)
        win = Window(int(np.floor(win.col_off)), int(np.floor(win.row_off)), int(np.ceil(win.width)), int(np.ceil(win.height))).intersection(Window(0, 0, src.width, src.height))
        a = _block_max(src, win, block).astype("float64")
        tr = src.window_transform(win)
        sx, sy = tr.a * block, tr.e * block                                            # one block's size in degrees
        x0, y0 = tr.c, tr.f
    if median_filter:
        a = np.nan_to_num(filters.apply_clean_filters(np.where(a > 0, a, np.nan), median_filter=True), nan=0.0)
    sea_vals = a[a > 0]
    sea_med = float(np.median(sea_vals)) if sea_vals.size else 0.0
    sea_mad = float(np.median(np.abs(sea_vals - sea_med))) if sea_vals.size else 0.0
    rows, cols = np.nonzero(a >= threshold)
    lon = x0 + (cols + 0.5) * sx
    lat = y0 + (rows + 0.5) * sy
    rad = a[rows, cols]
    sea = unary_union([shape(f["geometry"]).buffer(0) for f in json.loads(Path(eez_geojson).read_text(encoding="utf-8")).get("features", [])])
    keep = shapely.contains_xy(sea, lon, lat) if rows.size else np.zeros(0, bool)
    if land_paths and rows.size and mask_mode in ("water", "eez"):
        buf_deg = max(0.0, float(coastal_buffer_km)) / 111.32
        land_geoms = []
        for lp in land_paths:
            if lp and Path(lp).is_file():
                for feat in json.loads(Path(lp).read_text(encoding="utf-8")).get("features", []):
                    geom = shape(feat["geometry"]).buffer(0)
                    if buf_deg > 0:
                        geom = geom.buffer(buf_deg)
                    land_geoms.append(geom)
        if land_geoms:
            land_union = unary_union(land_geoms)
            keep &= ~shapely.contains_xy(land_union, lon, lat)
    lat, lon, rad = lat[keep], lon[keep], rad[keep]
    rig_lat, rig_lon = _rigs(rigs_geojson)
    ais = _ais(ais_dir, day)
    cls = np.empty(lat.shape, dtype=object)
    near_rig = _haversine_min_km(lat, lon, rig_lat, rig_lon) <= RIG_KM
    near_ship = _haversine_min_km(lat, lon, ais[0], ais[1]) <= SHIP_KM if ais else np.zeros(lat.shape, bool)
    for i in range(lat.size):
        cls[i] = "platform" if near_rig[i] else ("unknown" if ais is None else ("ais" if near_ship[i] else "no_ais"))
    counts = {c: int((cls == c).sum()) for c in CLASSES}
    order = np.argsort(-rad)[:TOP]
    denom = max(0.5, 1.4826 * sea_mad)

    def _hint(c: str, r: float) -> str:
        if c == "platform":
            return "Offshore platform"
        if c == "ais":
            return "AIS vessel"
        if r >= 25.0:
            return "Bright boat / carrier"
        return "Probable fishing boat"

    return {
        "date": best["date"],
        "satellite": best["satellite"],
        "threshold_nw": threshold,
        "mask_mode": mask_mode,
        "coastal_buffer_km": float(coastal_buffer_km),
        "median_filter": bool(median_filter),
        "total": int(lat.size),
        "counts": counts,
        "ais_reports": int(ais[0].size) if ais else 0,
        "ais_vessels": ais[2] if ais else 0,
        "ais_recorded": ais is not None,
        "candidates": [
            {
                "lat": round(float(lat[i]), 4),
                "lon": round(float(lon[i]), 4),
                "radiance": round(float(rad[i]), 2),
                "snr": round(float((rad[i] - sea_med) / denom), 1),
                "vessel_hint": _hint(str(cls[i]), float(rad[i])),
                "class": str(cls[i]),
            }
            for i in order
        ],
        "caveat": "A bright light in a masked water body with no AIS report indicates a boat/vessel candidate (AIS may not be recorded on disk or can be switched off).",
    }
