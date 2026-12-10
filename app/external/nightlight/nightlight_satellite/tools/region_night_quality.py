#!/usr/bin/env python3
"""Per-region, per-night DATA QUALITY table for the 20 monitored regions (20 km box, same boxes as the UI).

Why: before looking for light changes we must know, for every region and night, whether the raw DNB there can be trusted and
WHY not when it can't. For each (region, night) this reads the raw granules that cover the box and reports, as shares of the
observed pixels inside the box:

    day_share      sun not below -18 deg (solar zenith < 108)   -> daylight / twilight, DNB is not a night measurement
    moon_share     moon above the horizon AND illumination > 8%  -> moonlight raises the background (same rule as the filters)
    view_share     sensor zenith > 60 deg                        -> swath edge, pixels are stretched
    cloud_share    cloud mask says NOT clear (Integer mask not 2/3) among pixels the cloud mask covers
    cloud_cover    share of pixels that the cloud mask covers at all (cloud product missing = cause cannot be judged)
    flag_share     DNB quality flag non-zero
    usable_share   pixels that pass ALL of the above  (the pixels a trustworthy comparison can use)
and the night/box state:  OK | PARTIAL | MOON | DAY | CLOUDY | NO_DATA   (+ granule count, satellites, overpass UTC and IST)
and the raw radiance of the NIGHT pixels only: median, p99, max (so daylight cannot fake a spike).

Output (outputs/region_quality/):
    <date>.json                           one file per night (all regions)  -> lets the run be resumed
    region_night_quality.csv              the combined table (one row per region x night)
Usage:
    PYTHONPATH=service ../common_venv/bin/python tools/region_night_quality.py                  # all nights, 4 workers
    PYTHONPATH=service ../common_venv/bin/python tools/region_night_quality.py --dates 2026-11-16 --regions Paka,Korla-1   # test
    --force   recompute nights that already have a json
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
from datetime import datetime, timedelta
from multiprocessing import Pool
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "service"))
from jpss_live import raw_dnb  # noqa: E402

OUT = ROOT / "outputs" / "region_quality"
REGIONS = [("Yangbajain-1", 29.8941, 90.3768), ("Yangbajain-2", 29.9281, 90.3184), ("Yangbajain-3", 29.8671, 90.3703), ("Yebi-1", 28.8276, 92.1005),
           ("Yebi-2", 28.803, 92.133), ("Paka", 29.3325, 94.4261), ("Kyeo", 28.4222, 92.2334), ("Gaocheng", 29.7429, 100.2815), ("Diqing", 27.7858, 99.6583),
           ("Dompo", 29.2675, 90.5627), ("Pangya", 29.2326, 94.2241), ("Dabacheng", 43.5092, 88.3926), ("Korla-1", 41.6376, 86.3461), ("Korla-2", 41.6097, 86.3537),
           ("Jiuquan", 39.6488, 98.3135), ("Yuquan", 39.8648, 98.1801), ("Kangke", 29.3207, 94.3851), ("Huangyatan", 38.2758, 105.9409),
           ("Qingtongxia", 37.8791, 105.8568), ("Golmud South", 35.7467, 94.3481)]
HALF_KM = 20.0
SZA_NIGHT, VZA_MAX, MOON_ILLUM_MAX, MOON_ZEN_MIN = 108.0, 60.0, 8.0, 90.0     # same thresholds as preprocess/filters.py + config
MIN_PIXELS = 200                                                              # fewer observed pixels in the box -> too little to judge


def box(lat: float, lon: float):
    dl = HALF_KM / 111.32
    dn = dl / math.cos(math.radians(lat))
    return lat - dl, lon - dn, lat + dl, lon + dn          # south, west, north, east


def read_pixels(row: dict, s, w, n, e):
    """Per-pixel arrays inside the box for one granule (night/moon/view angles, quality flag, radiance in nW, cloud class)."""
    from netCDF4 import Dataset
    from scipy.spatial import cKDTree
    r0, r1 = row.get("_rows", (0, None))
    with raw_dnb._NC_LOCK, Dataset(row["geo_path"]) as g, Dataset(row["dnb_path"]) as d:
        G = g["geolocation_data"]
        lat = np.ma.filled(G["latitude"][r0:r1, :].astype(np.float32), np.nan)
        lon = np.ma.filled(G["longitude"][r0:r1, :].astype(np.float32), np.nan)
        inside = (lat >= s) & (lat <= n) & (lon >= w) & (lon <= e)
        if not inside.any():
            return None
        rr, cc = np.nonzero(inside)
        a0, a1, c0, c1 = rr.min(), rr.max() + 1, cc.min(), cc.max() + 1
        sl = (slice(r0 + a0, r0 + a1), slice(c0, c1))
        def geo(name):
            return np.ma.filled(G[name][sl].astype(np.float32), np.nan)
        sza, vza, lza, mil = geo("solar_zenith"), geo("sensor_zenith"), geo("lunar_zenith"), geo("moon_illumination_fraction")
        rad = np.ma.filled(d["observation_data/DNB_observations"][sl].astype(np.float64), np.nan) * 1e9
        try:
            qf = np.ma.filled(d["observation_data/DNB_quality_flags"][sl], 0).astype(np.int32)
        except Exception:
            qf = np.zeros(rad.shape, np.int32)
    ins = inside[a0:a1, c0:c1]
    la, lo = lat[a0:a1, c0:c1], lon[a0:a1, c0:c1]
    ok = ins & np.isfinite(rad)
    if not ok.any():
        return None
    out = {"lat": la[ok], "lon": lo[ok], "rad": rad[ok].astype(np.float32), "sza": sza[ok], "vza": vza[ok], "lza": lza[ok], "mil": mil[ok], "flag": qf[ok] != 0}
    # cloud mask lives on its own grid: look the class up at the DNB pixel positions (nearest, max 0.02 deg)
    cloud = np.full(out["rad"].shape, -1, np.int8)
    cp = row.get("cld_path")
    if cp and os.path.isfile(cp):
        try:
            with raw_dnb._NC_LOCK, Dataset(cp) as c:
                cl = np.ma.filled(c["geolocation_data/latitude"][:].astype(np.float32), np.nan)
                co = np.ma.filled(c["geolocation_data/longitude"][:].astype(np.float32), np.nan)
                m = (cl >= s - 0.05) & (cl <= n + 0.05) & (co >= w - 0.05) & (co <= e + 0.05)
                if m.any():
                    rr2, cc2 = np.nonzero(m)
                    sl2 = (slice(rr2.min(), rr2.max() + 1), slice(cc2.min(), cc2.max() + 1))
                    icm = np.ma.filled(c["geophysical_data/Integer_Cloud_Mask"][sl2], -1).astype(np.int8)
                    pl, po = cl[sl2], co[sl2]
                    okc = np.isfinite(pl) & np.isfinite(po) & (icm >= 0)
                    if okc.any():
                        dist, idx = cKDTree(np.c_[po[okc], pl[okc]]).query(np.c_[out["lon"], out["lat"]], distance_upper_bound=0.02)
                        hit = np.isfinite(dist)
                        cloud[hit] = icm[okc][idx[hit]]
        except Exception:
            pass
    out["cloud"] = cloud
    return out


def classify(cell: dict) -> str:
    if cell["pixels"] < MIN_PIXELS:
        return "NO_DATA"
    if cell["day_share"] > 0.5:
        return "DAY"
    if cell["moon_share"] > 0.5:
        return "MOON"
    if cell["cloud_cover"] >= 0.5 and cell["cloud_share"] > 0.5:
        return "CLOUDY"
    if cell["usable_share"] < 0.5:
        return "PARTIAL"
    return "OK"


def region_night(name, lat, lon, date) -> dict:
    s, w, n, e = box(lat, lon)
    rows = raw_dnb._granules(date, s, w, n, e)
    parts, sats, times = [], set(), []
    for r in rows:
        try:
            p = read_pixels(r, s, w, n, e)
        except Exception as ex:                                   # one unreadable granule must not stop the night
            print(f"  [warn] {name} {date} {r.get('key')}: {ex}", flush=True)
            continue
        if p is None:
            continue
        parts.append(p); sats.add(r["satellite"].upper())
        t = datetime.fromisoformat(r["t_start"].replace("Z", "+00:00"))
        times.append(t)
    cell = {"region": name, "lat": lat, "lon": lon, "date": date, "granules": len(parts), "satellites": "+".join(sorted(sats))}
    if not parts:
        cell.update({"pixels": 0, "state": "NO_DATA"}); return cell
    A = {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}
    N = A["rad"].size
    day = A["sza"] < SZA_NIGHT
    moon = (A["lza"] < MOON_ZEN_MIN) & (A["mil"] > MOON_ILLUM_MAX)
    view = np.abs(A["vza"]) > VZA_MAX
    has_cld = A["cloud"] >= 0
    cloudy = has_cld & ~np.isin(A["cloud"], (2, 3))
    flag = A["flag"]
    usable = ~day & ~moon & ~view & ~flag & ~cloudy
    night = ~day
    nr = A["rad"][night]
    t0 = min(times)
    cell.update({
        "pixels": int(N),
        "overpass_utc": " ".join(sorted({t.strftime("%H:%M") for t in times})),
        "first_utc": t0.strftime("%Y-%m-%d %H:%M"), "first_ist": (t0 + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d %H:%M"),
        "day_share": round(float(day.mean()), 3), "moon_share": round(float(moon.mean()), 3), "view_share": round(float(view.mean()), 3),
        "cloud_cover": round(float(has_cld.mean()), 3),
        "cloud_share": round(float(cloudy[has_cld].mean()), 3) if has_cld.any() else None,
        "flag_share": round(float(flag.mean()), 3), "usable_share": round(float(usable.mean()), 3),
        "moon_illum_pct": round(float(np.nanmean(A["mil"])), 1),
        "raw_median_nw": round(float(np.nanmedian(nr)), 3) if nr.size else None,
        "raw_p99_nw": round(float(np.nanpercentile(nr, 99)), 3) if nr.size else None,
        "raw_max_nw": round(float(np.nanmax(nr)), 2) if nr.size else None,
    })
    cell["state"] = classify(cell)
    return cell


def night_job(a):
    date, regions, force = a
    f = OUT / f"{date}.json"
    if f.is_file() and not force:
        return date, "cached"
    out = []
    for name, lat, lon in regions:
        out.append(region_night(name, lat, lon, date))
    f.write_text(json.dumps(out))
    return date, f"{len(out)} regions, states: " + ", ".join(f"{k}={sum(1 for c in out if c['state'] == k)}" for k in sorted({c['state'] for c in out}))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dates", default="", help="comma list; default = every night in data/manifest.csv")
    ap.add_argument("--regions", default="", help="comma list of region names (test runs); default = all 20")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    dates = [d for d in a.dates.split(",") if d] or sorted(raw_dnb._manifest().keys())
    regs = [r for r in REGIONS if not a.regions or r[0] in a.regions.split(",")]
    OUT.mkdir(parents=True, exist_ok=True)
    test = bool(a.regions)
    print(f"{len(dates)} nights x {len(regs)} regions", flush=True)
    jobs = [(d, regs, a.force or test) for d in dates]
    if test:                                                       # test runs never write the real per-night files
        for d, rs, _ in jobs:
            for name, lat, lon in rs:
                print(json.dumps(region_night(name, lat, lon, d)), flush=True)
        return
    with Pool(a.workers) as p:
        for d, msg in p.imap_unordered(night_job, jobs):
            print(d, msg, flush=True)
    rows = []
    for d in dates:
        f = OUT / f"{d}.json"
        if f.is_file():
            rows += json.loads(f.read_text())
    keys = ["date", "region", "lat", "lon", "state", "granules", "satellites", "first_utc", "first_ist", "overpass_utc", "pixels", "usable_share", "day_share", "moon_share",
            "moon_illum_pct", "view_share", "cloud_cover", "cloud_share", "flag_share", "raw_median_nw", "raw_p99_nw", "raw_max_nw"]
    with open(OUT / "region_night_quality.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, keys, extrasaction="ignore"); w.writeheader(); w.writerows(rows)
    print(f"wrote {OUT/'region_night_quality.csv'} ({len(rows)} rows)")


if __name__ == "__main__":
    main()
