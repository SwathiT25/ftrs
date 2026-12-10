#!/usr/bin/env python3
"""Step 1: clean every tile-year, check coverage, build one VRT mosaic per year.

For each tile-year (VJ146A4 *.h5, layer NearNadir_Composite_Snow_Free):
  valid = real radiance (not -999.9 fill / NaN / 65535-style fill), quality flag in QUALITY_KEEP, land (land/water mask),
          inside an Asian country polygon (this also removes ocean / ship / platform lights beyond the coast)
  flare = isolated very bright pixel inside an oil/gas province (heuristic, see config) or near --flare-points  -> removed
  band 1 = radiance where valid & >= 0.5 nW/cm2/sr & not flare, else NaN        (EPSG:4326, nodata NaN)
  band 2 = 1.0 where a trustworthy observation exists (valid & not flare), else 0   (lets step 2 treat "dark" as 0, not as missing)
Outputs: WORK_DIR/clean/<year>/<tile>.tif, clean_<year>.vrt, tile_stats.csv, coverage_report.json
Flare transparency (algorithm unchanged): every removed flare pixel is saved, so false removals can be checked.
  WORK_DIR/flare/<year>/<tile>.tif   uint8 mask (1 = removed) for tiles where something was removed
  WEB_DIR/flare/flare_mask_<year>.tif   one mosaic per year
  WEB_DIR/flare_report.csv           pixels removed per oil/gas box and per year
  --flare-only  recompute just the masks/report for tiles that touch an oil/gas box (clean tiles are not touched)
"""
import argparse, json, re
import numpy as np, pandas as pd, rasterio
from scipy.ndimage import uniform_filter, binary_dilation
import config as C, common as K

def flare_mask(tile, rad, valid, pts):
    w, s, e, n = K.tile_bounds(tile); m = np.zeros(rad.shape, bool); px = C.TILE_PX / C.TILE_DEG
    boxes = [b for b in C.OIL_GAS_BOXES.values() if not (b[2] < w or b[0] > e or b[3] < s or b[1] > n)]
    if boxes:
        r = np.where(valid & np.isfinite(rad), rad, 0.0).astype("float32"); k = 7
        nb = (uniform_filter(r, k, mode="constant") * k * k - r) / (k * k - 1)       # mean of the 48 surrounding pixels
        cand = (r >= C.FLARE_MIN_NW) & (r >= C.FLARE_CONTRAST * np.maximum(nb, 1e-3))
        inbox = np.zeros(rad.shape, bool)
        for (bw, bs, be, bn) in boxes:
            c0, c1 = int(max(0, (bw - w) * px)), int(min(C.TILE_PX, (be - w) * px))
            r0, r1 = int(max(0, (n - bn) * px)), int(min(C.TILE_PX, (n - bs) * px))
            inbox[r0:r1, c0:c1] = True
        m |= cand & inbox
    if pts is not None and len(pts):
        sel = pts[(pts[:, 0] >= w) & (pts[:, 0] < e) & (pts[:, 1] > s) & (pts[:, 1] <= n)]
        if len(sel):
            cc = ((sel[:, 0] - w) * px).astype(int); rr = ((n - sel[:, 1]) * px).astype(int)
            m[np.clip(rr, 0, C.TILE_PX - 1), np.clip(cc, 0, C.TILE_PX - 1)] = True; m = binary_dilation(m, iterations=2)
    if C.FLARE_DILATE_PX and m.any(): m = binary_dilation(m, iterations=C.FLARE_DILATE_PX)
    return m

def slug(name): return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")

def box_slices(tile, box):
    w, s, e, n = K.tile_bounds(tile); px = C.TILE_PX / C.TILE_DEG; bw, bs, be, bn = box
    c0, c1 = int(max(0, (bw - w) * px)), int(min(C.TILE_PX, (be - w) * px)); r0, r1 = int(max(0, (n - bn) * px)), int(min(C.TILE_PX, (n - bs) * px))
    return (slice(r0, r1), slice(c0, c1)) if (c1 > c0 and r1 > r0) else None

def tile_hits_box(tile):
    w, s, e, n = K.tile_bounds(tile)
    return any(not (b[2] < w or b[0] > e or b[3] < s or b[1] > n) for b in C.OIL_GAS_BOXES.values())

def flare_box_counts(tile, removed):
    """Removed flare pixels inside each oil/gas box (a pixel in two overlapping boxes counts for both); 'outside_boxes' = from --flare-points."""
    cnt = {slug(k): 0 for k in C.OIL_GAS_BOXES}; inbox = np.zeros(removed.shape, bool)
    for k, b in C.OIL_GAS_BOXES.items():
        sl = box_slices(tile, b)
        if sl: cnt[slug(k)] = int(removed[sl].sum()); inbox[sl] = True
    cnt["outside_boxes"] = int((removed & ~inbox).sum())
    return cnt

def process(job):
    year, tile, path, pts, force, flare_only = job
    out = K.clean_path(year, tile)
    try:
        with rasterio.open(K.zones_path(tile)) as z: adm0 = z.read(1)
        rad = K.read_h5(path, C.GRID_LAYER).astype("float32")
        q = K.read_h5(path, C.QUALITY_LAYER); lw = K.read_h5(path, C.LANDWATER_LAYER)
        real = np.isfinite(rad) & (rad > C.FILL_RADIANCE + 1) & (rad >= 0) & (rad < 65000)
        qual = np.isin(q, C.QUALITY_KEEP); land = np.isin(lw, C.LAND_CODES)
        valid = real & qual & land & (adm0 > 0)
        fl = flare_mask(tile, rad, valid, pts)
        good = valid & ~fl; lit = good & (rad >= C.MIN_RADIANCE)
        removed = valid & fl
        row = dict(year=year, tile=tile, asia_px=int((adm0 > 0).sum()), valid_px=int(good.sum()), lit_px=int(lit.sum()),
                   sum_rad=float(rad[lit].sum()), flare_px=int(removed.sum()),
                   rej_fill_px=int((adm0 > 0).sum() - (real & (adm0 > 0)).sum()),
                   rej_quality_px=int((real & ~qual & (adm0 > 0)).sum()), rej_water_px=int((real & qual & ~land & (adm0 > 0)).sum()))
        row["flare_boxes"] = flare_box_counts(tile, removed)
        if removed.any():                                           # save the removed pixels so false removals can be inspected
            fp = C.WORK_DIR / "flare" / str(year) / f"{tile}.tif"; fp.parent.mkdir(parents=True, exist_ok=True)
            with rasterio.open(fp, "w", **K.tile_profile(1, "uint8", nodata=0)) as dst:
                dst.transform = K.tile_transform(tile); dst.write(removed.astype("uint8"), 1); dst.set_band_description(1, "removed_flare_pixel")
        if not flare_only and (force or not out.exists()):
            out.parent.mkdir(parents=True, exist_ok=True)
            with rasterio.open(out, "w", **K.tile_profile(2, "float32", nodata=np.nan)) as dst:
                dst.transform = K.tile_transform(tile)
                dst.write(np.where(lit, rad, np.nan).astype("float32"), 1); dst.write(good.astype("float32"), 2)
                dst.set_band_description(1, "radiance_nW_cm2_sr"); dst.set_band_description(2, "valid_observation")
        return row
    except Exception as e:                                         # keep going, report at the end
        return dict(year=year, tile=tile, error=str(e)[:300])

def flare_report(rows, boxes, years):
    """flare_report.csv: removed pixels per year x oil/gas box (+ total); per-year mosaic flare_mask_<year>.tif."""
    import shutil
    rec = {}
    for r, b in zip(rows, boxes):
        for k, v in b.items(): rec[(r["year"], k)] = rec.get((r["year"], k), 0) + v
    names = [slug(k) for k in C.OIL_GAS_BOXES] + ["outside_boxes"]
    tab = pd.DataFrame([dict(year=y, box=k, pixels_removed=rec.get((y, k), 0)) for y in sorted({r["year"] for r in rows}) for k in names])
    tot = {r["year"]: 0 for r in rows}
    for r in rows: tot[r["year"]] += r["flare_px"]
    tab = pd.concat([tab, pd.DataFrame([dict(year=y, box="TOTAL_removed_pixels", pixels_removed=v) for y, v in sorted(tot.items())])])
    C.WEB_DIR.mkdir(parents=True, exist_ok=True)
    rp = C.WEB_DIR / "flare_report.csv"
    if rp.exists():
        old = pd.read_csv(rp); tab = pd.concat([old[~old.year.isin(tab.year.unique())], tab])
    tab.sort_values(["year", "box"]).to_csv(rp, index=False)
    print("\nFLARE PIXELS REMOVED (per oil/gas box, per year)"); print(tab.pivot(index="box", columns="year", values="pixels_removed").fillna(0).astype(int).to_string())
    (C.WEB_DIR / "flare").mkdir(parents=True, exist_ok=True)
    for y in years:
        files = sorted(str(p) for p in (C.WORK_DIR / "flare" / str(y)).glob("*.tif"))
        if not files: continue
        lst = C.WORK_DIR / "flare" / f"flare_{y}.txt"; lst.write_text("\n".join(files)); vrt = C.WORK_DIR / "flare" / f"flare_{y}.vrt"
        K.sh(["gdalbuildvrt", "-overwrite", "-input_file_list", str(lst), str(vrt)])
        K.sh(["gdal_translate", "-q", "-co", "COMPRESS=DEFLATE", "-co", "TILED=YES", "-a_nodata", "0", str(vrt), str(C.WEB_DIR / "flare" / f"flare_mask_{y}.tif")])

def main():
    ap = K.common_args(argparse.ArgumentParser())
    ap.add_argument("--force", action="store_true"); ap.add_argument("--flare-only", action="store_true", help="only (re)compute flare masks + report for tiles touching an oil/gas box")
    ap.add_argument("--flare-points", help="optional CSV with lon,lat of known flares (e.g. VNF)")
    args = ap.parse_args()
    idx = json.loads((C.WORK_DIR / "zones" / "index.json").read_text())["tiles"]
    raw = K.scan_raw(); years = K.sel_years(args)
    pts = None
    if args.flare_points:
        pts = pd.read_csv(args.flare_points).iloc[:, :2].to_numpy(float)
    # ---- coverage check ----
    all_tiles = sorted({t for y in raw.values() for t in y})
    cov = {y: sorted(set(all_tiles) - set(raw.get(y, {}))) for y in C.YEARS}
    print("\nTILE COVERAGE (VJ146A4)")
    for y in C.YEARS: print(f"  {y}: {len(raw.get(y, {}))} tiles" + (f"   MISSING: {', '.join(cov[y])}" if cov[y] else "   complete"))
    miss_asia = {y: [t for t in cov[y] if t in idx] for y in C.YEARS}
    print("  -> all years have identical tile coverage" if not any(cov.values()) else "  -> WARNING: coverage differs between years (see above)")
    tiles = K.sel_tiles(args, idx)
    if args.flare_only and pts is None: tiles = [t for t in tiles if tile_hits_box(t)]
    jobs = [(y, t, raw[y][t], pts, args.force, args.flare_only) for y in years for t in tiles if t in raw.get(y, {})]
    print(f"\ncleaning {len(jobs)} tile-years with {args.workers} workers")
    rows = K.run_pool(process, jobs, args.workers, "clean")
    err = [r for r in rows if "error" in r]; ok = [r for r in rows if "error" not in r]
    sp = C.WORK_DIR / "tile_stats.csv"
    boxes = [r.pop("flare_boxes") for r in ok]
    df = pd.DataFrame(ok)
    flare_report(ok, boxes, years)
    if args.flare_only:                                              # clean tiles / stats / coverage untouched
        print("flare-only run: clean tiles, tile_stats.csv and VRTs left as they were"); return
    if sp.exists() and args.tiles or sp.exists() and args.years:
        df = pd.concat([pd.read_csv(sp), df]).drop_duplicates(["year", "tile"], keep="last")
    df.sort_values(["year", "tile"]).to_csv(sp, index=False)
    (C.WORK_DIR / "coverage_report.json").write_text(json.dumps(
        {"expected_tiles": len(all_tiles), "per_year": {y: len(raw.get(y, {})) for y in C.YEARS}, "missing": cov,
         "missing_asia_tiles": miss_asia, "errors": err}, indent=1))
    for y in years:
        files = sorted(str(K.clean_path(y, t)) for t in idx if K.clean_path(y, t).exists())
        if files:
            lst = C.WORK_DIR / "clean" / f"clean_{y}.txt"; lst.write_text("\n".join(files))
            K.sh(["gdalbuildvrt", "-overwrite", "-input_file_list", str(lst), str(C.WORK_DIR / "clean" / f"clean_{y}.vrt")])
    print(f"\nflare pixels removed: {int(df['flare_px'].sum()):,}   errors: {len(err)}")
    for e in err[:10]: print("  ERROR", e)
    print("done. cleaned tiles ->", C.WORK_DIR / "clean")

if __name__ == "__main__":
    main()
