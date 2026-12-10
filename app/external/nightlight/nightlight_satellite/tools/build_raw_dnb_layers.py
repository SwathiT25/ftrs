#!/usr/bin/env python3
"""Build the RAW (unfiltered) DNB night-light layer, Black-Marble style, for every date.

"Raw" = straight from the original VIIRS DNB granules (VJ102DNB / VJ202DNB + their geolocation files):
  - NO cloud mask, NO moon filter, NO solar-zenith (night) filter, NO view-angle filter, NO fire filter,
    NO quality flags. Only fill values / NaN cannot be drawn and are dropped.
  - NOAA-20 and NOAA-21 are combined by the per-cell MAXIMUM (same rule as the processed layer).
  - Because nothing is filtered you will see cloud-lit areas, moonlit clouds, twilight glow near the day/night
    boundary and the occasional glint. That is what "raw" means; the processed layer is the filtered one.

The picture looks exactly like the existing processed layer (same colour ramp, same Web-Mercator warp, same
extent 25E-180E / 15S-75N), only the input differs, so it drops straight into the same map overlay.

Outputs (the processed files in outputs/pngs_bright are NOT touched):
  outputs/pngs_raw/<date>.png         web size  (3100 px wide)  <- used by the UI
  outputs/pngs_raw_full/<date>.png    full size (6200 px wide)
  outputs/pngs_raw/<date>.json        statistics + input signature (lets a re-run skip unchanged dates)

STORAGE: the files are written to the NAS. On start-up the script creates
  <DATA_DIR>/raw/pngs_raw  and  <DATA_DIR>/raw/pngs_raw_full   (DATA_DIR default: the Night_Light_data share)
and makes outputs/pngs_raw and outputs/pngs_raw_full symlinks to them (same pattern as outputs/nightly), moving
any files already written locally. The rest of the project keeps using the outputs/... paths. If the NAS is not
mounted/writable the script stops instead of silently writing locally (use --local to override).

Usage:
  python tools/build_raw_dnb_layers.py --dry-run                 # list dates / granules, build nothing
  python tools/build_raw_dnb_layers.py --dates 2026-11-22        # one date (do this first)
  python tools/build_raw_dnb_layers.py                           # every date in data/manifest.csv
  python tools/build_raw_dnb_layers.py --force --workers 6
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "service"))

MANIFEST = ROOT / "data" / "manifest.csv"
OUT_WEB = ROOT / "outputs" / "pngs_raw"
OUT_FULL = ROOT / "outputs" / "pngs_raw_full"
NAS_RAW_ROOT = Path(os.environ.get(
    "DATA_DIR", "/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Night_Light_data")) / "raw"

PX_PER_DEG = 40                      # working grid: 0.025 deg cells (same as the processed layer's plate)
SOUTH, WEST, NORTH, EAST = -15.0, 25.0, 75.0, 180.0
N_ROWS = int(round((NORTH - SOUTH) * PX_PER_DEG))     # 3600
N_COLS = int(round((EAST - WEST) * PX_PER_DEG))       # 6200
NOISE_MIN, LOW_MAX, HIGH_MIN = 0.5, 5.0, 30.0         # nW/cm2/sr, same classes as the intensity panel


def log(msg: str) -> None:
    print(msg, flush=True)


# ------------------------------------------------------------------ binning
def bin_max(lat: np.ndarray, lon: np.ndarray, val: np.ndarray, px: int = PX_PER_DEG):
    """Per-cell maximum of `val` on the working grid. Returns (flat_cell_index, max_value) for the touched cells."""
    ok = np.isfinite(lat) & np.isfinite(lon) & np.isfinite(val)
    ok &= (lat > SOUTH) & (lat <= NORTH) & (lon >= WEST) & (lon < EAST)
    if not ok.any():
        return None
    row = ((NORTH - lat[ok]) * px).astype(np.int64)
    col = ((lon[ok] - WEST) * px).astype(np.int64)
    n_rows, n_cols = int(round((NORTH - SOUTH) * px)), int(round((EAST - WEST) * px))
    inb = (row >= 0) & (row < n_rows) & (col >= 0) & (col < n_cols)
    if not inb.any():
        return None
    flat = row[inb] * n_cols + col[inb]
    v = val[ok][inb]
    order = np.argsort(flat, kind="stable")
    fs, vs = flat[order], v[order]
    starts = np.flatnonzero(np.r_[True, fs[1:] != fs[:-1]])
    return fs[starts], np.maximum.reduceat(vs, starts).astype(np.float32)


def _granule_cells(args):
    """Worker (separate process): one granule -> (cells, max radiance in nW) or None. No filtering at all."""
    dnb_path, geo_path = args
    try:
        from netCDF4 import Dataset
        with Dataset(geo_path) as g, Dataset(dnb_path) as d:
            lat = np.ma.filled(g["geolocation_data/latitude"][:].astype(np.float32), np.nan)
            lon = np.ma.filled(g["geolocation_data/longitude"][:].astype(np.float32), np.nan)
            rad = np.ma.filled(d["observation_data/DNB_observations"][:].astype(np.float32), np.nan) * 1e9  # W -> nW
        if lat.shape != rad.shape:
            return None
        return bin_max(lat, lon, rad)
    except Exception as exc:  # corrupt / truncated file: skip it, keep going
        return ("ERR", f"{os.path.basename(dnb_path)}: {type(exc).__name__}: {exc}")


# ------------------------------------------------------------------ storage
def is_mount_point(path: Path) -> bool:
    """True if path is a mount point. os.path.ismount misses bind mounts of a folder from the same filesystem
    (same st_dev as the parent, e.g. NAS sub-folders bind-mounted by docker), so also read /proc/self/mountinfo."""
    if os.path.ismount(path):
        return True
    target = os.path.abspath(path)
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as f:
            for line in f:
                fields = line.split()
                if len(fields) > 4 and fields[4].replace("\\040", " ") == target:
                    return True
    except OSError:
        pass
    return False


def ensure_nas_storage(project_root: Path, nas_root: Path, names=("pngs_raw", "pngs_raw_full")) -> list[str]:
    """Make outputs/<name> a symlink to <nas_root>/<name>, moving files already written locally.

    Returns a list of human-readable actions. Raises RuntimeError if the NAS is not usable.
    """
    if not nas_root.is_dir() or not os.access(nas_root, os.W_OK):
        raise RuntimeError(f"NAS folder not available/writable: {nas_root}")
    actions = []
    for name in names:
        local = project_root / "outputs" / name
        nas = nas_root / name
        nas.mkdir(parents=True, exist_ok=True)
        if local.is_symlink():
            actions.append(f"{local} already -> {os.readlink(local)}")
            continue
        if is_mount_point(local):                          # docker bind mount onto the NAS: can't be rmdir'ed or replaced
            actions.append(f"{local} is already a mount point")
            continue
        if local.is_dir():
            moved = 0
            for f in sorted(local.iterdir()):
                if not f.is_file():
                    continue
                if f.name.endswith(".tmp.png"):          # half-written leftover of an interrupted run
                    f.unlink()
                    continue
                if not (nas / f.name).exists():
                    shutil.move(str(f), str(nas / f.name))
                    moved += 1
            local.rmdir()                                  # fails loudly if something unexpected is left
            actions.append(f"moved {moved} existing file(s) {local} -> {nas}")
        local.parent.mkdir(parents=True, exist_ok=True)
        local.symlink_to(nas)
        actions.append(f"linked {local} -> {nas}")
    return actions


# ---------------------------------------------------------------- manifest
def load_manifest() -> dict[str, list[dict]]:
    by_date: dict[str, list[dict]] = {}
    with open(MANIFEST, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("has_dnb") == "True" and r.get("has_geo") == "True" and r.get("dnb_path") and r.get("geo_path"):
                by_date.setdefault(r["date"], []).append(r)
    return by_date


def signature(rows: list[dict]) -> str:
    h = hashlib.sha1()
    for r in sorted(rows, key=lambda x: x["dnb_path"]):
        for k in ("dnb_path", "geo_path"):
            try:
                st = os.stat(r[k])
                h.update(f"{os.path.basename(r[k])}|{st.st_size}|{st.st_mtime_ns}".encode())
            except OSError:
                h.update(f"{r[k]}|missing".encode())
    h.update(f"px{PX_PER_DEG}".encode())
    return h.hexdigest()


# -------------------------------------------------------------------- stats
def plate_stats(plate: np.ndarray) -> dict:
    finite = plate[np.isfinite(plate)]
    lit = finite[finite >= NOISE_MIN]
    return {
        "cells_observed": int(finite.size),
        "active_cells": int(lit.size),
        "median_nw": round(float(np.median(lit)), 3) if lit.size else None,
        "peak_nw": round(float(lit.max()), 2) if lit.size else None,
        "low": int(((lit >= NOISE_MIN) & (lit < LOW_MAX)).sum()),
        "average": int(((lit >= LOW_MAX) & (lit < HIGH_MIN)).sum()),
        "high": int((lit >= HIGH_MIN).sum()),
        "grid_deg": 1.0 / PX_PER_DEG,
    }


# ------------------------------------------------------------------- render
def render(plate: np.ndarray, date: str) -> tuple[Path, Path]:
    """plate (nW, NaN = no data) -> full + web Web-Mercator PNGs, same renderer as the processed layer."""
    from PIL import Image
    from jpss_live.dnb_render import colorize, warp_to_mercator

    def save(rgba: np.ndarray, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp.png")
        Image.fromarray(rgba, "RGBA").save(tmp, "PNG", optimize=True)
        tmp.replace(path)

    clean = np.nan_to_num(plate, nan=0.0, posinf=0.0, neginf=0.0)
    clean[clean < 0] = 0
    full = OUT_FULL / f"{date}.png"
    save(warp_to_mercator(colorize(clean)), full)
    # web copy: 2x2 maximum pool -> 3100 px wide (same size as outputs/pngs_bright)
    h, w = clean.shape
    pooled = clean.reshape(h // 2, 2, w // 2, 2).max(axis=(1, 3))
    web = OUT_WEB / f"{date}.png"
    save(warp_to_mercator(colorize(pooled)), web)
    return web, full


def build_date(date: str, rows: list[dict], workers: int) -> dict:
    t0 = time.time()
    plate = np.full((N_ROWS, N_COLS), np.nan, np.float32).ravel()
    jobs = [(r["dnb_path"], r["geo_path"]) for r in rows]
    used = failed = 0
    with ProcessPoolExecutor(max_workers=max(1, workers)) as ex:
        for res in ex.map(_granule_cells, jobs, chunksize=1):
            if res is None:
                continue
            if isinstance(res[0], str) and res[0] == "ERR":
                failed += 1
                log(f"    [warn] {res[1]}")
                continue
            cells, vals = res
            plate[cells] = np.fmax(plate[cells], vals)
            used += 1
    plate = plate.reshape(N_ROWS, N_COLS)
    stats = plate_stats(plate)
    web, full = render(plate, date)
    stats.update(date=date, granules_used=used, granules_failed=failed, granules_total=len(rows),
                 satellites=sorted({r["satellite"] for r in rows}), signature=signature(rows),
                 built_at_ist=time.strftime("%Y-%m-%d %H:%M:%S"), seconds=round(time.time() - t0, 1),
                 note="RAW: no cloud/moon/solar/view/fire/quality filtering; NOAA-20+21 per-cell maximum")
    (OUT_WEB / f"{date}.json").write_text(json.dumps(stats, indent=1), encoding="utf-8")
    return stats


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dates", nargs="+", help="only these YYYY-MM-DD dates (default: every date in the manifest)")
    ap.add_argument("--force", action="store_true", help="rebuild even if the inputs are unchanged")
    ap.add_argument("--dry-run", action="store_true", help="list what would be built and stop")
    ap.add_argument("--workers", type=int, default=4, help="parallel granule readers (default 4; ~1 GB each)")
    ap.add_argument("--local", action="store_true", help="write to the local outputs/ folder instead of the NAS (not recommended)")
    args = ap.parse_args()

    by_date = load_manifest()
    dates = sorted(by_date)
    if args.dates:
        missing = [d for d in args.dates if d not in by_date]
        if missing:
            log(f"[warn] no raw DNB granules in the manifest for: {missing}")
        dates = sorted(d for d in args.dates if d in by_date)
    if not dates:
        log("ERROR: nothing to build.")
        return 1

    if not args.dry_run and not args.local:
        try:
            for a in ensure_nas_storage(ROOT, NAS_RAW_ROOT):
                log(f"[nas] {a}")
        except Exception as exc:
            log(f"ERROR: {exc}\n       Not writing locally by accident. Fix the NAS mount, or pass --local to override.")
            return 1
    log(f"{len(dates)} date(s); workers={args.workers}")
    log(f"output: {OUT_WEB.resolve()} (web)  and  {OUT_FULL.resolve()} (full)")
    built = skipped = 0
    for d in dates:
        rows = by_date[d]
        jf = OUT_WEB / f"{d}.json"
        if not args.force and jf.is_file() and (OUT_WEB / f"{d}.png").is_file():
            try:
                if json.loads(jf.read_text()).get("signature") == signature(rows):
                    log(f"[fresh] {d}: unchanged, skipping ({len(rows)} granules)")
                    skipped += 1
                    continue
            except Exception:
                pass
        if args.dry_run:
            log(f"[would build] {d}: {len(rows)} granules ({', '.join(sorted({r['satellite'] for r in rows}))})")
            continue
        log(f"[build] {d}: {len(rows)} granules ...")
        s = build_date(d, rows, args.workers)
        log(f"[done]  {d}: {s['granules_used']}/{s['granules_total']} granules, {s['active_cells']:,} active cells, "
            f"peak {s['peak_nw']} nW, {s['seconds']} s")
        built += 1
    log(f"\nraw layers: built {built}, unchanged/skipped {skipped}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
