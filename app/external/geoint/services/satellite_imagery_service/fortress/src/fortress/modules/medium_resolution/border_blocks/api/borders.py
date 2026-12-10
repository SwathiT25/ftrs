"""Administrator API: border corridors, scan operations and the reference GeoJSON layers (all under ``/fortress``)."""
from __future__ import annotations

import logging
from datetime import date
from typing import Any, Literal, Optional

from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field, field_validator
from geoint.sdk import scope

from fortress.modules.medium_resolution.border_blocks.application import planner
from fortress.modules.medium_resolution.border_blocks.infrastructure import reference, store

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/fortress", tags=["fortress-borders"])


def _fail(exc: Exception) -> HTTPException:
    if isinstance(exc, store.OperationError):
        return HTTPException(status_code=exc.status, detail=str(exc))
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail="Not found")
    raise exc


def _actor() -> str:
    return scope.current_actor("api") or "api"


# ------------------------------------------------------------------------------------------------ borders
class LatLon(BaseModel):
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)


class Segment(BaseModel):
    """Two points on the map; the scan covers the stretch of border between them (both are snapped to the nearest border line)."""
    a: LatLon
    b: LatLon
    code: Optional[str] = Field(None, max_length=8)       # fix the border (PAK, CHN ...); None = the one both points are nearest to


class PlanRequest(BaseModel):
    codes: Optional[list[str]] = None                     # None / [] / ["ALL"] = every border
    states: Optional[list[str]] = Field(None, max_length=80)   # only the part of those borders that lies in these states (see GET /borders/states)
    segment: Optional[Segment] = None                     # or only the stretch between two points (not together with states)
    india_n: int = Field(planner.DEFAULT_SIDE_TILES, ge=0, le=500)
    foreign_n: int = Field(planner.DEFAULT_SIDE_TILES, ge=0, le=500)
    block_tiles: int = Field(planner.DEFAULT_BLOCK_TILES, ge=planner.MIN_BLOCK_TILES, le=planner.MAX_BLOCK_TILES)


@router.get("/borders")
def borders() -> dict[str, Any]:
    """The borders in the active atlas with their border-tile counts, and the limits the planner enforces."""
    try:
        return store.border_overview()
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.get("/borders/states")
def border_states() -> dict[str, Any]:
    """The Indian states that touch a land border, with their border tiles per neighbour."""
    try:
        return store.border_states()
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


def _scope(body: Any) -> dict[str, Any]:
    return {"states": body.states, "segment": body.segment.model_dump(exclude_none=True) if body.segment else None}


@router.post("/borders/plan")
def plan(body: PlanRequest) -> dict[str, Any]:
    """Dry run: tiles (border / India side / other-country side), ground area and number of scan targets for a corridor."""
    try:
        return store.public_plan(store.plan_border(body.codes, body.india_n, body.foreign_n, body.block_tiles, **_scope(body)))
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.post("/regions/plan")
def plan_region(body: RegionPlanRequest) -> dict[str, Any]:
    """Dry run for a region: how many scan targets, tiles and km² it needs, before anything is created."""
    try:
        return store.public_plan(store.plan_region(body.region.model_dump(exclude_none=True), body.block_tiles))
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


class RegionOnly(BaseModel):
    region: RegionShape


class RegionIngest(BaseModel):
    model_config = {"populate_by_name": True}
    region: RegionShape
    day: Optional[date] = Field(None, alias="date")


class OperationIngest(BaseModel):
    model_config = {"populate_by_name": True}
    day: Optional[date] = Field(None, alias="date")
    max_targets: int = Field(100, ge=1, le=store.MAX_BATCH)


def _past_day(day: Optional[date]) -> Optional[date]:
    if day and day >= date.today():
        raise HTTPException(status_code=422, detail="Choose a day that has already ended.")
    return day


@router.get("/data/borders")
def data_borders() -> dict[str, Any]:
    """Border-by-border picture coverage of the scan targets, and every operation's own coverage."""
    try:
        return store.border_analysis()
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.post("/regions/analyse")
def regions_analyse(body: RegionOnly) -> dict[str, Any]:
    """The monitored places inside a region and how fresh their pictures are."""
    try:
        return store.places_in_region(body.region.model_dump(exclude_none=True))
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.post("/regions/ingest", status_code=202)
def regions_ingest(body: RegionIngest) -> dict[str, Any]:
    """Check and download the missing pictures of every monitored place inside a region."""
    try:
        return {"check_id": store.ingest_region(body.region.model_dump(exclude_none=True), _past_day(body.day), _actor()), "status": "running"}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.post("/operations/{operation_id}/ingest", status_code=202)
def operation_ingest(operation_id: str, body: OperationIngest = OperationIngest()) -> dict[str, Any]:
    """Check and download the missing pictures of an operation's next batch of targets."""
    try:
        return {**store.ingest_operation(operation_id, _past_day(body.day), body.max_targets, _actor()), "status": "running"}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


class BorderPlaces(BaseModel):
    codes: Optional[list[str]] = None                     # None / [] / ["ALL"] = every border
    india_n: int = Field(planner.DEFAULT_SIDE_TILES, ge=0, le=500)                 # tiles on the India side of the border that get scanned
    foreign_n: int = Field(planner.DEFAULT_SIDE_TILES, ge=0, le=500)               # tiles on the other side
    block_tiles: int = Field(planner.DEFAULT_BLOCK_TILES, ge=planner.MIN_BLOCK_TILES, le=planner.MAX_BLOCK_TILES)
    operation_id: Optional[str] = None                    # or: the targets of this border/region operation
    states: Optional[list[str]] = Field(None, max_length=80)
    segment: Optional[Segment] = None


@router.post("/borders/places")
def border_places(body: BorderPlaces) -> dict[str, Any]:
    """The monitored places inside the border area of tiles that gets scanned (to give them to a user or group in one step)."""
    try:
        return store.places_along_borders(body.codes, body.india_n, body.foreign_n, body.block_tiles, body.operation_id, **_scope(body))
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.post("/borders/coverage")
def coverage(body: PlanRequest) -> dict[str, Any]:
    """The corridor as tile runs for drawing on the map (border / India side / other side per border), with the counts."""
    try:
        return store.coverage(body.codes, body.india_n, body.foreign_n, **_scope(body))
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.get("/borders/lines")
def border_lines(request: Request) -> Response:
    """The border lines (full resolution) with name and code, for the map."""
    import json

    info, _ = reference.read_active("border_atlas")
    etag = f'"lines-{info.sha256[:32]}"'
    headers = {"ETag": etag, "Cache-Control": "private, max-age=3600"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(content=json.dumps(store.border_lines()), media_type="application/geo+json", headers=headers)


# ------------------------------------------------------------------------------------------------ operations
class Point(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)
    radius_m: float = Field(3000, ge=100, le=100_000)


class RegionShape(BaseModel):
    """A region an administrator defines: a rectangle, a circle, or a pasted polygon."""
    shape: Literal["rectangle", "circle", "polygon"]
    west: Optional[float] = None
    south: Optional[float] = None
    east: Optional[float] = None
    north: Optional[float] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    radius_km: Optional[float] = None
    geojson: Optional[dict] = None


class RegionPlanRequest(BaseModel):
    region: RegionShape
    block_tiles: int = Field(planner.DEFAULT_BLOCK_TILES, ge=planner.MIN_BLOCK_TILES, le=planner.MAX_BLOCK_TILES)


class OperationCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    kind: Literal["border", "region", "predefined", "coordinates"]
    region: Optional[RegionShape] = None
    # border
    codes: Optional[list[str]] = None
    states: Optional[list[str]] = Field(None, max_length=80)
    segment: Optional[Segment] = None
    india_n: int = Field(planner.DEFAULT_SIDE_TILES, ge=0, le=500)
    foreign_n: int = Field(planner.DEFAULT_SIDE_TILES, ge=0, le=500)
    block_tiles: int = Field(planner.DEFAULT_BLOCK_TILES, ge=planner.MIN_BLOCK_TILES, le=planner.MAX_BLOCK_TILES)
    # predefined
    location_ids: Optional[list[int]] = None
    all_locations: bool = False
    # coordinates (search / typed)
    points: Optional[list[Point]] = None


class BorderParams(BaseModel):
    codes: Optional[list[str]] = None
    states: Optional[list[str]] = Field(None, max_length=80)
    segment: Optional[Segment] = None
    india_n: int = Field(planner.DEFAULT_SIDE_TILES, ge=0, le=500)
    foreign_n: int = Field(planner.DEFAULT_SIDE_TILES, ge=0, le=500)
    block_tiles: int = Field(planner.DEFAULT_BLOCK_TILES, ge=planner.MIN_BLOCK_TILES, le=planner.MAX_BLOCK_TILES)


class AutoRequest(BaseModel):
    enabled: Optional[bool] = None            # None = leave the switch as it is (only change how often it runs)
    password: str = Field("", max_length=1024)
    batch: Optional[int] = Field(None, ge=1, le=store.MAX_BATCH)
    frequency: Optional[str] = Field(None, pattern="^(daily|weekly|monthly)$")
    weekdays: Optional[list[int]] = None      # for a weekly operation: 0 = Monday ... 6 = Sunday
    monthday: Optional[int] = None            # for a monthly operation: 1-31 (clamped in shorter months), or -1 = the last day


class OperationUpdate(BaseModel):
    """Everything is optional: rename, change the corridor (border), replace/extend/trim the places (predefined, coordinates)."""
    name: Optional[str] = Field(None, min_length=2, max_length=120)
    border: Optional[BorderParams] = None
    region: Optional[RegionPlanRequest] = None
    location_ids: Optional[list[int]] = None              # predefined / coordinates: the complete new list
    add_points: Optional[list[Point]] = None              # coordinates: new places (each becomes a monitored location)
    remove_location_ids: Optional[list[int]] = None       # predefined / coordinates: take these out of the operation


class RunRequest(BaseModel):
    max_targets: int = Field(100, ge=1, le=store.MAX_BATCH)
    plan_only: bool = False
    logical_date: Optional[date] = None          # compare this day's pictures with the day before (default: today)
    before_date: Optional[date] = None           # or compare these two days (both needed)
    after_date: Optional[date] = None
    email_alerts: bool = True                    # False: the alerts of this run are in the app only (nothing is e-mailed)

    @field_validator("before_date", "after_date")
    @classmethod
    def _past_days(cls, value: Optional[date]) -> Optional[date]:
        if value and value > date.today():
            raise ValueError("A picture date cannot be in the future")
        return value

    @field_validator("logical_date")
    @classmethod
    def _not_future(cls, value: Optional[date]) -> Optional[date]:
        if value and value > date.today():
            raise ValueError("The scan date cannot be in the future")
        return value


@router.get("/operations")
def list_operations() -> dict[str, Any]:
    return {"items": store.list_operations()}


@router.post("/operations", status_code=201)
def create_operation(body: OperationCreate) -> dict[str, Any]:
    try:
        if body.kind == "border":
            return store.create_border(body.name, body.codes, body.india_n, body.foreign_n, body.block_tiles, _actor(), **_scope(body))
        if body.kind == "region":
            if body.region is None:
                raise store.OperationError("Define the region")
            return store.create_region(body.name, body.region.model_dump(exclude_none=True), body.block_tiles, _actor())
        if body.kind == "predefined":
            return store.create_predefined(body.name, body.location_ids, body.all_locations, _actor())
        return store.create_coordinates(body.name, [p.model_dump() for p in body.points or []], _actor())
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.get("/operations/{operation_id}")
def get_operation(operation_id: str) -> dict[str, Any]:
    try:
        return store.get(operation_id)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.put("/operations/{operation_id}")
def update_operation(operation_id: str, body: OperationUpdate) -> dict[str, Any]:
    try:
        return store.update(operation_id, name=body.name, location_ids=body.location_ids, add_points=[p.model_dump() for p in body.add_points] if body.add_points else None,
                            remove_location_ids=body.remove_location_ids, border={**body.border.model_dump(exclude={"segment"}), **_scope(body.border)} if body.border else None,
                            region={"shape": body.region.region.model_dump(exclude_none=True), "block_tiles": body.region.block_tiles} if body.region else None, actor=_actor())
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.get("/operations/{operation_id}/geometry")
def operation_geometry(operation_id: str) -> Response:
    """The operation's scan targets as squares, flagged scanned / not yet, for the map."""
    import json

    try:
        return Response(content=json.dumps(store.geometry(operation_id)), media_type="application/geo+json", headers={"Cache-Control": "no-store"})
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.get("/operations/{operation_id}/results")
def operation_results(operation_id: str) -> dict[str, Any]:
    """The change-detection result of every target of the operation (changed area, cloud, alert) with a link that opens the review."""
    try:
        return store.results(operation_id)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.get("/operations/{operation_id}/targets")
def operation_targets(operation_id: str, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    try:
        return store.targets(operation_id, max(1, min(limit, 500)), max(0, offset))
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.post("/operations/{operation_id}/run")
def run_operation(operation_id: str, body: RunRequest = RunRequest()) -> dict[str, Any]:
    """Queue the next batch (or, with ``plan_only``, just show what it would scan)."""
    try:
        return store.run(operation_id, max_targets=body.max_targets, plan_only=body.plan_only, logical_date=body.logical_date, actor=_actor(), before_date=body.before_date, after_date=body.after_date, email_alerts=body.email_alerts)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.post("/operations/{operation_id}/auto")
def operation_auto(operation_id: str, body: AutoRequest) -> dict[str, Any]:
    """Switch an operation to / from the automatic daily scan. Turning it ON asks the signed-in administrator for their password."""
    if body.enabled:
        verdict = scope.confirm_password(body.password)
        if verdict == "locked":
            raise HTTPException(status_code=429, detail="Too many wrong passwords. Try again later.")
        if verdict != "ok":
            raise HTTPException(status_code=403, detail="That password is not correct." if verdict == "bad" else "Password confirmation is not available.")
    try:
        return store.set_auto(operation_id, body.enabled, body.batch, _actor(), body.frequency, body.weekdays, body.monthday)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.delete("/scan/runs/{run_id}/results")
def purge_scan_run_results(run_id: str) -> dict[str, Any]:
    """Delete one scan run (for example a daily scan) and everything it produced (run records, results, alerts, catalog copies, picture files)."""
    try:
        return store.purge_scan_run(run_id, _actor())
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.delete("/operations/{operation_id}/results")
def purge_operation_results(operation_id: str) -> dict[str, Any]:
    """Delete everything the scans of this operation produced (run records, change results, alerts, picture files). The operation stays."""
    try:
        return store.purge_results(operation_id, _actor())
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc


@router.delete("/operations/{operation_id}", status_code=204)
def delete_operation(operation_id: str) -> Response:
    try:
        store.get(operation_id)
        store.delete(operation_id, _actor())
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    return Response(status_code=204)


# ------------------------------------------------------------------------------------------------ reference layers
@router.get("/reference/layers")
def reference_layers() -> dict[str, Any]:
    return {"layers": [{**reference.active_info(layer).public(), "history": reference.history(layer)} for layer in reference.LAYERS]}


def _geojson_response(request: Request, layer_id: str) -> Response:
    info, raw = reference.read_active(layer_id)
    etag = f'"{info.sha256[:32]}"'
    headers = {"ETag": etag, "Cache-Control": "private, max-age=3600"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(content=raw, media_type="application/geo+json", headers=headers)


@router.get("/reference/india-boundary")
def india_boundary(request: Request) -> Response:
    """The India boundary exactly as stored (full resolution). Every signed-in user's map draws it."""
    return _geojson_response(request, "india_boundary")


@router.get("/reference/border-atlas")
def border_atlas(request: Request) -> Response:
    return _geojson_response(request, "border_atlas")


@router.post("/reference/{layer_id}")
async def replace_layer(layer_id: str, file: UploadFile = File(...)) -> dict[str, Any]:
    """Replace a reference layer with an uploaded GeoJSON (validated first; the previous one is kept for undo)."""
    if layer_id not in reference.LAYERS:
        raise HTTPException(status_code=404, detail="Unknown layer")
    raw = bytearray()
    while chunk := await file.read(1024 * 1024):
        raw.extend(chunk)
        if len(raw) > reference.MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail=f"The file is larger than {reference.MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
    try:
        return reference.save_upload(layer_id, bytes(raw), file.filename or "upload.geojson", _actor()).public()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class RestoreRequest(BaseModel):
    version: Optional[int] = None          # None = the packaged original


@router.post("/reference/{layer_id}/restore")
def restore_layer(layer_id: str, body: RestoreRequest = RestoreRequest()) -> dict[str, Any]:
    if layer_id not in reference.LAYERS:
        raise HTTPException(status_code=404, detail="Unknown layer")
    try:
        return reference.restore(layer_id, body.version, _actor()).public()
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="That version no longer exists") from exc
