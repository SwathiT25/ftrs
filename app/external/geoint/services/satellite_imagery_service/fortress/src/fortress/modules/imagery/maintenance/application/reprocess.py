"""Rebuild existing change runs without downloading or modifying mosaics.

This maintenance command is intentionally separate from the daily scanner. It
reuses the same chatbot change-detection adapter, writes into the existing
change-run directory, preserves the opaque ``change_run_id`` used by alert
links, and replaces only the derived change features/metrics in DuckDB.

Example (inside the backend container)::

    python -m fortress.modules.imagery.maintenance.application.reprocess \
        --before-date 2026-09-24 --after-date 2026-09-25 --workers 2
"""

from __future__ import annotations

import argparse
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from geoint.sdk.core.mosaic_catalog import register_live_change
from fortress.modules.medium_resolution.daily_scan.application.pipeline import _change_feature_rows, _imagery_image_path
from geoint.sdk.core.ops_schema import with_ops_read, with_ops_write
from geoint.sdk.core.alerts_service import create_fortress_alert_record
from geoint.sdk.core.live_change_detection import ChangeDetectionConfig, ChangeDetectionError, run_change_detection

logger = logging.getLogger("geoint.fortress.reprocess")


def _change_url(change_run_id: str, location_id: int, location_name: str, before: str, after: str) -> str:
    base = (
        os.environ.get("FORTRESS_PUBLIC_BASE_URL")
        or os.environ.get("GEOINT_PUBLIC_BASE_URL")
        or ""
    ).strip().rstrip("/")
    query = urlencode({
        "changeRun": change_run_id,
        "location": location_id,
        "locationName": location_name,
        "beforeDate": before,
        "afterDate": after,
    })
    return f"/?{query}"


def _service_base() -> str:
    base = os.environ.get("GEOINT_CHANGE_DETECTION_URL", "http://127.0.0.1:8000").rstrip("/")
    return base.split("/predict_paths/", 1)[0]


def _safe_model(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", value or "mccanet")


def _load_run(change_run_id: str) -> dict[str, Any] | None:
    def read(conn: Any) -> dict[str, Any] | None:
        row = conn.execute(
            """SELECT cr.change_run_id, cr.location_id, cr.aoi_id,
                       cr.before_imagery_run_id, cr.after_imagery_run_id,
                       cr.before_date, cr.after_date, cr.model, cr.threshold,
                       cr.output_root, l.location_name,
                       bi.artifact_root, ai.artifact_root
                  FROM monitoring_change_runs cr
                  JOIN monitoring_locations l ON l.location_id = cr.location_id
                  LEFT JOIN monitoring_imagery_runs bi ON bi.imagery_run_id = cr.before_imagery_run_id
                  LEFT JOIN monitoring_imagery_runs ai ON ai.imagery_run_id = cr.after_imagery_run_id
                 WHERE cr.change_run_id = ?""",
            [change_run_id],
        ).fetchone()
        if not row:
            return None
        return {
            "change_run_id": str(row[0]),
            "location_id": int(row[1]),
            "aoi_id": str(row[2]) if row[2] else None,
            "before_imagery_run_id": str(row[3]) if row[3] else None,
            "after_imagery_run_id": str(row[4]) if row[4] else None,
            "before_date": str(row[5]),
            "after_date": str(row[6]),
            "model": str(row[7] or "mccanet"),
            "threshold": float(row[8]) if row[8] is not None else 0.5,
            "output_root": str(row[9] or ""),
            "location_name": str(row[10]),
            "before_artifact_root": row[11],
            "after_artifact_root": row[12],
        }

    return with_ops_read(read)


def _persist(run: dict[str, Any], result: dict[str, Any]) -> None:
    change_id = run["change_run_id"]
    stats = result.get("geojson_stats") or {}
    changed_area = float(result.get("area_change_sq_m") or 0.0)
    changed_percent = float(
        stats.get("change_percentage_valid_area")
        if stats.get("change_percentage_valid_area") is not None
        else result.get("change_percentage") or 0.0
    )
    total_area = float(result.get("total_area_sq_km") or 0.0) * 1_000_000
    valid_area = float(stats.get("valid_area_sqkm") or 0.0) * 1_000_000
    cloud = result.get("cloud") or {}
    cloud_before = cloud.get("before_pct")
    cloud_after = cloud.get("after_pct")
    cloud_union = max(value for value in (cloud_before, cloud_after) if value is not None) if any(value is not None for value in (cloud_before, cloud_after)) else None
    feature_rows = _change_feature_rows(result, change_id)
    output_root = str(result.get("output_dir") or run["output_root"])
    output_path = Path(output_root)
    geojson_path = next(
        (str(path) for path in sorted(output_path.rglob("*.geojson")) if not path.name.endswith(("_cloud.geojson", "_snow.geojson"))),
        "",
    ) if output_path.is_dir() else ""
    shapefile_path = next((str(path) for path in sorted(output_path.rglob("*.shp"))), "") if output_path.is_dir() else ""
    finished = datetime.now(timezone.utc).replace(tzinfo=None)

    def write(conn: Any) -> None:
        conn.execute(
            """UPDATE monitoring_change_runs
                  SET before_date = ?, after_date = ?, status = 'completed',
                      model = ?, threshold = ?, total_area_sq_m = ?,
                      valid_area_sq_m = ?, changed_area_sq_m = ?,
                      changed_area_percent = ?, changed_feature_count = ?,
                      cloud_before_percent = ?, cloud_after_percent = ?,
                      cloud_union_percent = ?, output_root = ?,
                      manifest_path = ?, geojson_path = ?,
                      shapefile_manifest_path = ?, error_code = NULL,
                      error_message = NULL, finished_at_utc = ?
                WHERE change_run_id = ?""",
            [run["before_date"], run["after_date"], run["model"], run["threshold"],
             total_area, valid_area, changed_area, changed_percent, len(feature_rows),
             cloud_before, cloud_after, cloud_union, output_root, output_root,
             geojson_path, shapefile_path, finished, change_id],
        )
        conn.execute("DELETE FROM monitoring_change_features WHERE change_run_id = ?", [change_id])
        for feature in feature_rows:
            conn.execute(
                """INSERT INTO monitoring_change_features
                       (feature_id, change_run_id, feature_index, feature_class,
                        area_sq_m, geometry_wkt, properties_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                [feature["feature_id"], change_id, feature["feature_index"],
                 feature["feature_class"], feature["area_sq_m"],
                 feature["geometry_wkt"], feature["properties_json"]],
            )
        deep_link = _change_url(change_id, run["location_id"], run["location_name"], run["before_date"], run["after_date"])
        conn.execute(
            """UPDATE monitoring_alerts
                  SET location_id = ?, severity = ?, deep_link = ?,
                      email_to = COALESCE(email_to, ?)
                WHERE change_run_id = ? AND rule_version = 'v1'""",
            [run["location_id"], "significant" if changed_percent >= 5 else "notable" if changed_percent >= 1 else "minor",
             deep_link, ",".join(_recipients()), change_id],
        )

    with_ops_write(write)
    register_live_change({
        "change_run_id": change_id,
        "before_date": run["before_date"],
        "after_date": run["after_date"],
        "status": "completed",
        "changed_area_sq_m": changed_area,
        "changed_area_percent": changed_percent,
        "geojson_path": geojson_path,
        "shapefile_manifest_path": shapefile_path,
        "output_root": output_root,
    }, location_id=run["location_id"])
    create_fortress_alert_record(
        change_run_id=change_id,
        location_id=run["location_id"],
        location_name=run["location_name"],
        before_date=run["before_date"],
        after_date=run["after_date"],
        total_area_sq_m=total_area,
        changed_area_sq_m=changed_area,
        changed_area_percent=changed_percent,
        deep_link=_change_url(change_id, run["location_id"], run["location_name"], run["before_date"], run["after_date"]),
    )
    return None


def _remove_stale_products(output_root: str, active_file_id: str | None) -> None:
    """Remove only superseded derived products in this one change-run folder."""
    if not active_file_id:
        return
    root = Path(output_root)
    if not root.is_dir():
        return
    for subdir in ("images", "change", "cloud", "snow", "geojson", "shapefile"):
        folder = root / subdir
        if not folder.is_dir():
            continue
        for path in folder.iterdir():
            if path.is_file() and not path.name.startswith(active_file_id):
                try:
                    path.unlink()
                except OSError:
                    logger.warning("Could not remove superseded product %s", path)


def _recipients() -> list[str]:
    raw = os.environ.get("GEOINT_ALERT_TO_EMAILS", "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def reprocess_one(change_run_id: str) -> dict[str, Any]:
    run = _load_run(change_run_id)
    if not run:
        return {"change_run_id": change_run_id, "status": "missing"}
    before = {"location_name": run["location_name"], "mosaic_path": run["before_artifact_root"], "acquisition_date": run["before_date"]}
    after = {"location_name": run["location_name"], "mosaic_path": run["after_artifact_root"], "acquisition_date": run["after_date"]}
    before_path = _imagery_image_path({"artifact_root": before["mosaic_path"]})
    after_path = _imagery_image_path({"artifact_root": after["mosaic_path"]})
    if before_path is None or after_path is None:
        return {"change_run_id": change_run_id, "location_name": run["location_name"], "status": "missing_imagery"}
    base = _service_base()
    config = ChangeDetectionConfig(
        service_url=f"{base}/predict_paths/{_safe_model(run['model'])}",
        output_dir=str(Path(run["output_root"]).parent),
        generate_outputs=True,
        request_timeout_s=float(os.environ.get("FORTRESS_CHANGE_REQUEST_TIMEOUT_S", "1800")),
        threshold=run["threshold"],
    )
    before["mosaic_path"] = str(before_path)
    after["mosaic_path"] = str(after_path)
    try:
        result = run_change_detection(config, before, after, change_run_id)
        _remove_stale_products(str(result.get("output_dir") or run["output_root"]), result.get("file_id"))
        _persist(run, result)
        return {
            "change_run_id": change_run_id,
            "location_name": run["location_name"],
            "before_date": run["before_date"],
            "after_date": run["after_date"],
            "changed_area_sq_m": result.get("area_change_sq_m"),
            "file_id": result.get("file_id"),
            "output_dir": result.get("output_dir"),
            "status": "updated",
        }
    except (ChangeDetectionError, OSError, ValueError) as exc:
        logger.exception("Could not reprocess %s", change_run_id)
        return {"change_run_id": change_run_id, "location_name": run["location_name"], "status": "failed", "error": str(exc)}


def select_run_ids(before_date: str | None, after_date: str | None, location_name: str | None, limit: int | None) -> list[str]:
    def read(conn: Any) -> list[str]:
        clauses = ["cr.status = 'completed'"]
        params: list[Any] = []
        if before_date:
            clauses.append("CAST(cr.before_date AS VARCHAR) = ?")
            params.append(before_date)
        if after_date:
            clauses.append("CAST(cr.after_date AS VARCHAR) = ?")
            params.append(after_date)
        if location_name:
            clauses.append("lower(l.location_name) = lower(?)")
            params.append(location_name)
        limit_sql = " LIMIT ?" if limit else ""
        if limit:
            params.append(limit)
        return [str(row[0]) for row in conn.execute(
            f"""SELECT cr.change_run_id
                   FROM monitoring_change_runs cr
                   JOIN monitoring_locations l ON l.location_id = cr.location_id
                  WHERE {' AND '.join(clauses)}
                  ORDER BY cr.after_date, l.location_name{limit_sql}""", params
        ).fetchall()]
    return with_ops_read(read)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before-date")
    parser.add_argument("--after-date")
    parser.add_argument("--location-name")
    parser.add_argument("--change-run-id", action="append")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()
    ids = args.change_run_id or select_run_ids(args.before_date, args.after_date, args.location_name, args.limit)
    if not ids:
        print("No completed change runs matched the requested filter.")
        return 0
    workers = max(1, min(4, args.workers))
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(), format="%(asctime)s %(levelname)s %(message)s")
    print(f"Reprocessing {len(ids)} change run(s) with {workers} worker(s); mosaics are read-only.", flush=True)
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(reprocess_one, change_id) for change_id in ids]
        for index, future in enumerate(as_completed(futures), start=1):
            result = future.result()
            results.append(result)
            print(f"[{index}/{len(ids)}] {result.get('status')} {result.get('location_name', result.get('change_run_id'))}", flush=True)
    failed = sum(item.get("status") != "updated" for item in results)
    print(f"Finished: updated={len(results) - failed} failed={failed}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
