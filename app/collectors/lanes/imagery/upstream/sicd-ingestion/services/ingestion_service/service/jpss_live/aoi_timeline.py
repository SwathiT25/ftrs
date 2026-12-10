"""Light-intensity change over time inside a user-drawn polygon.

For every night that has a nightly radiance GeoTIFF (NOAA-20 and NOAA-21 combined (per-pixel maximum, like the DNB image)) the accepted pixels inside the polygon are summarised. New nights appear
automatically once their TIFF exists, so the timeline grows "till date" without code changes.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import numpy as np

# The local TileServer GL (basemap for the area timelines). In Docker set JPSS_TILE_SERVER=http://host.docker.internal:8091.
TILE_SERVER = os.environ.get("JPSS_TILE_SERVER", "http://127.0.0.1:8091").rstrip("/")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
NIGHTLY = PROJECT_ROOT / "outputs/nightly"
LOW_MIN, LOW_MAX, HIGH_MIN = 0.5, 5.0, 30.0        # same classes as the intensity layers
MAX_PIXELS = 6_000_000                               # decimate bigger windows
MAX_SPAN_DEG = 60.0
MIN_OBSERVED = 0.20                                  # accepted-observation share of the polygon needed to trust a night
MASKS = PROJECT_ROOT / "outputs/pngs_masks"


def _nights() -> list[tuple[str, list[Path]]]:
    """[(date, [tif per satellite])] - both NOAA-20 and NOAA-21 are used, so a night is not
    blank just because the other satellite's pass did not cover the area."""
    out: dict[str, list[Path]] = {}
    for tif in sorted(NIGHTLY.glob("*/*/vnl_noaa2[01]_*_radiance.tif")):
        m = re.match(r"vnl_noaa(20|21)_(\d{4})(\d{2})(\d{2})_radiance\.tif", tif.name)
        if m and tif.is_file() and tif.stat().st_size > 0:
            out.setdefault(f"{m[2]}-{m[3]}-{m[4]}", []).append(tif)
    return sorted(out.items())


def _read(tifs: list[Path], win, out_shape, resampling) -> np.ndarray:
    """Per-pixel maximum over satellites (NaN-aware), same rule as the DNB image."""
    import rasterio
    a = None
    for t in tifs:
        with rasterio.open(t) as src:
            x = src.read(1, window=win, out_shape=out_shape, resampling=resampling)
        a = x if a is None else np.fmax(a, x)
    return a


def _observed_share(date: str, geom) -> float | None:
    """Share of the polygon that has >=1 accepted observation that night (None if not built)."""
    f = MASKS / f"obs_{date}.npz"
    if not f.is_file():
        return None
    from rasterio.features import geometry_mask
    from rasterio.transform import from_origin
    z = np.load(f)
    shape = tuple(int(x) for x in z["shape"]); res, west, north = float(z["res"]), float(z["west"]), float(z["north"])
    grid = np.unpackbits(z["observed"])[: shape[0] * shape[1]].reshape(shape).astype(bool)
    minx, miny, maxx, maxy = geom.bounds
    c0, c1 = max(int((minx - west) / res), 0), min(int((maxx - west) / res) + 1, shape[1])
    r0, r1 = max(int((north - maxy) / res), 0), min(int((north - miny) / res) + 1, shape[0])
    if c1 <= c0 or r1 <= r0:
        return None
    sub = grid[r0:r1, c0:c1]
    m = geometry_mask([geom.__geo_interface__], out_shape=sub.shape, transform=from_origin(west + c0 * res, north - r0 * res, res, res), invert=True)
    return float(sub[m].mean()) if m.any() else float(sub.mean())


def timeline(
    geometry: dict[str, Any],
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.features import geometry_mask
    from rasterio.windows import Window
    from shapely.geometry import shape, box
    from shapely.validation import make_valid

    if not isinstance(geometry, dict) or geometry.get("type") not in ("Polygon", "MultiPolygon"):
        return {"status": "error", "message": "A Polygon geometry is required"}
    geom = make_valid(shape(geometry))
    nights = _nights()
    if start_date:
        nights = [(d, tifs) for d, tifs in nights if d >= start_date]
    if end_date:
        nights = [(d, tifs) for d, tifs in nights if d <= end_date]
    if not nights:
        return {"status": "error", "message": "No nightly rasters available in selected date range"}
    with rasterio.open(nights[0][1][0]) as ref:
        grid = box(*ref.bounds)
        res_x, res_y = ref.res
        geom = geom.intersection(grid)
        if geom.is_empty:
            return {"status": "error", "message": "Polygon is outside the data coverage (Asia 25°E–180°E, 15°S–75°N)"}
        minx, miny, maxx, maxy = geom.bounds
        if maxx - minx > MAX_SPAN_DEG or maxy - miny > MAX_SPAN_DEG:
            return {"status": "error", "message": f"Polygon is too large (limit {MAX_SPAN_DEG:.0f}° across)"}
        full = ref.window(minx, miny, maxx, maxy).round_offsets().round_lengths()
        col0, row0 = max(int(full.col_off), 0), max(int(full.row_off), 0)
        w = max(1, min(int(full.width) + 1, ref.width - col0)); h = max(1, min(int(full.height) + 1, ref.height - row0))
        factor = max(1, int(np.ceil(np.sqrt(w * h / MAX_PIXELS))))
        out_shape = (max(1, h // factor), max(1, w // factor))
        win = Window(col0, row0, w, h)
        transform = ref.window_transform(win) * rasterio.Affine.scale(w / out_shape[1], h / out_shape[0])
    mask = geometry_mask([geom.__geo_interface__], out_shape=out_shape, transform=transform, invert=True)
    n_poly = int(mask.sum())
    if n_poly == 0:
        return {"status": "error", "message": "Polygon is too small to contain any data cell; draw a larger area"}

    rows = []
    for date, tifs in nights:
        a = _read(tifs, win, out_shape, Resampling.average if factor > 1 else Resampling.nearest)
        v = a[mask]
        v = v[np.isfinite(v) & (v >= 0)]
        lit = v[v >= LOW_MIN]
        lit_share = len(v) / n_poly                      # share of polygon cells that are lit (>=0.5 nW)
        obs = _observed_share(date, geom)                # share of polygon actually observed (accepted pixels)
        cov = obs if obs is not None else lit_share
        row = {"date": date, "satellite": "+".join(sorted("NOAA-" + re.search(r"noaa(\d\d)", t.name)[1] for t in tifs)),
               "coverage": round(cov, 3), "observed_share": None if obs is None else round(obs, 3), "lit_share": round(lit_share, 3),
               "lit_density": (round(min(len(lit) / (obs * n_poly), 1.0), 4) if obs else None),
               "valid_cells": int(len(v)), "lit_cells": int(len(lit)),
               "low": int(((lit >= LOW_MIN) & (lit < LOW_MAX)).sum()),
               "average": int(((lit >= LOW_MAX) & (lit < HIGH_MIN)).sum()),
               "high": int((lit >= HIGH_MIN).sum()),
               "mean": round(float(lit.mean()), 3) if len(lit) else None,
               "median": round(float(np.median(lit)), 3) if len(lit) else None,
               "max": round(float(lit.max()), 2) if len(lit) else None,
               "total": round(float(lit.sum()), 1),
               # coverage-independent metrics (a half-covered night must not look like a drop in light)
               "mean_all": round(float(v.mean()), 3) if len(v) else None,
               "lit_frac": round(len(lit) / len(v), 4) if len(v) else None,
               "high_frac": round(float((lit >= HIGH_MIN).sum()) / len(v), 5) if len(v) else None,
               "total_est": round(float(lit.sum()) / cov, 1) if cov and cov > 0.05 else None,
               "usable": bool(cov >= MIN_OBSERVED) if obs is not None else bool(len(v) > 0)}
        rows.append(row)
    cell_km2 = (res_x * 111.32) * (res_y * 111.32 * np.cos(np.radians((miny + maxy) / 2))) * factor * factor
    return {"status": "success", "nights": rows, "polygon_cells": n_poly, "approx_area_km2": round(n_poly * cell_km2, 1),
            "decimation": factor, "min_observed": MIN_OBSERVED, "observed_known": any(r["observed_share"] is not None for r in rows),
            "note": "Accepted (cloud/quality-filtered) pixels only. Nights where less than 20% of the polygon was observed are marked unusable (cloud/quality), not zero light."}


FRAME_MAX_PX = 1100                                 # longest side of an area image; bigger areas are max-pooled down
AREA_MIN_NW, AREA_FULL_NW = 1.0, 100.0            # area view starts at 1 nW (above the ~0.65 nW background glow), not the global 2 nW


def _colorize_area(a: np.ndarray) -> np.ndarray:
    """Orange -> yellow -> white on a log scale from 0.5 to 100 nW. Faint lights stay visible
    (the global DNB layer starts at 2 nW, which hides rural areas when you zoom into a small box)."""
    lit = a >= AREA_MIN_NW
    t = np.zeros_like(a, dtype=np.float32)
    t[lit] = np.clip((np.log10(a[lit]) - np.log10(AREA_MIN_NW)) / (np.log10(AREA_FULL_NW) - np.log10(AREA_MIN_NW)), 0, 1)
    stops_t = np.array([0.0, 0.45, 1.0]); stops_rgb = np.array([[255, 120, 20], [255, 200, 60], [255, 250, 225]], np.float32)
    rgba = np.zeros(a.shape + (4,), np.uint8)
    for c in range(3):
        rgba[..., c] = np.interp(t, stops_t, stops_rgb[:, c]).astype(np.uint8)
    rgba[..., 3] = np.where(lit, 110 + 145 * t, 0).astype(np.uint8)   # dim = faint, bright = solid
    return rgba


def dnb_frame(geometry: dict[str, Any], date: str) -> tuple[bytes, tuple[float, float, float, float]]:
    """Bright DNB image of ONE night, clipped to the polygon (transparent outside).

    Rendered straight from the nightly GeoTIFF at its native detail (decimated only for big areas),
    in the same colours as the global DNB layer, and warped to Web Mercator so Leaflet can overlay it.
    Returns (png_bytes, (south, west, north, east)).
    """
    import io

    import rasterio
    from rasterio.enums import Resampling
    from rasterio.features import geometry_mask
    from rasterio.windows import Window
    from shapely.geometry import box, shape
    from shapely.validation import make_valid
    from PIL import Image
    tifs = dict(_nights()).get(date)
    if not tifs:
        raise ValueError(f"No nightly raster for {date}")
    if not isinstance(geometry, dict) or geometry.get("type") not in ("Polygon", "MultiPolygon"):
        raise ValueError("A Polygon geometry is required")
    with rasterio.open(tifs[0]) as src:
        geom = make_valid(shape(geometry)).intersection(box(*src.bounds))
        if geom.is_empty:
            raise ValueError("Polygon is outside the data coverage")
        minx, miny, maxx, maxy = geom.bounds
        if maxx - minx > MAX_SPAN_DEG or maxy - miny > MAX_SPAN_DEG:
            raise ValueError("Polygon is too large")
        full = src.window(minx, miny, maxx, maxy).round_offsets().round_lengths()
        col0, row0 = max(int(full.col_off), 0), max(int(full.row_off), 0)
        w = max(1, min(int(full.width) + 1, src.width - col0)); h = max(1, min(int(full.height) + 1, src.height - row0))
        factor = max(1, int(np.ceil(np.sqrt(w * h / 4_000_000))))
        out_shape = (max(1, h // factor), max(1, w // factor))
        win = Window(col0, row0, w, h)
        transform = src.window_transform(win) * rasterio.Affine.scale(w / out_shape[1], h / out_shape[0])
    a = _read(tifs, win, out_shape, Resampling.average if factor > 1 else Resampling.nearest)
    mask = geometry_mask([geom.__geo_interface__], out_shape=out_shape, transform=transform, invert=True)
    a = np.where(mask & np.isfinite(a) & (a >= 0), a, 0).astype(np.float32)
    ph, pw = out_shape
    k = int(np.ceil(max(ph, pw) / FRAME_MAX_PX))
    if k > 1:
        # Big area: keep the BRIGHTEST pixel of each k x k block (like the global DNB layer) so lights are not
        # averaged or dropped when the browser shows the image much smaller than its pixel size.
        hp, wp = -(-ph // k) * k, -(-pw // k) * k
        ap = np.zeros((hp, wp), np.float32); ap[:ph, :pw] = a
        mp = np.zeros((hp, wp), bool); mp[:ph, :pw] = mask
        a = ap.reshape(hp // k, k, wp // k, k).max(axis=(1, 3))
        mask = mp.reshape(hp // k, k, wp // k, k).any(axis=(1, 3))
        transform = transform * rasterio.Affine.scale(k)
        ph, pw = a.shape
    else:
        from scipy.ndimage import maximum_filter
        a = np.where(mask, maximum_filter(a, size=3), 0).astype(np.float32)   # small area: fill gaps between swath samples
    rgba = _colorize_area(np.where(mask, a, 0).astype(np.float32))
    rgba[~mask] = 0
    west, north = transform.c, transform.f
    east, south = west + transform.a * pw, north + transform.e * ph
    y_top, y_bot = np.arcsinh(np.tan(np.radians(north))), np.arcsinh(np.tan(np.radians(south)))
    out_h = int(np.clip(round(pw * (y_top - y_bot) / np.radians(east - west)), 1, 4000))
    y = y_top - (np.arange(out_h) + 0.5) / out_h * (y_top - y_bot)
    lat = np.degrees(np.arctan(np.sinh(y)))
    rows = np.clip(((north - lat) / (north - south) * ph).astype(int), 0, ph - 1)
    buf = io.BytesIO()
    Image.fromarray(rgba[rows], "RGBA").save(buf, "PNG", optimize=True)
    return buf.getvalue(), (float(south), float(west), float(north), float(east))


def _latlon_to_mercator_px(lat: float, lon: float, z: int) -> tuple[float, float]:
    """Convert WGS84 lat/lon to global Web Mercator pixel coordinates at zoom level z."""
    siny = np.clip(np.sin(np.radians(lat)), -0.9999, 0.9999)
    n = 256.0 * (2 ** z)
    x = (lon + 180.0) / 360.0 * n
    y = (0.5 - np.log((1.0 + siny) / (1.0 - siny)) / (4.0 * np.pi)) * n
    return float(x), float(y)


def _fetch_basemap_crop(
    south: float, west: float, north: float, east: float,
    out_w: int, out_h: int, basemap_style: str
):
    """Fetch and stitch local tile-server Web Mercator tiles cropped tightly to bounds."""
    import io
    import urllib.request
    from PIL import Image

    style = "basic-preview" if basemap_style == "basic-preview" else "dark-preview"
    bg_color = (241, 245, 249) if style == "basic-preview" else (7, 13, 24)
    canvas = Image.new("RGB", (out_w, out_h), bg_color)

    # Choose zoom z so bbox spans close to out_w pixels (between z=5 and z=13)
    best_z = 8
    for z in range(13, 4, -1):
        x0, _ = _latlon_to_mercator_px(north, west, z)
        x1, _ = _latlon_to_mercator_px(south, east, z)
        if abs(x1 - x0) <= out_w * 1.4:
            best_z = z
            break

    px_w0, px_n0 = _latlon_to_mercator_px(north, west, best_z)
    px_e0, px_s0 = _latlon_to_mercator_px(south, east, best_z)
    tx0, tx1 = int(np.floor(px_w0 / 256.0)), int(np.floor(px_e0 / 256.0))
    ty0, ty1 = int(np.floor(px_n0 / 256.0)), int(np.floor(px_s0 / 256.0))
    # Cap tile count to avoid excessive I/O on huge polygons
    if (tx1 - tx0 + 1) * (ty1 - ty0 + 1) > 49:
        return canvas

    mosaic_w = (tx1 - tx0 + 1) * 256
    mosaic_h = (ty1 - ty0 + 1) * 256
    mosaic = Image.new("RGB", (mosaic_w, mosaic_h), bg_color)
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            url = f"{TILE_SERVER}/styles/{style}/{best_z}/{tx}/{ty}.png"
            try:
                with urllib.request.urlopen(url, timeout=1.2) as resp:
                    tile = Image.open(io.BytesIO(resp.read())).convert("RGB")
                mosaic.paste(tile, ((tx - tx0) * 256, (ty - ty0) * 256))
            except Exception:
                continue

    crop_box = (
        px_w0 - tx0 * 256.0,
        px_n0 - ty0 * 256.0,
        max(px_w0 - tx0 * 256.0 + 1.0, px_e0 - tx0 * 256.0),
        max(px_n0 - ty0 * 256.0 + 1.0, px_s0 - ty0 * 256.0),
    )
    cropped = mosaic.transform((out_w, out_h), Image.Transform.EXTENT, crop_box, Image.Resampling.BILINEAR)
    return cropped


# ---------------------------------------------------------------------------
# Satellite acquisition info for a region box on a night (from data/manifest.csv)
# ---------------------------------------------------------------------------
_ACQ_CACHE: dict[str, Any] = {"mtime": None, "rows": {}}


def _manifest_rows_by_date() -> dict[str, list[dict[str, Any]]]:
    import csv
    path = Path(__file__).resolve().parents[2] / "data" / "manifest.csv"
    if not path.is_file():
        return {}
    mt = path.stat().st_mtime
    if _ACQ_CACHE["mtime"] == mt:
        return _ACQ_CACHE["rows"]
    rows: dict[str, list[dict[str, Any]]] = {}
    try:
        with open(path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                try:
                    if str(r.get("is_night")).lower() != "true" or not r.get("t_start") or not r.get("t_end"):
                        continue
                    rows.setdefault(r["date"], []).append({
                        "sat": r["satellite"].upper().replace("NOAA", "NOAA-"),
                        "t0": r["t_start"], "t1": r["t_end"],
                        "s": float(r["s_coord"]), "n": float(r["n_coord"]), "w": float(r["w_coord"]), "e": float(r["e_coord"]),
                    })
                except (KeyError, ValueError):
                    continue
    except Exception:
        return {}
    _ACQ_CACHE.update(mtime=mt, rows=rows)
    return rows


def _lon_ranges(w: float, e: float) -> list[tuple[float, float]]:
    return [(w, e)] if w <= e else [(w, 180.0), (-180.0, e)]   # a granule that crosses the date line has w > e


def acquisition_info(bbox: tuple[float, float, float, float], date: str) -> dict[str, Any]:
    """Which satellite passes covered the box (south, west, north, east) on a night, with times in IST and UTC.

    A granule counts when its footprint rectangle in the manifest overlaps the box; consecutive granules of one satellite are merged into one pass.
    """
    from datetime import datetime, timedelta, timezone
    south, west, north, east = bbox
    ist = timezone(timedelta(hours=5, minutes=30))
    segs: dict[str, list[tuple[Any, Any]]] = {}
    for g in _manifest_rows_by_date().get(date, []):
        if g["s"] > north or g["n"] < south:
            continue
        if not any(lo <= east and hi >= west for lo, hi in _lon_ranges(g["w"], g["e"])):
            continue
        a = datetime.fromisoformat(g["t0"].replace("Z", "+00:00"))
        b = datetime.fromisoformat(g["t1"].replace("Z", "+00:00"))
        segs.setdefault(g["sat"], []).append((a, b))
    passes: list[dict[str, Any]] = []
    for sat, lst in segs.items():
        lst.sort()
        merged: list[list[Any]] = []
        for a, b in lst:
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b); merged[-1][2] += 1
            else:
                merged.append([a, b, 1])
        for a, b, n in merged:
            passes.append({"satellite": sat, "granules": n, "start": a, "end": b})
    passes.sort(key=lambda p: p["start"])

    def f(dt, tz, with_date=True):
        d = dt.astimezone(tz)
        return d.strftime("%d %b %H:%M") if with_date else d.strftime("%H:%M")

    out = []
    for p in passes:
        out.append({
            "satellite": p["satellite"], "granules": p["granules"],
            "start_ist": p["start"].astimezone(ist).isoformat(timespec="minutes"), "end_ist": p["end"].astimezone(ist).isoformat(timespec="minutes"),
            "start_utc": p["start"].astimezone(timezone.utc).isoformat(timespec="minutes"), "end_utc": p["end"].astimezone(timezone.utc).isoformat(timespec="minutes"),
            "ist": f"{f(p['start'], ist)}-{f(p['end'], ist, False)}", "utc": f"{f(p['start'], timezone.utc)}-{f(p['end'], timezone.utc, False)}",
        })
    sats = sorted({p["satellite"] for p in out})
    return {"date": date, "satellites": sats, "passes": out}


def acquisition_lines(info: dict[str, Any], max_passes: int = 4) -> list[str]:
    """Three plain text lines for an image footer: satellites, acquisition times in IST, and the same times in UTC."""
    passes = info.get("passes") or []
    if not passes:
        return ["SATELLITE: no overpass found for this box on this night", "", ""]
    sats = " + ".join(info["satellites"])
    shown = passes[:max_passes]
    more = f"  (+{len(passes) - max_passes} more)" if len(passes) > max_passes else ""
    combined = f"  |  {len(passes)} passes combined (brightest value per pixel)" if len(passes) > 1 else ""
    ist = "  |  ".join(f"{p['satellite']} {p['ist']}" for p in shown)
    utc = "  |  ".join(f"{p['satellite']} {p['utc']}" for p in shown)
    return [f"SATELLITE: {sats} (VIIRS DNB){combined}", f"ACQUIRED  IST: {ist}{more}", f"ACQUIRED  UTC: {utc}{more}"]


def export_bbox_image(
    geometry: dict[str, Any],
    date: str | None = None,
    mode: str = "raw",
    fmt: str = "png",
    basemap_style: str = "dark-preview",
    region_name: str = "AOI Region",
) -> tuple[bytes, str, str]:
    """Composite basemap + DNB nightlight frame + AOI outline + metadata strip as PNG or JPEG."""
    import io
    from PIL import Image, ImageDraw
    from shapely.geometry import shape
    from shapely.validation import make_valid

    if not isinstance(geometry, dict) or geometry.get("type") not in ("Polygon", "MultiPolygon"):
        raise ValueError("A Polygon or MultiPolygon geometry is required")
    geom = make_valid(shape(geometry))
    if geom.is_empty:
        raise ValueError("Geometry is empty")

    minx, miny, maxx, maxy = geom.bounds
    if maxx - minx > MAX_SPAN_DEG or maxy - miny > MAX_SPAN_DEG:
        raise ValueError("Selected region is too large to export")

    # Add 12% geographical context padding around BBOX so perimeter border stands out
    pad_lon = max(0.03, (maxx - minx) * 0.14)
    pad_lat = max(0.03, (maxy - miny) * 0.14)
    w, s, e, n = max(-180.0, minx - pad_lon), max(-85.0, miny - pad_lat), min(180.0, maxx + pad_lon), min(85.0, maxy + pad_lat)

    y_top, y_bot = np.arcsinh(np.tan(np.radians(n))), np.arcsinh(np.tan(np.radians(s)))
    merc_w = np.radians(max(1e-5, e - w))
    merc_h = max(1e-5, y_top - y_bot)
    out_w = 1200
    map_h = int(np.clip(round(out_w * (merc_h / merc_w)), 480, 1400))

    canvas = _fetch_basemap_crop(s, w, n, e, out_w, map_h, basemap_style).convert("RGBA")

    def lonlat_to_px(lon_v: float, lat_v: float) -> tuple[float, float]:
        px = (lon_v - w) / (e - w) * out_w
        y_m = np.arcsinh(np.tan(np.radians(np.clip(lat_v, -85.0, 85.0))))
        py = (y_top - y_m) / merc_h * map_h
        return (float(px), float(py))

    # Overlay nightlight raster frame for active date when available
    frame_note = "BBOX BOUNDARY SNAPSHOT"
    if date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        frame_bytes = None
        frame_bounds = None
        try:
            if mode == "raw" and (maxx - minx) <= 6.0 and (maxy - miny) <= 6.0:
                from . import raw_dnb
                out = raw_dnb.raw_frame((miny, minx, maxy, maxx), date)
                if out:
                    frame_bytes, frame_bounds = out
                    frame_note = f"RAW DNB · {date}"
            if frame_bytes is None:
                frame_bytes, frame_bounds = dnb_frame(geometry, date)
                frame_note = f"QUALITY DNB · {date}"
        except Exception:
            frame_bytes = None

        if frame_bytes and frame_bounds:
            fs, fw, fn, fe = frame_bounds
            overlay_img = Image.open(io.BytesIO(frame_bytes)).convert("RGBA")
            x0, y0 = lonlat_to_px(fw, fn)
            x1, y1 = lonlat_to_px(fe, fs)
            tw, th = max(1, int(round(x1 - x0))), max(1, int(round(y1 - y0)))
            resized = overlay_img.resize((tw, th), Image.Resampling.BILINEAR)
            canvas.alpha_composite(resized, (int(round(x0)), int(round(y0))))

    # Draw polygon outline with outer dark halo + cyan core
    draw = ImageDraw.Draw(canvas, "RGBA")
    polys = list(geom.geoms) if hasattr(geom, "geoms") else [geom]
    for poly in polys:
        pts = [lonlat_to_px(x, y) for x, y in poly.exterior.coords]
        if len(pts) >= 2:
            draw.line(pts, fill=(8, 47, 73, 210), width=6, joint="curve")
            draw.line(pts, fill=(34, 211, 238, 255), width=3, joint="curve")

    # Append compact technical footer strip (with the satellite and acquisition times when the box is tied to a night)
    from PIL import ImageFont
    acq_lines: list[str] = []
    if date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        try:
            acq_lines = acquisition_lines(acquisition_info((miny, minx, maxy, maxx), date))
        except Exception:
            acq_lines = []
    header_h = 44
    footer_h = 104 if acq_lines else 46
    final_img = Image.new("RGB", (out_w, header_h + map_h + footer_h), (7, 12, 20))
    final_img.paste(canvas.convert("RGB"), (0, header_h))
    fdraw = ImageDraw.Draw(final_img)
    fdraw.line([(0, header_h - 1), (out_w, header_h - 1)], fill=(34, 211, 238), width=2)
    fdraw.line([(0, header_h + map_h), (out_w, header_h + map_h)], fill=(34, 211, 238), width=2)
    try:
        font = ImageFont.load_default(size=15)
        hfont = ImageFont.load_default(size=18)
    except TypeError:
        font = ImageFont.load_default()
        hfont = font

    safe_name = re.sub(r"[^A-Za-z0-9_.\- ]+", "", str(region_name or "AOI")).strip() or "AOI"
    fdraw.text((16, header_h // 2), f"LOCATION: {safe_name.upper()}", fill=(248, 250, 252), font=hfont, anchor="lm")
    fdraw.text((out_w - 16, header_h // 2), str(frame_note or date or ""), fill=(56, 189, 248), font=font, anchor="rm")

    left_txt = f"NIGHTLIGHT INTELLIGENCE HUB  |  REGION: {safe_name.upper()}  |  {frame_note}"
    right_txt = f"BBOX [{miny:.3f}..{maxy:.3f}N, {minx:.3f}..{maxx:.3f}E]"
    fy0 = header_h + map_h
    fdraw.text((16, fy0 + 23), left_txt, fill=(226, 232, 240), font=font, anchor="lm")
    fdraw.text((out_w - 16, fy0 + 23), right_txt, fill=(56, 189, 248), font=font, anchor="rm")
    for i, line in enumerate(acq_lines):
        if line:
            fdraw.text((16, fy0 + 46 + i * 22), line, fill=(125, 211, 252) if i == 0 else (226, 232, 240), font=font, anchor="lm")

    out_fmt = "JPEG" if str(fmt).lower() in ("jpg", "jpeg") else "PNG"
    mime = "image/jpeg" if out_fmt == "JPEG" else "image/png"
    ext = "jpg" if out_fmt == "JPEG" else "png"
    slug = re.sub(r"[^A-Za-z0-9_\-]+", "_", safe_name.lower()).strip("_") or "bbox"
    tag_date = date if date else "bbox"
    filename = f"nightlight_bbox_{slug}_{tag_date}.{ext}"

    out_buf = io.BytesIO()
    if out_fmt == "JPEG":
        final_img.save(out_buf, format="JPEG", quality=94, optimize=True)
    else:
        final_img.save(out_buf, format="PNG", optimize=True)
    return out_buf.getvalue(), mime, filename


def pixel_timeline(
    lat: float,
    lon: float,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """Sample a single VIIRS pixel (plus 3x3 neighborhood) across nightly radiance rasters."""
    import math
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.windows import Window

    nights = _nights()
    if start_date:
        nights = [(d, tifs) for d, tifs in nights if d >= start_date]
    if end_date:
        nights = [(d, tifs) for d, tifs in nights if d <= end_date]
    if not nights:
        return {"status": "error", "message": "No nightly rasters available in selected date range"}

    with rasterio.open(nights[0][1][0]) as ref:
        row, col = ref.index(lon, lat)
        if row < 0 or row >= ref.height or col < 0 or col >= ref.width:
            return {"status": "error", "message": "Selected point is outside raster coverage"}
        west, north = ref.xy(row, col, offset="ul")
        east, south = ref.xy(row, col, offset="lr")
        r0, r1 = max(0, row - 1), min(ref.height, row + 2)
        c0, c1 = max(0, col - 1), min(ref.width, col + 2)
        cr, cc = row - r0, col - c0
        win = Window.from_slices((r0, r1), (c0, c1))
        km_lat = abs(north - south) * 111.32
        km_lon = abs(east - west) * 111.32 * max(0.1, math.cos(math.radians(lat)))
        pixel_km2 = round(km_lat * km_lon, 3)

    rows_out: list[dict[str, Any]] = []
    prev_center: float | None = None
    for date, tifs in nights:
        arr = _read(tifs, win, None, Resampling.nearest).astype(np.float64)
        sats = []
        for t in tifs:
            m = re.match(r"vnl_noaa(20|21)_", t.name)
            if m:
                sats.append(f"NOAA-{m[1]}")
        cval = float(arr[cr, cc])
        center_ok = bool(np.isfinite(cval) and cval >= 0)
        finite = arr[np.isfinite(arr) & (arr >= 0)]
        max_3x3 = round(float(finite.max()), 3) if finite.size else None

        mask = np.ones(arr.shape, dtype=bool)
        mask[cr, cc] = False
        ring = arr[mask]
        ring = ring[np.isfinite(ring) & (ring >= 0)]
        bg_nw = round(float(np.median(ring)), 3) if ring.size else None

        obs_ok = True
        obs_file = MASKS / f"obs_{date}.npz"
        if obs_file.is_file():
            try:
                z = np.load(obs_file)
                shape = tuple(int(x) for x in z["shape"])
                res, owest, onorth = float(z["res"]), float(z["west"]), float(z["north"])
                oc = int((lon - owest) / res)
                orow = int((onorth - lat) / res)
                if 0 <= orow < shape[0] and 0 <= oc < shape[1]:
                    grid = np.unpackbits(z["observed"])[: shape[0] * shape[1]].reshape(shape).astype(bool)
                    obs_ok = bool(grid[orow, oc])
            except Exception:
                pass

        usable = center_ok and obs_ok
        center_nw = round(cval, 3) if center_ok else None
        delta_bg = round(center_nw - bg_nw, 3) if (center_nw is not None and bg_nw is not None) else None
        delta_prev = round(center_nw - prev_center, 3) if (usable and center_nw is not None and prev_center is not None) else None
        is_spike = bool(
            usable
            and delta_prev is not None
            and (delta_prev >= 3.0 or (prev_center is not None and delta_prev >= 2.0 and center_nw >= max(prev_center, 0.2) * 2.0))
        )
        if usable and center_nw is not None:
            prev_center = center_nw

        rows_out.append({
            "date": date,
            "usable": usable,
            "observed": obs_ok,
            "center_nw": center_nw,
            "max_3x3_nw": max_3x3,
            "bg_nw": bg_nw,
            "delta_bg_nw": delta_bg,
            "delta_prev_nw": delta_prev,
            "spike": is_spike,
            "sats": sorted(set(sats)),
        })

    return {
        "status": "success",
        "lat": round(float(lat), 5),
        "lon": round(float(lon), 5),
        "row": int(row),
        "col": int(col),
        "cell_bounds": [[float(south), float(west)], [float(north), float(east)]],
        "pixel_km2": pixel_km2,
        "nights": rows_out,
    }
