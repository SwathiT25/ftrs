#!/usr/bin/env python3
"""Step 2: per-pixel Mann-Kendall + Sen's slope over 2019-2025 (vectorised numpy, tile by tile).

Series per pixel: radiance where lit; 0 where a valid observation exists but the pixel is below 0.5 nW (dark that year);
missing where no trustworthy observation. Needs >= MIN_VALID_YEARS values. Only pixels lit in at least one year are computed.
Output per tile: trend/<tile>.tif  (Cloud-Optimized GeoTIFF, 7 bands)
  1 sen_slope nW/cm2/sr per year | 2 sen_rel_pct (% of the 2019-2025 mean per year) | 3 mk_z | 4 mk_p (two-sided)
  5 mean_rad | 6 n_valid | 7 sen_rel_sig (band 2 where p < ALPHA, else NaN)
  8 sen_rel_cap  (band 2 clipped to +-REL_CAP_PCT %/yr, used for classification)
  9 newly_lit    (1 = valid-but-dark in first year AND lit in last year, 0 otherwise)  -> shown as its own class, not as "boom"
The p-value band (4) is always kept: strong = p<0.05, weak = 0.05<=p<0.10 are decided later (05_web_tiles.py).
Then trend_mosaic.vrt mosaics the OUTPUTS (not the raw inputs).
"""
import argparse, json, warnings
from pathlib import Path
import numpy as np, rasterio
from scipy.special import erfc
import config as C, common as K

def mk_sen(X, years):
    """X: (n_years, N) float with NaN for missing. Returns sen, z, p, n_valid, mean."""
    n_y, N = X.shape; nv = np.isfinite(X).sum(0).astype("float64")
    S = np.zeros(N); slopes = []
    for i in range(n_y - 1):
        for j in range(i + 1, n_y):
            d = X[j] - X[i]; s = np.sign(d); S += np.where(np.isnan(s), 0, s)
            slopes.append(d / (years[j] - years[i]))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        sen = np.nanmedian(np.stack(slopes), axis=0); mean = np.nanmean(X, axis=0)
    # tie correction: sum over groups of t(t-1)(2t+5)
    s_sorted = np.sort(X, axis=0); run = np.ones(N); tie = np.zeros(N)
    for k in range(1, n_y + 1):
        same = (s_sorted[k] == s_sorted[k - 1]) if k < n_y else np.zeros(N, bool)
        ended = ~same
        tie += np.where(ended & (run > 1), run * (run - 1) * (2 * run + 5), 0)
        run = np.where(same, run + 1, 1)
    var = (nv * (nv - 1) * (2 * nv + 5) - tie) / 18.0
    with np.errstate(invalid="ignore", divide="ignore"):
        z = np.where(var > 0, (S - np.sign(S)) / np.sqrt(var), 0.0)
    p = erfc(np.abs(z) / np.sqrt(2))
    return sen, z, p, nv, mean

BAND_NAMES = ["sen_slope", "sen_rel_pct", "mk_z", "mk_p", "mean_rad", "n_valid", "sen_rel_sig", "sen_rel_cap", "newly_lit"]
N_BANDS = len(BAND_NAMES)

def newly_lit_band(tile):
    """1 where the pixel had a valid but dark observation in the first year and is lit in the last year."""
    y0, y1 = C.YEARS[0], C.YEARS[-1]; z = np.zeros((C.TILE_PX, C.TILE_PX), "float32")
    if not (K.clean_path(y0, tile).exists() and K.clean_path(y1, tile).exists()): return z
    with rasterio.open(K.clean_path(y0, tile)) as s: r0, v0 = s.read(1), s.read(2)
    with rasterio.open(K.clean_path(y1, tile)) as s: r1 = s.read(1)
    return ((~np.isfinite(r0)) & (v0 > 0) & np.isfinite(r1)).astype("float32")

def write_cog(tile, bands):
    out = K.trend_path(tile)
    tmp = C.WORK_DIR / "trend" / "tmp" / f"{tile}.tif"; tmp.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(tmp, "w", **K.tile_profile(len(bands), "float32", nodata=np.nan)) as d:
        d.transform = K.tile_transform(tile); d.write(bands)
        for i, n in enumerate(BAND_NAMES[:len(bands)], 1): d.set_band_description(i, n)
    K.sh(["gdal_translate", "-q", "-of", "COG", "-co", "COMPRESS=DEFLATE", "-co", "PREDICTOR=YES", "-co", "BLOCKSIZE=512", str(tmp), str(out) + ".new"])
    tmp.unlink(); Path(str(out) + ".new").replace(out)

def n_bands(path):
    try:
        with rasterio.open(path) as s: return s.count
    except Exception: return 0

def upgrade(tile):
    """Existing 7-band trend tile -> 9 bands. Mann-Kendall / Sen results are NOT recomputed, only bands 8 and 9 are added."""
    try:
        with rasterio.open(K.trend_path(tile)) as s: old = s.read()
        bands = np.full((N_BANDS, C.TILE_PX, C.TILE_PX), np.nan, "float32"); bands[:7] = old[:7]
        bands[7] = np.clip(old[1], -C.REL_CAP_PCT, C.REL_CAP_PCT); bands[8] = newly_lit_band(tile)
        write_cog(tile, bands); return tile, f"upgraded, newly lit {int(bands[8].sum())} px"
    except Exception as e:
        return tile, "error: " + str(e)[:300]

def process(tile):
    years = C.YEARS
    try:
        have = [y for y in years if K.clean_path(y, tile).exists()]
        if len(have) < C.MIN_VALID_YEARS: return tile, "too_few_years"
        st = np.full((len(years), C.TILE_PX, C.TILE_PX), np.nan, "float32")
        for i, y in enumerate(years):
            if y not in have: continue
            with rasterio.open(K.clean_path(y, tile)) as s:
                rad, val = s.read(1), s.read(2)
            st[i] = np.where(np.isfinite(rad), rad, np.where(val > 0, 0.0, np.nan))
        ever = np.nan_to_num(np.nanmax(st, axis=0) if np.isfinite(st).any() else 0, nan=0) >= C.MIN_RADIANCE
        bands = np.full((N_BANDS, C.TILE_PX, C.TILE_PX), np.nan, "float32")
        rr, cc = np.nonzero(ever); yrs = np.array(years, float)
        for a in range(0, len(rr), 400_000):
            r, c = rr[a:a + 400_000], cc[a:a + 400_000]; X = st[:, r, c].astype("float64")
            sen, z, p, nv, mean = mk_sen(X, yrs)
            ok = nv >= C.MIN_VALID_YEARS
            rel = np.where(ok & (mean >= C.MIN_MEAN_FOR_REL), 100 * sen / np.where(mean > 0, mean, 1), np.nan)
            for b, arr in enumerate([sen, rel, z, p, mean, nv], 0):
                bands[b][r, c] = np.where(ok, arr, np.nan) if b != 5 else nv
            bands[6][r, c] = np.where(p < C.ALPHA, rel, np.nan)
            bands[7][r, c] = np.clip(rel, -C.REL_CAP_PCT, C.REL_CAP_PCT)          # NaN stays NaN
        bands[8] = newly_lit_band(tile)
        write_cog(tile, bands)
        return tile, f"ok {int(ever.sum())} lit px"
    except Exception as e:
        return tile, "error: " + str(e)[:300]

def main():
    ap = K.common_args(argparse.ArgumentParser()); args = ap.parse_args()
    idx = json.loads((C.WORK_DIR / "zones" / "index.json").read_text())["tiles"]
    tiles = K.sel_tiles(args, idx)
    (C.WORK_DIR / "trend").mkdir(parents=True, exist_ok=True)
    todo = [t for t in tiles if not K.trend_path(t).exists()]
    old7 = [t for t in tiles if K.trend_path(t).exists() and n_bands(K.trend_path(t)) < N_BANDS]
    print(f"trend for {len(todo)} tiles ({len(tiles) - len(todo) - len(old7)} already done, {len(old7)} to upgrade 7 -> {N_BANDS} bands)")
    res = K.run_pool(process, todo, args.workers, "trend") + K.run_pool(upgrade, old7, args.workers, "upgrade")
    for t, m in sorted(res):
        if m.startswith("error"): print("  ", t, m)
    files = sorted(str(K.trend_path(t)) for t in idx if K.trend_path(t).exists())
    lst = C.WORK_DIR / "trend" / "trend_tiles.txt"; lst.write_text("\n".join(files))
    K.sh(["gdalbuildvrt", "-overwrite", "-input_file_list", str(lst), str(C.WORK_DIR / "trend" / "trend_mosaic.vrt")])
    print("mosaic ->", C.WORK_DIR / "trend" / "trend_mosaic.vrt")

if __name__ == "__main__":
    main()
