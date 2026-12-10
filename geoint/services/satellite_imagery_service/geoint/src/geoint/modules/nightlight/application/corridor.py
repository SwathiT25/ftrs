"""A border corridor in exact kilometres: every point within `india_km` of the border on the India side, and within `foreign_km` on the other side. No map tiles.

The border is a line (the platform's border atlas); the distance is measured on the ground (an azimuthal equidistant projection centred on the line, so metres are metres, not degrees).
India's side is the buffer inside the India outline, the other side the buffer outside it. A side set to 0 km is left out.
"""
from __future__ import annotations

from typing import Any

from shapely.geometry import mapping, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform, unary_union

MAX_KM = 500.0


def _projections(geom: BaseGeometry):
    from pyproj import CRS, Transformer

    c = geom.centroid
    local = CRS.from_proj4(f"+proj=aeqd +lat_0={c.y:.6f} +lon_0={c.x:.6f} +datum=WGS84 +units=m +no_defs")
    wgs = CRS.from_epsg(4326)
    return Transformer.from_crs(wgs, local, always_xy=True).transform, Transformer.from_crs(local, wgs, always_xy=True).transform


def area_km2(geom: BaseGeometry) -> float:
    """Ground area in km² (measured in the equal-distance projection around the shape; accurate to well under 1 % at corridor sizes)."""
    if geom.is_empty:
        return 0.0
    to_m, _ = _projections(geom)
    return float(transform(to_m, geom).area / 1e6)


def india_outline(features: list[dict[str, Any]]) -> BaseGeometry:
    """One valid shape out of the India boundary features (repairs self-touching rings)."""
    from shapely.validation import make_valid

    parts = [make_valid(shape(f["geometry"])) for f in features if f.get("geometry")]
    return unary_union(parts)


def parts_for(line: dict[str, Any], india: BaseGeometry, india_km: float, foreign_km: float) -> dict[str, BaseGeometry]:
    """`{"india": shape, "foreign": shape}` (only the sides asked for, only when not empty) around one border line, in lon/lat."""
    if not (0 <= india_km <= MAX_KM and 0 <= foreign_km <= MAX_KM):
        raise ValueError(f"The distance on each side must be between 0 and {MAX_KM:g} km.")
    g = shape(line)
    if g.is_empty:
        return {}
    to_m, to_deg = _projections(g)
    gm = transform(to_m, g)
    out: dict[str, BaseGeometry] = {}
    for side, km in (("india", india_km), ("foreign", foreign_km)):
        if km <= 0:
            continue
        ring = transform(to_deg, gm.buffer(km * 1000.0, quad_segs=16))
        part = ring.intersection(india) if side == "india" else ring.difference(india)
        if not part.is_empty:
            out[side] = part
    return out


def preview(parts_by_code: dict[str, dict[str, BaseGeometry]], simplify_deg: float = 0.002) -> dict[str, Any]:
    """What the map draws and the numbers under it: one outline per side (all borders merged) and the km² of every side."""
    sides: dict[str, list[BaseGeometry]] = {"india": [], "foreign": []}
    km2: dict[str, float] = {"india": 0.0, "foreign": 0.0}
    per_border: dict[str, dict[str, float]] = {}
    for code, parts in parts_by_code.items():
        per_border[code] = {}
        for side, g in parts.items():
            a = area_km2(g)
            km2[side] += a
            per_border[code][side] = a
            sides[side].append(g)
    geometry = {side: (mapping(unary_union(gs).simplify(simplify_deg, preserve_topology=True)) if gs else None) for side, gs in sides.items()}
    return {"geometry": geometry, "km2": {**km2, "total": km2["india"] + km2["foreign"]}, "per_border": per_border}
