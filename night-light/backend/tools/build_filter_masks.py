"""Rebuild the pixels that preprocessing REJECTED, per night, as two map overlays.

Mirrors viirs_india.preprocess.filters.apply_all_filters stage by stage:
  cloud   = passed fill/solar/lunar/view-angle but failed the cloud filter  -> light-blue mask
  quality = every other rejection (fill/invalid, solar, lunar, view angle, fire) -> red mask
A cell is drawn only if NO accepted observation fell in it that night (NOAA-20 + NOAA-21).
Output: outputs/pngs_masks/{cloud,quality}/YYYY-MM-DD.png (Web-Mercator RGBA, same bounds as the DNB PNGs)
        outputs/pngs_masks/stats_YYYY-MM-DD.json
        outputs/pngs_masks/obs_YYYY-MM-DD.npz  (bit-packed map of cells with >=1 accepted observation; used by the polygon timeline)
Usage: python tools/build_filter_masks.py [--obs-only] [YYYY-MM-DD ...]
"""
import json, sys, time
from pathlib import Path
import numpy as np
import pandas as pd
import yaml
from scipy.ndimage import binary_dilation

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "service"))
from viirs_india.io.read_viirs import read_dnb_swath
from jpss_live.adaptive import adaptive_imap

S, W, N, E = -15.0, 25.0, 75.0, 180.0
RES = 0.025
NR, NC = int(round((N - S) / RES)), int(round((E - W) / RES))   # 3600 x 6200
OUT = ROOT / "outputs/pngs_masks"
OBS_ONLY = "--obs-only" in sys.argv
CFG = yaml.safe_load(open(ROOT / "service/config/config.yaml"))


def staged_masks(sw, config):
    """Same logic/order as apply_all_filters, but returns the stage masks."""
    p = config.get("preprocessing", {})
    sza_min = float(p.get("solar_zenith_min_deg", 108.0)); vza_max = float(p.get("view_zenith_max_deg", 60.0))
    lun = p.get("lunar", {}); lza_min = float(lun.get("lunar_zenith_min_deg", 90.0)); illum_max = float(lun.get("lunar_illum_max", 0.08))
    cl = p.get("cloud", {}); mode = cl.get("mode", "standard"); buf = int(cl.get("buffer_pixels", 1))
    eph = p.get("ephemeral", {}); excl_fire = bool(eph.get("exclude_fire", True))
    d = config.get("domain", {})
    lat, lon = sw["latitude"], sw["longitude"]
    in_dom = (lat >= d.get("lat_min", S)) & (lat <= d.get("lat_max", N)) & (lon >= d.get("lon_min", W)) & (lon <= d.get("lon_max", E))
    night_ok = in_dom & sw["mask_in_range"] & (~sw["mask_fill"])
    night_ok &= sw["solar_zenith"] >= sza_min
    night_ok &= np.abs(sw["sensor_zenith"]) <= vza_max
    thr = illum_max * 100.0 if illum_max <= 1.0 else illum_max
    lunar_ok = (sw["lunar_zenith"] >= lza_min) | (sw["moon_illumination"] <= thr)
    cur = night_ok & lunar_ok
    cloud_rej = np.zeros_like(cur)
    cld = sw["cloud_mask"]
    if cld is not None:
        clear = (cld == 3) if mode == "strict" else ((cld == 2) | (cld == 3))
        clean = ~binary_dilation(~clear, iterations=buf) if buf > 0 else clear
        # Evaluate clouds on valid night pixels regardless of moonlight so the Cloud Confidence Mask overlay still renders on moonlit nights.
        cloud_rej = night_ok & ~clean
        cur &= clean
    fire = sw.get("fire_detections", [])
    if excl_fire and len(fire) > 0 and cur.any():
        from scipy.spatial import cKDTree
        tree = cKDTree(np.array([[f["lat"], f["lon"]] for f in fire]))
        yy, xx = np.where(cur)
        dist, _ = tree.query(np.column_stack((lat[yy, xx], lon[yy, xx])), k=1, distance_upper_bound=0.01)
        hit = dist <= 0.01
        cur[yy[hit], xx[hit]] = False
    return in_dom, cur, cloud_rej, in_dom & ~cur & ~cloud_rej


def _cells(lat, lon, mask):
    r = ((N - lat[mask]) / RES).astype(np.int64); c = ((lon[mask] - W) / RES).astype(np.int64)
    ok = (r >= 0) & (r < NR) & (c >= 0) & (c < NC)
    return np.unique(r[ok] * NC + c[ok], return_counts=True)


def granule_job(row):
    try:
        sw = read_dnb_swath(row["dnb_path"], row["geo_path"], row["cld_path"], row["fire_path"], CFG)
        in_dom, acc, cloud, qual = staged_masks(sw, CFG)
        lat, lon = sw["latitude"], sw["longitude"]
        return {"acc": _cells(lat, lon, acc), "cloud": _cells(lat, lon, cloud), "qual": _cells(lat, lon, qual),
                "n": {"domain": int(in_dom.sum()), "accepted": int(acc.sum()), "cloud": int(cloud.sum()), "quality": int(qual.sum())}}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"[:160]}


def render(layer, rgb, alpha, path):
    from PIL import Image
    from jpss_live.dnb_render import warp_to_mercator
    rgba = np.zeros(layer.shape + (4,), np.uint8)
    rgba[layer, 0], rgba[layer, 1], rgba[layer, 2], rgba[layer, 3] = rgb[0], rgb[1], rgb[2], alpha
    merc = warp_to_mercator(rgba)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(merc, "RGBA").quantize(colors=16, method=Image.FASTOCTREE, dither=Image.NONE).save(path.with_suffix(".tmp.png"), "PNG", optimize=True)
    path.with_suffix(".tmp.png").replace(path)


def build_date(date, manifest):
    rows = manifest[(manifest.date == date) & manifest.overlaps_india & manifest.is_night]
    jobs = [{k: (r[k] if isinstance(r[k], str) else None) for k in ("dnb_path", "geo_path", "cld_path", "fire_path")} for _, r in rows.iterrows()]
    acc, cl, ql = (np.zeros(NR * NC, np.int32) for _ in range(3))
    tot = {"domain": 0, "accepted": 0, "cloud": 0, "quality": 0}; failed = 0; t = time.time()
    for res in adaptive_imap(granule_job, jobs, max_workers=4, log=print):
        if "error" in res:
            failed += 1; continue
        for key, arr in (("acc", acc), ("cloud", cl), ("qual", ql)):
            idx, cnt = res[key]; arr[idx] += cnt.astype(np.int32)
        for k in tot: tot[k] += res["n"][k]
    acc, cl, ql = (a.reshape(NR, NC) for a in (acc, cl, ql))
    np.savez_compressed(OUT / f"obs_{date}.npz", observed=np.packbits(acc > 0), shape=np.array(acc.shape), res=RES, west=W, north=N)
    if OBS_ONLY:
        print(f"{date}: observed-coverage saved ({int((acc > 0).sum()):,} cells, {failed} failed)", flush=True); return
    cloud_layer = (cl > 0) & (acc == 0); qual_layer = (ql > 0) & (acc == 0)
    render(cloud_layer, (125, 211, 252), 165, OUT / "cloud" / f"{date}.png")
    render(qual_layer, (239, 68, 68), 165, OUT / "quality" / f"{date}.png")
    stats = {"date": date, "granules": len(jobs), "failed": failed, "pixels": tot, "cells_cloud_only_mask": int(cloud_layer.sum()),
             "cells_quality_mask": int(qual_layer.sum()), "cells_with_accepted": int((acc > 0).sum()), "cell_deg": RES}
    (OUT / f"stats_{date}.json").write_text(json.dumps(stats, indent=1))
    print(f"{date}: {len(jobs)} granules ({failed} failed) cloud={tot['cloud']:,} quality={tot['quality']:,} accepted={tot['accepted']:,} in {time.time()-t:.0f}s", flush=True)


if __name__ == "__main__":
    manifest = pd.read_csv(ROOT / "data/manifest.csv")
    dates = [a for a in sys.argv[1:] if not a.startswith("--")] or sorted(manifest[manifest.overlaps_india & manifest.is_night].date.unique())
    for d in dates:
        build_date(d, manifest)
