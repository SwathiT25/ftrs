#!/usr/bin/env python3
"""Thick-cloud mask + cloud-free raw frames for the monitored regions (AOIs), used by the change detection.

Why: the VIIRS cloud mask gives CONFIDENCE classes, not thickness (0 Cloudy, 1 Probably cloudy, 2 Probably clear, 3 Clear).
Light shines through thin cloud, so only the surest cloud (class 0 = thick / opaque as far as this mask can tell) is masked.
Classes 1, 2, 3 and "no cloud info" are kept. This is a proxy: class 1 also contains some real cloud.

Per region x night this writes next to the raw frame (outputs/region_raw/<key>.*, same grid as raw_dnb.raw_frame):
    <key>_nothick.npy   float32 radiance grid like <key>.npy, but pixels whose cloud class is 0 are dropped (NaN = not observed)
    <key>_thick.npy     uint8  1 = thick cloud (every observation of the cell is class 0), 0 = not thick, 255 = no cloud mask here
    <key>_thick.png     RGBA overlay of the thick-cloud cells for the AOI map
    <key>_thick.json    shares: thick_share, covered_share

region_change_alerts.py --thick-cloud-mask then reads <key>_nothick.npy instead of <key>.npy.

Usage (from NightLight_JPSS_Live):
    PYTHONPATH=service ../common_venv/bin/python tools/build_region_thick_cloud.py                       # all regions, all nights
    PYTHONPATH=service ../common_venv/bin/python tools/build_region_thick_cloud.py --dates 2026-11-13 2026-11-14 --regions Korla-1
    --classes 0 1      which cloud classes count as thick (default 0 only)
    --force            rebuild even if the files exist
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from multiprocessing import Pool
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "service"))
sys.path.insert(0, str(ROOT / "tools"))
from jpss_live import raw_dnb  # noqa: E402
import region_night_quality as rq  # noqa: E402

MAX_DIST = 0.015          # same nearest-pixel distance as raw_dnb.raw_frame


def build(args):
    (name, lat, lon), date, thick_classes, force = args
    s, w, n, e = rq.box(lat, lon)
    key = raw_dnb._key((s, w, n, e), date)
    base = raw_dnb.CACHE / key
    out_npy = Path(str(base) + "_nothick.npy")
    if out_npy.is_file() and not force:
        return name, date, "skip"
    if not (raw_dnb.CACHE / f"{key}.npy").is_file():
        return name, date, "no raw frame (run prerender_region_raw.py first)"
    from scipy.spatial import cKDTree
    cell = max(raw_dnb.CELL, max(e - w, n - s) / 1200.0)
    cols, rows = max(1, int(round((e - w) / cell))), max(1, int(round((n - s) / cell)))
    cy = n - (np.arange(rows) + 0.5) * cell
    cx = w + (np.arange(cols) + 0.5) * cell
    gx, gy = np.meshgrid(cx, cy)
    q = np.c_[gx.ravel(), gy.ravel()]
    rad = np.full(rows * cols, np.nan, np.float32)
    thick_any = np.zeros(rows * cols, bool)
    kept_any = np.zeros(rows * cols, bool)      # an observation that is not thick cloud (incl. no cloud info)
    has_cloud_info = np.zeros(rows * cols, bool)
    used = 0
    for r in raw_dnb._granules(date, s, w, n, e):
        p = rq.read_pixels(r, s, w, n, e)
        if p is None:
            continue
        dist, idx = cKDTree(np.c_[p["lon"], p["lat"]]).query(q, distance_upper_bound=MAX_DIST)
        hit = np.isfinite(dist)
        cls = np.full(q.shape[0], -1, np.int16)
        cls[hit] = p["cloud"][idx[hit]]
        layer = np.full(q.shape[0], np.nan, np.float32)
        layer[hit] = p["rad"][idx[hit]]
        thick = hit & np.isin(cls, thick_classes)
        keep = hit & ~thick
        has_cloud_info |= hit & (cls >= 0)
        thick_any |= thick
        kept_any |= keep
        layer[~keep] = np.nan
        rad = np.fmax(rad, layer)
        used += 1
    if not used:
        return name, date, "no granule"
    thick_cell = thick_any & ~kept_any
    mask = np.where(has_cloud_info, thick_cell.astype(np.uint8), 255).reshape(rows, cols)
    np.save(out_npy, rad.reshape(rows, cols))
    np.save(Path(str(base) + "_thick.npy"), mask)
    from PIL import Image
    rgba = np.zeros((rows, cols, 4), np.uint8)
    rgba[mask == 1] = (120, 150, 190, 150)       # slate blue, semi-transparent
    Image.fromarray(rgba).save(str(base) + "_thick.png")
    cov = float((mask != 255).mean())
    Path(str(base) + "_thick.json").write_text(json.dumps({
        "classes": list(thick_classes), "thick_share": round(float((mask == 1).mean()), 4),
        "covered_share": round(cov, 4), "granules": used}))
    return name, date, f"ok thick={(mask == 1).mean():.0%} covered={cov:.0%}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dates", nargs="*", help="YYYY-MM-DD (default: every night with nightly rasters)")
    ap.add_argument("--regions", default="", help="comma list (default: all)")
    ap.add_argument("--classes", nargs="*", type=int, default=[0])
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    if a.dates:
        dates = a.dates
    else:
        import glob, re
        dates = sorted({re.search(r"_(\d{4})(\d{2})(\d{2})_", os.path.basename(t)).expand(r"\1-\2-\3")
                        for t in glob.glob(str(ROOT / "outputs/nightly/*/*/vnl_noaa2[01]_*_radiance.tif"))})
    regs = [r for r in rq.REGIONS if not a.regions or r[0] in a.regions.split(",")]
    jobs = [(r, d, tuple(a.classes), a.force) for d in dates for r in regs]   # date-major: granule cache is reused
    print(f"{len(regs)} regions x {len(dates)} nights = {len(jobs)} jobs; thick cloud classes = {a.classes}", flush=True)
    with Pool(a.workers) as pool:
        for i, res in enumerate(pool.imap_unordered(build, jobs), 1):
            print(i, len(jobs), *res, flush=True)


if __name__ == "__main__":
    main()
