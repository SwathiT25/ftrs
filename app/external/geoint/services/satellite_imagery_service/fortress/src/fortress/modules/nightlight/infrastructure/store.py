"""Reads and writes of night-light monitoring (tables defined in ops_schema): settings, the per-place switch, runs and events."""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any, Optional

from geoint.sdk import host

from fortress.modules.nightlight.domain import rules


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _iso(v: Any) -> Any:
    return (v.isoformat() + "Z") if isinstance(v, datetime) else (v.isoformat() if isinstance(v, date) else v)


# ------------------------------------------------------------------------------------------------- settings
def get_settings() -> dict[str, Any]:
    return rules.parse_stored(dict(host.nightlight_read(lambda c: c.execute("SELECT setting_key, setting_value FROM monitoring_nightlight_settings").fetchall())))


def set_settings(patch: dict[str, Any]) -> dict[str, Any]:
    clean = rules.clean_settings(patch)

    def write(c: Any) -> None:
        for k, v in clean.items():
            c.execute("INSERT INTO monitoring_nightlight_settings (setting_key, setting_value) VALUES (?, ?) ON CONFLICT (setting_key) DO UPDATE SET setting_value = excluded.setting_value",
                      [k, ("true" if v else "false") if isinstance(v, bool) else str(v)])
    host.nightlight_write(write)
    return get_settings()


# ------------------------------------------------------------------------------------------------- runs
def begin_run(night_date: date, version: str, quiet: bool, force: bool = False) -> tuple[str, bool]:
    """One run per night and version. Returns (run_id, created); asked twice for the same version it is not processed twice unless `force`."""
    run_id = uuid.uuid4().hex

    def write(c: Any) -> tuple[str, bool]:
        old = c.execute("SELECT run_id FROM monitoring_nightlight_runs WHERE night_date = ? AND version = ? AND status IN ('running', 'completed') ORDER BY started_at DESC LIMIT 1",
                        [night_date, version]).fetchone()
        if old and not force:
            return old[0], False
        c.execute("INSERT INTO monitoring_nightlight_runs (run_id, night_date, version, status, quiet, started_at) VALUES (?, ?, ?, 'running', ?, ?)", [run_id, night_date, version, quiet, now()])
        return run_id, True
    return host.nightlight_write(write)


def finish_run(run_id: str, status: str, places: int = 0, alerts: int = 0, error: Optional[str] = None) -> None:
    host.nightlight_write(lambda c: c.execute("UPDATE monitoring_nightlight_runs SET status = ?, places_checked = ?, alerts_raised = ?, error_message = ?, finished_at = ? WHERE run_id = ?",
                                       [status, places, alerts, error, now(), run_id]))


def recent_runs(limit: int = 30) -> list[dict[str, Any]]:
    rows = host.nightlight_read(lambda c: c.execute("SELECT run_id, night_date, version, status, places_checked, alerts_raised, quiet, error_message, started_at, finished_at "
                                             "FROM monitoring_nightlight_runs ORDER BY started_at DESC LIMIT ?", [limit]).fetchall())
    return [{"run_id": r[0], "date": _iso(r[1]), "version": r[2], "status": r[3], "places_checked": r[4], "alerts_raised": r[5], "quiet": bool(r[6]), "error": r[7],
             "started_at": _iso(r[8]), "finished_at": _iso(r[9])} for r in rows]


# ------------------------------------------------------------------------------------------------- events (the outage / surge list)
def add_event(run_id: str, location_id: int, night: date, rule: str, mean: float, baseline: float, change: float, observed: float, alert_id: Optional[int]) -> None:
    eid = f"{night.isoformat()}:{location_id}:{rule}"          # one event per place, night and rule: a re-run replaces it

    def write(c: Any) -> None:
        c.execute("DELETE FROM monitoring_nightlight_events WHERE event_id = ?", [eid])
        c.execute("INSERT INTO monitoring_nightlight_events (event_id, run_id, location_id, night_date, rule, mean_radiance, baseline_radiance, change_percent, observed_percent, alert_id, created_at) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [eid, run_id, location_id, night, rule, mean, baseline, change, observed, alert_id, now()])
    host.nightlight_write(write)


def events(rule: Optional[str] = None, location_id: Optional[int] = None, limit: int = 200, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
    where, args = "WHERE 1=1", []
    if rule:
        where += " AND e.rule = ?"; args.append(rule)
    if location_id:
        where += " AND e.location_id = ?"; args.append(location_id)

    def read(c: Any) -> tuple[list[tuple], int]:
        total = c.execute(f"SELECT COUNT(*) FROM monitoring_nightlight_events e {where}", args).fetchone()[0]
        rows = c.execute("SELECT e.event_id, e.location_id, COALESCE(l.name, CAST(e.location_id AS VARCHAR)), e.night_date, e.rule, e.mean_radiance, e.baseline_radiance, "
                         f"e.change_percent, e.observed_percent, e.alert_id FROM monitoring_nightlight_events e LEFT JOIN monitoring_nightlight_regions l ON l.region_id = e.location_id {where} "
                         "ORDER BY e.night_date DESC, e.location_id LIMIT ? OFFSET ?", [*args, limit, offset]).fetchall()
        return rows, int(total)
    rows, total = host.nightlight_read(read)
    return ([{"event_id": r[0], "location_id": r[1], "place": r[2], "date": _iso(r[3]), "rule": r[4], "mean": r[5], "baseline": r[6], "change_percent": r[7], "observed_percent": r[8], "alert_id": r[9]}
             for r in rows], total)


def latest_stats() -> dict[int, dict[str, Any]]:
    """The newest measured night of every place that has one (one read for the whole places list)."""
    rows = host.nightlight_read(lambda c: c.execute(
        "SELECT s.location_id, s.night_date, s.mean_radiance, s.observed_cells, s.total_cells FROM nightlight_place_stats s "
        "JOIN (SELECT location_id, MAX(night_date) d FROM nightlight_place_stats GROUP BY location_id) m ON m.location_id = s.location_id AND m.d = s.night_date").fetchall())
    return {int(r[0]): {"date": _iso(r[1]), "mean": r[2], "observed_percent": round(100.0 * r[3] / r[4], 2) if r[4] else 0.0} for r in rows}


# ------------------------------------------------------------------------------------------------- analyst feedback & calibration
def feedback_map() -> dict[str, dict[str, Any]]:
    """All stored analyst labels keyed by event_id."""
    rows = host.nightlight_read(lambda c: c.execute(
        "SELECT event_id, location_id, night_date, rule, level, label, reason, note, change_percent, mean_radiance, baseline_radiance, observed_percent, reviewed_by, reviewed_at "
        "FROM monitoring_nightlight_feedback ORDER BY reviewed_at DESC"
    ).fetchall())
    return {
        r[0]: {
            "event_id": r[0], "location_id": r[1], "date": _iso(r[2]), "rule": r[3], "level": r[4],
            "label": r[5], "reason": r[6], "note": r[7], "change_percent": r[8], "mean": r[9],
            "baseline": r[10], "observed_percent": r[11], "reviewed_by": r[12], "reviewed_at": _iso(r[13]),
        }
        for r in rows
    }


def list_feedback(limit: int = 200) -> list[dict[str, Any]]:
    rows = host.nightlight_read(lambda c: c.execute(
        "SELECT f.event_id, f.location_id, COALESCE(l.name, CAST(f.location_id AS VARCHAR)), f.night_date, f.rule, f.level, f.label, f.reason, f.note, "
        "f.change_percent, f.mean_radiance, f.baseline_radiance, f.observed_percent, f.reviewed_by, f.reviewed_at "
        "FROM monitoring_nightlight_feedback f LEFT JOIN monitoring_nightlight_regions l ON l.region_id = f.location_id "
        "ORDER BY f.reviewed_at DESC LIMIT ?", [limit]
    ).fetchall())
    return [
        {
            "event_id": r[0], "region_id": r[1], "region": r[2], "date": _iso(r[3]), "rule": r[4], "level": r[5],
            "label": r[6], "reason": r[7], "note": r[8], "change_percent": r[9], "mean": r[10],
            "baseline": r[11], "observed_percent": r[12], "reviewed_by": r[13], "reviewed_at": _iso(r[14]),
        }
        for r in rows
    ]


def set_feedback(
    event_id: str,
    location_id: int,
    night: date,
    rule: str,
    level: str,
    label: str,
    reason: Optional[str],
    note: str,
    *,
    change_percent: Optional[float],
    mean: Optional[float],
    baseline: Optional[float],
    observed_percent: Optional[float],
    actor: Optional[str],
) -> Optional[dict[str, Any]]:
    """Save or clear (`label == ""`) an analyst's confirm/reject label for one event."""
    def write(c: Any) -> Optional[dict[str, Any]]:
        if not label:
            c.execute("DELETE FROM monitoring_nightlight_feedback WHERE event_id = ?", [event_id])
            return None
        ts = now()
        c.execute("DELETE FROM monitoring_nightlight_feedback WHERE event_id = ?", [event_id])
        c.execute(
            "INSERT INTO monitoring_nightlight_feedback "
            "(event_id, location_id, night_date, rule, level, label, reason, note, change_percent, mean_radiance, baseline_radiance, observed_percent, reviewed_by, reviewed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [event_id, location_id, night, rule, level, label, reason or None, note.strip(), change_percent, mean, baseline, observed_percent, actor, ts],
        )
        return {
            "event_id": event_id, "location_id": location_id, "date": night.isoformat(), "rule": rule, "level": level,
            "label": label, "reason": reason or None, "note": note.strip(), "reviewed_by": actor, "reviewed_at": _iso(ts),
        }
    return host.nightlight_write(write)


def record_calibration(
    *,
    actor: Optional[str],
    sample_count: int,
    confirmed_count: int,
    rejected_count: int,
    precision_before: Optional[float],
    precision_after: Optional[float],
    old_settings: dict[str, Any],
    new_settings: dict[str, Any],
    applied: bool,
    notes: str = "",
) -> str:
    cid = uuid.uuid4().hex[:16]
    host.nightlight_write(lambda c: c.execute(
        "INSERT INTO monitoring_nightlight_calibrations "
        "(calibration_id, created_at, created_by, sample_count, confirmed_count, rejected_count, precision_before, precision_after, "
        "old_drop_percent, old_surge_percent, old_min_observed_percent, new_drop_percent, new_surge_percent, new_min_observed_percent, applied, notes) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            cid, now(), actor, sample_count, confirmed_count, rejected_count, precision_before, precision_after,
            float(old_settings["drop_percent"]), float(old_settings["surge_percent"]), float(old_settings["min_observed_percent"]),
            float(new_settings["drop_percent"]), float(new_settings["surge_percent"]), float(new_settings["min_observed_percent"]),
            bool(applied), notes.strip(),
        ],
    ))
    return cid


def recent_calibrations(limit: int = 20) -> list[dict[str, Any]]:
    rows = host.nightlight_read(lambda c: c.execute(
        "SELECT calibration_id, created_at, created_by, sample_count, confirmed_count, rejected_count, precision_before, precision_after, "
        "old_drop_percent, old_surge_percent, old_min_observed_percent, new_drop_percent, new_surge_percent, new_min_observed_percent, applied, notes "
        "FROM monitoring_nightlight_calibrations ORDER BY created_at DESC LIMIT ?", [limit]
    ).fetchall())
    return [
        {
            "calibration_id": r[0], "created_at": _iso(r[1]), "created_by": r[2],
            "sample_count": r[3], "confirmed_count": r[4], "rejected_count": r[5],
            "precision_before": r[6], "precision_after": r[7],
            "old": {"drop_percent": r[8], "surge_percent": r[9], "min_observed_percent": r[10]},
            "new": {"drop_percent": r[11], "surge_percent": r[12], "min_observed_percent": r[13]},
            "applied": bool(r[14]), "notes": r[15] or "",
        }
        for r in rows
    ]
