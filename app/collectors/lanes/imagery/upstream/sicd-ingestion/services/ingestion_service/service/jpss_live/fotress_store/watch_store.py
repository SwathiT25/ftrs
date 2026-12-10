"""Reads and writes of watching (tables in db.py): settings, watched places, per-place numbers per night, runs, events and reviewer feedback. Plain SQL; the rules live in watch_rules.py."""
from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from . import watch_rules as rules
from .db import nl_read, nl_write


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _iso(v: Any) -> Any:
    return v.isoformat() if isinstance(v, (date, datetime)) else v


# ---------------------------------------------------------------------------------------------------------------- settings
def get_settings() -> dict[str, Any]:
    return rules.parse_stored(dict(nl_read(lambda c: c.execute("SELECT setting_key, setting_value FROM monitoring_nightlight_settings").fetchall())))


def set_settings(patch: dict[str, Any]) -> dict[str, Any]:
    clean = rules.clean_settings(patch)

    def write(c: Any) -> None:
        for k, v in clean.items():
            c.execute("INSERT INTO monitoring_nightlight_settings (setting_key, setting_value) VALUES (?, ?) ON CONFLICT (setting_key) DO UPDATE SET setting_value = excluded.setting_value",
                      [k, ("true" if v else "false") if isinstance(v, bool) else str(v)])
    nl_write(write)
    return get_settings()


# ---------------------------------------------------------------------------------------------------------------- places
def shape_geometry(kind: str, lat: Optional[float] = None, lon: Optional[float] = None, radius_km: Optional[float] = None, geometry: Optional[dict[str, Any]] = None) -> tuple[dict[str, Any], float, float]:
    """(GeoJSON geometry, centre lat, centre lon) of a place. kind: circle | bbox (a square, the ui's BBOX) around lat/lon with radius_km, point, or polygon (give `geometry`)."""
    if kind == "polygon":
        if not geometry or geometry.get("type") not in ("Polygon", "MultiPolygon"):
            raise ValueError("a polygon place needs a GeoJSON Polygon or MultiPolygon in `geometry`")
        from shapely.geometry import shape
        c = shape(geometry).representative_point()
        return geometry, float(c.y), float(c.x)
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("lat (-90..90) and lon (-180..180) are required")
    if kind == "point":
        return {"type": "Point", "coordinates": [lon, lat]}, lat, lon
    if kind not in ("circle", "bbox"):
        raise ValueError("kind must be circle, bbox, point or polygon")
    if not radius_km or not 0.1 <= radius_km <= 500:
        raise ValueError("radius_km must be between 0.1 and 500")
    dlat = radius_km / 111.32
    dlon = radius_km / (111.32 * max(0.01, math.cos(math.radians(lat))))
    if kind == "bbox":
        ring = [[lon - dlon, lat - dlat], [lon + dlon, lat - dlat], [lon + dlon, lat + dlat], [lon - dlon, lat + dlat], [lon - dlon, lat - dlat]]
    else:
        ring = [[lon + dlon * math.sin(t), lat + dlat * math.cos(t)] for t in (2 * math.pi * i / 64 for i in range(65))]
    return {"type": "Polygon", "coordinates": [ring]}, lat, lon


def _place(r: tuple) -> dict[str, Any]:
    return {"id": r[0], "name": r[1], "kind": r[2], "geometry": json.loads(r[3]), "lat": r[4], "lon": r[5], "watched": bool(r[6]), "created_by": r[7], "created_at": _iso(r[8])}


PLACE_COLS = "region_id, name, kind, geometry_json, center_lat, center_lon, watched, created_by, created_at"


def add_place(name: str, kind: str, geometry: dict[str, Any], lat: float, lon: float, watched: bool = False, by: Optional[str] = None) -> dict[str, Any]:
    name = (name or "").strip()
    if not name:
        raise ValueError("a place needs a name")
    rid = nl_write(lambda c: c.execute(
        "INSERT INTO monitoring_nightlight_regions (name, kind, geometry_json, center_lat, center_lon, watched, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING region_id",
        [name[:120], kind, json.dumps(geometry), lat, lon, bool(watched), by, _now()]).fetchone()[0])
    return get_place(rid)  # type: ignore[return-value]


def list_places(watched_only: bool = False) -> list[dict[str, Any]]:
    q = f"SELECT {PLACE_COLS} FROM monitoring_nightlight_regions" + (" WHERE watched" if watched_only else "") + " ORDER BY region_id"
    return [_place(r) for r in nl_read(lambda c: c.execute(q).fetchall())]


def get_place(place_id: int) -> Optional[dict[str, Any]]:
    r = nl_read(lambda c: c.execute(f"SELECT {PLACE_COLS} FROM monitoring_nightlight_regions WHERE region_id = ?", [place_id]).fetchone())
    return _place(r) if r else None


def update_place(place_id: int, name: Optional[str] = None, watched: Optional[bool] = None) -> Optional[dict[str, Any]]:
    def write(c: Any) -> None:
        if name is not None and name.strip():
            c.execute("UPDATE monitoring_nightlight_regions SET name = ? WHERE region_id = ?", [name.strip()[:120], place_id])
        if watched is not None:
            c.execute("UPDATE monitoring_nightlight_regions SET watched = ? WHERE region_id = ?", [bool(watched), place_id])
    nl_write(write)
    return get_place(place_id)


def delete_place(place_id: int) -> bool:
    """Removes the place and its measured numbers; its events and reviewer labels stay (they are the history the thresholds are tuned on)."""
    def write(c: Any) -> bool:
        gone = c.execute("DELETE FROM monitoring_nightlight_regions WHERE region_id = ? RETURNING region_id", [place_id]).fetchone()
        c.execute("DELETE FROM nightlight_place_stats WHERE location_id = ?", [place_id])
        return bool(gone)
    return nl_write(write)


# ---------------------------------------------------------------------------------------------------------------- numbers per place and night
STAT_COLS = "location_id, night_date, satellite, version, observed_cells, total_cells, mean_radiance, median_radiance, p90_radiance, max_radiance, sum_radiance, low_cells, average_cells, high_cells, computed_at"


def _stat(r: tuple) -> dict[str, Any]:
    seen = round(100.0 * r[4] / r[5], 2) if r[5] else 0.0
    return {"location_id": r[0], "date": _iso(r[1]), "satellite": r[2], "version": r[3], "observed_cells": r[4], "total_cells": r[5], "observed_percent": seen, "mean": r[6], "median": r[7],
            "p90": r[8], "max": r[9], "sum": r[10], "low": r[11], "average": r[12], "high": r[13]}


def put_stat(place_id: int, day: date, satellite: str, version: str, s: dict[str, Any]) -> None:
    def write(c: Any) -> None:
        c.execute("DELETE FROM nightlight_place_stats WHERE location_id = ? AND night_date = ? AND satellite = ?", [place_id, day, satellite])
        c.execute(f"INSERT INTO nightlight_place_stats ({STAT_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  [place_id, day, satellite, version, s["observed_cells"], s["total_cells"], s.get("mean"), s.get("median"), s.get("p90"), s.get("max"), s.get("sum"),
                   s.get("low", 0), s.get("average", 0), s.get("high", 0), _now()])
    nl_write(write)


def stats_of(place_id: int, since: date, until: date) -> list[dict[str, Any]]:
    return [_stat(r) for r in nl_read(lambda c: c.execute(f"SELECT {STAT_COLS} FROM nightlight_place_stats WHERE location_id = ? AND night_date BETWEEN ? AND ? ORDER BY night_date, satellite",
                                                          [place_id, since, until]).fetchall())]


# ---------------------------------------------------------------------------------------------------------------- runs and events
def begin_run(day: date, version: str, quiet: bool, force: bool = False) -> tuple[str, bool]:
    """One run per night and version: asked twice, the second does nothing unless `force`. Returns (run_id, created)."""
    import uuid
    rid = uuid.uuid4().hex

    def write(c: Any) -> tuple[str, bool]:
        old = c.execute("SELECT run_id FROM monitoring_nightlight_runs WHERE night_date = ? AND version = ? AND status IN ('running', 'completed') ORDER BY started_at DESC LIMIT 1", [day, version]).fetchone()
        if old and not force:
            return old[0], False
        c.execute("INSERT INTO monitoring_nightlight_runs (run_id, night_date, version, status, quiet, started_at) VALUES (?, ?, ?, 'running', ?, ?)", [rid, day, version, quiet, _now()])
        return rid, True
    return nl_write(write)


def finish_run(run_id: str, status: str, places: int = 0, alerts: int = 0, error: Optional[str] = None) -> None:
    nl_write(lambda c: c.execute("UPDATE monitoring_nightlight_runs SET status = ?, places_checked = ?, alerts_raised = ?, error_message = ?, finished_at = ? WHERE run_id = ?",
                                 [status, places, alerts, error, _now(), run_id]))


def recent_runs(limit: int = 30) -> list[dict[str, Any]]:
    rows = nl_read(lambda c: c.execute("SELECT run_id, night_date, version, status, places_checked, alerts_raised, quiet, error_message, started_at, finished_at "
                                       "FROM monitoring_nightlight_runs ORDER BY started_at DESC LIMIT ?", [limit]).fetchall())
    return [{"run_id": r[0], "date": _iso(r[1]), "version": r[2], "status": r[3], "places_checked": r[4], "alerts_raised": r[5], "quiet": bool(r[6]), "error": r[7],
             "started_at": _iso(r[8]), "finished_at": _iso(r[9])} for r in rows]


def event_id(place_id: int, day: date, rule: str) -> str:
    return f"{place_id}-{day.isoformat()}-{rule}"


def add_event(run_id: str, place_id: int, day: date, rule: str, j: dict[str, Any], level: str, message: str) -> bool:
    """Store one event; False when this place, night and rule already has one (a night judged twice never raises twice)."""
    eid = event_id(place_id, day, rule)

    def write(c: Any) -> bool:
        if c.execute("SELECT 1 FROM monitoring_nightlight_events WHERE event_id = ?", [eid]).fetchone():
            return False
        c.execute("INSERT INTO monitoring_nightlight_events (event_id, run_id, location_id, night_date, rule, mean_radiance, baseline_radiance, change_percent, observed_percent, created_at, level, message) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [eid, run_id, place_id, day, rule, j["mean"], j["baseline"], j["change_percent"], j["observed_percent"], _now(), level, message])
        return True
    return nl_write(write)


def prior_alerts(place_id: int, day: date, rule: str, nights: int = 3) -> int:
    """How many events of this rule the place already raised in the few nights before `day` (a streak raises the threat level)."""
    return int(nl_read(lambda c: c.execute("SELECT COUNT(*) FROM monitoring_nightlight_events WHERE location_id = ? AND rule = ? AND night_date >= ? AND night_date < ?",
                                           [place_id, rule, day - timedelta(days=nights), day]).fetchone()[0]))


EVENT_SELECT = ("SELECT e.event_id, e.location_id, r.name, e.night_date, e.rule, e.level, e.mean_radiance, e.baseline_radiance, e.change_percent, e.observed_percent, e.message, e.created_at, "
                "f.label, f.reason, f.note FROM monitoring_nightlight_events e LEFT JOIN monitoring_nightlight_regions r ON r.region_id = e.location_id "
                "LEFT JOIN monitoring_nightlight_feedback f ON f.event_id = e.event_id")


def _event(r: tuple) -> dict[str, Any]:
    return {"event_id": r[0], "place_id": r[1], "place": r[2] or "(deleted place)", "date": _iso(r[3]), "rule": r[4], "level": r[5], "mean": r[6], "baseline": r[7], "change_percent": r[8],
            "observed_percent": r[9], "message": r[10], "created_at": _iso(r[11]), "label": r[12], "reason": r[13], "note": r[14]}


def list_events(place_id: Optional[int] = None, since: Optional[date] = None, limit: int = 200) -> list[dict[str, Any]]:
    q, args = EVENT_SELECT + " WHERE 1=1", []
    if place_id is not None:
        q += " AND e.location_id = ?"
        args.append(place_id)
    if since:
        q += " AND e.night_date >= ?"
        args.append(since)
    return [_event(r) for r in nl_read(lambda c: c.execute(q + " ORDER BY e.night_date DESC, e.created_at DESC LIMIT ?", args + [max(1, min(int(limit), 1000))]).fetchall())]


def get_event(eid: str) -> Optional[dict[str, Any]]:
    r = nl_read(lambda c: c.execute(EVENT_SELECT + " WHERE e.event_id = ?", [eid]).fetchone())
    return _event(r) if r else None


def label_event(eid: str, label: str, reason: Optional[str] = None, note: Optional[str] = None, by: Optional[str] = None) -> Optional[dict[str, Any]]:
    """A reviewer confirms or rejects an event (again later = replaced). These labels are what accuracy and threshold recommendations are computed from."""
    if label not in ("confirmed", "rejected"):
        raise ValueError("label must be confirmed or rejected")
    ev = get_event(eid)
    if not ev:
        return None

    def write(c: Any) -> None:
        c.execute("DELETE FROM monitoring_nightlight_feedback WHERE event_id = ?", [eid])
        c.execute("INSERT INTO monitoring_nightlight_feedback (event_id, location_id, night_date, rule, level, label, reason, note, change_percent, mean_radiance, baseline_radiance, observed_percent, "
                  "reviewed_by, reviewed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  [eid, ev["place_id"], date.fromisoformat(ev["date"]), ev["rule"], ev["level"] or "INFO", label, (reason or "")[:200] or None, (note or "")[:500] or None, ev["change_percent"],
                   ev["mean"], ev["baseline"], ev["observed_percent"], by, _now()])
    nl_write(write)
    return get_event(eid)


def labelled_events() -> list[dict[str, Any]]:
    return [e for e in list_events(limit=1000) if e["label"]]
