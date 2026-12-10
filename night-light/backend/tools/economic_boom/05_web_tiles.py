#!/usr/bin/env python3
"""Step 5: XYZ map tiles for the UI (no giant raster embedded in the page).
Layers (all RGBA PNG, unlit / nodata / non-significant pixels are fully TRANSPARENT so the basemap shows through):
  class_<year>   Jenks Low/Mid/High light classes for each year in TILE_YEARS (unlit = transparent)
  trend          nighttime-light growth classes: strong (p<0.05) / weak (0.05<=p<0.10) increase Low/Mid/High, decrease, newly lit.
                 p >= 0.10 is transparent. Low/Mid/High = Jenks breaks on the capped relative Sen slope of significant increasing pixels.
  flare_removed  (QA, optional) pixels removed by the gas-flare heuristic in step 1
Method: colour each tile to an RGBA GeoTIFF (4th band flagged ALPHA) -> VRT mosaic -> gdal2tiles --xyz.
Output: WEB_DIR/tiles/<layer>/{z}/{x}/{y}.png and layers.json"""
import argparse, importlib, json, shutil
import numpy as np, rasterio
from scipy.ndimage import binary_dilation
import config as C, common as K

def flare_union(tile):
    m = None
    for y in C.YEARS:
        p = C.WORK_DIR / "flare" / str(y) / f"{tile}.tif"
        if p.exists():
            with rasterio.open(p) as s: a = s.read(1) > 0
            m = a if m is None else (m | a)
    return m

def trend_sample(tile):
    """Capped relative slope of significant (p<ALPHA_WEAK), increasing, not newly-lit pixels (for the Jenks breaks)."""
    p = K.trend_path(tile)
    if not p.exists(): return np.empty(0, "float32")
    with rasterio.open(p) as s: rel, pv, nl = s.read(8), s.read(4), s.read(9)
    m = np.isfinite(rel) & np.isfinite(pv) & (pv < C.ALPHA_WEAK) & (rel > 0) & ~(np.nan_to_num(nl) > 0.5)
    return rel[m].astype("float32")

def colour(job):
    layer, tile, year, breaks = job
    out = C.WORK_DIR / "rgba" / layer / f"{tile}.tif"
    if layer == "trend":
        p = K.trend_path(tile)
        if not p.exists(): return None
        with rasterio.open(p) as s: rgba = K.trend_class_rgba(s.read(8), s.read(4), s.read(9), breaks)
    elif layer == "flare_removed":
        m = flare_union(tile)
        if m is None: return None
        rgba = K.mask_rgba(binary_dilation(m, iterations=2), C.FLARE_LAYER_COLOR)       # dilated for visibility only
    else:
        p = K.clean_path(year, tile)
        if not p.exists(): return None
        with rasterio.open(p) as s: rgba = K.class_rgba(s.read(1), breaks)
    if rgba[..., 3].max() == 0: return None
    out.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(out, "w", **K.rgba_profile()) as d:
        d.transform = K.tile_transform(tile); d.write(np.moveaxis(rgba, -1, 0))
        d.colorinterp = [rasterio.enums.ColorInterp.red, rasterio.enums.ColorInterp.green, rasterio.enums.ColorInterp.blue, rasterio.enums.ColorInterp.alpha]
    return str(out)

def unpremultiply(path):
    """gdal2tiles averages R,G,B and A separately for the overview zooms, so partly transparent pixels get darkened by their
    transparent (black) neighbours. Dividing by alpha restores the true colour."""
    from PIL import Image
    im = Image.open(path)
    if im.mode != "RGBA": return 0
    a = np.array(im); al = a[..., 3].astype("float32"); part = (al > 0) & (al < 255)
    if not part.any(): return 0
    for k in range(3): a[..., k][part] = np.minimum(255, a[..., k][part].astype("float32") * 255.0 / al[part]).astype("uint8")
    Image.fromarray(a, "RGBA").save(path, optimize=True); return 1

def main():
    ap = K.common_args(argparse.ArgumentParser()); ap.add_argument("--zoom", default=C.WEB_ZOOM)
    ap.add_argument("--layers", help="comma list to (re)build only some layers, e.g. trend,flare_removed")
    args = ap.parse_args()
    S = json.loads((C.WEB_DIR / "summary.json").read_text()); br = S["jenks_breaks_nw"]
    idx = json.loads((C.WORK_DIR / "zones" / "index.json").read_text())["tiles"]; tiles = K.sel_tiles(args, idx)
    specs = [(f"class_{y}", y) for y in C.TILE_YEARS if y in S["years"]] + [("trend", None)]
    if (C.WORK_DIR / "flare").exists(): specs.append(("flare_removed", None))
    if args.layers: want = set(args.layers.split(",")); specs = [s for s in specs if s[0] in want]
    # ---- trend class breaks: Jenks on significant increasing pixels only ----
    tbreaks = None; meta_old = {}
    lp = C.WEB_DIR / "layers.json"
    if lp.exists(): meta_old = json.loads(lp.read_text())
    if any(l == "trend" for l, _ in specs):
        j3 = importlib.import_module("03_classify_aggregate").jenks3_hist
        vals = np.concatenate(K.run_pool(trend_sample, tiles, args.workers, "sample trend"))
        if len(vals) > 3_000_000: vals = np.random.default_rng(7).choice(vals, 3_000_000, replace=False)
        tbreaks = j3(vals.astype("float64")); print(f"\ntrend Jenks on {len(vals):,} significant increasing px: Low < {tbreaks[0]:.2f} <= Mid < {tbreaks[1]:.2f} <= High  (%/yr, capped at {C.REL_CAP_PCT:.0f})")
    else: tbreaks = meta_old.get("trend_breaks_pct")
    layers = {}
    for layer, year in specs:
        print(f"\n== {layer}")
        b = tbreaks if layer == "trend" else br
        rg = C.WORK_DIR / "rgba" / layer
        if rg.exists(): shutil.rmtree(rg)                                   # colour logic changed: never reuse old cached RGBA tiles
        files = [f for f in K.run_pool(colour, [(layer, t, year, b) for t in tiles], args.workers, "colour") if f]
        if not files: print("  nothing to tile"); continue
        lst = C.WORK_DIR / "rgba" / f"{layer}.txt"; lst.write_text("\n".join(sorted(files)))
        vrt = C.WORK_DIR / "rgba" / f"{layer}.vrt"; K.sh(["gdalbuildvrt", "-overwrite", "-input_file_list", str(lst), str(vrt)])
        tdir = C.WEB_DIR / "tiles" / layer
        if tdir.exists(): shutil.rmtree(tdir)
        res = "near" if layer == "flare_removed" else "average"
        K.sh(["gdal2tiles.py", "--xyz", "-z", args.zoom, "--processes", str(args.workers), "-r", res, "-w", "none", str(vrt), str(tdir)])
        if res == "average":
            pngs = [str(p) for p in tdir.rglob("*.png")]; n = sum(K.run_pool(unpremultiply, pngs, args.workers, "de-halo"))
            print(f"  restored colour on {n} partly-transparent overview tiles")
        layers[layer] = dict(url=f"/outputs/economic_boom/tiles/{layer}/{{z}}/{{x}}/{{y}}.png", min_zoom=int(args.zoom.split("-")[0]), max_native_zoom=int(args.zoom.split("-")[1]))
        print("  tiles ->", tdir)
    meta = dict(layers=layers, class_colors=C.CLASS_COLORS, class_names=C.CLASS_NAMES, jenks_breaks_nw=br,
                trend_classes=C.TREND_CLASSES, trend_breaks_pct=list(tbreaks) if tbreaks else None, rel_cap_pct=C.REL_CAP_PCT,
                trend_thresholds=dict(strong_p=C.ALPHA, weak_p=C.ALPHA_WEAK), flare_color=C.FLARE_LAYER_COLOR)
    if (args.tiles or args.layers) and meta_old.get("layers"): old = dict(meta_old["layers"]); old.update(layers); meta["layers"] = old
    lp.write_text(json.dumps(meta, indent=1)); print("wrote", lp)

if __name__ == "__main__":
    main()
