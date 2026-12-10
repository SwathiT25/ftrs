"""Scan runs, change-detection results, bundles, and tile APIs."""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import tempfile
import time
from datetime import date, datetime, timezone
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, BackgroundTasks, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, field_validator, model_validator
from shapely import wkt as shapely_wkt
from shapely.geometry import mapping

from geoint.sdk import scope as _scope
from geoint.sdk.core import roots
from geoint.sdk.core.alerts_service import configured_alert_recipients
from geoint.sdk.core.bundle import build_fortress_change_zip, change_bundle_filename, review_files, write_fortress_change_zip_to_file
from geoint.sdk.core.mosaic_catalog import sync_live_filesystem
from geoint.sdk.core.ops_schema import ensure_schema, new_id, ops_db_path, with_ops_read, with_ops_write
from geoint.sdk.core.planet_adapter import validate_credentials
from fortress.modules.medium_resolution.daily_scan.application.pipeline import (
    create_preingest_sync_job,
    create_scan_run,
    get_preingest_sync_job,
    get_preingest_sync_state,
    retry_unsent_fortress_alerts,
    run_preingest_sync_job,
    run_timings,
    sync_live_catalog_to_ops,
)
from fortress.modules.medium_resolution.daily_scan.domain import schedule as _schedule

logger = logging.getLogger("geoint.fortress.api")

router = APIRouter()

from fortress.modules.medium_resolution.daily_scan.api.settings import _public_mosaic_id

@router.get("/runs")
def list_runs(limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)) -> list[dict[str, Any]]:
    keys = ["run_id", "config_id", "logical_local_date", "compare_two_dates", "requested_before_date", "requested_after_date", "scheduled_for_utc", "started_at_utc", "finished_at_utc", "status", "worker_id", "total_locations", "succeeded_locations", "failed_locations", "skipped_locations", "baseline_missing_locations", "alert_count", "error_summary"]
    return with_ops_read(lambda conn: [dict(zip(keys, row)) for row in conn.execute("SELECT run_id, config_id, logical_local_date, compare_two_dates, requested_before_date, requested_after_date, scheduled_for_utc, started_at_utc, finished_at_utc, status, worker_id, total_locations, succeeded_locations, failed_locations, skipped_locations, baseline_missing_locations, alert_count, error_summary FROM monitoring_scan_runs ORDER BY COALESCE(started_at_utc, scheduled_for_utc) DESC LIMIT ? OFFSET ?", [limit, offset]).fetchall()])


@router.get("/runs/{run_id}")
def get_run(run_id: str) -> dict[str, Any]:
    def read(conn: Any) -> dict[str, Any] | None:
        run = conn.execute("SELECT run_id, config_id, logical_local_date, compare_two_dates, requested_before_date, requested_after_date, scheduled_for_utc, started_at_utc, finished_at_utc, status, worker_id, total_locations, succeeded_locations, failed_locations, skipped_locations, baseline_missing_locations, alert_count, error_summary FROM monitoring_scan_runs WHERE run_id = ?", [run_id]).fetchone()
        if not run:
            return None
        items = [dict(zip(["item_id", "location_id", "aoi_id", "status", "imagery_run_id", "change_run_id", "error_code", "error_message", "attempt_count", "started_at_utc", "finished_at_utc"], row)) for row in conn.execute("SELECT item_id, location_id, aoi_id, status, imagery_run_id, change_run_id, error_code, error_message, attempt_count, started_at_utc, finished_at_utc FROM monitoring_scan_items WHERE run_id = ? ORDER BY item_id", [run_id]).fetchall()]
        items = _scope.filter_rows(items)
        return {"run": dict(zip(["run_id", "config_id", "logical_local_date", "compare_two_dates", "requested_before_date", "requested_after_date", "scheduled_for_utc", "started_at_utc", "finished_at_utc", "status", "worker_id", "total_locations", "succeeded_locations", "failed_locations", "skipped_locations", "baseline_missing_locations", "alert_count", "error_summary"], run)), "items": items}
    result = with_ops_read(read)
    if result is None:
        raise HTTPException(status_code=404, detail="Scan run not found")
    return result


_SERVER_PATH_FIELDS = ("output_root", "manifest_path", "geojson_path", "shapefile_manifest_path")


def _hide_server_paths(result: dict[str, Any]) -> dict[str, Any]:
    """Region-limited accounts get results, never where the files sit on the server."""
    if _scope.visible_locations() is None:
        return result
    for key in _SERVER_PATH_FIELDS:
        result.pop(key, None)
    if result.get("error_message"):
        result["error_message"] = "The run did not complete."
    return result


@router.get("/change-runs/{change_run_id}")
def get_change_run(change_run_id: str) -> dict[str, Any]:
    result = with_ops_read(lambda conn: _change_run(conn, change_run_id))
    if result is None:
        raise HTTPException(status_code=404, detail="Change run not found")
    return _hide_server_paths(result)


def _change_run(conn: Any, change_run_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT change_run_id, scan_item_id, location_id, aoi_id, before_imagery_run_id, after_imagery_run_id, before_date, after_date, status, model, threshold, total_area_sq_m, valid_area_sq_m, changed_area_sq_m, changed_area_percent, changed_feature_count, cloud_before_percent, cloud_after_percent, cloud_union_percent, output_root, manifest_path, geojson_path, shapefile_manifest_path, error_code, error_message, started_at_utc, finished_at_utc FROM monitoring_change_runs WHERE change_run_id = ?", [change_run_id]).fetchone()
    if not row:
        return None
    keys = ["change_run_id", "scan_item_id", "location_id", "aoi_id", "before_imagery_run_id", "after_imagery_run_id", "before_date", "after_date", "status", "model", "threshold", "total_area_sq_m", "valid_area_sq_m", "changed_area_sq_m", "changed_area_percent", "changed_feature_count", "cloud_before_percent", "cloud_after_percent", "cloud_union_percent", "output_root", "manifest_path", "geojson_path", "shapefile_manifest_path", "error_code", "error_message", "started_at_utc", "finished_at_utc"]
    result = dict(zip(keys, row))
    result["before"] = _imagery_descriptor(conn, result.get("before_imagery_run_id"))
    result["after"] = _imagery_descriptor(conn, result.get("after_imagery_run_id"))
    aoi_row = conn.execute(
        """SELECT l.location_name, a.center_lat, a.center_lon, a.radius_m,
                         a.aoi_geojson, a.square_geojson
             FROM monitoring_location_aois a
             JOIN monitoring_locations l ON l.location_id = a.location_id
            WHERE a.aoi_id = ?""",
        [result.get("aoi_id")],
    ).fetchone()
    if aoi_row:
        def decode_geometry(value: Any) -> Any:
            if value is None:
                return None
            if isinstance(value, str):
                try:
                    return json.loads(value)
                except json.JSONDecodeError:
                    return None
            return value

        result["location_name"] = aoi_row[0]
        result["aoi"] = {
            "center_lat": aoi_row[1],
            "center_lon": aoi_row[2],
            "radius_m": aoi_row[3],
            "geometry": decode_geometry(aoi_row[4]),
            "square_geometry": decode_geometry(aoi_row[5]),
        }
    result["geojson"] = _db_change_geojson(
        conn, change_run_id, result.get("location_name"), result.get("before_date"),
        result.get("after_date"), include_approved=False,
    )
    # Keep source/model geometry for provenance; only an administrator-
    # approved result replaces it in ordinary result views and exports.
    from fortress.modules.medium_resolution.change_detection.review.workflow import _primary_feedback_from_conn

    correction = _primary_feedback_from_conn(
        conn,
        change_run_id=change_run_id,
        location_id=result.get("location_id"),
        before_date=str(result.get("before_date")) if result.get("before_date") is not None else None,
        after_date=str(result.get("after_date")) if result.get("after_date") is not None else None,
    )
    result["primary_feedback"] = {key: value for key, value in correction.items() if key != "geojson"}
    if correction["state"] != "none":
        result["model_geojson"] = result["geojson"]
        result["model_result"] = {
            "changed_area_sq_m": result.get("changed_area_sq_m"),
            "changed_area_percent": result.get("changed_area_percent"),
            "changed_feature_count": result.get("changed_feature_count"),
            "geojson": result["model_geojson"],
        }
        result["geojson"] = correction["geojson"]
        result["changed_area_sq_m"] = correction["area_sq_m"]
        result["changed_feature_count"] = correction["count"]
        total_area = result.get("valid_area_sq_m") or result.get("total_area_sq_m")
        result["changed_area_percent"] = (
            100 * float(correction["area_sq_m"]) / float(total_area)
            if correction["area_sq_m"] is not None and total_area and float(total_area) > 0
            else 0.0 if correction["area_sq_m"] == 0 else None
        )
    result["geojson_url"] = f"/fortress/change-runs/{quote(change_run_id, safe='')}/geojson"
    # Geometry is served from the master operations tables, not from a NAS GeoJSON or
    # shapefile. Keep filesystem artifacts for imagery/export compatibility,
    # but make the DB representation the single browser review layer.
    # Keep the model-produced GeoJSON visible alongside the DB-owned review
    # layer.  The former carries the chatbot's complete metadata/statistics;
    # the latter remains the browser's canonical, lock-safe geometry source.
    result["artifacts"] = _artifact_manifest(result)
    if result["geojson"] is not None:
        encoded = json.dumps(result["geojson"], separators=(",", ":"), default=str).encode("utf-8")
        result["artifacts"].append({
            "kind": "database/change.geojson",
            "url": result["geojson_url"],
            "bytes": len(encoded),
            "source": "geoint_master.duckdb",
        })
    # This router is mounted under /fortress.  Keep the full public prefix in
    # generated links; omitting it makes browser/email clients request the
    # frontend's /change-runs path instead of this API route.
    result["download_url"] = f"/fortress/change-runs/{quote(change_run_id, safe='')}/download?{urlencode({'locationName': result.get('location_name') or 'location', 'beforeDate': result.get('before_date') or '', 'afterDate': result.get('after_date') or ''})}"
    return result


def _db_change_geojson(
    conn: Any,
    change_run_id: str,
    location_name: Any = None,
    before_date: Any = None,
    after_date: Any = None,
    *,
    include_approved: bool = True,
) -> dict[str, Any] | None:
    """Build the review layer from persisted operations geometry.

    Live scans intentionally remove their temporary CD output directory after
    extracting the polygons. This keeps the interactive layer and ZIP export
    available even when NAS change artifacts are unavailable.
    """
    rows = conn.execute(
        """SELECT feature_index, feature_class, area_sq_m, geometry_wkt, properties_json
             FROM monitoring_change_features
            WHERE change_run_id = ?
            ORDER BY feature_index, feature_id""",
        [change_run_id],
    ).fetchall()
    if not rows:
        return None
    features: list[dict[str, Any]] = []
    for index, feature_class, area_sq_m, geometry_wkt, properties_json in rows:
        if not geometry_wkt:
            continue
        try:
            geometry = mapping(shapely_wkt.loads(str(geometry_wkt)))
        except Exception:
            logger.warning("Skipping invalid stored change geometry for %s feature %s", change_run_id, index)
            continue
        properties: dict[str, Any] = {}
        if properties_json:
            try:
                parsed = json.loads(str(properties_json))
                if isinstance(parsed, dict):
                    properties.update(parsed)
            except (TypeError, ValueError):
                pass
        properties.setdefault("feature_class", feature_class or "change")
        properties.setdefault("changed_area_sqm", float(area_sq_m or 0))
        features.append({
            "type": "Feature",
            "id": f"{change_run_id}:{int(index)}",
            "properties": properties,
            "geometry": geometry,
        })
    if not features:
        return None
    original = {
        "type": "FeatureCollection",
        "name": str(location_name or change_run_id),
        "metadata": {
            "change_run_id": change_run_id,
            "location_name": location_name,
            "before_date": str(before_date) if before_date is not None else None,
            "after_date": str(after_date) if after_date is not None else None,
            "source": "geoint_master.duckdb",
        },
        "features": features,
    }
    if include_approved:
        from fortress.modules.medium_resolution.change_detection.review.workflow import _approved_component_from_conn

        approved = _approved_component_from_conn(
            conn,
            kind="change",
            change_run_id=change_run_id,
        )
        if approved:
            primary = dict(approved["geojson"])
            primary["name"] = str(location_name or change_run_id)
            primary["metadata"] = {
                **original["metadata"],
                "source": "monitoring_approved_results",
                "sample_id": approved.get("sample_id"),
                "approved_by": approved.get("approved_by"),
                "approved_at": approved.get("approved_at"),
            }
            return primary
    return original


@router.get("/change-runs/{change_run_id}/geojson")
def get_change_geojson(change_run_id: str):
    """Return change polygons directly from DuckDB, without reading NAS files."""
    payload = with_ops_read(
        lambda conn: _change_run(conn, change_run_id)
    )
    if payload is None or payload.get("geojson") is None:
        raise HTTPException(status_code=404, detail="Change geometry is not available")
    return Response(
        content=json.dumps(payload["geojson"], default=str),
        media_type="application/geo+json",
    )


def _imagery_descriptor(conn: Any, imagery_run_id: Any) -> dict[str, Any] | None:
    """Return browser-safe URLs for a before/after imagery run.

    Pre-ingested rows point at the existing mosaic service by ``mosaic_id``;
    live Planet rows point at the immutable Fortress NAS artifact. Local NAS
    filesystem paths are intentionally never exposed to the browser.
    """
    if not imagery_run_id:
        return None
    row = conn.execute(
        """SELECT imagery_run_id, acquisition_date, provider, mosaic_id, artifact_root
             FROM monitoring_imagery_runs WHERE imagery_run_id = ?""",
        [imagery_run_id],
    ).fetchone()
    if not row:
        return None
    mosaic_id = row[3]
    if mosaic_id is None:
        # Live ingestion records the stable catalog id separately from the
        # operations row. Recover it by imagery run so older completed scans
        # can use the same mosaic-image path as new scans.
        from geoint.sdk.core.mosaic_catalog import catalog_mosaics
        match = next((item for item in catalog_mosaics("live") if item.get("imagery_run_id") == imagery_run_id), None)
        if match is not None:
            mosaic_id = match.get("mosaic_id")
    descriptor = {
        "imagery_run_id": row[0],
        "acquisition_date": str(row[1]) if row[1] else None,
        "provider": row[2],
        "mosaic_id": _public_mosaic_id(mosaic_id),
        "image_url": f"/mosaics/image/{mosaic_id}" if mosaic_id is not None else None,
        # Review imagery is deliberately served as the catalogued PNG
        # mosaic.  Do not expose the old COG URL: MapLibre then attempts
        # byte-range TIFF reads and a transient NAS miss becomes a noisy 503.
        "cog_url": None,
    }
    if descriptor["image_url"] is None:
        # Very old live runs may not have a catalog row yet.  Still expose the
        # actual date-scoped PNG from the stable sibling ``mosaics`` folder;
        # the artifact endpoint validates both the run root and its sibling.
        root = Path(str(row[4] or "")).resolve()
        if not roots.within_allowed(root):
            root = None
        mosaic_root = root.parent / "mosaics" if root else None
        artifact = None
        if mosaic_root and mosaic_root.is_dir():
            candidates = sorted(mosaic_root.glob("*.png"))
            artifact = next((item for item in candidates if str(row[1] or "") in item.name), None) or (candidates[0] if candidates else None)
        if artifact is not None:
            relative = quote(str(Path("mosaics") / artifact.name).replace("\\", "/"), safe="/")
            descriptor["image_url"] = f"/fortress/imagery-runs/{row[0]}/artifacts/{relative}"
    return descriptor


def _artifact_manifest(change: dict[str, Any]) -> list[dict[str, Any]]:
    root_value = str(change.get("output_root") or "")
    root = Path(root_value).resolve() if root_value else None
    allowed_root = Path(os.environ.get("FORTRESS_CHANGE_OUTPUT_ROOT", "/app/fortress/change-outputs")).expanduser().resolve()
    if root is None or not root.exists():
        return []
    try:
        root.relative_to(allowed_root)
    except ValueError:
        return []
    artifacts = []
    for path, relative in review_files(root):
        artifacts.append({"kind": relative, "url": f"/fortress/change-runs/{quote(str(change['change_run_id']), safe='')}/artifacts/{quote(relative, safe='/')}", "bytes": path.stat().st_size})
    return artifacts


@router.get("/change-runs/{change_run_id}/download")
def download_change_bundle(change_run_id: str, background_tasks: BackgroundTasks):
    """Download the complete review bundle for one change run streamed from disk."""
    change = with_ops_read(lambda conn: _change_run(conn, change_run_id))
    if change is None:
        raise HTTPException(status_code=404, detail="Change run not found")
    root_value = str(change.get("output_root") or "").strip()
    root = Path(root_value).resolve() if root_value else None
    allowed_root = Path(os.environ.get("FORTRESS_CHANGE_OUTPUT_ROOT", "/app/fortress/change-outputs")).expanduser().resolve()
    if root is not None:
        try:
            root.relative_to(allowed_root)
        except ValueError:
            # A historical or cleaned live run can retain only its DB-owned
            # geometry. In that case ignore the stale path and build the ZIP
            # from DuckDB instead of rejecting an otherwise valid report.
            if change.get("geojson") is not None:
                root = None
            else:
                raise HTTPException(status_code=403, detail="Change output is outside the configured scan root") from None
        if root is not None and not root.is_dir() and change.get("geojson") is None:
            raise HTTPException(status_code=404, detail="Change output is unavailable")

    temp_zip = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    temp_zip.close()

    success = write_fortress_change_zip_to_file(
        root,
        temp_zip.name,
        allowed_root=allowed_root,
        change_run_id=change["change_run_id"],
        location_name=str(change.get("location_name") or "Scan"),
        location_id=change.get("location_id"),
        before_date=change.get("before_date"),
        after_date=change.get("after_date"),
        total_area_sq_m=change.get("total_area_sq_m"),
        changed_area_sq_m=change.get("changed_area_sq_m"),
        changed_area_percent=change.get("changed_area_percent"),
        changed_feature_count=change.get("changed_feature_count"),
        database_geojson=change.get("geojson"),
    )
    if not success:
        try:
            os.unlink(temp_zip.name)
        except OSError:
            pass
        raise HTTPException(status_code=404, detail="Change output has no downloadable artifacts")

    filename = change_bundle_filename(
        change_run_id,
        change.get("location_name"),
        change.get("before_date"),
        change.get("after_date"),
    )
    background_tasks.add_task(lambda p: os.unlink(p) if os.path.exists(p) else None, temp_zip.name)
    return FileResponse(
        temp_zip.name,
        media_type="application/zip",
        filename=filename,
    )


@router.get("/change-runs/{change_run_id}/artifacts/{artifact_kind:path}")
def get_artifact(change_run_id: str, artifact_kind: str):
    change = with_ops_read(lambda conn: _change_run(conn, change_run_id))
    if change is None:
        raise HTTPException(status_code=404, detail="Change run not found")
    # Compatibility for older alert links that addressed the GeoJSON as
    # ``artifacts/geojson/<filename>``.  Geometry is now persisted in the
    # operations DB so this remains available even after temporary CD files
    # are removed from NAS.
    if artifact_kind.lower().startswith("geojson/") and change.get("geojson") is not None:
        return Response(
            content=json.dumps(change["geojson"], default=str),
            media_type="application/geo+json",
        )
    root = Path(str(change.get("output_root") or "")).resolve()
    allowed_root = Path(os.environ.get("FORTRESS_CHANGE_OUTPUT_ROOT", "/app/fortress/change-outputs")).expanduser().resolve()
    candidate = (root / artifact_kind).resolve()
    try:
        root.relative_to(allowed_root)
        candidate.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=403, detail="Artifact is outside the configured scan output root") from None
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")
    return FileResponse(candidate)


def _run_picture_source(change_run_id: str, which: str):
    """The tile source of a scan result's own ``past`` / ``present`` picture (the aligned copy in its temporary output folder), or ``None`` when it is gone."""
    from geoint.sdk.core import mosaic_tiles

    if which not in ("past", "present"):
        raise HTTPException(status_code=404, detail="Artifact not found")
    change = with_ops_read(lambda conn: _change_run(conn, change_run_id))
    if change is None:
        raise HTTPException(status_code=404, detail="Change run not found")
    root = Path(str(change.get("output_root") or "")).resolve()
    allowed_root = Path(os.environ.get("FORTRESS_CHANGE_OUTPUT_ROOT", "/app/fortress/change-outputs")).expanduser().resolve()
    try:
        root.relative_to(allowed_root)
    except ValueError:
        raise HTTPException(status_code=403, detail="Artifact is outside the configured scan output root") from None
    folder = root / "images"
    png = next(iter(sorted(folder.glob(f"*_{which}.png"))), None) if folder.is_dir() else None
    world = png.with_suffix(".pgw") if png is not None else None
    if png is None or world is None or not world.is_file():
        return None
    return mosaic_tiles.picture_source(png, world)


@router.get("/change-runs/{change_run_id}/tiles/{which}/info")
def run_picture_tile_info(change_run_id: str, which: str):
    """How a scan result's picture can be shown as map tiles (see ``/mosaics/tiles/{id}/info``); ``none`` once its temporary files are gone."""
    from geoint.sdk.core import mosaic_tiles

    source = _run_picture_source(change_run_id, which)
    if source is None:
        return {"source": "none"}
    result = mosaic_tiles.info_for(source)
    if result.get("source") != "none":
        result = {**result, "url": f"/fortress/change-runs/{quote(change_run_id, safe='')}/tiles/{which}/{{z}}/{{x}}/{{y}}?v={result['key']}"}
    return result


@router.get("/change-runs/{change_run_id}/tiles/{which}/{z}/{x}/{y}")
def run_picture_tile(change_run_id: str, which: str, z: int, x: int, y: int):
    """One 256 px tile of a scan result's picture. An empty cell is a transparent tile, never an error."""
    from geoint.sdk.core import mosaic_tiles

    source = _run_picture_source(change_run_id, which)
    if source is None:
        return Response(mosaic_tiles.TRANSPARENT, media_type="image/png", headers={"Cache-Control": "no-store"})
    try:
        path, data, _key = mosaic_tiles.tile_for(source, z, x, y)
    except Exception:  # noqa: BLE001 - a tile that cannot be made is shown empty, and the cause is logged
        logger.exception("Could not serve tile %s/%s/%s of result %s", z, x, y, change_run_id)
        return Response(mosaic_tiles.TRANSPARENT, media_type="image/png", headers={"Cache-Control": "no-store"})
    headers = {"Cache-Control": "public, max-age=31536000, immutable"}
    if path is not None:
        return FileResponse(path, media_type="image/png", headers=headers)
    return Response(data or mosaic_tiles.TRANSPARENT, media_type="image/png", headers=headers)


@router.get("/imagery-runs/{imagery_run_id}/artifacts/{artifact_kind:path}")
def get_imagery_artifact(imagery_run_id: str, artifact_kind: str):
    """Serve one live Planet artifact from the configured NAS root."""
    row = with_ops_read(
        lambda conn: conn.execute(
            "SELECT artifact_root FROM monitoring_imagery_runs WHERE imagery_run_id = ?",
            [imagery_run_id],
        ).fetchone()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Imagery run not found")
    run_root = Path(str(row[0] or "")).resolve()
    requested = Path(artifact_kind)
    candidates = [(run_root / requested).resolve(), (run_root.parent / requested).resolve()]
    candidate = next((item for item in candidates if item.is_file()), candidates[0])
    try:
        if not roots.within_allowed(run_root):
            raise ValueError("outside the picture roots")
        # Live mosaic PNGs are in the one stable sibling directory belonging
        # to the same location; nothing else outside the configured root is
        # allowed.
        if not (candidate == run_root or candidate.is_relative_to(run_root)):
            candidate.relative_to(run_root.parent)
            if candidate.parent != run_root.parent / "mosaics":
                raise ValueError("invalid sibling artifact")
    except ValueError:
        raise HTTPException(status_code=403, detail="Imagery artifact is outside the configured scan root") from None
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Imagery artifact not found")
    return FileResponse(candidate)


