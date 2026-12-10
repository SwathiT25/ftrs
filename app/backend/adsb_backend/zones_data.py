"""Map zones (ADIZ, EEZ, later ASR): loading, listing, GeoJSON subsets and point-in-zone tests.

Zones live in geo/zones/*.geojson (built by geo/zones/build_adiz.py and the EEZ build). Every feature has properties
id, layer, name, country, iso (ISO-3), source, basis. Pure Python: no shapely at runtime.
"""
import hashlib
import json
import math
import os
import threading

try:
    from .mil_airspace import _in_ring
except ImportError:
    from mil_airspace import _in_ring

ZONES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "geo", "zones")
LAYER_FILES = {"ADIZ": "adiz.geojson", "EEZ": "eez.geojson", "ASR": "asr.geojson"}
LAYER_NOTES = {
    "ADIZ": "Air Defence Identification Zones from national AIPs/regulations; shapes marked 'derived' have no published coordinates.",
    "EEZ": "Marine Regions World EEZ (Flanders Marine Institute), CC BY 4.0. Indicative only, no legal value.",
    "ASR": "Air safety (ATS) route centrelines from official AIPs (India, Türkiye, Thailand) and FAA data (United States). Display only for now.",
}


# The EEZ file carries ~200k degenerate rings (zero-area slivers and island holes collapsed by coordinate rounding):
# 220k rings / 950k vertices / 14.5 MB, of which 16.6k rings / 136k vertices / 2.2 MB are visible. Holes under this
# area are dropped at load, for drawing and for membership alike (a point over a <1 km2 island counts as inside).
MIN_HOLE_KM2 = 1.0


def _polys(geom):
    t, c = geom.get("type"), geom.get("coordinates") or []
    return [c] if t == "Polygon" else (c if t == "MultiPolygon" else [])


def _dedupe(ring):
    out = [ring[0]] if ring else []
    for p in ring[1:]:
        if p != out[-1]:
            out.append(p)
    return out


def _area_km2(ring):
    """Approximate planar area (shoelace on a local equirectangular projection); only compared with small thresholds."""
    kx = 111.32 * math.cos(math.radians(sum(p[1] for p in ring) / len(ring)))
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:]))) / 2 * kx * 110.57


def _clean_geometry(geom):
    """Line layers pass through. Polygons lose duplicate vertices, degenerate outer rings and holes under MIN_HOLE_KM2."""
    if geom.get("type") not in ("Polygon", "MultiPolygon"):
        return geom
    polys = []
    for poly in _polys(geom):
        rings = []
        for i, ring in enumerate(poly):
            ring = _dedupe(ring)
            if len(ring) < 4 or _area_km2(ring) <= (0.0 if i == 0 else MIN_HOLE_KM2):
                if i == 0:
                    break                       # no outer ring -> drop the polygon with its holes
                continue
            rings.append(ring)
        if rings:
            polys.append(rings)
    return {"type": "MultiPolygon", "coordinates": polys}


class ZoneIndex:
    def __init__(self, directory=ZONES_DIR, files=None):
        self.features, self._shapes = {}, {}
        self._bodies, self._bodies_lock = {}, threading.Lock()
        for layer, fname in (files or LAYER_FILES).items():
            path = os.path.join(directory, fname)
            if not os.path.exists(path):
                continue
            with open(path, encoding="utf-8") as fh:
                for ft in json.load(fh).get("features", []):
                    zid = (ft.get("properties") or {}).get("id")
                    if not zid or not ft.get("geometry"):
                        continue
                    ft["geometry"] = _clean_geometry(ft["geometry"])
                    if ft["geometry"].get("type") == "MultiPolygon" and not ft["geometry"]["coordinates"]:
                        continue
                    self.features[zid] = ft
                    shapes = []
                    for poly in _polys(ft["geometry"]):
                        rings = [[(float(p[0]), float(p[1])) for p in ring] for ring in poly if len(ring) >= 3]
                        if not rings:
                            continue
                        xs = [p[0] for p in rings[0]]
                        ys = [p[1] for p in rings[0]]
                        shapes.append((min(ys), max(ys), min(xs), max(xs), rings))
                    self._shapes[zid] = shapes

    # ── catalogue ────────────────────────────────────────────────────────────────────────────
    def layers_meta(self):
        out = []
        for layer in ("ADIZ", "EEZ", "ASR"):
            zones = [f["properties"] for f in self.features.values() if f["properties"].get("layer") == layer]
            countries = {}
            for p in zones:
                c = countries.setdefault(p.get("iso") or "?", {"iso": p.get("iso") or "?", "country": p.get("country") or "?", "zones": 0})
                c["zones"] += 1
            out.append({"layer": layer, "available": bool(zones), "zone_count": len(zones), "note": LAYER_NOTES[layer],
                        "countries": sorted(countries.values(), key=lambda c: c["country"])})
        return out

    def list_zones(self, layer=None, iso=None):
        res = []
        for f in self.features.values():
            p = f["properties"]
            if layer and p.get("layer") != layer:
                continue
            if iso and p.get("iso") not in iso:
                continue
            res.append({k: p.get(k) for k in ("id", "layer", "name", "country", "iso", "type", "derived")})
        return sorted(res, key=lambda z: (z["country"] or "", z["name"] or ""))

    def zone_meta(self, zid):
        f = self.features.get(zid)
        return dict(f["properties"]) if f else None

    def geojson(self, layer, iso=None):
        iso = set(iso or [])
        feats = [f for f in self.features.values()
                 if f["properties"].get("layer") == layer and (not iso or f["properties"].get("iso") in iso)]
        return {"type": "FeatureCollection", "features": feats}

    def geojson_body(self, layer, iso=None):
        """(serialised bytes, ETag) for geojson(); cached, the data is static for the process lifetime."""
        key = (layer, tuple(sorted(set(iso or []))))
        hit = self._bodies.get(key)
        if hit is None:
            body = json.dumps(self.geojson(layer, key[1]), separators=(",", ":")).encode()
            hit = (body, '"' + hashlib.md5(body).hexdigest() + '"')
            with self._bodies_lock:
                if len(self._bodies) >= 1024:      # one entry per country request in practice; bound odd combinations
                    self._bodies.clear()
                self._bodies[key] = hit
        return hit

    # ── membership ───────────────────────────────────────────────────────────────────────────
    def containing(self, lat, lon, ids):
        """Zone ids from `ids` that contain the point."""
        hit = []
        for zid in ids:
            for mn_la, mx_la, mn_lo, mx_lo, rings in self._shapes.get(zid, ()):
                if mn_la <= lat <= mx_la and mn_lo <= lon <= mx_lo:
                    if _in_ring(lon, lat, rings[0]) and not any(_in_ring(lon, lat, h) for h in rings[1:]):
                        hit.append(zid)
                        break
        return hit


_index = None
_lock = threading.Lock()


def get_index():
    global _index
    if _index is None:
        with _lock:
            if _index is None:
                _index = ZoneIndex()
    return _index
