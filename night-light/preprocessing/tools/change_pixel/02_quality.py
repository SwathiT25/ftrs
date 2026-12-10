#!/usr/bin/env python3
"""Step 2: night quality (method doc, Pipeline step 2).

  * Drop twilight: cells with solar zenith < 108 deg are not night measurements -> unobserved.
  * Sensor zenith > 60 deg (swath edge): excluded from the BASELINE, kept in scoring with HALF weight (0.5).
  * Moonlit nights are KEPT (Step 4 removes moonlight with the tile offset); moon geometry is only recorded for tags / the timeline.
  * ADDITION (config QUALITY_FLAG_DROP): cells whose DNB pixels are mostly quality-flagged are unobserved (3.9 % of cells).
Per region-night and per file (MERGED, NOAA20, NOAA21) it writes data/change_pixel/quality/<region>/<night>_<which>.tif:
    night_ok     1 = observed at night with a trustworthy value (valid, not twilight, not flagged)
    twilight     1 = dropped because solar zenith < 108 deg
    flagged      1 = dropped because of the DNB quality flag
    edge         1 = night_ok but sensor zenith > 60 deg
    baseline_ok  1 = night_ok and NOT edge     (cells allowed into the baseline, Step 5)
    weight       score weight: 1.0 baseline_ok, 0.5 edge, 0 not usable
and quality_log.csv (shares + moon geometry per region-night).
Usage: python 02_quality.py [--workers 6]"""
import argparse, csv, glob, json, os
from multiprocessing import Pool
import numpy as np
import config as C, common as K

WHICH = ("MERGED", "NOAA20", "NOAA21")

def quality_layers(L):
    v = L["valid"] > 0
    twilight = v & (L["sza"] < C.SZA_NIGHT_MIN)
    flagged = v & ~twilight & (L["flag_frac"] >= C.QUALITY_FLAG_FRAC) if C.QUALITY_FLAG_DROP else np.zeros_like(v)
    night_ok = v & ~twilight & ~flagged
    edge = night_ok & (L["vza"] > C.VZA_EDGE)
    base = night_ok & ~edge
    weight = np.where(base, 1.0, np.where(edge, C.VZA_EDGE_WEIGHT, 0.0))
    return dict(night_ok=night_ok, twilight=twilight, flagged=flagged, edge=edge, baseline_ok=base, weight=weight)

def job(path):
    region = os.path.basename(os.path.dirname(path)); night, which = os.path.basename(path)[:-4].split("_")
    L = K.read_layers(path); Q = quality_layers(L); v = L["valid"] > 0
    out = C.WORK_DIR / "quality" / region / f"{night}_{which}.tif"
    K.write_layers(out, json.loads((K.grid_dir(region) / "grid.json").read_text()), {k: q.astype("float32") for k, q in Q.items()})
    nv = max(int(v.sum()), 1); ok = Q["night_ok"]; mo = ok & np.isfinite(L["lza"])
    return dict(region=region, night=night, which=which, valid_cells=int(v.sum()), twilight=round(Q["twilight"].sum() / nv, 4), flagged=round(Q["flagged"].sum() / nv, 4),
                edge=round(Q["edge"].sum() / nv, 4), baseline_ok=round(Q["baseline_ok"].sum() / nv, 4), night_ok=round(ok.sum() / nv, 4),
                moon_up_share=round(float((L["lza"][mo] < 90).mean()), 3) if mo.any() else "", moon_illum_pct=round(float(np.nanmean(L["moon_illum"][mo])), 1) if mo.any() else "",
                moon_elev_deg=round(float(90 - np.nanmean(L["lza"][mo])), 1) if mo.any() else "", min_sza=round(float(np.nanmin(L["sza"][v])), 1) if v.any() else "")

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--workers", type=int, default=6); a = ap.parse_args()
    files = sorted(f for f in glob.glob(str(C.WORK_DIR / "grid" / "*" / "*.tif")))
    print(f"{len(files)} grid files, quality flag drop = {C.QUALITY_FLAG_DROP}")
    with Pool(a.workers) as p: rows = [r for r in p.imap_unordered(job, files, chunksize=8) if r["valid_cells"] > 0]
    rows.sort(key=lambda r: (r["region"], r["night"], r["which"]))
    with open(C.WORK_DIR / "quality" / "quality_log.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    print("log ->", C.WORK_DIR / "quality" / "quality_log.csv", f"({len(rows)} rows)")

if __name__ == "__main__":
    main()
