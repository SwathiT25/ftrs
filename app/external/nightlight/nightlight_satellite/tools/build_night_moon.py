#!/usr/bin/env python3
"""Per-night moon geometry for the monitored regions -> outputs/change/night_moon.json

For every processed night: moon illumination (%) and the lowest lunar zenith angle (deg; < 90 = moon above the horizon at the overpass),
read from the granule geolocation of one reference region (all 20 regions lie within a few degrees of each other).
region_change_alerts.py uses it to flag fully moonlit nights.   Only missing nights are computed unless --force.

    PYTHONPATH=service ../common_venv/bin/python tools/build_night_moon.py
"""
import argparse, glob, json, os, re, sys
import numpy as np
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "service")); sys.path.insert(0, os.path.join(ROOT, "tools"))
from jpss_live import raw_dnb  # noqa: E402
import region_night_quality as rq  # noqa: E402

OUT = os.path.join(ROOT, "outputs/change/night_moon.json")


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--force", action="store_true"); a = ap.parse_args()
    dates = sorted({re.search(r"_(\d{4})(\d{2})(\d{2})_", os.path.basename(t)).expand(r"\1-\2-\3") for t in glob.glob(ROOT + "/outputs/nightly/*/*/vnl_noaa2[01]_*_radiance.tif")})
    have = json.load(open(OUT)) if os.path.isfile(OUT) else {}
    box = rq.box(rq.REGIONS[0][1], rq.REGIONS[0][2])
    for d in dates:
        if d in have and not a.force:
            continue
        mil, lza = [], []
        for r in raw_dnb._granules(d, *box):
            p = rq.read_pixels(r, *box)
            if p is not None:
                mil.append(np.nanmedian(p["mil"])); lza.append(np.nanmedian(p["lza"]))
        have[d] = {"moon_illum": round(float(np.nanmax(mil)), 1) if mil else None, "lunar_zenith_min": round(float(np.nanmin(lza)), 1) if lza else None, "passes": len(mil)}
        print(d, have[d], flush=True)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(dict(sorted(have.items())), open(OUT, "w"), indent=1)
    print("wrote", OUT, len(have), "nights")


if __name__ == "__main__":
    main()
