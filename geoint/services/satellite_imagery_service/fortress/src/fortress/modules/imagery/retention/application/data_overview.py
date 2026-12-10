"""The Data section: how healthy the picture data is, place by place, in everyday terms."""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from geoint.sdk.core.ops_schema import ops_db_path, with_ops_read

LIVE_ROOT_DEFAULT = "/app/fortress/live-images"


def live_root() -> Path:
    return Path(os.environ.get("FORTRESS_LIVE_IMAGE_ROOT", LIVE_ROOT_DEFAULT)).expanduser()


def nas_status() -> tuple[bool, str]:
    """Can the Data Store (where the pictures live) be read right now?"""
    from geoint.sdk.core.config import get_settings

    root = Path(get_settings().mosaic_mount)
    if not root.is_dir():
        return False, "The Data Store is not connected to the server."
    try:
        has_files = False
        r_str = str(root)
        for r, dirs, files in os.walk(root):
            if files:
                has_files = True
                break
            if r[len(r_str):].count(os.sep) >= 4:
                dirs.clear()
        if not has_files:
            return False, "The Data Store is not connected to the server (storage path has no files)."
    except OSError:
        return False, "The Data Store is connected but cannot be read."
    return True, "The Data Store is connected and readable."


def storage_status() -> tuple[bool, str]:
    """Check the application-owned database path without touching NAS imagery."""
    path = ops_db_path()
    try:
        if path.is_file() and os.access(path, os.W_OK):
            return True, "The Fortress operations database is writable."
        if not path.exists() and path.parent.is_dir() and os.access(path.parent, os.W_OK):
            return True, "The Fortress database directory is writable."
    except OSError:
        pass
    return False, "The Fortress operations database is read-only or its directory is not writable."


def _today() -> date:
    from fortress.modules.medium_resolution.daily_scan.application.ingest import _scan_config

    tz = ZoneInfo(str(_scan_config().get("timezone") or "Asia/Kolkata"))
    return datetime.now(timezone.utc).astimezone(tz).date()


_PICTURE_SOURCES = (
    "SELECT location_id, MAX(acquisition_date) AS d, COUNT(*) AS n FROM mosaics WHERE acquisition_date IS NOT NULL GROUP BY location_id",
    "SELECT location_id, MAX(acquisition_date), COUNT(*) FROM catalog_mosaics GROUP BY location_id",
    "SELECT location_id, MAX(acquisition_date), COUNT(*) FROM monitoring_imagery_runs WHERE status = 'completed' AND acquisition_date IS NOT NULL GROUP BY location_id",
)


def pictures_by_place(conn: Any) -> dict[int, tuple[date | None, int]]:
    """Newest picture date and number of pictures per place, across the stored archive, the live catalog and the daily downloads."""
    out: dict[int, tuple[date | None, int]] = {}
    for sql in _PICTURE_SOURCES:
        try:
            rows = conn.execute(sql).fetchall()
        except Exception:  # noqa: BLE001 - a table that does not exist (a test database) just contributes nothing
            continue
        for location_id, newest, count in rows:
            known_date, known_count = out.get(int(location_id), (None, 0))
            out[int(location_id)] = (max([d for d in (known_date, newest) if d is not None], default=None), known_count + int(count or 0))
    return out


def places() -> list[dict[str, Any]]:
    """Every active monitored place with its newest picture, oldest-picture first."""
    today = _today()

    def read(conn: Any) -> list[dict[str, Any]]:
        pics = pictures_by_place(conn)
        from fortress.modules.medium_resolution.daily_scan.application import scan_history

        rows = conn.execute(
            """SELECT l.location_id, l.location_name, a.center_lat, a.center_lon FROM monitoring_locations l
                 LEFT JOIN monitoring_location_aois a ON a.location_id = l.location_id AND a.active = true
                WHERE l.active = true AND COALESCE(l.source, '') <> 'border' ORDER BY l.location_name""").fetchall()
        markers = scan_history.marker_state(conn, [int(r[0]) for r in rows])          # only the places listed here, not every border block that was ever scanned
        out = []
        for location_id, name, lat, lon in rows:
            newest, count = pics.get(int(location_id), (None, 0))
            out.append({"location_id": int(location_id), "location_name": name, "center_lat": lat, "center_lon": lon, "pictures": count,
                        "last_picture": newest.isoformat() if newest else None, "days_old": (today - newest).days if newest else None,
                        # the marker follows the newest scan that finished completely, not the newest picture (a scan can fail after its picture came in)
                        "marker": scan_history.state_for(markers, int(location_id))})
        return out

    items = with_ops_read(read)
    items.sort(key=lambda p: (p["days_old"] is not None, -(p["days_old"] or 0), p["location_name"].lower()))
    return items


def _places_in_every_table() -> dict[str, Any]:
    try:
        from fortress.modules.imagery.places.application import places_sync

        found = places_sync.health()
    except Exception:  # noqa: BLE001 - a health line must never break the summary
        return {"name": "Places in every table", "ok": True, "detail": "Not checked."}
    missing = found["places_missing_catalog"] + found["places_missing_canonical"]
    return {"name": "Places in every table", "ok": missing == 0,
            "detail": "Every place is known to the map, the timeline and the chatbot." if not missing else f"{missing} place entries are missing from a table; they are repaired within the hour."}


def _places_failing(items: list[dict[str, Any]]) -> dict[str, Any]:
    bad = [p["location_name"] for p in items if (p.get("marker") or {}).get("state") == "failing"]
    return {"name": "Places whose last scan failed", "ok": not bad,
            "detail": "No place is failing." if not bad else f"{len(bad)} place(s): " + ", ".join(bad[:5]) + ("..." if len(bad) > 5 else "")}


def summary() -> dict[str, Any]:
    from fortress.modules.medium_resolution.daily_scan.application import ingest

    items = places()
    fresh = lambda p, days: p["days_old"] is not None and p["days_old"] <= days      # noqa: E731
    counts = {
        "total": len(items),
        "up_to_date": sum(1 for p in items if fresh(p, 1)),          # picture of today or yesterday
        "this_week": sum(1 for p in items if fresh(p, 7) and not fresh(p, 1)),
        "older": sum(1 for p in items if p["days_old"] is not None and p["days_old"] > 7),
        "never": sum(1 for p in items if p["days_old"] is None),
    }

    def read(conn: Any) -> dict[str, Any]:
        pics = pictures_by_place(conn)
        total = sum(n for _, n in pics.values())
        dates = [d for d, _ in pics.values() if d]
        return {"stored": total, "newest": max(dates).isoformat() if dates else None, "oldest": None}

    pictures = with_ops_read(read)
    nas_ok, nas_note = nas_status()
    storage_ok, storage_note = storage_status()
    state = ingest.status()
    last = state["last"]
    health = [
        {"name": "Picture archive", "ok": pictures["stored"] > 0, "detail": f"{pictures['stored']:,} pictures stored" if pictures["stored"] else "No pictures are stored yet."},
        {"name": "Data Store connection", "ok": nas_ok, "detail": nas_note},
        {"name": "Fortress database", "ok": storage_ok, "detail": storage_note},
        {"name": "Places with a recent picture", "ok": counts["total"] == 0 or counts["up_to_date"] + counts["this_week"] >= counts["total"] * 0.8,
         "detail": f"{counts['up_to_date'] + counts['this_week']} of {counts['total']} places have a picture from the last 7 days."},
        _places_in_every_table(),
        _places_failing(items),
        {"name": "Daily picture check", "ok": True, "detail": f"Automatic (runs every day at {state['local_time']})." if state["enabled"] else "Manual mode (automatic daily check is off; configure in Picture check)."},
    ]
    return {"places": counts, "pictures": pictures, "health": health, "storage_writable": storage_ok, "stale": [p for p in items if p["days_old"] is None or p["days_old"] > 1][:30],
            "ingest": {"enabled": state["enabled"], "local_time": state["local_time"], "last": {k: last[k] for k in ("checked_date", "status", "message", "missing_places", "ingested_places", "unavailable_places", "failed_places", "finished_at_utc", "scope")} if last else None},
            "nas_ok": nas_ok, "today": _today().isoformat()}
