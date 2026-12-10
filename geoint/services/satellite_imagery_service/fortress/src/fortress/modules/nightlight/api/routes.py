"""Person-facing routes of the night-light panel, under /fortress/nightlight.

Anyone who may see night lights reads the catalog, the picture, the regions and any drawn shape. Night light has its own regions (nothing is shared with the satellite-imagery places).
Watching a region, deleting one, settings and re-processing are administrator actions. Nothing here downloads anything: the ingestion container does, and delivers.
"""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Body, File, HTTPException, Query, UploadFile
from fastapi import Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from geoint.sdk.core import nightlight_db as nl_db
from geoint.sdk import scope
from geoint.sdk.core import nightlight as engine
from shapely.geometry import mapping

from fortress.modules.nightlight.application import daily_export as series_export, dashboard, region_sheet, service
from fortress.modules.nightlight.domain import rules
from fortress.modules.nightlight.infrastructure import region_access, regions, store

router = APIRouter(prefix="/fortress/nightlight", tags=["fortress-nightlight"])
MAX_BULK = 2000
DAY = r"^\d{4}-\d{2}-\d{2}$"


def _day(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        # Also accept DD-MM-YYYY if a client formats dates in day-first order
        parts = text.split("-")
        if len(parts) == 3 and len(parts[0]) == 2 and len(parts[2]) == 4:
            try:
                return date(int(parts[2]), int(parts[1]), int(parts[0]))
            except ValueError:
                pass
        raise HTTPException(status_code=422, detail="date must be YYYY-MM-DD")


def _keep_for_adder(region: dict[str, Any]) -> None:
    """A person who adds an area keeps seeing it (a viewer only sees what they were given and what they added)."""
    s = scope.current_scope()
    if s and s.user_id and region.get("region_id"):
        region_access.grant_region(s.user_id, int(region["region_id"]), by=s.actor)


def _region(region_id: int) -> dict[str, Any]:
    r = regions.region(region_id)
    if not r or not region_access.region_visible(region_id):                  # a region the caller was not given is not there for them
        raise HTTPException(status_code=404, detail="Area not found")
    return r


class Shape(BaseModel):
    geometry: dict[str, Any]
    date: Optional[str] = Field(None, pattern=DAY)
    since: Optional[str] = Field(None, pattern=DAY)
    until: Optional[str] = Field(None, pattern=DAY)
    radius_km: float = Field(regions.POINT_RADIUS_KM, ge=regions.POINT_RADIUS_KM, le=500.0)
    median_filter: bool = False
    min_neighbors: int = Field(1, ge=1, le=9)
    min_valid_percent: float = Field(0.0, ge=0.0, le=100.0)
    min_coverage: float = Field(0.4, ge=0.0, le=1.0)
    format: str = Field("csv", pattern="^(csv|xlsx)$")
    name: str = Field("Drawn AOI", max_length=regions.NAME_MAX)


class ManualTrendPoint(BaseModel):
    date: str = Field(..., pattern=DAY)
    value: float = Field(..., ge=0.0, le=100000.0)
    note: str = Field("", max_length=200)


class ManualTrendBody(BaseModel):
    target_key: str = Field(..., min_length=1, max_length=160)
    label: str = Field("", max_length=200)
    baseline_nw: Optional[float] = Field(None, ge=0.0, le=100000.0)
    slope_nw_per_day: float = Field(0.0, ge=-1000.0, le=1000.0)
    altimetry_status: str = Field("absent", pattern="^(absent|manual_override)$")
    points: list[ManualTrendPoint] = Field(default_factory=list, max_length=400)
    notes: str = Field("", max_length=500)


class NewRegion(BaseModel):
    name: str = Field(..., min_length=1, max_length=regions.NAME_MAX)
    geometry: dict[str, Any]
    watched: bool = False


class RegionPatch(BaseModel):
    name: Optional[str] = Field(None, max_length=regions.NAME_MAX)
    watched: Optional[bool] = None
    latitude: Optional[float] = None                  # latitude, longitude and half_width_km move the region (box, circle, or point); give all three
    longitude: Optional[float] = None
    half_width_km: Optional[float] = None
    shape: str = Field("box", pattern="^(box|circle|point)$")


class NewBox(BaseModel):
    name: str = Field(..., min_length=1, max_length=regions.NAME_MAX)
    latitude: float
    longitude: float
    half_width_km: float = regions.RADIUS_KM
    watched: bool = False
    shape: str = Field("box", pattern="^(box|circle|point)$")


class ImportCommit(BaseModel):
    import_id: str = Field(..., min_length=4, max_length=64)


class BulkSwitch(BaseModel):
    region_ids: list[int] = Field(..., min_length=1, max_length=MAX_BULK)
    watched: bool


class Reprocess(BaseModel):
    dates: list[str] = Field(..., min_length=1, max_length=400)
    quiet: bool = True


def _polygonal(g: dict[str, Any], radius_km: float = regions.POINT_RADIUS_KM) -> dict[str, Any]:
    if g.get("type") == "Feature":
        g = g.get("geometry") or {}
    if g.get("type") == "Point":
        coords = g.get("coordinates")
        if not isinstance(coords, (list, tuple)) or len(coords) < 2:
            raise HTTPException(status_code=422, detail="Point coordinates must be [longitude, latitude]")
        lon, lat = float(coords[0]), float(coords[1])
        return regions.circle_geojson(lat, lon, radius_km)
    if g.get("type") not in ("Polygon", "MultiPolygon"):
        raise HTTPException(status_code=422, detail="draw or upload an area (Polygon or Point)")
    return g


@router.get("/status")
async def status() -> dict[str, Any]:
    h = await run_in_threadpool(service.health)
    enabled = await run_in_threadpool(regions.watched_ids)
    return {"health": h["verdict"], "nights": h["nights"], "latest": h["latest"], "settings": store.get_settings(), "regions_watched": len(enabled)}


@router.get("/health")
async def health() -> dict[str, Any]:
    return await run_in_threadpool(service.health)


@router.get("/dates")
async def dates(since: Optional[str] = Query(None, pattern=DAY), until: Optional[str] = Query(None, pattern=DAY)) -> dict[str, Any]:
    rows = await run_in_threadpool(engine.dates, date.fromisoformat(since) if since else None, date.fromisoformat(until) if until else None)
    return {"dates": rows}


SAT = "^(noaa20|noaa21|snpp)$"
PASS_FOLDER = r"^pass_\d+_\d{4}-\d{2}-\d{2}_\d{4}IST_[a-z0-9]+$"


@router.get("/image/{day}")
async def image(
    day: str,
    kind: str = Query("display", pattern="^(display|cloud|quality)$"),
    satellite: Optional[str] = Query(None, pattern=SAT),
    pass_folder: Optional[str] = Query(None, pattern=PASS_FOLDER),
    min_rad: float = Query(2.0, ge=0.1, le=50.0),
    max_rad: float = Query(100.0, ge=5.0, le=1000.0),
    gamma: float = Query(1.0, ge=0.3, le=3.5),
    pct_stretch: bool = Query(False),
    median_filter: bool = Query(False),
    min_neighbors: int = Query(1, ge=1, le=9),
    cloud_mask: bool = Query(False),
    moon_filter: bool = Query(False),
    sza_filter: bool = Query(False),
    vza_filter: bool = Query(False),
) -> FileResponse:
    try:
        f = await run_in_threadpool(
            engine.image_file,
            _day(day),
            kind,
            satellite,
            pass_folder=pass_folder,
            min_rad=min_rad,
            max_rad=max_rad,
            gamma=gamma,
            pct_stretch=pct_stretch,
            median_filter=median_filter,
            min_neighbors=min_neighbors,
            cloud_mask=cloud_mask,
            moon_filter=moon_filter,
            sza_filter=sza_filter,
            vza_filter=vza_filter,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except engine.NotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return FileResponse(f, media_type="image/png", headers={"Cache-Control": "public, max-age=0, must-revalidate"})


@router.get("/stats/{day}")
async def night_stats(
    day: str,
    satellite: Optional[str] = Query(None, pattern=SAT),
    low_max: float = Query(5.0, ge=0.1, le=500.0),
    avg_max: float = Query(30.0, ge=0.2, le=1000.0),
    median_filter: bool = Query(False),
    min_neighbors: int = Query(1, ge=1, le=9),
    pass_folder: Optional[str] = Query(None, pattern=PASS_FOLDER),
    cloud_mask: bool = Query(False),
    moon_filter: bool = Query(False),
    sza_filter: bool = Query(False),
    vza_filter: bool = Query(False),
) -> dict[str, Any]:
    """The whole night (or orbital pass) in class shares (Low / Average / High), mean, median, p90 and peak."""
    try:
        return await run_in_threadpool(
            engine.stats_for,
            _day(day),
            satellite,
            low_max,
            avg_max,
            median_filter,
            min_neighbors,
            pass_folder=pass_folder,
            cloud_mask=cloud_mask,
            moon_filter=moon_filter,
            sza_filter=sza_filter,
            vza_filter=vza_filter,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except engine.NotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/raster/{day}")
async def raster_file(
    day: str,
    satellite: Optional[str] = Query(None, pattern=SAT),
    pass_folder: Optional[str] = Query(None, pattern=PASS_FOLDER),
    median_filter: bool = Query(False),
    min_neighbors: int = Query(1, ge=1, le=9),
    cloud_mask: bool = Query(False),
    moon_filter: bool = Query(False),
    sza_filter: bool = Query(False),
    vza_filter: bool = Query(False),
) -> FileResponse:
    """The night (or orbital pass) as a GeoTIFF of radiance values."""
    try:
        clean_day = _day(day.removesuffix(".tif"))
        if pass_folder:
            from geoint.sdk.core import nightlight_pass_product as pass_product
            f = await run_in_threadpool(
                pass_product.ensure_pass_geotiff,
                clean_day,
                pass_folder,
                cloud_mask=cloud_mask,
                moon_filter=moon_filter,
                sza_filter=sza_filter,
                vza_filter=vza_filter,
                median_filter=median_filter,
                min_neighbors=min_neighbors,
            )
        else:
            f = await run_in_threadpool(engine.raster.cog_path, clean_day, satellite)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except engine.NotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return FileResponse(f, media_type="image/tiff", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/tier/{day}/{tier}")
async def tier_picture(
    day: str,
    tier: str,
    satellite: Optional[str] = Query(None, pattern=SAT),
    low_max: float = Query(5.0, ge=0.1, le=500.0),
    avg_max: float = Query(30.0, ge=0.2, le=1000.0),
    median_filter: bool = Query(False),
    min_neighbors: int = Query(1, ge=1, le=9),
) -> FileResponse:
    """A transparent picture of one brightness class (low / average / high) over the same footprint as the night's picture."""
    try:
        f = await run_in_threadpool(engine.tier_png, _day(day), tier, 3100, satellite, low_max, avg_max, median_filter, min_neighbors)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except engine.NotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return FileResponse(f, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


REFERENCE = {"india": "nightlight_india_boundary.geojson", "eez": "nightlight_eez_south_asia.geojson", "rigs": "nightlight_offshore_rigs.geojson", "neighbours": "nightlight_neighbouring_countries.geojson"}


def _get_or_seed_reference_geojson(name: str) -> str:
    """Return a night-light reference GeoJSON from DuckDB, seeding it once from the packaged reference/ folder."""
    file = REFERENCE.get(name)
    if not file:
        raise HTTPException(status_code=404, detail="Unknown reference layer")
    row = nl_db.nl_read(lambda conn: conn.execute("SELECT geojson FROM nightlight_reference_layers WHERE name = ?", [name]).fetchone())
    if row and row[0]:
        return str(row[0])
    path = Path(__file__).resolve().parents[3] / "reference" / file
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Reference layer is not installed")
    payload = path.read_text(encoding="utf-8")
    nl_db.nl_write(
        lambda conn: conn.execute(
            "INSERT INTO nightlight_reference_layers (name, filename, geojson, updated_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT (name) DO UPDATE SET filename = excluded.filename, geojson = excluded.geojson, updated_at = excluded.updated_at",
            [name, file, payload],
        )
    )
    return payload


@router.get("/reference/{name}")
async def reference(name: str) -> Response:
    """Map reference layers night light draws (sea zones, offshore platforms, neighbouring countries), served from DuckDB."""
    return Response(content=_get_or_seed_reference_geojson(name), media_type="application/geo+json", headers={"Cache-Control": "public, max-age=86400"})


def _reference_file(name: str) -> Path:
    payload = _get_or_seed_reference_geojson(name)
    cache = Path(os.environ.get("GEOINT_NIGHTLIGHT_CACHE") or (nl_db.nightlight_db_path().parent / "nightlight-reference-cache"))
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / REFERENCE[name]
    if not target.is_file() or target.read_text(encoding="utf-8") != payload:
        target.write_text(payload, encoding="utf-8")
    return target


class LatLon(BaseModel):
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)


class Segment(BaseModel):
    a: LatLon
    b: LatLon
    code: Optional[str] = None


class BorderMeasure(BaseModel):
    """The same corridor the satellite Border scan designs: which borders (or states, or the stretch between two points), and how many map tiles on each side."""
    date: str = Field(..., pattern=DAY)
    codes: Optional[list[str]] = Field(None, max_length=12)
    states: Optional[list[str]] = Field(None, max_length=60)
    segment: Optional[Segment] = None
    india_n: int = Field(1, ge=0, le=500)
    foreign_n: int = Field(1, ge=0, le=500)
    india_km: Optional[float] = Field(None, ge=0, le=500)      # exact distance from the border; when given, the corridor is measured in km, not in tiles
    foreign_km: Optional[float] = Field(None, ge=0, le=500)
    region: Optional[dict[str, Any]] = None          # a rectangle between two clicked points: {west, south, east, north}


_INDIA: Any = None


def _india_shape() -> Any:
    """The India outline as one valid shape (built once from the reference file)."""
    global _INDIA
    if _INDIA is None:
        import json

        feats = json.loads(_reference_file("india").read_text(encoding="utf-8"))["features"]
        _INDIA = engine.corridor.india_outline(feats)
    return _INDIA


def _km_of(body: dict[str, Any]) -> Optional[tuple[float, float]]:
    if body.get("india_km") is None and body.get("foreign_km") is None:
        return None
    try:
        ik, fk = float(body.get("india_km") or 0), float(body.get("foreign_km") or 0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="the distances must be numbers of km") from exc
    if not (0 <= ik <= 500 and 0 <= fk <= 500):
        raise HTTPException(status_code=422, detail="the distance on each side must be between 0 and 500 km")
    return ik, fk


def _corridor_parts(lines: dict[str, Any], india_km: float, foreign_km: float) -> dict[str, dict[str, Any]]:
    india = _india_shape()
    return {c: engine.corridor.parts_for(g, india, india_km, foreign_km) for c, g in lines.items()}


def _corridor_preview(lines: dict[str, Any], india_km: float, foreign_km: float) -> dict[str, Any]:
    return engine.corridor.preview(_corridor_parts(lines, india_km, foreign_km))


def _border_fail(exc: Exception) -> HTTPException:
    from fortress.modules.medium_resolution.border_blocks.infrastructure import store as border_store

    return HTTPException(status_code=422 if isinstance(exc, border_store.OperationError) else 503, detail=str(exc))


@router.get("/border/overview")
async def border_overview() -> dict[str, Any]:
    """The satellite Border scan's borders (read-only, for the night-light explorer): codes, countries, border tiles, planner limits."""
    from fortress.modules.medium_resolution.border_blocks.infrastructure import store as border_store

    try:
        return await run_in_threadpool(border_store.border_overview)
    except Exception as exc:  # noqa: BLE001
        raise _border_fail(exc) from exc


@router.get("/border/states")
async def border_states() -> dict[str, Any]:
    from fortress.modules.medium_resolution.border_blocks.infrastructure import store as border_store

    try:
        return await run_in_threadpool(border_store.border_states)
    except Exception as exc:  # noqa: BLE001
        raise _border_fail(exc) from exc


@router.get("/border/lines")
async def border_lines() -> Response:
    from fortress.modules.medium_resolution.border_blocks.infrastructure import store as border_store

    try:
        data = await run_in_threadpool(border_store.border_lines)
    except Exception as exc:  # noqa: BLE001
        raise _border_fail(exc) from exc
    import json

    return Response(content=json.dumps(data), media_type="application/geo+json", headers={"Cache-Control": "private, max-age=3600"})


@router.post("/border/coverage")
async def border_coverage(body: dict[str, Any]) -> dict[str, Any]:
    """The corridor as tile runs for the map (the same answer the Border scan gives): border / India side / other side per border."""
    from fortress.modules.medium_resolution.border_blocks.api.borders import PlanRequest
    from fortress.modules.medium_resolution.border_blocks.infrastructure import store as border_store

    try:
        km = _km_of(body)
        b = PlanRequest(**{k: v for k, v in body.items() if k not in ("india_km", "foreign_km")})
        seg = b.segment.model_dump(exclude_none=True) if b.segment else None
        if km is not None:                                                      # exact km: the lines and counts as always (no tiles on either side), plus the corridor itself
            base = await run_in_threadpool(border_store.coverage, b.codes, 0, 0, b.states, seg)
            lines = await run_in_threadpool(border_store.scope_lines_by_code, b.codes, b.states, seg)
            pv = await run_in_threadpool(_corridor_preview, lines, km[0], km[1])
            return {**base, "india_km": km[0], "foreign_km": km[1], "corridor": pv["geometry"], "km2": pv["km2"]}
        return await run_in_threadpool(border_store.coverage, b.codes, b.india_n, b.foreign_n, b.states, seg)
    except Exception as exc:  # noqa: BLE001
        if exc.__class__.__name__ == "ValidationError":
            raise HTTPException(status_code=422, detail="the corridor request is not valid") from exc
        raise _border_fail(exc) from exc


@router.post("/border/measure")
async def border_measure(body: BorderMeasure) -> dict[str, Any]:
    """Light in a border corridor, measured and drawn: per border and part (the border tiles, the India side, the other side) and in total, plus one picture of only that light."""
    from fortress.modules.medium_resolution.border_blocks.infrastructure import store as border_store

    day = _day(body.date)
    night = next((d for d in await run_in_threadpool(engine.dates) if d["date"] == body.date), None)
    if night is None:
        raise HTTPException(status_code=404, detail="That night is not registered.")
    if night["state"] != "accepted":
        raise HTTPException(status_code=422, detail="No accepted light that night (cloud, moon or viewing angle removed every cell), so there is no border light to measure. Choose another night.")
    if body.region:
        r = body.region
        try:
            w, s, e, n = float(r["west"]), float(r["south"]), float(r["east"]), float(r["north"])
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail="the box needs west, south, east and north") from exc
        poly = {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}
        try:
            out = await run_in_threadpool(engine.clip_polygon, day, poly, "Box between the two points")
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"date": body.date, "kind": "box", "token": out["token"], "coordinates": out["coordinates"], "total": out["stat"], "parts": {}}
    seg = body.segment.model_dump(exclude_none=True) if body.segment else None
    if body.india_km is not None or body.foreign_km is not None:                 # exact km, not tiles
        ikm, fkm = body.india_km or 0.0, body.foreign_km or 0.0
        try:
            lines = await run_in_threadpool(border_store.scope_lines_by_code, body.codes, body.states, seg)
            parts = await run_in_threadpool(_corridor_parts, lines, ikm, fkm)
            out = await run_in_threadpool(engine.clip_areas, day, {f"{c}:{side}": mapping(g) for c, p in parts.items() for side, g in p.items()}, [body.codes, body.states, seg, ikm, fkm])
        except border_store.OperationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except engine.NotConfigured as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        names = {c: border_store.border_names().get(c, c) for c in lines}
        return {"date": body.date, "kind": "corridor", "token": out["token"], "coordinates": out["coordinates"], "total": out["total"], "parts": out["parts"], "names": names, "india_km": ikm, "foreign_km": fkm}
    try:
        cov = await run_in_threadpool(border_store.coverage, body.codes, body.india_n, body.foreign_n, body.states, seg)
    except border_store.OperationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    runs = {f"{code}:{part}": rr for code, parts in cov["runs"].items() for part, rr in parts.items() if rr}
    try:
        out = await run_in_threadpool(engine.clip_tiles, day, runs)
    except engine.TooManyTiles as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except engine.NotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    names = {b["code"]: b.get("country", b["code"]) for b in cov.get("borders", [])}
    return {"date": body.date, "kind": "corridor", "token": out["token"], "coordinates": out["coordinates"], "total": out["total"], "parts": out["parts"], "names": names,
            "india_n": body.india_n, "foreign_n": body.foreign_n, "tiles": cov.get("total", {})}


@router.get("/clip/{token}")
async def clip_picture(token: str) -> FileResponse:
    try:
        f = await run_in_threadpool(engine.clip_file, token)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(f, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


@router.get("/regions/{region_id}/light/{day}")
async def region_light(region_id: int, day: str) -> dict[str, Any]:
    """The night's light inside one region only: its numbers, a picture of just that light, and where to put it."""
    r = _region(region_id)
    try:
        out = await run_in_threadpool(engine.clip_polygon, _day(day), r["geometry"], r["name"])
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except engine.NotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"region_id": region_id, "name": r["name"], "date": day, "token": out["token"], "coordinates": out["coordinates"], "stat": out["stat"]}


@router.get("/regions/{region_id}/spikes")
async def region_spikes(region_id: int, before: Optional[str] = Query(None, pattern=DAY), after: Optional[str] = Query(None, pattern=DAY)) -> dict[str, Any]:
    """New and old lights in a region between two nights (the best pair when none is given): persistent, new, lost, brighter, dimmer, and the area that changed."""
    r = _region(region_id)
    try:
        return await run_in_threadpool(engine.spikes, {"name": r["name"], "geometry": r["geometry"]}, date.fromisoformat(before) if before else None, date.fromisoformat(after) if after else None)
    except engine.TooBig as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/regions/{region_id}/rgb/plan")
async def rgb_plan(region_id: int, min_coverage: float = Query(0.4, ge=0.0, le=1.0)) -> dict[str, Any]:
    """The nights of a region and which can go into an RGB composite (how much of it was seen), and the sliding triplets of the newest usable nights."""
    r = _region(region_id)
    try:
        return {"region_id": region_id, "name": r["name"], **await run_in_threadpool(engine.rgb_plan, r["geometry"], min_coverage)}
    except engine.TooBig as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


_TRIPLET = r"^\d{4}-\d{2}-\d{2},\d{4}-\d{2}-\d{2},\d{4}-\d{2}-\d{2}$"


def _rgb_errors(exc: Exception) -> HTTPException:
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    return HTTPException(status_code=422, detail=str(exc))


@router.get("/regions/{region_id}/rgb")
async def rgb_composite(
    region_id: int,
    dates: str = Query(..., pattern=_TRIPLET),
    view: str = Query("rgb", pattern="^(rgb|change)$"),
    keep_order: bool = False,
    smooth: float = Query(0.0, ge=0, le=3),
    median_filter: bool = Query(False),
    min_neighbors: int = Query(1, ge=1, le=9),
) -> dict[str, Any]:
    """Three nights of a region in one picture (red, green, blue in date order, or in the order given with keep_order), or how much each cell changed between them."""
    r = _region(region_id)
    days = [_day(d) for d in dates.split(",")]
    try:
        return {"region_id": region_id, "name": r["name"], **await run_in_threadpool(engine.rgb_composite, r["geometry"], days, view, 1600, keep_order, smooth, median_filter, min_neighbors)}
    except (engine.TooBig, ValueError, LookupError) as exc:
        raise _rgb_errors(exc) from exc


class RgbArea(BaseModel):
    """A composite over an area the person drew (a polygon), for three nights they chose."""
    geometry: dict[str, Any]
    dates: list[str] = Field(default_factory=list, max_length=3)
    view: str = Field("rgb", pattern="^(rgb|change)$")
    keep_order: bool = True                              # the first night chosen is red, the second green, the third blue
    smooth: float = Field(0.0, ge=0, le=3)
    median_filter: bool = False
    min_neighbors: int = Field(1, ge=1, le=9)
    radius_km: float = Field(regions.POINT_RADIUS_KM, ge=regions.POINT_RADIUS_KM, le=500.0)
    name: str = Field("Drawn area", max_length=80)
    format: str = Field("png", pattern="^(png|tif|stack)$")


def _area_days(body: RgbArea) -> list[date]:
    if len(body.dates) != 3 or len(set(body.dates)) != 3:
        raise HTTPException(status_code=422, detail="Choose three different nights.")
    return [_day(d) for d in body.dates]


@router.post("/rgb/plan")
async def rgb_area_plan(body: Shape) -> dict[str, Any]:
    """The nights over a drawn area and which can go into an RGB composite (how much of the area was seen)."""
    try:
        return {"name": "Drawn area", **await run_in_threadpool(engine.rgb_plan, _polygonal(body.geometry, body.radius_km), body.min_coverage)}
    except (engine.TooBig, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/rgb")
async def rgb_area_composite(body: RgbArea) -> dict[str, Any]:
    """Three nights over a drawn area in one picture (a layer on the map), or how much each cell changed."""
    days = _area_days(body)
    try:
        return {"name": body.name, **await run_in_threadpool(engine.rgb_composite, _polygonal(body.geometry, body.radius_km), days, body.view, 1600, body.keep_order, body.smooth, body.median_filter, body.min_neighbors)}
    except (engine.TooBig, ValueError, LookupError) as exc:
        raise _rgb_errors(exc) from exc


@router.post("/rgb/export")
async def rgb_area_export(body: RgbArea) -> Response:
    """The composite over a drawn area as a file: a titled picture, or a GeoTIFF for QGIS."""
    days, geometry = _area_days(body), _polygonal(body.geometry)
    try:
        if body.format == "png":
            data = await run_in_threadpool(engine.rgb_export.titled_png, geometry, days, body.view, body.name, body.keep_order, 1400, body.smooth)
        else:
            data = await run_in_threadpool(engine.rgb_export.geotiff, geometry, days, "stack" if body.format == "stack" else "rgb", body.view, body.keep_order, body.smooth)
    except (engine.TooBig, ValueError, LookupError) as exc:
        raise _rgb_errors(exc) from exc
    media, ext = _FILES[body.format]
    stamp = "_".join(d.isoformat().replace("-", "") for d in days)
    return Response(content=data, media_type=media, headers={"Content-Disposition": f'attachment; filename="nightlight_{body.view}_area_{stamp}{"_stack" if body.format == "stack" else ""}.{ext}"'})


_FILES = {"png": ("image/png", "png"), "tif": ("image/tiff", "tif"), "stack": ("image/tiff", "tif")}


@router.get("/regions/{region_id}/rgb/export")
async def rgb_export(region_id: int, dates: str = Query(..., pattern=_TRIPLET), view: str = Query("rgb", pattern="^(rgb|change)$"), format: str = Query("png", pattern="^(png|tif|stack)$"), keep_order: bool = False, smooth: float = Query(0.0, ge=0, le=3)) -> Response:
    """The composite as a file to keep: a titled picture (png: title, longitude / latitude, legend, coverage), a GeoTIFF of the picture (tif) or of the three nights as log10 radiance (stack), both for QGIS."""
    r = _region(region_id)
    days = [_day(d) for d in dates.split(",")]
    try:
        if format == "png":
            data = await run_in_threadpool(engine.rgb_export.titled_png, r["geometry"], days, view, r["name"], keep_order, 1400, smooth)
        else:
            data = await run_in_threadpool(engine.rgb_export.geotiff, r["geometry"], days, "stack" if format == "stack" else "rgb", view, keep_order, smooth)
    except (engine.TooBig, ValueError, LookupError) as exc:
        raise _rgb_errors(exc) from exc
    media, ext = _FILES[format]
    safe = "".join(c if c.isalnum() else "_" for c in r["name"]).strip("_") or "region"
    stamp = "_".join(d.replace("-", "") for d in dates.split(","))
    return Response(content=data, media_type=media, headers={"Content-Disposition": f'attachment; filename="nightlight_{"change" if view == "change" else "rgb"}_{safe}_{stamp}{"_stack" if format == "stack" else ""}.{ext}"'})


@router.get("/regions/{region_id}/rgb/sheet")
async def rgb_sheet(region_id: int, set: str = Query("sliding", pattern="^(sliding|random)$"), view: str = Query("rgb", pattern="^(rgb|change)$"), smooth: float = Query(0.0, ge=0, le=3)) -> Response:
    """A contact sheet: the sliding (or random) sets of three nights of the region, all in one picture."""
    r = _region(region_id)
    try:
        plan = await run_in_threadpool(engine.rgb_plan, r["geometry"])
        sets = plan["triplets"] if set == "sliding" else plan["random"]
        if not sets:
            raise LookupError("There are not enough nights with light over this region for a contact sheet.")
        data = await run_in_threadpool(engine.rgb_export.contact_sheet, r["geometry"], [[date.fromisoformat(d) for d in t] for t in sets], r["name"], view, 4, 420, smooth)
    except (engine.TooBig, ValueError, LookupError) as exc:
        raise _rgb_errors(exc) from exc
    return Response(content=data, media_type="image/png", headers={"Cache-Control": "private, max-age=300"})


def _ingest(method: str, path: str, **kw: Any) -> Any:
    """One call to the collector's control API for the Data hub; its refusals and outages become plain sentences."""
    from fortress.modules.imagery.feeds.infrastructure import control_client as cc

    try:
        return cc.call(method, path, timeout=60.0 if method == "POST" else 15.0, **kw)
    except cc.IngestionRefused as exc:
        raise HTTPException(status_code=exc.status if exc.status in (404, 409, 422) else 502, detail=exc.detail) from exc
    except cc.IngestionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/download")
async def download_status() -> dict[str, Any]:
    """The Data hub: is the NASA download switched on, is the Earthdata login set (never its values), the data folder, and what was found and downloaded (candidates, manifest)."""
    return await run_in_threadpool(_ingest, "GET", "/nightlight/download")


class GroupBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    description: str = Field("", max_length=300)
    region_ids: list[int] = Field(default_factory=list, max_length=2000)


class Grants(BaseModel):
    groups: list[int] = Field(default_factory=list, max_length=500)
    regions: list[int] = Field(default_factory=list, max_length=5000)


def _bad(exc: Exception) -> HTTPException:
    return HTTPException(status_code=422, detail=str(exc))


@router.get("/region-groups")
async def region_groups() -> dict[str, Any]:
    """The night-light region groups: a named set of regions that can be given to people in one step."""
    return {"groups": await run_in_threadpool(region_access.list_groups)}


@router.post("/region-groups", status_code=201)
async def create_region_group(body: GroupBody) -> dict[str, Any]:
    try:
        return {"group": await run_in_threadpool(region_access.create_group, body.name, body.description, body.region_ids, scope.current_actor("api"))}
    except region_access.BadGroup as exc:
        raise _bad(exc) from exc


@router.put("/region-groups/{group_id}")
async def update_region_group(group_id: int, body: GroupBody) -> dict[str, Any]:
    try:
        g = await run_in_threadpool(region_access.update_group, group_id, body.name, body.description, body.region_ids)
    except region_access.BadGroup as exc:
        raise _bad(exc) from exc
    if not g:
        raise HTTPException(status_code=404, detail="Group not found")
    return {"group": g}


@router.delete("/region-groups/{group_id}", status_code=204)
async def delete_region_group(group_id: int) -> Response:
    if not await run_in_threadpool(region_access.delete_group, group_id):
        raise HTTPException(status_code=404, detail="Group not found")
    return Response(status_code=204)


@router.get("/users/{user_id}/regions")
async def user_regions(user_id: str) -> dict[str, Any]:
    """The groups and single regions one person was given (a manager or administrator sees every region whatever is given here)."""
    return await run_in_threadpool(region_access.user_grants, user_id)


@router.put("/users/{user_id}/regions")
async def set_user_regions(user_id: str, body: Grants) -> dict[str, Any]:
    try:
        return await run_in_threadpool(region_access.set_user_grants, user_id, body.groups, body.regions, scope.current_actor("api"))
    except region_access.BadGroup as exc:
        raise _bad(exc) from exc


@router.get("/my-regions")
async def my_regions() -> dict[str, Any]:
    """What the signed-in person sees: every region ('all') or the ones they were given ('granted'), and how many."""
    allowed = region_access.visible_region_ids()
    total = len(await run_in_threadpool(regions.all_regions))
    return {"scope": "all" if allowed is None else "granted", "total": total if allowed is None else len(allowed), "of": total}


@router.get("/collector")
async def collector_status() -> dict[str, Any]:
    """The night-light collector only (not the other feeds): is it reachable, when it runs next, what it is doing now and how it last ended. For those who manage night light."""
    from fortress.modules.imagery.feeds.infrastructure import control_client as cc

    if not cc.configured():
        return {"connected": False, "reason": "The ingestion service is not connected.", "feed": None}
    out = await run_in_threadpool(_ingest, "GET", "/feeds")
    mine = next((f for f in (out.get("feeds") or []) if f.get("feed") == "nightlight"), None)
    return {"connected": True, "reason": None, "feed": mine}


class CollectorRun(BaseModel):
    options: dict[str, Any] = Field(default_factory=dict)


@router.post("/collector/run", status_code=202)
async def collector_run(body: CollectorRun) -> Any:
    """Start a night-light collector run (catalogue the folder, or download from NASA with the Data hub options). The collector checks the options and says in words what is wrong."""
    return await run_in_threadpool(lambda: _ingest("POST", "/feeds/nightlight/run", json={"options": body.options}, actor=scope.current_actor("api") or "api"))


@router.post("/collector/runs/{run_id}/cancel")
async def collector_cancel(run_id: int) -> Any:
    """Stop a night-light run (the file being fetched finishes first)."""
    return await run_in_threadpool(lambda: _ingest("POST", f"/runs/{int(run_id)}/cancel", actor=scope.current_actor("api") or "api"))


@router.post("/download/test-login")
async def download_test_login(body: Optional[dict[str, Any]] = Body(default=None)) -> dict[str, Any]:
    """Verify NASA Earthdata credentials/token with the collector (Primary or Secondary pipeline). Downloads nothing."""
    return await run_in_threadpool(lambda: _ingest("POST", "/nightlight/download/test-login", json=body or {}))


@router.get("/maritime/eez")
async def maritime_eez() -> dict[str, Any]:
    return engine.eez_summary()


@router.get("/maritime/fishing-bans")
async def maritime_fishing_bans(day: Optional[str] = Query(None, pattern=DAY)) -> dict[str, Any]:
    return engine.fishing_bans(date.fromisoformat(day) if day else None)


@router.get("/maritime/lit-vs-ais/{day}")
async def maritime_lit_vs_ais(
    day: str,
    threshold: float = Query(5.0, ge=1.0, le=200.0),
    mask_mode: str = Query("water", pattern="^(water|eez|all)$"),
    coastal_buffer_km: float = Query(0.0, ge=0.0, le=25.0),
    median_filter: bool = Query(False),
    satellite: Optional[str] = Query(None, pattern=SAT),
) -> dict[str, Any]:
    """Bright lights / boat detections at sea on one night, classed as platform / ship reporting / nobody reporting / unknown (no AIS recorded that day)."""
    root = os.environ.get("GEOINT_NIGHTLIGHT_ROOT", "").strip()
    ais = Path(root) / "maritime" / "ais_history" if root else None
    land_paths = [_reference_file("india"), _reference_file("neighbours")]
    try:
        return await run_in_threadpool(
            engine.lit_vs_ais,
            _day(day),
            _reference_file("eez"),
            _reference_file("rigs"),
            ais if ais and ais.is_dir() else None,
            threshold,
            land_paths=land_paths,
            mask_mode=mask_mode,
            coastal_buffer_km=coastal_buffer_km,
            median_filter=median_filter,
            satellite=satellite,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except engine.NotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/maritime/mask-bbox/{day}")
async def maritime_mask_bbox(day: str, satellite: Optional[str] = Query(None, pattern=SAT)) -> dict[str, Any]:
    try:
        return await run_in_threadpool(engine.water_mask_bbox, _day(day), satellite)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/maritime/mask/{day}")
async def maritime_water_mask(
    day: str,
    mode: str = Query("both", pattern="^(both|water|ground)$"),
    coastal_buffer_km: float = Query(0.0, ge=0.0, le=25.0),
    median_filter: bool = Query(False),
    satellite: Optional[str] = Query(None, pattern=SAT),
) -> FileResponse:
    """Web Mercator PNG separating Ground vs Water bodies over the Indian Ocean & South Asia domain."""
    land_paths = [_reference_file("india"), _reference_file("neighbours")]
    try:
        f = await run_in_threadpool(
            engine.water_mask_png,
            _day(day),
            land_paths,
            _reference_file("eez"),
            mode=mode,
            coastal_buffer_km=coastal_buffer_km,
            median_filter=median_filter,
            satellite=satellite,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except engine.NotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return FileResponse(f, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


@router.get("/storage")
async def storage() -> dict[str, Any]:
    """What the night-light volume holds (sizes, ages, files that are missing). Read-only: nothing is ever deleted from here."""
    try:
        return await run_in_threadpool(engine.storage_report)
    except engine.NotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/bbox/{day}")
async def bbox(
    day: str,
    satellite: Optional[str] = Query(None, pattern=SAT),
    pass_folder: Optional[str] = Query(None, pattern=PASS_FOLDER),
) -> dict[str, Any]:
    try:
        return await run_in_threadpool(engine.bbox, _day(day), satellite, pass_folder)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/aoi/stats")
async def aoi_stats(body: Shape) -> dict[str, Any]:
    if not body.date:
        raise HTTPException(status_code=422, detail="date is required")
    try:
        return await run_in_threadpool(engine.aoi_stats, _day(body.date), _polygonal(body.geometry, body.radius_km), median_filter=body.median_filter, min_neighbors=body.min_neighbors)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/aoi/timeline")
async def aoi_timeline(body: Shape) -> dict[str, Any]:
    pts = await run_in_threadpool(
        engine.aoi_timeline,
        _polygonal(body.geometry, body.radius_km),
        date.fromisoformat(body.since) if body.since else None,
        date.fromisoformat(body.until) if body.until else None,
        median_filter=body.median_filter,
        min_neighbors=body.min_neighbors,
        min_valid_percent=body.min_valid_percent,
    )
    return {"points": pts}


@router.post("/aoi/timeline/export")
async def aoi_timeline_export(body: Shape) -> Response:
    """Export daily night-light values of any drawn polygon or point AOI as CSV or Excel."""
    geom = _polygonal(body.geometry, body.radius_km)
    pts = await run_in_threadpool(
        engine.aoi_timeline,
        geom,
        date.fromisoformat(body.since) if body.since else None,
        date.fromisoformat(body.until) if body.until else None,
        median_filter=body.median_filter,
        min_neighbors=body.min_neighbors,
        min_valid_percent=body.min_valid_percent,
    )
    data, media, fname = series_export.serialize_daily_values([(None, body.name, p) for p in pts], fmt=body.format, prefix="nightlight-aoi-daily")
    return Response(content=data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@router.get("/manual-trend")
async def get_manual_trend(target_key: str = Query(..., min_length=1, max_length=160)) -> dict[str, Any]:
    """Fetch stored manual / fallback trend parameters and control points for any region, AOI, or pixel."""
    return {"trend": await run_in_threadpool(engine.get_manual_trend, target_key)}


@router.put("/manual-trend")
async def put_manual_trend(body: ManualTrendBody) -> dict[str, Any]:
    """Save or update manual trend inputs (baseline, slope, manual control points) when altimetry data is absent."""
    saved = await run_in_threadpool(
        engine.put_manual_trend,
        body.target_key,
        label=body.label,
        baseline_nw=body.baseline_nw,
        slope_nw_per_day=body.slope_nw_per_day,
        altimetry_status=body.altimetry_status,
        points=[p.model_dump() for p in body.points],
        notes=body.notes,
        updated_by=scope.current_actor("api"),
    )
    return {"trend": saved}


@router.delete("/manual-trend")
async def delete_manual_trend(target_key: str = Query(..., min_length=1, max_length=160)) -> dict[str, Any]:
    return {"deleted": await run_in_threadpool(engine.delete_manual_trend, target_key)}


@router.get("/regions")
async def regions_list() -> dict[str, Any]:
    """Every night-light region (the 20 monitored regions and the areas people drew) with its switch and its newest measured night."""
    rows = region_access.filter_regions(await run_in_threadpool(regions.all_regions))
    last = await run_in_threadpool(store.latest_stats)
    return {"regions": [{"region_id": r["region_id"], "name": r["name"], "kind": r["kind"], "lat": r["lat"], "lon": r["lon"], "watched": r["watched"], "geometry": r["geometry"],
                         "created_by": r.get("created_by"), "created_at": r.get("created_at"), "latest": last.get(r["region_id"])} for r in rows]}


@router.post("/regions", status_code=201)
async def add_region(body: NewRegion) -> dict[str, Any]:
    try:
        r = await run_in_threadpool(regions.add_drawn, body.name, body.geometry, scope.current_actor("api"), body.watched)
    except regions.BadRegion as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await run_in_threadpool(_keep_for_adder, r)
    return {"region": r}


@router.post("/regions/box", status_code=201)
async def add_box_region(body: NewBox) -> dict[str, Any]:
    """A region from a coordinate centre (circle, point ~0.25 km, or box)."""
    try:
        r = await run_in_threadpool(regions.add_box, body.name, body.latitude, body.longitude, body.half_width_km, scope.current_actor("api"), body.watched, body.shape)
    except regions.BadRegion as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await run_in_threadpool(_keep_for_adder, r)
    return {"region": r}


_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/regions/export")
async def export_regions(template: bool = False) -> Response:
    """The regions as an Excel file (or an empty template). Edit it, add rows, upload it again."""
    rows = [] if template else await run_in_threadpool(regions.all_regions)
    data = await run_in_threadpool(region_sheet.workbook, rows, template)
    name = "regions-template.xlsx" if template else f"night-light-regions-{date.today().isoformat()}.xlsx"
    return Response(content=data, media_type=_XLSX, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/regions/daily-export")
async def export_all_daily_values(
    format: str = Query("csv", pattern="^(csv|xlsx)$"),
    since: Optional[str] = Query(None, pattern=DAY),
    until: Optional[str] = Query(None, pattern=DAY),
) -> Response:
    """Export daily night-light values across all visible monitored regions as CSV or multi-sheet Excel."""
    vis = region_access.filter_regions(await run_in_threadpool(regions.all_regions))
    reg_by_id = {int(r["region_id"]): r for r in vis}
    all_rows = await run_in_threadpool(engine.all_stats, _day(since) if since else None, _day(until) if until else None)
    scoped_rows = [s for s in all_rows if int(s["location_id"]) in reg_by_id]
    by_reg: dict[int, list[dict[str, Any]]] = {}
    for s in scoped_rows:
        by_reg.setdefault(int(s["location_id"]), []).append(s)
    rows_out = [(int(s["location_id"]), reg_by_id[int(s["location_id"])]["name"], s) for s in scoped_rows]
    summary = series_export.summarize_regions(vis, by_reg) if format == "xlsx" else None
    data, media, fname = series_export.serialize_daily_values(rows_out, fmt=format, summary_rows=summary, prefix="nightlight-regions-daily")
    return Response(content=data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@router.post("/regions/import/preview")
async def import_preview(file: UploadFile = File(...)) -> dict[str, Any]:
    raw = await file.read(5_000_001)
    if len(raw) > 5_000_000:
        raise HTTPException(status_code=413, detail="The file is larger than 5 MB.")
    try:
        existing = await run_in_threadpool(regions.all_regions)
        return await run_in_threadpool(region_sheet.preview, raw, file.filename or "regions.xlsx", existing)
    except regions.BadRegion as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/regions/import/commit")
async def import_commit(body: ImportCommit) -> dict[str, Any]:
    try:
        return await run_in_threadpool(region_sheet.commit, body.import_id, scope.current_actor("api"))
    except regions.BadRegion as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/regions/{region_id}")
async def patch_region(region_id: int, body: RegionPatch) -> dict[str, Any]:
    _region(region_id)
    centre = None
    if any(v is not None for v in (body.latitude, body.longitude, body.half_width_km)):
        if None in (body.latitude, body.longitude, body.half_width_km):
            raise HTTPException(status_code=422, detail="Give latitude, longitude and half_width_km together to move a region.")
        centre = (body.latitude, body.longitude, body.half_width_km)
    try:
        r = await run_in_threadpool(regions.update, region_id, body.name, body.watched, centre, body.shape)
    except regions.BadRegion as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"region": r}


@router.delete("/regions/{region_id}", status_code=204)
async def delete_region(region_id: int) -> Response:
    if _region(region_id)["kind"] == "preset":
        raise HTTPException(status_code=409, detail="The 20 monitored regions cannot be deleted; switch them off instead.")
    await run_in_threadpool(regions.delete, region_id)
    await run_in_threadpool(region_access.forget_region, region_id)
    return Response(status_code=204)


@router.post("/regions/bulk")
async def switch_regions(body: BulkSwitch) -> dict[str, Any]:
    n = await run_in_threadpool(regions.set_watched, list(dict.fromkeys(body.region_ids)), body.watched)
    return {"changed": n}


@router.get("/regions/{region_id}/series")
async def region_series(region_id: int, since: Optional[str] = Query(None, pattern=DAY), until: Optional[str] = Query(None, pattern=DAY)) -> dict[str, Any]:
    r = _region(region_id)
    pts = await run_in_threadpool(engine.place_series, region_id, r["geometry"], date.fromisoformat(since) if since else None, date.fromisoformat(until) if until else None)
    return {"region_id": region_id, "name": r["name"], "points": pts}


@router.get("/regions/{region_id}/series/export")
async def export_region_series(
    region_id: int,
    format: str = Query("csv", pattern="^(csv|xlsx)$"),
    since: Optional[str] = Query(None, pattern=DAY),
    until: Optional[str] = Query(None, pattern=DAY),
) -> Response:
    """Export one monitored region's daily night-light values as CSV or Excel."""
    r = _region(region_id)
    pts = await run_in_threadpool(engine.place_series, region_id, r["geometry"], _day(since) if since else None, _day(until) if until else None)
    slug = "".join(ch.lower() if ch.isalnum() else "-" for ch in r["name"]).strip("-") or f"region-{region_id}"
    summary = series_export.summarize_regions([r], {region_id: pts}) if format == "xlsx" else None
    data, media, fname = series_export.serialize_daily_values([(region_id, r["name"], p) for p in pts], fmt=format, summary_rows=summary, prefix=f"nightlight-{slug}-daily")
    return Response(content=data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@router.get("/events")
async def events(rule: Optional[str] = Query(None, pattern="^(outage|surge)$"), region_id: Optional[int] = None, limit: int = Query(200, ge=1, le=1000), offset: int = Query(0, ge=0)) -> dict[str, Any]:
    rows, total = await run_in_threadpool(store.events, rule, region_id, limit, offset)
    allowed = region_access.visible_region_ids()
    if allowed is not None:
        rows = [r for r in rows if int(r["location_id"]) in allowed]
        total = len(rows)
    return {"events": rows, "total": total}


@router.get("/settings")
async def get_settings() -> dict[str, Any]:
    return {"settings": store.get_settings(), "defaults": rules.DEFAULTS}


@router.put("/settings")
async def put_settings(body: dict[str, Any]) -> dict[str, Any]:
    try:
        return {"settings": await run_in_threadpool(store.set_settings, body)}
    except rules.BadSetting as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/reprocess")
async def reprocess(body: Reprocess) -> dict[str, Any]:
    """Measure and judge registered nights again (quiet by default: numbers and events, no alert, no e-mail)."""
    days = [str(_day(d)) for d in body.dates]
    res = await run_in_threadpool(service.process_nights, days, True, body.quiet)
    return {"runs": res}


@router.get("/change-hub")
async def change_hub(
    include_resolved: bool = True,
    level: Optional[str] = Query(None, pattern="^(INFO|AVERAGE|HIGH|BLACKOUT|FLOOD)$"),
    region_id: Optional[int] = None,
    search: Optional[str] = Query(None, max_length=120),
    days: int = Query(90, ge=0, le=730),
) -> dict[str, Any]:
    """The Night-light Intelligence Hub payload: KPIs, usual-vs-peak scatter, region ranking, per-night activity, active/resolved registers and spike-radar."""
    try:
        return await run_in_threadpool(
            dashboard.change_hub,
            include_resolved=include_resolved,
            level=level,
            region_id=region_id,
            search=search,
            days=days,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/change-hub/export")
async def change_hub_export(
    tab: str = Query("active", pattern="^(active|resolved)$"),
    level: Optional[str] = Query(None, pattern="^(INFO|AVERAGE|HIGH|BLACKOUT|FLOOD)$"),
    region_id: Optional[int] = None,
    search: Optional[str] = Query(None, max_length=120),
    days: int = Query(90, ge=0, le=730),
) -> Response:
    """Export the Active Anomaly Register or Resolved Baseline Log as CSV."""
    try:
        data = await run_in_threadpool(
            dashboard.export_csv,
            tab=tab,
            level=level,
            region_id=region_id,
            search=search,
            days=days,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    name = f"nightlight_{tab}_register_{date.today().isoformat()}.csv"
    return Response(content=data, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/spike-radar")
async def spike_radar(region_id: Optional[int] = None, days: int = Query(90, ge=0, le=730)) -> dict[str, Any]:
    """Spike-Radar threat telemetry across all visible regions or for a single region."""
    try:
        return await run_in_threadpool(dashboard.spike_radar, region_id=region_id, days=days)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class EventFeedback(BaseModel):
    label: str = Field(..., pattern="^(confirmed|rejected|)$")
    reason: Optional[str] = Field(None, max_length=40)
    note: str = Field("", max_length=500)


class ApplyCalibration(BaseModel):
    drop_percent: float
    surge_percent: float
    min_observed_percent: float
    notes: str = Field("", max_length=500)


@router.post("/events/{event_id}/feedback")
async def event_feedback(event_id: str, body: EventFeedback) -> dict[str, Any]:
    """Analyst confirm/reject label on an alert event (empty label clears the review)."""
    try:
        return await run_in_threadpool(dashboard.submit_feedback, event_id, body.label, body.reason, body.note)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/calibration")
async def calibration_overview(days: int = Query(365, ge=7, le=730)) -> dict[str, Any]:
    """Accuracy review metrics, recommended threshold calibration from analyst labels, and calibration history."""
    return await run_in_threadpool(dashboard.calibration_overview, days=days)


@router.post("/calibration/apply")
async def calibration_apply(body: ApplyCalibration) -> dict[str, Any]:
    """Apply calibrated detection thresholds and log the calibration audit record."""
    try:
        return await run_in_threadpool(
            dashboard.apply_calibration,
            drop_percent=body.drop_percent,
            surge_percent=body.surge_percent,
            min_observed_percent=body.min_observed_percent,
            notes=body.notes,
        )
    except rules.BadSetting as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class RetentionDecision(BaseModel):
    date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    action: str = Field(..., pattern="^(keep|delete)$")
    retention_days: int = Field(90, ge=1, le=3650)


class RetentionBulkDecision(BaseModel):
    action: str = Field(..., pattern="^(keep|delete)$")
    retention_days: int = Field(90, ge=1, le=3650)


@router.get("/retention")
async def retention_status(retention_days: int = Query(90, ge=1, le=3650)) -> dict[str, Any]:
    """90-day raw granule retention overview (read-only scan delegated to the ingestion service)."""
    return await run_in_threadpool(lambda: _ingest("GET", f"/nightlight/retention?retention_days={retention_days}"))


@router.post("/retention/decision")
async def retention_decision(body: RetentionDecision) -> dict[str, Any]:
    """Keep or delete downloaded raw granules for a single date (executed inside the ingestion service)."""
    payload = {"date": body.date, "action": body.action, "retention_days": body.retention_days, "actor": scope.current_actor("api") or "api"}
    return await run_in_threadpool(lambda: _ingest("POST", "/nightlight/retention/decision", json=payload))


@router.post("/retention/decision-all")
async def retention_decision_all(body: RetentionBulkDecision) -> dict[str, Any]:
    """Apply Keep or Delete across all dates pending 90-day retention review."""
    payload = {"action": body.action, "retention_days": body.retention_days, "actor": scope.current_actor("api") or "api"}
    return await run_in_threadpool(lambda: _ingest("POST", "/nightlight/retention/decision-all", json=payload))
