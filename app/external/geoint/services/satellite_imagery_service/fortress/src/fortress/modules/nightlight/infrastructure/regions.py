"""Night-light regions: the areas night light is measured over. They belong to night light alone (nothing is shared with the satellite-imagery places): the 20 monitored regions the
JPSS project watches (a fixed 20 km radius box around a centre point) and any area a person draws. Each can be watched (judged every night, alerts) or just opened."""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from typing import Any, Optional

from geoint.sdk import host

RADIUS_KM = 20.0
POINT_RADIUS_KM = 0.25
MAX_DRAWN_VERTICES = 500
MAX_SPAN_DEG = 12.0              # a drawn area wider or taller than this is a country, not a region: refused with a sentence
NAME_MAX = 80
SHAPES = ("box", "circle", "point")

PRESETS: list[tuple[str, float, float]] = [
    ("Yangbajain-1", 29.8941, 90.3768), ("Yangbajain-2", 29.9281, 90.3184), ("Yangbajain-3", 29.8671, 90.3703), ("Yebi-1", 28.8276, 92.1005), ("Yebi-2", 28.803, 92.133),
    ("Paka", 29.3325, 94.4261), ("Kyeo", 28.4222, 92.2334), ("Gaocheng", 29.7429, 100.2815), ("Diqing", 27.7858, 99.6583), ("Dompo", 29.2675, 90.5627),
    ("Pangya", 29.2326, 94.2241), ("Dabacheng", 43.5092, 88.3926), ("Korla-1", 41.6376, 86.3461), ("Korla-2", 41.6097, 86.3537), ("Jiuquan", 39.6488, 98.3135),
    ("Yuquan", 39.8648, 98.1801), ("Kangke", 29.3207, 94.3851), ("Huangyatan", 38.2758, 105.9409), ("Qingtongxia", 37.8791, 105.8568), ("Golmud South", 35.7467, 94.3481)]


class BadRegion(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def box_geojson(lat: float, lon: float, radius_km: float = RADIUS_KM) -> dict[str, Any]:
    dlat = radius_km / 111.32
    dlon = radius_km / (111.32 * max(0.05, math.cos(math.radians(lat))))
    w, e, s, n = lon - dlon, lon + dlon, lat - dlat, lat + dlat
    return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


def circle_geojson(lat: float, lon: float, radius_km: float = RADIUS_KM, vertices: int = 36) -> dict[str, Any]:
    """Circular buffer polygon around (lat, lon) in WGS84 (closed ring of `vertices` segments)."""
    dlat = radius_km / 111.32
    dlon = radius_km / (111.32 * max(0.05, math.cos(math.radians(lat))))
    ring = []
    for k in range(vertices):
        ang = (2.0 * math.pi * k) / vertices
        ring.append([round(lon + dlon * math.cos(ang), 6), round(lat + dlat * math.sin(ang), 6)])
    ring.append(ring[0])
    return {"type": "Polygon", "coordinates": [ring]}


def point_or_shape_geojson(lat: float, lon: float, radius_km: float = RADIUS_KM, shape: str = "box") -> dict[str, Any]:
    if shape == "point":
        return circle_geojson(lat, lon, POINT_RADIUS_KM)
    if shape == "circle":
        return circle_geojson(lat, lon, radius_km)
    return box_geojson(lat, lon, radius_km)


def clean_polygon(raw: Any) -> dict[str, Any]:
    """A drawn area or Point: converts GeoJSON Point into a ~0.25 km circular pixel footprint, else validates Polygon."""
    g = raw.get("geometry") if isinstance(raw, dict) and raw.get("type") == "Feature" else raw
    if isinstance(g, dict) and g.get("type") == "Point":
        coords = g.get("coordinates")
        if not isinstance(coords, (list, tuple)) or len(coords) < 2:
            raise BadRegion("Point coordinates must be [longitude, latitude].")
        lon, lat = float(coords[0]), float(coords[1])
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise BadRegion("The point is outside the world.")
        return circle_geojson(lat, lon, POINT_RADIUS_KM)
    if not isinstance(g, dict) or g.get("type") != "Polygon":
        raise BadRegion("Draw the area as one polygon or point.")
    from shapely.geometry import shape

    try:
        poly = shape(g)
    except Exception as exc:  # noqa: BLE001
        raise BadRegion("The shape is not a valid polygon.") from exc
    if poly.is_empty or not poly.is_valid or poly.area <= 0:
        raise BadRegion("The shape is not a valid polygon (does it cross itself?).")
    if len(poly.exterior.coords) > MAX_DRAWN_VERTICES:
        raise BadRegion(f"The shape has more than {MAX_DRAWN_VERTICES} corners; draw it with fewer.")
    w, s, e, n = poly.bounds
    if not (-180 <= w <= e <= 180 and -90 <= s <= n <= 90):
        raise BadRegion("The shape is outside the world.")
    if (e - w) > MAX_SPAN_DEG or (n - s) > MAX_SPAN_DEG:
        raise BadRegion(f"The area is wider than {MAX_SPAN_DEG:g} degrees; night light is measured over a region, draw a smaller one.")
    return json.loads(json.dumps({"type": "Polygon", "coordinates": g["coordinates"]}))


def clean_name(name: Any) -> str:
    text = " ".join(str(name or "").split())
    if not text:
        raise BadRegion("Give the area a name.")
    if len(text) > NAME_MAX:
        raise BadRegion(f"The name is longer than {NAME_MAX} characters.")
    return text


_COLS = "region_id, name, kind, geometry_json, center_lat, center_lon, watched, created_by, created_at"


def _row(r: tuple) -> dict[str, Any]:
    return {"region_id": int(r[0]), "name": r[1], "kind": r[2], "geometry": json.loads(r[3]), "lat": r[4], "lon": r[5], "watched": bool(r[6]), "created_by": r[7],
            "created_at": r[8].isoformat() + "Z" if isinstance(r[8], datetime) else r[8]}


def ensure_presets() -> int:
    """Put the 20 JPSS regions in when there are none yet (idempotent: a region a person removed or renamed is not brought back once the table has rows)."""
    def write(c: Any) -> int:
        if c.execute("SELECT COUNT(*) FROM monitoring_nightlight_regions").fetchone()[0]:
            return 0
        for i, (name, lat, lon) in enumerate(PRESETS, start=1):
            c.execute(f"INSERT INTO monitoring_nightlight_regions ({_COLS}) VALUES (?, ?, 'preset', ?, ?, ?, FALSE, NULL, ?)", [i, name, json.dumps(box_geojson(lat, lon)), lat, lon, _now()])
        return len(PRESETS)
    return host.nightlight_write(write)


def all_regions() -> list[dict[str, Any]]:
    ensure_presets()
    return [_row(r) for r in host.nightlight_read(lambda c: c.execute(f"SELECT {_COLS} FROM monitoring_nightlight_regions ORDER BY kind, name").fetchall())]


def region(region_id: int) -> Optional[dict[str, Any]]:
    r = host.nightlight_read(lambda c: c.execute(f"SELECT {_COLS} FROM monitoring_nightlight_regions WHERE region_id = ?", [region_id]).fetchone())
    return _row(r) if r else None


def regions_by_id(ids: list[int]) -> list[dict[str, Any]]:
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    return [_row(r) for r in host.nightlight_read(lambda c: c.execute(f"SELECT {_COLS} FROM monitoring_nightlight_regions WHERE region_id IN ({marks}) ORDER BY name", list(ids)).fetchall())]


def watched_ids() -> list[int]:
    return [int(r[0]) for r in host.nightlight_read(lambda c: c.execute("SELECT region_id FROM monitoring_nightlight_regions WHERE watched ORDER BY region_id").fetchall())]


def add_drawn(name: Any, geometry: Any, actor: Optional[str], watched: bool = False) -> dict[str, Any]:
    nm, geo = clean_name(name), clean_polygon(geometry)
    from shapely.geometry import shape

    c0 = shape(geo).representative_point()

    def write(c: Any) -> int:
        if c.execute("SELECT 1 FROM monitoring_nightlight_regions WHERE lower(name) = lower(?)", [nm]).fetchone():
            raise BadRegion(f"There is already an area called {nm!r}.")
        rid = int(c.execute("SELECT COALESCE(MAX(region_id), 0) + 1 FROM monitoring_nightlight_regions").fetchone()[0])
        c.execute(f"INSERT INTO monitoring_nightlight_regions ({_COLS}) VALUES (?, ?, 'drawn', ?, ?, ?, ?, ?, ?)", [rid, nm, json.dumps(geo), c0.y, c0.x, watched, actor, _now()])
        return rid
    return region(host.nightlight_write(write)) or {}


def valid_centre(lat: Any, lon: Any, radius_km: Any) -> tuple[float, float, float]:
    try:
        la, lo, rk = float(lat), float(lon), float(radius_km)
    except (TypeError, ValueError) as exc:
        raise BadRegion("Latitude, longitude and the radius must be numbers.") from exc
    if not (-90 <= la <= 90 and -180 <= lo <= 180):
        raise BadRegion("The point is outside the world.")
    if not (POINT_RADIUS_KM <= rk <= 500):
        raise BadRegion("The radius must be between 0.25 and 500 km.")
    return la, lo, rk


def add_box(name: Any, lat: Any, lon: Any, radius_km: Any, actor: Optional[str], watched: bool = False, shape: str = "box") -> dict[str, Any]:
    """Create a region from a coordinate centre as a square ('box'), circle ('circle'), or ~0.25 km point ('point')."""
    if shape not in SHAPES:
        raise BadRegion("Shape must be box, circle, or point.")
    la, lo, rk = valid_centre(lat, lon, POINT_RADIUS_KM if shape == "point" else radius_km)
    return add_drawn(name, point_or_shape_geojson(la, lo, rk, shape), actor, watched)


def update(region_id: int, name: Any = None, watched: Optional[bool] = None, centre: Optional[tuple[Any, Any, Any]] = None, shape: str = "box") -> Optional[dict[str, Any]]:
    cur = region(region_id)
    if not cur:
        return None
    if shape not in SHAPES:
        raise BadRegion("Shape must be box, circle, or point.")
    box = None
    if centre is not None:
        la, lo, rk = valid_centre(centre[0], centre[1], POINT_RADIUS_KM if shape == "point" else centre[2])
        box = (point_or_shape_geojson(la, lo, rk, shape), la, lo)

    def write(c: Any) -> None:
        if name is not None:
            nm = clean_name(name)
            if c.execute("SELECT 1 FROM monitoring_nightlight_regions WHERE lower(name) = lower(?) AND region_id <> ?", [nm, region_id]).fetchone():
                raise BadRegion(f"There is already an area called {nm!r}.")
            c.execute("UPDATE monitoring_nightlight_regions SET name = ? WHERE region_id = ?", [nm, region_id])
        if watched is not None:
            c.execute("UPDATE monitoring_nightlight_regions SET watched = ? WHERE region_id = ?", [bool(watched), region_id])
        if box is not None:
            c.execute("UPDATE monitoring_nightlight_regions SET geometry_json = ?, center_lat = ?, center_lon = ? WHERE region_id = ?", [json.dumps(box[0]), box[1], box[2], region_id])
            c.execute("DELETE FROM nightlight_place_stats WHERE location_id = ?", [region_id])            # the old measurements were of the old area
    host.nightlight_write(write)
    return region(region_id)


def set_watched(ids: list[int], watched: bool) -> int:
    def write(c: Any) -> int:
        for i in ids:
            c.execute("UPDATE monitoring_nightlight_regions SET watched = ? WHERE region_id = ?", [watched, i])
        return len(ids)
    return host.nightlight_write(write)


def delete(region_id: int) -> bool:
    cur = region(region_id)
    if not cur:
        return False

    def write(c: Any) -> None:
        for t in ("monitoring_nightlight_events", "nightlight_place_stats"):
            c.execute(f"DELETE FROM {t} WHERE location_id = ?", [region_id])
        c.execute("DELETE FROM monitoring_nightlight_regions WHERE region_id = ?", [region_id])
    host.nightlight_write(write)
    return True
