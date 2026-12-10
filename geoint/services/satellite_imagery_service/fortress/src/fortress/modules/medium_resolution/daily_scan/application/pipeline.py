"""Fortress pre-ingested synchronizer and bounded regular-scan worker."""

from __future__ import annotations

import json
import hashlib
import logging
import os
import re
import smtplib
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from html import escape as html_escape
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from geoint.sdk.core.config import get_settings
from geoint.sdk.core.dates import dmy, dmy_time
from geoint.sdk.core.database import guarded_connect
from geoint.sdk.core import roots
from geoint.sdk.core.alerts_service import configured_alert_recipient_groups, create_fortress_alert_record, create_missing_imagery_alert, send_missing_imagery_email, update_fortress_alert_delivery, update_missing_imagery_delivery
from geoint.sdk.core.live_change_detection import ChangeDetectionCancelled, run_change_detection as run_chatbot_change_detection
from geoint.sdk.core.live_config import ChangeDetectionConfig
from geoint.sdk.core.mosaic_catalog import catalog_mosaic, catalog_locations, catalog_mosaics, ensure_all_catalog_schemas, register_live_change, register_live_mosaic, sync_historical_catalog
from geoint.sdk.core.bundle import build_fortress_change_zip, change_bundle_filename
from fortress.modules.medium_resolution.daily_scan.domain import schedule
from geoint.sdk.core.planet_adapter import download_scene
from geoint.sdk.core.ops_schema import new_id, ops_db_path, retry_after_lock, utc_now, with_ops_read, with_ops_write

logger = logging.getLogger("geoint.fortress.pipeline")
_last_preingest_sync_monotonic = 0.0
_preingest_signature_cache: tuple[float, str] | None = None
# Gmail can close one of several simultaneous authenticated SMTP sessions.
# Scan workers run in parallel, so serialize only the short email transport
# section while leaving acquisition and change detection parallel.
_FORTRESS_SMTP_LOCK = threading.Lock()


class ScanControlStop(RuntimeError):
    """Raised at a safe checkpoint when an operator pauses or cancels a scan."""

    def __init__(self, action: str):
        self.action = action
        super().__init__(f"Scan {action} requested")


def _preingest_nas_signature() -> str:
    """Return a cheap directory-level fingerprint for the mounted sources.

    A full file walk on every Settings refresh would make a new deployment
    feel slow. Directory mtimes change when dated mosaic/annotation entries
    are added or removed, which is sufficient to reveal that a completed
    sync may now be stale while keeping the check bounded to directory
    metadata.
    """
    global _preingest_signature_cache
    now_monotonic = time.monotonic()
    if _preingest_signature_cache and now_monotonic - _preingest_signature_cache[0] < 30.0:
        return _preingest_signature_cache[1]

    settings = get_settings()
    parts: list[str] = []
    for label, raw_root in (("mosaics", settings.mosaic_mount), ("annotations", settings.annotations_mount)):
        root = Path(str(raw_root or "")).expanduser()
        if not root.is_dir():
            parts.append(f"{label}:missing")
            continue
        try:
            # The catalog identity is represented by root/zoom/location/date
            # directories. File-level walking made this endpoint proportional
            # to the number of downloaded tiles and could block the UI for
            # minutes on a mounted NAS. Directory mtimes change when a dated
            # batch is added/removed, so a bounded directory scan detects the
            # relevant catalog change without touching individual tiles.
            # NAS mounts can make even a shallow ``scandir`` issue a network
            # metadata request per entry. Keep the default strictly O(1); a
            # deployment that wants deeper change detection can opt in with
            # FORTRESS_NAS_SIGNATURE_DEPTH, while the UI never blocks on a
            # remote directory walk.
            max_depth = max(0, int(os.environ.get("FORTRESS_NAS_SIGNATURE_DEPTH", "0")))
            directories: list[tuple[Path, int]] = [(root, 0)]
            index = 0
            while index < len(directories):
                directory, depth = directories[index]
                index += 1
                try:
                    stat = directory.stat()
                except OSError:
                    continue
                parts.append(f"{label}:{directory}:{stat.st_mtime_ns}:{stat.st_size}")
                if depth >= max_depth:
                    continue
                try:
                    children = [
                        Path(entry.path)
                        for entry in os.scandir(directory)
                        if entry.is_dir(follow_symlinks=False) and not entry.name.startswith(".")
                    ]
                except OSError:
                    continue
                directories.extend((child, depth + 1) for child in sorted(children, key=lambda value: str(value)))
        except OSError:
            parts.append(f"{label}:unreadable")
    signature = hashlib.sha256("\n".join(sorted(parts)).encode("utf-8")).hexdigest()
    _preingest_signature_cache = (now_monotonic, signature)
    return signature


def get_preingest_sync_state() -> dict[str, Any]:
    """Return whether the one-time historical sync action is still needed."""
    signature = _preingest_nas_signature()
    row = with_ops_read(
        lambda conn: conn.execute(
            """SELECT job_id, status, stage, progress_percent,
                      selected_location_count, locations_count, imagery_count,
                      changes_count, features_count, message, error_message,
                      created_at, started_at, finished_at, nas_signature
                 FROM monitoring_catalog_sync_jobs
                ORDER BY created_at DESC LIMIT 1"""
        ).fetchone()
    )
    catalog_counts = with_ops_read(
        lambda conn: conn.execute(
            """SELECT
                    (SELECT COUNT(*) FROM catalog_mosaics WHERE source = 'historical'),
                    (SELECT COUNT(*) FROM catalog_changes WHERE source = 'historical')"""
        ).fetchone()
    )
    if row:
        status = str(row[1])
        needs_sync = status in {"queued", "running", "failed", "completed_with_errors"}
        if status == "completed":
            stored_signature = str(row[14] or "")
            # Jobs created before NAS signatures were introduced remain valid
            # when the catalog is already populated. The next explicit sync
            # records the signature; do not force a full ingest on every boot
            # merely because an old row has no signature.
            needs_sync = bool(stored_signature and stored_signature != signature)
        latest = {
            "job_id": str(row[0]), "status": status, "stage": row[2],
            "progress_percent": row[3], "selected_location_count": row[4],
            "locations": row[5], "imagery": row[6], "changes": row[7],
            "features": row[8], "message": row[9], "error": row[10],
            "created_at": row[11], "started_at": row[12], "finished_at": row[13],
        }
    else:
        # A migrated master that already contains historical rows is already
        # usable; a fresh empty master exposes the one-time sync action.
        needs_sync = int(catalog_counts[0] or 0) == 0 and int(catalog_counts[1] or 0) == 0
        latest = None
    return {
        "needs_sync": bool(needs_sync),
        "source_signature": signature,
        "historical_imagery": int(catalog_counts[0] or 0),
        "historical_changes": int(catalog_counts[1] or 0),
        "latest": latest,
    }


def _update_preingest_job(job_id: str, **values: Any) -> None:
    """Persist a short progress update for the combined catalog sync job."""
    if not values:
        return
    columns = ", ".join(f"{key} = ?" for key in values)
    # Status polling is read-heavy. A short external DuckDB lock must never
    # abort the NAS scan merely because one progress update lost a race; retry
    # the tiny metadata transaction before propagating a real database error.
    retry_after_lock(
        lambda: with_ops_write(
            lambda conn: conn.execute(
                f"UPDATE monitoring_catalog_sync_jobs SET {columns} WHERE job_id = ?",
                [*values.values(), job_id],
            )
        ),
        attempts=8,
    )


def create_preingest_sync_job(location_ids: set[int] | None = None) -> dict[str, Any]:
    """Create one persisted, idempotently queued full historical sync job."""
    selected = sorted({int(value) for value in (location_ids or set())})
    existing = with_ops_read(
        lambda conn: conn.execute(
            """SELECT job_id, status, stage, progress_percent, message,
                      locations_count, imagery_count, changes_count, features_count,
                      error_message, created_at, started_at, finished_at
                 FROM monitoring_catalog_sync_jobs
                WHERE status IN ('queued', 'running')
                ORDER BY created_at DESC LIMIT 1"""
        ).fetchone()
    )
    if existing:
        keys = [
            "job_id", "status", "stage", "progress_percent", "message",
            "locations", "imagery", "changes", "features", "error",
            "created_at", "started_at", "finished_at",
        ]
        return {**dict(zip(keys, existing)), "created": False}

    job_id = new_id()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with_ops_write(
        lambda conn: conn.execute(
            """INSERT INTO monitoring_catalog_sync_jobs (
                job_id, status, stage, progress_percent, selected_location_count,
                message, created_at
            ) VALUES (?, 'queued', 'queued', 0, ?, 'Waiting for the background worker', ?)""",
            [job_id, len(selected) or None, now],
        )
    )
    return {
        "job_id": job_id,
        "status": "queued",
        "stage": "queued",
        "progress_percent": 0,
        "message": "Waiting for the background worker",
        "created": True,
    }


def get_preingest_sync_job(job_id: str) -> dict[str, Any] | None:
    row = with_ops_read(
        lambda conn: conn.execute(
            """SELECT job_id, status, stage, progress_percent,
                      selected_location_count, locations_count, imagery_count,
                      changes_count, features_count, message, error_message,
                      created_at, started_at, finished_at
                 FROM monitoring_catalog_sync_jobs WHERE job_id = ?""",
            [job_id],
        ).fetchone()
    )
    if not row:
        return None
    keys = [
        "job_id", "status", "stage", "progress_percent",
        "selected_location_count", "locations", "imagery", "changes",
        "features", "message", "error", "created_at", "started_at", "finished_at",
    ]
    return dict(zip(keys, row))


class _NoWork:
    """Stands in for a pass that was skipped on purpose (nothing scanned, nothing inserted, no errors)."""
    scanned = 0
    inserted = 0
    errors: list[str] = []


def _location_names(location_ids: set[int]) -> set[str]:
    ids = sorted(int(i) for i in location_ids)
    rows = with_ops_read(lambda conn: conn.execute("SELECT location_name FROM monitoring_locations WHERE location_id IN (SELECT UNNEST(?::INTEGER[]))", [ids]).fetchall())
    return {str(r[0]) for r in rows}


def _location_ids_for_names(names: set[str], within: set[int] | None) -> set[int]:
    """Ids of the monitored places whose NAS folder names are in ``names`` (matched the way the NAS scan matches them)."""
    if not names:
        return set()
    def norm(name: str) -> str:                       # the same rule the NAS scan uses: lowercase, letters and digits only
        return re.sub(r"[^a-z0-9]", "", str(name).lower())

    wanted = {norm(n) for n in names}
    rows = with_ops_read(lambda conn: conn.execute("SELECT location_id, location_name FROM monitoring_locations").fetchall())
    return {int(i) for i, n in rows if norm(n) in wanted and (within is None or int(i) in within)}


def run_preingest_sync_job(job_id: str, location_ids: set[int] | None = None, mosaics_only: bool = False) -> None:
    """Ingest historical mosaics and annotations, then mirror both catalogs.

    This is deliberately one job so the Settings action has one progress
    indicator and a new deployment cannot expose imagery before its annotation
    baseline has been indexed.
    """
    started = datetime.now(timezone.utc).replace(tzinfo=None)
    _update_preingest_job(
        job_id,
        status="running",
        stage="starting",
        progress_percent=1,
        message="Preparing historical imagery and annotation scan",
        started_at=started,
    )
    try:
        from geoint.sdk.core.db_schema import run_migrations
        from geoint.sdk.core.mosaic_catalog import ingestion_module

        _ingest = ingestion_module()
        backfill_mosaic_stats, ingest_annotations, ingest_mosaics = _ingest.backfill_mosaic_stats, _ingest.ingest_annotations, _ingest.ingest_mosaics

        settings = get_settings()
        run_migrations(settings.mosaic_db_path)

        progress_re = re.compile(r"\[(mosaics|annotations|backfill_mosaic_stats)\s+(\d+)/(\d+)\]\s*(.*)", re.IGNORECASE)

        def progress(message: str, base: float) -> None:
            # Scanner callbacks include a stage-local item count. Convert it
            # into one monotonic overall percentage so the UI does not sit at
            # 15/45/65% for the entire stage while a large NAS tree is read.
            progress_percent = float(base)
            display_message = str(message)[:500]
            match = progress_re.search(display_message)
            if match:
                stage_name = match.group(1).lower()
                current = int(match.group(2))
                total = max(1, int(match.group(3)))
                fraction = min(1.0, max(0.0, current / total))
                if stage_name == "mosaics":
                    progress_percent = 5.0 + fraction * 30.0
                elif stage_name == "annotations":
                    progress_percent = 35.0 + fraction * 25.0
                else:
                    progress_percent = 60.0 + fraction * 15.0
                display_message = match.group(4) or display_message
            _update_preingest_job(
                job_id,
                stage="mosaics" if base <= 30 else "annotations" if base <= 55 else "stats",
                progress_percent=round(progress_percent, 1),
                message=display_message,
            )

        # A day's picture check names the places that are missing a picture: read only their NAS folders, and skip the annotation and
        # dimension passes, which walk the whole NAS and hold the database for many minutes.
        only_names = None
        if mosaics_only and location_ids:
            only_names = _location_names(location_ids)
        _update_preingest_job(job_id, stage="mosaics", progress_percent=5, message="Scanning historical mosaics")
        mosaic_result = ingest_mosaics(
            settings.mosaic_mount,
            settings.mosaic_db_path,
            only_names=only_names,
            progress=lambda message: progress(message, 15),
            nas_server=settings.mosaic_smb_server,
            nas_share=settings.mosaic_smb_share,
            unc_prefix=tuple(item for item in settings.mosaic_unc_prefix.split("/") if item),
        )
        _update_preingest_job(
            job_id,
            stage="annotations",
            progress_percent=35,
            locations_count=int(mosaic_result.scanned),
            imagery_count=int(mosaic_result.inserted),
            message="Scanning historical change annotations",
        )
        if mosaics_only:
            annotation_result = _NoWork()
        else:
            annotation_result = ingest_annotations(
                settings.annotations_mount,
                settings.mosaic_db_path,
                progress=lambda message: progress(message, 45),
            )
        _update_preingest_job(
            job_id,
            stage="stats",
            progress_percent=60,
            changes_count=int(annotation_result.inserted),
            message="Backfilling mosaic dimensions and ground area",
        )
        if mosaics_only:
            stats_result = _NoWork()
        else:
            stats_result = backfill_mosaic_stats(
                settings.mosaic_db_path,
                settings.mosaic_mount,
                progress=lambda message: progress(message, 65),
            )
        _update_preingest_job(job_id, stage="catalog", progress_percent=80, message="Mirroring historical rows into the review catalog")
        ensure_all_catalog_schemas()
        if mosaics_only:
            # Mirror only the places that actually gained a picture; when nothing was added there is nothing to copy (and the check ends at once).
            touched = _location_ids_for_names(set(getattr(mosaic_result, "touched", set())), location_ids)
            mirrored = sync_preingested_catalog(force=True, location_ids=touched) if touched else {}
        else:
            mirrored = sync_preingested_catalog(force=True, location_ids=location_ids)
        error_count = len(mosaic_result.errors) + len(annotation_result.errors) + len(stats_result.errors)
        status = "completed_with_errors" if error_count else "completed"
        finished = datetime.now(timezone.utc).replace(tzinfo=None)
        _update_preingest_job(
            job_id,
            status=status,
            stage=status,
            progress_percent=100,
            locations_count=int(mirrored.get("locations", mosaic_result.scanned)),
            imagery_count=int(mirrored.get("imagery", mosaic_result.inserted)),
            changes_count=int(mirrored.get("changes", annotation_result.inserted)),
            features_count=int(mirrored.get("features", 0)),
            message=(
                "Historical imagery and annotations synchronized"
                if not error_count
                else f"Historical sync completed with {error_count} reported source error(s)"
            ),
            error_message=(
                "; ".join((mosaic_result.errors + annotation_result.errors + stats_result.errors)[:20])
                if error_count else None
            ),
            nas_signature=_preingest_nas_signature(),
            finished_at=finished,
        )
    except Exception as exc:
        logger.exception("Historical catalog sync job %s failed", job_id)
        _update_preingest_job(
            job_id,
            status="failed",
            stage="failed",
            progress_percent=100,
            message="Historical sync failed",
            error_message=str(exc)[:2000],
            finished_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )


def _mirror_alert_delivery(change_run_id: str, *, email_sent: bool, email_error: str | None = None) -> None:
    """Best-effort update of the shared alert bell projection.

    Fortress operations are authoritative.  A temporary lock or outage in the
    legacy alert database must never turn a successful change-detection item
    into a failed scan item.
    """
    try:
        update_fortress_alert_delivery(change_run_id, email_sent=email_sent, email_error=email_error)
    except Exception:
        logger.exception("Could not mirror alert delivery status for %s", change_run_id)


def _core_db_path() -> str:
    return get_settings().mosaic_db_path


def _circle_geojson(lat: float, lon: float, radius_m: float) -> dict[str, Any]:
    from geoint.sdk.core.planet_adapter import radius_polygon
    from shapely.geometry import mapping
    return {"type": "Feature", "properties": {"radius_m": radius_m}, "geometry": mapping(radius_polygon(lat, lon, radius_m))}


def _square_geojson(lat: float, lon: float, radius_m: float) -> dict[str, Any]:
    from geoint.sdk.core.planet_adapter import radius_polygon
    from shapely.geometry import mapping
    circle = radius_polygon(lat, lon, radius_m)
    west, south, east, north = circle.bounds
    return {"type": "Feature", "properties": {"square_mode": "bounding"}, "geometry": {"type": "Polygon", "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]]}}


def _planet_timestamp(value: Any) -> datetime | None:
    """Normalize a Planet ISO acquisition time for the operations DuckDB."""
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


def _active_aoi(conn: Any, location_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT aoi_id, center_lat, center_lon, radius_m, aoi_geojson, square_geojson, geometry_type
           FROM monitoring_location_aois
          WHERE location_id = ? AND active = true
          ORDER BY version DESC LIMIT 1""",
        [location_id],
    ).fetchone()
    if not row:
        return None
    return {"aoi_id": row[0], "center_lat": row[1], "center_lon": row[2], "radius_m": row[3], "aoi_geojson": row[4], "square_geojson": row[5], "geometry_type": row[6]}


def _aoi_of_item(conn: Any, item: dict[str, Any]) -> dict[str, Any] | None:
    """The AOI a scan item used (its own version, even when the place has a newer one now)."""
    row = conn.execute("SELECT aoi_id, center_lat, center_lon, radius_m, aoi_geojson, square_geojson, geometry_type FROM monitoring_location_aois WHERE aoi_id = ?", [item.get("aoi_id")]).fetchone()
    if not row:
        return _active_aoi(conn, int(item["location_id"]))
    return {"aoi_id": row[0], "center_lat": row[1], "center_lon": row[2], "radius_m": row[3], "aoi_geojson": row[4], "square_geojson": row[5], "geometry_type": row[6]}


def aoi_polygon(location: dict[str, Any]) -> Any:
    """The polygon of a polygon place (shapely), or ``None`` for a circle place. Everything that plans tiles or clips results asks this one question."""
    if str(location.get("geometry_type") or "circle") != "polygon":
        return None
    from geoint.sdk.core.aoi_shapes import polygon_from_geojson

    return polygon_from_geojson(location.get("aoi_geojson"))


def _upsert_location_and_aoi(conn: Any, location_id: int, name: str, lat: float, lon: float, radius_m: float, source: str = "core", polygon: Any = None) -> str:
    """Create or update a place and its active AOI. With ``polygon`` (a shapely Polygon) the AOI is that shape: ``lat/lon`` is a point inside it and ``radius_m`` the
    radius of the circle with the same area (see aoi_shapes.py), so everything that only knows a circle keeps working."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    # The historical catalog's stable location key is the NAS folder name
    # (for example ``amochutorsanala``). Keep it deterministic and use the
    # display name only in metadata/UI labels.
    key = "".join(ch.lower() for ch in str(name or "") if ch.isalnum()) or f"location-{location_id}"
    conn.execute(
        """INSERT INTO monitoring_locations (location_id, location_key, location_name, active, source, created_at, updated_at)
           VALUES (?, ?, ?, true, ?, ?, ?)
           ON CONFLICT(location_id) DO UPDATE SET location_key = excluded.location_key, location_name = excluded.location_name, updated_at = excluded.updated_at""",
        [location_id, key, name, source, now, now],
    )
    existing = _active_aoi(conn, location_id)
    if existing and source != "ui":
        kept = conn.execute("SELECT source FROM monitoring_location_aois WHERE aoi_id = ?", [existing["aoi_id"]]).fetchone()
        if kept and kept[0] == "ui":
            return str(existing["aoi_id"])        # an administrator set this scan area: a catalog sync must never undo it
    if polygon is None and existing and existing.get("geometry_type") != "polygon" and abs(float(existing["center_lat"]) - lat) < 1e-8 and abs(float(existing["center_lon"]) - lon) < 1e-8 and abs(float(existing["radius_m"] or 0) - radius_m) < 1e-6:
        return str(existing["aoi_id"])
    if polygon is not None and existing and existing.get("geometry_type") == "polygon":
        from geoint.sdk.core.aoi_shapes import polygon_from_geojson

        old = polygon_from_geojson(existing.get("aoi_geojson"))
        if old is not None and old.symmetric_difference(polygon).area < 1e-12:
            return str(existing["aoi_id"])                                   # the same shape again: nothing changes
    version = conn.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM monitoring_location_aois WHERE location_id = ?", [location_id]).fetchone()[0]
    if existing:
        conn.execute("UPDATE monitoring_location_aois SET active = false, effective_to_utc = ? WHERE aoi_id = ?", [now, existing["aoi_id"]])
    aoi_id = new_id()
    if polygon is not None:
        from geoint.sdk.core.aoi_shapes import polygon_geojson

        west, south, east, north = polygon.bounds
        kind = "polygon"
        circle_json = json.dumps(_circle_geojson(lat, lon, radius_m))
        square_json = json.dumps({"type": "Feature", "properties": {"square_mode": "bounding"},
                                  "geometry": {"type": "Polygon", "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]]}})
        shape_json = json.dumps(polygon_geojson(polygon))
    else:
        kind = "circle"
        circle_json, square_json, shape_json = json.dumps(_circle_geojson(lat, lon, radius_m)), json.dumps(_square_geojson(lat, lon, radius_m)), json.dumps(_circle_geojson(lat, lon, radius_m))
    conn.execute(
        """INSERT INTO monitoring_location_aois (
            aoi_id, location_id, version, center_lat, center_lon, radius_m,
            geometry_type, circle_geojson, square_geojson, aoi_geojson,
            square_mode, source, effective_from_utc, active, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'bounding', ?, ?, true, ?)""",
        [aoi_id, location_id, version, lat, lon, radius_m, kind, circle_json, square_json, shape_json, source, now, now],
    )
    return aoi_id


def bulk_ensure_scan_locations(conn: Any, rows: list[tuple[int, str, float, float, float]], source: str) -> None:
    """Create many scan locations (``(id, name, lat, lon, radius_m)``) in one go; ones that already exist are only re-activated.

    Used for border corridor blocks, which are created the moment an operation first queues them (not when the operation is
    made), thousands at a time. The circle uses 32 vertices: it is only an area-of-interest mask, not a survey."""
    if not rows:
        return
    from geoint.sdk.core.planet_adapter import radius_polygon
    from shapely.geometry import mapping

    ids = [int(r[0]) for r in rows]
    existing = {int(x[0]) for x in conn.execute("SELECT location_id FROM monitoring_locations WHERE location_id IN (SELECT UNNEST(?::INTEGER[]))", [ids]).fetchall()}
    if existing:
        conn.execute("UPDATE monitoring_locations SET active = true WHERE source = ? AND location_id IN (SELECT UNNEST(?::INTEGER[]))", [source, sorted(existing)])
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    locations, aois = [], []
    for location_id, name, lat, lon, radius_m in rows:
        if int(location_id) in existing:
            continue
        key = "".join(ch.lower() for ch in str(name) if ch.isalnum()) or f"location-{location_id}"
        circle_poly = radius_polygon(lat, lon, radius_m, vertices=32)
        circle = json.dumps({"type": "Feature", "properties": {"radius_m": radius_m}, "geometry": mapping(circle_poly)})
        west, south, east, north = circle_poly.bounds
        square = json.dumps({"type": "Feature", "properties": {"square_mode": "bounding"}, "geometry": {"type": "Polygon", "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]]}})
        locations.append([int(location_id), key, name, source, now, now])
        aois.append([new_id(), int(location_id), lat, lon, radius_m, circle, square, circle, source, now, now])
    if locations:
        conn.executemany("INSERT INTO monitoring_locations (location_id, location_key, location_name, active, source, created_at, updated_at) VALUES (?, ?, ?, true, ?, ?, ?)", locations)
        conn.executemany(
            """INSERT INTO monitoring_location_aois (aoi_id, location_id, version, center_lat, center_lon, radius_m, geometry_type, circle_geojson, square_geojson, aoi_geojson,
                                                   square_mode, source, effective_from_utc, active, created_at)
               VALUES (?, ?, 1, ?, ?, ?, 'circle', ?, ?, ?, 'bounding', ?, ?, true, ?)""", aois)


def _read_core_catalog(location_ids: set[int] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Read compatibility rows before opening an operations write transaction.

    A manual Fortress run commonly contains one location.  Filtering at the
    source database is important: loading every historical feature into Python
    made a one-location run pay the full-catalog cost before Planet or change
    detection could even begin.
    """
    locations: list[dict[str, Any]] = []
    mosaics: list[dict[str, Any]] = []
    changes: list[dict[str, Any]] = []
    features: list[dict[str, Any]] = []
    # The core warehouse is a protected, pre-ingested catalog. Open it
    # read-only here so a Fortress sync cannot hold a write lock or make a
    # transient lock look like a writable connection.
    conn = guarded_connect(_core_db_path(), read_only=True)
    try:
        ids = sorted({int(value) for value in location_ids}) if location_ids else []
        where = f" WHERE location_id IN ({','.join('?' for _ in ids)})" if ids else ""
        params = ids if ids else []
        for row in conn.execute("SELECT location_id, location_name, center_lat, center_lon, radius_m FROM locations" + where, params).fetchall():
            locations.append({"location_id": row[0], "location_name": row[1], "center_lat": row[2], "center_lon": row[3], "radius_m": row[4]})
        for row in conn.execute("SELECT mosaic_id, location_id, mosaic_no, acquisition_date, zoom_level, mosaic_path, total_area_sq_m FROM mosaics" + where, params).fetchall():
            mosaics.append({"mosaic_id": row[0], "location_id": row[1], "mosaic_no": row[2], "acquisition_date": str(row[3]) if row[3] else None, "zoom_level": row[4] or 15, "mosaic_path": row[5], "total_area_sq_m": row[6] or 0})
        for row in conn.execute("SELECT change_id, location_id, before_mosaic_no, after_mosaic_no, predict_file, created_at FROM change_detection" + where, params).fetchall():
            changes.append({"change_id": row[0], "location_id": row[1], "before_mosaic_no": row[2], "after_mosaic_no": row[3], "predict_file": row[4], "created_at": str(row[5]) if row[5] else None})
        for row in conn.execute("SELECT shape_id, change_id, location_id, feature_class, area_sq_m, geometry_wkt, geom FROM feature_shapes" + where, params).fetchall():
            features.append({"shape_id": row[0], "change_id": row[1], "location_id": row[2], "feature_class": row[3], "area_sq_m": row[4], "geometry_wkt": row[5], "geom": str(row[6]) if row[6] is not None else None})
    finally:
        conn.close()
    return locations, mosaics, changes, features


def sync_preingested_catalog(force: bool = False, location_ids: set[int] | None = None) -> dict[str, int]:
    """Mirror existing GeoInt imagery/change rows into Fortress metadata.

    This is idempotent and never mutates the protected compatibility catalog.
    It gives pre-ingested NAS data the same location/AOI/baseline identity that
    live Planet runs use.
    """
    global _last_preingest_sync_monotonic
    # A scoped run must always be able to refresh its own baseline, even when
    # the global sync interval is still active for the rest of the catalog.
    scoped = bool(location_ids)
    if not force and not scoped and _last_preingest_sync_monotonic:
        interval = max(60, int(os.environ.get("FORTRESS_PREINGEST_SYNC_MIN_INTERVAL_SECONDS", "3600")))
        if time.monotonic() - _last_preingest_sync_monotonic < interval:
            return {"locations": 0, "imagery": 0, "changes": 0, "features": 0, "skipped": 1}
    try:
        locations, mosaics, changes, features = _read_core_catalog(location_ids)
    except Exception as exc:
        logger.warning("Fortress pre-ingested sync could not read core catalog: %s", exc)
        return {"locations": 0, "imagery": 0, "changes": 0, "features": 0, "error": str(exc)}

    default_radius = float(os.environ.get("FORTRESS_DEFAULT_RADIUS_M", "3000"))
    mosaics_by_key = {(int(mosaic["location_id"]), int(mosaic["mosaic_no"])): mosaic for mosaic in mosaics}
    features_by_change: dict[Any, list[dict[str, Any]]] = {}
    for feature in features:
        features_by_change.setdefault(feature["change_id"], []).append(feature)

    def write(conn: Any) -> dict[str, int]:
        location_count = imagery_count = change_count = feature_count = 0
        aoi_by_location: dict[int, str] = {}
        # Avoid a SELECT for every imported feature.  The old loop turned a
        # few thousand pre-ingested polygons into thousands of tiny DuckDB
        # transactions/round trips during a scan.
        requested_feature_ids = [f"pre-feature-{feature['shape_id']}" for feature in features]
        if requested_feature_ids:
            placeholders = ",".join("?" for _ in requested_feature_ids)
            existing_feature_ids = {
                str(row[0])
                for row in conn.execute(
                    f"SELECT feature_id FROM monitoring_change_features WHERE feature_id IN ({placeholders})",
                    requested_feature_ids,
                ).fetchall()
            }
        else:
            existing_feature_ids = set()
        for location in locations:
            if location["center_lat"] is None or location["center_lon"] is None:
                continue
            aoi_by_location[location["location_id"]] = _upsert_location_and_aoi(
                conn,
                int(location["location_id"]),
                str(location["location_name"]),
                float(location["center_lat"]),
                float(location["center_lon"]),
                float(location["radius_m"] or default_radius),
                "preingested",
            )
            location_count += 1

        imagery_by_key: dict[tuple[int, int], str] = {}
        for mosaic in mosaics:
            if mosaic["location_id"] not in aoi_by_location or not mosaic["acquisition_date"]:
                continue
            existing = conn.execute("SELECT imagery_run_id FROM monitoring_imagery_runs WHERE mosaic_id = ? LIMIT 1", [mosaic["mosaic_id"]]).fetchone()
            imagery_id = str(existing[0]) if existing else f"pre-{mosaic['mosaic_id']}"
            imagery_by_key[(int(mosaic["location_id"]), int(mosaic["mosaic_no"]))] = imagery_id
            if not existing:
                now = datetime.now(timezone.utc).replace(tzinfo=None)
                conn.execute(
                    """INSERT INTO monitoring_imagery_runs (
                        imagery_run_id, location_id, aoi_id, provider, requested_date,
                        acquisition_date, status, zoom_level, selected_scene_ids,
                        tile_count, completed_tile_count, mosaic_id, artifact_root,
                        manifest_path, created_at, completed_at
                    ) VALUES (?, ?, ?, 'preingested', ?, ?, 'completed', ?, ?, 0, 0, ?, ?, ?, ?, ?)""",
                    [imagery_id, mosaic["location_id"], aoi_by_location[mosaic["location_id"]], mosaic["acquisition_date"], mosaic["acquisition_date"], mosaic["zoom_level"], json.dumps([]), mosaic["mosaic_id"], str(mosaic["mosaic_path"] or ""), str(mosaic["mosaic_path"] or ""), now, now],
                )
                imagery_count += 1

        for change in changes:
            before_id = imagery_by_key.get((int(change["location_id"]), int(change["before_mosaic_no"])))
            after_id = imagery_by_key.get((int(change["location_id"]), int(change["after_mosaic_no"])))
            aoi_id = aoi_by_location.get(int(change["location_id"]))
            if not aoi_id or not after_id:
                continue
            existing = conn.execute("SELECT change_run_id FROM monitoring_change_runs WHERE after_imagery_run_id = ? AND before_imagery_run_id IS NOT DISTINCT FROM ? LIMIT 1", [after_id, before_id]).fetchone()
            change_id = str(existing[0]) if existing else f"pre-change-{change['change_id']}"
            if not existing:
                now = datetime.now(timezone.utc).replace(tzinfo=None)
                after_mosaic = mosaics_by_key.get((int(change["location_id"]), int(change["after_mosaic_no"])))
                before_mosaic = mosaics_by_key.get((int(change["location_id"]), int(change["before_mosaic_no"])))
                after_date = after_mosaic["acquisition_date"] if after_mosaic else None
                before_date = before_mosaic["acquisition_date"] if before_mosaic else None
                conn.execute(
                    """INSERT INTO monitoring_change_runs (
                        change_run_id, location_id, aoi_id, before_imagery_run_id,
                        after_imagery_run_id, before_date, after_date, status, model,
                        threshold, changed_area_sq_m, changed_feature_count,
                        output_root, manifest_path, started_at_utc, finished_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'completed', 'preingested', NULL, 0, 0, ?, ?, ?, ?)""",
                    [change_id, change["location_id"], aoi_id, before_id, after_id, before_date, after_date, str(change["predict_file"] or ""), str(change["predict_file"] or ""), now, now],
                )
                change_count += 1
            for feature in features_by_change.get(change["change_id"], []):
                feature_id = f"pre-feature-{feature['shape_id']}"
                if feature_id in existing_feature_ids:
                    continue
                conn.execute(
                    """INSERT INTO monitoring_change_features (feature_id, change_run_id, feature_index, feature_class, area_sq_m, geometry_wkt, properties_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    [feature_id, change_id, feature["shape_id"], feature["feature_class"], feature["area_sq_m"], feature["geometry_wkt"], json.dumps({"source_shape_id": feature["shape_id"]})],
                )
                existing_feature_ids.add(feature_id)
                feature_count += 1
        return {"locations": location_count, "imagery": imagery_count, "changes": change_count, "features": feature_count}

    result = with_ops_write(write)
    try:
        sync_historical_catalog(locations, mosaics, changes)
    except Exception as exc:
        logger.warning("Historical Fortress catalog mirror failed: %s", type(exc).__name__)
    if not scoped:
        _last_preingest_sync_monotonic = time.monotonic()
    return result


def _configured_root(name: str, default: str) -> Path:
    root = Path(os.environ.get(name, default)).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _artifact_path(value: str | None) -> Path | None:
    if not value:
        return None
    path = Path(value)
    if path.is_file():
        return path
    try:
        from geoint.sdk.core.mosaics_service import resolve_png
        if str(value).startswith(("\\", "//", "/")) or "\\" in str(value):
            return resolve_png(value)
    except Exception:
        pass
    return None


def _imagery_image_path(entry: dict[str, Any]) -> Path | None:
    # The operations row stores the catalog mosaic id for both pre-ingested
    # and live imagery. Resolve that authoritative path first. A location can
    # have many dated files in its ``mosaics`` folder; choosing the first
    # alphabetic PNG there silently compared the requested date with an older
    # image and produced apparently shifted review layers.
    mosaic_id = entry.get("mosaic_id")
    if mosaic_id is not None:
        try:
            catalog_row = catalog_mosaic(int(mosaic_id))
        except (TypeError, ValueError, OSError):
            catalog_row = None
        if catalog_row:
            for value in (
                catalog_row.get("preview_path"),
                catalog_row.get("mosaic_path"),
                catalog_row.get("cog_path"),
            ):
                resolved = _artifact_path(str(value or ""))
                if resolved is not None:
                    return resolved

    root = Path(str(entry.get("artifact_root") or ""))
    if root.is_file():
        return root
    if root.is_dir():
        # Planet runs keep date-scoped tiles in ``root`` and publish the
        # stitched products in the stable sibling ``root.parent/mosaics``
        # directory, matching the historical NAS layout.
        mosaic_dirs = [root.parent / "mosaics", root / "mosaics"]
        candidates = [
            root / "mosaic" / "mosaic.cog.tif",
            root / "mosaic" / "preview.png",
            root / "mosaics" / "mosaic.cog.tif",
            root / "mosaics" / "preview.png",
            root / "preview.png",
        ]
        acquisition_date = str(entry.get("acquisition_date") or "")
        for mosaic_dir in mosaic_dirs:
            dated = []
            if acquisition_date:
                dated.extend(sorted(mosaic_dir.glob(f"*{acquisition_date}*.cog.tif")))
                dated.extend(sorted(mosaic_dir.glob(f"*{acquisition_date}*.png")))
            if dated:
                candidates.extend(dated)
            elif not acquisition_date:
                candidates.extend(sorted(mosaic_dir.glob("*.cog.tif")))
                candidates.extend(sorted(mosaic_dir.glob("*.png")))
        for candidate in candidates:
            if candidate.is_file():
                return candidate
    return _artifact_path(str(entry.get("artifact_root") or ""))


def _planned_tile_count(conn: Any, location_id: int, catalog_row: dict[str, Any], zoom: int) -> int:
    """How many tiles a picture of this place is planned as: the tight rectangle around its polygon, or around its circle."""
    from geoint.sdk.core.planet_adapter import aoi_tiles_around_circle

    polygon = aoi_polygon(_active_aoi(conn, location_id) or {})
    if polygon is not None:
        from geoint.sdk.core.aoi_shapes import tiles_for_polygon

        return len(tiles_for_polygon(polygon, zoom)[1])
    return len(aoi_tiles_around_circle(float(catalog_row["center_lat"]), float(catalog_row["center_lon"]),
                                       float(catalog_row.get("radius_m") or os.environ.get("FORTRESS_DEFAULT_RADIUS_M", "3000")), zoom)[2])


def sync_live_catalog_to_ops(location_ids: set[int] | None = None) -> dict[str, int]:
    """Expose copied live-NAS mosaics to the regular scan worker.

    The sidecar catalog is the source of truth for the live folder, while the
    Fortress operations database is the source of truth for scan state.  A
    copied live mosaic therefore needs one small metadata bridge before a
    manual or scheduled scan can select it as the after image.  This stores
    paths and dates only; image bytes remain on the mounted NAS.
    """
    selected = {int(value) for value in location_ids} if location_ids else None
    locations = {
        int(row["location_id"]): row
        for row in catalog_locations("live")
        if selected is None or int(row["location_id"]) in selected
    }
    mosaics = [
        row for row in catalog_mosaics("live")
        if (selected is None or int(row["location_id"]) in selected)
    ]
    if not locations or not mosaics:
        return {"locations": 0, "imagery": 0}

    def write(conn: Any) -> dict[str, int]:
        location_count = 0
        imagery_count = 0
        aoi_by_location: dict[int, str] = {}
        for location in locations.values():
            if location.get("center_lat") is None or location.get("center_lon") is None:
                continue
            aoi_by_location[int(location["location_id"])] = _upsert_location_and_aoi(
                conn,
                int(location["location_id"]),
                str(location["location_name"]),
                float(location["center_lat"]),
                float(location["center_lon"]),
                float(location.get("radius_m") or os.environ.get("FORTRESS_DEFAULT_RADIUS_M", "3000")),
                "live",
            )
            location_count += 1

        for mosaic in mosaics:
            location_id = int(mosaic["location_id"])
            aoi_id = aoi_by_location.get(location_id)
            if not aoi_id:
                continue
            image_path = Path(str(mosaic.get("preview_path") or mosaic.get("mosaic_path") or ""))
            if not image_path.is_file():
                # Never create an operations row that will produce a browser
                # 404 or a change-detection FileNotFoundError later.
                continue
            acquisition_date = str(mosaic["acquisition_date"])
            mosaic_id = int(mosaic["mosaic_id"])
            imagery_id = f"live-mosaic-{abs(mosaic_id)}"
            try:
                planned_tile_count = _planned_tile_count(conn, location_id, locations[location_id], int(mosaic.get("zoom_level") or 15))
            except (TypeError, ValueError, KeyError):
                planned_tile_count = 0
            existing = conn.execute(
                "SELECT imagery_run_id FROM monitoring_imagery_runs WHERE mosaic_id = ? OR imagery_run_id = ? LIMIT 1",
                [mosaic_id, imagery_id],
            ).fetchone()
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            if existing:
                conn.execute(
                    """UPDATE monitoring_imagery_runs
                          SET location_id = ?, aoi_id = ?, provider = 'live',
                              requested_date = ?, acquisition_date = ?, status = 'completed',
                              zoom_level = ?, tile_count = ?, mosaic_id = ?, artifact_root = ?,
                              manifest_path = ?, completed_at = COALESCE(completed_at, ?)
                        WHERE imagery_run_id = ?""",
                    [
                        location_id, aoi_id, acquisition_date, acquisition_date,
                        int(mosaic.get("zoom_level") or 15), planned_tile_count, mosaic_id,
                        str(image_path), str(image_path), now, str(existing[0]),
                    ],
                )
                continue
            conn.execute(
                """INSERT INTO monitoring_imagery_runs (
                    imagery_run_id, scan_item_id, location_id, aoi_id, provider,
                    requested_date, acquisition_date, acquired_at_utc, status,
                    zoom_level, selected_scene_ids, tile_count, completed_tile_count,
                    mosaic_id, artifact_root, manifest_path, created_at, completed_at
                ) VALUES (?, NULL, ?, ?, 'live', ?, ?, ?, 'completed', ?, '[]', ?, 0, ?, ?, ?, ?, ?)""",
                [
                    imagery_id, location_id, aoi_id, acquisition_date,
                    acquisition_date, now, int(mosaic.get("zoom_level") or 15), planned_tile_count,
                    mosaic_id, str(image_path), str(image_path), now, now,
                ],
            )
            imagery_count += 1
        return {"locations": location_count, "imagery": imagery_count}

    return with_ops_write(write)


def _update_item(item_id: str, **values: Any) -> None:
    if not values:
        return
    columns = ", ".join(f"{key} = ?" for key in values)
    params = list(values.values()) + [item_id]
    with_ops_write(lambda conn: conn.execute(f"UPDATE monitoring_scan_items SET {columns} WHERE item_id = ?", params))


def _set_item_progress(item_id: str, stage: str, progress_percent: float, message: str) -> None:
    """Persist item progress and aggregate it into the parent run.

    This is intentionally a short DuckDB transaction. Planet/network/model
    work never runs while this write is open, so the status endpoint can read
    progress continuously without competing with the long-running scan.
    """
    bounded = max(0.0, min(100.0, float(progress_percent)))

    def write(conn: Any) -> None:
        row = conn.execute(
            "SELECT run_id FROM monitoring_scan_items WHERE item_id = ?",
            [item_id],
        ).fetchone()
        if not row:
            return
        run_id = row[0]
        conn.execute(
            "UPDATE monitoring_scan_items SET stage = ?, progress_percent = ?, message = ? WHERE item_id = ?",
            [stage, bounded, message, item_id],
        )
        aggregate = conn.execute(
            "SELECT COALESCE(AVG(progress_percent), 0) FROM monitoring_scan_items WHERE run_id = ?",
            [run_id],
        ).fetchone()[0]
        location = conn.execute(
            """SELECT l.location_name
                 FROM monitoring_scan_items i
                 JOIN monitoring_locations l ON l.location_id = i.location_id
                WHERE i.item_id = ?""",
            [item_id],
        ).fetchone()
        conn.execute(
            """UPDATE monitoring_scan_runs
                  SET stage = ?, progress_percent = ?, current_item_id = ?,
                      current_location_name = ?, current_message = ?
                WHERE run_id = ?""",
            [stage, float(aggregate or 0), item_id, location[0] if location else None, message, run_id],
        )

    with_ops_write(write)
    _log_stage(item_id, stage, message)


_stage_log_ready = False


def _log_stage(item_id: str, stage: str, message: str) -> None:
    """Remember when an item entered a stage (for the timings report). Best effort: this must never be able to break or stop a scan,
    so it runs in its own write, creates its table if a start-up race got here first, and swallows every error."""
    global _stage_log_ready

    def write(conn: Any) -> None:
        if not _stage_log_ready:
            conn.execute("""CREATE TABLE IF NOT EXISTS monitoring_scan_stage_log (item_id VARCHAR NOT NULL, run_id VARCHAR NOT NULL, seq INTEGER NOT NULL,
                            stage VARCHAR NOT NULL, message VARCHAR, entered_at_utc TIMESTAMP NOT NULL, PRIMARY KEY (item_id, seq))""")
        row = conn.execute("SELECT run_id FROM monitoring_scan_items WHERE item_id = ?", [item_id]).fetchone()
        if not row:
            return
        last = conn.execute("SELECT seq, stage FROM monitoring_scan_stage_log WHERE item_id = ? ORDER BY seq DESC LIMIT 1", [item_id]).fetchone()
        if last and last[1] == stage:
            return
        conn.execute("INSERT INTO monitoring_scan_stage_log (item_id, run_id, seq, stage, message, entered_at_utc) VALUES (?, ?, ?, ?, ?, ?)",
                     [item_id, row[0], (int(last[0]) + 1) if last else 1, stage, (message or "")[:300], datetime.now(timezone.utc).replace(tzinfo=None)])

    try:
        with_ops_write(write)
        _stage_log_ready = True
    except Exception:  # noqa: BLE001
        logger.debug("Could not record the stage time of %s", item_id, exc_info=True)


def run_timings(run_id: str) -> dict[str, Any] | None:
    """Where the time of a scan run went: per place and per stage (searching, downloading the before / after pictures, change detection ...).

    A stage lasts from the moment a place enters it until it enters the next one (or finishes). Times are UTC."""
    def read(conn: Any) -> Any:
        run = conn.execute(
            """SELECT run_id, status, logical_local_date, compare_two_dates, requested_before_date, requested_after_date, total_locations,
                      started_at_utc, finished_at_utc, succeeded_locations, failed_locations, skipped_locations, baseline_missing_locations, alert_count
                 FROM monitoring_scan_runs WHERE run_id = ?""", [run_id]).fetchone()
        if not run:
            return None
        items = conn.execute(
            """SELECT i.item_id, COALESCE(l.location_name, CAST(i.location_id AS VARCHAR)), i.status, i.started_at_utc, i.finished_at_utc, i.error_message
                 FROM monitoring_scan_items i LEFT JOIN monitoring_locations l ON l.location_id = i.location_id
                WHERE i.run_id = ? ORDER BY i.started_at_utc NULLS LAST, i.item_id""", [run_id]).fetchall()
        try:
            log = conn.execute("SELECT item_id, seq, stage, message, entered_at_utc FROM monitoring_scan_stage_log WHERE run_id = ? ORDER BY item_id, seq", [run_id]).fetchall()
        except Exception:  # noqa: BLE001 - runs from before the timing log existed simply have no stage rows
            log = []
        return run, items, log

    data = with_ops_read(read)
    if data is None:
        return None
    run, items, log = data
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    iso = lambda value: value.isoformat(timespec="seconds") if value else None                  # noqa: E731
    by_item: dict[str, list[Any]] = {}
    for row in log:
        by_item.setdefault(str(row[0]), []).append(row)
    totals: dict[str, dict[str, float]] = {}
    places = []
    for item_id, name, status, started, finished, error in items:
        rows = by_item.get(str(item_id), [])
        end = finished or (now if started and status in {"running", "queued"} else None)
        stages = []
        for index, (_, _, stage, message, entered) in enumerate(rows):
            stop = rows[index + 1][4] if index + 1 < len(rows) else end
            seconds = max(0.0, (stop - entered).total_seconds()) if stop else 0.0
            key = stage
            if stage == "downloading":
                key = "downloading_before" if "before" in str(message or "").lower()[:24] else "downloading_after"
            stages.append({"stage": key, "entered_at_utc": iso(entered), "seconds": round(seconds, 1)})
            if stage not in {"completed", "failed", "skipped", "cancelled", "baseline_missing"}:
                total = totals.setdefault(key, {"seconds": 0.0, "count": 0.0, "max": 0.0})
                total["seconds"] += seconds
                total["count"] += 1
                total["max"] = max(total["max"], seconds)
        places.append({"item_id": str(item_id), "place": name, "status": status, "started_at_utc": iso(started), "finished_at_utc": iso(finished),
                       "seconds": round((end - started).total_seconds(), 1) if started and end else None, "error": error, "stages": stages})
    run_start, run_end = run[7], run[8]
    seconds = round(((run_end or now) - run_start).total_seconds(), 1) if run_start else None
    return {
        "run": {"run_id": run[0], "status": run[1], "logical_date": str(run[2]), "compare_two_dates": bool(run[3]), "before_date": str(run[4]) if run[4] else None, "after_date": str(run[5]) if run[5] else None,
                "places": run[6], "completed": run[9], "failed": run[10], "skipped": run[11], "baseline_missing": run[12], "alerts": run[13],
                "started_at_utc": iso(run_start), "finished_at_utc": iso(run_end), "seconds": seconds},
        "stages": {key: {"seconds": round(v["seconds"], 1), "count": int(v["count"]), "average_seconds": round(v["seconds"] / v["count"], 1) if v["count"] else 0.0, "longest_seconds": round(v["max"], 1)} for key, v in sorted(totals.items())},
        "places": places,
    }


def _scan_work_progress(local_percent: float) -> float:
    """Map one worker's progress directly onto the full run scale.

    Daily scans use the indexed operations database directly, so there is no
    catalog-synchronization phase to reserve at the beginning of the run.
    """
    bounded = max(0.0, min(100.0, float(local_percent)))
    return bounded


def _update_run(run_id: str, **values: Any) -> None:
    if not values:
        return
    columns = ", ".join(f"{key} = ?" for key in values)
    with_ops_write(lambda conn: conn.execute(f"UPDATE monitoring_scan_runs SET {columns} WHERE run_id = ?", [*values.values(), run_id]))


def _find_baseline(conn: Any, location_id: int, aoi_id: str, after_date: str) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT imagery_run_id, acquisition_date, artifact_root, manifest_path, provider, mosaic_id
           FROM monitoring_imagery_runs
          WHERE location_id = ? AND status = 'completed'
            AND acquisition_date < ?
          ORDER BY CASE WHEN aoi_id = ? THEN 0 ELSE 1 END,
                   acquisition_date DESC, created_at DESC LIMIT 1""",
        [location_id, after_date, aoi_id],
    ).fetchone()
    if not row:
        return None
    return {"imagery_run_id": row[0], "acquisition_date": str(row[1]), "artifact_root": row[2], "manifest_path": row[3], "provider": row[4], "mosaic_id": row[5]}


def _find_consecutive_baseline(conn: Any, location_id: int, aoi_id: str, after_date: str) -> dict[str, Any] | None:
    """Return only the image from the immediately preceding calendar day.

    Automatic daily change detection is intentionally strict: a late or
    missing day must not be silently replaced by an older image because that
    would turn a multi-day comparison into a false daily alert.
    """
    try:
        previous_date = date.fromisoformat(str(after_date)[:10]) - timedelta(days=1)
    except ValueError:
        return None
    row = conn.execute(
        """SELECT imagery_run_id, acquisition_date, artifact_root, manifest_path, provider, mosaic_id
             FROM monitoring_imagery_runs
            WHERE location_id = ? AND aoi_id = ? AND status = 'completed'
              AND acquisition_date = ?
            ORDER BY created_at DESC LIMIT 1""",
        [location_id, aoi_id, previous_date.isoformat()],
    ).fetchone()
    if not row:
        return None
    return {"imagery_run_id": row[0], "acquisition_date": str(row[1]), "artifact_root": row[2], "manifest_path": row[3], "provider": row[4], "mosaic_id": row[5]}


def _run_change_detection(
    item: dict[str, Any],
    config: dict[str, Any],
    before: dict[str, Any],
    after: dict[str, Any],
    check_control: Callable[[], None] | None = None,
) -> dict[str, Any]:
    before_path = _imagery_image_path(before)
    after_path = _imagery_image_path(after)
    if before_path is None or after_path is None:
        raise FileNotFoundError("Baseline or after imagery is not available as a local artifact")
    output_root = _configured_root("FORTRESS_CHANGE_OUTPUT_ROOT", "/app/fortress/change-outputs")
    change_id = new_id()
    output_dir = output_root / _safe_name(str(item["location_id"])) / str(after["acquisition_date"]) / change_id
    base = os.environ.get("GEOINT_CHANGE_DETECTION_URL", "http://127.0.0.1:8000").rstrip("/")
    if "/predict_paths/" in base:
        base = base.split("/predict_paths/", 1)[0]
    cd_config = ChangeDetectionConfig(
        service_url=f"{base}/predict_paths/{config['change_model']}",
        # The assistant adapter appends request_id to this parent, producing
        # the same isolated output layout as a chatbot query.
        output_dir=str(output_dir.parent),
        generate_outputs=True,
        request_timeout_s=float(os.environ.get("FORTRESS_CHANGE_REQUEST_TIMEOUT_S", os.environ.get("CD_REQUEST_TIMEOUT_S", "1800"))),
        threshold=float(config["change_threshold"]) if config.get("change_threshold") is not None else None,
    )
    if check_control:
        check_control()
    try:
        result = run_chatbot_change_detection(
            cd_config,
            {
                "location_id": item.get("location_id"),
                "location_name": item.get("location_name"),
                "mosaic_path": str(before_path),
                "acquisition_date": str(before["acquisition_date"]),
            },
            {
                "location_id": item.get("location_id"),
                "location_name": item.get("location_name"),
                "mosaic_path": str(after_path),
                "acquisition_date": str(after["acquisition_date"]),
            },
            change_id,
            control_action=lambda: _control_action(str(item["run_id"])),
        )
    except ChangeDetectionCancelled:
        if check_control:
            check_control()
        raise
    if check_control:
        check_control()
    # A polygon place is judged inside its own shape: cut the result to the polygon before anything is stored or alerted on (see clip.py).
    aoi = with_ops_read(lambda conn: _aoi_of_item(conn, item))
    polygon = aoi_polygon(aoi) if aoi else None
    if polygon is not None:
        from geoint.sdk.core import clip

        clip.clip_result(result, polygon)
    result["change_run_id"] = change_id
    # Keep the aliases used by the Fortress persistence/alert code while the
    # underlying request and output generation are now owned by the chatbot
    # adapter above.
    result["area_changed"] = result.get("area_change_sq_m")
    # The chatbot presents the GeoJSON's valid-area percentage (after cloud
    # exclusion), not the whole-frame percentage. Keep Fortress alerts and DB
    # summaries numerically identical to that response.
    result["changed_area_pct"] = (
        (result.get("geojson_stats") or {}).get("change_percentage_valid_area")
        if (result.get("geojson_stats") or {}).get("change_percentage_valid_area") is not None
        else result.get("change_percentage")
    )
    result["total_area"] = (
        float(result["total_area_sq_km"]) * 1_000_000
        if result.get("total_area_sq_km") is not None else None
    )
    result["polygon_count"] = (result.get("geojson_stats") or {}).get("feature_count")
    return result


def _find_requested_imagery(
    conn: Any,
    location_id: int,
    aoi_id: str,
    requested_date: str,
    *,
    exact: bool,
) -> dict[str, Any] | None:
    """Resolve one indexed image without silently substituting another date."""
    operator = "=" if exact else "<="
    order = "ASC" if exact else "DESC"
    row = conn.execute(
        f"""SELECT imagery_run_id, acquisition_date, requested_date, artifact_root,
                       manifest_path, provider, mosaic_id
                  FROM monitoring_imagery_runs
                 WHERE location_id = ? AND aoi_id = ? AND status = 'completed'
                   AND acquisition_date {operator} ?
                 ORDER BY acquisition_date {order}, created_at DESC LIMIT 1""",
        [location_id, aoi_id, requested_date],
    ).fetchone()
    if not row:
        return None
    return {
        "imagery_run_id": row[0],
        "acquisition_date": str(row[1]),
        "requested_date": str(row[2]) if row[2] else None,
        "artifact_root": row[3],
        "manifest_path": row[4],
        "provider": row[5],
        "mosaic_id": row[6],
    }


def _is_operation_run(run_id: str) -> bool:
    """A run queued by a scan operation (border / region / places / coordinates): it reports its alerts in one e-mail at the end."""
    try:
        row = with_ops_read(lambda conn: conn.execute("SELECT config_id FROM monitoring_scan_runs WHERE run_id = ?", [run_id]).fetchone())
    except Exception:  # noqa: BLE001
        return False
    return bool(row and str(row[0] or "").startswith("operation:"))


def _run_sends_email(run_id: str) -> bool:
    """Whether this run's alerts are e-mailed (default yes; a run queued with e-mails off only creates the in-app alerts)."""
    try:
        row = with_ops_read(lambda conn: conn.execute("SELECT email_alerts FROM monitoring_scan_runs WHERE run_id = ?", [run_id]).fetchone())
    except Exception:  # noqa: BLE001
        return True
    return True if not row or row[0] is None else bool(row[0])


def _border_group(location_id: int, run_id: str | None = None) -> str | None:
    """The region folder (below the border picture root) for a border block, or ``None`` for a monitored place.

    1. A block that already has pictures keeps saving into the same folder: the same border is never split in two.
    2. Otherwise the folder of the region the operation scans (``roots.region_folder``): state + country, or the operation's own folder for a
       border drawn by two clicked points.
    """
    if not roots.is_border_location(location_id):
        return None
    try:
        root = str(roots.border_root().resolve())
        existing = with_ops_read(lambda conn: conn.execute(
            "SELECT artifact_root FROM monitoring_imagery_runs WHERE location_id = ? AND artifact_root LIKE ? LIMIT 1", [int(location_id), root + "/%"]).fetchone())
        if existing:
            region = roots.region_of_path(existing[0])
            if region:
                return region
        row = None
        if run_id:
            row = with_ops_read(lambda conn: conn.execute(
                """SELECT o.params_json, o.name, o.operation_id FROM monitoring_scan_runs r JOIN fortress_operations o
                     ON r.config_id LIKE 'operation:%' AND split_part(r.config_id, ':', 2) = o.operation_id WHERE r.run_id = ?""", [str(run_id)]).fetchone())
        if not row:
            row = with_ops_read(lambda conn: conn.execute(
                """SELECT o.params_json, o.name, o.operation_id FROM fortress_operation_tile_runs t JOIN fortress_operations o USING (operation_id)
                    WHERE t.location_id = ? ORDER BY o.created_at DESC LIMIT 1""", [int(location_id)]).fetchone())
    except Exception:  # noqa: BLE001 - no operation tables yet
        row = None
    return roots.region_folder(row[0], row[1], row[2]) if row else roots.UNASSIGNED_GROUP


def _border_block_tiles(location_id: int, run_id: str | None = None) -> list[tuple[int, int]] | None:
    """The exact zoom-15 tiles to download for a border-corridor block, or ``None`` for any other place.

    An operation stores the corridor tiles of each of its blocks: only those are downloaded, stitched and compared (a block is a 6 x 6 square, but
    the corridor strip covers only part of it). Without stored tiles (a region operation, or an operation of an older version) it is the whole square."""
    if not roots.is_border_location(location_id):
        return None
    row = with_ops_read(lambda conn: conn.execute("SELECT blk_t, blk_x, blk_y FROM fortress_border_blocks WHERE location_id = ?", [int(location_id)]).fetchone())
    if not row or row[0] is None:
        return None
    if run_id:
        try:
            exact = with_ops_read(lambda conn: conn.execute(
                """SELECT t.y, t.x_first, t.x_last FROM fortress_operation_tile_runs t
                     JOIN monitoring_scan_runs r ON r.config_id LIKE 'operation:%' AND split_part(r.config_id, ':', 2) = t.operation_id
                    WHERE r.run_id = ? AND t.location_id = ? ORDER BY t.y, t.x_first""", [str(run_id), int(location_id)]).fetchall())
        except Exception:  # noqa: BLE001 - the table does not exist before the first border operation is made
            exact = []
        if exact:
            return [(x, int(y)) for y, a, b in exact for x in range(int(a), int(b) + 1)]
    size, bx, by = int(row[0]), int(row[1]), int(row[2])
    return [(x, y) for y in range(by * size, (by + 1) * size) for x in range(bx * size, (bx + 1) * size)]


def _mark_imagery_failed(imagery_id: str, exc: BaseException) -> None:
    """A download that stopped with an error is recorded as failed (with the reason), never left as "searching"."""
    try:
        with_ops_write(lambda conn: conn.execute(
            "UPDATE monitoring_imagery_runs SET status = 'failed', error_code = ?, error_message = ?, completed_at = ? WHERE imagery_run_id = ? AND status = 'searching'",
            [str(getattr(exc, "code", "") or type(exc).__name__)[:60], str(exc)[:1000], datetime.now(timezone.utc).replace(tzinfo=None), imagery_id]))
    except Exception:  # noqa: BLE001 - the original error is what matters
        logger.exception("Could not mark imagery run %s as failed", imagery_id)


def _acquire_requested_imagery(
    item: dict[str, Any],
    config: dict[str, Any],
    location: dict[str, Any],
    requested_date: date,
    label: str,
    check_control: Callable[[], None] | None = None,
) -> dict[str, Any] | None:
    """Acquire one missing date using the same Planet/NAS layout as daily scans.

    Indexed NAS imagery is resolved by the caller before this function is
    entered.  This function therefore only runs for a genuinely missing
    requested date and records the resulting imagery row atomically after the
    download completes.
    """
    if check_control:
        check_control()
    api_key = os.environ.get("FORTRESS_PLANET_API_KEY", "").strip()
    if not api_key:
        return None
    imagery_id = new_id()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with_ops_write(lambda conn: conn.execute(
        """INSERT INTO monitoring_imagery_runs (
               imagery_run_id, scan_item_id, location_id, aoi_id, provider,
               requested_date, status, zoom_level, artifact_root, manifest_path,
               created_at
           ) VALUES (?, ?, ?, ?, 'planet', ?, 'searching', ?, '', '', ?)""",
        [imagery_id, item["item_id"], item["location_id"], location["aoi_id"], requested_date, config["planet_zoom_level"], now],
    ))
    download_progress = 20 if label == "after" else 74
    _set_item_progress(item["item_id"], "downloading", _scan_work_progress(download_progress), f"Acquiring {label} imagery for {location['location_name']}")
    try:
        result = download_scene(
            api_key=api_key,
            requested_date=requested_date,
            latitude=location["center_lat"],
            longitude=location["center_lon"],
            radius_m=location["radius_m"],
            zoom=config["planet_zoom_level"],
            output_root=roots.download_root(location["location_id"], _border_group(location["location_id"], item.get("run_id"))),
            tiles_override=_border_block_tiles(location["location_id"], item.get("run_id")) if int(config["planet_zoom_level"]) == 15 else None,
            aoi_polygon=aoi_polygon(location),
            location_key=location["location_key"],
            location_name=location["location_name"],
            imagery_run_id=imagery_id,
            location_id=int(location["location_id"]),
            # Daily scans are exact-day only. A missing current-day scene is
            # recorded as no_data and retried later by the scheduler; it must
            # never become a previous-day after-image.
            lookback_days=0,
            max_cloud_percent=config["max_scene_cloud_percent"],
            min_tile_coverage_percent=config["min_tile_coverage_percent"],
            tile_workers=int(os.environ.get("FORTRESS_PLANET_TILE_WORKERS", "16")),
            log=lambda message: logger.info("fortress item=%s %s", item["item_id"], message),
            check_control=check_control,
        )
    except ScanControlStop as exc:
        with_ops_write(lambda conn: conn.execute(
            """UPDATE monitoring_imagery_runs
                  SET status = 'cancelled', error_code = ?, error_message = ?, completed_at = ?
                WHERE imagery_run_id = ?""",
            [f"scan_{exc.action}", str(exc), datetime.now(timezone.utc).replace(tzinfo=None), imagery_id],
        ))
        raise
    except RuntimeError as exc:
        if "No PSScene candidates" in str(exc) or "No requested tile is covered" in str(exc):
            with_ops_write(lambda conn: conn.execute(
                """UPDATE monitoring_imagery_runs
                      SET status = 'no_data', error_code = 'data_unavailable',
                          error_message = ?, completed_at = ?
                    WHERE imagery_run_id = ?""",
                [str(exc)[:1000], datetime.now(timezone.utc).replace(tzinfo=None), imagery_id],
            ))
            return None
        _mark_imagery_failed(imagery_id, exc)
        raise
    except Exception as exc:  # noqa: BLE001 - a storage or network error must not leave the picture record "searching" for ever
        _mark_imagery_failed(imagery_id, exc)
        raise

    tile_results = list(result.pop("tile_results", []) or [])

    def complete_imagery(conn: Any) -> None:
        conn.execute(
            """UPDATE monitoring_imagery_runs
                  SET status = 'completed', acquisition_date = ?,
                      acquired_at_utc = ?, selected_scene_ids = ?, tile_count = ?,
                      completed_tile_count = ?, failed_tile_count = ?,
                      cloud_percent = ?, coverage_percent = ?, artifact_root = ?,
                      manifest_path = ?, completed_at = ?
                WHERE imagery_run_id = ?""",
            [
                result["acquisition_date"], now, json.dumps(result["selected_scene_ids"]),
                result["tile_count"], result["completed_tile_count"],
                result["failed_tile_count"], result["cloud_percent"],
                result["coverage_percent"], result["artifact_root"],
                result["manifest_path"], datetime.now(timezone.utc).replace(tzinfo=None),
                imagery_id,
            ],
        )
        # One batch for all tiles of the picture (a block has up to a few hundred): the database lock is held once, not once per tile.
        tile_rows = [
            [
                new_id(), imagery_id, int(tile["z"]), int(tile["x"]), int(tile["y"]),
                tile.get("scene_id"), _planet_timestamp(tile.get("acquired")),
                tile.get("cloud_percent"), tile.get("coverage_percent"),
                tile.get("status") or "unknown", tile.get("file"), tile.get("sha256"),
                tile.get("http_status"), tile.get("error"),
            ]
            for tile in tile_results
        ]
        if tile_rows:
            conn.executemany(
                """INSERT INTO monitoring_imagery_tiles (
                       imagery_tile_id, imagery_run_id, z, x, y, scene_id,
                       acquired_at_utc, cloud_percent, coverage_percent,
                       status, file_path, sha256, http_status, error_message
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (imagery_run_id, z, x, y) DO UPDATE SET
                       scene_id = excluded.scene_id,
                       acquired_at_utc = excluded.acquired_at_utc,
                       cloud_percent = excluded.cloud_percent,
                       coverage_percent = excluded.coverage_percent,
                       status = excluded.status,
                       file_path = excluded.file_path,
                       sha256 = excluded.sha256,
                       http_status = excluded.http_status,
                       error_message = excluded.error_message""",
                tile_rows,
            )

    with_ops_write(complete_imagery)
    acquired = {
        **result,
        "imagery_run_id": imagery_id,
        "acquisition_date": result["acquisition_date"],
        "requested_date": requested_date.isoformat(),
        "artifact_root": result["artifact_root"],
        "manifest_path": result["manifest_path"],
        "provider": "planet",
    }
    if roots.is_border_location(int(location["location_id"])):
        # A border-corridor block is not a place: its pictures stay in the scan's own tables and in the border image folder. They are never
        # registered in the shared catalog, so they do not appear on the map, in the Mosaic Timeline or in any list of locations.
        return acquired
    try:
        mosaic_id = register_live_mosaic(location=location, result=result, imagery_run_id=imagery_id)
        with_ops_write(lambda conn: conn.execute(
            "UPDATE monitoring_imagery_runs SET mosaic_id = ? WHERE imagery_run_id = ?",
            [mosaic_id, imagery_id],
        ))
        acquired["mosaic_id"] = mosaic_id
    except Exception:
        logger.exception("Could not register live mosaic %s in the live catalog", imagery_id)
    return acquired


def _change_feature_rows(change: dict[str, Any], change_run_id: str) -> list[dict[str, Any]]:
    """Normalize the CD service's inline GeoJSON into DB-owned feature rows."""
    geojson = change.get("geojson")
    if not isinstance(geojson, dict):
        return []
    features = geojson.get("features")
    if not isinstance(features, list):
        return []
    try:
        from shapely.geometry import shape
    except Exception:
        logger.exception("Shapely is unavailable; change geometry cannot be persisted")
        return []
    rows: list[dict[str, Any]] = []
    for index, feature in enumerate(features, start=1):
        if not isinstance(feature, dict) or not isinstance(feature.get("geometry"), dict):
            continue
        try:
            geometry_wkt = shape(feature["geometry"]).wkt
        except Exception:
            logger.warning("Skipping invalid CD geometry for %s feature %s", change_run_id, index)
            continue
        properties = feature.get("properties")
        properties = properties if isinstance(properties, dict) else {}
        area_sq_m = float(properties.get("changed_area_sqm") or properties.get("area_sq_m") or 0)
        rows.append({
            "feature_id": f"{change_run_id}:feature:{index}",
            "feature_index": index,
            "feature_class": properties.get("feature_class") or "change",
            "area_sq_m": area_sq_m,
            "geometry_wkt": geometry_wkt,
            "properties_json": json.dumps(properties, default=str),
        })
    return rows


def _safe_name(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in value)[:120] or "location"


def _fortress_change_zip(output_root: str | None, change_run_id: str, location_name: str, before_date: str | None, after_date: str | None, changed_area: float, changed_percent: float) -> bytes | None:
    """Build the same filtered review bundle exposed by the download endpoint."""
    return build_fortress_change_zip(
        output_root,
        allowed_root=_configured_root("FORTRESS_CHANGE_OUTPUT_ROOT", "/app/fortress/change-outputs"),
        change_run_id=change_run_id,
        location_name=location_name,
        location_id=None,
        before_date=before_date,
        after_date=after_date,
        total_area_sq_m=None,
        changed_area_sq_m=changed_area,
        changed_area_percent=changed_percent,
        changed_feature_count=None,
    )


class _SkipCatalog(Exception):
    """Internal: this result is not registered in the shared catalog (a border-corridor block)."""


IN_SUMMARY = "in_run_summary"               # an operation run sends ONE e-mail for the whole run, not one per block: the alert waits for it
EMAIL_OFF = "email_off_for_this_run"       # the run was queued with e-mails off: the alert is in the app only and is never e-mailed later


def _send_fortress_alert(
    change_run_id: str,
    location_id: int,
    location_name: str,
    changed_percent: float,
    changed_area: float,
    feature_count: int,
    total_area_sq_m: float,
    before_date: str | None,
    after_date: str | None,
    config: dict[str, Any],
    output_root: str | None = None,
    include_attachment: bool = False,
    send_email: bool = True,
    defer_email: bool = False,
) -> bool:
    """Create the in-app and email alert when the saved rules are met. ``send_email=False``: the in-app alert only (the run was queued with e-mails off).
    ``defer_email=True``: the in-app alert only, now; the e-mail is the run's single summary (see ``send_run_summary_email``)."""
    if not config.get("alert_enabled", True) or changed_area <= 0:
        return False
    percent_threshold = float(config.get("min_changed_area_percent") or 0)
    # 500 m² is a hard operational floor. A percentage rule may narrow the
    # alert further, but it must never promote a smaller changed area.
    minimum_area_sq_m = max(500.0, float(os.environ.get("GEOINT_MIN_ALERT_AREA_SQ_M", "500")))
    if changed_area < minimum_area_sq_m:
        return False
    area_threshold = max(minimum_area_sq_m, float(config.get("min_changed_area_sq_m") or 0))
    # A zero threshold disables that gate. When both are configured, either
    # condition may promote a non-zero change to an alert.
    if percent_threshold > 0 or area_threshold > 0:
        percent_met = percent_threshold > 0 and changed_percent >= percent_threshold
        area_met = area_threshold > 0 and changed_area >= area_threshold
        if not (percent_met or area_met):
            return False
    try:
        to_recipients, cc_recipients = configured_alert_recipient_groups()
    except Exception:
        logger.exception("Could not read shared Alert Email Configuration")
        to_recipients = [item.strip() for item in os.environ.get("GEOINT_ALERT_TO_EMAILS", "").split(",") if item.strip()]
        cc_recipients = []
    recipients = [*to_recipients, *cc_recipients]
    public_base_url = (
        os.environ.get("FORTRESS_PUBLIC_BASE_URL")
        or os.environ.get("GEOINT_PUBLIC_BASE_URL")
        or ""
    ).strip().rstrip("/")
    review_query = urlencode({
        "changeRun": change_run_id,
        "location": location_id,
        "locationName": location_name,
        "beforeDate": before_date or "",
        "afterDate": after_date or "",
    })
    deep_link = f"/?{review_query}"
    review_url = f"{public_base_url}/?{review_query}" if public_base_url else deep_link
    alert_id = new_id()
    def insert_alert(conn: Any) -> tuple[bool, str | None, bool]:
        result = conn.execute(
            """INSERT INTO monitoring_alerts (alert_id, change_run_id, location_id, severity, rule_version, deep_link, email_to, created_at)
               VALUES (?, ?, ?, ?, 'v1', ?, ?, ?) ON CONFLICT(change_run_id, rule_version) DO NOTHING RETURNING alert_id""",
            [alert_id, change_run_id, location_id, "significant" if changed_percent >= 5 else "notable" if changed_percent >= 1 else "minor", deep_link, ",".join(recipients), datetime.now(timezone.utc).replace(tzinfo=None)],
        )
        inserted_row = result.fetchone()
        if inserted_row is not None:
            return True, str(inserted_row[0]), False
        existing = conn.execute(
            "SELECT alert_id, email_sent FROM monitoring_alerts WHERE change_run_id = ? AND rule_version = 'v1' LIMIT 1",
            [change_run_id],
        ).fetchone()
        if existing is None:
            return False, None, False
        # A previous SMTP attempt may have failed after the in-app alert was
        # committed.  Reuse that alert row and retry delivery instead of
        # silently treating the existing row as a completed send.
        return False, str(existing[0]), bool(existing[1])

    inserted, alert_id, already_sent = with_ops_write(insert_alert)
    if already_sent:
        return True
    if not alert_id:
        return False
    if inserted:
        try:
            create_fortress_alert_record(
                change_run_id=change_run_id,
                location_id=location_id,
                location_name=location_name,
                before_date=before_date,
                after_date=after_date,
                total_area_sq_m=total_area_sq_m,
                changed_area_sq_m=changed_area,
                changed_area_percent=changed_percent,
                deep_link=deep_link,
            )
        except Exception:
            logger.exception("Could not mirror Fortress alert %s into the alert bell", change_run_id)
    if not send_email or defer_email:
        marker = EMAIL_OFF if not send_email else IN_SUMMARY
        with_ops_write(lambda conn: conn.execute("UPDATE monitoring_alerts SET email_error = ? WHERE alert_id = ?", [marker, alert_id]))
        _mirror_alert_delivery(change_run_id, email_sent=False, email_error=marker)
        return True
    if not recipients:
        _mirror_alert_delivery(change_run_id, email_sent=False, email_error="no_recipients")
        return True
    if not os.environ.get("GEOINT_SMTP_HOST") or not os.environ.get("GEOINT_SMTP_USERNAME"):
        _mirror_alert_delivery(change_run_id, email_sent=False, email_error="smtp_not_configured")
        return True
    review_url = deep_link
    download_url = f"{public_base_url}/fortress/change-runs/{change_run_id}/download?{urlencode({'locationName': location_name, 'beforeDate': before_date or '', 'afterDate': after_date or ''})}"
    severity = "Significant" if changed_percent >= 5 else "Notable" if changed_percent >= 1 else "Minor"
    try:
        detected_timezone = ZoneInfo(os.environ.get("FORTRESS_TIMEZONE", "Asia/Kolkata"))
    except Exception:
        detected_timezone = timezone.utc
    table_rows = [
        ("Border block" if location_name.startswith(BORDER_ALERT_PREFIX) else "Region", location_name),
        ("Detected at", f"{dmy_time(datetime.now(timezone.utc).astimezone(detected_timezone))} {detected_timezone.key}"),
        ("Before date", dmy(before_date, "—")),
        ("After date", dmy(after_date, "—")),
        ("Total area", f"{total_area_sq_m / 1_000_000:.4f} km²"),
        ("Changed area", f"{changed_area / 1_000_000:.4f} km²"),
        ("Change", f"{changed_percent:.2f}%"),
        ("Change Detection", severity),
    ]
    plain_table = "\n".join(f"{label}: {value}" for label, value in table_rows)
    message = EmailMessage()
    message["Subject"] = f"[Change Detection] · {severity} · {location_name}"
    message["From"] = os.environ["GEOINT_SMTP_USERNAME"]
    message["To"] = ", ".join(to_recipients)
    if cc_recipients:
        message["Cc"] = ", ".join(cc_recipients)
    message.set_content(
        f"Change Detection · {severity}\n\n"
        f"{plain_table}\n\n"
        f"Click on this link to visualize the changes:\n{review_url}\n\n"
        f"Click this link to download the file:\n{download_url}\n"
    )
    html_rows = "".join(
        f"<tr><td style='padding:6px 16px 6px 0;color:#6b7280'>{html_escape(label)}</td>"
        f"<td style='padding:6px 0;font-weight:600'>{html_escape(value)}</td></tr>"
        for label, value in table_rows
    )
    message.add_alternative(
        f"<html><body style='font-family:Arial,sans-serif;color:#111827;line-height:1.45'>"
        f"<h3 style='margin:0 0 14px'>Change Detection · {html_escape(severity)}</h3>"
        f"<table style='border-collapse:collapse;margin-bottom:18px'>{html_rows}</table>"
        f"<p style='margin:10px 0'><strong>Click on this link to visualize the changes:</strong><br>"
        f"<a href='{html_escape(review_url, quote=True)}'>Open before/after review</a></p>"
        f"<p style='margin:10px 0'><strong>Click this link to download the file:</strong><br>"
        f"<a href='{html_escape(download_url, quote=True)}'>Download ZIP report</a></p>"
        f"</body></html>",
        subtype="html",
    )
    zip_bytes = (
        _fortress_change_zip(output_root, change_run_id, location_name, before_date, after_date, changed_area, changed_percent)
        if include_attachment else None
    )
    max_attachment_bytes = int(os.environ.get("FORTRESS_ALERT_EMAIL_MAX_ATTACHMENT_BYTES", str(8 * 1024 * 1024)))
    if zip_bytes and len(zip_bytes) <= max_attachment_bytes:
        message.add_attachment(zip_bytes, maintype="application", subtype="zip", filename=change_bundle_filename(change_run_id, location_name, before_date, after_date))
    elif zip_bytes:
        logger.info(
            "Fortress alert bundle is %s bytes; sending the public ZIP link without an attachment",
            len(zip_bytes),
        )
    try:
        port = int(os.environ.get("GEOINT_SMTP_PORT", "587"))
        tls_enabled = os.environ.get("GEOINT_SMTP_USE_TLS", "true").lower() not in {"0", "false", "no"}
        # Gmail and other providers use implicit TLS on port 465.  Calling
        # STARTTLS on a plain SMTP socket there makes the server disconnect;
        # preserve STARTTLS for 587 and select SMTP_SSL for implicit TLS.
        implicit_tls = os.environ.get("GEOINT_SMTP_USE_SSL", "").lower() in {"1", "true", "yes"} or (port == 465 and tls_enabled)
        smtp_client = smtplib.SMTP_SSL if implicit_tls else smtplib.SMTP
        last_error: Exception | None = None
        # The lock prevents concurrent worker logins from being disconnected
        # by the relay.  Reconnect with bounded backoff for transient relay
        # disconnects; the message is rebuilt once and never held in a shared
        # SMTP session.
        with _FORTRESS_SMTP_LOCK:
            for attempt in range(3):
                try:
                    with smtp_client(os.environ["GEOINT_SMTP_HOST"], port, timeout=30) as server:
                        if tls_enabled and not implicit_tls:
                            server.starttls()
                        server.login(os.environ["GEOINT_SMTP_USERNAME"], os.environ.get("GEOINT_SMTP_PASSWORD", ""))
                        server.send_message(message)
                    last_error = None
                    break
                except Exception as exc:
                    last_error = exc
                    if attempt < 2:
                        time.sleep(1.5 * (attempt + 1))
        if last_error is not None:
            raise last_error
        with_ops_write(lambda conn: conn.execute("UPDATE monitoring_alerts SET email_sent = true, email_error = NULL WHERE alert_id = ?", [alert_id]))
        _mirror_alert_delivery(change_run_id, email_sent=True)
    except Exception as exc:
        logger.warning(
            "Fortress alert email failed after retries: %s smtp_code=%s smtp_error=%r",
            type(exc).__name__,
            getattr(exc, "smtp_code", None),
            getattr(exc, "smtp_error", None),
        )
        with_ops_write(lambda conn: conn.execute("UPDATE monitoring_alerts SET email_error = ? WHERE alert_id = ?", [type(exc).__name__, alert_id]))
        _mirror_alert_delivery(change_run_id, email_sent=False, email_error=type(exc).__name__)
    return True


def retry_unsent_fortress_alerts(run_id: str | None = None) -> list[dict[str, Any]]:
    """Retry only persisted Fortress alerts whose email was not delivered.

    This runs inside the backend process so it uses the same guarded DuckDB
    connections as the normal scan.  It is intentionally idempotent: sent
    alerts are skipped and failed rows reuse their existing alert/change IDs.
    """
    config_names = [
        "config_id", "name", "enabled", "frequency", "local_time", "timezone",
        "location_scope", "acquisition_policy", "ingestion_mode", "lookback_days",
        "max_scene_cloud_percent", "min_tile_coverage_percent", "planet_zoom_level",
        "change_model", "change_threshold", "max_cloud_percent", "min_valid_pixel_percent",
        "alert_enabled", "min_changed_area_percent", "min_changed_area_sq_m",
        "min_feature_count", "dry_run", "recipient_emails", "created_at", "updated_at", "updated_by",
    ]
    config = with_ops_read(
        lambda conn: dict(zip(config_names, conn.execute(
            "SELECT * FROM monitoring_scan_config WHERE config_id = ?", ["default"]
        ).fetchone()))
    )
    query = """
        SELECT l.location_id, l.location_name, cr.change_run_id,
               cr.changed_area_percent, cr.changed_area_sq_m,
               cr.changed_feature_count, cr.total_area_sq_m,
               cr.before_date, cr.after_date, cr.output_root
          FROM monitoring_alerts fa
          JOIN monitoring_change_runs cr ON cr.change_run_id = fa.change_run_id
          JOIN monitoring_locations l ON l.location_id = fa.location_id
         WHERE fa.email_sent = false AND COALESCE(fa.email_error, '') <> 'email_off_for_this_run'
           AND COALESCE(fa.email_error, '') <> 'in_run_summary' AND COALESCE(fa.email_error, '') NOT LIKE 'summary_%'
           AND (? IS NULL OR EXISTS (
               SELECT 1 FROM monitoring_scan_items si
                WHERE si.run_id = ? AND si.change_run_id = fa.change_run_id
           ))
         ORDER BY fa.created_at, l.location_name
    """
    rows = with_ops_read(lambda conn: conn.execute(query, [run_id, run_id]).fetchall())
    results: list[dict[str, Any]] = []
    for row in rows:
        _send_fortress_alert(
            str(row[2]), int(row[0]), str(row[1]), float(row[3] or 0),
            float(row[4] or 0), int(row[5] or 0), float(row[6] or 0),
            str(row[7]) if row[7] is not None else None,
            str(row[8]) if row[8] is not None else None,
            config, str(row[9] or ""),
            include_attachment=False,
        )
        delivered = with_ops_read(
            lambda conn: conn.execute(
                "SELECT email_sent FROM monitoring_alerts WHERE change_run_id = ? LIMIT 1",
                [str(row[2])],
            ).fetchone()
        )
        results.append({"location_name": str(row[1]), "change_run_id": str(row[2]), "email_sent": bool(delivered and delivered[0])})
    return results


def _smtp_send(message: EmailMessage) -> None:
    """Send one message through the configured relay (STARTTLS or implicit TLS), reconnecting up to three times; raises the last error."""
    port = int(os.environ.get("GEOINT_SMTP_PORT", "587"))
    tls_enabled = os.environ.get("GEOINT_SMTP_USE_TLS", "true").lower() not in {"0", "false", "no"}
    implicit_tls = os.environ.get("GEOINT_SMTP_USE_SSL", "").lower() in {"1", "true", "yes"} or (port == 465 and tls_enabled)
    smtp_client = smtplib.SMTP_SSL if implicit_tls else smtplib.SMTP
    last_error: Exception | None = None
    with _FORTRESS_SMTP_LOCK:
        for attempt in range(3):
            try:
                with smtp_client(os.environ["GEOINT_SMTP_HOST"], port, timeout=30) as server:
                    if tls_enabled and not implicit_tls:
                        server.starttls()
                    server.login(os.environ["GEOINT_SMTP_USERNAME"], os.environ.get("GEOINT_SMTP_PASSWORD", ""))
                    server.send_message(message)
                last_error = None
                break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
    if last_error is not None:
        raise last_error


def build_run_summary(run_id: str) -> dict[str, Any] | None:
    """Everything the one e-mail of an operation run says: the operation, the dates, the totals and one row per alert. ``None``: nothing to report."""
    def read(conn: Any) -> tuple[Any, Any, list[Any]]:
        run = conn.execute("SELECT config_id, requested_before_date, requested_after_date, logical_local_date FROM monitoring_scan_runs WHERE run_id = ?", [run_id]).fetchone()
        counts = conn.execute("SELECT status, COUNT(*) FROM monitoring_scan_items WHERE run_id = ? GROUP BY status", [run_id]).fetchall()
        alerts = conn.execute(
            """SELECT fa.alert_id, fa.change_run_id, fa.location_id, COALESCE(l.location_name, ''), fa.severity, fa.deep_link,
                      cr.before_date, cr.after_date, cr.changed_area_sq_m, cr.changed_area_percent, cr.changed_feature_count, cr.total_area_sq_m
                 FROM monitoring_alerts fa
                 JOIN monitoring_change_runs cr ON cr.change_run_id = fa.change_run_id
                 JOIN monitoring_scan_items si ON si.change_run_id = cr.change_run_id
                 LEFT JOIN monitoring_locations l ON l.location_id = fa.location_id
                WHERE si.run_id = ? AND fa.email_sent = false AND (fa.email_error = ? OR fa.email_error LIKE 'summary_%')
                ORDER BY cr.changed_area_sq_m DESC""", [run_id, IN_SUMMARY]).fetchall()
        return run, counts, alerts

    run, counts, alerts = with_ops_read(read)
    if not run or not alerts:
        return None
    op_id = str(run[0]).split(":")[1] if str(run[0]).startswith("operation:") and ":" in str(run[0]) else None
    op_name = None
    if op_id:
        try:
            row = with_ops_read(lambda conn: conn.execute("SELECT name FROM fortress_operations WHERE operation_id = ?", [op_id]).fetchone())
            op_name = str(row[0]) if row else None
        except Exception:  # noqa: BLE001
            op_name = None
    by_status = {str(s): int(n) for s, n in counts}
    rows = [{"alert_id": str(a[0]), "change_run_id": str(a[1]), "location_id": int(a[2]), "name": _alert_name(run_id, int(a[2]), str(a[3]) or "Border block"),
             "severity": str(a[4]), "deep_link": str(a[5]), "before_date": str(a[6]) if a[6] else None, "after_date": str(a[7]) if a[7] else None,
             "changed_m2": float(a[8] or 0), "changed_percent": float(a[9] or 0), "features": int(a[10] or 0), "total_m2": float(a[11] or 0)} for a in alerts]
    return {"run_id": run_id, "operation": op_name or "Scan operation", "blocks": sum(by_status.values()), "scanned": by_status.get("completed", 0),
            "no_before_picture": by_status.get("baseline_missing", 0), "failed": by_status.get("failed", 0), "alerts": rows,
            "changed_m2": sum(r["changed_m2"] for r in rows), "before_date": rows[0]["before_date"], "after_date": rows[0]["after_date"]}


def send_run_summary_email(run_id: str) -> dict[str, Any]:
    """The ONE e-mail of an operation run: the totals and every block that raised an alert, with its review link.

    The alerts of the run were created without an e-mail of their own (``in_run_summary``); this marks them sent (or records why not). Safe to call
    again: only alerts still waiting are included, so nothing is mailed twice."""
    summary = build_run_summary(run_id)
    if summary is None:
        return {"sent": False, "reason": "nothing_to_report"}
    ids = [a["alert_id"] for a in summary["alerts"]]
    change_runs = [a["change_run_id"] for a in summary["alerts"]]

    def mark(error: str | None, sent: bool) -> None:
        with_ops_write(lambda conn: conn.execute("UPDATE monitoring_alerts SET email_sent = ?, email_error = ? WHERE alert_id IN (SELECT UNNEST(?::VARCHAR[]))", [sent, error, ids]))
        for change_run_id in change_runs:
            _mirror_alert_delivery(change_run_id, email_sent=sent, email_error=error)

    try:
        to_recipients, cc_recipients = configured_alert_recipient_groups()
    except Exception:  # noqa: BLE001
        to_recipients = [i.strip() for i in os.environ.get("GEOINT_ALERT_TO_EMAILS", "").split(",") if i.strip()]
        cc_recipients = []
    if not to_recipients and not cc_recipients:
        mark("no_recipients", False)
        return {"sent": False, "reason": "no_recipients", "alerts": len(ids)}
    if not os.environ.get("GEOINT_SMTP_HOST") or not os.environ.get("GEOINT_SMTP_USERNAME"):
        mark("smtp_not_configured", False)
        return {"sent": False, "reason": "smtp_not_configured", "alerts": len(ids)}
    base = (os.environ.get("FORTRESS_PUBLIC_BASE_URL") or os.environ.get("GEOINT_PUBLIC_BASE_URL") or "").strip().rstrip("/")
    top = max(summary["alerts"], key=lambda a: a["changed_m2"])
    worst = "Significant" if any(a["severity"] == "significant" for a in summary["alerts"]) else "Notable" if any(a["severity"] == "notable" for a in summary["alerts"]) else "Minor"
    head = [("Scan", summary["operation"]), ("Compared", f"{dmy(summary['before_date'], '—')} → {dmy(summary['after_date'], '—')}"),
            ("Blocks scanned", f"{summary['scanned']} of {summary['blocks']}"), ("Blocks with an alert", str(len(summary["alerts"]))),
            ("Total changed area", f"{summary['changed_m2'] / 1_000_000:.4f} km²"), ("Largest change", f"{top['name']} ({top['changed_m2'] / 1_000_000:.4f} km²)")]
    if summary["no_before_picture"]:
        head.append(("No before picture", f"{summary['no_before_picture']} block(s)"))
    if summary["failed"]:
        head.append(("Failed", f"{summary['failed']} block(s)"))
    link = lambda a: f"{base}{a['deep_link']}" if base and a["deep_link"].startswith("/") else a["deep_link"]  # noqa: E731
    message = EmailMessage()
    message["Subject"] = f"[Change Detection] · {worst} · {summary['operation']} · {len(summary['alerts'])} alert(s)"
    message["From"] = os.environ["GEOINT_SMTP_USERNAME"]
    message["To"] = ", ".join(to_recipients)
    if cc_recipients:
        message["Cc"] = ", ".join(cc_recipients)
    plain = "\n".join(f"{k}: {v}" for k, v in head) + "\n\nBlocks with an alert (largest change first):\n" + "\n".join(
        f"- {a['name']}: {a['changed_m2']:,.0f} m² ({a['changed_percent']:.2f}%), {a['features']} shape(s), {a['severity']}\n  {link(a)}" for a in summary["alerts"])
    message.set_content(plain)
    head_html = "".join(f"<tr><td style='padding:5px 16px 5px 0;color:#6b7280'>{html_escape(k)}</td><td style='padding:5px 0;font-weight:600'>{html_escape(v)}</td></tr>" for k, v in head)
    body_html = "".join(
        f"<tr><td style='padding:5px 12px 5px 0'>{html_escape(a['name'])}</td><td style='padding:5px 12px;text-align:right'>{a['changed_m2']:,.0f} m²</td>"
        f"<td style='padding:5px 12px;text-align:right'>{a['changed_percent']:.2f}%</td><td style='padding:5px 12px'>{html_escape(a['severity'])}</td>"
        f"<td style='padding:5px 0'><a href='{html_escape(link(a), quote=True)}'>Open review</a></td></tr>" for a in summary["alerts"])
    message.add_alternative(
        "<html><body style='font-family:Arial,sans-serif;color:#111827;line-height:1.45'>"
        f"<h3 style='margin:0 0 14px'>Change Detection · {html_escape(worst)}</h3><table style='border-collapse:collapse;margin-bottom:18px'>{head_html}</table>"
        "<p style='margin:10px 0'><strong>Blocks with an alert (largest change first)</strong></p>"
        f"<table style='border-collapse:collapse'>{body_html}</table></body></html>", subtype="html")
    try:
        _smtp_send(message)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Run summary e-mail failed: %s", type(exc).__name__)
        mark(f"summary_{type(exc).__name__}", False)
        return {"sent": False, "reason": type(exc).__name__, "alerts": len(ids)}
    mark(None, True)
    return {"sent": True, "alerts": len(ids), "recipients": len(to_recipients) + len(cc_recipients)}


# How many blocks may run change detection at the same time. Downloads are not limited by this: while some blocks are in change detection
# (GPU) the others keep downloading, so the network and the GPU work together instead of taking turns.
_CD_SLOTS = threading.BoundedSemaphore(max(1, int(os.environ.get("FORTRESS_CD_CONCURRENCY", "4"))))


def _run_change_detection_limited(item: dict[str, Any], config: dict[str, Any], before: dict[str, Any], after: dict[str, Any], check_control: Callable[[], None]) -> dict[str, Any]:
    while not _CD_SLOTS.acquire(timeout=0.5):
        check_control()                      # waiting for a free slot must still honour pause / cancel
    try:
        return _run_change_detection(item, config, before, after, check_control)
    finally:
        _CD_SLOTS.release()


def process_scan_item(item_id: str, config: dict[str, Any], logical_date: date) -> str:
    """Process one location; all long-running work stays outside DB locks."""
    item = with_ops_read(lambda conn: _item(conn, item_id))
    if not item:
        return "failed"
    check_control = lambda: _scan_control_checkpoint(str(item["run_id"]))
    try:
        check_control()
    except ScanControlStop as exc:
        _update_item(item_id, status="cancelled", stage="cancelled", message=f"Scan {exc.action} before this place started", finished_at_utc=datetime.now(timezone.utc).replace(tzinfo=None))
        return "cancelled"
    _update_item(item_id, status="running", stage="preparing", progress_percent=_scan_work_progress(1), message="Preparing AOI and imagery run", started_at_utc=datetime.now(timezone.utc).replace(tzinfo=None), attempt_count=int(item["attempt_count"] or 0) + 1)
    _set_item_progress(item_id, "preparing", _scan_work_progress(2), "Preparing AOI and imagery run")
    early_before = None                    # the before picture downloading alongside the after picture (operation scans)
    early_date = None
    before_pool: ThreadPoolExecutor | None = None
    try:
        check_control()
        location = with_ops_read(lambda conn: _location_context(conn, int(item["location_id"])))
        if not location:
            raise ValueError("Location has no active AOI")
        run_dates = with_ops_read(lambda conn: conn.execute(
            """SELECT compare_two_dates, requested_before_date, requested_after_date
                 FROM monitoring_scan_runs WHERE run_id = ?""",
            [item["run_id"]],
        ).fetchone())
        compare_two_dates = bool(run_dates and run_dates[0])
        requested_before = str(run_dates[1]) if compare_two_dates and run_dates and run_dates[1] else None
        requested_after = str(run_dates[2]) if compare_two_dates and run_dates and run_dates[2] else logical_date.isoformat()
        check_control()
        _set_item_progress(item_id, "searching", _scan_work_progress(8), f"Finding imagery for {location['location_name']}")
        planet_mode = config["ingestion_mode"] == "planet" or (config["ingestion_mode"] == "auto" and bool(os.environ.get("FORTRESS_PLANET_API_KEY")))
        if planet_mode and _is_operation_run(str(item["run_id"])):
            # An operation scan downloads the before picture at the same time as the after picture (they are independent), instead of one after the other.
            early_date = None
            if compare_two_dates and requested_before:
                have = with_ops_read(lambda conn: _find_requested_imagery(conn, int(item["location_id"]), location["aoi_id"], requested_before, exact=True))
                if not (have and _imagery_image_path(have) is not None):
                    early_date = date.fromisoformat(requested_before)
            elif not compare_two_dates:
                have = with_ops_read(lambda conn: _find_consecutive_baseline(conn, int(item["location_id"]), location["aoi_id"], requested_after))
                if not (have and _imagery_image_path(have) is not None):
                    early_date = date.fromisoformat(requested_after[:10]) - timedelta(days=1)
            if early_date is not None:
                before_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fortress-before")
                early_before = before_pool.submit(_acquire_requested_imagery, item, config, location, early_date, "before", check_control)
        if compare_two_dates:
            after = with_ops_read(lambda conn: _find_requested_imagery(conn, int(item["location_id"]), location["aoi_id"], requested_after, exact=True))
        else:
            after = with_ops_read(lambda conn: _latest_after(conn, int(item["location_id"]), location["aoi_id"], requested_after))
            # A daily scan must never treat yesterday's image as today's
            # after-image. It may use the latest row only to detect that the
            # requested day is missing and then acquire that day (or skip it).
            # ``requested_date`` is not evidence that the image was acquired
            # that day: legacy lookback runs recorded today's request while
            # storing yesterday's actual acquisition. Daily scans must accept
            # only the physical acquisition date.
            if after and str(after.get("acquisition_date") or "") != requested_after:
                after = None
        if after and _imagery_image_path(after) is not None:
            _set_item_progress(item_id, "mosaic_ready", _scan_work_progress(68), f"Reusing indexed {after['acquisition_date']} imagery for {location['location_name']}")
        else:
            after = None
            if config["ingestion_mode"] == "planet" or (config["ingestion_mode"] == "auto" and os.environ.get("FORTRESS_PLANET_API_KEY")):
                after = _acquire_requested_imagery(item, config, location, date.fromisoformat(requested_after), "after", check_control)
                if after:
                    _set_item_progress(item_id, "mosaic_ready", _scan_work_progress(68), f"After imagery ready for {location['location_name']}")
        if not after:
            message = f"Data not available for {requested_after}"
            _set_item_progress(item_id, "skipped", 100, message)
            _update_item(item_id, status="skipped", error_code="no_imagery", error_message=message, finished_at_utc=datetime.now(timezone.utc).replace(tzinfo=None))
            return "skipped"
        check_control()
        _count_aircraft(item, location, after, item_id, check_control)
        check_control()
        _set_item_progress(item_id, "baseline", _scan_work_progress(72), "Finding the previous successful image")
        if compare_two_dates and requested_before:
            before = with_ops_read(lambda conn: _find_requested_imagery(conn, int(item["location_id"]), location["aoi_id"], requested_before, exact=True))
            if before and _imagery_image_path(before) is None:
                before = None
            if before is None and (config["ingestion_mode"] == "planet" or (config["ingestion_mode"] == "auto" and os.environ.get("FORTRESS_PLANET_API_KEY"))):
                before = early_before.result() if early_before is not None else _acquire_requested_imagery(item, config, location, date.fromisoformat(requested_before), "before", check_control)
        else:
            before = with_ops_read(lambda conn: _find_consecutive_baseline(conn, int(item["location_id"]), location["aoi_id"], str(after["acquisition_date"])))
            if before and _imagery_image_path(before) is None:
                before = None
            previous_date = date.fromisoformat(str(after["acquisition_date"])[:10]) - timedelta(days=1)
            if before is None and (config["ingestion_mode"] == "planet" or (config["ingestion_mode"] == "auto" and os.environ.get("FORTRESS_PLANET_API_KEY"))):
                if early_before is not None and previous_date == early_date:
                    before = early_before.result()           # downloaded meanwhile, for the same day
                else:
                    before = _acquire_requested_imagery(item, config, location, previous_date, "before", check_control)
        if not before:
            message = f"Consecutive baseline imagery for {previous_date.isoformat() if not compare_two_dates else requested_before} is not available yet"
            _set_item_progress(item_id, "baseline_missing", 100, message)
            _update_item(item_id, status="baseline_missing", error_code="baseline_missing", error_message=message, imagery_run_id=after["imagery_run_id"], finished_at_utc=datetime.now(timezone.utc).replace(tzinfo=None))
            return "baseline_missing"
        existing_change = with_ops_read(lambda conn: conn.execute(
            "SELECT change_run_id FROM monitoring_change_runs WHERE before_imagery_run_id IS NOT DISTINCT FROM ? AND after_imagery_run_id = ? AND model = ? AND threshold = ? LIMIT 1",
            [before["imagery_run_id"], after["imagery_run_id"], config["change_model"], config["change_threshold"]],
        ).fetchone())
        if existing_change:
            _set_item_progress(item_id, "completed", 100, "Change detection already completed for this image pair")
            _update_item(item_id, status="completed", imagery_run_id=after["imagery_run_id"], change_run_id=existing_change[0], finished_at_utc=datetime.now(timezone.utc).replace(tzinfo=None))
            return "completed"
        _set_item_progress(item_id, "quality_metadata", _scan_work_progress(78), "Recording imagery quality metadata")
        _set_item_progress(item_id, "change_detection", _scan_work_progress(84), f"Running {config['change_model']} change detection")
        check_control()
        change = _run_change_detection_limited(item, config, before, after, check_control)
        change_run_id = str(change["change_run_id"])
        changed_area = float(change.get("area_changed") or change.get("output", {}).get("area_changed") or 0)
        changed_percent = float(change.get("changed_area_pct") or change.get("output", {}).get("changed_area_pct") or 0)
        feature_count = int(change.get("polygon_count") or change.get("output", {}).get("polygon_count") or 0)
        total_area_sq_m = float(change.get("total_area") or change.get("output", {}).get("total_area") or 0)
        geojson_stats = change.get("geojson_stats") or {}
        valid_area_sq_m = float(geojson_stats.get("valid_area_sqkm") or 0) * 1_000_000
        if total_area_sq_m <= 0 and changed_percent > 0:
            total_area_sq_m = changed_area * 100 / changed_percent
        cloud = change.get("cloud") or change.get("output", {}).get("cloud") or {}
        cloud_before = cloud.get("before_pct")
        cloud_after = cloud.get("after_pct")
        cloud_union = max(value for value in (cloud_before, cloud_after) if value is not None) if any(value is not None for value in (cloud_before, cloud_after)) else None
        # Cloud and valid-pixel values are retained as metadata only. They are
        # deliberately not a quality gate for the daily Fortress pipeline.
        change_status = "completed"
        output_root = str(change.get("output_dir") or "")
        feature_rows = _change_feature_rows(change, change_run_id)
        # Keep the exact chatbot-compatible output tree for every provider,
        # including live Planet runs.  DuckDB remains the browser's canonical
        # change geometry, while this immutable run-scoped tree supplies the
        # aligned imagery, PGW/PRJ sidecars, cloud masks, overlay, heatmap,
        # GeoJSON, and Shapefile that the chatbot export exposes.
        stored_output_root = output_root
        stored_geojson_path = next((str(path) for path in sorted(Path(output_root).rglob("*.geojson")) if not path.name.endswith(("_cloud.geojson", "_snow.geojson"))), "") if output_root and Path(output_root).is_dir() else ""
        stored_shapefile_path = next((str(path) for path in Path(output_root).rglob("*.shp")), "") if output_root and Path(output_root).is_dir() else ""
        stored_feature_count = len(feature_rows) or int(change.get("polygon_count") or 0)

        def save_change(conn: Any) -> None:
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            conn.execute(
                """INSERT INTO monitoring_change_runs (change_run_id, scan_item_id, location_id, aoi_id, before_imagery_run_id, after_imagery_run_id, before_date, after_date, status, model, threshold, total_area_sq_m, valid_area_sq_m, changed_area_sq_m, changed_area_percent, changed_feature_count, cloud_before_percent, cloud_after_percent, cloud_union_percent, output_root, manifest_path, geojson_path, shapefile_manifest_path, started_at_utc, finished_at_utc)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [change_run_id, item_id, item["location_id"], location["aoi_id"], before["imagery_run_id"], after["imagery_run_id"], before["acquisition_date"], after["acquisition_date"], change_status, config["change_model"], config["change_threshold"], total_area_sq_m, valid_area_sq_m, changed_area, changed_percent, stored_feature_count, cloud_before, cloud_after, cloud_union, stored_output_root, stored_output_root, stored_geojson_path, stored_shapefile_path, now, now],
            )
            for feature in feature_rows:
                conn.execute(
                    """INSERT INTO monitoring_change_features (feature_id, change_run_id, feature_index, feature_class, area_sq_m, geometry_wkt, properties_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(feature_id) DO UPDATE SET area_sq_m = excluded.area_sq_m,
                           geometry_wkt = excluded.geometry_wkt, properties_json = excluded.properties_json""",
                    [feature["feature_id"], change_run_id, feature["feature_index"], feature["feature_class"], feature["area_sq_m"], feature["geometry_wkt"], feature["properties_json"]],
                )

        with_ops_write(save_change)
        try:
            if roots.is_border_location(int(item["location_id"])):
                raise _SkipCatalog()
            register_live_change(
                {
                    "change_run_id": change_run_id,
                    "before_date": before["acquisition_date"],
                    "after_date": after["acquisition_date"],
                    "status": change_status,
                    "changed_area_sq_m": changed_area,
                    "changed_area_percent": changed_percent,
                    "geojson_path": stored_geojson_path,
                    "shapefile_manifest_path": stored_shapefile_path,
                    "output_root": stored_output_root,
                },
                location_id=int(item["location_id"]),
            )
        except _SkipCatalog:
            # a border block: its change stays in the scan's own tables (see _acquire_requested_imagery), and so do its cloud outlines
            try:
                from geoint.sdk.core import cloud_store

                cloud_store.store_for_run(change_run_id, stored_output_root, scenario=str((change.get("cloud") or {}).get("scenario") or "") or None,
                                          quality=str((change.get("cloud") or {}).get("data_quality") or "") or None)
            except Exception:  # noqa: BLE001 - the outlines are extra; the result itself is saved
                logger.exception("Could not store the cloud outlines of %s", change_run_id)
        except Exception:
            logger.exception("Could not register live change %s in the live catalog", change_run_id)
        _set_item_progress(item_id, "alerting", _scan_work_progress(96), "Applying alert thresholds and sending notifications")
        _update_item(item_id, status="completed", imagery_run_id=after["imagery_run_id"], change_run_id=change_run_id, finished_at_utc=datetime.now(timezone.utc).replace(tzinfo=None))
        alert_created = _send_fortress_alert(
            change_run_id,
            int(item["location_id"]),
            _alert_name(str(item["run_id"]), int(item["location_id"]), location["location_name"]),
            changed_percent,
            changed_area,
            feature_count,
            total_area_sq_m,
            str(before["acquisition_date"]),
            str(after["acquisition_date"]),
            config,
            stored_output_root,
            send_email=_run_sends_email(str(item["run_id"])),
            defer_email=_is_operation_run(str(item["run_id"])),
        )
        if alert_created and item.get("run_id"):
            with_ops_write(
                lambda conn: conn.execute(
                    "UPDATE monitoring_scan_runs SET alert_count = alert_count + 1 WHERE run_id = ?",
                    [item["run_id"]],
                )
            )
        _set_item_progress(item_id, "completed", 100, "Scan completed")
        return "completed"
    except ScanControlStop as exc:
        logger.info("Fortress scan item %s stopped by %s", item_id, exc.action)
        _set_item_progress(item_id, "cancelled", float(_scan_work_progress(0)), f"Scan {exc.action}; this place can be resumed")
        _update_item(item_id, status="cancelled", stage="cancelled", error_code=f"scan_{exc.action}", error_message=str(exc), finished_at_utc=datetime.now(timezone.utc).replace(tzinfo=None))
        return "cancelled"
    except Exception as exc:
        logger.exception("Fortress scan item %s failed", item_id)
        _set_item_progress(item_id, "failed", 100, str(exc)[:500])
        _update_item(item_id, status="failed", error_code=str(getattr(exc, "code", "") or type(exc).__name__)[:60], error_message=str(exc)[:1000], finished_at_utc=datetime.now(timezone.utc).replace(tzinfo=None))
        return "failed"
    finally:
        if before_pool is not None:
            before_pool.shutdown(wait=True)        # never leave a download running behind a finished place


def _count_aircraft(item: dict[str, Any], location: dict[str, Any], after: dict[str, Any], item_id: str, check_control: Callable[[], None]) -> None:
    """Count aircraft in the newest picture of this place when the place is switched on (Aircraft page). Needs no earlier picture, so it runs before the baseline step and even
    when no baseline exists. It never raises into the scan (a problem is stored on the aircraft run) and costs nothing for a place that is not switched on."""
    from fortress.modules.medium_resolution.flight_detection.place_monitoring import service as flight

    if not flight.enabled_for(int(item["location_id"])):
        return
    path = _imagery_image_path(after)
    if path is None:
        return
    check_control()                                   # a pause/cancel still stops the scan here
    try:
        _set_item_progress(item_id, "aircraft", _scan_work_progress(70), f"Counting aircraft in {location['location_name']}")
        aoi = with_ops_read(lambda conn: _aoi_of_item(conn, item))
        run = flight.count_for_scan_item(item, location, after.get("imagery_run_id"), str(after["acquisition_date"]), str(path), aoi_polygon(aoi) if aoi else None, _run_sends_email(str(item["run_id"])))
        if run and run.get("status") == "completed":
            _set_item_progress(item_id, "aircraft", _scan_work_progress(71), f"Counted {run.get('count', 0)} aircraft")
    except ScanControlStop:
        raise
    except Exception:  # noqa: BLE001 - counting aircraft must never fail the change scan of the place
        logger.exception("Aircraft counting step failed for scan item %s", item_id)


def _no_data_retry_seconds() -> int:
    """Return the administrator-configured delay between retry passes."""
    try:
        return max(15, int(os.environ.get("FORTRESS_NO_DATA_RETRY_SECONDS", "45")))
    except (TypeError, ValueError):
        return 45


def _retry_window_end_utc(logical_date: date | str, timezone_name: str) -> datetime:
    """Return the end of the logical scan date as a naive UTC DB timestamp."""
    if isinstance(logical_date, datetime):
        local_date = logical_date.date()
    elif isinstance(logical_date, date):
        local_date = logical_date
    else:
        local_date = date.fromisoformat(str(logical_date)[:10])
    try:
        zone = ZoneInfo(str(timezone_name or "UTC"))
    except Exception:
        zone = timezone.utc
    local_end = datetime.combine(local_date, datetime.max.time(), tzinfo=zone)
    return local_end.astimezone(timezone.utc).replace(tzinfo=None)


def _next_missing_retry_at(logical_date: date | str, timezone_name: str, now_utc: datetime | None = None) -> datetime | None:
    """Schedule the next retry, but never past the local end of the scan day."""
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    end_utc = _retry_window_end_utc(logical_date, timezone_name).replace(tzinfo=timezone.utc)
    if now >= end_utc:
        return None
    candidate = now + timedelta(seconds=_no_data_retry_seconds())
    return min(candidate, end_utc).replace(tzinfo=None)


def _item(conn: Any, item_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT item_id, run_id, location_id, status, attempt_count, stage, progress_percent, message, aoi_id FROM monitoring_scan_items WHERE item_id = ?", [item_id]).fetchone()
    return {"item_id": row[0], "run_id": row[1], "location_id": row[2], "status": row[3], "attempt_count": row[4], "stage": row[5], "progress_percent": row[6], "message": row[7], "aoi_id": row[8]} if row else None


def _location_context(conn: Any, location_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT location_id, location_key, location_name FROM monitoring_locations WHERE location_id = ? AND active = true", [location_id]).fetchone()
    aoi = _active_aoi(conn, location_id)
    if not row or not aoi:
        return None
    return {"location_id": row[0], "location_key": row[1], "location_name": row[2], **aoi}


def _latest_after(conn: Any, location_id: int, aoi_id: str, logical_date: str) -> dict[str, Any] | None:
    row = conn.execute(
        """SELECT imagery_run_id, acquisition_date, requested_date, artifact_root, manifest_path, provider, mosaic_id
           FROM monitoring_imagery_runs WHERE location_id = ? AND aoi_id = ? AND status = 'completed' AND acquisition_date <= ?
           ORDER BY acquisition_date DESC, created_at DESC LIMIT 1""",
        [location_id, aoi_id, logical_date],
    ).fetchone()
    return {"imagery_run_id": row[0], "acquisition_date": str(row[1]), "requested_date": str(row[2]) if row[2] else None, "artifact_root": row[3], "manifest_path": row[4], "provider": row[5], "mosaic_id": row[6]} if row else None


def run_scan(run_id: str) -> None:
    config = with_ops_read(lambda conn: conn.execute("SELECT * FROM monitoring_scan_config WHERE config_id = 'default'").fetchone())
    if not config:
        return
    names = [
        "config_id", "name", "enabled", "frequency", "local_time", "timezone", "location_scope", "acquisition_policy", "ingestion_mode", "lookback_days", "max_scene_cloud_percent", "min_tile_coverage_percent", "planet_zoom_level", "change_model", "change_threshold", "max_cloud_percent", "min_valid_pixel_percent", "alert_enabled", "min_changed_area_percent", "min_changed_area_sq_m", "min_feature_count", "dry_run", "recipient_emails", "created_at", "updated_at", "updated_by"
    ]
    cfg = dict(zip(names, config))
    run_row = with_ops_read(lambda conn: conn.execute(
        """SELECT logical_local_date, compare_two_dates, requested_before_date,
                      requested_after_date
             FROM monitoring_scan_runs WHERE run_id = ?""",
        [run_id],
    ).fetchone())
    if not run_row:
        return
    logical_date = run_row[0]
    _update_run(
        run_id,
        status="running",
        stage="starting",
        progress_percent=0,
        current_message="Preparing selected locations",
        started_at_utc=datetime.now(timezone.utc).replace(tzinfo=None),
        worker_id=os.environ.get("HOSTNAME", "fortress-backend"),
    )
    # Daily scans consume the already-indexed operations DB directly. The
    # explicit “Sync pre-ingested now” job is the only path that rebuilds
    # historical/live catalog rows from the NAS.
    items = with_ops_read(lambda conn: conn.execute("SELECT item_id, location_id FROM monitoring_scan_items WHERE run_id = ? AND status IN ('queued', 'retry') ORDER BY item_id", [run_id]).fetchall())
    _update_run(
        run_id,
        status="running",
        stage="starting",
        progress_percent=0,
        current_message=f"Starting indexed scan workers for {len(items)} location(s)",
        started_at_utc=datetime.now(timezone.utc).replace(tzinfo=None),
        worker_id=os.environ.get("HOSTNAME", "fortress-backend"),
    )
    prior_counts = with_ops_read(
        lambda conn: conn.execute(
            """SELECT status, COUNT(*) FROM monitoring_scan_items
                WHERE run_id = ? GROUP BY status""",
            [run_id],
        ).fetchall()
    )
    counts = {"completed": 0, "failed": 0, "skipped": 0, "baseline_missing": 0}
    for item_status, item_count in prior_counts:
        if item_status in counts:
            counts[item_status] = int(item_count or 0)
    worker_count = max(1, min(len(items), int(os.environ.get("FORTRESS_SCAN_WORKERS", "4")))) if items else 1
    with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="fortress-scan") as executor:
        futures = {executor.submit(_scan_item_unless_cancelled, run_id, str(item_id), cfg, logical_date): str(item_id) for item_id, _location_id in items}
        for future in as_completed(futures):
            try:
                result = future.result()
            except Exception:
                logger.exception("Fortress worker failed for item %s", futures[future])
                result = "failed"
            counts[result] = counts.get(result, 0) + 1
            _update_run(
                run_id,
                succeeded_locations=counts["completed"],
                failed_locations=counts["failed"],
                skipped_locations=counts["skipped"],
                baseline_missing_locations=counts["baseline_missing"],
                # while a cancel is pending the message keeps saying so (it must not flip back to a plain progress line)
                current_message=("Cancelling at the next safe step. " if _control_action(run_id) == "cancel" else "Paused at a safe point. " if _control_action(run_id) == "pause" else "")
                + f"Completed {sum(counts.values())} of {len(items)} locations ({worker_count} workers)",
            )
    if counts.get("cancelled", 0) > 0 or _control_action(run_id) == "cancel":
        _finish_cancelled_run(run_id, counts)
        return
    with_ops_write(lambda conn: conn.execute("DELETE FROM monitoring_scan_control WHERE run_id = ?", [run_id]))
    status = "completed" if counts["failed"] == 0 else "completed_with_errors"
    retry_at = None
    retryable_missing = with_ops_read(
        lambda conn: conn.execute(
            """SELECT COUNT(*) FROM monitoring_scan_items
                WHERE run_id = ? AND (
                    (status = 'skipped' AND error_code = 'no_imagery')
                    OR (status = 'baseline_missing' AND (error_code = 'baseline_missing' OR error_code IS NULL))
                    OR (status = 'failed' AND attempt_count < 3 AND COALESCE(error_code, '') NOT IN ('planet_auth', 'planet_quota', 'planet_bad_request'))
                )""",
            [run_id],
        ).fetchone()[0]
    )
    retry_at = _next_missing_retry_at(logical_date, cfg["timezone"]) if retryable_missing > 0 else None
    if retryable_missing > 0 and retry_at is not None:
        final_message = (
            f"Scan completed; {retryable_missing} location(s) are waiting for current-day or "
            f"consecutive-day imagery. They will retry every {_no_data_retry_seconds()} seconds until local end of day."
        )
    elif retryable_missing > 0:
        final_message = (
            f"Scan completed; {retryable_missing} location(s) did not form a complete consecutive-day pair before local end of day. "
            "They are deferred until the next daily scan."
        )
        retry_at = None
    else:
        final_message = "Scan completed"
    alert_count = with_ops_read(
        lambda conn: conn.execute(
            """SELECT COUNT(*)
                 FROM monitoring_alerts fa
                 JOIN monitoring_change_runs cr ON cr.change_run_id = fa.change_run_id
                 JOIN monitoring_scan_items si ON si.change_run_id = cr.change_run_id
                WHERE si.run_id = ?""",
            [run_id],
        ).fetchone()[0]
    )
    _update_run(run_id, status=status, stage=status, progress_percent=100, current_message=final_message, next_retry_at_utc=retry_at, finished_at_utc=datetime.now(timezone.utc).replace(tzinfo=None), succeeded_locations=counts["completed"], failed_locations=counts["failed"], skipped_locations=counts["skipped"], baseline_missing_locations=counts["baseline_missing"], alert_count=int(alert_count or 0))
    if _is_operation_run(run_id) and _run_sends_email(run_id):
        try:
            send_run_summary_email(run_id)
        except Exception:  # noqa: BLE001 - the e-mail must never change the result of the scan
            logger.exception("Could not send the summary e-mail of run %s", run_id)


def _fortress_runtime_enabled() -> bool:
    """Return whether the *automatic daily scan* is switched on (default: off, strictly).

    The switch is the stored scan setting ``enabled``. It starts off, and only an administrator who re-enters their password can
    turn it on (``POST /fortress/scan/auto``); nothing in the environment can switch it on. While it is off the scheduler claims
    no scheduled or retry runs; only a run an administrator has just queued by hand is honoured.
    """
    try:
        row = with_ops_read(lambda conn: conn.execute("SELECT enabled FROM monitoring_scan_config WHERE config_id = 'default'").fetchone())
    except Exception:  # noqa: BLE001 - if the setting cannot be read the answer is "off"
        logger.exception("Could not read the automatic-scan setting; treating it as off")
        return False
    return bool(row and row[0])


# ----------------------------------------------------------------------------------------- cancel / resume / missing report
def _control_action(run_id: str) -> str | None:
    row = with_ops_read(lambda conn: conn.execute("SELECT action FROM monitoring_scan_control WHERE run_id = ?", [run_id]).fetchone())
    return str(row[0]) if row else None


_CONTROL_SEEN: dict[str, float] = {}      # run id -> when a read last found no pause / cancel request
_CONTROL_TTL = 0.5                        # seconds: a pause or cancel is noticed at most this much later


def _control_action_fast(run_id: str) -> str | None:
    """``_control_action`` for the hot path. Every tile request and every chunk of it checks for pause / cancel; with hundreds of download
    threads that was thousands of database reads a second, all taking turns. "Nothing requested" is remembered for half a second."""
    now = time.monotonic()
    seen = _CONTROL_SEEN.get(run_id)
    if seen is not None and now - seen < _CONTROL_TTL:
        return None
    action = _control_action(run_id)
    if action is None:
        if len(_CONTROL_SEEN) > 256:
            _CONTROL_SEEN.clear()
        _CONTROL_SEEN[run_id] = now
    else:
        _CONTROL_SEEN.pop(run_id, None)
    return action


def _scan_control_checkpoint(run_id: str, *, poll_seconds: float = 0.2) -> None:
    """Wait through pause and raise as soon as cancellation reaches a safe boundary."""
    announced_pause = False
    while True:
        action = _control_action_fast(run_id)
        if action == "cancel":
            raise ScanControlStop("cancel")
        if action != "pause":
            return
        if not announced_pause:
            _update_run(run_id, current_message="Paused at a safe point. Resume to continue this scan.")
            announced_pause = True
        time.sleep(max(0.05, poll_seconds))


def _scan_item_unless_cancelled(run_id: str, item_id: str, cfg: dict[str, Any], logical_date: date) -> str:
    """One place of a run, unless the run was cancelled: a place that has not started is left for a later resume."""
    try:
        _scan_control_checkpoint(run_id)
    except ScanControlStop:
        return "cancelled"
    return process_scan_item(item_id, cfg, logical_date)


def _finish_cancelled_run(run_id: str, counts: dict[str, int]) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    waiting = {"n": 0}

    def write(conn: Any) -> None:
        waiting["n"] = int(conn.execute("SELECT COUNT(*) FROM monitoring_scan_items WHERE run_id = ? AND status IN ('running', 'queued', 'retry', 'cancelled')", [run_id]).fetchone()[0] or 0)
        conn.execute(
            "UPDATE monitoring_scan_items SET status = 'cancelled', stage = 'cancelled', "
            "message = CASE WHEN status = 'running' THEN 'Cancelled during this place; resume to retry it' "
            "ELSE 'Cancelled before this place was scanned' END "
            "WHERE run_id = ? AND status IN ('running', 'queued', 'retry')", [run_id])
        conn.execute("DELETE FROM monitoring_scan_control WHERE run_id = ?", [run_id])

    with_ops_write(write)
    _update_run(
        run_id, status="cancelled", stage="cancelled", current_item_id=None, current_location_name=None, next_retry_at_utc=None, finished_at_utc=now,
        current_message=f"Cancelled: {counts.get('completed', 0)} place(s) were scanned, {waiting['n']} were not. Resume to scan the rest.",
        succeeded_locations=counts.get("completed", 0), failed_locations=counts.get("failed", 0), skipped_locations=counts.get("skipped", 0),
        baseline_missing_locations=counts.get("baseline_missing", 0),
    )


def _recover_orphaned_cancellations(worker_id: str) -> int:
    """Finalize cancel requests left by an older worker after its lease expires.

    The scheduler calls this only while holding the single-worker lease. This
    keeps an interrupted scan out of the active progress view after a backend
    restart while retaining completed places and resumable staged downloads.
    """
    rows = with_ops_read(lambda conn: conn.execute(
        """SELECT r.run_id FROM monitoring_scan_runs r
             JOIN monitoring_scan_control c ON c.run_id = r.run_id AND c.action = 'cancel'
            WHERE r.status = 'running' AND COALESCE(r.worker_id, '') <> ?
            ORDER BY r.started_at_utc""",
        [worker_id],
    ).fetchall())
    recovered = 0
    for (run_id_value,) in rows:
        run_id = str(run_id_value)
        grouped = with_ops_read(lambda conn: conn.execute(
            "SELECT status, COUNT(*) FROM monitoring_scan_items WHERE run_id = ? GROUP BY status",
            [run_id],
        ).fetchall())
        counts = {"completed": 0, "failed": 0, "skipped": 0, "baseline_missing": 0}
        for status, count in grouped:
            if status in counts:
                counts[str(status)] = int(count or 0)
        _finish_cancelled_run(run_id, counts)
        recovered += 1
        logger.warning("Finalized cancellation for scan run %s after its worker lease expired", run_id)
    return recovered


BORDER_ALERT_PREFIX = "Border scan"


def _alert_name(run_id: str, location_id: int, label: str) -> str:
    """What an alert calls a place. A border block is never a "region": it reads ``Border scan · <operation> · <block>`` so it can be told
    apart from the alerts of monitored places (and filtered separately)."""
    if not roots.is_border_location(location_id):
        return label
    block = label.split()[-1] if label.startswith("Border ") else label
    try:
        row = with_ops_read(lambda conn: conn.execute(
            "SELECT o.name FROM monitoring_scan_runs r JOIN fortress_operations o ON o.operation_id = split_part(r.config_id, ':', 2) WHERE r.run_id = ? AND r.config_id LIKE 'operation:%'", [run_id]).fetchone())
    except Exception:  # noqa: BLE001
        row = None
    return f"{BORDER_ALERT_PREFIX} · {row[0]} · {block}" if row else f"{BORDER_ALERT_PREFIX} · {block}"


_border_alerts_repaired = False


def _repair_border_alerts() -> int:
    """Once per server start: put border-block alerts that never reached the bell (an earlier foreign-key failure) into it. Idempotent."""
    global _border_alerts_repaired
    if _border_alerts_repaired:
        return 0
    _border_alerts_repaired = True
    try:
        rows = with_ops_read(lambda conn: conn.execute(
            """SELECT fa.change_run_id, fa.location_id, COALESCE(fl.location_name, 'Border block'), cr.before_date, cr.after_date,
                      COALESCE(cr.total_area_sq_m, 0), COALESCE(cr.changed_area_sq_m, 0), COALESCE(cr.changed_area_percent, 0),
                      fa.deep_link, fa.email_sent, fa.email_error, (SELECT si.run_id FROM monitoring_scan_items si WHERE si.item_id = cr.scan_item_id)
                 FROM monitoring_alerts fa
                 JOIN monitoring_change_runs cr ON cr.change_run_id = fa.change_run_id
                 LEFT JOIN monitoring_locations fl ON fl.location_id = fa.location_id
                WHERE fa.location_id >= ? AND fa.deep_link IS NOT NULL ORDER BY fa.created_at""", [roots.BORDER_ID_BASE]).fetchall())
    except Exception:  # noqa: BLE001
        logger.exception("Could not read the border alerts to repair")
        return 0
    added = 0
    for row in rows:
        try:
            _, inserted = create_fortress_alert_record(
                change_run_id=str(row[0]), location_id=int(row[1]), location_name=_alert_name(str(row[11] or ""), int(row[1]), str(row[2])),
                before_date=str(row[3]) if row[3] is not None else None, after_date=str(row[4]) if row[4] is not None else None,
                total_area_sq_m=float(row[5] or 0), changed_area_sq_m=float(row[6] or 0), changed_area_percent=float(row[7] or 0), deep_link=str(row[8]))
            if inserted:
                update_fortress_alert_delivery(str(row[0]), email_sent=bool(row[9]), email_error=str(row[10]) if row[10] else None)
                added += 1
        except Exception:  # noqa: BLE001
            logger.exception("Could not mirror border alert %s into the bell", row[0])
    if added:
        logger.warning("Added %d border-block alert(s) to the bell that were missing", added)
    return added


_place_alerts_repaired = False


def _repair_place_alerts() -> int:
    """Once per server start: recent results of monitored places whose alert never reached the bell and whose result was never stored for the chatbot.

    Both were refused by a foreign key while the place was missing from the canonical ``locations`` table (see ``platform.master_db.ensure_canonical_locations``).
    The place is there now, so the alert is added to the bell and the change run is stored. No e-mail is sent. Idempotent; only the last 3 days.
    """
    global _place_alerts_repaired
    if _place_alerts_repaired:
        return 0
    _place_alerts_repaired = True
    from geoint.sdk.core.master_db import ensure_canonical_locations, sync_canonical_change_run

    try:
        with_ops_write(ensure_canonical_locations)
        rows = with_ops_read(lambda conn: conn.execute(
            """SELECT fa.change_run_id, fa.location_id, COALESCE(fl.location_name, 'Place'), cr.before_date, cr.after_date,
                      COALESCE(cr.total_area_sq_m, 0), COALESCE(cr.changed_area_sq_m, 0), COALESCE(cr.changed_area_percent, 0),
                      fa.deep_link, fa.email_sent, fa.email_error
                 FROM monitoring_alerts fa
                 JOIN monitoring_change_runs cr ON cr.change_run_id = fa.change_run_id
                 LEFT JOIN monitoring_locations fl ON fl.location_id = fa.location_id
                WHERE fa.location_id < ? AND fa.deep_link IS NOT NULL AND fa.created_at > ?
                ORDER BY fa.created_at""", [roots.BORDER_ID_BASE, datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=3)]).fetchall())
    except Exception:  # noqa: BLE001
        logger.exception("Could not read the place alerts to repair")
        return 0
    added = 0
    for row in rows:
        try:
            _, inserted = create_fortress_alert_record(
                change_run_id=str(row[0]), location_id=int(row[1]), location_name=str(row[2]),
                before_date=str(row[3]) if row[3] is not None else None, after_date=str(row[4]) if row[4] is not None else None,
                total_area_sq_m=float(row[5] or 0), changed_area_sq_m=float(row[6] or 0), changed_area_percent=float(row[7] or 0), deep_link=str(row[8]))
            if inserted:
                update_fortress_alert_delivery(str(row[0]), email_sent=bool(row[9]), email_error=str(row[10]) if row[10] else None)
                added += 1
        except Exception:  # noqa: BLE001
            logger.exception("Could not mirror alert %s into the bell", row[0])
        try:
            sync_canonical_change_run(str(row[0]))
        except Exception:  # noqa: BLE001
            logger.exception("Could not store change run %s for the chatbot", row[0])
    if added:
        logger.warning("Added %d place alert(s) to the bell that were missing", added)
    return added


_orphans_recovered = False


def _recover_orphaned_runs(force: bool = False) -> int:
    """Put a scan run that was running when the server restarted back in the queue (once per server start).

    The scheduler runs a scan on its own thread, so when the scheduler holds the lease and a run still says "running", nothing is working on
    it: the server was restarted (or the thread died). Its places that were mid-way go back to "queued", and places that failed only because the
    storage was read-only (fixed since: downloads go to a writable folder) are tried again. Places that finished are never touched.
    """
    global _orphans_recovered
    if _orphans_recovered and not force:
        return 0                       # only the first tick after a start: a run that crashes later must not be restarted in a tight loop
    _orphans_recovered = True
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    def write(conn: Any) -> int:
        runs = [str(r[0]) for r in conn.execute("SELECT run_id FROM monitoring_scan_runs WHERE status = 'running'").fetchall()]
        for run_id in runs:
            conn.execute("""UPDATE monitoring_scan_items SET status = 'queued', stage = 'queued', progress_percent = 0, started_at_utc = NULL, finished_at_utc = NULL,
                                   message = 'Waiting for a worker (the scan was restarted)'
                             WHERE run_id = ? AND status = 'running'""", [run_id])
            conn.execute("""UPDATE monitoring_scan_items SET status = 'queued', stage = 'queued', progress_percent = 0, started_at_utc = NULL, finished_at_utc = NULL,
                                   attempt_count = 0, error_code = NULL, error_message = NULL, message = 'Waiting for a worker (storage is writable now)'
                             WHERE run_id = ? AND status = 'failed' AND (error_message LIKE '%Read-only file system%' OR error_message LIKE '%Stale file handle%')""", [run_id])
            conn.execute("""UPDATE monitoring_scan_runs SET status = 'queued', stage = 'queued', scheduled_for_utc = ?, current_message = 'Resuming after a restart'
                             WHERE run_id = ?""", [now, run_id])
        # Nothing is downloading right after a start: a picture record still "searching" belongs to a download that never finished.
        conn.execute("""UPDATE monitoring_imagery_runs SET status = 'failed', error_code = 'interrupted', completed_at = ?,
                               error_message = 'The download did not finish (the server restarted or the storage failed).'
                         WHERE status = 'searching'""", [now])
        return len(runs)

    count = with_ops_write(write)
    if count:
        logger.warning("Re-queued %d scan run(s) that were running when the server restarted", count)
    return count


def pause_scan_run(run_id: str, actor: str) -> dict[str, Any]:
    """Pause an active scan at the next safe checkpoint, or hold a queued run."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    def write(conn: Any) -> dict[str, Any]:
        row = conn.execute("SELECT status FROM monitoring_scan_runs WHERE run_id = ?", [run_id]).fetchone()
        if not row:
            raise LookupError("Scan run not found")
        status = str(row[0])
        if status == "queued":
            conn.execute("UPDATE monitoring_scan_runs SET status = 'paused', stage = 'paused', current_message = 'Paused before this scan started' WHERE run_id = ?", [run_id])
            return {"run_id": run_id, "status": "paused", "pausing": False}
        if status == "running":
            existing_action = conn.execute("SELECT action FROM monitoring_scan_control WHERE run_id = ?", [run_id]).fetchone()
            if existing_action and str(existing_action[0]) == "cancel":
                raise ValueError("This scan is already cancelling and cannot be paused.")
            conn.execute("DELETE FROM monitoring_scan_control WHERE run_id = ?", [run_id])
            conn.execute("INSERT INTO monitoring_scan_control (run_id, action, requested_at_utc, requested_by) VALUES (?, 'pause', ?, ?)", [run_id, now, actor])
            conn.execute("UPDATE monitoring_scan_runs SET current_message = 'Pausing at the next safe step' WHERE run_id = ?", [run_id])
            return {"run_id": run_id, "status": "running", "pausing": True}
        if status == "paused":
            return {"run_id": run_id, "status": "paused", "pausing": False}
        raise ValueError(f"This scan is {status}; only a queued or running scan can be paused.")

    return with_ops_write(write)


def cancel_scan_run(run_id: str, actor: str) -> dict[str, Any]:
    """Stop a run at the next safe checkpoint; completed places and resumable tile files are retained."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    def write(conn: Any) -> dict[str, Any]:
        row = conn.execute("SELECT status FROM monitoring_scan_runs WHERE run_id = ?", [run_id]).fetchone()
        if not row:
            raise LookupError("Scan run not found")
        status = str(row[0])
        if status in {"queued", "paused"}:
            conn.execute("UPDATE monitoring_scan_items SET status = 'cancelled', stage = 'cancelled', message = 'Cancelled before this place was scanned' WHERE run_id = ? AND status IN ('queued', 'retry')", [run_id])
            conn.execute("DELETE FROM monitoring_scan_control WHERE run_id = ?", [run_id])
            conn.execute("UPDATE monitoring_scan_runs SET status = 'cancelled', stage = 'cancelled', next_retry_at_utc = NULL, finished_at_utc = ?, current_message = 'Cancelled. Resume to continue with unfinished places.' WHERE run_id = ?", [now, run_id])
            return {"run_id": run_id, "status": "cancelled", "stopping": False}
        if status == "running":
            conn.execute("DELETE FROM monitoring_scan_control WHERE run_id = ?", [run_id])
            conn.execute("INSERT INTO monitoring_scan_control (run_id, action, requested_at_utc, requested_by) VALUES (?, 'cancel', ?, ?)", [run_id, now, actor])
            conn.execute("UPDATE monitoring_scan_runs SET current_message = 'Cancelling at the next safe step. Work not yet committed will remain resumable.' WHERE run_id = ?", [run_id])
            return {"run_id": run_id, "status": "running", "stopping": True}
        raise ValueError(f"This scan is {status}; only a queued, paused or running scan can be cancelled.")

    return with_ops_write(write)


def resume_scan_run(run_id: str, actor: str) -> dict[str, Any]:
    """Continue a cancelled run: only the places that were not scanned are queued again; finished places are never redone."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    def write(conn: Any) -> dict[str, Any]:
        row = conn.execute("SELECT status FROM monitoring_scan_runs WHERE run_id = ?", [run_id]).fetchone()
        if not row:
            raise LookupError("Scan run not found")
        status = str(row[0])
        action_row = conn.execute("SELECT action FROM monitoring_scan_control WHERE run_id = ?", [run_id]).fetchone()
        if status == "running" and action_row and str(action_row[0]) == "pause":
            conn.execute("DELETE FROM monitoring_scan_control WHERE run_id = ?", [run_id])
            conn.execute("UPDATE monitoring_scan_runs SET current_message = 'Resuming scan' WHERE run_id = ?", [run_id])
            remaining = int(conn.execute("SELECT COUNT(*) FROM monitoring_scan_items WHERE run_id = ? AND status IN ('queued', 'retry', 'running')", [run_id]).fetchone()[0] or 0)
            return {"run_id": run_id, "status": "running", "places_left": remaining}
        if status != "cancelled" and status != "paused":
            raise ValueError(f"This scan is {status}; only a paused or cancelled scan can be resumed.")
        busy = conn.execute("SELECT COUNT(*) FROM monitoring_scan_runs WHERE status IN ('queued', 'running') AND run_id <> ?", [run_id]).fetchone()[0]
        if int(busy or 0) > 0:
            raise ValueError("Another scan is queued or running; resume this one when it has finished.")
        queued = conn.execute("SELECT COUNT(*) FROM monitoring_scan_items WHERE run_id = ? AND status IN ('cancelled', 'queued', 'retry')", [run_id]).fetchone()[0]
        conn.execute(
            "UPDATE monitoring_scan_items SET status = 'queued', stage = 'queued', progress_percent = 0, message = 'Waiting to resume', "
            "error_code = NULL, error_message = NULL, started_at_utc = NULL, finished_at_utc = NULL "
            "WHERE run_id = ? AND status = 'cancelled'", [run_id])
        conn.execute("DELETE FROM monitoring_scan_control WHERE run_id = ?", [run_id])
        conn.execute(
            "UPDATE monitoring_scan_runs SET status = 'queued', stage = 'queued', scheduled_for_utc = ?, next_retry_at_utc = NULL, finished_at_utc = NULL, "
            "current_message = ? WHERE run_id = ?", [now, f"Resuming: {int(queued or 0)} place(s) left to scan", run_id])
        return {"run_id": run_id, "status": "queued", "places_left": int(queued or 0)}

    return with_ops_write(write)


_MISSING_ITEM_SQL = """(si.status = 'skipped' AND si.error_code = 'no_imagery')
                      OR (si.status = 'baseline_missing' AND (si.error_code = 'baseline_missing' OR si.error_code IS NULL))
                      OR si.status = 'failed'"""


def finalize_missing_reports(now_utc: datetime | None = None) -> int:
    """At the end of a scan day, tell people which places never got imagery: one bell notice and one e-mail per run, sent once.

    Places without imagery are retried all day (see the retry window); this runs after that window has closed for the run's day.
    """
    now = (now_utc or datetime.now(timezone.utc)).replace(tzinfo=None)
    config = with_ops_read(lambda conn: conn.execute("SELECT timezone FROM monitoring_scan_config WHERE config_id = 'default'").fetchone())
    tz = str(config[0]) if config and config[0] else "Asia/Kolkata"
    oldest = (now - timedelta(days=3)).date()
    runs = with_ops_read(lambda conn: conn.execute(
        """SELECT r.run_id, r.logical_local_date FROM monitoring_scan_runs r
            WHERE r.status IN ('completed', 'completed_with_errors') AND r.logical_local_date >= ?
              AND NOT EXISTS (SELECT 1 FROM monitoring_missing_reports m WHERE m.run_id = r.run_id)""", [oldest]).fetchall())
    sent = 0
    for run_id, logical_date in runs:
        if now < _retry_window_end_utc(logical_date, tz):
            continue                                              # the day is not over: places are still being retried
        rows = with_ops_read(lambda conn: conn.execute(
            f"""SELECT COALESCE(l.location_name, 'Place ' || CAST(si.location_id AS VARCHAR)), si.status
                  FROM monitoring_scan_items si LEFT JOIN monitoring_locations l ON l.location_id = si.location_id
                 WHERE si.run_id = ? AND ({_MISSING_ITEM_SQL}) ORDER BY 1""", [str(run_id)]).fetchall())
        reason = {"skipped": "", "baseline_missing": " (the previous day's imagery is also missing)", "failed": " (the scan failed after several tries)"}
        names = [f"{n}{reason.get(str(st), '')}" for n, st in rows]
        alert_id: int | None = None
        email_ok, detail = False, ""
        if names:
            base = (os.environ.get("FORTRESS_PUBLIC_BASE_URL") or os.environ.get("GEOINT_PUBLIC_BASE_URL") or "").rstrip("/")
            link = f"{base}/#/data" if base else ""
            day = str(logical_date)[:10]
            try:
                alert_id, _new = create_missing_imagery_alert(run_id=str(run_id), logical_date=day, regions=names, deep_link=link or "/#/data")
            except Exception:
                logger.exception("Could not create the missing-imagery notice for run %s", run_id)
            try:
                email_ok, detail = send_missing_imagery_email(day, names, link)
            except Exception as exc:  # noqa: BLE001 - mail trouble never stops the scheduler
                logger.exception("Could not e-mail the missing-imagery report for run %s", run_id)
                email_ok, detail = False, str(exc)
            try:
                update_missing_imagery_delivery(str(run_id), email_sent=email_ok, email_error=None if email_ok else (detail or "not sent"))
            except Exception:
                logger.exception("Could not record the delivery of the missing-imagery report for run %s", run_id)
            sent += 1
        with_ops_write(lambda conn: conn.execute(
            "INSERT INTO monitoring_missing_reports (run_id, logical_local_date, created_at_utc, missing_count, regions_json, alert_id, email_sent, email_detail) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [str(run_id), logical_date, now, len(names), json.dumps(names), alert_id, bool(email_ok), (detail or "")[:500]]))
    return sent


_MANUAL_RUN_FRESH_MINUTES = 30


def scheduler_claim_due() -> str | None:
    """Create/claim today's logical run, or return a queued manual run."""
    auto_scan = _fortress_runtime_enabled()
    now_utc = datetime.now(timezone.utc)
    config = with_ops_read(lambda conn: conn.execute("SELECT * FROM monitoring_scan_config WHERE config_id = 'default'").fetchone())
    if not config:
        return None
    names = ["config_id", "name", "enabled", "frequency", "local_time", "timezone", "location_scope", "acquisition_policy", "ingestion_mode", "lookback_days", "max_scene_cloud_percent", "min_tile_coverage_percent", "planet_zoom_level", "change_model", "change_threshold", "max_cloud_percent", "min_valid_pixel_percent", "alert_enabled", "min_changed_area_percent", "min_changed_area_sq_m", "min_feature_count", "dry_run", "recipient_emails", "created_at", "updated_at", "updated_by"]
    cfg = dict(zip(names, config))
    state = with_ops_read(lambda conn: conn.execute("SELECT paused FROM monitoring_scheduler_state WHERE state_id = 1").fetchone())
    if state and state[0]:
        return None
    local_now = now_utc.astimezone(ZoneInfo(cfg["timezone"]))
    hour, minute = (int(part) for part in str(cfg["local_time"]).split(":", 1))
    logical_date = local_now.date()
    extra_cfg = with_ops_read(lambda conn: conn.execute("SELECT weekdays, monthday FROM monitoring_scan_config WHERE config_id = 'default'").fetchone())
    places_due = schedule.due_on(cfg["frequency"], extra_cfg[0] if extra_cfg else None, logical_date, extra_cfg[1] if extra_cfg else 1)      # the daily/weekly choice for the monitored places
    ops_due = auto_scan and _auto_operations_due(logical_date)                                           # an operation switched to automatic has its own days
    scheduled = auto_scan and (local_now.hour, local_now.minute) >= (hour, minute) and ((bool(cfg["enabled"]) and places_due) or ops_due)
    # Manual runs may target a historical/test date. Always drain the oldest
    # queued run before evaluating whether today's scheduled run already
    # exists; otherwise a completed current-day run can strand the manual run.
    if auto_scan:
        queued = with_ops_read(lambda conn: conn.execute("SELECT run_id FROM monitoring_scan_runs WHERE status = 'queued' ORDER BY scheduled_for_utc LIMIT 1").fetchone())
    else:
        # The automatic daily scan is off: only a run an administrator queued just now is honoured. Older queued rows
        # (left over from a period when scanning was disabled) are never started behind anyone's back.
        fresh_after = now_utc.replace(tzinfo=None) - timedelta(minutes=_MANUAL_RUN_FRESH_MINUTES)
        queued = with_ops_read(lambda conn: conn.execute(
            "SELECT run_id FROM monitoring_scan_runs WHERE status = 'queued' AND scheduled_for_utc >= ? ORDER BY scheduled_for_utc LIMIT 1",
            [fresh_after]).fetchone())
    if queued:
        return queued[0]
    existing = with_ops_read(lambda conn: conn.execute(
        """SELECT run_id, status, skipped_locations, baseline_missing_locations, next_retry_at_utc, failed_locations
             FROM monitoring_scan_runs
            WHERE config_id = 'default' AND logical_local_date = ?""",
        [logical_date],
    ).fetchone())
    if existing and existing[1] in {"queued", "running", "paused", "cancelled"}:
        return None                       # a cancelled day stays cancelled until someone resumes it
    if existing and existing[1] in {"completed", "completed_with_errors"}:
        # Places still waiting for imagery are retried until the local end of the day, for a manual run as well as the automatic one.
        retry_at = existing[4]
        if int(existing[2] or 0) + int(existing[3] or 0) + int(existing[5] or 0) <= 0:
            return None
        retryable = with_ops_read(
            lambda conn: conn.execute(
                """SELECT COUNT(*) FROM monitoring_scan_items
                    WHERE run_id = ? AND (
                        (status = 'skipped' AND error_code = 'no_imagery')
                        OR (status = 'baseline_missing' AND (error_code = 'baseline_missing' OR error_code IS NULL))
                    OR (status = 'failed' AND attempt_count < 3 AND COALESCE(error_code, '') NOT IN ('planet_auth', 'planet_quota', 'planet_bad_request'))
                    )""",
                [str(existing[0])],
            ).fetchone()[0]
        )
        if retryable <= 0:
            with_ops_write(
                lambda conn: conn.execute(
                    """UPDATE monitoring_scan_runs
                          SET next_retry_at_utc = NULL,
                              current_message = 'No missing current-day or consecutive-day imagery remains to retry'
                        WHERE run_id = ?""",
                    [str(existing[0])],
                )
            )
            return None
        next_retry_at = _next_missing_retry_at(logical_date, cfg["timezone"], now_utc)
        if next_retry_at is None:
            with_ops_write(
                lambda conn: conn.execute(
                    """UPDATE monitoring_scan_runs
                          SET next_retry_at_utc = NULL,
                              current_message = 'No complete current-day/consecutive-day pair before local end of day; deferred until the next daily scan'
                        WHERE run_id = ?""",
                    [str(existing[0])],
                )
            )
            return None
        if retry_at is None:
            # Backfill retry scheduling for a completed run created by an
            # older backend version. Do not immediately rescan on deployment;
            # give the external acquisition/catalog pipeline one retry period.
            with_ops_write(
                lambda conn: conn.execute(
                    "UPDATE monitoring_scan_runs SET next_retry_at_utc = ? WHERE run_id = ?",
                    [next_retry_at, str(existing[0])],
                )
            )
            return None
        if retry_at > now_utc.replace(tzinfo=None):
            return None

        def requeue_missing(conn: Any) -> str | None:
            run_id = str(existing[0])
            eligible = conn.execute(
                """SELECT COUNT(*) FROM monitoring_scan_items
                    WHERE run_id = ? AND (
                        (status = 'skipped' AND error_code = 'no_imagery')
                        OR (status = 'baseline_missing' AND (error_code = 'baseline_missing' OR error_code IS NULL))
                    OR (status = 'failed' AND attempt_count < 3 AND COALESCE(error_code, '') NOT IN ('planet_auth', 'planet_quota', 'planet_bad_request'))
                    )""",
                [run_id],
            ).fetchone()[0]
            if int(eligible or 0) <= 0:
                conn.execute(
                    """UPDATE monitoring_scan_runs
                          SET next_retry_at_utc = NULL,
                              current_message = 'No missing current-day or consecutive-day imagery remains to retry'
                        WHERE run_id = ?""",
                    [run_id],
                )
                return None
            conn.execute(
                """UPDATE monitoring_scan_items
                      SET status = 'queued', stage = 'queued', progress_percent = 0,
                          message = 'Waiting for the current-day imagery retry',
                          imagery_run_id = NULL, change_run_id = NULL,
                          error_code = NULL, error_message = NULL,
                          started_at_utc = NULL, finished_at_utc = NULL
                    WHERE run_id = ? AND (
                        (status = 'skipped' AND error_code = 'no_imagery')
                        OR (status = 'baseline_missing' AND (error_code = 'baseline_missing' OR error_code IS NULL))
                    OR (status = 'failed' AND attempt_count < 3 AND COALESCE(error_code, '') NOT IN ('planet_auth', 'planet_quota', 'planet_bad_request'))
                    )""",
                [run_id],
            )
            conn.execute(
                """UPDATE monitoring_scan_runs
                      SET status = 'queued', stage = 'queued', progress_percent = 0,
                          current_item_id = NULL, current_location_name = NULL,
                          current_message = 'Retrying locations without complete consecutive-day imagery',
                          next_retry_at_utc = NULL, started_at_utc = NULL,
                          finished_at_utc = NULL
                    WHERE run_id = ?""",
                [run_id],
            )
            return run_id

        return with_ops_write(requeue_missing)
    if not scheduled:
        return None
    # Create the queued run immediately.  The scan worker performs scoped
    # historical/live catalog synchronization after its item queue exists, so
    # a slow full pre-ingested catalog pass cannot hide the daily run from the
    # progress UI or delay the scheduled start.
    return create_scan_run(logical_date, now_utc.replace(tzinfo=None), force=False, automatic=True, include_places=bool(cfg["enabled"]) and places_due)


# Extra scan targets for the AUTOMATIC daily run (e.g. a customer's border operations an administrator switched to automatic).
# Each provider is called inside the run-creation transaction and returns location ids that already exist as active locations.
_auto_target_providers: list[Callable[..., list[int]]] = []
_auto_due_providers: list[Callable[..., bool]] = []


def register_auto_target_provider(provider: Callable[..., list[int]], due: Callable[..., bool] | None = None) -> None:
    """``provider(conn, logical_date)`` returns the extra targets for that day; ``due(conn, logical_date)`` says whether any is due on it."""
    if provider not in _auto_target_providers:
        _auto_target_providers.append(provider)
    if due is not None and due not in _auto_due_providers:
        _auto_due_providers.append(due)


def _auto_operations_due(logical_date: date) -> bool:
    """Does any operation switched to automatic have this day on its schedule?"""
    if not _auto_due_providers:
        return False

    def read(conn: Any) -> bool:
        for provider in _auto_due_providers:
            try:
                if provider(conn, logical_date):
                    return True
            except Exception:  # noqa: BLE001 - one provider failing must never stop the daily scan
                logger.exception("An automatic scan schedule provider failed")
        return False

    return bool(with_ops_read(read))


def create_scan_run(
    logical_date: date,
    scheduled_for_utc: datetime | None = None,
    force: bool = False,
    location_ids: list[int] | None = None,
    *,
    compare_two_dates: bool = False,
    requested_before_date: date | None = None,
    requested_after_date: date | None = None,
    automatic: bool = False,
    include_places: bool = True,
    allow_border: bool = False,
    config_id: str = "default",
    email_alerts: bool = True,
) -> str:
    run_id = new_id()
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    def write(conn: Any) -> str:
        existing = conn.execute("SELECT run_id, status FROM monitoring_scan_runs WHERE config_id = ? AND logical_local_date = ?", [config_id, logical_date]).fetchone()
        if existing and not force:
            return str(existing[0])
        if existing and force and existing[1] in {"running", "paused"}:
            # Never delete a live worker's queue from a second manual click.
            return str(existing[0])
        if existing and force:
            conn.execute("DELETE FROM monitoring_scan_items WHERE run_id = ?", [existing[0]])
            conn.execute("DELETE FROM monitoring_scan_control WHERE run_id = ?", [existing[0]])
            conn.execute("DELETE FROM monitoring_missing_reports WHERE run_id = ?", [existing[0]])
            conn.execute("""UPDATE monitoring_scan_runs
                               SET status = 'queued', stage = 'queued', progress_percent = 0,
                                   scheduled_for_utc = COALESCE(?, scheduled_for_utc),
                                   compare_two_dates = ?, requested_before_date = ?, requested_after_date = ?,
                                   current_item_id = NULL, current_location_name = NULL,
                                   current_message = NULL, started_at_utc = NULL,
                                   finished_at_utc = NULL, error_summary = NULL,
                                   succeeded_locations = 0, failed_locations = 0,
                                   skipped_locations = 0, baseline_missing_locations = 0,
                                   alert_count = 0
                             WHERE run_id = ?""", [scheduled_for_utc, compare_two_dates, requested_before_date, requested_after_date, existing[0]])
            target_id = str(existing[0])
        else:
            conn.execute(
                """INSERT INTO monitoring_scan_runs (
                       run_id, config_id, logical_local_date, compare_two_dates,
                       requested_before_date, requested_after_date,
                       scheduled_for_utc, status
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued')""",
                [run_id, config_id, logical_date, compare_two_dates, requested_before_date, requested_after_date, scheduled_for_utc],
            )
            target_id = run_id
        # E-mails off: the run must be created muted or not at all. The default path never touches the column (so a daily run cannot be
        # affected by it), and a reused row has any earlier mute cleared.
        if not email_alerts:
            conn.execute("ALTER TABLE monitoring_scan_runs ADD COLUMN IF NOT EXISTS email_alerts BOOLEAN")
            conn.execute("UPDATE monitoring_scan_runs SET email_alerts = FALSE WHERE run_id = ?", [target_id])
        elif existing and force and conn.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'monitoring_scan_runs' AND column_name = 'email_alerts'").fetchone():
            conn.execute("UPDATE monitoring_scan_runs SET email_alerts = TRUE WHERE run_id = ?", [target_id])
        # Border-corridor targets (source 'border') are only ever scanned when an administrator names them in an operation;
        # "every active location" means the monitored list, never thousands of corridor blocks.
        rows = conn.execute("SELECT l.location_id, a.aoi_id, COALESCE(l.source, '') FROM monitoring_locations l LEFT JOIN monitoring_location_aois a ON a.location_id = l.location_id AND a.active = true WHERE l.active = true ORDER BY l.location_id").fetchall()
        if location_ids:
            selected = {int(location_id) for location_id in location_ids}
            rows = [row for row in rows if int(row[0]) in selected and (allow_border or row[2] != "border")]
        else:
            rows = [row for row in rows if row[2] != "border"]
            if automatic and not include_places:
                rows = []                 # today is not a scan day for the monitored places: only the operations that are due run
            if automatic:
                extra: set[int] = set()
                for provider in _auto_target_providers:
                    try:
                        extra.update(int(i) for i in provider(conn, logical_date))
                    except Exception:  # noqa: BLE001 - one provider failing must never cancel the daily scan
                        logger.exception("An automatic scan target provider failed")
                have = {int(r[0]) for r in rows}
                everything = conn.execute("SELECT l.location_id, a.aoi_id, COALESCE(l.source, '') FROM monitoring_locations l LEFT JOIN monitoring_location_aois a ON a.location_id = l.location_id AND a.active = true WHERE l.active = true").fetchall()
                rows += [r for r in everything if int(r[0]) in extra and int(r[0]) not in have]
        rows = [row[:2] for row in rows]
        for location_id, aoi_id in rows:
            conn.execute("INSERT INTO monitoring_scan_items (item_id, run_id, location_id, aoi_id, status, stage, progress_percent, message) VALUES (?, ?, ?, ?, 'queued', 'queued', 0, 'Waiting for worker')", [new_id(), target_id, location_id, aoi_id])
        conn.execute("UPDATE monitoring_scan_runs SET total_locations = ? WHERE run_id = ?", [len(rows), target_id])
        return target_id

    return with_ops_write(write)


def scheduler_loop(stop_event: threading.Event) -> None:
    """Dedicated single scheduler loop for the backend process."""
    # Keep manual starts and resumed scans responsive without making the
    # scheduler spin continuously while idle. The value remains operator-tunable.
    poll = max(1, int(os.environ.get("FORTRESS_SCHEDULER_POLL_SECONDS", "2")))
    worker_id = os.environ.get("HOSTNAME", "fortress-backend")
    while not stop_event.is_set():
        try:
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            lease_until = now + timedelta(seconds=max(60, poll * 3))

            def claim_lease(conn: Any) -> bool:
                state = conn.execute("SELECT worker_id, lease_until_utc FROM monitoring_scheduler_state WHERE state_id = 1").fetchone()
                if state and state[0] and state[0] != worker_id and state[1] and state[1] > now:
                    return False
                conn.execute("UPDATE monitoring_scheduler_state SET worker_id = ?, lease_until_utc = ?, last_heartbeat_utc = ?, updated_at = ? WHERE state_id = 1", [worker_id, lease_until, now, now])
                return True

            if with_ops_write(claim_lease):
                _recover_orphaned_cancellations(worker_id)
                _recover_orphaned_runs()
                _repair_border_alerts()
                _repair_place_alerts()
                try:
                    from fortress.modules.imagery.places.application import places_sync

                    places_sync.reconcile_if_due()           # a place missing from the catalog or the chatbot's table is added there (start-up, then hourly)
                except Exception:
                    logger.exception("Fortress place sync failed")
                try:
                    finalize_missing_reports()              # after the day's retry window: one notice + e-mail for places that never had imagery
                except Exception:
                    logger.exception("Fortress missing-imagery report failed")
                run_id = scheduler_claim_due()
                if run_id:
                    run_scan(run_id)
                else:
                    from fortress.modules.medium_resolution.daily_scan.application import ingest

                    check_id = ingest.claim_due()          # the daily picture check (12:00 AM by default), if it is switched on and due
                    if check_id:
                        ingest.run_check(check_id)
                    try:
                        from fortress.modules.imagery.retention.application import retention

                        retention.run_retention()          # expire scan output folders that are already fully stored in the database
                    except Exception:
                        logger.exception("Fortress scan output retention failed")
                with_ops_write(lambda conn: conn.execute("UPDATE monitoring_scheduler_state SET lease_until_utc = NULL, last_heartbeat_utc = ?, updated_at = ? WHERE state_id = 1 AND worker_id = ?", [datetime.now(timezone.utc).replace(tzinfo=None), datetime.now(timezone.utc).replace(tzinfo=None), worker_id]))
        except Exception:
            logger.exception("Fortress scheduler tick failed")
        stop_event.wait(poll)
