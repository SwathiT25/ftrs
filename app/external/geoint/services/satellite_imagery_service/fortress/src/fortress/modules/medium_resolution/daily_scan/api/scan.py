"""Daily scan status, preflight, execution, and alert retry APIs."""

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

_SCAN_STATUS_CACHE: tuple[float, dict[str, Any]] | None = None
_SCAN_STATUS_CACHE_TTL_SECONDS = 0.75

from fortress.modules.medium_resolution.daily_scan.api.settings import (
    _OPERATION_KIND_LABEL,
    _audit,
    _config_dict,
    _get_config,
    _guard_selected_border_targets,
    _public_mosaic_id,
    _validate_scoped_scan_targets,
)

class RunNowRequest(BaseModel):
    force: bool = False
    logical_date: date | None = None
    before_date: date | None = None
    after_date: date | None = None
    compare_two_dates: bool = False
    acquire_missing: bool = False
    location_ids: list[int] | None = None
    password: str = Field("", max_length=1024)  # user-role password confirmation


class ScanPreflightRequest(BaseModel):
    """Validate exact requested dates before a manual scan is queued."""

    before_date: date | None = None
    after_date: date
    compare_two_dates: bool = False
    location_ids: list[int] | None = None


def _run_label(conn: Any, run_id: str) -> str:
    """What a scan run is: the daily scan, a manual scan, or a named operation (a border corridor, a region ...)."""
    row = conn.execute("SELECT config_id FROM monitoring_scan_runs WHERE run_id = ?", [run_id]).fetchone()
    config_id = str(row[0] if row else "")
    if config_id.startswith("operation:"):
        op = conn.execute("SELECT name, kind FROM fortress_operations WHERE operation_id = ?", [config_id.split(":")[1]]).fetchone()
        if op:
            return f"{_OPERATION_KIND_LABEL.get(str(op[1]), 'Operation')} · {op[0]}"
        return "Operation scan"
    if config_id.startswith("manual:"):
        return "Manual scan"
    return "Daily scan" if config_id == "default" else "Scan"


@router.get("/scan/status")
def scan_status() -> dict[str, Any]:
    global _SCAN_STATUS_CACHE
    allowed = _scope.visible_locations()
    if allowed is not None:
        if not allowed:
            return {"last_run": None, "queued_runs": 0, "current_run": None}
        marks = ",".join("?" for _ in sorted(allowed))
        ids = sorted(allowed)
        run_columns = [
            "run_id", "logical_local_date", "compare_two_dates", "requested_before_date", "requested_after_date", "next_retry_at_utc", "status", "stage", "progress_percent",
            "started_at_utc", "finished_at_utc", "total_locations", "succeeded_locations",
            "failed_locations", "skipped_locations", "baseline_missing_locations",
            "alert_count", "current_item_id", "current_location_name", "current_message",
        ]
        def scoped_status(conn: Any) -> dict[str, Any]:
            run_select = ", ".join(f"r.{key}" for key in run_columns)
            visibility = f"EXISTS (SELECT 1 FROM monitoring_scan_items si WHERE si.run_id = r.run_id AND si.location_id IN ({marks}))"
            last = conn.execute(f"SELECT {run_select} FROM monitoring_scan_runs r WHERE {visibility} ORDER BY COALESCE(r.started_at_utc, r.scheduled_for_utc) DESC LIMIT 1", ids).fetchone()
            active = conn.execute(f"SELECT {run_select} FROM monitoring_scan_runs r WHERE r.status IN ('queued', 'running', 'paused') AND {visibility} ORDER BY COALESCE(r.started_at_utc, r.scheduled_for_utc) DESC LIMIT 1", ids).fetchone()
            queued = conn.execute(f"SELECT COUNT(*) FROM monitoring_scan_runs r WHERE r.status = 'queued' AND {visibility}", ids).fetchone()[0]

            def visible_run(row: Any) -> dict[str, Any] | None:
                if not row:
                    return None
                run = dict(zip(run_columns, row))
                items = [dict(zip(["item_id", "location_id", "location_name", "status", "stage", "progress_percent", "message", "error_message", "started_at_utc", "finished_at_utc"], item))
                         for item in conn.execute(
                             f"""SELECT i.item_id, i.location_id, l.location_name, i.status, i.stage, i.progress_percent, i.message, i.error_message, i.started_at_utc, i.finished_at_utc
                                   FROM monitoring_scan_items i LEFT JOIN monitoring_locations l ON l.location_id = i.location_id
                                  WHERE i.run_id = ? AND i.location_id IN ({marks}) ORDER BY l.location_name, i.item_id""",
                             [row[0], *ids],
                         ).fetchall()]
                states = [str(item["status"] or "") for item in items]
                run["total_locations"] = len(items)
                run["succeeded_locations"] = states.count("completed")
                run["failed_locations"] = states.count("failed")
                run["skipped_locations"] = states.count("skipped")
                run["baseline_missing_locations"] = states.count("baseline_missing")
                run["progress_percent"] = round(sum(float(item["progress_percent"] or 0) for item in items) / len(items), 1) if items else 0
                run["alert_count"] = 0
                run["error_summary"] = None
                visible_item_ids = {str(item["item_id"]) for item in items}
                if str(run.get("current_item_id") or "") not in visible_item_ids:
                    run["current_item_id"] = None
                    run["current_location_name"] = None
                    if run.get("status") in {"queued", "running"}:
                        run["current_message"] = "Scanning your assigned places."
                for item in items:
                    if item["status"] == "failed":
                        item["error_message"] = "This place could not be scanned."
                return {"run": run, "items": items}

            return {"last_run": visible_run(last)["run"] if last else None,
                    "queued_runs": int(queued), "current_run": visible_run(active)}

        return with_ops_read(scoped_status)
    now_monotonic = time.monotonic()
    if _SCAN_STATUS_CACHE and now_monotonic - _SCAN_STATUS_CACHE[0] < _SCAN_STATUS_CACHE_TTL_SECONDS:
        return dict(_SCAN_STATUS_CACHE[1])

    def read(conn: Any) -> dict[str, Any]:
        run_columns = [
            "run_id", "logical_local_date", "compare_two_dates", "requested_before_date", "requested_after_date", "next_retry_at_utc", "status", "stage", "progress_percent",
            "started_at_utc", "finished_at_utc", "total_locations", "succeeded_locations",
            "failed_locations", "skipped_locations", "baseline_missing_locations",
            "alert_count", "current_item_id", "current_location_name", "current_message",
        ]
        last = conn.execute(f"SELECT {', '.join(run_columns)} FROM monitoring_scan_runs ORDER BY COALESCE(started_at_utc, scheduled_for_utc) DESC LIMIT 1").fetchone()
        active = conn.execute(f"SELECT {', '.join(run_columns)} FROM monitoring_scan_runs WHERE status IN ('queued', 'running', 'paused') ORDER BY COALESCE(started_at_utc, scheduled_for_utc) DESC LIMIT 1").fetchone()
        queued = conn.execute("SELECT COUNT(*) FROM monitoring_scan_runs WHERE status = 'queued'").fetchone()[0]
        state = conn.execute("SELECT paused, worker_id, lease_until_utc, last_heartbeat_utc FROM monitoring_scheduler_state WHERE state_id = 1").fetchone()
        config = _config_dict(conn.execute("SELECT * FROM monitoring_scan_config WHERE config_id = 'default'").fetchone())
        active_items = []
        if active:
            active_items = [
                dict(zip(["item_id", "location_id", "location_name", "status", "stage", "progress_percent", "message", "error_message", "started_at_utc", "finished_at_utc"], row))
                for row in conn.execute(
                    """SELECT i.item_id, i.location_id, l.location_name, i.status, i.stage,
                              i.progress_percent, i.message, i.error_message,
                              i.started_at_utc, i.finished_at_utc
                         FROM monitoring_scan_items i
                         LEFT JOIN monitoring_locations l ON l.location_id = i.location_id
                        WHERE i.run_id = ? ORDER BY l.location_name, i.item_id""",
                    [active[0]],
                ).fetchall()
            ]
        last_run = dict(zip(run_columns, last)) if last else None
        active_run = dict(zip(run_columns, active)) if active else None
        for run in (last_run, active_run):
            if run:
                run["run_label"] = _run_label(conn, str(run["run_id"]))
        result = {
            "last_run": last_run,
            "queued_runs": queued,
            "scheduler": dict(zip(["paused", "worker_id", "lease_until_utc", "last_heartbeat_utc"], state)) if state else None,
            "current_run": ({"run": active_run, "items": active_items} if active else None),
            "enabled": config["enabled"],
            "local_time": config["local_time"],
            "timezone": config["timezone"],
            "frequency": config["frequency"],
            "weekdays": config["weekdays"],
            "monthday": config["monthday"],
            "schedule_text": config["schedule_text"],
            "planet_api_key_configured": config["planet_api_key_configured"],
        }
        return result

    try:
        result = with_ops_read(read)
    except TimeoutError:
        # Progress polling is informational. Do not make the UI wait behind
        # a worker transaction; return the last snapshot and refresh next poll.
        if _SCAN_STATUS_CACHE:
            result = dict(_SCAN_STATUS_CACHE[1])
            result["stale"] = True
            return result
        return {
            "last_run": None,
            "queued_runs": 0,
            "scheduler": None,
            "current_run": None,
            "enabled": True,
            "local_time": "10:00",
            "timezone": os.environ.get("FORTRESS_TIMEZONE", "Asia/Kolkata"),
            "planet_api_key_configured": bool(os.environ.get("FORTRESS_PLANET_API_KEY", "").strip()),
            "stale": True,
        }
    _SCAN_STATUS_CACHE = (now_monotonic, result)
    return result


def _local_imagery_artifact_exists(value: Any, requested_date: date) -> bool:
    """Return whether an indexed imagery row still points to a local NAS file.

    Preflight must be read-only and must not fetch a UNC path into the cache.
    The regular scan worker remains responsible for resolving remote paths when
    that is explicitly configured; this check only confirms files already
    visible inside the container's mounted NAS tree.
    """
    if not value:
        return False
    path = Path(str(value)).expanduser()
    if path.is_file():
        return True
    if not path.is_dir():
        return False
    date_text = requested_date.isoformat()
    candidates = [
        path / "mosaic" / "preview.png",
        path / "mosaics" / "preview.png",
        path / "mosaic" / "mosaic.cog.tif",
        path / "mosaics" / "mosaic.cog.tif",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return True
    for folder in (path, path / "mosaic", path / "mosaics", path.parent / "mosaics"):
        if not folder.is_dir():
            continue
        if any(candidate.is_file() for candidate in folder.glob(f"*{date_text}*.png")):
            return True
        if any(candidate.is_file() for candidate in folder.glob(f"*{date_text}*.tif")):
            return True
    return False


_PLANET_FIRST_DAY = date(2016, 1, 1)               # PlanetScope archive starts in 2016


def _max_compare_days() -> int:
    try:
        return max(1, int(os.environ.get("FORTRESS_MAX_COMPARE_DAYS", "400")))
    except ValueError:
        return 400


def _check_date_window(before: date | None, after: date | None, today: date) -> None:
    """The dates a person asked for must be possible: not in the future, not before the imagery exists, not so far apart that the comparison is meaningless."""
    for name, value in (("before_date", before), ("after_date", after)):
        if value is None:
            continue
        if value > today:
            raise HTTPException(status_code=400, detail=f"{name} cannot be in the future: today is {today.isoformat()} in the scan's time zone")
        if value < _PLANET_FIRST_DAY:
            raise HTTPException(status_code=400, detail=f"{name} is before {_PLANET_FIRST_DAY.isoformat()}: the satellite archive starts in 2016")
    if before is not None and after is not None and (after - before).days > _max_compare_days():
        raise HTTPException(status_code=400, detail=f"The two dates are {(after - before).days} days apart; the limit is {_max_compare_days()} days. Choose dates closer together.")


def _missing_requested_imagery(request: ScanPreflightRequest) -> list[dict[str, Any]]:
    """Find exact dates that are not currently indexed and locally available.

    If a selected live folder was copied after the last catalog refresh, do one
    scoped filesystem/catalog refresh and check again. This prevents a valid
    NAS date from being mistaken for a missing date and downloaded again.
    """
    selected = sorted({int(value) for value in (request.location_ids or [])})
    from fortress.modules.imagery.retention.application.data_overview import _today

    dates: list[tuple[str, date]] = [("after", request.after_date)]
    if request.compare_two_dates:
        if request.before_date is None:
            raise HTTPException(status_code=400, detail="before_date is required when compare_two_dates is enabled")
        if request.before_date >= request.after_date:
            raise HTTPException(status_code=400, detail="before_date must be earlier than after_date")
        dates.insert(0, ("before", request.before_date))
    _check_date_window(request.before_date if request.compare_two_dates else None, request.after_date, _today())

    def read(conn: Any) -> list[dict[str, Any]]:
        params: list[Any] = []
        where = "WHERE l.active = true"
        if selected:
            placeholders = ",".join("?" for _ in selected)
            where += f" AND l.location_id IN ({placeholders})"
            params.extend(selected)
        locations = conn.execute(
            f"""SELECT l.location_id, l.location_name, a.aoi_id, a.center_lat, a.center_lon, a.radius_m, a.geometry_type, a.aoi_geojson
                   FROM monitoring_locations l
                   LEFT JOIN monitoring_location_aois a
                     ON a.location_id = l.location_id AND a.active = true
                  {where}
                  ORDER BY l.location_name""",
            params,
        ).fetchall()
        missing: list[dict[str, Any]] = []
        try:
            zoom = int(_get_config().get("planet_zoom_level") or 15)
        except Exception:  # noqa: BLE001 - the estimate is a courtesy
            zoom = 15
        for location_id, location_name, aoi_id, lat, lon, radius, geometry_type, aoi_geojson in locations:
            try:
                from fortress.modules.medium_resolution.daily_scan.application.pipeline import aoi_polygon
                from geoint.sdk.core.planet_adapter import aoi_tiles_around_circle

                polygon = aoi_polygon({"geometry_type": geometry_type, "aoi_geojson": aoi_geojson})
                if polygon is not None:
                    from geoint.sdk.core.aoi_shapes import tiles_for_polygon

                    estimated = len(tiles_for_polygon(polygon, zoom)[1])
                else:
                    estimated = len(aoi_tiles_around_circle(float(lat), float(lon), float(radius), zoom)[2])
            except Exception:  # noqa: BLE001
                estimated = None
            for role, requested in dates:
                row = None
                if aoi_id:
                    row = conn.execute(
                        """SELECT artifact_root
                             FROM monitoring_imagery_runs
                            WHERE location_id = ? AND aoi_id = ?
                              AND status = 'completed' AND acquisition_date = ?
                            ORDER BY created_at DESC LIMIT 1""",
                        [location_id, aoi_id, requested],
                    ).fetchone()
                if row is None or not _local_imagery_artifact_exists(row[0], requested):
                    missing.append({
                        "location_id": int(location_id),
                        "location_name": str(location_name),
                        "role": role,
                        "date": requested.isoformat(),
                        "estimated_tiles": estimated,       # tiles Planet would be asked for if this date is fetched (the tight grid)
                    })
        return missing

    missing = with_ops_read(read)
    if missing and selected:
        try:
            # This only indexes already-present files for the selected AOIs;
            # it never calls Planet and never downloads image bytes.
            sync_live_filesystem(location_ids=set(selected))
            sync_live_catalog_to_ops(location_ids=set(selected))
            missing = with_ops_read(read)
        except Exception as exc:
            logger.warning("Scoped live NAS preflight refresh failed: %s", type(exc).__name__)
    return missing


@router.post("/scan/preflight")
def scan_preflight(request: ScanPreflightRequest) -> dict[str, Any]:
    """Check exact requested dates without acquiring imagery.

    A scoped catalog refresh may update database indexes for files that are
    already present on the mounted NAS. It never downloads image bytes; the
    caller must explicitly confirm before a queued run may acquire missing
    imagery from Planet.
    """
    _validate_scoped_scan_targets(request.location_ids)
    missing = _missing_requested_imagery(request)
    return {
        "ready": not missing,
        "missing": missing,
        "before_date": request.before_date.isoformat() if request.before_date else None,
        "after_date": request.after_date.isoformat(),
        "compare_two_dates": request.compare_two_dates,
    }


@router.post("/scan/run-now")
def run_now(http_request: Request, request: RunNowRequest = RunNowRequest()) -> dict[str, Any]:
    is_admin = _guard_selected_border_targets(http_request, request.location_ids)
    scoped_ids = _validate_scoped_scan_targets(request.location_ids)
    limited = _scope.visible_locations() is not None
    # Region-limited (non-admin) users must confirm their password before starting a scan
    if limited:
        verdict = _scope.confirm_password(request.password)
        if verdict == "locked":
            raise HTTPException(status_code=429, detail="Too many wrong passwords. Try again later.")
        if verdict != "ok":
            raise HTTPException(
                status_code=403,
                detail="That password is not correct." if verdict == "bad" else "Password confirmation is not available.",
            )
    config = _get_config()
    if request.compare_two_dates:
        before_date = request.before_date
        after_date = request.after_date or request.logical_date
        if before_date is None or after_date is None:
            raise HTTPException(status_code=400, detail="before_date and after_date are required when compare_two_dates is enabled")
        if before_date >= after_date:
            raise HTTPException(status_code=400, detail="before_date must be earlier than after_date")
        logical_date = after_date
    else:
        before_date = None
        after_date = None
        logical_date = request.logical_date or datetime.now(ZoneInfo(config["timezone"])).date()
    _check_date_window(before_date, logical_date, datetime.now(ZoneInfo(config["timezone"])).date())
    if request.force and not request.acquire_missing:
        preflight = ScanPreflightRequest(
            before_date=before_date,
            after_date=logical_date,
            compare_two_dates=request.compare_two_dates,
            location_ids=request.location_ids,
        )
        missing = _missing_requested_imagery(preflight)
        if missing:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "missing_imagery_confirmation_required",
                    "message": "One or more selected dates are not available in the Data Store catalog.",
                    "missing": missing,
                },
            )
    # Queue immediately so the UI can show progress. A full NAS sync is kept
    # on the scheduler/manual “Sync pre-ingested now” action and never runs in
    # this request, so progress polling cannot be blocked by a NAS write lock.
    run_id = create_scan_run(
        logical_date,
        datetime.now(timezone.utc).replace(tzinfo=None),
        force=request.force and not limited,
        location_ids=scoped_ids,
        compare_two_dates=request.compare_two_dates,
        requested_before_date=before_date,
        requested_after_date=after_date,
        allow_border=is_admin,
        config_id=f"manual:{new_id()}" if limited else "default",
    )
    with_ops_write(lambda conn: _audit(conn, "scan.run.requested", "scan_run", run_id, {
        "location_ids": scoped_ids if scoped_ids is not None else request.location_ids,
        "scope": "selected" if scoped_ids is not None or request.location_ids else "all_active",
        "logical_date": logical_date.isoformat(),
        "compare_two_dates": request.compare_two_dates,
    }))
    return {"run_id": run_id, "status": "queued"}


@router.get("/scan/runs/{run_id}/timings")
def scan_run_timings(run_id: str) -> dict[str, Any]:
    """Start and end time of a scan run and of each place, and how long each stage took (searching, downloading, change detection ...)."""
    result = run_timings(run_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Scan run not found")
    return result


@router.post("/scan/runs/{run_id}/cancel")
def cancel_run(run_id: str) -> dict[str, Any]:
    """Stop a scan at a safe checkpoint; completed work and resumable downloads are retained."""
    from fortress.modules.medium_resolution.daily_scan.application import pipeline

    try:
        out = pipeline.cancel_scan_run(run_id, _scope.current_actor("api") or "api")
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    with_ops_write(lambda conn: _audit(conn, "scan.cancel", "scan_run", run_id, {"stopping": out.get("stopping")}))
    return out


@router.post("/scan/runs/{run_id}/pause")
def pause_run(run_id: str) -> dict[str, Any]:
    """Pause the selected scan at a safe checkpoint."""
    from fortress.modules.medium_resolution.daily_scan.application import pipeline

    try:
        out = pipeline.pause_scan_run(run_id, _scope.current_actor("api") or "api")
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    with_ops_write(lambda conn: _audit(conn, "scan.pause", "scan_run", run_id, {"pausing": out.get("pausing")}))
    return out


@router.post("/scan/runs/{run_id}/resume")
def resume_run(run_id: str) -> dict[str, Any]:
    """Resume a paused or cancelled scan without repeating completed places."""
    from fortress.modules.medium_resolution.daily_scan.application import pipeline

    try:
        out = pipeline.resume_scan_run(run_id, _scope.current_actor("api") or "api")
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    with_ops_write(lambda conn: _audit(conn, "scan.resume", "scan_run", run_id, {"places_left": out.get("places_left")}))
    return out


@router.post("/scan/pause")
def pause_scheduler() -> dict[str, str]:
    global _SCAN_STATUS_CACHE
    with_ops_write(lambda conn: conn.execute("UPDATE monitoring_scheduler_state SET paused = true, updated_at = ? WHERE state_id = 1", [datetime.now(timezone.utc).replace(tzinfo=None)]))
    _SCAN_STATUS_CACHE = None
    return {"status": "paused"}


@router.post("/scan/resume")
def resume_scheduler() -> dict[str, str]:
    global _SCAN_STATUS_CACHE
    with_ops_write(lambda conn: conn.execute("UPDATE monitoring_scheduler_state SET paused = false, updated_at = ? WHERE state_id = 1", [datetime.now(timezone.utc).replace(tzinfo=None)]))
    _SCAN_STATUS_CACHE = None
    return {"status": "resumed"}


@router.post("/alerts/retry-email")
def retry_alert_emails(run_id: str | None = Query(default=None)) -> dict[str, Any]:
    """Retry persisted failed alert emails without rerunning imagery/CD."""
    results = retry_unsent_fortress_alerts(run_id)
    return {"retried": len(results), "results": results}


def _location_rows(conn: Any, location_id: int | None = None) -> list[dict[str, Any]]:
    where = "WHERE l.location_id = ?" if location_id is not None else ""
    params = [location_id] if location_id is not None else []
    rows = conn.execute(
        f"""SELECT l.location_id, l.location_key, l.location_name, l.active, l.timezone, l.source,
                   l.created_by, l.created_at, l.updated_by, l.updated_at,
                   a.aoi_id, a.version, a.center_lat, a.center_lon, a.radius_m,
                   a.square_mode, a.aoi_geojson, a.square_geojson,
                   (SELECT MAX(i.acquisition_date) FROM monitoring_imagery_runs i WHERE i.location_id = l.location_id AND i.status = 'completed') AS last_imagery_date,
                   a.geometry_type
              FROM monitoring_locations l
              LEFT JOIN monitoring_location_aois a ON a.location_id = l.location_id AND a.active = true
              {where} ORDER BY l.location_name""",
        params,
    ).fetchall()
    keys = ["location_id", "location_key", "location_name", "active", "timezone", "source", "created_by", "created_at", "updated_by", "updated_at", "aoi_id", "aoi_version", "center_lat", "center_lon", "radius_m", "square_mode", "aoi_geojson", "square_geojson", "last_imagery_date", "geometry_type"]
    items = [dict(zip(keys, row)) for row in rows]
    # What the marker should say: the newest scan that finished completely, and how the newest attempt went (see scan_history.py)
    from fortress.modules.medium_resolution.daily_scan.application import scan_history

    markers = scan_history.marker_state(conn, [int(i["location_id"]) for i in items])
    for item in items:
        item["marker"] = scan_history.state_for(markers, int(item["location_id"]))
        item["last_scan_date"] = item["marker"]["last_ok_date"]
    return items


@router.get("/scans")
def scans_overview(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), outcome: str = Query("all", pattern="^(all|finished|changes|attention|active)$"),
                   q: str = Query("", max_length=120), since: str = Query("", pattern=r"^(\d{4}-\d{2}-\d{2})?$"), until: str = Query("", pattern=r"^(\d{4}-\d{2}-\d{2})?$"),
                   category: str = Query("all", pattern="^(all|place|region|border|manual)$"), region: str = Query("", max_length=120)) -> dict[str, Any]:
    """The Administration "Scan history" page: every scan of every place the person may see, newest first, with filters and the counts for the filter chips."""
    from fortress.modules.medium_resolution.daily_scan.application import scan_history

    visible = _scope.visible_locations()
    return with_ops_read(lambda conn: scan_history.recent(conn, visible=visible, limit=limit, offset=offset, outcome=outcome, query=q, since=since or None, until=until or None,
                                                           category=None if category == "all" else category, region=region or None))


@router.get("/locations/{location_id}/scans")
def location_scan_history(location_id: int, limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    """The scans of one place, newest first: when, which area, which pictures, how it ended and what it found."""
    from fortress.modules.medium_resolution.daily_scan.application import scan_history

    _scope.require_location_visible(location_id)
    if not with_ops_read(lambda conn: conn.execute("SELECT 1 FROM monitoring_locations WHERE location_id = ?", [location_id]).fetchone()):
        raise HTTPException(status_code=404, detail="Location not found")
    return {"location_id": location_id, "scans": with_ops_read(lambda conn: scan_history.history(conn, location_id, limit))}


