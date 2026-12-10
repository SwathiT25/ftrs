"""RAW (unprocessed) VIIRS DNB image for a small region box and one night.

No cloud / moon / solar / view-angle / quality filtering: every valid DNB radiance sample from the
granules that overlap the box is drawn (NOAA-20 + NOAA-21 combined by per-cell maximum). Only fill
values / NaN are dropped. Frames are cached as PNGs under outputs/region_raw/.
"""
from __future__ import annotations

import csv
import hashlib
import threading
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "data/manifest.csv"
CACHE = ROOT / "outputs/region_raw"
GEO_CACHE = CACHE / "_geo_cache"
_NC_LOCK = threading.Lock()      # the HDF5/netCDF library is not thread-safe: one reader per process (parallelism uses processes)
STRIDE = 64
MARGIN = 0.7                    # deg; stride 64 samples are ~50 km apart
CELL = 0.0025                   # output grid (~275 m)
MIN_NW, FULL_NW = 0.5, 100.0
LO_NW, HI_NW = 0.2, 60.0        # colour stretch: background glow (~0.5-1 nW) stays dark, real lights go orange -> yellow -> white
TIME_WINDOW_H = 3.0             # night pass over a longitude happens near 01:30 local solar time


def _manifest() -> dict[str, list[dict]]:
    """The manifest is re-read whenever the file changes, so a long-running server sees newly processed nights."""
    return _manifest_at(MANIFEST.stat().st_mtime_ns)


@lru_cache(maxsize=1)
def _manifest_at(_mtime_ns: int) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    with open(MANIFEST) as f:
        for r in csv.DictReader(f):
            if r["has_dnb"] == "True" and r["has_geo"] == "True" and r["dnb_path"] and r["geo_path"]:
                out.setdefault(r["date"], []).append(r)
    return out


def _coarse_geo(row: dict) -> tuple[np.ndarray, np.ndarray] | None:
    from netCDF4 import Dataset
    key = hashlib.md5(row["geo_path"].encode()).hexdigest()
    f = GEO_CACHE / f"{key}.npz"
    if f.is_file():
        z = np.load(f); return z["lat"], z["lon"]
    try:
        with _NC_LOCK, Dataset(row["geo_path"]) as g:
            lat = np.ma.filled(g["geolocation_data/latitude"][::STRIDE, ::STRIDE].astype(np.float32), np.nan)
            lon = np.ma.filled(g["geolocation_data/longitude"][::STRIDE, ::STRIDE].astype(np.float32), np.nan)
    except Exception:
        return None
    GEO_CACHE.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(f, lat=lat, lon=lon)
    return lat, lon


def _granules(date: str, s: float, w: float, n: float, e: float) -> list[dict]:
    clon = (w + e) / 2
    want = (1.5 - clon / 15.0) % 24
    hits = []
    for r in _manifest().get(date, []):
        t = datetime.fromisoformat(r["t_start"].replace("Z", "+00:00"))
        h = t.hour + t.minute / 60
        # no time filter: every granule that overlaps the box is used
        g = _coarse_geo(r)
        if g is None:
            continue
        lat, lon = g
        m = (lat >= s - MARGIN) & (lat <= n + MARGIN) & (lon >= w - MARGIN) & (lon <= e + MARGIN)
        if m.any():
            ridx = np.nonzero(m.any(axis=1))[0]
            r["_rows"] = (max(0, int(ridx.min() - 1) * STRIDE), (int(ridx.max()) + 2) * STRIDE)   # only these scan lines touch the box
            hits.append(r)
    return hits


def _read_granule(row: dict, s, w, n, e):
    from netCDF4 import Dataset
    r0, r1 = row.get("_rows", (0, None))
    with _NC_LOCK, Dataset(row["geo_path"]) as g, Dataset(row["dnb_path"]) as d:
        lat = np.ma.filled(g["geolocation_data/latitude"][r0:r1, :].astype(np.float32), np.nan)
        lon = np.ma.filled(g["geolocation_data/longitude"][r0:r1, :].astype(np.float32), np.nan)
        inside = (lat >= s - 0.02) & (lat <= n + 0.02) & (lon >= w - 0.02) & (lon <= e + 0.02)
        if not inside.any():
            return None
        rr, cc = np.nonzero(inside)
        a0, a1, c0, c1 = rr.min(), rr.max() + 1, cc.min(), cc.max() + 1
        rad = np.ma.filled(d["observation_data/DNB_observations"][r0 + a0:r0 + a1, c0:c1].astype(np.float64), np.nan) * 1e9
        la, lo, ins = lat[a0:a1, c0:c1], lon[a0:a1, c0:c1], inside[a0:a1, c0:c1]
    ok = ins & np.isfinite(rad)            # only fill values / NaN cannot be drawn; negatives, saturation, everything else is kept
    if not ok.any():
        return None
    return la[ok], lo[ok], rad[ok].astype(np.float32)


def _colorize(a: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """Same look as the DNB layer: black background -> dark orange -> yellow -> white. Every observed pixel is drawn."""
    v = np.log10(np.clip(a, LO_NW, None))
    t = np.clip((v - np.log10(LO_NW)) / (np.log10(HI_NW) - np.log10(LO_NW)), 0, 1)
    st = np.array([0.0, 0.3, 0.55, 0.75, 1.0])
    rgb = np.array([[0, 0, 0], [70, 30, 5], [255, 140, 30], [255, 205, 70], [255, 250, 225]], np.float32)
    out = np.zeros(a.shape + (4,), np.uint8)
    for c in range(3):
        out[..., c] = np.interp(t, st, rgb[:, c]).astype(np.uint8)
    out[..., 3] = np.where(valid, 255, 0).astype(np.uint8)
    return out


def _stats(grid: np.ndarray) -> dict:
    v = grid[np.isfinite(grid)]
    if not v.size:
        return {"covered": 0.0}
    lit = v[v >= 0.5]
    return {"covered": round(float(v.size / grid.size), 4), "mean_all": round(float(v.mean()), 3), "max": round(float(v.max()), 2),
            "total": round(float(v.sum()), 1), "lit_cells": int(lit.size), "cells": int(v.size),
            "low": int(((v >= 0.5) & (v < 5)).sum()), "average": int(((v >= 5) & (v < 30)).sum()), "high": int((v >= 30).sum())}


def _frame_job(args):
    raw_frame(args[0], args[1])
    return True


def raw_timeline(bbox, dates: list[str]) -> list[dict]:
    """Per-night statistics of the raw (unfiltered) DNB inside the box, same row schema as the processed timeline."""
    import json
    todo = [d for d in dates if not (CACHE / (_key(bbox, d) + ".json")).is_file()]
    if len(todo) > 1:                                      # nights are independent: build the uncached ones in parallel processes
        try:
            import multiprocessing as mp
            from concurrent.futures import ProcessPoolExecutor
            with ProcessPoolExecutor(max_workers=min(8, len(todo)), mp_context=mp.get_context("spawn")) as ex:
                list(ex.map(_frame_job, [(tuple(bbox), d) for d in todo]))
        except Exception:
            pass
    for d in dates:
        raw_frame(bbox, d)                                 # cached now (or built here if the pool was unavailable)
    rows = []
    for d in dates:
        sj = CACHE / (_key(bbox, d) + ".json")
        st = json.loads(sj.read_text()) if sj.is_file() else {"covered": 0.0}
        cov = st.get("covered", 0.0)
        has = cov > 0
        rows.append({"date": d, "satellite": "NOAA-20+NOAA-21 raw", "coverage": cov, "observed_share": cov, "lit_share": round(st.get("lit_cells", 0) / max(st.get("cells", 1), 1), 4),
                     "lit_density": round(st.get("lit_cells", 0) / max(st.get("cells", 1), 1), 4) if has else None,
                     "valid_cells": st.get("cells", 0), "lit_cells": st.get("lit_cells", 0), "low": st.get("low", 0), "average": st.get("average", 0), "high": st.get("high", 0),
                     "mean": st.get("mean_all"), "median": None, "max": st.get("max"), "total": st.get("total"),
                     "mean_all": st.get("mean_all"), "lit_frac": None, "high_frac": None,
                     "total_est": (round(st["total"] / cov, 1) if has and cov > 0.05 else None), "usable": has})
    return rows


def _key(bbox, date) -> str:
    s, w, n, e = bbox
    return hashlib.md5(f"{s:.4f},{w:.4f},{n:.4f},{e:.4f},{date}".encode()).hexdigest()


def raw_frame(bbox: tuple[float, float, float, float], date: str) -> tuple[bytes, tuple[float, float, float, float]] | None:
    """bbox = (south, west, north, east). Returns (png, bounds) or None when no granule covers the box."""
    from PIL import Image
    from scipy.spatial import cKDTree
    s, w, n, e = bbox
    key = _key(bbox, date)
    f = CACHE / f"{key}.png"
    if f.is_file():
        if f.stat().st_size > 0:
            return f.read_bytes(), bbox
        # an EMPTY frame means "no granule covered the box" - only trust it if the manifest has not changed since it was cached
        if MANIFEST.stat().st_mtime <= f.stat().st_mtime:
            return None
    CACHE.mkdir(parents=True, exist_ok=True)
    cell = max(CELL, max(e - w, n - s) / 1200.0)       # big boxes: keep the grid under ~1200 px a side
    cols, rows = max(1, int(round((e - w) / cell))), max(1, int(round((n - s) / cell)))
    grid = np.full((rows, cols), np.nan, np.float32)
    used = 0
    for r in _granules(date, s, w, n, e):
        got = _read_granule(r, s, w, n, e)
        if got is None:
            continue
        la, lo, v = got
        cy = n - (np.arange(rows) + 0.5) * cell; cx = w + (np.arange(cols) + 0.5) * cell
        gx, gy = np.meshgrid(cx, cy)
        dist, idx = cKDTree(np.c_[lo, la]).query(np.c_[gx.ravel(), gy.ravel()], distance_upper_bound=0.015)
        ok = np.isfinite(dist)
        layer = np.full(gx.size, np.nan, np.float32); layer[ok] = v[idx[ok]]
        grid = np.fmax(grid, layer.reshape(rows, cols)); used += 1
    import json
    (CACHE / f"{key}.json").write_text(json.dumps(_stats(grid)))
    np.save(CACHE / f"{key}.npy", grid)
    if not used:
        f.write_bytes(b""); return None
    import io
    buf = io.BytesIO(); Image.fromarray(_colorize(np.nan_to_num(grid, nan=0.0), np.isfinite(grid))).save(buf, "PNG")
    f.write_bytes(buf.getvalue())
    return buf.getvalue(), bbox
