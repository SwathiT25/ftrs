"""Clip a finished comparison to the polygon of a polygon place.

The model compares the whole picture (the tile rectangle around the polygon). A person who drew an area cares about changes INSIDE it, so before anything is stored
or alerted on, the change layer is cut to the polygon:

* every changed shape is intersected with the polygon (shapes outside it go; a shape half inside keeps its inside half),
* the changed area of a shape is scaled by the share of its geometry that stayed (the model's own per-pixel area, not a new measurement),
* the statistics are recomputed for the polygon: the area compared is the polygon's, and the valid (cloud-free) area is the picture's valid area scaled by
  polygon area / picture area (an estimate: clouds are taken as spread evenly over the picture; the file says so in ``statistics.valid_area_estimated``),
* the GeoJSON file and the Shapefile of the change layer on disk are rewritten to match, so downloads and e-mailed bundles agree with the database.

The cloud outlines are not clipped (they describe the picture, not the place). A circle place is never passed here.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from shapely.geometry import MultiPolygon, Polygon, mapping, shape
from shapely.validation import make_valid

from geoint.modules.imagery.domain.aoi_shapes import geodesic_area_m2

logger = logging.getLogger("geoint.fortress.clip")


def _polygonal(geom: Any) -> Any:
    """The polygon parts of a geometry (an intersection can also return lines and points), or ``None``."""
    if geom is None or geom.is_empty:
        return None
    if geom.geom_type in {"Polygon", "MultiPolygon"}:
        return geom
    parts = [g for g in getattr(geom, "geoms", []) if g.geom_type in {"Polygon", "MultiPolygon"} and not g.is_empty]
    flat: list[Polygon] = []
    for part in parts:
        flat += list(part.geoms) if part.geom_type == "MultiPolygon" else [part]
    return None if not flat else (flat[0] if len(flat) == 1 else MultiPolygon(flat))


def clip_features(features: list[dict[str, Any]], polygon: Polygon) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for feature in features or []:
        if not isinstance(feature, dict) or not feature.get("geometry"):
            continue
        try:
            geom = shape(feature["geometry"])
            if not geom.is_valid:
                geom = make_valid(geom)
            inside = _polygonal(geom.intersection(polygon))
        except Exception:  # noqa: BLE001 - a shape that cannot be cut is dropped rather than kept wrongly
            continue
        if inside is None:
            continue
        area = geodesic_area_m2(inside)
        if area < 1.0:                                        # a sliver on the border
            continue
        whole = geodesic_area_m2(geom)
        ratio = min(1.0, area / whole) if whole > 0 else 1.0
        props = dict(feature.get("properties") or {})
        if props.get("changed_area_sqm") is not None:
            props["changed_area_sqm"] = round(float(props["changed_area_sqm"]) * ratio, 2)
        else:
            props["changed_area_sqm"] = round(area, 2)
        if props.get("changed_pixels") is not None:
            props["changed_pixels"] = max(1, int(round(float(props["changed_pixels"]) * ratio)))
        kept.append({"type": "Feature", "id": f"change_{len(kept) + 1:03d}", "properties": props, "geometry": mapping(inside)})
    return kept


def clip_cloud_features(features: list[dict[str, Any]], polygon: Polygon, kind: str = "cloud") -> list[dict[str, Any]]:
    """Cloud outlines (one FeatureCollection for both pictures, each marked with ``cloud_side``) cut to the polygon; each keeps its side and gets its area inside the shape.
    ``kind="snow"`` does the same for the snow outlines (``snow_side`` / ``snow_area_sqm``)."""
    kept: list[dict[str, Any]] = []
    for feature in features or []:
        if not isinstance(feature, dict) or not feature.get("geometry"):
            continue
        try:
            geom = shape(feature["geometry"])
            if not geom.is_valid:
                geom = make_valid(geom)
            inside = _polygonal(geom.intersection(polygon))
        except Exception:  # noqa: BLE001
            continue
        if inside is None:
            continue
        area = geodesic_area_m2(inside)
        if area < 1.0:
            continue
        props = dict(feature.get("properties") or {})
        props[f"{kind}_area_sqm"] = round(area, 2)
        kept.append({"type": "Feature", "id": f"{kind}_{len(kept) + 1:03d}", "properties": props, "geometry": mapping(inside)})
    return kept


def clip_geojson(payload: dict[str, Any], polygon: Polygon) -> dict[str, Any]:
    """The change FeatureCollection cut to the polygon, with its statistics recomputed for the polygon."""
    features = clip_features(payload.get("features") or [], polygon)
    stats = dict(payload.get("statistics") or {})
    metadata = json.loads(json.dumps(payload.get("metadata") or {}))
    polygon_area = geodesic_area_m2(polygon)
    frame_area = float(((metadata.get("image") or {}).get("total_area_sqm")) or 0.0)
    scale = min(1.0, polygon_area / frame_area) if frame_area > 0 else 1.0
    changed_area = round(sum(float((f["properties"]).get("changed_area_sqm") or 0.0) for f in features), 2)
    changed_pixels = int(sum(int((f["properties"]).get("changed_pixels") or 0) for f in features))
    valid_area = float(stats.get("valid_area_sqm") or 0.0) * scale
    stats.update({
        "feature_count": len(features),
        "changed_pixels": changed_pixels,
        "changed_area_sqm": changed_area,
        "valid_area_sqm": round(valid_area, 2),
        "valid_pixels": int(round(float(stats.get("valid_pixels") or 0) * scale)),
        "cloud_excluded_area_sqm": round(float(stats.get("cloud_excluded_area_sqm") or 0.0) * scale, 2),
        "cloud_excluded_pixels": int(round(float(stats.get("cloud_excluded_pixels") or 0) * scale)),
        "change_percentage": round(changed_area / valid_area * 100.0, 2) if valid_area > 0 else 0.0,
        "clipped_to_aoi": True,
        "valid_area_estimated": True,
        "aoi_area_sqm": round(polygon_area, 2),
    })
    metadata["aoi"] = {"clipped": True, "area_sqm": round(polygon_area, 2), "picture_area_sqm": frame_area or None}
    out = dict(payload)
    out.update({"features": features, "statistics": stats, "metadata": metadata})
    return json.loads(json.dumps(out))                      # plain lists and numbers only: exactly what the file will hold


def _write_geojson(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.part")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, path)


def _rewrite_shapefile(folder: Path, payload: dict[str, Any]) -> int:
    """Replace the change layer's Shapefile in ``folder`` by one made from the clipped features. Returns how many members were rewritten."""
    candidates = [p for p in sorted(folder.glob("*.shp")) if "cloud" not in p.name.lower()]
    if not candidates:
        return 0
    target = candidates[0]
    try:
        import geopandas as gpd

        for member in folder.glob(f"{target.stem}.*"):
            member.unlink()
        rows = [{"id": f["id"], "changed_px": f["properties"].get("changed_pixels"), "changed_sqm": f["properties"].get("changed_area_sqm"), "geometry": shape(f["geometry"])}
                for f in payload.get("features") or []]
        frame = gpd.GeoDataFrame(rows or {"id": [], "changed_px": [], "changed_sqm": [], "geometry": []}, geometry="geometry", crs="EPSG:4326")
        frame.to_file(target)
        return len(list(folder.glob(f"{target.stem}.*")))
    except Exception:  # noqa: BLE001 - the GeoJSON is the authoritative file; an export regenerates the Shapefile from it
        logger.exception("Could not rewrite the clipped shapefile in %s", folder)
        return 0


def clip_result(result: dict[str, Any], polygon: Polygon) -> bool:
    """Clip one ``run_change_detection`` result (and its files) to ``polygon``. Returns True when it was clipped."""
    from geoint.modules.assistant.application.live_change_detection import extract_geojson_stats

    payload = result.get("geojson")
    if not isinstance(payload, dict):
        return False
    clipped = clip_geojson(payload, polygon)
    stats = clipped["statistics"]
    polygon_area = float(stats["aoi_area_sqm"])
    changed = float(stats["changed_area_sqm"])
    result["geojson"] = clipped
    result["geojson_stats"] = extract_geojson_stats({"geojson": clipped})
    result["area_change_sq_m"] = changed
    result["area_change_sq_km"] = round(changed / 1e6, 6)
    result["total_area_sq_km"] = round(polygon_area / 1e6, 6)
    result["change_percentage"] = round(changed / polygon_area * 100.0, 4) if polygon_area > 0 else 0.0
    out = Path(str(result.get("output_dir") or ""))
    file_id = result.get("file_id") or result.get("request_id")
    geo_file = out / "geojson" / f"{file_id}.geojson"
    if file_id and geo_file.is_file():
        _write_geojson(geo_file, clipped)
        _rewrite_shapefile(out / "shapefile", clipped) if (out / "shapefile").is_dir() else None
    return True
