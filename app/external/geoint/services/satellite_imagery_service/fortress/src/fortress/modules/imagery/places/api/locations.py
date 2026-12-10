"""Monitored locations, AOI, and spreadsheet/GeoJSON import/export APIs."""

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

from fortress.modules.medium_resolution.daily_scan.api.scan import _location_rows
from fortress.modules.medium_resolution.daily_scan.api.settings import _audit

class LocationUpdate(BaseModel):
    location_name: Optional[str] = None
    active: Optional[bool] = None
    timezone: Optional[str] = None


class LocationCreate(BaseModel):
    """A new monitored location: just a name and where it is."""
    location_name: str = Field(..., min_length=2, max_length=120)
    center_lat: float = Field(..., ge=-90, le=90)
    center_lon: float = Field(..., ge=-180, le=180)
    radius_m: float = Field(3000, gt=0, le=100_000)
    timezone: Optional[str] = None
    password: str = Field("", max_length=1024)
    confirm_overlap: bool = False       # the person saw that this overlaps places already monitored and still wants it


class AoiUpdate(BaseModel):
    center_lat: float = Field(..., ge=-90, le=90)
    center_lon: float = Field(..., ge=-180, le=180)
    radius_m: float = Field(..., gt=0, le=500_000)
    square_mode: str = "bounding"


class ImportCommitRequest(BaseModel):
    import_id: str
    password: str = Field("", max_length=1024)  # user-role password confirmation
    confirm_overlap: bool = False       # add rows that overlap places already monitored (they are skipped, and listed, otherwise)


class ImportEditRequest(BaseModel):
    rows: list[dict[str, Any]]


@router.get("/locations")
def list_locations(active_only: bool = True) -> list[dict[str, Any]]:
    locations = _scope.filter_rows(with_ops_read(lambda conn: _location_rows(conn)))     # region scope
    # Border-corridor blocks (source 'border') belong to the border operations, not to the monitored list.
    return [location for location in locations if (not active_only or location["active"]) and location["source"] != "border"]


def _norm_name(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _sync_catalog_location(location_id: int) -> None:
    """Keep the customer's catalog (what the timeline, trend and sector assignments read) in step with a UI-managed location."""
    from geoint.sdk.core.mosaic_catalog import register_location

    loc = with_ops_read(lambda conn: _location_rows(conn, location_id))
    if loc and loc[0]["source"] == "ui" and loc[0]["center_lat"] is not None:
        register_location(location_id=location_id, name=loc[0]["location_name"], lat=float(loc[0]["center_lat"]),
                          lon=float(loc[0]["center_lon"]), radius_m=float(loc[0]["radius_m"] or 3000))


def _known_locations() -> dict[int, str]:
    """Every place already in the catalog or here, by id: the pool new ids and name clashes are checked against."""
    from geoint.sdk.core.mosaic_catalog import catalog_locations

    known = {int(r["location_id"]): r.get("location_name") for src in ("historical", "live") for r in catalog_locations(src)}
    ops = with_ops_read(lambda conn: conn.execute("SELECT location_id, location_name FROM monitoring_locations WHERE COALESCE(source, '') <> 'border'").fetchall())
    known.update({int(r[0]): r[1] for r in ops})
    return known


def _max_places_per_person() -> int:
    try:
        return max(1, int(os.environ.get("FORTRESS_MAX_PLACES_PER_USER", "50")))
    except ValueError:
        return 50


def _check_place_limit() -> None:
    """A limited (non-administrator) person can add only so many places, so one account cannot fill the scan list or the Planet quota."""
    if _scope.visible_locations() is None:
        return
    actor = _scope.current_actor("api")
    have = with_ops_read(lambda conn: conn.execute("SELECT COUNT(*) FROM monitoring_locations WHERE created_by IS NOT DISTINCT FROM ? AND active = true", [actor]).fetchone()[0])
    if int(have) >= _max_places_per_person():
        raise HTTPException(status_code=409, detail={"code": "place_limit", "message": f"You already have {have} places; the limit is {_max_places_per_person()}. Remove one you no longer need first."})


def _overlap_gate(lat: float, lon: float, radius_m: float, polygon: Any, confirmed: bool) -> None:
    """An area that overlaps places already monitored is not refused, but the person must confirm it knowing how much is already covered (overlap.py)."""
    from fortress.modules.imagery.places.domain import overlap

    try:
        report = with_ops_read(lambda conn: overlap.analyse(conn, polygon=polygon, lat=lat, lon=lon, radius_m=radius_m))
    except Exception:  # noqa: BLE001 - a failed comparison must not stop a person adding a place
        logger.warning("Could not check the overlap of a new place", exc_info=True)
        return
    if report["overlaps"] and not confirmed:
        raise HTTPException(status_code=409, detail={"code": "overlap", "message": report["message"], **report})


def _add_location(known: dict[int, str], name: str, lat: float, lon: float, radius_m: float, tz: str | None, how: str, polygon: Any = None,
                  confirm_overlap: bool = False) -> int:
    """Add one monitored place (``known`` is updated, so a batch can reuse it). Records who added it and how. With ``polygon`` (a shapely Polygon) the place is that
    shape; ``lat/lon`` is then a point inside it and ``radius_m`` the radius of the circle with the same area (aoi_shapes.py)."""
    _check_place_limit()
    from geoint.sdk.core.mosaic_catalog import register_location
    from fortress.modules.medium_resolution.daily_scan.application.pipeline import _upsert_location_and_aoi

    name = re.sub(r"\s+", " ", name).strip()
    if len(_norm_name(name)) < 2:
        raise HTTPException(status_code=400, detail="Give the location a name")
    if tz:
        try:
            ZoneInfo(tz)
        except ZoneInfoNotFoundError as exc:
            raise HTTPException(status_code=400, detail="Invalid IANA timezone") from exc
    if any(_norm_name(existing) == _norm_name(name) for existing in known.values()):
        raise HTTPException(status_code=409, detail="A location with this name already exists")
    _overlap_gate(lat, lon, radius_m, polygon, confirm_overlap)
    location_id = (max(known) if known else 0) + 1
    actor = _scope.current_actor("api")

    def write(conn: Any) -> None:
        _upsert_location_and_aoi(conn, location_id, name, lat, lon, radius_m, source="ui", polygon=polygon)
        conn.execute("UPDATE monitoring_locations SET created_by = ?" + (", timezone = ?" if tz else "") + " WHERE location_id = ?", [actor, *([tz] if tz else []), location_id])
        _audit(conn, "location.create", "location", str(location_id), {"name": name, "lat": lat, "lon": lon, "radius_m": radius_m, "how": how, "shape": "polygon" if polygon is not None else "circle"})

    with_ops_write(write)
    try:
        register_location(location_id=location_id, name=name, lat=lat, lon=lon, radius_m=radius_m)
    except Exception as exc:  # noqa: BLE001 - never leave a half-added location behind
        logger.exception("Could not register new location %s in the catalog", location_id)
        with_ops_write(lambda conn: (conn.execute("DELETE FROM monitoring_location_aois WHERE location_id = ?", [location_id]),
                                     conn.execute("DELETE FROM monitoring_locations WHERE location_id = ?", [location_id])))
        raise HTTPException(status_code=502, detail="The location could not be added to the catalog; nothing was changed") from exc
    try:
        from geoint.sdk.core.master_db import ensure_canonical_locations
        with_ops_write(ensure_canonical_locations)   # so the chatbot knows the place at once, and its scan results can be stored
    except Exception:  # noqa: BLE001 - the next start-up and the first result storage do the same
        logger.exception("Could not add location %s to the canonical locations table", location_id)
    known[location_id] = name
    return location_id


@router.post("/locations", status_code=201)
def create_location(body: LocationCreate) -> dict[str, Any]:
    """Add a monitored location. It appears in the mosaic timeline, the trend list and the sector assignments straight away
    (imagery follows with the next scan or ingest); the person who added it can see it, and administrators can assign it to others."""
    if _scope.visible_locations() is not None:
        verdict = _scope.confirm_password(body.password)
        if verdict == "locked":
            raise HTTPException(status_code=429, detail="Too many wrong passwords. Try again later.")
        if verdict != "ok":
            raise HTTPException(
                status_code=403,
                detail="That password is not correct." if verdict == "bad" else "Password confirmation is not available.",
            )
    location_id = _add_location(_known_locations(), body.location_name, body.center_lat, body.center_lon, body.radius_m, body.timezone, "form", confirm_overlap=body.confirm_overlap)
    _scope.locations_created([location_id])
    return get_location(location_id)


_EXPORT_COLUMNS = ("location_name", "latitude", "longitude", "radius_m", "timezone", "active")


def _locations_workbook(rows: list[dict[str, Any]], template: bool) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Places"
    head = list(_EXPORT_COLUMNS) + ([] if template else ["location_id", "added_by", "added_on", "last_changed_by", "last_changed_on", "latest_picture"])
    ws.append(head)
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="DDE6F7")
    if template:
        ws.append(["Example place (delete this row)", 34.1234, 77.5678, 3000, "Asia/Kolkata", "yes"])
    for r in rows:
        ws.append([r["location_name"], r.get("center_lat"), r.get("center_lon"), r.get("radius_m"), r.get("timezone") or "", "yes" if r.get("active") else "no",
                   r["location_id"], r.get("created_by") or "", str(r["created_at"])[:19] if r.get("created_at") else "", r.get("updated_by") or "",
                   str(r.get("updated_at") or "")[:19] if r.get("updated_by") and r.get("updated_at") else "", str(r.get("last_imagery_date") or "")])
    for col, width in zip("ABCDEFGHIJKL", (34, 12, 12, 10, 18, 8, 12, 30, 20, 30, 20, 14)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    guide = wb.create_sheet("How to fill")
    for line in (
        "One place per row on the 'Places' sheet. Keep the first row (the column names).",
        "location_name: required, must be a new name to be added. A name that already exists updates that place instead.",
        "latitude, longitude: decimal degrees (for example 34.1234 and 77.5678). Required.",
        "radius_m: how far around the point to watch, in metres. Empty means 3000.",
        "timezone: optional, for example Asia/Kolkata. active: yes or no (default yes).",
        "The columns after 'active' (location_id, added_by ...) are for information; you can leave them out.",
        "Upload the file under Places > Add from Excel. You see what will be added before anything is saved.",
    ):
        guide.append([line])
    guide.column_dimensions["A"].width = 110
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/locations/export")
def export_locations(template: bool = False) -> Response:
    """The places this person can see as a real Excel file (or an empty template). Edit it, add rows, upload it again."""
    rows = [] if template else [r for r in _scope.filter_rows(with_ops_read(lambda conn: _location_rows(conn))) if r["source"] != "border"]
    name = "places-template.xlsx" if template else f"places-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.xlsx"
    return Response(_locations_workbook(rows, template), media_type=_XLSX, headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@router.get("/locations/import/template")
def export_location_template() -> Response:
    """Download a blank import sheet without exporting the caller's current place data."""
    return Response(_locations_workbook([], True), media_type=_XLSX,
                    headers={"Content-Disposition": 'attachment; filename="places-template.xlsx"', "Cache-Control": "no-store"})


@router.delete("/locations/{location_id}", status_code=204)
def delete_location(location_id: int) -> Response:
    """Remove a location that was added in the UI and has no imagery yet (a mistake). Everything else: disable it."""
    return _remove_location(location_id)


@router.delete("/locations/{location_id}/mine", status_code=204)
def delete_own_location(location_id: int) -> Response:
    """Let a place's author remove their own unused addition, without granting catalogue management."""
    actor = _scope.current_actor()
    if not actor:
        raise HTTPException(status_code=403, detail="Could not verify who added this place")
    return _remove_location(location_id, expected_actor=actor)


def _remove_location(location_id: int, *, expected_actor: str | None = None) -> Response:
    """Remove only UI-added places with no scan history; optionally require the original author."""
    from geoint.sdk.core.mosaic_catalog import unregister_location

    rows = with_ops_read(lambda conn: _location_rows(conn, location_id))
    if not rows:
        raise HTTPException(status_code=404, detail="Location not found")
    if expected_actor is not None and rows[0].get("created_by") != expected_actor:
        raise HTTPException(status_code=404, detail="Location not found")
    if rows[0]["source"] != "ui":
        raise HTTPException(status_code=409, detail="Only locations added here can be removed; disable this one instead")
    used = with_ops_read(lambda conn: conn.execute("SELECT (SELECT COUNT(*) FROM monitoring_imagery_runs WHERE location_id = ?) + (SELECT COUNT(*) FROM monitoring_scan_items WHERE location_id = ?)", [location_id, location_id]).fetchone()[0])
    if used:
        raise HTTPException(status_code=409, detail="This location already has scan results and cannot be removed; disable it instead")
    try:
        unregister_location(location_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    def write(conn: Any) -> None:
        if conn.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'locations'").fetchone():
            conn.execute("DELETE FROM locations WHERE location_id = ? AND COALESCE(source, '') = 'ui'", [location_id])   # the canonical copy (nothing refers to it: the place has no history)
        for table in ("monitoring_flight_detections", "monitoring_flight_runs", "monitoring_flight_places"):         # aircraft counts of this place (none can exist: it has no imagery; kept tidy)
            conn.execute(f"DELETE FROM {table} WHERE location_id = ?", [location_id])
        conn.execute("DELETE FROM monitoring_location_aois WHERE location_id = ?", [location_id])
        conn.execute("DELETE FROM monitoring_locations WHERE location_id = ?", [location_id])
        _audit(conn, "location.delete", "location", str(location_id), {"name": rows[0]["location_name"]})

    with_ops_write(write)
    return Response(status_code=204)


@router.get("/locations/{location_id}")
def get_location(location_id: int) -> dict[str, Any]:
    location = with_ops_read(lambda conn: _location_rows(conn, location_id))
    if not location:
        raise HTTPException(status_code=404, detail="Location not found")
    history = with_ops_read(lambda conn: [dict(zip(["aoi_id", "version", "center_lat", "center_lon", "radius_m", "square_mode", "source", "effective_from_utc", "effective_to_utc", "active"], row)) for row in conn.execute("SELECT aoi_id, version, center_lat, center_lon, radius_m, square_mode, source, effective_from_utc, effective_to_utc, active FROM monitoring_location_aois WHERE location_id = ? ORDER BY version DESC", [location_id]).fetchall()])
    location[0]["aoi_history"] = history
    return location[0]


@router.put("/locations/{location_id}")
def update_location(location_id: int, update: LocationUpdate) -> dict[str, Any]:
    values = {key: value for key, value in update.model_dump().items() if value is not None}
    if "timezone" in values:
        try:
            ZoneInfo(values["timezone"])
        except ZoneInfoNotFoundError as exc:
            raise HTTPException(status_code=400, detail="Invalid IANA timezone") from exc
    if values:
        actor = _scope.current_actor("api") or "api"
        changed_fields = sorted(values)
        values["updated_at"] = datetime.now(timezone.utc).replace(tzinfo=None)
        values["updated_by"] = actor
        def write(conn: Any) -> None:
            conn.execute(f"UPDATE monitoring_locations SET {', '.join(f'{key} = ?' for key in values)} WHERE location_id = ?", [*values.values(), location_id])
            _audit(conn, "location.update", "location", str(location_id), {"fields": changed_fields})
        with_ops_write(write)
        if "location_name" in values:
            _sync_catalog_location(location_id)
    return get_location(location_id)


@router.get("/locations/{location_id}/aoi")
def get_aoi(location_id: int) -> dict[str, Any]:
    location = get_location(location_id)
    return {"location_id": location_id, "active": {key: location.get(key) for key in ("aoi_id", "aoi_version", "center_lat", "center_lon", "radius_m", "square_mode", "aoi_geojson", "square_geojson")}, "history": location["aoi_history"]}


@router.post("/locations/{location_id}/aoi")
def update_aoi(location_id: int, update: AoiUpdate) -> dict[str, Any]:
    if update.square_mode not in {"bounding", "inscribed"}:
        raise HTTPException(status_code=400, detail="square_mode must be bounding or inscribed")

    def write(conn: Any) -> None:
        row = conn.execute("SELECT location_name FROM monitoring_locations WHERE location_id = ?", [location_id]).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Location not found")
        from fortress.modules.medium_resolution.daily_scan.application.pipeline import _circle_geojson, _square_geojson
        current = conn.execute("SELECT aoi_id, geometry_type FROM monitoring_location_aois WHERE location_id = ? AND active = true", [location_id]).fetchone()
        if current and str(current[1]) == "polygon":
            raise HTTPException(status_code=409, detail={"code": "drawn_area", "message": "This place is a drawn area; a point and radius cannot change its outline. Add the new outline as a new area instead."})
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        version = conn.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM monitoring_location_aois WHERE location_id = ?", [location_id]).fetchone()[0]
        if current:
            conn.execute("UPDATE monitoring_location_aois SET active = false, effective_to_utc = ? WHERE aoi_id = ?", [now, current[0]])
        circle = _circle_geojson(update.center_lat, update.center_lon, update.radius_m)
        square = _square_geojson(update.center_lat, update.center_lon, update.radius_m)
        aoi_id = new_id()
        conn.execute("""INSERT INTO monitoring_location_aois (aoi_id, location_id, version, center_lat, center_lon, radius_m, geometry_type, circle_geojson, square_geojson, aoi_geojson, square_mode, source, effective_from_utc, active, created_at) VALUES (?, ?, ?, ?, ?, ?, 'circle', ?, ?, ?, ?, 'ui', ?, true, ?)""", [aoi_id, location_id, version, update.center_lat, update.center_lon, update.radius_m, json.dumps(circle), json.dumps(square), json.dumps(circle), update.square_mode, now, now])
        actor = _scope.current_actor("api") or "api"
        conn.execute("UPDATE monitoring_locations SET updated_at = ?, updated_by = ? WHERE location_id = ?", [now, actor, location_id])
        conn.execute("UPDATE monitoring_location_aois SET created_by = ? WHERE aoi_id = ?", [actor, aoi_id])
        _audit(conn, "aoi.create", "location_aoi", aoi_id, {"location_id": location_id, "version": version})

    with_ops_write(write)
    _sync_catalog_location(location_id)
    return get_location(location_id)


def _normalize_header(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").strip().lower())


def _parse_bool(value: Any, default: bool = True) -> bool:
    if value is None or str(value).strip() == "":
        return default
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "no", "n", "off"}:
        return False
    raise ValueError("expected true or false")


def _parse_coordinate(value: Any, axis: str) -> float:
    """Accept decimal coordinates and common DMS spreadsheet values."""
    if value is None or str(value).strip() == "":
        raise ValueError(f"missing {axis}")
    text = str(value).strip().replace("º", "°").replace("′", "'").replace("″", '"')
    try:
        val = float(text)
        if axis == "latitude" and not -90 <= val <= 90:
            raise ValueError("latitude must be between -90 and 90")
        if axis == "longitude" and not -180 <= val <= 180:
            raise ValueError("longitude must be between -180 and 180")
        return val
    except ValueError as exc:
        if "between" in str(exc):
            raise
        pass
    match = re.fullmatch(
        r"([+-]?\d+(?:\.\d+)?)\s*(?:°|deg)\s*"
        r"(?:(\d+(?:\.\d+)?)\s*(?:'|min)\s*)?"
        r"(?:(\d+(?:\.\d+)?)\s*(?:\"|sec)\s*)?([NSEW])?",
        text,
        flags=re.IGNORECASE,
    )
    if not match:
        raise ValueError(f"invalid {axis} coordinate")
    degrees = float(match.group(1))
    minutes = float(match.group(2) or 0)
    seconds = float(match.group(3) or 0)
    # DDM validation: if minutes has a decimal part, seconds must be absent (DDM and DMS cannot mix)
    if minutes != int(minutes) and seconds != 0:
        raise ValueError(f"invalid {axis} coordinate — use DDM (decimal minutes) or DMS (deg/min/sec), not both")
    if minutes >= 60 or seconds >= 60:
        raise ValueError(f"invalid {axis} DMS coordinate")
    hemisphere = (match.group(4) or "").upper()
    if hemisphere and hemisphere not in ({"N", "S"} if axis == "latitude" else {"E", "W"}):
        raise ValueError(f"invalid {axis} hemisphere")
    sign = -1 if degrees < 0 or hemisphere in {"S", "W"} else 1
    result = sign * (abs(degrees) + minutes / 60 + seconds / 3600)
    if axis == "latitude" and not -90 <= result <= 90:
        raise ValueError("latitude must be between -90 and 90")
    if axis == "longitude" and not -180 <= result <= 180:
        raise ValueError("longitude must be between -180 and 180")
    return result


def _parse_import_bytes(filename: str, content: bytes) -> list[dict[str, Any]]:
    if len(content) > int(os.environ.get("FORTRESS_IMPORT_MAX_BYTES", "10485760")):
        raise ValueError("Import file is too large")
    suffix = Path(filename).suffix.lower()
    if suffix == ".csv":
        rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
    elif suffix == ".xlsx":
        from openpyxl import load_workbook
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=False)
        try:
            sheet = workbook.active
            rows = []
            for values in sheet.iter_rows(values_only=True):
                if any(isinstance(value, str) and value.lstrip().startswith("=") for value in values):
                    raise ValueError("Formula cells are not accepted; export values before uploading")
                rows.append(list(values))
                if len(rows) > int(os.environ.get("FORTRESS_IMPORT_MAX_ROWS", "5000")) + 1:
                    raise ValueError("Import has too many rows")
        finally:
            workbook.close()
    else:
        raise ValueError("Upload a .csv or .xlsx file")
    if not rows:
        raise ValueError("Import file is empty")
    headers = {_normalize_header(value): index for index, value in enumerate(rows[0]) if value is not None}
    aliases = {
        "location_id": ["locationid", "id"], "location_name": ["locationname", "location", "name"],
        "latitude": ["latitude", "lat"], "longitude": ["longitude", "lon", "lng"],
        "radius_m": ["radiusm", "radiusmeters", "radius"], "radius_km": ["radiuskm"], "aoi_km": ["aoikm", "aoikilometers", "aoi"],
        "active": ["active", "enabled"], "timezone": ["timezone", "tz"], "square_mode": ["squaremode"],
    }
    columns: dict[str, int] = {}
    for canonical, names in aliases.items():
        for name in names:
            if _normalize_header(name) in headers:
                columns[canonical] = headers[_normalize_header(name)]
                break
    if "location_id" not in columns and "location_name" not in columns:
        raise ValueError("Required column: location_name or location_id")
    if "latitude" not in columns or "longitude" not in columns:
        raise ValueError("Required columns: latitude and longitude")
    output: list[dict[str, Any]] = []
    max_rows = int(os.environ.get("FORTRESS_IMPORT_MAX_ROWS", "5000"))
    for row_number, row in enumerate(rows[1 : max_rows + 1], 2):
        if not any(value is not None and str(value).strip() for value in row):
            continue
        try:
            value = lambda key: row[columns[key]] if key in columns and columns[key] < len(row) else None
            lat = _parse_coordinate(value("latitude"), "latitude")
            lon = _parse_coordinate(value("longitude"), "longitude")
            radius_m_value = value("radius_m")
            radius_km_value = value("radius_km")
            aoi_km_value = value("aoi_km")
            if radius_m_value not in (None, ""):
                radius = float(radius_m_value)
            elif radius_km_value not in (None, ""):
                radius = float(radius_km_value) * 1000
            elif aoi_km_value not in (None, ""):
                radius = float(aoi_km_value) * 1000
            else:
                radius = float(os.environ.get("FORTRESS_DEFAULT_RADIUS_M", "3000"))
            if not -90 <= lat <= 90 or not -180 <= lon <= 180 or radius <= 0:
                raise ValueError("invalid WGS84 coordinate or radius")
            output.append({"row_number": row_number, "location_id": int(value("location_id")) if value("location_id") not in (None, "") else None, "location_name": str(value("location_name") or "").strip(), "center_lat": lat, "center_lon": lon, "radius_m": radius, "active": _parse_bool(value("active")), "timezone": str(value("timezone") or "").strip() or None, "square_mode": str(value("square_mode") or "bounding").strip().lower()})
        except (TypeError, ValueError) as exc:
            output.append({"row_number": row_number, "status": "rejected", "error": str(exc)})
    return output


def _resolve_import_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    locations = with_ops_read(lambda conn: conn.execute("SELECT location_id, location_name FROM monitoring_locations").fetchall())
    by_id = {int(row[0]): row for row in locations}
    by_name: dict[str, list[tuple]] = {}
    for row in locations:
        key = re.sub(r"[^a-z0-9]", "", str(row[1]).lower())
        by_name.setdefault(key, []).append(row)
    resolved = []
    seen_new: set[str] = set()
    for item in rows:
        if item.get("status") == "rejected":
            resolved.append(item)
            continue
        match = by_id.get(item["location_id"]) if item.get("location_id") is not None else None
        if not match:
            candidates = by_name.get(re.sub(r"[^a-z0-9]", "", item.get("location_name", "").lower()), [])
            match = candidates[0] if len(candidates) == 1 else None
            if len(candidates) > 1:
                item = {**item, "status": "ambiguous", "error": "location name matches multiple locations"}
        if not match and item.get("status") != "ambiguous":
            name = str(item.get("location_name") or "").strip()
            if len(_norm_name(name)) < 2:
                item = {**item, "status": "rejected", "error": "a new place needs a name"}
            elif _norm_name(name) in seen_new:
                item = {**item, "status": "rejected", "error": "the same name appears twice in this file"}
            else:
                seen_new.add(_norm_name(name))
                item = {**item, "location_id": None, "status": "new", "error": None}
        if match and not _scope.location_visible(match[0]):
            item = {**item, "status": "rejected", "error": "this place is not one of the places you can see"}
        elif match:
            item = {**item, "location_id": int(match[0]), "location_name": str(match[1]), "status": "valid"}
        resolved.append(item)
    return resolved


@router.post("/locations/import/preview")
async def import_preview(file: UploadFile = File(...)) -> dict[str, Any]:
    content = await file.read()
    try:
        rows = _resolve_import_rows(_parse_import_bytes(file.filename or "locations.csv", content))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    import_id = new_id()
    with_ops_write(lambda conn: conn.execute("INSERT INTO monitoring_imports (import_id, filename, payload_json, created_at, created_by) VALUES (?, ?, ?, ?, ?)", [import_id, file.filename or "locations.csv", json.dumps(rows), datetime.now(timezone.utc).replace(tzinfo=None), _scope.current_actor("api") or "api"]))
    counts = {status: sum(1 for row in rows if row.get("status") == status) for status in ("new", "valid", "rejected", "unmatched", "ambiguous")}
    return {"import_id": import_id, "filename": file.filename, "rows": rows, "counts": counts, "requires_commit": counts["new"] + counts["valid"] > 0}


@router.post("/locations/import/create-preview")
async def import_create_preview(file: UploadFile = File(...)) -> dict[str, Any]:
    """Preview a create-only import. Existing places are reported and never updated by this endpoint."""
    content = await file.read()
    try:
        rows = _resolve_import_rows(_parse_import_bytes(file.filename or "locations.csv", content))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    known_names = {_norm_name(name) for name in _known_locations().values()}
    for row in rows:
        if row.get("status") == "valid" or (row.get("status") == "new" and _norm_name(row.get("location_name")) in known_names):
            row.update(status="rejected", error="This place already exists; this import can only add new places.")
    import_id = new_id()
    actor = _scope.current_actor("api") or "api"
    with_ops_write(lambda conn: conn.execute(
        "INSERT INTO monitoring_imports (import_id, filename, payload_json, created_at, created_by) VALUES (?, ?, ?, ?, ?)",
        [import_id, file.filename or "locations.csv", json.dumps(rows), datetime.now(timezone.utc).replace(tzinfo=None), actor],
    ))
    counts = {status: sum(1 for row in rows if row.get("status") == status) for status in ("new", "valid", "rejected", "unmatched", "ambiguous")}
    return {"import_id": import_id, "filename": file.filename, "rows": rows, "counts": counts, "requires_commit": counts["new"] > 0}


@router.post("/locations/import/create-commit")
def import_create_commit(request: ImportCommitRequest) -> dict[str, Any]:
    """Commit only newly named places from the signed-in author's create-only preview."""
    actor = _scope.current_actor("api") or "api"
    # Region-limited users must re-confirm their password before committing locations
    if _scope.visible_locations() is not None:
        verdict = _scope.confirm_password(request.password)
        if verdict == "locked":
            raise HTTPException(status_code=429, detail="Too many wrong passwords. Try again later.")
        if verdict != "ok":
            raise HTTPException(
                status_code=403,
                detail="That password is not correct." if verdict == "bad" else "Password confirmation is not available.",
            )
    payload = with_ops_read(lambda conn: conn.execute(
        "SELECT payload_json, created_by FROM monitoring_imports WHERE import_id = ? AND committed_at IS NULL",
        [request.import_id],
    ).fetchone())
    if not payload or payload[1] != actor:
        raise HTTPException(status_code=404, detail="Import preview not found or already committed")
    all_rows = json.loads(payload[0])
    rows = [row for row in all_rows if row.get("status") == "new"]
    problems = len(all_rows) - len(rows)
    if not rows:
        raise HTTPException(status_code=400, detail="There are no new places to add. Fix the rows marked with a problem and upload again.")
    if len(rows) > int(os.environ.get("FORTRESS_IMPORT_MAX_NEW", "500")):
        raise HTTPException(status_code=400, detail="Too many new places in one file (500 at most). Split it and upload in parts.")

    known = _known_locations()
    added_ids: list[int] = []
    added_names: list[str] = []
    skipped: list[dict[str, Any]] = []
    for row in rows:
        try:
            location_id = _add_location(known, row["location_name"], float(row["center_lat"]), float(row["center_lon"]),
                                        float(row["radius_m"]), row.get("timezone"), "excel", confirm_overlap=request.confirm_overlap)
            added_ids.append(location_id)
            added_names.append(row["location_name"])
            if row.get("active") is False:
                with_ops_write(lambda conn, lid=location_id: conn.execute("UPDATE monitoring_locations SET active = false WHERE location_id = ?", [lid]))
        except HTTPException as exc:
            skipped.append({"row_number": row.get("row_number"), "location_name": row.get("location_name"), "error": (exc.detail.get("message") if isinstance(exc.detail, dict) else str(exc.detail))})
    if added_ids:
        _scope.locations_created(added_ids)

    def finish(conn: Any) -> dict[str, Any]:
        conn.execute("UPDATE monitoring_imports SET committed_at = ? WHERE import_id = ?", [datetime.now(timezone.utc).replace(tzinfo=None), request.import_id])
        _audit(conn, "locations.import.create", "import", request.import_id,
               {"added": len(added_ids), "added_names": added_names[:100], "skipped": len(skipped) + problems})
        return {"added": len(added_ids), "changed": 0, "unchanged": 0, "skipped": len(skipped) + problems, "skipped_rows": skipped[:50]}

    return with_ops_write(finish)


@router.post("/locations/import/commit")
def import_commit(request: ImportCommitRequest) -> dict[str, Any]:
    if _scope.visible_locations() is not None:
        verdict = _scope.confirm_password(request.password)
        if verdict == "locked":
            raise HTTPException(status_code=429, detail="Too many wrong passwords. Try again later.")
        if verdict != "ok":
            raise HTTPException(
                status_code=403,
                detail="That password is not correct." if verdict == "bad" else "Password confirmation is not available.",
            )
    payload = with_ops_read(lambda conn: conn.execute("SELECT payload_json FROM monitoring_imports WHERE import_id = ? AND committed_at IS NULL", [request.import_id]).fetchone())
    if not payload:
        raise HTTPException(status_code=404, detail="Import preview not found or already committed")
    all_rows = json.loads(payload[0])
    rows = [row for row in all_rows if row.get("status") == "valid"]          # places that already exist: updated
    new_rows = [row for row in all_rows if row.get("status") == "new"]       # places that do not exist yet: added
    problems = len(all_rows) - len(rows) - len(new_rows)
    if not rows and not new_rows:
        raise HTTPException(status_code=400, detail="Nothing in this file can be saved. Fix the rows marked with a problem and upload it again.")
    if len(new_rows) > int(os.environ.get("FORTRESS_IMPORT_MAX_NEW", "500")):
        raise HTTPException(status_code=400, detail="Too many new places in one file (500 at most). Split it and upload in parts.")

    added_ids: list[int] = []
    added_names: list[str] = []
    skipped: list[dict[str, Any]] = []
    if new_rows:
        known = _known_locations()
        for row in new_rows:
            try:
                added_ids.append(_add_location(known, row["location_name"], float(row["center_lat"]), float(row["center_lon"]), float(row["radius_m"]), row.get("timezone"), "excel", confirm_overlap=request.confirm_overlap))
                added_names.append(row["location_name"])
                if row.get("active") is False:
                    with_ops_write(lambda conn, i=added_ids[-1]: conn.execute("UPDATE monitoring_locations SET active = false WHERE location_id = ?", [i]))
            except HTTPException as exc:
                skipped.append({"row_number": row.get("row_number"), "location_name": row.get("location_name"), "error": (exc.detail.get("message") if isinstance(exc.detail, dict) else str(exc.detail))})
        if added_ids:
            _scope.locations_created(added_ids)

    def write(conn: Any) -> dict[str, Any]:
        changed = unchanged = 0
        actor = _scope.current_actor("api") or "api"
        for row in rows:
            current = conn.execute("SELECT center_lat, center_lon, radius_m, square_mode, geometry_type FROM monitoring_location_aois WHERE location_id = ? AND active = true", [row["location_id"]]).fetchone()
            if current and str(current[4]) == "polygon":
                unchanged += 1                                   # a drawn area keeps its outline: a row with a point and radius cannot redraw it
                continue
            if current and abs(float(current[0]) - row["center_lat"]) < 1e-8 and abs(float(current[1]) - row["center_lon"]) < 1e-8 and abs(float(current[2]) - row["radius_m"]) < 1e-6 and str(current[3]) == row["square_mode"]:
                unchanged += 1
                continue
            from fortress.modules.medium_resolution.daily_scan.application.pipeline import _circle_geojson, _square_geojson
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            if current:
                conn.execute("UPDATE monitoring_location_aois SET active = false, effective_to_utc = ? WHERE location_id = ? AND active = true", [now, row["location_id"]])
            version = conn.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM monitoring_location_aois WHERE location_id = ?", [row["location_id"]]).fetchone()[0]
            circle, square = _circle_geojson(row["center_lat"], row["center_lon"], row["radius_m"]), _square_geojson(row["center_lat"], row["center_lon"], row["radius_m"])
            conn.execute("INSERT INTO monitoring_location_aois (aoi_id, location_id, version, center_lat, center_lon, radius_m, geometry_type, circle_geojson, square_geojson, aoi_geojson, square_mode, source, effective_from_utc, active, created_at, created_by) VALUES (?, ?, ?, ?, ?, ?, 'circle', ?, ?, ?, ?, 'import', ?, true, ?, ?)", [new_id(), row["location_id"], version, row["center_lat"], row["center_lon"], row["radius_m"], json.dumps(circle), json.dumps(square), json.dumps(circle), row["square_mode"], now, now, actor])
            conn.execute("UPDATE monitoring_locations SET active = ?, timezone = COALESCE(?, timezone), updated_at = ?, updated_by = ? WHERE location_id = ?", [row["active"], row["timezone"], now, actor, row["location_id"]])
            changed += 1
        conn.execute("UPDATE monitoring_imports SET committed_at = ? WHERE import_id = ?", [datetime.now(timezone.utc).replace(tzinfo=None), request.import_id])
        _audit(conn, "locations.import.commit", "import", request.import_id, {"added": len(added_ids), "added_names": added_names[:100], "changed": changed, "unchanged": unchanged, "skipped": len(skipped) + problems})
        return {"added": len(added_ids), "changed": changed, "unchanged": unchanged, "skipped": len(skipped) + problems, "skipped_rows": skipped[:50]}

    return with_ops_write(write)


@router.put("/locations/import/{import_id}")
def import_edit(import_id: str, request: ImportEditRequest) -> dict[str, Any]:
    """Validate and persist edits made in the browser’s CSV-style grid."""
    stored = with_ops_read(lambda conn: conn.execute("SELECT filename, committed_at FROM monitoring_imports WHERE import_id = ?", [import_id]).fetchone())
    if not stored:
        raise HTTPException(status_code=404, detail="Import preview not found")
    if stored[1] is not None:
        raise HTTPException(status_code=409, detail="This import has already been committed")

    validated: list[dict[str, Any]] = []
    for index, raw in enumerate(request.rows, 1):
        item = dict(raw)
        item.setdefault("row_number", index)
        try:
            location_id = int(item["location_id"]) if item.get("location_id") not in (None, "") else None
            location_name = str(item.get("location_name") or "").strip()
            center_lat = float(item.get("center_lat"))
            center_lon = float(item.get("center_lon"))
            radius_m = float(item.get("radius_m"))
            active = _parse_bool(item.get("active"), True)
            square_mode = str(item.get("square_mode") or "bounding").strip().lower()
            if not location_name or not -90 <= center_lat <= 90 or not -180 <= center_lon <= 180 or radius_m <= 0:
                raise ValueError("invalid location name, WGS84 coordinate, or radius")
            if square_mode not in {"bounding", "inscribed"}:
                raise ValueError("square_mode must be bounding or inscribed")
            timezone_value = str(item.get("timezone") or "").strip() or None
            if timezone_value:
                ZoneInfo(timezone_value)
            validated.append({**item, "location_id": location_id, "location_name": location_name, "center_lat": center_lat, "center_lon": center_lon, "radius_m": radius_m, "active": active, "timezone": timezone_value, "square_mode": square_mode, "status": "valid", "error": None})
        except (TypeError, ValueError, ZoneInfoNotFoundError) as exc:
            validated.append({**item, "status": "rejected", "error": str(exc)})

    for row in validated:
        if row.get("status") not in ("rejected", "new"):
            row["status"] = "new" if row.get("location_id") is None else "valid"
    counts = {status: sum(1 for row in validated if row.get("status") == status) for status in ("new", "valid", "rejected", "unmatched", "ambiguous")}
    with_ops_write(lambda conn: conn.execute("UPDATE monitoring_imports SET payload_json = ? WHERE import_id = ?", [json.dumps(validated), import_id]))
    return {"import_id": import_id, "filename": stored[0], "rows": validated, "counts": counts, "requires_commit": counts["new"] + counts["valid"] > 0}


