"""Routes for monitoring a drawn or uploaded polygon (included into the Fortress router, under ``/fortress``). All need ``geoint.locations.create``.

* ``POST /locations/polygon/check``   limits and facts of a shape while it is being drawn (nothing is saved, no password)
* ``POST /locations/areas/preview``   read GeoJSON / KML / Shapefile files and say what each shape is and whether it can be used (nothing is saved)
* ``POST /locations/polygon``         create one place from one drawn shape
* ``POST /locations/areas/commit``    create places from the shapes a person chose in the preview (the server cleans and checks every shape again)

A person adds places for themself: they see and scan them, administrators see them with the person's name (``created_by``), as for places added by form.
"""
from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from shapely.geometry import mapping, shape
from starlette.concurrency import run_in_threadpool

from geoint.sdk import scope as _scope
from geoint.sdk.core import aoi_shapes as _shapes
from fortress.modules.imagery.uploads.api.uploads import _confirm_password, _fail, _receive

logger = logging.getLogger("geoint.fortress.areas_api")
router = APIRouter()
MAX_COMMIT = 50


class ShapeCheck(BaseModel):
    geometry: dict[str, Any]


class PolygonCreate(BaseModel):
    location_name: str = Field(..., min_length=2, max_length=120)
    geometry: dict[str, Any]
    timezone: Optional[str] = None
    password: str = Field("", max_length=1024)
    confirm_overlap: bool = False       # the person saw that this overlaps places already monitored and still wants it


class AreaOverlapCheck(BaseModel):
    geometry: Optional[dict[str, Any]] = None
    center_lat: Optional[float] = Field(default=None, ge=-90, le=90)
    center_lon: Optional[float] = Field(default=None, ge=-180, le=180)
    radius_m: Optional[float] = Field(default=None, gt=0, le=100_000)


class AreasCommit(BaseModel):
    areas: list[PolygonCreate] = Field(..., min_length=1, max_length=MAX_COMMIT)
    password: str = Field("", max_length=1024)


def _geometry_of(value: dict[str, Any]) -> Any:
    """A shapely geometry from a GeoJSON geometry or Feature the client sent."""
    try:
        geometry = value.get("geometry") if value.get("type") == "Feature" else value
        return shape(geometry)
    except Exception as exc:  # noqa: BLE001
        raise _fail("bad_geometry", "The shape is not valid GeoJSON.", 400) from exc


def _checked(value: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
    try:
        return _shapes.validate_polygon(_geometry_of(value))
    except _shapes.ShapeError as exc:
        raise _fail(exc.code, exc.message) from exc


def _limits() -> dict[str, Any]:
    from fortress.api.routes import _max_places_per_person

    return {"max_area_km2": _shapes.max_area_km2(), "min_area_m2": _shapes.min_area_m2(), "max_tiles": _shapes.max_tiles(), "max_vertices": _shapes.MAX_VERTICES,
            "max_places_per_person": _max_places_per_person(), "max_shapes_per_upload": _shapes.MAX_FEATURES, "max_shapes_per_commit": MAX_COMMIT}


@router.post("/locations/polygon/check")
def polygon_check(body: ShapeCheck) -> dict[str, Any]:
    """Facts and limits for the shape being drawn: area, tiles to download, corners. 422 with a plain message when a limit is broken."""
    poly, info = _checked(body.geometry)
    return {"ok": True, "facts": info, "geometry": mapping(poly), "limits": _limits()}


@router.post("/locations/overlap/check")
def overlap_check(body: AreaOverlapCheck) -> dict[str, Any]:
    """How much of a drawn shape (or a circle) is already monitored, and by which places. Nothing is saved; use it while the person draws."""
    from fortress.modules.imagery.places.domain import overlap
    from geoint.sdk.core.ops_schema import with_ops_read

    if body.geometry is not None:
        poly, _info = _checked(body.geometry)
        return with_ops_read(lambda conn: overlap.analyse(conn, polygon=poly))
    if body.center_lat is None or body.center_lon is None or not body.radius_m:
        raise _fail("bad_area", "Give a shape, or a centre and a radius.", 400)
    return with_ops_read(lambda conn: overlap.analyse(conn, lat=body.center_lat, lon=body.center_lon, radius_m=body.radius_m))


@router.post("/locations/areas/preview")
async def areas_preview(files: list[UploadFile] = File(...), crs: Optional[str] = Form(None)) -> dict[str, Any]:
    """Every shape found in the files, cleaned and checked, ready to be chosen. Nothing is saved."""
    with tempfile.TemporaryDirectory(prefix="areas-up-") as tmp:
        saved = await _receive(files, Path(tmp))
        try:
            found = await run_in_threadpool(_shapes.read_area_files, saved, crs)
        except _shapes.ShapeError as exc:
            raise _fail(exc.code, exc.message) from exc
    out: list[dict[str, Any]] = []
    for index, item in enumerate(found):
        entry: dict[str, Any] = {"index": index, "name": item["name"], "source": item["source"], "geometry": None, "facts": None, "error": item["error"]}
        if item["error"] is None:
            try:
                poly, info = _shapes.validate_polygon(item["geometry"])
                entry.update(geometry=mapping(poly), facts=info)
            except _shapes.ShapeError as exc:
                entry["error"] = {"code": exc.code, "message": exc.message}
        out.append(entry)
    return {"shapes": out, "usable": sum(1 for e in out if e["error"] is None), "limits": _limits()}


def _create(known: dict[int, str], name: str, geometry: dict[str, Any], tz: Optional[str], how: str, confirm_overlap: bool = False) -> dict[str, Any]:
    from fortress.api.routes import _add_location, get_location

    poly, info = _checked(geometry)
    location_id = _add_location(known, name, info["center_lat"], info["center_lon"], info["radius_m"], tz, how, polygon=poly, confirm_overlap=confirm_overlap)
    _scope.locations_created([location_id])
    return {**get_location(location_id), "facts": info}


@router.post("/locations/polygon", status_code=201)
async def polygon_create(body: PolygonCreate) -> dict[str, Any]:
    """Create one monitored place from one drawn shape."""
    from fortress.api.routes import _known_locations

    _confirm_password(body.password)
    return await run_in_threadpool(_create, _known_locations(), body.location_name, body.geometry, body.timezone, "polygon", body.confirm_overlap)


@router.post("/locations/areas/commit", status_code=201)
async def areas_commit(body: AreasCommit) -> dict[str, Any]:
    """Create places from chosen shapes. Each is checked again; one that fails is reported and the others still go in."""
    from fortress.api.routes import _known_locations

    _confirm_password(body.password)
    known = _known_locations()
    created: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for area in body.areas:
        try:
            created.append(await run_in_threadpool(_create, known, area.location_name, area.geometry, area.timezone, "upload", area.confirm_overlap))
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"code": f"http_{exc.status_code}", "message": str(exc.detail)}
            failed.append({"name": area.location_name, **detail})
            if detail.get("code") == "place_limit":
                break                                              # no point trying the rest: the person is at their limit
    return {"created": created, "failed": failed}
