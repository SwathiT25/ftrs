"""Render DNB radiance GeoTIFFs into bright, map-ready Web-Mercator PNG overlays.

The source rasters are EPSG:4326 at 15 arc-seconds (240 px/deg). Leaflet draws image
overlays in Web Mercator, so the output is resampled into Mercator rows while keeping the
same lat/lon corner bounds (S, W, N, E below).

Blocks are pooled by the mean of their brightest pixels (so small villages survive
downsampling but isolated noise does not) and coloured on a log scale above LIT_MIN_NW.
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import numpy as np

SOUTH, WEST, NORTH, EAST = -15.0, 25.0, 75.0, 180.0
LIT_MIN_NW = 2.0          # display threshold: ~3x the dark-desert noise floor (median 0.4, p90 0.65 nW)
LOG_FULL_NW = 100.0       # radiance mapped to the brightest colour
TOP_K = 3                 # per block, average the K brightest pixels (robust to isolated noise)
STOPS_T = np.array([0.0, 0.5, 1.0])
STOPS_RGB = np.array([[255, 140, 30], [255, 205, 70], [255, 250, 225]], dtype=np.float32)


def _merc_y(lat_deg):
    return np.arcsinh(np.tan(np.radians(lat_deg)))


def pooled_max(tif_paths: list[Path], factor: int = 6, strip_rows: int = 768) -> np.ndarray:
    """Pool same-grid rasters (max across files, then mean of top-K pixels per factor x factor block)."""
    import rasterio
    srcs = [rasterio.open(p) for p in tif_paths]
    try:
        h, w = srcs[0].height, srcs[0].width
        out = np.zeros((h // factor, w // factor), dtype=np.float32)
        for r in range(0, h - h % factor, strip_rows):
            rows = min(strip_rows, h - h % factor - r)
            rows -= rows % factor
            if rows <= 0:
                break
            win = rasterio.windows.Window(0, r, w - w % factor, rows)
            strip = None
            for s in srcs:
                a = s.read(1, window=win).astype(np.float32)
                a[~np.isfinite(a) | (a < 0)] = 0
                strip = a if strip is None else np.maximum(strip, a)
            blk = strip.reshape(rows // factor, factor, -1, factor).transpose(0, 2, 1, 3)
            blk = blk.reshape(rows // factor, blk.shape[1], factor * factor)
            k = min(TOP_K, factor * factor)
            pooled = np.partition(blk, factor * factor - k, axis=-1)[..., -k:].mean(axis=-1)
            out[r // factor: r // factor + rows // factor] = pooled
        return out
    finally:
        for s in srcs:
            s.close()


def colorize(m: np.ndarray) -> np.ndarray:
    """Pooled radiance (nW) -> plate-carree RGBA uint8; unlit pixels fully transparent."""
    v = np.where(m >= LIT_MIN_NW, m, 0).astype(np.float32)
    lit = v >= LIT_MIN_NW
    t = np.zeros_like(v)
    t[lit] = np.clip((np.log10(v[lit]) - np.log10(LIT_MIN_NW)) / (np.log10(LOG_FULL_NW) - np.log10(LIT_MIN_NW)), 0, 1)
    rgba = np.zeros(v.shape + (4,), dtype=np.uint8)
    for c in range(3):
        rgba[..., c] = np.interp(t, STOPS_T, STOPS_RGB[:, c]).astype(np.uint8)
    rgba[..., 3] = np.where(lit, (235 + 20 * t), 0).astype(np.uint8)
    return rgba


def warp_to_mercator(rgba: np.ndarray, chunk_rows: int = 512) -> np.ndarray:
    """Resample a lat/lon RGBA image (bounds S,W,N,E above) into Web-Mercator rows."""
    h, w = rgba.shape[:2]
    y_top, y_bot = _merc_y(NORTH), _merc_y(SOUTH)
    out_h = int(round(w * (y_top - y_bot) / np.radians(EAST - WEST)))
    y = y_top - (np.arange(out_h) + 0.5) / out_h * (y_top - y_bot)
    lat = np.degrees(np.arctan(np.sinh(y)))
    row = np.clip((NORTH - lat) / (NORTH - SOUTH) * h - 0.5, 0, h - 1)
    i0 = np.floor(row).astype(int)
    i1 = np.minimum(i0 + 1, h - 1)
    f = (row - i0).astype(np.float32)

    a = rgba[..., 3:4].astype(np.float32)
    pre = np.concatenate([rgba[..., :3].astype(np.float32) * a / 255.0, a], axis=-1)
    out = np.zeros((out_h, w, 4), dtype=np.uint8)
    for s in range(0, out_h, chunk_rows):
        e = min(s + chunk_rows, out_h)
        ff = f[s:e, None, None]
        blk = pre[i0[s:e]] * (1 - ff) + pre[i1[s:e]] * ff
        al = blk[..., 3:4]
        rgb = np.where(al > 0, blk[..., :3] / np.maximum(al / 255.0, 1e-6), 0)
        out[s:e] = np.concatenate([np.clip(rgb, 0, 255), al], axis=-1).astype(np.uint8)
    return out


def render_dnb_png(tif_paths: list[Path], out_path: Path, px_per_deg: int = 40) -> Path:
    factor = 240 // px_per_deg
    rgba = warp_to_mercator(colorize(pooled_max([Path(p) for p in tif_paths], factor=factor)))
    from PIL import Image
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp.png")   # unique per writer: concurrent requests must not share one temp file
    try:
        Image.fromarray(rgba, "RGBA").save(tmp, "PNG", optimize=True)
        tmp.replace(out_path)
    finally:
        tmp.unlink(missing_ok=True)
    return out_path


def mercator_png_from_plate(src_png: Path, dst_png: Path) -> Path:
    """Fallback: warp an existing lat/lon RGBA PNG (cached; rebuilt if the source is newer)."""
    from PIL import Image
    if dst_png.is_file() and dst_png.stat().st_mtime >= src_png.stat().st_mtime:
        return dst_png
    rgba = warp_to_mercator(np.asarray(Image.open(src_png).convert("RGBA")))
    dst_png.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst_png.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp.png")
    try:
        Image.fromarray(rgba, "RGBA").save(tmp, "PNG", optimize=True)
        tmp.replace(dst_png)
    finally:
        tmp.unlink(missing_ok=True)
    return dst_png
