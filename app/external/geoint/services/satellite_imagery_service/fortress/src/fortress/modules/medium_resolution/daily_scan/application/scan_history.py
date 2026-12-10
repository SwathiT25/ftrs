"""What happened to a place, scan by scan, and what its marker should say.

Everything here is read from tables the scans already fill (scan runs and items, imagery runs, change runs, the AOI the scan used): nothing new is stored.

* ``recent()``  the scans of every place the person may see, newest first, with filters (the Administration "Scan history" page).
* ``history(location_id)``  one row per scan of the place: when, which AOI (version, centre, radius or polygon), which pictures (before and after, and where they came from),
  how it ended (status and a plain error code) and what it found (changed area, percentage, polygons).
* ``marker_state(conn)``  per place: the newest scan that finished completely (a picture AND its change result AND the alert step), the newest attempt of any kind,
  and a state for the marker: ``ok`` (the newest attempt is the last good one), ``scanning``, ``failing`` (the newest attempt failed after the last good one),
  ``baseline`` (pictures but no completed comparison yet) or ``never``. A failed, cancelled or half-done scan therefore never moves a marker.
"""
from __future__ import annotations

from typing import Any

_ACTIVE = ("running", "queued", "retry")
_GOOD = "completed"


def _text(value: Any) -> str | None:
    return str(value) if value is not None else None


def marker_state(conn: Any, location_ids: list[int] | None = None) -> dict[int, dict[str, Any]]:
    """The marker facts for every place that has any scan item (or only ``location_ids``). Places with no scan at all are absent: they are ``never``."""
    where, params = "", []
    if location_ids is not None:
        if not location_ids:
            return {}
        where = f"WHERE i.location_id IN ({','.join('?' for _ in location_ids)})"
        params = [int(v) for v in location_ids]
    rows = conn.execute(
        f"""SELECT i.location_id, i.item_id, i.status, i.error_code, COALESCE(i.finished_at_utc, i.started_at_utc) AS at,
                   c.after_date, c.before_date, im.acquisition_date
              FROM monitoring_scan_items i
              LEFT JOIN monitoring_change_runs c ON c.change_run_id = i.change_run_id
              LEFT JOIN monitoring_imagery_runs im ON im.imagery_run_id = i.imagery_run_id
              {where}
             ORDER BY COALESCE(i.finished_at_utc, i.started_at_utc) DESC NULLS LAST, i.item_id""", params).fetchall()
    out: dict[int, dict[str, Any]] = {}
    for location_id, _item, status, error_code, at, after_date, before_date, imagery_date in rows:
        entry = out.setdefault(int(location_id), {"last_ok_date": None, "last_ok_at": None, "last_attempt_status": None, "last_attempt_at": None,
                                                  "last_attempt_error": None, "baseline_date": None, "active": False})
        if status in _ACTIVE:
            entry["active"] = True                                       # a queued item has no time yet, so it can sit behind the rows that have one
        if entry["last_attempt_status"] is None:                         # rows come newest first: the first one is the newest attempt
            entry.update(last_attempt_status=str(status), last_attempt_at=_text(at), last_attempt_error=error_code)
        if status == _GOOD and entry["last_ok_at"] is None:
            entry.update(last_ok_date=_text(after_date or imagery_date), last_ok_at=_text(at))
        if status == "baseline_missing" and imagery_date is not None and entry["baseline_date"] is None:
            entry["baseline_date"] = _text(imagery_date)
    for entry in out.values():
        attempt = entry["last_attempt_status"]
        if entry["active"] or attempt in _ACTIVE:
            state = "scanning"
        elif attempt == _GOOD:
            state = "ok"
        elif entry["last_ok_at"] is not None and attempt in ("failed", "cancelled"):
            state = "failing" if attempt == "failed" else "ok"           # a cancelled scan is not a problem: the last good one still stands
        elif entry["last_ok_at"] is not None:
            state = "ok"                                                 # skipped (no imagery yet) and the like: the last good scan still stands
        elif attempt == "failed":
            state = "failing"
        elif entry["baseline_date"] is not None:
            state = "baseline"
        else:
            state = "never"
        entry["state"] = state
        entry.pop("active")
    return out


def state_for(markers: dict[int, dict[str, Any]], location_id: int) -> dict[str, Any]:
    """The marker facts of one place; a place with no scan yet gets the ``never`` answer."""
    return markers.get(int(location_id)) or {"state": "never", "last_ok_date": None, "last_ok_at": None, "last_attempt_status": None, "last_attempt_at": None,
                                              "last_attempt_error": None, "baseline_date": None}


_SELECT = """SELECT i.item_id, i.run_id, r.config_id, CAST(r.logical_local_date AS VARCHAR), r.compare_two_dates,
                  i.status, i.stage, i.error_code, i.error_message, i.attempt_count,
                  CAST(i.started_at_utc AS VARCHAR), CAST(i.finished_at_utc AS VARCHAR),
                  i.aoi_id, a.version, a.geometry_type, a.center_lat, a.center_lon, a.radius_m,
                  i.imagery_run_id, im.provider, CAST(im.acquisition_date AS VARCHAR),
                  i.change_run_id, CAST(c.before_date AS VARCHAR), CAST(c.after_date AS VARCHAR), c.before_imagery_run_id,
                  bim.provider, c.changed_area_sq_m, c.changed_area_percent, c.changed_feature_count, c.status,
                  i.location_id, l.location_name, loc.region_group"""
_FROM = """FROM monitoring_scan_items i
             JOIN monitoring_scan_runs r ON r.run_id = i.run_id
             LEFT JOIN monitoring_locations l ON l.location_id = i.location_id
             LEFT JOIN locations loc ON loc.location_id = i.location_id
             LEFT JOIN monitoring_location_aois a ON a.aoi_id = i.aoi_id
             LEFT JOIN monitoring_imagery_runs im ON im.imagery_run_id = i.imagery_run_id
             LEFT JOIN monitoring_change_runs c ON c.change_run_id = i.change_run_id
             LEFT JOIN monitoring_imagery_runs bim ON bim.imagery_run_id = c.before_imagery_run_id"""
_ORDER = "ORDER BY COALESCE(i.finished_at_utc, i.started_at_utc) DESC NULLS LAST, i.item_id DESC"


def _shape(rows: list[Any]) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        config = str(r[2] or "")
        kind = "daily" if config == "default" else ("regrid" if config.startswith("regrid:") else ("operation" if config.startswith("operation:") else "manual"))
        border = int(r[30] or 0) >= 1_000_000_000                  # border-corridor block ids (roots.BORDER_ID_BASE)
        category = "border" if border else ("manual" if kind in ("manual", "regrid") else ("region" if kind == "operation" else "place"))
        out.append({
            "scan_item_id": r[0], "run_id": r[1],
            "location_id": r[30], "location_name": r[31],
            "region_group": r[32], "category": category,
            "kind": kind,
            "scan_date": r[3], "compared_two_dates": bool(r[4]),
            "status": r[5], "stage": r[6], "error_code": r[7], "error": r[8], "attempts": r[9], "started_at": r[10], "finished_at": r[11],
            "aoi": {"aoi_id": r[12], "version": r[13], "geometry_type": r[14], "center_lat": r[15], "center_lon": r[16], "radius_m": r[17]},
            "after_picture": {"imagery_run_id": r[18], "provider": r[19], "date": r[20]},
            "before_picture": {"imagery_run_id": r[24], "provider": r[25], "date": r[22]} if r[24] else None,
            "change": ({"change_run_id": r[21], "before_date": r[22], "after_date": r[23], "status": r[29], "changed_area_sq_m": r[26],
                        "changed_area_percent": r[27], "feature_count": r[28]} if r[21] else None),
        })
    return out


def history(conn: Any, location_id: int, limit: int = 50) -> list[dict[str, Any]]:
    """The scans of one place, newest first."""
    rows = conn.execute(f"{_SELECT} {_FROM} WHERE i.location_id = ? {_ORDER} LIMIT ?", [int(location_id), int(limit)]).fetchall()
    return _shape(rows)


# What a person can ask the all-places list to show. "attention" = everything that did not produce a result.
OUTCOMES = {
    "all": "TRUE",
    "finished": "i.status = 'completed'",
    "changes": "i.status = 'completed' AND COALESCE(c.changed_feature_count, 0) > 0",
    "attention": "i.status IN ('failed', 'baseline_missing', 'skipped', 'cancelled')",
    "active": "i.status IN ('running', 'queued', 'retry')",
}


def recent(conn: Any, *, visible: frozenset[int] | None, limit: int = 50, offset: int = 0, outcome: str = "all", query: str | None = None,
           since: str | None = None, until: str | None = None, category: str | None = None, region: str | None = None) -> dict[str, Any]:
    """The scans of EVERY place the person may see, newest first, with a page and the counts the filter chips show.

    ``visible`` is the person's places (``None`` = all). Border-corridor blocks are not places: they show only under the `all` and `border` categories, never under `place`. ``query`` matches the place name; ``since`` / ``until``
    are scan dates (YYYY-MM-DD). The counts honour the place, name and date filters but not the outcome, so the chips stay meaningful while one is chosen."""
    if visible is not None and not visible:
        return {"total": 0, "counts": {k: 0 for k in OUTCOMES}, "scans": []}
    where, params = [], []
    if visible is not None:
        where.append("list_contains(?, i.location_id)")
        params.append(sorted(int(v) for v in visible))
    if category == "place":
        where.append("COALESCE(l.source, '') <> 'border' AND r.config_id NOT LIKE 'operation:%' AND r.config_id NOT LIKE 'regrid:%' AND r.config_id NOT LIKE 'manual:%'")
    elif category == "border":
        where.append("(i.location_id >= 1000000000 OR COALESCE(l.source, '') = 'border')")
    elif category == "region":
        where.append("r.config_id LIKE 'operation:%'")
    elif category == "manual":
        where.append("(r.config_id LIKE 'manual:%' OR r.config_id LIKE 'regrid:%')")
    if region and region.strip():
        where.append("loc.region_group = ?")
        params.append(region.strip())
    if query and query.strip():
        where.append("l.location_name ILIKE ?")
        params.append(f"%{query.strip()}%")
    if since:
        where.append("r.logical_local_date >= CAST(? AS DATE)")
        params.append(since)
    if until:
        where.append("r.logical_local_date <= CAST(? AS DATE)")
        params.append(until)
    base = " AND ".join(where) if where else "TRUE"
    counts_row = conn.execute(
        f"SELECT {', '.join(f'count(*) FILTER (WHERE {cond})' for cond in OUTCOMES.values())} {_FROM} WHERE {base}", params).fetchone()
    counts = {key: int(counts_row[n]) for n, key in enumerate(OUTCOMES)}
    cond = OUTCOMES.get(outcome, OUTCOMES["all"])
    rows = conn.execute(f"{_SELECT} {_FROM} WHERE {base} AND ({cond}) {_ORDER} LIMIT ? OFFSET ?", [*params, int(limit), int(offset)]).fetchall()
    return {"total": counts[outcome if outcome in OUTCOMES else "all"], "counts": counts, "scans": _shape(rows)}
