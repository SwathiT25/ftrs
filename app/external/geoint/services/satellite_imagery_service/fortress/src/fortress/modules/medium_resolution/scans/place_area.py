"""Change detection on a drawn or uploaded AREA between two dates, kept TEMPORARILY (Processing -> Change detection -> Draw a polygon / Upload GeoJSON).

Nothing about the area or the pictures is written to the database and no place is created: the two satellite pictures are downloaded into the comparison's own temporary folder
(see ``analysis.py``), compared with the shared engine, the result is cut to the shape, the downloaded tiles are deleted, and the result is listed for a few days and then
removed. A person who wants an area watched for good adds it as a place on the Places page; that is a different, deliberate action.

* ``check(geometry, before, after)``   which days really have a Planet picture of the area (metadata search, nothing downloaded): the requested day, and the nearest days with
  their cloud cover and coverage when the requested day has none, so the person picks a picture that exists.
* ``start(...)``                       download the two chosen days and compare them, in the background.
"""
from __future__ import annotations

import logging
import os
import shutil
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from shapely.geometry import Polygon

from fortress.modules.medium_resolution.scans import place_trigger as analysis
from geoint.sdk.core import aoi_shapes
from fortress.modules.imagery.uploads.application.imagery_upload import UploadError
from geoint.sdk.core.ops_schema import with_ops_read

logger = logging.getLogger("geoint.fortress.analysis_area")

_FIRST_DAY = date(2016, 1, 1)                      # the PlanetScope archive starts in 2016
_POOL_NAME = "fortress-area-analysis"


def _max_compare_days() -> int:
    try:
        return max(1, int(os.environ.get("FORTRESS_MAX_COMPARE_DAYS", "400")))
    except ValueError:
        return 400


def window_days() -> int:
    try:
        return max(1, min(60, int(os.environ.get("FORTRESS_NEARBY_WINDOW_DAYS", "10"))))
    except ValueError:
        return 10


def _api_key() -> str:
    key = os.environ.get("FORTRESS_PLANET_API_KEY", "").strip()
    if not key:
        raise UploadError("no_provider", "The satellite picture service is not set up on this server, so pictures of an area cannot be fetched. Ask an administrator, or compare pictures you upload.")
    return key


def _scan_settings() -> dict[str, Any]:
    """The same picture settings the scans use (zoom, cloud ceiling, tile coverage), read only."""
    row = with_ops_read(lambda conn: conn.execute(
        "SELECT planet_zoom_level, max_scene_cloud_percent, min_tile_coverage_percent FROM monitoring_scan_config WHERE config_id = 'default'").fetchone())
    return {"zoom": int(row[0]) if row and row[0] else 15, "max_cloud": float(row[1]) if row and row[1] is not None else 30.0,
            "min_coverage": float(row[2]) if row and row[2] is not None else 50.0}


def clean_area(geometry: dict[str, Any], zoom: int) -> tuple[Polygon, dict[str, Any]]:
    """The shape the person drew or uploaded, cleaned and inside the same limits as a saved place (area, tiles, latitude)."""
    from shapely.geometry import shape

    try:
        raw = geometry.get("geometry") if geometry.get("type") == "Feature" else geometry
        return aoi_shapes.validate_polygon(shape(raw), zoom)
    except aoi_shapes.ShapeError as exc:
        raise UploadError(exc.code, exc.message) from exc
    except Exception as exc:  # noqa: BLE001
        raise UploadError("bad_geometry", "The shape is not valid GeoJSON.") from exc


def parse_day(value: str, name: str) -> date:
    try:
        day = date.fromisoformat(str(value))
    except ValueError as exc:
        raise UploadError("bad_date", f"{name} must be a date written YYYY-MM-DD.") from exc
    if day > datetime.now(timezone.utc).date():
        raise UploadError("bad_date", f"{name} cannot be in the future.")
    if day < _FIRST_DAY:
        raise UploadError("bad_date", f"{name} is before {_FIRST_DAY.isoformat()}: the satellite archive starts in 2016.")
    return day


def check_dates(before: date, after: date) -> None:
    if before >= after:
        raise UploadError("bad_dates", "The past date must be earlier than the present date.")
    if (after - before).days > _max_compare_days():
        raise UploadError("bad_dates", f"The two dates are {(after - before).days} days apart; the limit is {_max_compare_days()} days. Choose dates closer together.")


def check(geometry: dict[str, Any], before_date: str, after_date: str) -> dict[str, Any]:
    """Which days have a picture of the area. Metadata only: nothing is downloaded, stored or counted against the Planet download quota."""
    from geoint.sdk.core import planet_adapter

    settings = _scan_settings()
    polygon, facts = clean_area(geometry, settings["zoom"])
    before, after = parse_day(before_date, "The past date"), parse_day(after_date, "The present date")
    check_dates(before, after)
    key = _api_key()
    try:
        sides = {"before": planet_adapter.nearby_days(key, polygon, before, window_days()), "after": planet_adapter.nearby_days(key, polygon, after, window_days())}
    except planet_adapter.PlanetError as exc:
        raise UploadError(exc.code, exc.message) from exc
    for side in sides.values():
        exact = side["exact"]
        side["usable"] = bool(exact and exact["coverage_percent"] >= settings["min_coverage"])
    return {"facts": facts, "max_cloud_percent": settings["max_cloud"], "min_coverage_percent": settings["min_coverage"], **sides}


def start(*, owner: str | None, label: str, geometry: dict[str, Any], before_day: str, after_day: str, requested_before: str | None = None,
          requested_after: str | None = None, model: str | None = None, threshold: float | None = None, background: bool = True, source: str | None = None) -> dict[str, Any]:
    """Download the two chosen days of the area and compare them. ``before_day`` / ``after_day`` are the days whose pictures are used (the requested days, or the nearby days
    the person chose instead). Returns the record at once; it is ``running`` until the pictures are fetched and compared."""
    settings = _scan_settings()
    polygon, facts = clean_area(geometry, settings["zoom"])
    before, after = parse_day(before_day, "The past picture's day"), parse_day(after_day, "The present picture's day")
    check_dates(before, after)
    _api_key()
    analysis.ensure_capacity(owner)
    stats: dict[str, Any] = {
        "located": True, "warnings": [], "area": {"geometry": aoi_shapes.polygon_geojson(polygon), "area_km2": facts["area_km2"], "tile_count": facts["tile_count"]},
        "before_date": before.isoformat(), "after_date": after.isoformat(), "requested_before": requested_before or before.isoformat(),
        "requested_after": requested_after or after.isoformat(), "stage": "queued", "source": source or "drawn",
    }
    for side, requested, used in (("before", requested_before, before), ("after", requested_after, after)):
        if requested and requested != used.isoformat():
            stats["warnings"].append(f"No usable picture on {requested} for the {side} side: the picture of {used.isoformat()} was used instead.")
    record = analysis.create_record(owner=owner, kind="area", label=label, stats=stats)
    analysis_id = record["analysis_id"]
    folder = analysis.folder_of(analysis_id)
    job = lambda: _run(analysis_id, folder, label, polygon, before, after, settings, model, threshold, stats)       # noqa: E731
    if background:
        _pool().submit(job)
    else:
        job()
    return analysis.get(analysis_id) or record


_POOL = None


def _pool():
    global _POOL
    if _POOL is None:
        from concurrent.futures import ThreadPoolExecutor

        _POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix=_POOL_NAME)
    return _POOL


def _stage(analysis_id: str, stats: dict[str, Any], stage: str) -> None:
    stats["stage"] = stage
    analysis._update(analysis_id, stats=stats)


def _download(analysis_id: str, folder: Path, side: str, day: date, polygon: Polygon, settings: dict[str, Any], stats: dict[str, Any]) -> None:
    """One picture of the area into the comparison's own folder (``input/<side>.png`` + ``.pgw``); the downloaded tiles are removed straight after."""
    from geoint.sdk.core import planet_adapter

    centre = polygon.representative_point()
    work = folder / "imagery" / side
    try:
        result = planet_adapter.download_scene(
            api_key=_api_key(), requested_date=day, latitude=float(centre.y), longitude=float(centre.x), radius_m=aoi_shapes.facts(polygon, settings["zoom"])["radius_m"],
            zoom=settings["zoom"], output_root=work, location_key=side, location_name=side, imagery_run_id=f"{analysis_id}-{side}", location_id=None, lookback_days=0,
            max_cloud_percent=settings["max_cloud"], min_tile_coverage_percent=settings["min_coverage"], tile_workers=int(os.environ.get("FORTRESS_PLANET_TILE_WORKERS", "16")),
            log=lambda message: logger.info("area comparison %s %s: %s", analysis_id, side, message), aoi_polygon=polygon)
    except RuntimeError as exc:
        if "No PSScene candidates" in str(exc) or "No requested tile is covered" in str(exc):
            raise UploadError("no_picture", f"There is no satellite picture of this area on {day.isoformat()}. Check the dates again and choose one of the nearby days offered.") from exc
        raise
    shutil.copyfile(result["mosaic_path"], folder / "input" / f"{side}.png")
    shutil.copyfile(result["pgw_path"], folder / "input" / f"{side}.pgw")
    stats[side] = {"day": day.isoformat(), "cloud_percent": result.get("cloud_percent"), "coverage_percent": result.get("coverage_percent"),
                   "scenes": len(result.get("selected_scene_ids") or []), "tiles": result.get("tile_count")}
    shutil.rmtree(work, ignore_errors=True)


def _run(analysis_id: str, folder: Path, label: str, polygon: Polygon, before: date, after: date, settings: dict[str, Any], model: str | None, threshold: float | None,
         stats: dict[str, Any]) -> None:
    try:
        for side, day in (("before", before), ("after", after)):
            _stage(analysis_id, stats, f"downloading the {side} picture ({day.isoformat()})")
            _download(analysis_id, folder, side, day, polygon, settings, stats)
        shutil.rmtree(folder / "imagery", ignore_errors=True)
        _stage(analysis_id, stats, "comparing the two pictures")
        analysis.compare_and_store(analysis_id, folder, label, model, threshold, stats, polygon)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Area comparison %s failed", analysis_id)
        message = str(exc) if isinstance(exc, UploadError) else (getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}")
        shutil.rmtree(folder / "imagery", ignore_errors=True)
        analysis._update(analysis_id, status="failed", error=str(message)[:600], stats=stats)
    finally:
        analysis._INFLIGHT.discard(analysis_id)
