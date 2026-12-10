"""A temporary comparison as a review manifest, so it opens in the same before/after review viewer (and the same correction and feedback flow) as a scan result.

Only a comparison whose pictures have a position can be reviewed on the map. The pictures are served from the comparison's own folder (``/analysis/{id}/files/...``), the change polygons
are read from its ``changes.geojson``. The corrected samples a person submits from the viewer are keyed ``analysis:<id>`` and keep their own geometry, dates and model, so they stay
useful after the temporary pictures are gone."""
from __future__ import annotations

import json
from typing import Any

from fortress.modules.imagery.uploads.application.imagery_upload import UploadError

_EMPTY: dict[str, Any] = {"type": "FeatureCollection", "features": []}


def file_key(analysis_id: str) -> str:
    return f"analysis:{analysis_id}"


def manifest(record: dict[str, Any], folder_file) -> dict[str, Any]:
    """``record`` is the comparison's record; ``folder_file(kind)`` returns the path of one of its files (or ``None``)."""
    from fortress.modules.medium_resolution.change_detection.review.workflow import _cloud_block, _my_samples, _primary_feedback, _snow_block
    from geoint.sdk.core.ops_schema import with_ops_read

    stats = record.get("stats") or {}
    if record.get("status") != "completed":
        raise UploadError("not_ready", "This comparison has not finished (or it failed), so there is nothing to review yet.")
    if not stats.get("located"):
        raise UploadError("not_located", "These pictures have no position, so they cannot be shown on the map. Use the picture view of the comparison instead.")
    analysis_id = record["analysis_id"]
    features: list[dict[str, Any]] = []
    path = folder_file("geojson")
    if path is not None:
        try:
            features = list(json.loads(path.read_text(encoding="utf-8")).get("features") or [])
        except (OSError, ValueError):
            features = []
    cloud_info = stats.get("cloud") or {}
    cloud_before: list[dict[str, Any]] = []
    cloud_after: list[dict[str, Any]] = []
    cloud_path = folder_file("cloud_geojson")
    if cloud_path is not None:
        try:
            from fortress.modules.medium_resolution.change_detection.review.workflow import _split_cloud_by_side

            cloud_before, cloud_after = _split_cloud_by_side(json.loads(cloud_path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    snow_info = stats.get("snow") or {}
    snow_before: list[dict[str, Any]] = []
    snow_after: list[dict[str, Any]] = []
    snow_path = folder_file("snow_geojson")
    if snow_path is not None:
        try:
            from fortress.modules.medium_resolution.change_detection.review.workflow import _split_snow_by_side

            snow_before, snow_after = _split_snow_by_side(json.loads(snow_path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    area = (stats.get("area") or {})
    geometry = (area.get("geometry") or {}).get("geometry") if isinstance(area.get("geometry"), dict) else None
    centre_lat = centre_lon = radius = None
    if geometry:
        try:
            from shapely.geometry import shape

            from geoint.sdk.core import aoi_shapes

            poly = shape(geometry)
            point = poly.representative_point()
            centre_lat, centre_lon = float(point.y), float(point.x)
            radius = float(aoi_shapes.facts(poly)["radius_m"])
        except Exception:  # noqa: BLE001 - the viewer then centres on what was found
            pass
    before_day, after_day = stats.get("before_date"), stats.get("after_date")
    root = f"/fortress/analysis/{analysis_id}/files"
    files = stats.get("files") or {}

    def picture(side: str, day: Any) -> dict[str, Any]:
        has = side in files and f"{side}_pgw" in files
        return {"date": day, "mosaic_id": None, "image_url": f"{root}/{side}" if has else None, "world_file_url": f"{root}/{side}_pgw" if has else None,
                "kind": "artifact" if has else "none",
                # the picture as map tiles (resampled once on the server): no size limit and nothing decoded in the page; the whole picture above is the way back
                "tiles_info_url": f"/fortress/analysis/{analysis_id}/tiles/{side}/info" if has else None}

    total_m2 = float(area["area_km2"]) * 1e6 if area.get("area_km2") is not None else None
    pct = stats.get("change_percentage")
    area_m2 = (total_m2 * float(pct) / 100.0) if (total_m2 and pct is not None) else None
    key = file_key(analysis_id)
    out = {
        "key": {"kind": "analysis", "analysis_id": analysis_id, "file_id": key, "change_run_id": None},
        "location": {"id": None, "name": record.get("label") or "Temporary comparison", "center_lat": centre_lat, "center_lon": centre_lon, "radius_m": radius, "area": geometry},
        "dates": {"before": before_day, "after": after_day},
        "model": {"name": record.get("model"), "threshold": record.get("threshold")},
        "imagery": {"before": picture("before", before_day), "after": picture("after", after_day)},
        "change": {"state": "found" if features else "none", "source": "file", "count": len(features), "area_sq_m": area_m2, "percent": pct,
                   "valid_area_sq_m": total_m2, "total_area_sq_m": total_m2, "geojson": {"type": "FeatureCollection", "features": features}},
        "cloud": {**_cloud_block((cloud_info.get("scenario"), cloud_info.get("quality"), cloud_info.get("before_percent"), cloud_info.get("after_percent"),
                                      {"type": "FeatureCollection", "features": cloud_before}, {"type": "FeatureCollection", "features": cloud_after})),
                  "before_feedback": None, "after_feedback": None},
        "snow": _snow_block((snow_info.get("before_percent"), snow_info.get("after_percent"),
                             {"type": "FeatureCollection", "features": snow_before}, {"type": "FeatureCollection", "features": snow_after})),
        "status": "completed", "download_url": None,
        "temporary": {"analysis_id": analysis_id, "expires_at": record.get("expires_at")},
    }
    out["samples"] = with_ops_read(lambda conn: _my_samples(conn, file_id=key))
    out["correction"] = _primary_feedback(file_id=key, before_date=before_day, after_date=after_day)
    return out
