"""Reads and writes of the aircraft-detection tables (defined in ops_schema). Detections are never updated except their review mark."""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timezone
from typing import Any, Optional

from geoint.sdk import host

from fortress.modules.medium_resolution.flight_detection.rules import thresholds as rules


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


# ------------------------------------------------------------------------------------------------- settings
def get_settings() -> dict[str, Any]:
    raw = dict(host.ops_read(lambda c: c.execute("SELECT setting_key, setting_value FROM monitoring_flight_settings").fetchall()))
    return rules.parse_stored(raw)


def set_settings(patch: dict[str, Any]) -> dict[str, Any]:
    clean = rules.clean_settings(patch)

    def write(c: Any) -> None:
        for k, v in clean.items():
            c.execute("INSERT INTO monitoring_flight_settings (setting_key, setting_value) VALUES (?, ?) ON CONFLICT (setting_key) DO UPDATE SET setting_value = excluded.setting_value",
                      [k, ("true" if v else "false") if isinstance(v, bool) else str(v)])
    host.ops_write(write)
    return get_settings()


# ------------------------------------------------------------------------------------------------- per-place switch
def place_enabled(location_id: int) -> bool:
    row = host.ops_read(lambda c: c.execute("SELECT enabled FROM monitoring_flight_places WHERE location_id = ?", [location_id]).fetchone())
    return bool(row and row[0])


def set_places(location_ids: list[int], enabled: bool, actor: Optional[str]) -> int:
    def write(c: Any) -> int:
        n = 0
        for lid in location_ids:
            c.execute("INSERT INTO monitoring_flight_places (location_id, enabled, updated_by, updated_at) VALUES (?, ?, ?, ?) "
                      "ON CONFLICT (location_id) DO UPDATE SET enabled = excluded.enabled, updated_by = excluded.updated_by, updated_at = excluded.updated_at",
                      [lid, enabled, actor, now()])
            n += 1
        return n
    return host.ops_write(write)


# ------------------------------------------------------------------------------------------------- runs
_RUN_COLS = ("flight_run_id, location_id, picture_date, imagery_run_id, source, status, model, model_version, min_confidence, detected_count, visible_percent, "
             "picture_width, picture_height, gaps_json, error_message, requested_by, created_at, finished_at")
_EFFECTIVE = "(SELECT COUNT(*) FROM monitoring_flight_detections d WHERE d.flight_run_id = r.flight_run_id AND d.review <> 'rejected')"


def _run(row: tuple) -> dict[str, Any]:
    iso = lambda v: (v.isoformat() + "Z") if isinstance(v, datetime) else (v.isoformat() if isinstance(v, date) else v)
    return {"flight_run_id": row[0], "location_id": row[1], "picture_date": iso(row[2]), "imagery_run_id": row[3], "source": row[4], "status": row[5], "model": row[6],
            "model_version": row[7], "min_confidence": row[8], "detected_count": row[9], "visible_percent": row[10], "picture_width": row[11], "picture_height": row[12],
            "gaps": json.loads(row[13] or "[]"), "error": row[14], "requested_by": row[15], "created_at": iso(row[16]), "finished_at": iso(row[17]),
            "count": row[18] if len(row) > 18 else row[9]}


def begin_run(location_id: int, picture_date: date, imagery_run_id: Optional[str], picture_path: str, source: str, scan_item_id: Optional[str],
              requested_by: Optional[str], force: bool = False) -> tuple[str, bool]:
    """Create the run row (status running). Returns (run_id, created). A place counted twice for the same picture date is not counted again (the scheduler may retry an item)
    unless `force`, which replaces the earlier run and its detections. The check and the insert are one exclusive write."""
    run_id = uuid.uuid4().hex

    def write(c: Any) -> tuple[str, bool]:
        old = c.execute("SELECT flight_run_id, status FROM monitoring_flight_runs WHERE location_id = ? AND picture_date = ? AND status IN ('running', 'completed') "
                        "ORDER BY created_at DESC LIMIT 1", [location_id, picture_date]).fetchone()
        if old and not force:
            return old[0], False
        if old and force:
            ids = [r[0] for r in c.execute("SELECT flight_run_id FROM monitoring_flight_runs WHERE location_id = ? AND picture_date = ?", [location_id, picture_date]).fetchall()]
            for i in ids:
                c.execute("DELETE FROM monitoring_flight_detections WHERE flight_run_id = ?", [i])
                c.execute("DELETE FROM monitoring_flight_runs WHERE flight_run_id = ?", [i])
        c.execute("INSERT INTO monitoring_flight_runs (flight_run_id, location_id, picture_date, imagery_run_id, picture_path, source, scan_item_id, status, requested_by, created_at) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?, ?)", [run_id, location_id, picture_date, imagery_run_id, picture_path, source, scan_item_id, requested_by, now()])
        return run_id, True
    return host.ops_write(write)


def finish_run(run_id: str, status: str, *, model: Optional[str] = None, model_version: Optional[str] = None, min_confidence: Optional[float] = None,
               detections: Optional[list[dict[str, Any]]] = None, visible_percent: Optional[float] = None, size: Optional[tuple[int, int]] = None,
               gaps: Optional[list[str]] = None, error: Optional[str] = None) -> None:
    dets = detections or []

    def write(c: Any) -> None:
        row = c.execute("SELECT location_id, picture_date FROM monitoring_flight_runs WHERE flight_run_id = ?", [run_id]).fetchone()
        if not row:
            return
        for d in dets:
            c.execute("INSERT INTO monitoring_flight_detections (detection_id, flight_run_id, location_id, picture_date, label, confidence, lon, lat, box_json, polygon_json, in_cloud) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                      [uuid.uuid4().hex, run_id, row[0], row[1], d["label"], d["confidence"], d.get("lon"), d.get("lat"), json.dumps(d["box"]) if d.get("box") else None,
                       json.dumps(d["polygon"]) if d.get("polygon") else None, bool(d.get("in_cloud"))])
        c.execute("UPDATE monitoring_flight_runs SET status = ?, model = ?, model_version = ?, min_confidence = ?, detected_count = ?, visible_percent = ?, picture_width = ?, "
                  "picture_height = ?, gaps_json = ?, error_message = ?, finished_at = ? WHERE flight_run_id = ?",
                  [status, model, model_version, min_confidence, len(dets), visible_percent, size[0] if size else None, size[1] if size else None, json.dumps(gaps or []),
                   (error or None), now(), run_id])
    host.ops_write(write)


def get_run(run_id: str) -> Optional[dict[str, Any]]:
    row = host.ops_read(lambda c: c.execute(f"SELECT {_RUN_COLS}, {_EFFECTIVE} FROM monitoring_flight_runs r WHERE flight_run_id = ?", [run_id]).fetchone())
    return _run(row) if row else None


def runs_of(location_id: int, limit: int = 60) -> list[dict[str, Any]]:
    rows = host.ops_read(lambda c: c.execute(f"SELECT {_RUN_COLS}, {_EFFECTIVE} FROM monitoring_flight_runs r WHERE location_id = ? "
                                              "ORDER BY picture_date DESC, created_at DESC LIMIT ?", [location_id, max(1, min(limit, 500))]).fetchall())
    return [_run(r) for r in rows]


def previous_clear(location_id: int, before: date, min_visible: float) -> Optional[dict[str, Any]]:
    """The latest finished count for this place before `before` that could actually see the ground (visible >= min_visible, or not measured)."""
    row = host.ops_read(lambda c: c.execute(
        f"SELECT {_RUN_COLS}, {_EFFECTIVE} FROM monitoring_flight_runs r WHERE location_id = ? AND status = 'completed' AND picture_date < ? "
        "AND (visible_percent IS NULL OR visible_percent >= ?) ORDER BY picture_date DESC, created_at DESC LIMIT 1", [location_id, before, min_visible]).fetchone())
    return _run(row) if row else None


# ------------------------------------------------------------------------------------------------- detections
def detections_of(run_id: str) -> list[dict[str, Any]]:
    rows = host.ops_read(lambda c: c.execute("SELECT detection_id, label, confidence, lon, lat, box_json, polygon_json, in_cloud, review, reviewed_by, reviewed_at "
                                              "FROM monitoring_flight_detections WHERE flight_run_id = ? ORDER BY confidence DESC", [run_id]).fetchall())
    return [{"detection_id": r[0], "label": r[1], "confidence": r[2], "lon": r[3], "lat": r[4], "box": json.loads(r[5]) if r[5] else None,
             "polygon": json.loads(r[6]) if r[6] else None, "in_cloud": bool(r[7]), "review": r[8] or "", "reviewed_by": r[9],
             "reviewed_at": (r[10].isoformat() + "Z") if r[10] else None} for r in rows]


def detection_location(detection_id: str) -> Optional[int]:
    row = host.ops_read(lambda c: c.execute("SELECT location_id FROM monitoring_flight_detections WHERE detection_id = ?", [detection_id]).fetchone())
    return int(row[0]) if row else None


def review(detection_id: str, mark: str, actor: Optional[str]) -> bool:
    def write(c: Any) -> bool:
        if not c.execute("SELECT 1 FROM monitoring_flight_detections WHERE detection_id = ?", [detection_id]).fetchone():
            return False
        c.execute("UPDATE monitoring_flight_detections SET review = ?, reviewed_by = ?, reviewed_at = ? WHERE detection_id = ?", [mark, actor if mark else None, now() if mark else None, detection_id])
        return True
    return host.ops_write(write)


# ------------------------------------------------------------------------------------------------- the places table of the page
def places_overview(visible: Optional[frozenset[int]]) -> list[dict[str, Any]]:
    """Every active place the person may see, with its aircraft switch and the latest two counts. Border-corridor blocks are not places here."""
    where, params = "l.active = TRUE AND COALESCE(l.source, '') <> 'border'", []
    if visible is not None:
        if not visible:
            return []
        where += f" AND l.location_id IN ({','.join('?' for _ in visible)})"
        params = sorted(visible)

    def read(c: Any) -> list[tuple]:
        return c.execute(f"""
            WITH ranked AS (
                SELECT r.location_id, r.flight_run_id, r.picture_date, r.visible_percent, r.model, {_EFFECTIVE} AS eff,
                       ROW_NUMBER() OVER (PARTITION BY r.location_id ORDER BY r.picture_date DESC, r.created_at DESC) AS rn
                  FROM monitoring_flight_runs r WHERE r.status = 'completed'),
            last_try AS (
                SELECT location_id, status, error_message, picture_date,
                       ROW_NUMBER() OVER (PARTITION BY location_id ORDER BY created_at DESC) AS rn FROM monitoring_flight_runs)
            SELECT l.location_id, l.location_name, COALESCE(p.enabled, FALSE),
                   a.flight_run_id, a.picture_date, a.eff, a.visible_percent, a.model, b.picture_date, b.eff, t.status, t.error_message
              FROM monitoring_locations l
         LEFT JOIN monitoring_flight_places p ON p.location_id = l.location_id
         LEFT JOIN ranked a ON a.location_id = l.location_id AND a.rn = 1
         LEFT JOIN ranked b ON b.location_id = l.location_id AND b.rn = 2
         LEFT JOIN last_try t ON t.location_id = l.location_id AND t.rn = 1
             WHERE {where} ORDER BY l.location_name""", params).fetchall()
    out = []
    for r in host.ops_read(read):
        out.append({"location_id": r[0], "location_name": r[1], "enabled": bool(r[2]), "latest": ({"flight_run_id": r[3], "picture_date": str(r[4]), "count": r[5], "visible_percent": r[6], "model": r[7]} if r[3] else None),
                    "previous": ({"picture_date": str(r[8]), "count": r[9]} if r[8] else None), "last_status": r[10], "last_error": r[11]})
    return out
