"""Rebuild a way's shape from node coordinates (the diff carries the coordinates of nodes it creates or moves; the rest come from a lookup the caller supplies)."""
from __future__ import annotations

from collections.abc import Mapping

from geoint.modules.osm.domain.models import BBox, OsmElement
from geoint.modules.osm.domain.rules import CLOSED_AREA_KEYS

Coord = tuple[float, float]  # lon, lat


def node_index(elements: list[OsmElement]) -> dict[int, Coord]:
    """The coordinates the diff itself gives (created or modified nodes; deleted ones carry none)."""
    return {e.id: (e.lon, e.lat) for e in elements if e.type == "node" and e.lat is not None and e.lon is not None}  # type: ignore[misc]


def bbox_of(coords: list[Coord]) -> BBox | None:
    if not coords:
        return None
    xs, ys = [c[0] for c in coords], [c[1] for c in coords]
    return (min(xs), min(ys), max(xs), max(ys))


def way_coords(way: OsmElement, known: Mapping[int, Coord], fallback: Mapping[int, Coord] | None = None) -> list[Coord]:
    """Coordinates of the way's nodes in order; a node that neither the diff nor the lookup knows is skipped (the shape is then partial)."""
    out: list[Coord] = []
    for ref in way.nodes:
        c = known.get(ref) or (fallback.get(ref) if fallback else None)
        if c is not None:
            out.append(c)
    return out


def is_area(way: OsmElement) -> bool:
    """A closed way is an area when its tags say so (a closed `highway=*` ring is a roundabout, still a line)."""
    if len(way.nodes) < 4 or way.nodes[0] != way.nodes[-1]:
        return False
    if way.tags.get("area") == "yes":
        return True
    if way.tags.get("area") == "no" or "highway" in way.tags or "barrier" in way.tags:
        return False
    return any(k in way.tags for k in CLOSED_AREA_KEYS)


def build_geometry(element: OsmElement, known: Mapping[int, Coord], fallback: Mapping[int, Coord] | None = None) -> dict | None:
    """GeoJSON geometry of a node (Point) or way (LineString / Polygon); None when too few nodes are known or for relations."""
    if element.type == "node":
        return {"type": "Point", "coordinates": [element.lon, element.lat]} if element.lat is not None and element.lon is not None else None
    if element.type != "way":
        return None
    coords = way_coords(element, known, fallback)
    if is_area(element) and len(coords) >= 4 and coords[0] == coords[-1]:
        return {"type": "Polygon", "coordinates": [[list(c) for c in coords]]}
    return {"type": "LineString", "coordinates": [list(c) for c in coords]} if len(coords) >= 2 else None


def geometry_bbox(geometry: dict | None) -> BBox | None:
    if not geometry:
        return None
    c = geometry["coordinates"]
    flat = [tuple(p) for p in (c[0] if geometry["type"] == "Polygon" else c if geometry["type"] == "LineString" else [c])]
    return bbox_of(flat)  # type: ignore[arg-type]
