"""Person-facing OSM routes under /fortress/osm: areas (draw, upload, or an OSM relation id). Changes, health and run-now live in monitor.py (/fortress/osm-monitor/api).

A person limited to their own places sees and edits only the areas they added; an administrator sees all. Adding an area asks a limited person for their
password, like adding a place does.
"""
from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from shapely.geometry import mapping
from starlette.concurrency import run_in_threadpool

from geoint.sdk import scope as _scope
from geoint.sdk.core import aoi_shapes as _shapes
from fortress.modules.imagery.feeds.infrastructure import control_client as cc
from fortress.modules.osm.domain import areas as dom, borders
from fortress.modules.osm.application import service, tilesync, tilesync_scheduler
from fortress.modules.osm.infrastructure import store, tilesync_client
from fortress.modules.imagery.uploads.api.uploads import _confirm_password, _fail, _receive

logger = logging.getLogger("geoint.fortress.osm.api")
router = APIRouter(prefix="/fortress/osm", tags=["fortress-osm"])
MAX_COMMIT = 50


def _actor() -> str:
    return _scope.current_actor("api") or "api"


def _limited() -> bool:
    return _scope.visible_locations() is not None


def _visible_ids() -> Optional[list[str]]:
    """None = every area; else the ids of the areas this person added or owns via monitored places."""
    if not _limited():
        return None
    return [a["area_id"] for a in store.list_areas(only_created_by=_actor(), visible_location_ids=_scope.visible_locations())]


def _own_or_404(area_id: str) -> dict[str, Any]:
    area = store.get_area(area_id)
    if area is None:
        raise HTTPException(status_code=404, detail="Not found")
    if _limited():
        allowed_locs = _scope.visible_locations() or ()
        is_own_place = area.get("origin") == "place" and area_id.startswith("p") and area_id[1:].isdigit() and int(area_id[1:]) in allowed_locs
        if area["created_by"] != _actor() and not is_own_place:
            raise HTTPException(status_code=404, detail="Not found")
    return area


class NewArea(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    geometry: Optional[dict[str, Any]] = None
    relation_id: Optional[int] = None
    border_codes: Optional[list[str]] = None
    password: str = Field("", max_length=1024)


class AreaPatch(BaseModel):
    name: Optional[str] = Field(None, min_length=2, max_length=120)
    active: Optional[bool] = None
    border_codes: Optional[list[str]] = None


class ShapeCheck(BaseModel):
    geometry: dict[str, Any]


def _dom_fail(exc: dom.AreaError) -> HTTPException:
    return _fail(exc.code, exc.message)


def _limits() -> dict[str, Any]:
    return {"max_area_km2": dom.max_area_km2(), "max_areas_per_person": dom.max_areas_per_person(), "max_vertices": _shapes.MAX_VERTICES, "max_shapes_per_upload": _shapes.MAX_FEATURES}


def _create(name: str, geometry: Optional[dict[str, Any]], relation_id: Optional[int], border_codes: Optional[list[str]] = None) -> dict[str, Any]:
    clean_name = name.strip()
    if len(clean_name) < 2:
        raise _fail("bad_name", "Give the area a name (at least 2 letters).")
    if _limited() and store.count_created_by(_actor()) >= dom.max_areas_per_person():
        raise _fail("area_limit", f"You can watch at most {dom.max_areas_per_person()} areas. Remove one first.", 409)
    try:
        codes = borders.normalize_border_codes(border_codes)
        if codes and _limited():
            raise _fail("admin_only", "Only an administrator can assign an area to a border.", 403)
        if (geometry is None) == (relation_id is None):
            raise dom.AreaError("bad_area", "Give either a shape or an OSM relation id.")
        if geometry is not None:
            clean, _facts = dom.check_shape(geometry)
            return store.add_area(clean_name, "polygon", clean, None, dom.bbox_snwe(clean), _actor(), codes)
        return store.add_area(clean_name, "relation", None, dom.check_relation(relation_id), None, _actor(), codes)
    except dom.AreaError as exc:
        raise _dom_fail(exc) from exc


@router.get("/areas")
def list_areas() -> dict[str, Any]:
    service.sync_managed_areas()           # the monitored places and configured regions are there from the first look, not from the first collector run
    areas = store.list_areas(only_created_by=_actor(), visible_location_ids=_scope.visible_locations()) if _limited() else store.list_areas()
    return {"areas": service.with_outlines(areas), "limits": _limits(), "borders": [] if _limited() else borders.list_borders()}


@router.post("/areas/check")
def check_area(body: ShapeCheck) -> dict[str, Any]:
    try:
        geometry, facts = dom.check_shape(body.geometry)
    except dom.AreaError as exc:
        raise _dom_fail(exc) from exc
    return {"ok": True, "geometry": geometry, "facts": facts, "limits": _limits()}


@router.post("/areas/preview")
async def preview_areas(files: list[UploadFile] = File(...), crs: Optional[str] = Form(None)) -> dict[str, Any]:
    """Shapes found in uploaded GeoJSON / KML / Shapefile, each checked against the OSM limits. Nothing is saved."""
    with tempfile.TemporaryDirectory(prefix="osm-areas-") as tmp:
        saved = await _receive(files, Path(tmp))
        try:
            found = await run_in_threadpool(_shapes.read_area_files, saved, crs)
        except _shapes.ShapeError as exc:
            raise _fail(exc.code, exc.message) from exc
    out = []
    for i, item in enumerate(found):
        entry: dict[str, Any] = {"index": i, "name": item["name"], "source": item["source"], "geometry": None, "facts": None, "error": item["error"]}
        if item["error"] is None:
            try:
                geometry, facts = dom.check_shape(mapping(item["geometry"]))
                entry.update(geometry=geometry, facts=facts)
            except dom.AreaError as exc:
                entry["error"] = {"code": exc.code, "message": exc.message}
        out.append(entry)
    return {"shapes": out, "usable": sum(1 for e in out if e["error"] is None), "limits": _limits()}


HISTORY_DAYS = 30


def _load_history_of(area_id: str) -> bool:
    """A newly added area loads its own last 30 days (quietly, no alerts) without re-reading every other area. Best effort: the area is saved either way."""
    try:
        cc.call("POST", "/feeds/osm_sync/run", json={"options": {"area_ids": [area_id], "hours": HISTORY_DAYS * 24.0, "quiet": True}}, timeout=6.0, actor=_actor())
        return True
    except Exception:  # noqa: BLE001 - not connected / refused: the next scheduled check still reads the area
        return False


@router.post("/areas", status_code=201)
async def add_area(body: NewArea) -> dict[str, Any]:
    _confirm_password(body.password)
    created = await run_in_threadpool(_create, body.name, body.geometry, body.relation_id, body.border_codes)
    created["history_loading"] = await run_in_threadpool(_load_history_of, created["area_id"])
    return created


def _not_managed(area: dict[str, Any], what: str) -> None:
    if area.get("origin", "user") != "user":
        raise _fail("managed_area", f"This area follows the monitored places and cannot be {what}. Pause it instead if you do not want it watched.", 409)


@router.patch("/areas/{area_id}")
def patch_area(area_id: str, body: AreaPatch) -> dict[str, Any]:
    area = _own_or_404(area_id)
    clean_name: Optional[str] = None
    if body.name is not None:
        _not_managed(area, "renamed")
        clean_name = body.name.strip()
        if len(clean_name) < 2:
            raise _fail("bad_name", "Give the area a name (at least 2 letters).")
    codes: Optional[list[str]] = None
    if body.border_codes is not None:
        if _limited():
            raise _fail("admin_only", "Only an administrator can assign an area to a border.", 403)
        try:
            codes = borders.normalize_border_codes(body.border_codes)
        except dom.AreaError as exc:
            raise _dom_fail(exc) from exc
    return store.set_area(area_id, clean_name, body.active, codes) or {}


@router.delete("/areas/{area_id}")
def delete_area(area_id: str) -> dict[str, Any]:
    _not_managed(_own_or_404(area_id), "removed")
    return {"deleted": store.delete_area(area_id)}


# ---------------------------------------------------------------------------------------------------------- basemap & tile-sync integration (:8094)
def _tilesync_fail(exc: Exception) -> HTTPException:
    if isinstance(exc, tilesync_client.TileSyncBadRequest):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, tilesync_client.TileSyncUnavailable):
        return HTTPException(status_code=503, detail=str(exc))
    return HTTPException(status_code=500, detail=str(exc))


@router.get("/tiles-sync/status")
def tilesync_status() -> dict[str, Any]:
    """Basemap vector-tile replication status (5-stage progress, NAS storage, daily growth)."""
    return tilesync.status_view()


@router.get("/tiles-sync/regions")
def tilesync_regions() -> dict[str, Any]:
    """8-continent vector-tile replication status and sequence lag."""
    return tilesync.regions_view()


@router.get("/tiles-sync/sequences")
def tilesync_sequences(region: str = Query("asia", min_length=2, max_length=40)) -> dict[str, Any]:
    """Historical diff JSON snapshots available for one continent."""
    try:
        return tilesync.sequences_view(region.strip().lower())
    except Exception as exc:  # noqa: BLE001
        raise _tilesync_fail(exc) from exc


@router.get("/tiles-sync/changes")
def tilesync_changes(
    region: str = Query("asia", min_length=2, max_length=40),
    file: Optional[str] = Query(None, max_length=120),
    border: Optional[str] = Query(None, max_length=16),
) -> dict[str, Any]:
    """Continental diff telemetry + notable features annotated against watched areas/borders."""
    try:
        limited = _limited()
        return tilesync.changes_view(
            region=region.strip().lower(),
            filename=file,
            border=border if not limited else None,
            only_created_by=_actor() if limited else None,
            visible_location_ids=_scope.visible_locations() if limited else None,
        )
    except dom.AreaError as exc:
        raise _dom_fail(exc) from exc
    except Exception as exc:  # noqa: BLE001
        raise _tilesync_fail(exc) from exc


@router.get("/tiles-sync/logs")
def tilesync_logs() -> dict[str, Any]:
    """Latest pipeline build log tail (administrators)."""
    return tilesync.logs_view()


@router.get("/tiles-sync/report.csv")
def tilesync_report_csv() -> Response:
    """Download the continental vector-tile replication report as CSV."""
    try:
        csv_body = tilesync.report_csv()
    except Exception as exc:  # noqa: BLE001
        raise _tilesync_fail(exc) from exc
    return Response(
        csv_body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="osm_tilesync_report.csv"'},
    )


@router.post("/tiles-sync/run")
def tilesync_run(region: str = Query("all", min_length=2, max_length=40)) -> dict[str, Any]:
    """Trigger an on-demand regional or 8-continent vector-tile update on the upstream tilesync server."""
    try:
        return tilesync.run_region(region.strip().lower())
    except Exception as exc:  # noqa: BLE001
        raise _tilesync_fail(exc) from exc


@router.post("/tiles-sync/stop")
def tilesync_stop() -> dict[str, Any]:
    """Stop the active upstream vector-tile replication run."""
    try:
        return tilesync.stop_run()
    except Exception as exc:  # noqa: BLE001
        raise _tilesync_fail(exc) from exc


class AutosyncPatch(BaseModel):
    enabled: bool = False
    cadence: str = Field(default="daily", max_length=16)
    time_ist: str = Field(default="22:00", max_length=5)
    day_of_week: int = Field(default=0, ge=0, le=6)
    region: str = Field(default="all", min_length=2, max_length=40)


@router.get("/tiles-sync/autosync")
def tilesync_autosync_get() -> dict[str, Any]:
    """Return the persisted GeoInt auto-sync schedule and upstream host cron status."""
    return tilesync_scheduler.get_autosync_view()


@router.put("/tiles-sync/autosync")
def tilesync_autosync_put(body: AutosyncPatch) -> dict[str, Any]:
    """Validate and save the GeoInt auto-sync schedule without triggering a pipeline run."""
    try:
        return tilesync_scheduler.save_autosync(
            enabled=body.enabled,
            cadence=body.cadence,
            time_ist=body.time_ist,
            day_of_week=body.day_of_week,
            region=body.region,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

