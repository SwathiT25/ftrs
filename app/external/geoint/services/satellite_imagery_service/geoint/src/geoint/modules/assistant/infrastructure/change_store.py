"""Keep a fresh chatbot change-detection result in the one canonical change store.

Scans write ``change_runs`` / ``change_features`` (through ``monitoring_change_runs``); the chatbot used to leave its fresh results in a temporary
output folder only, so the same comparison was invisible to the trend analysis, the timeline and the next question (which re-ran the model).
This writes the result to the same tables, keyed by the place and the two dates, so every screen reads the same rows. Idempotent: asking the
same question again updates the row, never doubles it. The temporary folder can be removed afterwards: the polygons, the cloud outlines and
the figures are all in the database, and the shapefile and the download ZIP are rebuilt from it (see ``change_detection.outputs.write_chatbot_change_zip``).
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def _as_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def change_id_for(location_id: int, before: date, after: date, model: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", model or "change").strip("_") or "change"
    return f"chat:{int(location_id)}:{before.isoformat()}:{after.isoformat()}:{safe}"


def _feature_rows(geojson: Dict[str, Any], change_id: str, location_id: int) -> List[Dict[str, Any]]:
    from shapely.geometry import shape

    rows: List[Dict[str, Any]] = []
    for index, feature in enumerate(geojson.get("features") or [], start=1):
        if not isinstance(feature, dict) or not isinstance(feature.get("geometry"), dict):
            continue
        try:
            geometry = shape(feature["geometry"])
            if geometry.is_empty:
                continue
            centroid = geometry.centroid
            wkt = geometry.wkt
        except Exception:  # noqa: BLE001
            logger.warning("Skipping an invalid polygon %s of %s", index, change_id)
            continue
        props = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
        rows.append({
            "feature_id": f"{change_id}:feature:{index}", "index": index,
            "feature_class": props.get("feature_class") or "change",
            "area_sq_m": float(props.get("changed_area_sqm") or props.get("area_sq_m") or 0),
            "lat": float(centroid.y), "lon": float(centroid.x),
            "geojson": json.dumps(feature["geometry"], separators=(",", ":")), "wkt": wkt,
            "properties": json.dumps(props, default=str, separators=(",", ":")),
        })
    return rows


def store_chat_change_result(result: Dict[str, Any], *, owner: str, message_id: str) -> Optional[str]:
    """Write one fresh chatbot comparison to ``change_runs`` / ``change_features``. Returns the change id, or None when there is nothing to keep."""
    fact = result.get("fact") or {}
    cd = result.get("result") or {}
    if not fact or not cd or fact.get("cached"):
        return None                                  # a stored result was reused: it is already in the database
    location_id = fact.get("location_id")
    before, after = _as_date(fact.get("pre_date")), _as_date(fact.get("post_date"))
    if location_id is None or before is None or after is None:
        return None
    geojson = cd.get("geojson") if isinstance(cd.get("geojson"), dict) else {"type": "FeatureCollection", "features": []}
    model = str(cd.get("model") or "mccanet")
    change_id = change_id_for(int(location_id), before, after, model)
    features = _feature_rows(geojson, change_id, int(location_id))
    stats = cd.get("geojson_stats") or {}
    total_area = (fact.get("total_region_area_sqkm") or 0) * 1e6 or None
    valid_area = (stats.get("valid_area_sqkm") or 0) * 1e6 or None
    changed_area = float(fact.get("area_changed_sqm") or sum(f["area_sq_m"] for f in features) or 0)
    percent = float(fact.get("change_percentage") or 0)
    output_root = str(cd.get("output_dir") or "")
    shapefile = ""
    if output_root and Path(output_root).is_dir():
        shapefile = next((str(p) for p in Path(output_root).rglob("*.shp")), "")

    from geoint.platform.master_db import _cloud_collections, _read_cloud_payload, ensure_canonical_locations
    from geoint.modules.medium_resolution.store.schema import with_ops_write

    cloud_payload, _ = _read_cloud_payload(Path(output_root)) if output_root else (None, None)
    cloud_before = cloud_after = cloud_union = None
    if cloud_payload is not None:
        b, a, u = _cloud_collections(cloud_payload)
        cloud_before, cloud_after, cloud_union = (json.dumps(x, separators=(",", ":")) for x in (b, a, u))
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    def write(conn: Any) -> None:
        ensure_canonical_locations(conn)
        if not conn.execute("SELECT 1 FROM locations WHERE location_id = ?", [int(location_id)]).fetchone():
            raise LookupError(f"location {location_id} is not in the canonical places")

        def core_mosaic(mosaic_id: Any) -> Any:
            if mosaic_id is None:
                return None
            return mosaic_id if conn.execute("SELECT 1 FROM mosaics WHERE mosaic_id = ? LIMIT 1", [mosaic_id]).fetchone() else None

        values = [
            int(location_id), before, after, core_mosaic(fact.get("before_mosaic_id")), core_mosaic(fact.get("after_mosaic_id")),
            "completed", model, cd.get("threshold"), total_area, valid_area, changed_area, percent, len(features),
            stats.get("cloud_scenario"), stats.get("cloud_data_quality"),
            stats.get("cloud_before_percentage"), stats.get("cloud_after_percentage"), None,
            json.dumps(geojson, separators=(",", ":"), default=str), cloud_before, cloud_after, cloud_union,
            output_root or None, shapefile or None,
        ]
        if conn.execute("SELECT 1 FROM change_runs WHERE change_id = ?", [change_id]).fetchone():
            # Updated in place, and only the columns that are not keys: DuckDB turns an UPDATE of an indexed / foreign-key column into a
            # delete + insert, which is refused for a parent row that has child rows. The place and the two dates are part of the id.
            conn.execute(
                """UPDATE change_runs SET status = ?, model_name = ?, threshold = ?, total_area_sq_m = ?, valid_area_sq_m = ?,
                          changed_area_sq_m = ?, changed_area_percent = ?, feature_count = ?, cloud_scenario = ?, cloud_quality = ?,
                          cloud_before_percent = ?, cloud_after_percent = ?, cloud_union_percent = ?, change_geojson = ?,
                          cloud_before_geojson = ?, cloud_after_geojson = ?, cloud_union_geojson = ?, output_root = ?, shapefile_manifest_path = ?
                    WHERE change_id = ?""", [*values[5:], change_id])
            conn.execute("DELETE FROM change_features WHERE change_id = ? AND feature_type = 'change'", [change_id])
        else:
            conn.execute(
                """INSERT INTO change_runs (change_id, location_id, before_date, after_date, before_mosaic_id, after_mosaic_id, status, model_name,
                          threshold, total_area_sq_m, valid_area_sq_m, changed_area_sq_m, changed_area_percent, feature_count, cloud_scenario,
                          cloud_quality, cloud_before_percent, cloud_after_percent, cloud_union_percent, change_geojson, cloud_before_geojson,
                          cloud_after_geojson, cloud_union_geojson, output_root, shapefile_manifest_path, storage_pool, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'live', ?)""",
                [change_id, *values, now])
        for f in features:
            conn.execute(
                """INSERT INTO change_features (feature_id, change_id, location_id, feature_index, feature_type, feature_class, area_sq_m,
                          centroid_lat, centroid_lon, geometry_geojson, geometry_wkt, properties_json, created_at)
                   VALUES (?, ?, ?, ?, 'change', ?, ?, ?, ?, ?, ?, ?, ?)""",
                [f["feature_id"], change_id, int(location_id), f["index"], f["feature_class"], f["area_sq_m"], f["lat"], f["lon"],
                 f["geojson"], f["wkt"], f["properties"], now])

    with_ops_write(write)
    # A comparison someone asked for in the assistant is "manually processed"
    # work: put it in the same keyword-tagged history with a download link.
    try:
        from geoint.modules.medium_resolution.store import change_items

        change_items.store_item(
            item_id=change_id, keyword="processing", owner=owner,
            location_id=int(location_id), location_name=fact.get("location_name"),
            title=f"Manually processed: {before} → {after}",
            summary=f"{round(changed_area):,} m² changed · {len(features)} polygons",
            payload={"change_id": change_id, "model": model, "message_id": message_id,
                     "before": str(before), "after": str(after), "feature_count": len(features)},
            geojson=geojson, artifact_path=output_root or None,
        )
    except Exception:                                           # noqa: BLE001 - history is secondary to storing the result
        logger.exception("Could not add chatbot change %s to the change history", change_id)
    logger.info("Stored chatbot change %s (%d polygons) in the database", change_id, len(features))
    return change_id
