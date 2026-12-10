"""Geographic airspace of a lat/lon for the military boundary rules (MIL-001/002/003).

airspace_of(lat, lon) -> canonical country name, or None over international waters / invalid input.

Order of evidence:
  1. India's official outline (india_geo), so India is decided exactly as everywhere else.
  2. Land polygons of geo/world_countries.geojson.
  3. Territorial sea: within TERRITORIAL_SEA_KM (12 nautical miles) of one country's land polygon.

Pure Python, no shapely; loaded lazily on first use (no import-time I/O).
"""
import json
import math
import os
from functools import lru_cache

try:
    from .india_geo import is_inside_india
except ImportError:
    from india_geo import is_inside_india

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "geo", "world_countries.geojson")

TERRITORIAL_SEA_KM = 12 * 1.852  # 12 nautical miles

# geojson 'n' property -> canonical name used by the rules
_ALIASES = {
    "people's republic of china": "China",
    "united states of america": "United States",
    "czech republic": "Czechia",
    "ivory coast": "Cote d'Ivoire",
    "the bahamas": "Bahamas",
    "the gambia": "Gambia",
    "republic of the congo": "Congo",
    "democratic republic of the congo": "DR Congo",
    "east timor": "Timor-Leste",
}

_parts = None  # [(min_lat, max_lat, min_lon, max_lon, country, rings)]; ring = [(lon, lat), ...]


def _canon(name: str) -> str:
    return _ALIASES.get(name.strip().lower(), name.strip())


def _load():
    global _parts
    if _parts is not None:
        return
    with open(_PATH, encoding="utf-8") as fh:
        data = json.load(fh)
    parts = []
    for feat in data.get("features", []):
        name = _canon((feat.get("properties") or {}).get("n") or "")
        geom = feat.get("geometry") or {}
        polys = geom.get("coordinates") or []
        if geom.get("type") == "Polygon":
            polys = [polys]
        elif geom.get("type") != "MultiPolygon":
            continue
        for poly in polys:
            rings = [[(float(p[0]), float(p[1])) for p in ring] for ring in poly if len(ring) >= 3]
            if not rings or not name:
                continue
            lons = [p[0] for p in rings[0]]
            lats = [p[1] for p in rings[0]]
            parts.append((min(lats), max(lats), min(lons), max(lons), name, rings))
    if not parts:
        raise RuntimeError(f"no country polygons in {_PATH}")
    _parts = parts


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


def _seg_dist_km(lat, lon, a, b):
    """Distance from the point to segment a-b ((lon, lat) pairs), local equirectangular projection."""
    k_lat = 111.195
    k_lon = 111.195 * math.cos(math.radians(lat))
    px, py = 0.0, 0.0
    ax, ay = (a[0] - lon) * k_lon, (a[1] - lat) * k_lat
    bx, by = (b[0] - lon) * k_lon, (b[1] - lat) * k_lat
    dx, dy = bx - ax, by - ay
    seg2 = dx * dx + dy * dy
    t = 0.0 if seg2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg2))
    cx, cy = ax + t * dx, ay + t * dy
    return math.hypot(cx - px, cy - py)


def _ring_dist_km(lat, lon, ring):
    best = float("inf")
    for i in range(len(ring) - 1):
        d = _seg_dist_km(lat, lon, ring[i], ring[i + 1])
        if d < best:
            best = d
    return best


@lru_cache(maxsize=131072)
def _airspace_rounded(lat, lon):
    if is_inside_india(lat, lon):
        return "India"
    _load()
    for mn_la, mx_la, mn_lo, mx_lo, name, rings in _parts:
        if mn_la <= lat <= mx_la and mn_lo <= lon <= mx_lo:
            if _in_ring(lon, lat, rings[0]) and not any(_in_ring(lon, lat, h) for h in rings[1:]):
                return name
    # Territorial sea: nearest land polygon within 12 nm (bbox widened by ~0.25 deg first).
    pad = TERRITORIAL_SEA_KM / 111.0 + 0.05
    best, best_name = TERRITORIAL_SEA_KM, None
    for mn_la, mx_la, mn_lo, mx_lo, name, rings in _parts:
        if mn_la - pad <= lat <= mx_la + pad and mn_lo - pad / max(0.2, math.cos(math.radians(lat))) <= lon <= mx_lo + pad / max(0.2, math.cos(math.radians(lat))):
            d = _ring_dist_km(lat, lon, rings[0])
            if d <= best:
                best, best_name = d, name
    return best_name


def airspace_of(lat, lon):
    """Country whose land or 12 nm territorial sea contains the point; None if international/invalid."""
    try:
        la, lo = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if la != la or lo != lo or not (-90 <= la <= 90 and -180 <= lo <= 180):
        return None
    return _airspace_rounded(round(la, 4), round(lo, 4))


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))
