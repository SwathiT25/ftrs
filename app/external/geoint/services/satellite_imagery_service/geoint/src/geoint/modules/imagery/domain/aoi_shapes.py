"""Areas of interest that are polygons: reading them from files, cleaning and limiting them, and planning the tiles that cover them.

A monitored place has always been a point and a radius. A polygon place keeps its real shape (``monitoring_location_aois.aoi_geojson``, ``geometry_type = 'polygon'``);
the other columns stay meaningful so everything that only knows a circle keeps working:

* ``center_lat / center_lon``  a point inside the polygon (its representative point),
* ``radius_m``                  the radius of the circle with the same AREA (so ``pi * r^2`` is the polygon's area wherever a circle's area is used).

What is downloaded is the tile rectangle around the polygon's bounding box (``tiles_for_polygon``), as the tight grid does for a circle; results are clipped to the
polygon (``clip.py``).

Reading files is defensive: size, count and zip-member limits, no path tricks, and nothing but polygons is accepted. Everything a person can fix raises ``ShapeError``
with a plain message and a stable code.
"""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Sequence

from shapely.geometry import MultiPolygon, Polygon, mapping, shape
from shapely.geometry.base import BaseGeometry
from shapely.validation import make_valid

GEOJSON_SUFFIXES = {".geojson", ".json"}
SHAPEFILE_PARTS = {".shp", ".shx", ".dbf", ".prj", ".cpg"}
MAX_UPLOAD_BYTES = 30 * 1024 * 1024
MAX_ZIP_UNCOMPRESSED = 120 * 1024 * 1024
MAX_ZIP_MEMBERS = 40
MAX_FEATURES = 200
MAX_VERTICES = 2000


class ShapeError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _env_float(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.environ.get(name, default)))
    except ValueError:
        return default


def max_area_km2() -> float:
    # Medium-resolution areas are much larger than a hand-drawn field: a border
    # corridor or a region can be a few thousand km2. Keep a generous cap here
    # and let the download quota (not the shape) limit how much is acquired.
    return _env_float("FORTRESS_AOI_MAX_KM2", 2500.0)


def min_area_m2() -> float:
    return _env_float("FORTRESS_AOI_MIN_M2", 10_000.0)


def max_tiles() -> int:
    return int(_env_float("FORTRESS_AOI_MAX_TILES", 2500))


# ----------------------------------------------------------------------------------------------------------------------------------
# geometry
# ----------------------------------------------------------------------------------------------------------------------------------
def _vertices(poly: Polygon) -> int:
    return len(poly.exterior.coords) + sum(len(r.coords) for r in poly.interiors)


def geodesic_area_m2(geom: BaseGeometry) -> float:
    """Area on the WGS84 ellipsoid in square metres. Holes are subtracted, whatever way the rings are wound."""
    from pyproj import Geod

    geod = Geod(ellps="WGS84")
    parts = list(geom.geoms) if geom.geom_type == "MultiPolygon" else [geom]
    total = 0.0
    for part in parts:
        if part.geom_type != "Polygon" or part.is_empty:
            continue
        outer, _ = geod.geometry_area_perimeter(Polygon(part.exterior))
        holes = sum(abs(geod.geometry_area_perimeter(Polygon(ring))[0]) for ring in part.interiors)
        total += abs(float(outer)) - holes
    return total


def clean_polygon(geom: BaseGeometry) -> Polygon:
    """One valid polygon (holes kept) in WGS84, 2-D, with a bounded number of vertices. Raises ``ShapeError`` for anything else."""
    from shapely import force_2d

    if geom is None or geom.is_empty:
        raise ShapeError("empty_shape", "The shape is empty.")
    geom = force_2d(geom)
    if geom.geom_type == "MultiPolygon" and len(geom.geoms) > 1:
        raise ShapeError("multipart", f"The shape has {len(geom.geoms)} separate parts. A place is one connected area; upload the parts as separate shapes.")
    if geom.geom_type == "MultiPolygon":
        geom = geom.geoms[0]
    if geom.geom_type != "Polygon":
        raise ShapeError("not_polygon", f"Only polygons can be monitored (this shape is a {geom.geom_type}).")
    if not geom.is_valid:
        geom = make_valid(geom)
        polys = [g for g in getattr(geom, "geoms", [geom]) if g.geom_type == "Polygon" and not g.is_empty]
        if not polys:
            raise ShapeError("invalid_shape", "The shape crosses itself and could not be repaired. Redraw it without crossing lines.")
        geom = max(polys, key=lambda g: g.area)                          # a bow-tie becomes its larger half
    if _vertices(geom) > 500:
        geom = geom.simplify(1e-5, preserve_topology=True)               # about a metre: invisible on a picture, keeps the file small
    if _vertices(geom) > MAX_VERTICES:
        geom = geom.simplify(5e-5, preserve_topology=True)
    if _vertices(geom) > MAX_VERTICES or geom.is_empty or not geom.is_valid:
        raise ShapeError("too_detailed", f"The shape has more than {MAX_VERTICES} corners. Simplify it first.")
    return geom


def tiles_for_polygon(poly: Polygon, zoom: int) -> tuple[Polygon, list[tuple[int, int]]]:
    """The tight tile rectangle around the polygon's bounding box: (that rectangle as a polygon, its tiles), like ``tight_tiles_around_circle`` for a circle."""
    from geoint.modules.imagery.infrastructure.planet_adapter import _xtile, _ytile, tile_bbox

    west, south, east, north = poly.bounds
    n = 2**zoom
    min_x, max_x = _xtile(west, zoom), _xtile(east, zoom)
    min_y, max_y = _ytile(north, zoom), _ytile(south, zoom)
    if min_x < 0 or min_y < 0 or max_x >= n or max_y >= n:
        raise ShapeError("map_edge", "The area crosses the edge of the world map at this zoom.")
    tiles = [(x, y) for y in range(min_y, max_y + 1) for x in range(min_x, max_x + 1)]
    w, _, _, no = tile_bbox(min_x, min_y, zoom)
    _, s, e, _ = tile_bbox(max_x, max_y, zoom)
    return Polygon([(w, no), (e, no), (e, s), (w, s), (w, no)]), tiles


def facts(poly: Polygon, zoom: int = 15) -> dict[str, Any]:
    """What the screens and the database need to know about a clean polygon."""
    point = poly.representative_point()
    area = geodesic_area_m2(poly)
    west, south, east, north = poly.bounds
    return {
        "center_lat": float(point.y), "center_lon": float(point.x), "bounds": [west, south, east, north],
        "area_m2": area, "area_km2": round(area / 1e6, 4), "radius_m": round(math.sqrt(area / math.pi), 2), "vertices": _vertices(poly),
        "tile_count": len(tiles_for_polygon(poly, zoom)[1]), "zoom": zoom,
    }


def validate_polygon(geom: BaseGeometry, zoom: int = 15) -> tuple[Polygon, dict[str, Any]]:
    """Clean the shape and apply the limits (area, tiles, latitude). Returns (polygon, facts)."""
    poly = clean_polygon(geom)
    west, south, east, north = poly.bounds
    if not (-180.0 <= west and east <= 180.0 and -85.0 <= south and north <= 85.0):
        raise ShapeError("bad_position", "The shape is outside the world map (longitude -180..180, latitude -85..85). Check the coordinate system.")
    if east - west > 180.0:
        raise ShapeError("antimeridian", "The shape crosses the date line. Split it into two shapes.")
    info = facts(poly, zoom)
    if info["area_m2"] < min_area_m2():
        raise ShapeError("too_small", f"The area is {info['area_m2']:.0f} m2; the smallest allowed is {min_area_m2():.0f} m2 (about {math.sqrt(min_area_m2()):.0f} m by {math.sqrt(min_area_m2()):.0f} m).")
    if info["area_km2"] > max_area_km2():
        raise ShapeError("too_large", f"The area is {info['area_km2']:.1f} km2; the largest allowed is {max_area_km2():.0f} km2. Draw a smaller area or split it.")
    if info["tile_count"] > max_tiles():
        raise ShapeError("too_many_tiles", f"Covering this area takes {info['tile_count']} picture tiles; the limit is {max_tiles()}. Draw a smaller or more compact area.")
    return poly, info


def polygon_geojson(poly: Polygon) -> dict[str, Any]:
    return {"type": "Feature", "properties": {}, "geometry": mapping(poly)}


def polygon_from_geojson(value: Any) -> Polygon | None:
    """The polygon of a stored ``aoi_geojson`` (a Feature, or a bare geometry); ``None`` for a circle place (whose aoi_geojson is the circle polygon too, so callers
    must check ``geometry_type`` first)."""
    try:
        data = json.loads(value) if isinstance(value, str) else value
        geometry = data.get("geometry") if isinstance(data, dict) and data.get("type") == "Feature" else data
        geom = shape(geometry)
        return geom if geom.geom_type == "Polygon" else (geom.geoms[0] if geom.geom_type == "MultiPolygon" and len(geom.geoms) == 1 else None)
    except Exception:  # noqa: BLE001
        return None


# ----------------------------------------------------------------------------------------------------------------------------------
# reading files
# ----------------------------------------------------------------------------------------------------------------------------------
def _name_of(props: dict[str, Any] | None, fallback: str) -> str:
    for key in ("name", "Name", "NAME", "label", "Label", "title", "id", "ID", "Description"):
        value = (props or {}).get(key)
        if value not in (None, ""):
            return re.sub(r"\s+", " ", str(value)).strip()[:120]
    return fallback


def _to_wgs84(geometries: list[tuple[str, BaseGeometry]], crs: Any) -> list[tuple[str, BaseGeometry]]:
    if crs is None:
        return geometries
    from pyproj import CRS, Transformer
    from shapely.ops import transform

    try:
        source = CRS.from_user_input(crs)
    except Exception as exc:  # noqa: BLE001
        raise ShapeError("bad_crs", f"'{crs}' is not a coordinate system I know (try EPSG:4326 or EPSG:32643).") from exc
    if source.to_epsg() == 4326:
        return geometries
    tr = Transformer.from_crs(source, "EPSG:4326", always_xy=True).transform
    return [(name, transform(tr, geom)) for name, geom in geometries]


def _read_geojson(path: Path, crs_hint: str | None) -> list[tuple[str, BaseGeometry]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ShapeError("unreadable", f"{path.name} is not valid GeoJSON.") from exc
    kind = data.get("type") if isinstance(data, dict) else None
    if kind == "FeatureCollection":
        features = data.get("features") or []
    elif kind == "Feature":
        features = [data]
    elif kind in {"Polygon", "MultiPolygon"}:
        features = [{"type": "Feature", "properties": {}, "geometry": data}]
    else:
        raise ShapeError("unreadable", f"{path.name} is not a GeoJSON polygon, feature or feature collection.")
    if len(features) > MAX_FEATURES:
        raise ShapeError("too_many_shapes", f"{path.name} has {len(features)} shapes; at most {MAX_FEATURES} can be read at once.")
    out: list[tuple[str, BaseGeometry]] = []
    for index, feature in enumerate(features, start=1):
        geometry = (feature or {}).get("geometry")
        if not geometry:
            continue
        try:
            geom = shape(geometry)
        except Exception:  # noqa: BLE001
            continue
        out.append((_name_of((feature or {}).get("properties"), f"{path.stem} {index}"), geom))
    declared = (data.get("crs") or {}).get("properties", {}).get("name") if isinstance(data, dict) and isinstance(data.get("crs"), dict) else None
    return _to_wgs84(out, crs_hint or declared)


def _read_vector(path: Path, crs_hint: str | None) -> list[tuple[str, BaseGeometry]]:
    import geopandas as gpd

    try:
        frame = gpd.read_file(path)
    except Exception as exc:  # noqa: BLE001 - the driver's own message is not for people
        raise ShapeError("unreadable", f"{path.name} could not be read as a map file (Shapefile or KML).") from exc
    if len(frame) > MAX_FEATURES:
        raise ShapeError("too_many_shapes", f"{path.name} has {len(frame)} shapes; at most {MAX_FEATURES} can be read at once.")
    if frame.crs is None and not crs_hint and path.suffix.lower() != ".kml":
        raise ShapeError("needs_crs", f"{path.name} has no coordinate system (.prj file). Tell me the EPSG code (for example EPSG:32643).")
    names = [_name_of({k: row.get(k) for k in frame.columns if k != "geometry"}, f"{path.stem} {i}") for i, (_, row) in enumerate(frame.iterrows(), start=1)]
    pairs = [(n, g) for n, g in zip(names, frame.geometry) if g is not None]
    if crs_hint:
        return _to_wgs84(pairs, crs_hint)
    return _to_wgs84(pairs, frame.crs.to_string() if frame.crs is not None else None)


def _extract_zip(path: Path, folder: Path) -> list[Path]:
    """Unpack a zip safely: bounded members and size, no paths that leave the folder, only map-file parts."""
    try:
        archive = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise ShapeError("unreadable", f"{path.name} is not a valid zip file.") from exc
    with archive:
        members = [m for m in archive.infolist() if not m.is_dir()]
        if len(members) > MAX_ZIP_MEMBERS:
            raise ShapeError("zip_too_big", f"{path.name} holds {len(members)} files; at most {MAX_ZIP_MEMBERS} are read.")
        if sum(m.file_size for m in members) > MAX_ZIP_UNCOMPRESSED:
            raise ShapeError("zip_too_big", f"{path.name} unpacks to more than {MAX_ZIP_UNCOMPRESSED // (1024 * 1024)} MB.")
        written: list[Path] = []
        for member in members:
            name = Path(member.filename.replace("\\", "/"))
            if name.is_absolute() or ".." in name.parts or name.suffix.lower() not in SHAPEFILE_PARTS | {".kml"} | GEOJSON_SUFFIXES:
                continue                                                      # never written: not a map-file part, or a path that tries to leave the folder
            target = folder / f"{len(written)}_{name.name}"
            with archive.open(member) as source, target.open("wb") as out:
                out.write(source.read(MAX_ZIP_UNCOMPRESSED + 1))
            written.append(target)
        return written


def read_area_files(files: Sequence[tuple[str, Path]], crs_hint: str | None = None) -> list[dict[str, Any]]:
    """Every polygon found in the uploaded files (GeoJSON, KML, Shapefile parts or a zip of them), each with its name and, when it cannot be used, why.

    Returns ``[{"name", "geometry" (shapely, WGS84), "source", "error": None | {"code", "message"}}]``. A multi-part shape is split into one entry per part.
    """
    if not files:
        raise ShapeError("no_file", "Add a GeoJSON, KML or Shapefile (zipped, or its .shp/.shx/.dbf/.prj files together).")
    with tempfile.TemporaryDirectory(prefix="areas-") as tmp:
        folder = Path(tmp)
        candidates: list[tuple[str, Path]] = []
        for name, path in files:
            suffix = Path(name).suffix.lower()
            if path.stat().st_size > MAX_UPLOAD_BYTES:
                raise ShapeError("too_large", f"{name} is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
            if suffix == ".zip":
                candidates += [(p.name.split("_", 1)[-1], p) for p in _extract_zip(path, folder)]
            elif suffix in GEOJSON_SUFFIXES | {".kml"} | SHAPEFILE_PARTS:
                kept = folder / f"{len(candidates)}_{Path(name).name}"
                kept.write_bytes(path.read_bytes())
                candidates.append((Path(name).name, kept))
            else:
                raise ShapeError("bad_type", f"{name}: only GeoJSON, KML and Shapefile (zipped or as its parts) are accepted.")
        # a Shapefile needs its sibling parts side by side under the same stem: copy them next to each other
        shp_dir = folder / "shp"
        shp_dir.mkdir()
        shapefiles: list[Path] = []
        for name, path in candidates:
            if Path(name).suffix.lower() in SHAPEFILE_PARTS:
                dest = shp_dir / Path(name).name
                dest.write_bytes(path.read_bytes())
                if dest.suffix.lower() == ".shp":
                    shapefiles.append(dest)
        results: list[tuple[str, str, BaseGeometry]] = []
        for name, path in candidates:
            suffix = Path(name).suffix.lower()
            if suffix in GEOJSON_SUFFIXES:
                results += [(n, name, g) for n, g in _read_geojson(path, crs_hint)]
            elif suffix == ".kml":
                results += [(n, name, g) for n, g in _read_vector(path, crs_hint)]
        for shp in shapefiles:
            if not shp.with_suffix(".shx").exists() or not shp.with_suffix(".dbf").exists():
                raise ShapeError("incomplete_shapefile", f"{shp.name} needs its .shx and .dbf files too (and .prj for the coordinate system).")
            results += [(n, shp.name, g) for n, g in _read_vector(shp, crs_hint)]
        if not results:
            raise ShapeError("no_shape", "No shape was found in the file(s).")
        if len(results) > MAX_FEATURES:
            raise ShapeError("too_many_shapes", f"{len(results)} shapes found; at most {MAX_FEATURES} can be read at once.")
        out: list[dict[str, Any]] = []
        for name, source, geom in results:
            parts = list(geom.geoms) if geom.geom_type == "MultiPolygon" and len(geom.geoms) > 1 else [geom]
            for index, part in enumerate(parts, start=1):
                label = name if len(parts) == 1 else f"{name} {index}"
                if part.geom_type not in {"Polygon", "MultiPolygon"}:
                    out.append({"name": label, "geometry": None, "source": source, "error": {"code": "not_polygon", "message": f"Only polygons can be monitored (this is a {part.geom_type})."}})
                    continue
                out.append({"name": label, "geometry": part, "source": source, "error": None})
        return out
