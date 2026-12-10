"""FastAPI routing for mosaic endpoints."""

from __future__ import annotations

import logging
import math
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, Response

from geoint.platform.config import get_settings
from geoint.platform.database import connect_duckdb
from geoint.platform.errors import DependencyError, NotConfiguredError
from geoint.infrastructure.raster.cog import raster_import_error
from geoint.platform.mosaic_catalog import catalog_db_path, catalog_locations, catalog_mosaic, catalog_mosaic_counts, catalog_mosaics
from geoint.modules.imagery.domain.schemas import BoundingBoxResponse, DatesResponse, LocationsResponse
from geoint.modules.imagery.mosaics.builder import _JUNK_LOCATION_FILTER, _load_dimensions_cache, _save_dimensions_cache, db_ready, ensure_cog, get_mosaic_path, require_db, read_png_dimensions, resolve_png

from geoint.sdk import scope as _scope  # neutral request scope (region visibility)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/mosaics", tags=["mosaics"])


def _public_mosaic_id(value: Any) -> int | str:
    """Preserve 64-bit live IDs across the JSON/browser boundary.

    Historical IDs are small positive integers. Fortress live IDs are
    negative BIGINTs and JavaScript would round them, producing a different
    COG URL. Returning those IDs as strings keeps the exact identifier.
    """
    mosaic_id = int(value)
    return str(mosaic_id) if mosaic_id < 0 else mosaic_id


def _tile_to_bbox(x: int, y: int, z: int) -> tuple[float, float, float, float]:
    """Return the exact XYZ tile bounds in WGS84 lon/lat order.

    Keep this calculation local to the serving boundary as a last-resort
    validation source for linked reviews. It is intentionally the standard
    slippy-map formula used by the Planet downloader and by the tile GeoJSON
    utility, so a stale/missing PGW cannot move an image away from its tiles.
    """
    n = float(2**int(z))
    min_lon = x / n * 360.0 - 180.0
    max_lon = (x + 1) / n * 360.0 - 180.0
    max_lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
    min_lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 1) / n))))
    return min_lon, min_lat, max_lon, max_lat


def _tile_filename_bounds(image_source: str, zoom: int) -> tuple[float, float, float, float] | None:
    """Derive a mosaic footprint from ``..._<z>_<x>_<y>.png`` tile names.

    The Planet layout keeps date tiles in the sibling directory of
    ``mosaics/mosaic_<date>_zoom<z>.png``. This needs no JSON sidecar and works
    for both current names and older names with an acquisition-time prefix.
    """
    source_path = Path(str(image_source))
    if not source_path.is_dir() and not source_path.is_file():
        try:
            from geoint.modules.imagery.mosaics.builder import unc_to_mount_path
            source_path = unc_to_mount_path(str(image_source)) or source_path
        except Exception:
            pass
    match = re.search(r"mosaic_\d{4}-\d{2}-\d{2}_zoom(\d+)", source_path.name, re.IGNORECASE)
    if not match:
        return None
    # The explicit date extracted from the filename avoids depending on the
    # current working directory or on the database's original UNC spelling.
    date_match = re.search(r"mosaic_(\d{4}-\d{2}-\d{2})_zoom", source_path.name, re.IGNORECASE)
    if not date_match:
        return None
    tile_dir = source_path.parent.parent / date_match.group(1)
    if not tile_dir.is_dir():
        return None

    suffix = re.compile(r"_(\d+)_(\d+)_(\d+)\.png$", re.IGNORECASE)
    coordinates: list[tuple[int, int]] = []
    for tile in tile_dir.glob("*.png"):
        item = suffix.search(tile.name)
        if item and int(item.group(1)) == int(zoom):
            coordinates.append((int(item.group(2)), int(item.group(3))))
    if not coordinates:
        return None
    min_x = min(x for x, _ in coordinates)
    max_x = max(x for x, _ in coordinates)
    min_y = min(y for _, y in coordinates)
    max_y = max(y for _, y in coordinates)
    west, _, _, north = _tile_to_bbox(min_x, min_y, zoom)
    _, south, east, _ = _tile_to_bbox(max_x, max_y, zoom)
    return west, south, east, north


def _bbox_corners(bounds: tuple[float, float, float, float]) -> list[tuple[float, float]]:
    west, south, east, north = bounds
    return [(west, north), (east, north), (east, south), (west, south)]


@router.get("/status")
def mosaics_status() -> Dict[str, Any]:
    settings = get_settings()
    catalog_ready = Path(catalog_db_path()).is_file()
    ready = db_ready() or catalog_ready
    raster_err = raster_import_error()
    return {
        "available": ready,
        "db_path": settings.mosaic_db_path if _scope.visible_locations() is None else None,
        "raster_available": raster_err is None,
        "mount_available": Path(settings.mosaic_mount).is_dir(),
        "smb_configured": bool(settings.mosaic_smb_user),
        "message": (
            "Mosaic database is available."
            if ready
            else "GEOINT_MOSAIC_DB_PATH is not set or the file is missing."
        ),
    }


@router.get("/locations")
def list_locations() -> Dict[str, Any]:
    try:
        merged: dict[int, dict[str, Any]] = {}
        for source in ("historical", "live"):
            locations = catalog_locations(source)
            # Read each catalog once.  The old implementation called
            # catalog_mosaics() separately for every location, which made the
            # location-pin request open hundreds of DuckDB connections during
            # startup and increased contention with the live scheduler.
            mosaic_counts = Counter(catalog_mosaic_counts(source))
            for location in locations:
                if location["center_lat"] is None or location["center_lon"] is None:
                    continue
                item = merged.setdefault(int(location["location_id"]), {**location, "mosaic_count": 0, "sources": set()})
                item["mosaic_count"] += mosaic_counts.get(int(location["location_id"]), 0)
                item["sources"].add(source)
        if not merged:
            require_db()
            with connect_duckdb(read_only=True) as conn:
                rows = conn.execute(
                    f"""
                    SELECT l.location_id, l.location_name, l.center_lat, l.center_lon,
                           l.radius_m, COUNT(m.mosaic_id) AS mosaic_count
                    FROM locations l
                    LEFT JOIN mosaics m ON m.location_id = l.location_id
                    WHERE {_JUNK_LOCATION_FILTER}
                    GROUP BY l.location_id, l.location_name, l.center_lat, l.center_lon, l.radius_m
                    ORDER BY l.location_name
                    """
                ).fetchall()
            merged = {int(row[0]): {"location_id": row[0], "location_name": row[1], "center_lat": row[2], "center_lon": row[3], "radius_m": row[4], "mosaic_count": row[5], "sources": set()} for row in rows}
        merged = {k: v for k, v in merged.items() if _scope.location_visible(k)}   # region scope
        return {
            "locations": [
                {
                    "location_id": item["location_id"],
                    "location_name": item["location_name"],
                    "center_lat": item["center_lat"],
                    "center_lon": item["center_lon"],
                    "radius_m": item["radius_m"],
                    "mosaic_count": item["mosaic_count"],
                    "sources": sorted(item.get("sources", set())),
                }
                for item in sorted(merged.values(), key=lambda value: str(value["location_name"]).lower())
            ]
        }
    except NotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/locationsresolve")
def list_locations_legacy_resolve() -> Dict[str, Any]:
    """Compatibility alias for older cached web bundles.

    A previous client build accidentally requested ``/locationsresolve`` when
    resolving the location-pin list.  Keep that request harmless while the
    browser cache expires; the canonical endpoint remains ``/locations``.
    """
    return list_locations()


@router.get("/dates")
def list_dates(location_id: int) -> Dict[str, Any]:
    if not _scope.location_visible(location_id):
        return {"location_id": location_id, "mosaics": []}       # identical to a location with no imagery
    try:
        merged: dict[int, dict[str, Any]] = {}
        for source in ("historical", "live"):
            for row in catalog_mosaics(source, location_id):
                merged[int(row["mosaic_id"])] = {"mosaic_id": row["mosaic_id"], "mosaic_no": row["mosaic_no"], "acquisition_date": row["acquisition_date"], "source": source, "provider": row["provider"], "zoom_level": row["zoom_level"]}
        if not merged:
            require_db()
            with connect_duckdb(read_only=True) as conn:
                rows = conn.execute("SELECT mosaic_id, mosaic_no, acquisition_date FROM mosaics WHERE location_id = ? ORDER BY acquisition_date ASC", (location_id,)).fetchall()
            merged = {int(row[0]): {"mosaic_id": row[0], "mosaic_no": row[1], "acquisition_date": str(row[2]), "source": "historical", "provider": "preingested", "zoom_level": 15} for row in rows}
        return {
            "location_id": location_id,
            "mosaics": [
                {**item, "mosaic_id": _public_mosaic_id(item["mosaic_id"])}
                for item in sorted(merged.values(), key=lambda value: (str(value["acquisition_date"]), int(value["mosaic_id"])))
            ],
        }
    except NotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/sizes")
def get_mosaic_sizes(location_id: int) -> Dict[str, Any]:
    if not _scope.location_visible(location_id):
        return {"location_id": location_id, "sizes": []}         # identical to a location with no imagery
    try:
        rows = [(row["mosaic_id"], row.get("preview_path") or row.get("mosaic_path")) for source in ("historical", "live") for row in catalog_mosaics(source, location_id)]
        if not rows:
            require_db()
            with connect_duckdb(read_only=True) as conn:
                rows = conn.execute("SELECT mosaic_id, mosaic_path FROM mosaics WHERE location_id = ?", (location_id,)).fetchall()

        cache = _load_dimensions_cache()
        dirty = False
        groups: dict[tuple[int, int], list[int]] = {}
        for mosaic_id, mosaic_path in rows:
            sid = str(mosaic_id)
            dims = cache.get(sid)
            if dims is None:
                resolved = read_png_dimensions(mosaic_path)
                if resolved is None:
                    continue
                dims = list(resolved)
                cache[sid] = dims
                dirty = True
            if len(dims) != 2 or not all(isinstance(value, int) and value > 0 for value in dims):
                continue
            groups.setdefault((dims[0], dims[1]), []).append(mosaic_id)

        if dirty:
            _save_dimensions_cache()

        return {
            "location_id": location_id,
            "sizes": [
                {
                    "width": width,
                    "height": height,
                    "label": f"{width}x{height}",
                    "count": len(ids),
                    "mosaic_ids": [_public_mosaic_id(mosaic_id) for mosaic_id in ids],
                }
                for (width, height), ids in sorted(groups.items(), key=lambda item: -len(item[1]))
            ],
        }
    except NotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/cog/{mosaic_id}")
def get_mosaic_cog(mosaic_id: int) -> FileResponse:
    """Compatibility alias for clients that still request the old COG path.

    The service no longer generates or serves COGs for Planet mosaics. Return
    the catalogued PNG instead so stale browser bundles fail soft while the
    current timeline/review path uses ``/mosaics/image`` directly.
    """
    try:
        return get_mosaic_image(mosaic_id)
    except HTTPException:
        # Preserve the precise 404 returned for a removed/stale catalog ID.
        # Without this, the nested route exception was caught by the generic
        # handler below and incorrectly surfaced as a 503.
        raise
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except NotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except DependencyError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        # Do not leak raster/SMB/warehouse implementation errors as an opaque
        # 500 to the timeline.  The UI can keep the rest of the timeline and
        # show a recoverable unavailable-tile state instead.
        logger.exception("Could not serve mosaic COG %s", mosaic_id)
        raise HTTPException(status_code=503, detail="Mosaic COG is temporarily unavailable") from exc


@router.get("/image/{mosaic_id}")
def get_mosaic_image(mosaic_id: int, max: int | None = Query(None, ge=64, le=4096, description="Longer side in pixels: send a smaller cached copy")) -> FileResponse:
    """Serve the catalogued mosaic preview as one georeferenced image.

    The browser timeline/review renderer uses this endpoint with a MapLibre
    image source. It avoids client-side COG byte-range/tile reads while still
    using the exact mosaic and footprint recorded in the catalog.
    """
    try:
        row = catalog_mosaic(mosaic_id)
        source = (row.get("preview_path") or row.get("mosaic_path")) if row else None
        if not source:
            # Negative IDs are the live catalog's stable IDs. Do not fall
            # through to the legacy warehouse when a live row was removed or
            # its file is no longer present; that fallback produced a 503
            # while trying to resolve a nonexistent live image.
            if mosaic_id < 0:
                raise ValueError(f"No live mosaic with id {mosaic_id}")
            source = get_mosaic_path(mosaic_id)
        candidate = str(source)
        filename = candidate.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
        if not filename.lower().endswith((".png", ".jpg", ".jpeg")):
            candidate = candidate.rsplit(".", 1)[0] + ".png" if "." in filename else candidate
        image_path = resolve_png(candidate)
        if max is not None:                          # a smaller copy (made once, cached): for a small frame, or something to show before the full picture arrives
            from geoint.modules.imagery.mosaics import preview

            image_path = preview.preview(image_path, max)
        return FileResponse(
            image_path,
            media_type="image/webp" if image_path.suffix.lower() == ".webp" else "image/png",
            # Live mosaics can be normalized in place when a legacy grid is
            # repaired. Revalidate the stable mosaic URL so the browser never
            # keeps the pre-repair footprint for a full day.
            headers={"Cache-Control": "public, max-age=0, must-revalidate"},
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except NotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Could not serve mosaic image %s", mosaic_id)
        raise HTTPException(status_code=503, detail="Mosaic image is temporarily unavailable") from exc


@router.get("/tiles/{mosaic_id}/info")
def get_mosaic_tile_info(mosaic_id: int) -> Dict[str, Any]:
    """How to show this mosaic as map tiles: ``source`` is ``tiles`` (the date's original tiles), ``cut`` (tiles saved from the stitched mosaic) or ``none`` (use
    ``/mosaics/image`` instead). Also gives the tile URL template (versioned, so tiles can be cached for good), the zoom range and the footprint."""
    from geoint.modules.imagery.mosaics import tiles

    result = tiles.info(mosaic_id)
    if result.get("source") != "none":
        result = {**result, "url": f"/mosaics/tiles/{mosaic_id}/{{z}}/{{x}}/{{y}}?v={result['key']}"}
    return result


@router.get("/tiles/{mosaic_id}/{z}/{x}/{y}")
def get_mosaic_tile(mosaic_id: int, z: int, x: int, y: int) -> Response:
    """One 256 px tile of a mosaic. An empty cell is a transparent tile (never an error), so the map never shows a failed request."""
    from geoint.modules.imagery.mosaics import tiles

    # The key in ``?v=`` changes with the source files, so a tile can be kept by the browser for good.
    headers = {"Cache-Control": "public, max-age=31536000, immutable"}
    try:
        path, data, _key = tiles.get_tile(mosaic_id, z, x, y)
    except Exception:  # noqa: BLE001 - a tile that cannot be made is shown empty, and the cause is logged
        logger.exception("Could not serve tile %s/%s/%s of mosaic %s", z, x, y, mosaic_id)
        return Response(tiles.TRANSPARENT, media_type="image/png", headers={"Cache-Control": "no-store"})
    if path is not None:
        return FileResponse(path, media_type="image/png", headers=headers)
    return Response(data or tiles.TRANSPARENT, media_type="image/png", headers=headers)


@router.get("/bbox/{mosaic_id}")
def get_mosaic_bbox(mosaic_id: int) -> Dict[str, Any]:
    """Return a PNG footprint from its PGW without generating a COG."""
    try:
        row = catalog_mosaic(mosaic_id)
        if row is None:
            raise ValueError(f"No mosaic with id {mosaic_id}")
        image_source = row.get("preview_path") or row.get("mosaic_path")
        if not image_source:
            raise ValueError(f"Mosaic image is unavailable for id {mosaic_id}")
        dimensions = read_png_dimensions(image_source)
        if not dimensions:
            raise ValueError(f"Mosaic image dimensions are unavailable for id {mosaic_id}")
        width, height = dimensions
        world_value = row.get("worldfile_path")
        world_path = Path(str(world_value or "")) if world_value else Path(str(image_source)).with_suffix(".pgw")
        if not world_path.is_file():
            try:
                from geoint.modules.imagery.mosaics.builder import unc_to_mount_path
                world_path = unc_to_mount_path(str(world_value or world_path))
            except Exception:
                pass
        tile_bounds = _tile_filename_bounds(str(image_source), int(row.get("zoom_level") or 15))
        points: list[tuple[float, float]]
        try:
            values = [float(line.strip()) for line in world_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            if len(values) < 6:
                raise ValueError("fewer than six world-file values")
            a, d, b, e, c, f = values[:6]
            # PGW C/F identify pixel centres; bounds use outer pixel edges.
            points = [
                (c - 0.5 * a - 0.5 * b, f - 0.5 * d - 0.5 * e),
                (c + (width - 0.5) * a - 0.5 * b, f + (width - 0.5) * d - 0.5 * e),
                (c + (width - 0.5) * a + (height - 0.5) * b, f + (width - 0.5) * d + (height - 0.5) * e),
                (c - 0.5 * a + (height - 0.5) * b, f - 0.5 * d + (height - 0.5) * e),
            ]
            # A valid PGW is the georeferencing contract for the stitched
            # raster. Tile filenames describe source coverage only; they do
            # not describe transparent padding, normalization offsets, or a
            # partially covered canvas. Replacing PGW bounds with the tile
            # footprint stretches and shifts padded deep-link mosaics.
            if tile_bounds:
                pgw_bounds = (
                    min(point[0] for point in points),
                    min(point[1] for point in points),
                    max(point[0] for point in points),
                    max(point[1] for point in points),
                )
                if max(abs(left - right) for left, right in zip(pgw_bounds, tile_bounds)) > 1e-7:
                    logger.info(
                        "Mosaic %s PGW footprint differs from source tile coverage; keeping PGW",
                        mosaic_id,
                    )
        except (OSError, ValueError, TypeError):
            if not tile_bounds:
                raise ValueError(f"Mosaic world file is invalid for id {mosaic_id}")
            logger.warning("Mosaic %s PGW unavailable; using XYZ tile-derived bounds", mosaic_id)
            points = _bbox_corners(tile_bounds)
        west = min(point[0] for point in points)
        south = min(point[1] for point in points)
        east = max(point[0] for point in points)
        north = max(point[1] for point in points)
        # Keep the exact affine footprint as well as the compatibility bbox.
        # MapLibre image sources need corners in TL, TR, BR, BL order.  The
        # axis-aligned bbox is still useful for camera framing, but using it
        # to place two mosaics with different extents was the cause of linked
        # before/after reviews being visibly shifted.
        return {
            "mosaic_id": _public_mosaic_id(mosaic_id),
            "west": west,
            "south": south,
            "east": east,
            "north": north,
            "corners": [[point[0], point[1]] for point in points],
        }
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except NotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except DependencyError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("Could not read PNG/PGW bounds for mosaic %s: %s", mosaic_id, exc)
        raise HTTPException(status_code=503, detail="Mosaic bounds are temporarily unavailable") from exc
