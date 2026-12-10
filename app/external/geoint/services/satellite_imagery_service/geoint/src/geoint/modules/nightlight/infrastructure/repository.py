"""Reads and writes of the night-light tables (DDL in infrastructure/db.py). Plain SQL through the night-light database (its own DuckDB file); no business rules here."""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Optional

from . import nas_paths
from .db import nl_read, nl_write

from ..domain import Night, ZonalStat


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _iso(v: Any) -> Any:
    return v.isoformat() if isinstance(v, (date, datetime)) else v


NIGHT_COLS = ("night_date, satellite, version, tif_path, granules, valid_cells, mean_radiance, west, south, east, north, display_png, cloud_png, quality_png, qa_path, registered_at")


def _night_row(r: tuple) -> dict[str, Any]:
    return {"date": _iso(r[0]), "satellite": r[1], "version": r[2], "tif": r[3], "granules": r[4], "valid_cells": r[5], "mean_radiance": r[6],
            "bounds": None if r[7] is None else {"west": r[7], "south": r[8], "east": r[9], "north": r[10]},
            "display_png": r[11], "cloud_png": r[12], "quality_png": r[13], "qa": r[14], "registered_at": _iso(r[15])}


def known_versions() -> dict[str, dict[str, str]]:
    """{date: {satellite: version}}: what the collector must not send again (skips stale paths missing on the NAS root so restructured nights refresh automatically)."""
    rows = nl_read(lambda c: c.execute("SELECT night_date, satellite, version, tif_path FROM nightlight_nights").fetchall())
    out: dict[str, dict[str, str]] = {}
    try:
        base = nas_paths.root()
    except nas_paths.NotConfigured:
        base = None
    for d, sat, ver, tif in rows:
        if base is not None and tif and not (base / tif).is_file():
            continue
        out.setdefault(_iso(d), {})[sat] = ver
    return out


def upsert_night(night: Night, bounds: dict[str, tuple[float, float, float, float]]) -> list[str]:
    """Store every satellite product of a night (replacing an older version of the same night and satellite). Returns the satellites written. Whole night or nothing."""
    def write(c: Any) -> list[str]:
        written = []
        for p in night.products:
            b = bounds.get(p.satellite)
            c.execute("DELETE FROM nightlight_nights WHERE night_date = ? AND satellite = ?", [night.day, p.satellite])
            c.execute(f"INSERT INTO nightlight_nights ({NIGHT_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                      [night.day, p.satellite, night.version, p.tif, p.granules, p.valid_cells, p.mean_radiance, *(b if b else (None,) * 4),
                       night.display_png, night.cloud_png, night.quality_png, p.qa, _now()])
            # numbers measured on an older version of this night are stale
            c.execute("DELETE FROM nightlight_place_stats WHERE night_date = ? AND satellite = ?", [night.day, p.satellite])
            written.append(p.satellite)
        return written
    return nl_write(write)


def list_nights(since: Optional[date] = None, until: Optional[date] = None) -> list[dict[str, Any]]:
    q, args = f"SELECT {NIGHT_COLS} FROM nightlight_nights WHERE 1=1", []
    if since:
        q += " AND night_date >= ?"; args.append(since)
    if until:
        q += " AND night_date <= ?"; args.append(until)
    return [_night_row(r) for r in nl_read(lambda c: c.execute(q + " ORDER BY night_date DESC, satellite", args).fetchall())]


def get_night(day: date, satellite: Optional[str] = None) -> list[dict[str, Any]]:
    q, args = f"SELECT {NIGHT_COLS} FROM nightlight_nights WHERE night_date = ?", [day]
    if satellite:
        q += " AND satellite = ?"; args.append(satellite)
    return [_night_row(r) for r in nl_read(lambda c: c.execute(q + " ORDER BY satellite", args).fetchall())]


STAT_COLS = ("location_id, night_date, satellite, version, observed_cells, total_cells, mean_radiance, median_radiance, p90_radiance, max_radiance, sum_radiance, "
             "low_cells, average_cells, high_cells, computed_at")


def _stat_row(r: tuple) -> dict[str, Any]:
    obs, tot = r[4], r[5]
    return {"location_id": r[0], "date": _iso(r[1]), "satellite": r[2], "version": r[3], "observed_cells": obs, "total_cells": tot,
            "observed_percent": round(100.0 * obs / tot, 2) if tot else 0.0, "mean": r[6], "median": r[7], "p90": r[8], "max": r[9], "sum": r[10],
            "low": r[11], "average": r[12], "high": r[13], "computed_at": _iso(r[14])}


def put_stat(location_id: int, day: date, satellite: str, version: str, s: ZonalStat) -> None:
    def write(c: Any) -> None:
        c.execute("DELETE FROM nightlight_place_stats WHERE location_id = ? AND night_date = ? AND satellite = ?", [location_id, day, satellite])
        c.execute(f"INSERT INTO nightlight_place_stats ({STAT_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  [location_id, day, satellite, version, s.observed_cells, s.total_cells, s.mean, s.median, s.p90, s.maximum, s.total, s.low, s.average, s.high, _now()])
    nl_write(write)


def stats_of(location_id: int, since: Optional[date] = None, until: Optional[date] = None) -> list[dict[str, Any]]:
    q, args = f"SELECT {STAT_COLS} FROM nightlight_place_stats WHERE location_id = ?", [location_id]
    if since:
        q += " AND night_date >= ?"; args.append(since)
    if until:
        q += " AND night_date <= ?"; args.append(until)
    return [_stat_row(r) for r in nl_read(lambda c: c.execute(q + " ORDER BY night_date, satellite", args).fetchall())]


def all_stats(since: Optional[date] = None, until: Optional[date] = None) -> list[dict[str, Any]]:
    """Every stored region-night measurement in one read (for the Intelligence Hub dashboard)."""
    q, args = f"SELECT {STAT_COLS} FROM nightlight_place_stats WHERE 1=1", []
    if since:
        q += " AND night_date >= ?"; args.append(since)
    if until:
        q += " AND night_date <= ?"; args.append(until)
    return [_stat_row(r) for r in nl_read(lambda c: c.execute(q + " ORDER BY location_id, night_date, satellite", args).fetchall())]


def delete_place(location_id: int) -> None:
    nl_write(lambda c: c.execute("DELETE FROM nightlight_place_stats WHERE location_id = ?", [location_id]))


def get_manual_trend(target_key: str) -> Optional[dict[str, Any]]:
    import json

    row = nl_read(
        lambda c: c.execute(
            "SELECT target_key, label, baseline_nw, slope_nw_per_day, altimetry_status, points_json, notes, updated_by, updated_at "
            "FROM nightlight_manual_trends WHERE target_key = ?",
            [target_key],
        ).fetchone()
    )
    if not row:
        return None
    try:
        pts = json.loads(row[5] or "[]")
    except ValueError:
        pts = []
    return {
        "target_key": row[0],
        "label": row[1],
        "baseline_nw": row[2],
        "slope_nw_per_day": row[3] if row[3] is not None else 0.0,
        "altimetry_status": row[4] or "absent",
        "points": pts if isinstance(pts, list) else [],
        "notes": row[6] or "",
        "updated_by": row[7],
        "updated_at": _iso(row[8]),
    }


def put_manual_trend(
    target_key: str,
    *,
    label: str = "",
    baseline_nw: Optional[float] = None,
    slope_nw_per_day: float = 0.0,
    altimetry_status: str = "absent",
    points: Optional[list[dict[str, Any]]] = None,
    notes: str = "",
    updated_by: Optional[str] = None,
) -> dict[str, Any]:
    import json

    clean_pts = sorted(
        [{"date": str(p["date"]), "value": float(p["value"]), "note": str(p.get("note") or "")[:200]} for p in (points or []) if p.get("date") and p.get("value") is not None],
        key=lambda x: x["date"],
    )
    payload = json.dumps(clean_pts)
    now = _now()

    def write(c: Any) -> None:
        c.execute(
            """
            INSERT INTO nightlight_manual_trends (target_key, label, baseline_nw, slope_nw_per_day, altimetry_status, points_json, notes, updated_by, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (target_key) DO UPDATE SET
                label = excluded.label,
                baseline_nw = excluded.baseline_nw,
                slope_nw_per_day = excluded.slope_nw_per_day,
                altimetry_status = excluded.altimetry_status,
                points_json = excluded.points_json,
                notes = excluded.notes,
                updated_by = excluded.updated_by,
                updated_at = excluded.updated_at
            """,
            [target_key, label[:200], baseline_nw, float(slope_nw_per_day), altimetry_status or "absent", payload, notes[:500], updated_by, now],
        )

    nl_write(write)
    return get_manual_trend(target_key) or {
        "target_key": target_key,
        "label": label,
        "baseline_nw": baseline_nw,
        "slope_nw_per_day": float(slope_nw_per_day),
        "altimetry_status": altimetry_status or "absent",
        "points": clean_pts,
        "notes": notes,
        "updated_by": updated_by,
        "updated_at": _iso(now),
    }


def delete_manual_trend(target_key: str) -> bool:
    def write(c: Any) -> bool:
        existed = c.execute("SELECT 1 FROM nightlight_manual_trends WHERE target_key = ?", [target_key]).fetchone() is not None
        if existed:
            c.execute("DELETE FROM nightlight_manual_trends WHERE target_key = ?", [target_key])
        return existed

    return nl_write(write)
