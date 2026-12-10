"""Fortress settings, audit, and auto-scan toggle APIs."""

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

def _public_mosaic_id(value: Any) -> int | str | None:
    """Serialize live BIGINT IDs without losing precision in JavaScript."""
    if value is None:
        return None
    mosaic_id = int(value)
    return str(mosaic_id) if mosaic_id < 0 else mosaic_id

CONFIG_FIELDS = (
    "config_id", "name", "enabled", "frequency", "local_time", "timezone",
    "location_scope", "acquisition_policy", "ingestion_mode", "lookback_days",
    "max_scene_cloud_percent", "min_tile_coverage_percent", "planet_zoom_level",
    "change_model", "change_threshold", "max_cloud_percent", "min_valid_pixel_percent",
    "alert_enabled", "min_changed_area_percent", "min_changed_area_sq_m",
    "min_feature_count", "dry_run", "recipient_emails", "created_at", "updated_at",
    "updated_by", "weekdays", "monthday",
)


class FortressSettingsUpdate(BaseModel):
    enabled: Optional[bool] = None        # accepted for older clients and ignored: use POST /fortress/scan/auto
    frequency: str = "daily"
    weekdays: list[int] = Field(default_factory=lambda: list(_schedule.ALL_DAYS))     # for a weekly scan: 0 = Monday ... 6 = Sunday
    monthday: int = 1                                                                 # for a monthly scan: 1-31 (clamped in shorter months), or -1 = the last day
    local_time: str = "10:00"
    timezone: str = "Asia/Kolkata"
    location_scope: str = "all_enabled"
    acquisition_policy: str = "latest_available"
    ingestion_mode: str = "auto"
    lookback_days: int = Field(0, ge=0, le=30)
    max_scene_cloud_percent: float = Field(30, ge=0, le=100)
    min_tile_coverage_percent: float = Field(50, ge=0, le=100)
    planet_zoom_level: int = Field(15, ge=0, le=18)
    change_model: str = "mccanet"
    change_threshold: float = Field(0.5, ge=0, le=1)
    max_cloud_percent: float = Field(60, ge=0, le=100)
    min_valid_pixel_percent: float = Field(50, ge=0, le=100)
    alert_enabled: bool = True
    min_changed_area_percent: float = Field(0, ge=0, le=100)
    min_changed_area_sq_m: float = Field(500, ge=500)      # 500 m² is the floor the scan applies anyway; a smaller number would only be silently raised
    min_feature_count: int = Field(0, ge=0)
    dry_run: bool = False

    @field_validator("frequency")
    @classmethod
    def validate_frequency(cls, value: str) -> str:
        if value not in _schedule.FREQUENCIES:
            raise ValueError("The scan can run every day, every week or every month")
        return value

    @model_validator(mode="after")
    def validate_weekdays(self) -> "FortressSettingsUpdate":
        self.frequency, self.weekdays = _schedule.validate(self.frequency, self.weekdays)
        self.monthday = _schedule.validate_monthday(self.frequency, self.monthday)
        return self

    @field_validator("ingestion_mode")
    @classmethod
    def validate_ingestion_mode(cls, value: str) -> str:
        if value not in {"auto", "planet", "preingested"}:
            raise ValueError("ingestion_mode must be auto, planet, or preingested")
        return value

    @field_validator("local_time")
    @classmethod
    def validate_time(cls, value: str) -> str:
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError("local_time must be HH:MM")
        return value

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("timezone must be a valid IANA timezone") from exc
        return value


def _config_dict(row: tuple | None) -> dict[str, Any]:
    if not row:
        raise HTTPException(status_code=503, detail="Scan settings are unavailable")
    result = dict(zip(CONFIG_FIELDS, row))
    # Keep the persisted/API-visible value aligned with the operational floor
    # even when an older client previously saved a smaller value.
    result["min_changed_area_sq_m"] = max(500.0, float(result.get("min_changed_area_sq_m") or 0))
    # ``enabled`` is the automatic daily scan switch. It is read-only here: only POST /fortress/scan/auto (password re-entry) changes it.
    result["enabled"] = bool(result.get("enabled"))
    result["weekdays"] = _schedule.parse_weekdays(result.get("weekdays")) or list(_schedule.ALL_DAYS)
    result["monthday"] = _schedule.parse_monthday(result.get("monthday"))
    result["schedule_text"] = _schedule.describe(result.get("frequency"), result["weekdays"], result["monthday"])
    result["created_at"] = str(result["created_at"]) if result.get("created_at") else None
    result["updated_at"] = str(result["updated_at"]) if result.get("updated_at") else None
    result["planet_api_key_configured"] = bool(os.environ.get("FORTRESS_PLANET_API_KEY", "").strip())
    result["planet_plan_id_configured"] = bool(os.environ.get("FORTRESS_PLANET_PLAN_ID", "").strip())
    result["planet_report_user_configured"] = bool(os.environ.get("FORTRESS_PLANET_REPORT_USER", "").strip())
    return result


def _get_config() -> dict[str, Any]:
    return with_ops_read(lambda conn: _config_dict(conn.execute("SELECT * FROM monitoring_scan_config WHERE config_id = 'default'").fetchone()))


def _audit(conn: Any, action: str, entity_type: str, entity_id: str | None, details: dict[str, Any] | None = None) -> None:
    conn.execute(
        "INSERT INTO monitoring_audit_log (audit_id, action, actor, entity_type, entity_id, details_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [new_id(), action, _scope.current_actor("api"), entity_type, entity_id, json.dumps(details or {}), datetime.now(timezone.utc).replace(tzinfo=None)],
    )


@router.get("/audit/events")
def list_activity_events(limit: int = Query(100, ge=1, le=500)) -> list[dict[str, Any]]:
    """Recent place and scan actions for the administrator activity screen."""
    rows = with_ops_read(lambda conn: conn.execute(
        "SELECT audit_id, action, actor, entity_type, entity_id, details_json, created_at FROM monitoring_audit_log ORDER BY created_at DESC LIMIT ?",
        [limit],
    ).fetchall())
    events = []
    for row in rows:
        try:
            details = json.loads(row[5] or "{}")
        except (TypeError, ValueError):
            details = {}
        events.append({"audit_id": row[0], "action": row[1], "actor": row[2], "entity_type": row[3],
                       "entity_id": row[4], "details": details, "created_at": str(row[6]) if row[6] else None})
    return events


_BORDER_SCAN_ADMIN_ROLES = frozenset({"customer_admin", "platform_admin"})


def _is_border_scan_admin(request: Request) -> bool:
    principal = request.scope.get("state", {}).get("geoint_principal")
    # With access control off there is no principal and no role boundary to apply.
    return principal is None or bool(_BORDER_SCAN_ADMIN_ROLES.intersection(getattr(principal, "roles", ())))


def _guard_selected_border_targets(request: Request, location_ids: list[int] | None) -> bool:
    """Block generic manual-scan access to border blocks unless the caller has an administrator role."""
    is_admin = _is_border_scan_admin(request)
    if is_admin or not location_ids:
        return is_admin
    selected = sorted({int(value) for value in location_ids})
    if not selected:
        return is_admin
    marks = ",".join("?" for _ in selected)
    has_border_target = with_ops_read(lambda conn: conn.execute(
        f"SELECT 1 FROM monitoring_locations WHERE source = 'border' AND location_id IN ({marks}) LIMIT 1", selected
    ).fetchone())
    if has_border_target:
        raise HTTPException(status_code=403, detail="Border scans are limited to administrators.")
    return is_admin


def _validate_scoped_scan_targets(location_ids: list[int] | None) -> list[int] | None:
    """Require a limited account to name only active, visible, non-border places.

    ``None`` is returned only for an unrestricted caller (Admin or access-off
    deployment), where the existing all-places behavior remains available.
    """
    allowed = _scope.visible_locations()
    if allowed is None:
        return location_ids
    selected = sorted({int(value) for value in (location_ids or [])})
    if not selected:
        raise HTTPException(status_code=400, detail="Choose one or more places you are allowed to scan.")
    if not set(selected).issubset(allowed):
        raise HTTPException(status_code=404, detail="Location not found")
    marks = ",".join("?" for _ in selected)
    rows = with_ops_read(lambda conn: conn.execute(
        f"SELECT location_id, active, COALESCE(source, '') FROM monitoring_locations WHERE location_id IN ({marks})",
        selected,
    ).fetchall())
    found = {int(row[0]) for row in rows}
    if found != set(selected) or any(not bool(row[1]) for row in rows):
        raise HTTPException(status_code=404, detail="Location not found")
    if any(str(row[2]) == "border" for row in rows):
        raise HTTPException(status_code=403, detail="Border scans are limited to administrators.")
    return selected


@router.get("/settings")
def get_fortress_settings() -> dict[str, Any]:
    return _get_config()


@router.put("/settings")
def update_fortress_settings(update: FortressSettingsUpdate) -> dict[str, Any]:
    payload = update.model_dump()
    payload["weekdays"] = _schedule.weekdays_text(payload.get("weekdays") or _schedule.ALL_DAYS)
    payload.pop("enabled", None)          # the automatic scan is switched only through POST /fortress/scan/auto (asks for the password)
    recipients = payload.get("recipient_emails")
    if recipients:
        _scope.validate_recipients(recipients if isinstance(recipients, list) else str(recipients).split(","))
    # Fortress is a once-per-day operational scan. A missing current-day
    # acquisition is deferred to the scheduler retry window; it must never
    # silently use a previous day's image.
    payload["lookback_days"] = 0
    payload["min_changed_area_sq_m"] = max(500.0, float(payload.get("min_changed_area_sq_m") or 0))
    # Ingestion is an automatic deployment policy, not a user-facing choice.
    # Keep the field in the API model for backwards compatibility with older
    # clients, but normalize every saved configuration to the safe default.
    payload["ingestion_mode"] = "auto"
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    def write(conn: Any) -> None:
        assignments = ", ".join(f"{key} = ?" for key in payload)
        conn.execute(f"UPDATE monitoring_scan_config SET {assignments}, updated_at = ?, updated_by = ? WHERE config_id = 'default'", [*payload.values(), now, _scope.current_actor("api")])
        _audit(conn, "settings.update", "scan_config", "default", {"fields": sorted(payload)})

    with_ops_write(write)
    return _get_config()


class AutoScanRequest(BaseModel):
    enabled: bool
    password: str = Field("", max_length=1024)


@router.post("/scan/auto")
def set_auto_scan(body: AutoScanRequest) -> dict[str, Any]:
    """Switch the automatic daily scan. Turning it OFF is always allowed; turning it ON asks for the signed-in administrator's password."""
    if body.enabled:
        verdict = _scope.confirm_password(body.password)
        if verdict == "locked":
            raise HTTPException(status_code=429, detail="Too many wrong passwords. Try again later.")
        if verdict != "ok":
            raise HTTPException(status_code=403, detail="That password is not correct." if verdict == "bad" else "Password confirmation is not available.")
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    def write(conn: Any) -> None:
        conn.execute("UPDATE monitoring_scan_config SET enabled = ?, updated_at = ?, updated_by = ? WHERE config_id = 'default'", [body.enabled, now, _scope.current_actor("api")])
        _audit(conn, "scan.auto_enable" if body.enabled else "scan.auto_disable", "scan_config", "default", {"enabled": body.enabled})

    with_ops_write(write)
    return _get_config()


@router.post("/settings/validate-planet")
def validate_planet() -> dict[str, Any]:
    return validate_credentials(os.environ.get("FORTRESS_PLANET_API_KEY", ""))


@router.post("/settings/test-email")
def test_email() -> dict[str, Any]:
    recipients = configured_alert_recipients()
    if not recipients:
        raise HTTPException(status_code=400, detail="Configure at least one recipient in Alert Email Configuration first")
    return {"accepted": False, "message": "Use the next scheduled change alert to verify delivery; no test message was sent."}


_OPERATION_KIND_LABEL = {"border": "Border scan", "region": "Region scan", "predefined": "Selected places", "coordinates": "New places"}


