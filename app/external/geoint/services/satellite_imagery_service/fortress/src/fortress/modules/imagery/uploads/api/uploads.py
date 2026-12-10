"""Routes for pictures people upload and for comparisons without a position (included into the Fortress router, so they sit under ``/fortress``).

* ``POST /imagery/inspect``            what position each picture carries; stores nothing
* ``POST /imagery/upload``             a located picture becomes the imagery of one of the person's places on a date
* ``POST /imagery/upload-new-place``   the same, creating the place from the picture
* ``GET  /imagery/uploads``            the uploads the person can see;  ``DELETE /imagery/uploads/{id}`` removes one
* ``POST /analysis/unlocated``         compare two pictures (with or without a position), temporary
* ``POST /analysis/area/check``        which days have a satellite picture of an area (metadata only)
* ``POST /analysis/area``              compare a drawn / uploaded area between two days, temporary
* ``GET  /analysis/{id}/review``       the comparison as a review manifest (before/after viewer + corrections), when its pictures have a position
* ``GET  /analysis`` / ``/analysis/{id}`` / ``/analysis/{id}/files/{kind}``  and ``DELETE /analysis/{id}``

The permission and the place visibility are decided exactly as for scans: ``geoint.scan.run`` to use them, ``geoint.locations.create`` to create a place from a picture,
a limited person only ever reaches their own places and uploads, and confirms their password for anything that stores or runs.
"""
from __future__ import annotations

import logging
import re
import tempfile
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from geoint.sdk import scope as _scope
from fortress.modules.medium_resolution.scans import place_trigger as _analysis
from fortress.modules.medium_resolution.scans import place_area as _area
from fortress.modules.imagery.uploads.application import imagery_upload as _iu
from geoint.sdk.core import roots
from geoint.sdk.core.ops_schema import with_ops_read, with_ops_write

logger = logging.getLogger("geoint.fortress.uploads_api")
router = APIRouter()

MAX_FILES = 8
_STATUS = {"too_large": 413, "quota": 413, "date_taken": 409, "in_use": 409, "not_found": 404, "busy": 429, "no_provider": 503, "not_ready": 409, "not_located": 409, "planet_auth": 502, "planet_bad_request": 502,
           "planet_quota": 429, "planet_rate_limited": 429, "planet_unavailable": 503}


def _http(exc: _iu.UploadError) -> HTTPException:
    return HTTPException(status_code=_STATUS.get(exc.code, 422), detail={"code": exc.code, "message": exc.message})


def _fail(code: str, message: str, status: int = 422) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _confirm_password(password: str) -> None:
    """A limited (non-administrator) person confirms their password before anything is stored or run, as for adding a place or starting a scan."""
    if _scope.visible_locations() is None:
        return
    verdict = _scope.confirm_password(password)
    if verdict == "locked":
        raise HTTPException(status_code=429, detail="Too many wrong passwords. Try again later.")
    if verdict != "ok":
        raise HTTPException(status_code=403, detail="That password is not correct." if verdict == "bad" else "Password confirmation is not available.")


async def _receive(files: list[UploadFile], folder: Path) -> list[tuple[str, Path]]:
    """Save the uploaded files into ``folder`` (size-capped while streaming); returns (original name, saved path)."""
    if not files or len(files) > MAX_FILES:
        raise _fail("bad_files", f"Send between 1 and {MAX_FILES} files.", 400)
    limit = _iu.max_file_bytes()
    saved: list[tuple[str, Path]] = []
    for index, upload in enumerate(files):
        name = Path(upload.filename or "").name
        if not name or name.startswith("."):
            raise _fail("bad_name", "A file has no usable name.", 400)
        target = folder / f"{index}_{name}"
        size = 0
        with target.open("wb") as out:
            while chunk := await upload.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise _fail("too_large", f"{name} is larger than {limit // (1024 * 1024)} MB.", 413)
                out.write(chunk)
        saved.append((name, target))
    return saved


def _audit(action: str, entity: str, entity_id: str | None, details: dict[str, Any]) -> None:
    from fortress.api.routes import _audit as audit

    with_ops_write(lambda conn: audit(conn, action, entity, entity_id, details))


def _location_for_upload(location_id: int) -> dict[str, Any]:
    """The place a picture is stored for: one the person may reach, active, and a real place (never a border block)."""
    from fortress.api.routes import _validate_scoped_scan_targets
    from fortress.modules.medium_resolution.daily_scan.application.pipeline import _location_context

    if roots.is_border_location(location_id):
        raise _fail("border_block", "Pictures cannot be uploaded to a border block.", 400)
    _validate_scoped_scan_targets([location_id])
    _scope.require_location_visible(location_id)
    context = with_ops_read(lambda conn: _location_context(conn, location_id))
    if not context:
        raise HTTPException(status_code=404, detail="Location not found")
    return context


def _single_picture(saved: list[tuple[str, Path]], crs: Optional[str], gcps: Optional[str] = None) -> tuple[dict[str, Any], _iu.Georef]:
    """The one picture of an upload, with its position. A picture that has none can be given one from matched points (``gcps``, the Georeferencer): it is then
    turned into a GeoTIFF beside the upload and treated like any other located picture. A picture that already has a position keeps it; ``gcps`` is ignored."""
    pictures = _iu.pair_files(saved)
    if len(pictures) != 1:
        raise _fail("one_picture", "Upload one picture at a time (with its world file, if it has one).", 400)
    picture = pictures[0]
    georef = _iu.inspect_image(picture["path"], picture["name"], picture["world"], picture["prj"], crs)
    if georef.needs_crs:
        raise _fail("needs_crs", georef.message)
    if not georef.located and gcps:
        original_path, original_name = picture["path"], picture["name"]
        stem = Path(original_name).stem
        tif = original_path.with_name(f"georef_{stem}.tif")
        _iu.georeference_with_points(original_path, gcps, tif)
        picture = {"name": f"{stem}.tif", "path": tif, "world": None, "prj": None}
        georef = _iu.inspect_image(tif, picture["name"])
        georef.date_guess = georef.date_guess or _iu.guess_date(original_path, original_name)        # a photo's own date tag survives the conversion
    if not georef.located:
        raise _fail("not_located", "This picture has no position, so it cannot become imagery of a place. Georeference it first, or run it without a position.")
    return picture, georef


def _date_for(value: Optional[str], georef: _iu.Georef) -> Any:
    chosen = (value or "").strip() or georef.date_guess or ""
    if not chosen:
        raise _fail("date_required", "Give the date the picture was taken (YYYY-MM-DD); the file does not say.")
    return _iu.validate_date(chosen)


@router.post("/imagery/inspect")
async def imagery_inspect(files: list[UploadFile] = File(...), crs: Optional[str] = Form(None)) -> dict[str, Any]:
    """Say what position each picture carries. Stores nothing, so it is safe to call as soon as files are chosen."""
    with tempfile.TemporaryDirectory(prefix="inspect-") as tmp:
        saved = await _receive(files, Path(tmp))
        try:
            pictures = _iu.pair_files(saved)
        except _iu.UploadError as exc:
            raise _http(exc) from exc
        if not pictures:
            raise _fail("no_picture", "Add at least one picture (GeoTIFF, PNG or JPG).", 400)
        report: list[dict[str, Any]] = []
        for picture in pictures:
            try:
                georef = await run_in_threadpool(_iu.inspect_image, picture["path"], picture["name"], picture["world"], picture["prj"], crs)
                report.append({**georef.public(), "has_world_file": picture["world"] is not None, "has_prj": picture["prj"] is not None, "error": None})
            except _iu.UploadError as exc:
                report.append({"name": picture["name"], "located": False, "needs_crs": False, "error": {"code": exc.code, "message": exc.message}})
    located = [bool(p["located"]) for p in report]
    needs_crs = any(p.get("needs_crs") for p in report)
    return {
        "pictures": report,
        "all_located": all(located),
        "any_located": any(located),
        "needs_crs": needs_crs,
        # what the screen should offer next
        "next": "upload" if all(located) else ("choose_crs" if needs_crs else "georeference_or_run_without_position"),
    }


@router.post("/imagery/georeference/check")
async def imagery_georeference_check(files: list[UploadFile] = File(...), gcps: str = Form(...)) -> dict[str, Any]:
    """How well the matched points fit a picture that has no position: the error of each point, the ground size of a pixel, the area it would cover. Stores nothing.

    ``gcps`` is the JSON list ``[{"px", "py", "lon", "lat"}, ...]`` (picture pixel, map position). Fewer than 3 points, points on one line, points outside the picture or the world, and
    points that disagree too much are refused with a plain message."""
    with tempfile.TemporaryDirectory(prefix="georef-") as tmp:
        saved = await _receive(files, Path(tmp))
        try:
            pictures = _iu.pair_files(saved)
            if len(pictures) != 1:
                raise _iu.UploadError("one_picture", "Check one picture at a time.")
            report = await run_in_threadpool(_iu.georeference_with_points, pictures[0]["path"], gcps, Path(tmp) / "check.tif")
        except _iu.UploadError as exc:
            raise _http(exc) from exc
    return {"ok": True, **report, "max_rmse_px": _iu.max_rmse_px()}


@router.post("/imagery/upload", status_code=201)
async def imagery_upload(files: list[UploadFile] = File(...), location_id: int = Form(...), acquisition_date: Optional[str] = Form(None),
                         crs: Optional[str] = Form(None), gcps: Optional[str] = Form(None), password: str = Form("")) -> dict[str, Any]:
    """Store a located picture as the imagery of one of the person's places on a date. Scans then use it without asking Planet for that date."""
    _confirm_password(password)
    location = _location_for_upload(location_id)
    with tempfile.TemporaryDirectory(prefix="upload-") as tmp:
        saved = await _receive(files, Path(tmp))
        try:
            picture, georef = await run_in_threadpool(_single_picture, saved, crs, gcps)
            day = _date_for(acquisition_date, georef)
            record = await run_in_threadpool(_iu.store_upload, location=location, acquisition=day, picture=picture, georef=georef,
                                             owner=_scope.current_actor("api"), crs_hint=crs)
        except _iu.UploadError as exc:
            raise _http(exc) from exc
        except OSError as exc:
            logger.exception("Upload could not be stored")
            raise _fail("nas_unavailable", "The picture folder is not available right now; nothing was saved. Try again shortly.", 503) from exc
    _audit("imagery.upload", "upload", record["upload_id"], {"location_id": location_id, "date": record["acquisition_date"], "zoom": record["zoom"], "source": georef.source})
    return record


@router.post("/imagery/upload-new-place", status_code=201)
async def imagery_upload_new_place(files: list[UploadFile] = File(...), new_place_name: str = Form(...), new_place_radius_m: Optional[float] = Form(None),
                                   acquisition_date: Optional[str] = Form(None), crs: Optional[str] = Form(None), timezone: Optional[str] = Form(None),
                                   gcps: Optional[str] = Form(None), password: str = Form("")) -> dict[str, Any]:
    """Create a place from a located picture (centre = the picture's centre, radius fitted inside it unless given) and store the picture for it."""
    from fortress.api.routes import _add_location, _known_locations, _remove_location
    from fortress.modules.medium_resolution.daily_scan.application.pipeline import _location_context

    _confirm_password(password)
    with tempfile.TemporaryDirectory(prefix="upload-") as tmp:
        saved = await _receive(files, Path(tmp))
        try:
            picture, georef = await run_in_threadpool(_single_picture, saved, crs, gcps)
            day = _date_for(acquisition_date, georef)
        except _iu.UploadError as exc:
            raise _http(exc) from exc
        west, south, east, north = georef.bounds  # type: ignore[misc]
        lat, lon = (south + north) / 2.0, (west + east) / 2.0
        import math

        extent_m = min((east - west) * 111_320.0 * max(0.05, math.cos(math.radians(lat))), (north - south) * 111_320.0)
        radius = float(new_place_radius_m) if new_place_radius_m else min(3000.0, max(100.0, round(extent_m * 0.45 / 10.0) * 10.0))
        if not 100.0 <= radius <= 100_000.0:
            raise _fail("bad_radius", "The radius must be between 100 and 100,000 metres.", 400)
        location_id = await run_in_threadpool(_add_location, _known_locations(), new_place_name, lat, lon, radius, timezone, "upload")
        _scope.locations_created([location_id])
        try:
            context = with_ops_read(lambda conn: _location_context(conn, location_id))
            record = await run_in_threadpool(_iu.store_upload, location=context, acquisition=day, picture=picture, georef=georef,
                                             owner=_scope.current_actor("api"), crs_hint=crs)
        except BaseException as exc:                                   # nothing was stored: take the new place away again, then say why
            try:
                _remove_location(location_id)
            except Exception:  # noqa: BLE001
                logger.exception("Could not remove place %s after a failed upload", location_id)
            if isinstance(exc, _iu.UploadError):
                raise _http(exc) from exc
            if isinstance(exc, OSError):
                raise _fail("nas_unavailable", "The picture folder is not available right now; nothing was saved. Try again shortly.", 503) from exc
            raise
    _audit("imagery.upload", "upload", record["upload_id"], {"location_id": location_id, "date": record["acquisition_date"], "new_place": new_place_name})
    return {**record, "location_name": new_place_name, "radius_m": radius, "center_lat": lat, "center_lon": lon}


def _upload_rows(location_id: Optional[int]) -> list[dict[str, Any]]:
    where, params = ("WHERE u.location_id = ?", [location_id]) if location_id is not None else ("", [])
    rows = with_ops_read(lambda conn: conn.execute(
        f"""SELECT u.upload_id, u.owner, u.location_id, COALESCE(l.location_name, ''), u.imagery_run_id, u.mosaic_id, CAST(u.acquisition_date AS VARCHAR), u.filename,
                   u.size_bytes, u.georef_source, u.crs, u.gsd_m, u.zoom_level, u.west, u.south, u.east, u.north, CAST(u.created_at AS VARCHAR)
              FROM monitoring_uploads u LEFT JOIN monitoring_locations l ON l.location_id = u.location_id {where} ORDER BY u.created_at DESC""", params).fetchall())
    keys = ["upload_id", "owner", "location_id", "location_name", "imagery_run_id", "mosaic_id", "acquisition_date", "filename", "size_bytes", "georef_source", "crs",
            "gsd_m", "zoom_level", "west", "south", "east", "north", "created_at"]
    allowed = _scope.visible_locations()
    actor = _scope.current_actor("api")
    out = []
    for row in rows:
        item = dict(zip(keys, row))
        if allowed is not None and (int(item["location_id"]) not in allowed or item["owner"] != actor):
            continue                                                   # a limited person sees only their own uploads, on places they can reach
        out.append(item)
    return out


@router.get("/imagery/uploads")
def imagery_uploads(location_id: Optional[int] = Query(None)) -> dict[str, Any]:
    items = _upload_rows(location_id)
    used = sum(int(i["size_bytes"] or 0) for i in items)
    return {"uploads": items, "used_bytes": used, "quota_bytes": _iu.quota_bytes()}


@router.delete("/imagery/uploads/{upload_id}")
def imagery_upload_delete(upload_id: str) -> dict[str, Any]:
    def check(owner: Any, location_id: int) -> None:
        allowed = _scope.visible_locations()
        if allowed is not None and (location_id not in allowed or owner != _scope.current_actor("api")):
            raise _iu.UploadError("not_found", "Upload not found.")

    try:
        result = _iu.delete_upload(upload_id, owner_check=check)
    except _iu.UploadError as exc:
        raise _http(exc) from exc
    _audit("imagery.upload.delete", "upload", upload_id, {})
    return result


# ----------------------------------------------------------------------------------------------------------------------------------
# comparisons without a position
# ----------------------------------------------------------------------------------------------------------------------------------
def _visible_analysis(analysis_id: str) -> dict[str, Any]:
    record = _analysis.get(analysis_id)
    if not record:
        raise HTTPException(status_code=404, detail="Comparison not found")
    if _scope.visible_locations() is not None and record["owner"] != _scope.current_actor("api"):
        raise HTTPException(status_code=404, detail="Comparison not found")
    return record


async def _receive_optional(upload: Optional[UploadFile], folder: Path) -> Optional[Path]:
    """One optional side file (a world file or .prj); an empty browser field counts as none."""
    if upload is None or not (upload.filename or "").strip():
        return None
    folder.mkdir(parents=True, exist_ok=True)
    [(_, path)] = await _receive([upload], folder)
    return path


@router.post("/analysis/unlocated", status_code=202)
async def analysis_unlocated(before: UploadFile = File(...), after: UploadFile = File(...), label: str = Form("Comparison"),
                             model: Optional[str] = Form(None), threshold: Optional[float] = Form(None), password: str = Form(""),
                             before_world: Optional[UploadFile] = File(None), after_world: Optional[UploadFile] = File(None),
                             before_prj: Optional[UploadFile] = File(None), after_prj: Optional[UploadFile] = File(None), crs: Optional[str] = Form(None),
                             before_date: Optional[str] = Form(None), after_date: Optional[str] = Form(None)) -> dict[str, Any]:
    """Compare two pictures with the same engine as every scan. Returns at once; poll ``GET /analysis/{id}``.

    A picture with a position (a GeoTIFF, or a PNG/JPG sent with its world file ``*_world`` and optional ``*_prj``) is compared on the map grid and the result is
    georeferenced; without a position the result is on the picture only. Both pictures must have a position, or neither."""
    _confirm_password(password)
    if threshold is not None and not 0.0 < threshold < 1.0:
        raise _fail("bad_threshold", "The threshold must be between 0 and 1.", 400)
    for value in (before_date, after_date):
        if value and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
            raise _fail("bad_date", "Dates are written YYYY-MM-DD.", 400)
    with tempfile.TemporaryDirectory(prefix="compare-") as tmp:
        base = Path(tmp)
        (base / "b").mkdir()
        (base / "a").mkdir()
        [(b_name, b_path)] = await _receive([before], base / "b")
        [(a_name, a_path)] = await _receive([after], base / "a")
        b_world, a_world = await _receive_optional(before_world, base / "bw"), await _receive_optional(after_world, base / "aw")
        b_prj, a_prj = await _receive_optional(before_prj, base / "bp"), await _receive_optional(after_prj, base / "ap")
        try:
            record = await run_in_threadpool(_analysis.start_unlocated, owner=_scope.current_actor("api"), label=label, before=(b_name, b_path), after=(a_name, a_path),
                                             model=model, threshold=threshold, before_world=b_world, after_world=a_world, before_prj=b_prj, after_prj=a_prj,
                                             crs=(crs or "").strip() or None, before_date=(before_date or "").strip() or None, after_date=(after_date or "").strip() or None)
        except _iu.UploadError as exc:
            raise _http(exc) from exc
    _audit("analysis.unlocated", "analysis", record["analysis_id"], {"label": label, "located": bool(record["stats"].get("located"))})
    return record


class AreaDates(BaseModel):
    geometry: dict
    before_date: str = Field(..., min_length=10, max_length=10)
    after_date: str = Field(..., min_length=10, max_length=10)


class AreaStart(AreaDates):
    before_day: Optional[str] = Field(None, min_length=10, max_length=10)     # the day whose picture is used when the person chose a nearby day instead
    after_day: Optional[str] = Field(None, min_length=10, max_length=10)
    label: str = Field("Area comparison", max_length=120)
    source: Optional[Literal["drawn", "file"]] = None          # how the area was made (shown in the Processing history)
    model: Optional[str] = None
    threshold: Optional[float] = None
    password: str = Field("", max_length=1024)


@router.post("/analysis/area/check")
async def analysis_area_check(body: AreaDates) -> dict[str, Any]:
    """Which days have a satellite picture of the area, and the nearest days when the requested day has none. A metadata search: nothing is downloaded or saved."""
    try:
        return await run_in_threadpool(_area.check, body.geometry, body.before_date, body.after_date)
    except _iu.UploadError as exc:
        raise _http(exc) from exc


@router.post("/analysis/area", status_code=202)
async def analysis_area(body: AreaStart) -> dict[str, Any]:
    """Compare a drawn / uploaded area between two days, TEMPORARILY: no place, scan or database row is created. Returns at once; poll ``GET /analysis/{id}``."""
    _confirm_password(body.password)
    if body.threshold is not None and not 0.0 < body.threshold < 1.0:
        raise _fail("bad_threshold", "The threshold must be between 0 and 1.", 400)
    try:
        record = await run_in_threadpool(_area.start, owner=_scope.current_actor("api"), label=body.label, geometry=body.geometry, before_day=body.before_day or body.before_date,
                                         after_day=body.after_day or body.after_date, requested_before=body.before_date, requested_after=body.after_date, model=body.model,
                                         threshold=body.threshold, source=body.source)
    except _iu.UploadError as exc:
        raise _http(exc) from exc
    _audit("analysis.area", "analysis", record["analysis_id"], {"label": body.label, "before": body.before_day or body.before_date, "after": body.after_day or body.after_date})
    return record


@router.get("/analysis")
def analysis_list(all: bool = Query(False)) -> dict[str, Any]:
    everyone = bool(all) and _scope.visible_locations() is None          # only an unrestricted person (administrator) may ask for everyone's
    return {"analyses": _analysis.list_for(_scope.current_actor("api"), everyone=everyone), "keep_days": _analysis.ttl_days()}


@router.get("/analysis/{analysis_id}")
def analysis_get(analysis_id: str) -> dict[str, Any]:
    return _visible_analysis(analysis_id)


@router.get("/analysis/{analysis_id}/review")
def analysis_review(analysis_id: str) -> dict[str, Any]:
    """The comparison as a review manifest: the before/after viewer and the correction (feedback) flow open it like a scan result. Needs pictures with a position."""
    from fortress.modules.medium_resolution.change_detection.review import analysis_review as _review

    record = _visible_analysis(analysis_id)
    try:
        return _review.manifest(record, lambda kind: _analysis.file_for(analysis_id, kind))
    except _iu.UploadError as exc:
        raise _http(exc) from exc


@router.get("/analysis/{analysis_id}/files/{kind}")
def analysis_file(analysis_id: str, kind: str, max: Optional[int] = Query(None, ge=64, le=4096, description="Longer side in pixels: send a smaller cached copy of a picture")) -> FileResponse:
    _visible_analysis(analysis_id)
    path = _analysis.file_for(analysis_id, kind)
    if path is None:
        raise HTTPException(status_code=404, detail="File not found")
    if max is not None and Path(path).suffix.lower() in (".png", ".jpg", ".jpeg"):
        from geoint.sdk.core import mosaic_preview

        path = mosaic_preview.preview(Path(path), max)          # the same shrink for every picture of one size, so before / after / overlays stay in step
    return FileResponse(path)


def _analysis_picture_source(analysis_id: str, side: str):
    """The tile source of a comparison's before / after picture (it has a world file when the comparison is located), or ``None``."""
    from geoint.sdk.core import mosaic_tiles

    if side not in ("before", "after"):
        raise HTTPException(status_code=404, detail="File not found")
    picture, world = _analysis.file_for(analysis_id, side), _analysis.file_for(analysis_id, f"{side}_pgw")
    if picture is None or world is None:
        return None
    return mosaic_tiles.picture_source(Path(picture), Path(world))


@router.get("/analysis/{analysis_id}/tiles/{side}/info")
async def analysis_tile_info(analysis_id: str, side: str) -> dict[str, Any]:
    """How a comparison's picture can be shown as map tiles (see ``/mosaics/tiles/{id}/info``): the picture is resampled into tiles once, so a large picture needs no
    size limit and nothing is decoded in the browser. ``source`` is ``none`` when the picture has no position."""
    from geoint.sdk.core import mosaic_tiles

    _visible_analysis(analysis_id)
    source = _analysis_picture_source(analysis_id, side)
    if source is None:
        return {"source": "none"}
    result = await run_in_threadpool(mosaic_tiles.info_for, source)
    if result.get("source") != "none":
        result = {**result, "url": f"/fortress/analysis/{analysis_id}/tiles/{side}/{{z}}/{{x}}/{{y}}?v={result['key']}"}
    return result


@router.get("/analysis/{analysis_id}/tiles/{side}/{z}/{x}/{y}")
async def analysis_tile(analysis_id: str, side: str, z: int, x: int, y: int):
    """One 256 px tile of a comparison's picture. An empty cell is a transparent tile, never an error."""
    from fastapi.responses import Response
    from geoint.sdk.core import mosaic_tiles

    _visible_analysis(analysis_id)
    headers = {"Cache-Control": "public, max-age=31536000, immutable"}
    source = _analysis_picture_source(analysis_id, side)
    if source is None:
        return Response(mosaic_tiles.TRANSPARENT, media_type="image/png", headers={"Cache-Control": "no-store"})
    try:
        path, data, _key = await run_in_threadpool(mosaic_tiles.tile_for, source, z, x, y)
    except Exception:  # noqa: BLE001 - a tile that cannot be made is shown empty, and the cause is logged
        logger.exception("Could not serve tile %s/%s/%s of comparison %s", z, x, y, analysis_id)
        return Response(mosaic_tiles.TRANSPARENT, media_type="image/png", headers={"Cache-Control": "no-store"})
    if path is not None:
        return FileResponse(path, media_type="image/png", headers=headers)
    return Response(data or mosaic_tiles.TRANSPARENT, media_type="image/png", headers=headers)


@router.delete("/analysis/{analysis_id}")
def analysis_delete(analysis_id: str) -> dict[str, Any]:
    _visible_analysis(analysis_id)
    _analysis.delete(analysis_id)
    _audit("analysis.delete", "analysis", analysis_id, {})
    return {"analysis_id": analysis_id, "deleted": True}
