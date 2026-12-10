"""Event location with a centroid fallback, plus S2 cell tokens.

TME's geocoder returns lat/lon only for cities/places; country and admin1 hits come back with null coordinates (only ~29% of
events have coordinates). For the map we resolve the best location of an event as:
    point   : a gazetteer city/place/chokepoint/sea/region with real coordinates
    admin1  : population-weighted centroid of the GeoNames cities in that admin1
    country : population-weighted centroid of the GeoNames cities in that country
    none    : no usable location (event goes to the unlocated list)
The level is stored (loc_level) so the UI can draw approximate positions differently.
The S2 tokens use the same pure-python module as the S2 grid (backend/s2grid_backend/s2.py), loaded by path.
"""
from __future__ import annotations

import importlib.util
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

import pandas as pd

from evg_paths import GEONAMES as GEO, S2_PATH  # noqa: E402  (EVG_GEONAMES_DIR, EVG_S2_PATH)
S2_LEVELS = (4, 6, 8, 10)
_FINE = {"city", "place", "chokepoint", "sea", "region"}      # carry real coordinates when present


@lru_cache(maxsize=1)
def _s2():
    spec = importlib.util.spec_from_file_location("evg_s2", S2_PATH)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def s2_tokens(lat: float, lon: float) -> dict[str, str]:
    m = _s2()
    return {f"s2_l{lv}": m.cell_of(lat, lon, lv).token for lv in S2_LEVELS}


@lru_cache(maxsize=1)
def _tables():
    admin1_names = {}
    for line in (GEO / "admin1CodesASCII.txt").read_text().splitlines():
        code, name, _ascii, _gid = line.split("\t")
        admin1_names[code] = name
    cities = pd.read_csv(GEO / "cities15000.txt", sep="\t", header=None, quoting=3, dtype=str, keep_default_na=False,
                         usecols=[4, 5, 8, 10, 14], names=["lat", "lon", "cc", "a1", "pop"])
    c_acc, a_acc = defaultdict(lambda: [0.0, 0.0, 0.0]), defaultdict(lambda: [0.0, 0.0, 0.0])
    for r in cities.itertuples():
        w = float(r.pop or 0) + 1.0
        lat, lon = float(r.lat), float(r.lon)
        for acc, key in ((c_acc, r.cc), (a_acc, (r.cc, admin1_names.get(f"{r.cc}.{r.a1}", "")))):
            a = acc[key]
            a[0] += lat * w; a[1] += lon * w; a[2] += w
    country = {k: (v[0] / v[2], v[1] / v[2]) for k, v in c_acc.items()}
    admin1 = {k: (v[0] / v[2], v[1] / v[2]) for k, v in a_acc.items() if k[1]}
    names = {}
    for l in (GEO / "countryInfo.txt").read_text().splitlines():
        if l and not l.startswith("#"):
            c = l.split("\t")
            names[c[0]] = c[4]
    return country, admin1, names


def country_name(iso: str | None) -> str | None:
    return _tables()[2].get(iso) if iso else None


def resolve_event_location(locations: list[dict] | None) -> dict:
    """locations: events.locations from TME [{name, country, admin1, level, lat, lon, count}] (most frequent first).
    Returns {lat, lon, loc_level, loc_name, country, admin1, resolved_by} (+ s2 tokens when coordinates exist)."""
    country_c, admin1_c, _ = _tables()
    locs = [l for l in (locations or []) if isinstance(l, dict)]
    # 1) best location with real coordinates
    pts = [l for l in locs if l.get("lat") is not None and l.get("lon") is not None]
    if pts:
        l = max(pts, key=lambda x: (x.get("count") or 0, x.get("level") in _FINE))
        out = dict(lat=float(l["lat"]), lon=float(l["lon"]), loc_level="point", loc_name=l.get("name"), country=l.get("country"),
                   admin1=l.get("admin1") or None, resolved_by="gazetteer")
    else:
        out = None
        for l in sorted(locs, key=lambda x: -(x.get("count") or 0)):
            cc, a1 = l.get("country"), l.get("admin1") or ""
            if cc and a1 and (cc, a1) in admin1_c:
                lat, lon = admin1_c[(cc, a1)]
                out = dict(lat=lat, lon=lon, loc_level="admin1", loc_name=l.get("name") or a1, country=cc, admin1=a1, resolved_by="admin1_centroid")
                break
            if cc and cc in country_c:
                lat, lon = country_c[cc]
                out = dict(lat=lat, lon=lon, loc_level="country", loc_name=l.get("name") or country_name(cc), country=cc, admin1=None,
                           resolved_by="country_centroid")
                break
        if out is None:
            return dict(lat=None, lon=None, loc_level="none", loc_name=None, country=None, admin1=None, resolved_by=None,
                        s2_l4=None, s2_l6=None, s2_l8=None, s2_l10=None)
    out.update(s2_tokens(out["lat"], out["lon"]))
    return out
