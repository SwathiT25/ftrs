"""Person-facing routes of aircraft counting, under /fortress/flight.

Viewing follows the person's places (someone limited to their places sees only those). Switching places on and off, settings and "count now" are administrator actions (a count uses the
GPU). Reviewing a box (confirm / reject) is the same permission as reviewing a change. Counting an uploaded picture is temporary: nothing is stored.
"""
from __future__ import annotations

import os
from typing import Any, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from geoint.sdk import scope
from geoint.sdk.core import flight_detection as engine

from fortress.modules.medium_resolution.flight_detection.place_monitoring import service
from fortress.modules.medium_resolution.flight_detection.rules import thresholds as rules
from fortress.modules.medium_resolution.flight_detection.results import store

router = APIRouter(prefix="/fortress/flight", tags=["fortress-flight"])
MAX_UPLOAD = int(float(os.environ.get("FORTRESS_FLIGHT_MAX_UPLOAD_MB", "60")) * 1024 * 1024)
MAX_BULK = 2000


def _visible(location_id: int) -> None:
    scope.require_location_visible(location_id, what="Place not found")


def _actor() -> Optional[str]:
    return scope.current_actor("api")


class PlaceSwitch(BaseModel):
    enabled: bool


class BulkSwitch(BaseModel):
    location_ids: list[int] = Field(..., min_length=1, max_length=MAX_BULK)
    enabled: bool


class CountNow(BaseModel):
    date: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    force: bool = False


class Review(BaseModel):
    review: str = Field(..., pattern="^(confirmed|rejected|)$")


@router.get("/status")
async def status() -> dict[str, Any]:
    """The model as the inference service reports it, the settings, and how many places are switched on."""
    model = await run_in_threadpool(service.model_status)
    places = await run_in_threadpool(store.places_overview, None)
    return {"model": model, "settings": store.get_settings(), "places_enabled": sum(1 for p in places if p["enabled"]), "places_total": len(places)}


@router.get("/settings")
def get_settings() -> dict[str, Any]:
    return {"settings": store.get_settings(), "defaults": rules.DEFAULTS}


@router.put("/settings")
def put_settings(body: dict[str, Any]) -> dict[str, Any]:
    try:
        return {"settings": store.set_settings(body)}
    except rules.BadSetting as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/places")
def places(search: str = Query("", max_length=100)) -> dict[str, Any]:
    rows = store.places_overview(scope.visible_locations())
    needle = search.strip().lower()
    if needle:
        rows = [r for r in rows if needle in r["location_name"].lower()]
    return {"places": rows}


@router.put("/places/{location_id}")
def switch_place(location_id: int, body: PlaceSwitch) -> dict[str, Any]:
    _visible(location_id)
    store.set_places([location_id], body.enabled, _actor())
    return {"location_id": location_id, "enabled": body.enabled}


@router.post("/places/bulk")
def switch_places(body: BulkSwitch) -> dict[str, Any]:
    allowed = scope.visible_locations()
    ids = sorted({i for i in body.location_ids if allowed is None or i in allowed})
    return {"changed": store.set_places(ids, body.enabled, _actor()), "skipped": len(set(body.location_ids)) - len(ids)}


@router.get("/places/{location_id}/runs")
def place_runs(location_id: int, limit: int = Query(60, ge=1, le=500)) -> dict[str, Any]:
    _visible(location_id)
    return {"runs": store.runs_of(location_id, limit)}


@router.post("/places/{location_id}/detect", status_code=202)
async def count_now(location_id: int, body: CountNow) -> dict[str, Any]:
    """Count the latest picture of a place now (or the picture of one date). The result appears in the place's runs; this answers at once."""
    _visible(location_id)
    try:
        return await run_in_threadpool(service.start_manual, location_id, body.date, _actor(), body.force)
    except service.NoPicture as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _run_visible(run_id: str) -> dict[str, Any]:
    run = store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Count not found")
    _visible(int(run["location_id"]))
    return run


@router.get("/runs/{run_id}")
def run_detail(run_id: str) -> dict[str, Any]:
    run = _run_visible(run_id)
    return {"run": run, "detections": store.detections_of(run_id)}


@router.get("/runs/{run_id}/detections.geojson")
def run_geojson(run_id: str) -> JSONResponse:
    _run_visible(run_id)
    feats = [{"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [d["polygon"]]}, "properties": {k: d[k] for k in ("detection_id", "label", "confidence", "in_cloud", "review")}}
             for d in store.detections_of(run_id) if d["polygon"] and d["review"] != "rejected"]
    return JSONResponse({"type": "FeatureCollection", "features": feats})


@router.post("/detections/{detection_id}/review")
def review_detection(detection_id: str, body: Review) -> dict[str, Any]:
    lid = store.detection_location(detection_id)
    if lid is None:
        raise HTTPException(status_code=404, detail="Detection not found")
    _visible(lid)
    store.review(detection_id, body.review, _actor())
    return {"detection_id": detection_id, "review": body.review}


@router.post("/analyse")
async def analyse(file: UploadFile = File(...), pgw: Optional[UploadFile] = File(None), min_confidence: Optional[float] = Form(None, ge=0.0, le=1.0)) -> dict[str, Any]:
    """Count aircraft in a picture you upload (PNG, JPEG or GeoTIFF; a world file is optional). Temporary: nothing is saved."""
    raw = await file.read(MAX_UPLOAD + 1)
    if not raw:
        raise HTTPException(status_code=422, detail="The file is empty.")
    if len(raw) > MAX_UPLOAD:
        raise HTTPException(status_code=413, detail=f"The picture is larger than {MAX_UPLOAD // (1024 * 1024)} MB.")
    pgw_text = (await pgw.read(65536)).decode("utf-8", "ignore") if pgw is not None and pgw.filename else None
    try:
        return await run_in_threadpool(service.analyse_upload, raw, file.filename or "picture", pgw_text, min_confidence)
    except engine.DetectorNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
