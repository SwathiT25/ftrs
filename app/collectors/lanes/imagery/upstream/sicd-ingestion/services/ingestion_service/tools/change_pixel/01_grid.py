#!/usr/bin/env python3
"""Step 1: put every night on ONE fixed grid at the DNB pixel size.

Rule (method doc): each cell takes the MEAN of the DNB pixels whose CENTRES fall in it - no bilinear / cubic blending, no gap filling.
Per night, per region (50 km half-width context, the UI bbox only clips this), per satellite and merged:
    rad         mean DNB radiance of the source pixels in the cell (nW/cm2/sr)
    n_px        number of source pixels in the cell
    vza         mean |sensor zenith| (deg)            -> the 'sensor zenith' layer
    valid       1 if >= 1 source pixel fell in the cell (a real observation), else 0
    sat         0 none | 1 NOAA-20 | 2 NOAA-21        -> the 'satellite' layer (merged file)
  + geometry kept from the same granule read, used by Step 2 (no re-reading): sza (solar zenith), lza (lunar zenith), moon_illum (%),
    flag_frac (share of source pixels with a non-zero DNB quality flag).
Merging two satellites over one cell: the observation with the LOWER sensor zenith is kept (closest to nadir); the other is still saved
in its own per-satellite file (needed for the two-satellite check).
Nothing is dropped here: twilight, moon, view angle, cloud and quality are Steps 2-3.
Outputs: data/change_pixel/grid/<region>/<night>_{MERGED,NOAA20,NOAA21}.tif, grid.json per region, grid_log.csv (counts + checks).
Usage: python 01_grid.py [--nights 2026-11-20,2026-11-21] [--regions Paka,Korla-1] [--workers 6] [--force]"""
import argparse, csv, json
from multiprocessing import Pool
import numpy as np
from netCDF4 import Dataset
from scipy import ndimage
import config as C, common as K
from jpss_live import raw_dnb


def read_pixels(row, s, w, n, e):
    """Per-pixel arrays of one granule inside the box (fill values / NaN radiance dropped, nothing else)."""
    r0, r1 = row.get("_rows", (0, None))
    with raw_dnb._NC_LOCK, Dataset(row["geo_path"]) as g, Dataset(row["dnb_path"]) as d:
        G = g["geolocation_data"]
        lat = np.ma.filled(G["latitude"][r0:r1, :].astype(np.float32), np.nan); lon = np.ma.filled(G["longitude"][r0:r1, :].astype(np.float32), np.nan)
        inside = (lat >= s) & (lat <= n) & (lon >= w) & (lon <= e)
        if not inside.any(): return None
        rr, cc = np.nonzero(inside); a0, a1, c0, c1 = rr.min(), rr.max() + 1, cc.min(), cc.max() + 1
        sl = (slice(r0 + a0, r0 + a1), slice(c0, c1))
        geo = lambda nme: np.ma.filled(G[nme][sl].astype(np.float32), np.nan)
        sza, vza, lza, mil = geo("solar_zenith"), np.abs(geo("sensor_zenith")), geo("lunar_zenith"), geo("moon_illumination_fraction")
        rad = np.ma.filled(d["observation_data/DNB_observations"][sl].astype(np.float64), np.nan) * 1e9
        try: qf = np.ma.filled(d["observation_data/DNB_quality_flags"][sl], 0).astype(np.int32)
        except Exception: qf = np.zeros(rad.shape, np.int32)
    ins = inside[a0:a1, c0:c1]; ok = ins & np.isfinite(rad)
    if not ok.any(): return None
    la, lo = lat[a0:a1, c0:c1], lon[a0:a1, c0:c1]
    return dict(lat=la[ok], lon=lo[ok], rad=rad[ok].astype(np.float32), vza=vza[ok], sza=sza[ok], lza=lza[ok], mil=mil[ok], flag=(qf[ok] != 0).astype(np.float32))


def grid_pixels(P, g):
    """Cell mean of the pixels whose centres fall in the cell (np.bincount; no interpolation)."""
    nr, nc = g["nrow"], g["ncol"]; N = nr * nc
    row = np.floor((g["north"] - P["lat"]) / g["dlat"]).astype(np.int64); col = np.floor((P["lon"] - g["west"]) / g["dlon"]).astype(np.int64)
    ins = (row >= 0) & (row < nr) & (col >= 0) & (col < nc); idx = row[ins] * nc + col[ins]
    cnt = np.bincount(idx, minlength=N).astype(np.float64)
    def mean(x):
        v = x[ins].astype(np.float64); good = np.isfinite(v); c = np.bincount(idx[good], minlength=N); s = np.bincount(idx[good], weights=v[good], minlength=N)
        return np.where(c > 0, s / np.maximum(c, 1), np.nan).reshape(nr, nc).astype(np.float32)
    out = dict(rad=mean(P["rad"]), n_px=cnt.reshape(nr, nc).astype(np.float32), vza=mean(P["vza"]), sza=mean(P["sza"]), lza=mean(P["lza"]),
               moon_illum=mean(P["mil"]), flag_frac=mean(P["flag"]))
    out["valid"] = (out["n_px"] > 0).astype(np.float32)
    check = dict(px_in_grid=int(ins.sum()), rad_sum_pixels=float(P["rad"][ins].astype(np.float64).sum()),
                 rad_sum_cells=float(np.nansum(out["rad"].astype(np.float64) * out["n_px"])))
    return out, check


def merge(per_sat):
    """One layer set per night: where both satellites observed a cell keep the one with the lower sensor zenith."""
    names = ["NOAA20", "NOAA21"]; have = [s for s in names if s in per_sat]
    first = per_sat[have[0]]; shape = first["rad"].shape
    pick = np.zeros(shape, np.uint8)
    for s in have:
        v = per_sat[s]["valid"] > 0
        if not (pick > 0).any(): pick[v] = K.SATS[s]; continue
        cur_vza = np.where(pick == 1, per_sat["NOAA20"]["vza"] if "NOAA20" in per_sat else np.nan, np.where(pick == 2, per_sat["NOAA21"]["vza"] if "NOAA21" in per_sat else np.nan, np.inf))
        better = v & ((pick == 0) | (per_sat[s]["vza"] < np.nan_to_num(cur_vza, nan=np.inf)))
        pick[better] = K.SATS[s]
    m = {k: np.full(shape, np.nan, np.float32) for k in first}
    for s in have:
        sel = pick == K.SATS[s]
        for k in m: m[k][sel] = per_sat[s][k][sel]
    m["n_px"] = np.where(pick > 0, m["n_px"], 0).astype(np.float32); m["valid"] = (pick > 0).astype(np.float32); m["sat"] = pick.astype(np.float32)
    return m


def region_night(region, lat, lon, night, force):
    g = C.grid_def(lat, lon); s, w, n, e = C.grid_bounds(g)
    outs = {w_: K.grid_path(region, night, w_) for w_ in ("MERGED", "NOAA20", "NOAA21")}
    if not force and outs["MERGED"].exists(): return None
    rows = raw_dnb._granules(night, s, w, n, e); by = {}
    for r in rows:
        try: p = read_pixels(r, s, w, n, e)
        except Exception as ex:
            print(f"  [warn] {region} {night} {r.get('key')}: {ex}", flush=True); continue
        if p is not None: by.setdefault(r["satellite"].upper(), []).append(p)
    if not by: return dict(region=region, night=night, sats="", granules=0, pixels=0, valid_cells=0)
    per_sat, checks = {}, {}
    for sat, parts in by.items():
        P = {k: np.concatenate([q[k] for q in parts]) for k in parts[0]}
        per_sat[sat], checks[sat] = grid_pixels(P, g)
        K.write_layers(outs[sat], g, per_sat[sat])
    mg = merge(per_sat); K.write_layers(outs["MERGED"], g, {k: mg[k] for k in K.LAYERS})
    v = mg["valid"] > 0; filled = ndimage.binary_fill_holes(ndimage.binary_closing(v, iterations=3)); holes = filled & ~v
    cs = sum(c["rad_sum_cells"] for c in checks.values()); ps = sum(c["rad_sum_pixels"] for c in checks.values())
    return dict(region=region, night=night, sats="+".join(sorted(by)), granules=sum(len(x) for x in by.values()), pixels=sum(c["px_in_grid"] for c in checks.values()),
                valid_cells=int(v.sum()), hole_frac=round(float(holes.sum() / max(filled.sum(), 1)), 4), mean_px_per_cell=round(float(np.nanmean(mg["n_px"][v])), 3),
                both_sats_cells=int(((per_sat.get("NOAA20", {"valid": np.zeros(1)})["valid"] > 0) & (per_sat.get("NOAA21", {"valid": np.zeros(1)})["valid"] > 0)).sum()) if len(per_sat) == 2 else 0,
                rad_mass_rel_err=round(abs(cs - ps) / max(abs(ps), 1e-9), 8), vza_mean=round(float(np.nanmean(mg["vza"][v])), 1))


def night_job(a):
    night, regions, force = a; rows = []
    for name, lat, lon in regions:
        try:
            r = region_night(name, lat, lon, night, force)
            if r: rows.append(r)
        except Exception as ex:
            print(f"  [error] {name} {night}: {ex}", flush=True)
    lp = C.WORK_DIR / "grid" / "_log" / f"{night}.json"; lp.parent.mkdir(parents=True, exist_ok=True)
    if rows:                                                               # merge with rows of earlier / partial runs (resumable)
        old = json.loads(lp.read_text()) if lp.exists() else []
        lp.write_text(json.dumps([r for r in old if r["region"] not in {x["region"] for x in rows}] + rows))
    return night, len(rows)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--nights"); ap.add_argument("--regions"); ap.add_argument("--workers", type=int, default=6); ap.add_argument("--force", action="store_true")
    args = ap.parse_args(); regs = C.monitored_regions()
    if args.regions: want = set(args.regions.split(",")); regs = [r for r in regs if r[0] in want]
    nights = args.nights.split(",") if args.nights else sorted(raw_dnb._manifest())
    for name, lat, lon in regs:                                           # grid definition saved once per region
        d = K.grid_dir(name); d.mkdir(parents=True, exist_ok=True); (d / "grid.json").write_text(json.dumps(C.grid_def(lat, lon), indent=1))
    jobs = [(n, regs, args.force) for n in nights]; print(f"{len(regs)} regions x {len(nights)} nights, cell {C.CELL_M:.0f} m, context {C.CONTEXT_HALF_KM:.0f} km half-width")
    with Pool(args.workers) as p:
        for i, (n, k) in enumerate(p.imap_unordered(night_job, jobs), 1): print(f"  night {n}: {k} region rows  ({i}/{len(jobs)})", flush=True)
    rows = [r for f in sorted((C.WORK_DIR / "grid" / "_log").glob("*.json")) for r in json.loads(f.read_text())]
    if rows:
        cols = sorted({k for r in rows for k in r}, key=lambda k: (k not in ("region", "night"), k))
        with open(C.WORK_DIR / "grid" / "grid_log.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols); w.writeheader(); w.writerows(sorted(rows, key=lambda r: (r["region"], r["night"])))
        print("log ->", C.WORK_DIR / "grid" / "grid_log.csv", f"({len(rows)} region-nights)")

if __name__ == "__main__":
    main()
