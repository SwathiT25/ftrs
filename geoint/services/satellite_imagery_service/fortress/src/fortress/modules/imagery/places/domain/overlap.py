"""Does a new monitored area overlap places that are already watched? (Fortress places)

Adding the same ground twice wastes imagery credits and gives two alerts for one change, but a person may still want it (a finer shape around a
part of a bigger area, a different name for a different team). So an overlap is never refused: it is *reported* (how much of the new area is already
monitored, by which places, how much is genuinely new) and the person confirms before the place is added (``confirm_overlap``).

Measured in an equal-area projection centred on the new area, so the percentages are true areas. A person only ever sees the names of places they may
see; the others are counted ("an area monitored by someone else") so nothing leaks.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Iterable, Optional

from shapely.geometry import Point, Polygon, shape
from shapely.ops import transform, unary_union

from geoint.sdk import scope as _scope

logger = logging.getLogger("geoint.fortress.overlap")

MIN_OVERLAP_PCT = 1.0            # less than this share of the new area is a touching edge, not an overlap worth a question
MIN_OVERLAP_M2 = 2_000.0
FULLY_COVERED_PCT = 98.0


def _projector(lat: float, lon: float):
    from pyproj import Transformer

    return Transformer.from_crs("EPSG:4326", f"+proj=laea +lat_0={lat} +lon_0={lon} +datum=WGS84 +units=m +no_defs", always_xy=True).transform


def _footprints(conn: Any) -> list[dict[str, Any]]:
    """The monitored shape of every active place (border blocks excluded), newest active version of each."""
    rows = conn.execute(
        """SELECT l.location_id, l.location_name, a.aoi_geojson, a.center_lat, a.center_lon, a.radius_m
             FROM monitoring_locations l
             JOIN monitoring_location_aois a ON a.location_id = l.location_id AND a.active = TRUE AND a.effective_to_utc IS NULL
            WHERE l.active = TRUE AND COALESCE(l.source, '') <> 'border' AND l.location_id < 1000000000
            QUALIFY ROW_NUMBER() OVER (PARTITION BY l.location_id ORDER BY a.version DESC) = 1"""
    ).fetchall()
    out = []
    for location_id, name, aoi, lat, lon, radius in rows:
        geom = None
        try:
            payload = json.loads(aoi) if aoi else None
            if isinstance(payload, dict):
                geom = shape(payload.get("geometry") if payload.get("type") == "Feature" else payload)
        except Exception:  # noqa: BLE001
            geom = None
        if (geom is None or geom.is_empty) and lat is not None and lon is not None and radius:
            geom = None   # the circle is rebuilt in the projection below (a buffer in metres is exact there)
        out.append({"location_id": int(location_id), "name": str(name), "geometry": geom, "lat": lat, "lon": lon, "radius_m": radius})
    return out


def analyse(conn: Any, *, polygon: Optional[Polygon] = None, lat: Optional[float] = None, lon: Optional[float] = None,
            radius_m: Optional[float] = None, ignore_ids: Iterable[int] = ()) -> dict[str, Any]:
    """Overlap of a new area (a polygon, or a circle given by centre and radius) with the places already monitored."""
    if polygon is not None:
        centre = polygon.representative_point()
        clat, clon = float(centre.y), float(centre.x)
    elif lat is not None and lon is not None and radius_m:
        clat, clon = float(lat), float(lon)
    else:
        raise ValueError("an area needs a polygon or a centre and a radius")
    project = _projector(clat, clon)
    new = transform(project, polygon) if polygon is not None else Point(0, 0).buffer(float(radius_m), 64)
    if not new.is_valid:
        new = new.buffer(0)
    new_area = float(new.area)
    skip = {int(i) for i in ignore_ids}
    hits: list[dict[str, Any]] = []
    pieces = []
    for place in _footprints(conn):
        if place["location_id"] in skip:
            continue
        try:
            if place["geometry"] is not None:
                old = transform(project, place["geometry"])
            else:
                cx, cy = project(float(place["lon"]), float(place["lat"]))
                old = Point(cx, cy).buffer(float(place["radius_m"]), 64)
            if not old.is_valid:
                old = old.buffer(0)
            if not new.intersects(old):
                continue
            part = new.intersection(old)
        except Exception:  # noqa: BLE001 - one odd shape must not block adding a place
            logger.warning("Could not compare with place %s", place["location_id"], exc_info=True)
            continue
        area = float(part.area)
        pct = 100.0 * area / new_area if new_area else 0.0
        if area < MIN_OVERLAP_M2 and pct < MIN_OVERLAP_PCT:
            continue
        pieces.append(part)
        visible = _scope.location_visible(place["location_id"])
        hits.append({
            "location_id": place["location_id"] if visible else None,
            "name": place["name"] if visible else None,
            "visible": visible,
            "overlap_km2": round(area / 1e6, 4),
            "pct_of_new": round(pct, 1),
            "pct_of_existing": round(100.0 * area / float(old.area), 1) if old.area else 0.0,
        })
    hits.sort(key=lambda h: -h["pct_of_new"])
    covered = float(unary_union(pieces).area) if pieces else 0.0          # the union: two overlapping neighbours must not count the same ground twice
    covered_pct = min(100.0, 100.0 * covered / new_area) if new_area else 0.0
    return {
        "overlaps": bool(hits),
        "fully_covered": covered_pct >= FULLY_COVERED_PCT,
        "new_area_km2": round(new_area / 1e6, 4),
        "already_monitored_km2": round(covered / 1e6, 4),
        "already_monitored_pct": round(covered_pct, 1),
        "uncovered_km2": round(max(0.0, new_area - covered) / 1e6, 4),
        "places": hits,
        "message": _message(hits, covered_pct, max(0.0, new_area - covered) / 1e6),
    }


def _message(hits: list[dict[str, Any]], covered_pct: float, uncovered_km2: float) -> str:
    if not hits:
        return ""
    names = [h["name"] for h in hits if h["visible"]]
    hidden = sum(1 for h in hits if not h["visible"])
    parts = [", ".join(names)] if names else []
    if hidden:
        parts.append(f"{hidden} area{'s' if hidden != 1 else ''} monitored by someone else")
    who = " and ".join(parts)
    if covered_pct >= FULLY_COVERED_PCT:
        return (f"This area is already monitored (about {covered_pct:.0f}% of it) by {who}. Adding it again repeats the same scans and sends a second alert "
                "for every change in it. Add it anyway?")
    return (f"{covered_pct:.0f}% of this area is already monitored by {who}; {100 - covered_pct:.0f}% ({uncovered_km2:.2f} km²) is new. Changes in the shared part "
            "will be reported for both places. Add it anyway?")
