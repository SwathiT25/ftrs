"""What the Fortress package offers to itself: the monitoring behaviour that used to be reached through ``geoint.sdk.host``.

These were thin, lazily-importing wrappers inside GeoInt. They now live here, next to the code they call, so GeoInt no longer knows
the customer. Every function keeps its name and behaviour. (Neutral host services stay in ``geoint.sdk.host``.)
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, ContextManager, Optional, TypeVar

from geoint.sdk import host

T = TypeVar("T")


def audit(conn: Any, action: str, entity_type: str, entity_id: "str | None" = None, details: "dict[str, Any] | None" = None) -> None:
    """Write one row of the operations audit trail inside the caller's write transaction."""
    from fortress.api.routes import _audit

    _audit(conn, action, entity_type, entity_id, details)


def upsert_scan_location(conn: Any, location_id: int, name: str, lat: float, lon: float, radius_m: float, source: str) -> str:
    """Create/refresh a scan target (location + active square AOI) inside the caller's write transaction; returns the AOI id."""
    from fortress.modules.medium_resolution.daily_scan.application.pipeline import _upsert_location_and_aoi

    return _upsert_location_and_aoi(conn, location_id, name, lat, lon, radius_m, source=source)


def ensure_scan_locations(conn: Any, rows: "list[tuple[int, str, float, float, float]]", source: str) -> None:
    """Create many scan locations at once (``(id, name, lat, lon, radius_m)``); existing ones are re-activated. Inside the caller's write transaction."""
    from fortress.modules.medium_resolution.daily_scan.application.pipeline import bulk_ensure_scan_locations

    bulk_ensure_scan_locations(conn, rows, source)


def queue_scan(location_ids: "list[int]", logical_date: Any = None, before_date: Any = None, after_date: Any = None, config_id: "str | None" = None, email_alerts: bool = True) -> str:
    """Queue a manual scan of exactly these locations (forced); returns the run id. The caller checks nothing else is running.

    ``logical_date`` alone: the pictures of that day are compared with the day before. With ``before_date`` and ``after_date`` the two
    chosen days are compared. ``config_id`` gives the run its own row: a run with the default id replaces the daily run of the same date,
    so an operation must always pass its own."""
    from datetime import datetime, timezone

    from fortress.modules.medium_resolution.daily_scan.application.pipeline import create_scan_run

    compare = before_date is not None and after_date is not None
    day = after_date if compare else (logical_date or datetime.now(timezone.utc).date())
    return create_scan_run(day, datetime.now(timezone.utc).replace(tzinfo=None), force=True, location_ids=list(location_ids), allow_border=True,
                           compare_two_dates=compare, requested_before_date=before_date if compare else None, requested_after_date=after_date if compare else None,
                           config_id=config_id or "default", email_alerts=email_alerts)


def register_auto_targets(provider: Callable[..., "list[int]"], due: Optional[Callable[..., bool]] = None) -> None:
    """Add targets to the AUTOMATIC scan. ``provider(conn, logical_date)`` runs inside the run-creation transaction and returns ids of active
    locations; ``due(conn, logical_date)`` says whether any of them is due that day (so a day can run with only these targets)."""
    from fortress.modules.medium_resolution.daily_scan.application.pipeline import register_auto_target_provider

    register_auto_target_provider(provider, due)


def schedule_due(frequency: Optional[str], weekdays: Any, day: Any, monthday: Any = 1) -> bool:
    from fortress.modules.medium_resolution.daily_scan.domain import schedule

    return schedule.due_on(frequency, weekdays, day, monthday)


def schedule_validate(frequency: str, weekdays: Any, monthday: Any = 1) -> "tuple[str, list[int], int]":
    from fortress.modules.medium_resolution.daily_scan.domain import schedule

    freq, days = schedule.validate(frequency, weekdays)
    return freq, days, schedule.validate_monthday(freq, monthday)


def schedule_describe(frequency: Optional[str], weekdays: Any, monthday: Any = 1) -> str:
    from fortress.modules.medium_resolution.daily_scan.domain import schedule

    return schedule.describe(frequency, weekdays, monthday)


def create_monitored_location(name: str, lat: float, lon: float, radius_m: float) -> int:
    """Add a monitored location exactly like the Locations page does (catalog, timeline and sector lists); returns its id.
    Raises ``fastapi.HTTPException`` (409 duplicate name, 400 bad input) with a message fit for an administrator."""
    from fortress.api.routes import LocationCreate, create_location

    return int(create_location(LocationCreate(location_name=name, center_lat=lat, center_lon=lon, radius_m=radius_m))["location_id"])


def delete_monitored_location(location_id: int) -> None:
    """Undo ``create_monitored_location`` for a location that has no scan results yet."""
    from fortress.api.routes import delete_location

    delete_location(location_id)


def ingest_locations(location_ids: "list[int]", day: Any, actor: str, scope: str) -> "str | None":
    """Check and download the missing pictures of these locations for ``day`` (the day that has just ended when ``None``), in the background.
    Returns the check id, or ``None`` when another check is already running."""
    from fortress.modules.medium_resolution.daily_scan.application import ingest

    return ingest.start_manual(day, actor, list(location_ids), scope)


def monitored_place_pictures() -> "list[dict[str, Any]]":
    """Every active monitored place with its newest picture date and picture count (the Data section's place list)."""
    from fortress.modules.imagery.retention.application import data_overview

    return data_overview.places()


def place_pictures(conn: Any) -> "dict[int, tuple[Any, int]]":
    """Newest picture date and picture count per location id (stored archive + live catalog + daily downloads), inside the caller's transaction."""
    from fortress.modules.imagery.retention.application.data_overview import pictures_by_place

    return pictures_by_place(conn)


def purge_operation_runs(operation_id: str) -> "dict[str, Any]":
    """Delete the results of every scan an operation ran (records, alerts, picture files); see ``modules/retention/application/purge.py``."""
    from fortress.modules.imagery.retention.application.purge import purge_operation_runs as _purge

    return _purge(operation_id)


def restore_ui_places(conn: Any) -> None:
    """A place added through the screen that has no picture in the catalog stays visible in the timeline (inside the caller's write transaction)."""
    from fortress.modules.imagery.retention.application.purge import restore_ui_places as _restore

    _restore(conn)


def migrate_picture_layout(conn: Any) -> "dict[str, Any]":
    """Point the stored picture paths at the GeoInt/locations and GeoInt/regions layout (inside the caller's write transaction, idempotent); see ``modules/maintenance/application/restructure.py``."""
    from fortress.modules.imagery.maintenance.application.restructure import migrate as _migrate

    return _migrate(conn)


def purge_scan_run(run_id: str) -> "dict[str, Any]":
    """Delete one scan run (for example a daily scan) and everything it produced; see ``modules/retention/application/purge.py``."""
    from fortress.modules.imagery.retention.application.purge import purge_run as _purge

    return _purge(run_id)


def preingest_sync_state() -> dict[str, Any]:
    from fortress.modules.medium_resolution.daily_scan.application.pipeline import get_preingest_sync_state

    return get_preingest_sync_state()


def sync_preingested_catalog(*, force: bool = False) -> Any:
    from fortress.modules.medium_resolution.daily_scan.application.pipeline import sync_preingested_catalog as _sync

    return _sync(force=force)


def polygon_of_location(location: "Any") -> "Any":
    """The polygon (shapely) of a polygon place, from a row with ``geometry_type`` and ``aoi_geojson``; ``None`` for a circle place."""
    from fortress.modules.medium_resolution.daily_scan.application.pipeline import aoi_polygon

    return aoi_polygon(dict(location or {}))
