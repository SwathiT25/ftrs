"""Point-in-India test against India's official outline (all states and UTs, incl. Ladakh and
Arunachal Pradesh), from geo/india_official_states.json -- the same shapes the platform's maps use.

Replaces the 8-35.5N / 68.5-97.5E rectangle the rule exclusions used for "position over India",
which also covered most of Pakistan, Nepal, Bhutan, Bangladesh, western Myanmar, Tibet and the sea
approaches. Pure Python; loaded lazily on first use (no import-time I/O).
"""
import json
import os
from functools import lru_cache

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "geo", "india_official_states.json")
_polys = None   # [(min_lat, max_lat, min_lon, max_lon, [ring, ...]), ...]; ring = [(lon, lat), ...]
_bbox = None


def _load():
    global _polys, _bbox
    if _polys is not None:
        return
    with open(_PATH, encoding="utf-8") as fh:
        data = json.load(fh)
    polys = []
    for feat in data.get("features", []):
        geom = feat.get("geometry") or {}
        parts = geom.get("coordinates") or []
        if geom.get("type") == "Polygon":
            parts = [parts]
        elif geom.get("type") != "MultiPolygon":
            continue
        for poly in parts:
            rings = [[(float(p[0]), float(p[1])) for p in ring] for ring in poly if len(ring) >= 3]
            if not rings:
                continue
            lons = [p[0] for p in rings[0]]
            lats = [p[1] for p in rings[0]]
            polys.append((min(lats), max(lats), min(lons), max(lons), rings))
    if not polys:
        raise RuntimeError(f"no India polygons in {_PATH}")
    _polys = polys
    _bbox = (min(p[0] for p in polys), max(p[1] for p in polys), min(p[2] for p in polys), max(p[3] for p in polys))


def _in_ring(lon, lat, ring):
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


@lru_cache(maxsize=65536)
def _inside_rounded(lat, lon):
    _load()
    if not (_bbox[0] <= lat <= _bbox[1] and _bbox[2] <= lon <= _bbox[3]):
        return False
    for mn_la, mx_la, mn_lo, mx_lo, rings in _polys:
        if mn_la <= lat <= mx_la and mn_lo <= lon <= mx_lo:
            if _in_ring(lon, lat, rings[0]) and not any(_in_ring(lon, lat, h) for h in rings[1:]):
                return True
    return False


def is_inside_india(lat, lon):
    """True if (lat, lon) lies inside India's official outline; False for missing/invalid input."""
    try:
        la, lo = float(lat), float(lon)
    except (TypeError, ValueError):
        return False
    if la != la or lo != lo:  # NaN
        return False
    # ~110 m rounding keeps the cache effective for repeated track points.
    return _inside_rounded(round(la, 3), round(lo, 3))
