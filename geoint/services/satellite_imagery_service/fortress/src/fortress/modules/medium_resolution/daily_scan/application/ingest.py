"""The daily picture check: find the places that have no picture in the database for a day and pick them up from the NAS.

Once a day (default 12:00 AM, local time) the check looks at the day that has just ended, lists every monitored place whose picture for
that day is not stored yet, and re-reads the NAS into the database (nothing is downloaded and nothing is written to the NAS). The outcome per place is ``ingested`` (found on the NAS and
added), ``unavailable`` (not on the NAS yet) or ``failed`` (the NAS could not be read). Switching it on needs the signed-in
administrator's password; an administrator can also run it by hand for any day.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from geoint.sdk.core.dates import dmy
from geoint.sdk.core.ops_schema import new_id, with_ops_read, with_ops_write

logger = logging.getLogger(__name__)

_CONFIG_NAMES = [
    "config_id", "name", "enabled", "frequency", "local_time", "timezone", "location_scope", "acquisition_policy", "ingestion_mode", "lookback_days",
    "max_scene_cloud_percent", "min_tile_coverage_percent", "planet_zoom_level", "change_model", "change_threshold", "max_cloud_percent", "min_valid_pixel_percent",
    "alert_enabled", "min_changed_area_percent", "min_changed_area_sq_m", "min_feature_count", "dry_run", "recipient_emails", "created_at", "updated_at", "updated_by",
]
_manual_lock = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _scan_config() -> dict[str, Any]:
    row = with_ops_read(lambda conn: conn.execute("SELECT * FROM monitoring_scan_config WHERE config_id = 'default'").fetchone())
    return dict(zip(_CONFIG_NAMES, row)) if row else {"timezone": "Asia/Kolkata", "planet_zoom_level": 15, "max_scene_cloud_percent": 30, "min_tile_coverage_percent": 50}


def _config() -> dict[str, Any]:
    def read(conn: Any) -> tuple:
        row = conn.execute("SELECT enabled, local_time, updated_by, updated_at FROM monitoring_ingest_config WHERE config_id = 'default'").fetchone()
        if not row:
            conn.execute("INSERT INTO monitoring_ingest_config (config_id, enabled, local_time, updated_at) VALUES ('default', false, '00:00', ?)", [_now()])
            return (False, "00:00", None, None)
        return row

    enabled, local_time, by, at = with_ops_write(read)
    return {"enabled": bool(enabled), "local_time": str(local_time), "updated_by": by, "updated_at": at.isoformat(timespec="seconds") if at else None}


def day_to_check(now_utc: datetime | None = None) -> date:
    """The day that has just ended in the configured time zone (the one whose pictures should all exist by now)."""
    tz = ZoneInfo(str(_scan_config().get("timezone") or "Asia/Kolkata"))
    return (((now_utc or datetime.now(timezone.utc))).astimezone(tz) - timedelta(days=1)).date()


# ------------------------------------------------------------------------------------------------ settings and status
def set_auto(enabled: bool, local_time: str | None, actor: str) -> dict[str, Any]:
    from fortress.api.routes import _audit

    _config()                                    # makes sure the row exists (outside the write below: write transactions do not nest)

    def write(conn: Any) -> None:
        conn.execute("UPDATE monitoring_ingest_config SET enabled = ?, local_time = COALESCE(?, local_time), updated_at = ?, updated_by = ? WHERE config_id = 'default'", [enabled, local_time, _now(), actor])
        _audit(conn, "ingest.auto_enable" if enabled else "ingest.auto_disable", "ingest_config", "default", {"enabled": enabled, "local_time": local_time})

    with_ops_write(write)
    return status()


def _check_row(r: Any) -> dict[str, Any]:
    keys = ("check_id", "checked_date", "trigger", "status", "started_at_utc", "finished_at_utc", "total_places", "missing_places", "ingested_places", "unavailable_places", "failed_places", "message", "started_by", "scope", "progress_percent", "stage")
    d = dict(zip(keys, r))
    d["checked_date"] = str(d["checked_date"])
    for k in ("started_at_utc", "finished_at_utc"):
        d[k] = d[k].isoformat(timespec="seconds") if d[k] else None
    return d


_CHECK_SQL = "SELECT check_id, checked_date, trigger, status, started_at_utc, finished_at_utc, total_places, missing_places, ingested_places, unavailable_places, failed_places, message, started_by, scope, progress_percent, stage FROM monitoring_ingest_checks"


def get_check(check_id: str) -> dict[str, Any] | None:
    def read(conn: Any) -> dict[str, Any] | None:
        row = conn.execute(_CHECK_SQL + " WHERE check_id = ?", [check_id]).fetchone()
        if not row:
            return None
        d = _check_row(row)
        d["items"] = [{"location_id": r[0], "location_name": r[1], "status": r[2], "message": r[3]} for r in conn.execute(
            "SELECT location_id, location_name, status, message FROM monitoring_ingest_items WHERE check_id = ? ORDER BY location_name", [check_id]).fetchall()]
        return d

    return with_ops_read(read)


_ACTIVE: set[str] = set()          # checks that are really running in THIS process
_CANCEL: set[str] = set()          # running checks an administrator asked to stop
_CANCELLED = "__cancelled__"


def cancel_running_check() -> str | None:
    """Ask the picture check that is running now to stop. It stops at its next step (nothing already added is removed); run it again
    to continue: a check only looks at what is still missing. Returns the check id, or ``None`` when none is running."""
    for check_id in list(_ACTIVE):
        _CANCEL.add(check_id)
        return check_id
    return None


def _recover_interrupted() -> None:
    """A check left 'running' by a restart will never finish: mark it stopped so it does not block the next one."""
    def write(conn: Any) -> None:
        rows = conn.execute("SELECT check_id FROM monitoring_ingest_checks WHERE status = 'running' AND started_at_utc < ?", [_now() - timedelta(seconds=90)]).fetchall()
        for (check_id,) in rows:
            if check_id not in _ACTIVE:
                conn.execute("UPDATE monitoring_ingest_checks SET status = 'failed', progress_percent = 100, stage = 'Stopped', finished_at_utc = ?, message = ? WHERE check_id = ?",
                             [_now(), "The check was interrupted (the server restarted). Run it again.", check_id])

    with_ops_write(write)


def status() -> dict[str, Any]:
    _recover_interrupted()
    cfg = _config()
    tz = str(_scan_config().get("timezone") or "Asia/Kolkata")

    def read(conn: Any) -> list[Any]:
        return conn.execute(_CHECK_SQL + " ORDER BY started_at_utc DESC NULLS LAST LIMIT 8").fetchall()

    recent = [_check_row(r) for r in with_ops_read(read)]
    running = next((c for c in recent if c["status"] == "running"), None)
    last = get_check(recent[0]["check_id"]) if recent else None
    return {**cfg, "timezone": tz, "will_check_day": day_to_check().isoformat(), "running": bool(running), "last": last, "recent": recent}


# ------------------------------------------------------------------------------------------------ starting a check
def _create_check(day: date, trigger: str, actor: str | None, scope: str = "All places") -> str | None:
    """A new check, unless one is already running (or, for the automatic one, today's already happened)."""
    check_id = new_id()
    _recover_interrupted()

    def write(conn: Any) -> str | None:
        stale = _now() - timedelta(hours=12)
        if conn.execute("SELECT 1 FROM monitoring_ingest_checks WHERE status = 'running' AND started_at_utc > ?", [stale]).fetchone():
            return None
        if trigger == "auto" and conn.execute("SELECT 1 FROM monitoring_ingest_checks WHERE trigger = 'auto' AND checked_date = ?", [day]).fetchone():
            return None
        conn.execute("INSERT INTO monitoring_ingest_checks (check_id, checked_date, trigger, status, started_at_utc, started_by, scope) VALUES (?, ?, ?, 'running', ?, ?, ?)", [check_id, day, trigger, _now(), actor, scope])
        return check_id

    return with_ops_write(write)


def claim_due() -> str | None:
    """The scheduler's call: start today's automatic check if it is switched on, due, and not done yet."""
    cfg = _config()
    if not cfg["enabled"]:
        return None
    tz = ZoneInfo(str(_scan_config().get("timezone") or "Asia/Kolkata"))
    now_local = datetime.now(timezone.utc).astimezone(tz)
    hour, minute = (int(part) for part in str(cfg["local_time"]).split(":", 1))
    if (now_local.hour, now_local.minute) < (hour, minute):
        return None
    return _create_check(day_to_check(), "auto", None)


def start_manual(day: date | None, actor: str, location_ids: list[int] | None = None, scope: str | None = None) -> str | None:
    """Run a check now, in the background, for ``day`` (default: the day that has just ended) and for every monitored place, or only
    ``location_ids``. ``None`` when one is already running."""
    ids = sorted({int(i) for i in location_ids}) if location_ids else None
    label = scope or (f"{len(ids)} chosen place{'s' if len(ids) != 1 else ''}" if ids else "All places")
    check_id = _create_check(day or day_to_check(), "manual", actor, label)
    if check_id:
        threading.Thread(target=run_check, args=(check_id, ids), name="fortress-ingest-check", daemon=True).start()
    return check_id


# ------------------------------------------------------------------------------------------------ the check itself
def _set(check_id: str, **values: Any) -> None:
    assignments = ", ".join(f"{k} = ?" for k in values)
    with_ops_write(lambda conn: conn.execute(f"UPDATE monitoring_ingest_checks SET {assignments} WHERE check_id = ?", [*values.values(), check_id]))


def _record(check_id: str, location_id: int, name: str, status_: str, message: str) -> None:
    with_ops_write(lambda conn: conn.execute(
        "INSERT INTO monitoring_ingest_items (check_id, location_id, location_name, status, message) VALUES (?, ?, ?, ?, ?) ON CONFLICT (check_id, location_id) DO UPDATE SET status = excluded.status, message = excluded.message",
        [check_id, location_id, name, status_, message[:400]]))


def _nas_sync(check_id: str, ids: list[int] | None) -> str | None:
    """Re-read the NAS into the database (the same job as the historical sync), mirroring its progress into the check.
    Returns an error text, or ``None`` when it finished."""
    from fortress.modules.medium_resolution.daily_scan.application.pipeline import create_preingest_sync_job, run_preingest_sync_job

    job = create_preingest_sync_job(set(ids) if ids else None)
    job_id = str(job["job_id"])
    if job.get("created"):
        # Only the missing places' folders, only their pictures: seconds, and it never holds the database for the whole NAS.
        threading.Thread(target=run_preingest_sync_job, args=(job_id, set(ids) if ids else None, bool(ids)), name="fortress-nas-sync", daemon=True).start()
    while True:
        if check_id in _CANCEL:
            return _CANCELLED
        row = with_ops_read(lambda conn: conn.execute("SELECT status, progress_percent, message, error_message FROM monitoring_catalog_sync_jobs WHERE job_id = ?", [job_id]).fetchone())
        if not row:
            return "The Data Store check could not be started."
        status_, pct, message, error = row
        _set(check_id, progress_percent=int(10 + min(100.0, float(pct or 0)) * 0.8), stage=str(message or "Reading the Data Store")[:200])
        if status_ in ("completed", "completed_with_errors"):
            return None
        if status_ == "failed":
            return str(error or message or "The Data Store could not be read.")[:300]
        time.sleep(2)


def run_check(check_id: str, location_ids: list[int] | None = None) -> None:
    _ACTIVE.add(check_id)
    try:
        _run_check(check_id, location_ids)
    finally:
        _ACTIVE.discard(check_id)
        _CANCEL.discard(check_id)


def _run_check(check_id: str, location_ids: list[int] | None = None) -> None:
    """Look at the NAS only: list the places missing a picture for the day, re-read the NAS into the database, list them again.
    A place that is no longer missing was ``ingested`` (found on the NAS and added); one still missing is ``unavailable`` (not on the NAS yet)."""
    from fortress.api.routes import ScanPreflightRequest, _missing_requested_imagery

    row = with_ops_read(lambda conn: conn.execute("SELECT checked_date FROM monitoring_ingest_checks WHERE check_id = ?", [check_id]).fetchone())
    if not row:
        return
    day = row[0]
    try:
        if location_ids:
            places = with_ops_read(lambda conn: [(int(r[0]), str(r[1])) for r in conn.execute(
                "SELECT location_id, location_name FROM monitoring_locations WHERE active = true AND location_id IN (SELECT UNNEST(?::INTEGER[])) ORDER BY location_name", [location_ids]).fetchall()])
        else:
            places = with_ops_read(lambda conn: [(int(r[0]), str(r[1])) for r in conn.execute(
                "SELECT location_id, location_name FROM monitoring_locations WHERE active = true AND COALESCE(source, '') <> 'border' ORDER BY location_name").fetchall()])
        ids = [i for i, _ in places]
        _set(check_id, total_places=len(places), progress_percent=3, stage="Looking for missing pictures")
        before = {int(m["location_id"]): str(m["location_name"]) for m in _missing_requested_imagery(ScanPreflightRequest(after_date=day, location_ids=ids))}
        _set(check_id, missing_places=len(before), progress_percent=8, stage="Reading the Data Store")
        problem = _nas_sync(check_id, sorted(before)) if before else None
        if problem == _CANCELLED or check_id in _CANCEL:
            _set(check_id, status="cancelled", progress_percent=100, stage="Cancelled", finished_at_utc=_now(),
                 message="The check was cancelled. Run it again to look for the pictures that are still missing.")
            return
        if problem:
            for location_id, name in before.items():
                _record(check_id, location_id, name, "failed", problem)
            _set(check_id, failed_places=len(before), status="failed", progress_percent=100, stage="Stopped", finished_at_utc=_now(), message=f"The Data Store could not be read: {problem}")
            return
        _set(check_id, progress_percent=94, stage="Updating the report")
        after = {int(m["location_id"]) for m in _missing_requested_imagery(ScanPreflightRequest(after_date=day, location_ids=ids))} if before else set()
        added = 0
        for location_id, name in before.items():
            if location_id in after:
                _record(check_id, location_id, name, "unavailable", "Not in the Data Store yet.")
            else:
                added += 1
                _record(check_id, location_id, name, "ingested", f"Found in the Data Store and added to the database for {dmy(day)}.")
        message = (f"Every one of the {len(places)} places already has its picture for {dmy(day)}." if not before
                   else f"{len(before)} of {len(places)} places had no picture for {dmy(day)}: {added} found in the Data Store and added, {len(before) - added} not in the Data Store yet.")
        _set(check_id, ingested_places=added, unavailable_places=len(before) - added, failed_places=0, status="completed", progress_percent=100, stage="Done", finished_at_utc=_now(), message=message)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Daily picture check failed")
        _set(check_id, status="failed", progress_percent=100, stage="Stopped", finished_at_utc=_now(), message=str(exc)[:400])
