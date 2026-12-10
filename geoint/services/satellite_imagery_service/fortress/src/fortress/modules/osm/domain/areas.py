"""Watched areas: checking a shape or an OSM relation id a person gives. Pure + shapely; no database."""
from __future__ import annotations

import math
import os
from typing import Any

from shapely.geometry import Point, mapping, shape
from shapely.prepared import prep

from geoint.sdk.core import aoi_shapes as shapes

MIN_AREA_M2 = 10_000.0                              # ~100 m x 100 m: anything smaller is a point, not a watched area


class AreaError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def max_area_km2() -> float:
    try:
        return max(1.0, float(os.environ.get("FORTRESS_OSM_MAX_AREA_KM2", 1_500_000)))
    except ValueError:
        return 1_500_000.0


def max_areas_per_person() -> int:
    try:
        return max(1, int(os.environ.get("FORTRESS_OSM_MAX_AREAS_PER_PERSON", 20)))
    except ValueError:
        return 20


def check_shape(value: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """GeoJSON geometry/Feature -> (clean geometry as GeoJSON, facts). Same cleaning as monitored places, but the area limit is far larger (a whole border region)."""
    try:
        geometry = value.get("geometry") if value.get("type") == "Feature" else value
        geom = shape(geometry)
    except Exception as exc:  # noqa: BLE001
        raise AreaError("bad_geometry", "The shape is not valid GeoJSON.") from exc
    try:
        poly = shapes.clean_polygon(geom)
        west, south, east, north = poly.bounds
        if not (-180.0 <= west and east <= 180.0 and -85.0 <= south and north <= 85.0):
            raise shapes.ShapeError("bad_position", "The shape is outside the world map (longitude -180..180, latitude -85..85). Check the coordinate system.")
        if east - west > 180.0:
            raise shapes.ShapeError("antimeridian", "The shape crosses the date line. Split it into two shapes.")
        area = shapes.geodesic_area_m2(poly)
    except shapes.ShapeError as exc:
        raise AreaError(exc.code, exc.message) from exc
    if area < MIN_AREA_M2:
        raise AreaError("too_small", f"The area is {area:.0f} m2; the smallest allowed is {MIN_AREA_M2:.0f} m2.")
    if area / 1e6 > max_area_km2():
        raise AreaError("too_large", f"The area is {area / 1e6:,.0f} km2; the largest allowed is {max_area_km2():,.0f} km2. Draw a smaller area or split it.")
    return mapping(poly), {"area_km2": round(area / 1e6, 3), "bounds": [west, south, east, north], "vertices": shapes._vertices(poly),
                            "center_lat": float(poly.representative_point().y), "center_lon": float(poly.representative_point().x)}


def bbox_snwe(geometry: dict[str, Any]) -> list[float]:
    west, south, east, north = shape(geometry).bounds
    return [south, west, north, east]


def check_relation(relation_id: Any) -> int:
    try:
        rid = int(relation_id)
    except (TypeError, ValueError) as exc:
        raise AreaError("bad_relation", "An OSM relation id is a whole number (for example 2027346).") from exc
    if not 0 < rid < 10**11:
        raise AreaError("bad_relation", "An OSM relation id is a positive whole number.")
    return rid


def prep_area(area: dict[str, Any], tolerance_deg: float = 0.0005) -> Any:
    """Precompute a prepared buffered Polygon/MultiPolygon for repeated `point_in_area` checks."""
    geom = area.get("geometry")
    if isinstance(geom, dict) and geom.get("type") in ("Polygon", "MultiPolygon"):
        try:
            return prep(shape(geom).buffer(tolerance_deg))
        except Exception:  # noqa: BLE001
            return None
    return None


def point_in_area(area: dict[str, Any], lat: Any, lon: Any, tolerance_deg: float = 0.0005, *, prepared: Any = None) -> bool:
    """Double-verify an edit's coordinate falls inside the watched area's boundary (or bbox when no Polygon outline exists)."""
    if lat is None or lon is None:
        return True
    try:
        la, lo = float(lat), float(lon)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(la) and math.isfinite(lo)) or not (-90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0) or (la == 0.0 and lo == 0.0):
        return False
    bb = area.get("bbox")
    if bb and len(bb) == 4:
        s, w, n, e = (float(x) for x in bb)
        if not (s - tolerance_deg <= la <= n + tolerance_deg and w - tolerance_deg <= lo <= e + tolerance_deg):
            return False
    if prepared is not None:
        try:
            return bool(prepared.covers(Point(lo, la)))
        except Exception:  # noqa: BLE001
            return True
    geom = area.get("geometry")
    if isinstance(geom, dict) and geom.get("type") in ("Polygon", "MultiPolygon"):
        try:
            poly = shape(geom)
            return bool(poly.buffer(tolerance_deg).covers(Point(lo, la)))
        except Exception:  # noqa: BLE001
            return True
    return True
