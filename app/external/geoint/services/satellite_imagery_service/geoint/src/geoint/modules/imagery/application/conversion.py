"""Format conversion sidecar endpoints (GeoParquet and Cloud Optimized GeoTIFF)."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

from geoint.modules.imagery.infrastructure.runtime import RUNTIME_DISCOVERY_TIMEOUT_SECS, RUNTIME_SETUP_TIMEOUT_SECS, JobState, RuntimeBootstrapError, _clean_env, _runtime_cache_root, _runtime_setup_env, _subprocess_startup_kwargs, _utc_now, _uv_executable, _venv_python

logger = logging.getLogger(__name__)

CONVERSION_RUN_TIMEOUT_SECS = 3600
CONVERSION_PYTHON_VERSION = os.environ.get("GEOINT_CONVERSION_PYTHON_VERSION", "3.12")
# Whitespace-separated so a single requirement may carry a comma-joined version
# range (e.g. "duckdb>=1.1.0,<2.0.0") without being split into two tokens.
# rasterio + numpy already arrive transitively via rio-cogeo; they are listed
# explicitly so the Raster processing tools' dependency is intentional, and
# contourpy is added for the Contour tool.
CONVERSION_RUNTIME_PACKAGES = os.environ.get(
    "GEOINT_CONVERSION_PACKAGES",
    "duckdb>=1.1.0 rio-cogeo>=5.0.0 freestiler>=0.1.0 rasterio>=1.3.0 geopandas>=1.0 pyogrio>=0.7.2 numpy>=1.24 pillow>=10.0 contourpy>=1.2.0",
).split()

VECTOR_COMPRESSIONS = {"zstd", "snappy", "gzip", "lz4", "uncompressed"}
DEFAULT_VECTOR_COMPRESSION = "zstd"
DEFAULT_ROW_GROUP_SIZE = 30000

# Output extensions written through DuckDB's native Parquet writer (FORMAT
# PARQUET) rather than a GDAL driver.
PARQUET_OUTPUT_EXTENSIONS = {"parquet", "geoparquet"}

# Map an output file extension to the canonical GDAL driver that writes it. The
# *set* of usable drivers is not hardcoded here: the conversion script validates
# the chosen driver against ``ST_Drivers()`` at runtime, so whatever the
# installed DuckDB spatial build can create is supported. This map only resolves
# an extension to its driver name, since extensions and driver names differ.
VECTOR_OUTPUT_DRIVERS = {
    "geojson": "GeoJSON",
    "json": "GeoJSON",
    "geojsonl": "GeoJSONSeq",
    "geojsons": "GeoJSONSeq",
    "ndjson": "GeoJSONSeq",
    "fgb": "FlatGeobuf",
    "gpkg": "GPKG",
    "shp": "ESRI Shapefile",
    "zip": "ESRI Shapefile",
    "gml": "GML",
    "kml": "KML",
    "csv": "CSV",
    "sqlite": "SQLite",
    "db": "SQLite",
    "gmt": "OGR_GMT",
    "dxf": "DXF",
    "tab": "MapInfo File",
    "mif": "MapInfo File",
    "jml": "JML",
    "gpx": "GPX",
    # NOTE: directory-based formats (e.g. FileGDB `.gdb/`) are intentionally
    # excluded — `_validate_paths` treats inputs/outputs as files, and the
    # failure cleanup unlinks a single file, so a `.gdb` directory would break
    # both validation and cleanup. They need dedicated directory handling.
}

# These containers are raster or multidimensional data, even when their
# extension is accepted by GDAL. They must never enter an OGR/DuckDB ST_Read
# relation. Keep this explicit boundary here as a defence-in-depth check for
# API callers, background workers, and future frontend clients.
RASTER_OR_MULTIDIMENSIONAL_EXTENSIONS = (
    ".tif", ".tiff", ".cog", ".jpg", ".jpeg", ".png", ".gif", ".bmp",
    ".webp", ".avif", ".heif", ".heic", ".exr", ".jxl", ".jp2", ".j2k", ".j2c",
    ".jpc", ".img", ".hdr", ".dat", ".raw", ".bil", ".bip", ".bsq", ".asc", ".adf",
    ".grd", ".sdat", ".hgt", ".dem", ".dt0", ".dt1", ".dt2", ".vrt", ".grb", ".grib",
    ".grb2", ".grib2", ".fits", ".fit", ".fts", ".bag", ".ecw", ".sid", ".ntf",
    ".nitf", ".pix", ".mbtiles", ".kap", ".bsb", ".ers", ".kea", ".rst", ".rdc", ".map",
    ".nat", ".dim", ".til", ".bt", ".gtx", ".gxf", ".mem", ".gen", ".thf",
    ".nc", ".nc4", ".cdf", ".hdf", ".h4", ".h5", ".hdf5", ".he5", ".zarr",
)


# These extensions are intentionally ambiguous. A ZIP can contain a Shapefile,
# a raster, a SAFE product, or an arbitrary archive; XML can be GML, a GDAL
# metadata file, or a satellite product manifest. They must be probed by the
# installed drivers instead of being routed by suffix alone.
AMBIGUOUS_UPLOAD_EXTENSIONS = (".zip", ".xml", ".safe")

POINT_CLOUD_EXTENSIONS = (".las", ".laz", ".copc.laz", ".ept", ".ept.json")
MESH_EXTENSIONS = (".2dm", ".xmdf", ".mesh", ".slf", ".ser")


def _safe_upload_name(name: str, fallback: str = "upload.bin") -> str:
    """Return a basename safe to create below a per-upload scratch folder."""
    candidate = Path(name or fallback).name.replace("\x00", "")
    return candidate or fallback


def _zip_candidate(path: Path, destination: Path) -> Path | None:
    """Safely extract a geospatial member from an archive for driver probing."""
    try:
        with zipfile.ZipFile(path) as archive:
            members = [member for member in archive.infolist() if not member.is_dir()]
            if len(members) > 5000:
                raise ValueError("archive contains too many files")
            total_uncompressed = sum(member.file_size for member in members)
            if total_uncompressed > 2 * 1024 * 1024 * 1024:
                raise ValueError("archive expands beyond the 2 GiB safety limit")
            root = destination.resolve()
            for member in members:
                member_path = (destination / member.filename).resolve()
                if not member_path.is_relative_to(root):
                    raise ValueError("archive contains an unsafe path")
                mode = (member.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise ValueError("archive contains a symbolic link")
            destination.mkdir(parents=True, exist_ok=True)
            archive.extractall(destination)
    except (OSError, zipfile.BadZipFile, ValueError) as exc:
        logger.warning("Could not inspect uploaded archive %s: %s", path.name, exc)
        return None

    candidates = [candidate for candidate in destination.rglob("*") if candidate.is_file()]
    preferred = (
        ".shp", ".gpkg", ".fgb", ".geojson", ".json", ".parquet", ".geoparquet",
        ".tif", ".tiff", ".jp2", ".img", ".nc", ".hdf", ".h5", ".grib", ".grb",
        ".vrt", ".asc", ".dem", ".mbtiles", ".las", ".laz", ".copc.laz",
        ".xml", ".safe",
    )
    for suffix in preferred:
        match = next((candidate for candidate in candidates if candidate.name.lower().endswith(suffix)), None)
        if match is not None:
            return match
    return candidates[0] if len(candidates) == 1 else None


def _sublayer_label(uri: str, fallback: str) -> str:
    """Return a stable, user-facing label without exposing a local path."""
    raw = str(uri)
    if '":' in raw:
        raw = raw.rsplit('":', 1)[-1]
    raw = raw.lstrip("/")
    return raw.rsplit("/", 1)[-1] or fallback


def _sublayer_internal_path(uri: str) -> str:
    """Return a safe HDF/NetCDF subdataset path without local upload paths."""
    raw = str(uri)
    if '":' in raw:
        raw = raw.rsplit('":', 1)[-1]
    return raw.lstrip("/")


def _raster_sublayer_details(
    root_path: Path,
    root_dataset: Any,
    subdatasets: list[str],
) -> list[dict[str, Any]]:
    """Describe raster and multidimensional layers using provider metadata.

    GDAL exposes NetCDF/HDF/GRIB variables as subdataset URIs. Opening each
    URI here is intentionally read-only and gives the UI useful choices: name,
    dimensions, band count, CRS, bounds, and safe georeferencing state.
    """
    try:
        from rasterio.transform import Affine
    except Exception:
        Affine = None  # type: ignore[assignment]

    uris = subdatasets[:100] if subdatasets else [str(root_path)]
    details: list[dict[str, Any]] = []
    import rasterio

    for index, uri in enumerate(uris):
        detail: dict[str, Any] = {
            "id": f"layer-{index}",
            "index": index,
            "name": _sublayer_label(uri, root_path.stem),
            "description": _sublayer_label(uri, root_path.name),
            "internal_path": _sublayer_internal_path(uri),
            "kind": "raster",
            "reader": "GDAL/Rasterio",
            "driver": None,
            "width": None,
            "height": None,
            "count": None,
            "dtype": None,
            "nodata": None,
            "scale": None,
            "offset": None,
            "units": None,
            "crs": None,
            "bounds": None,
            "georeferenced": False,
            "error": None,
        }
        try:
            with rasterio.open(uri) as dataset:
                transform = getattr(dataset, "transform", None)
                has_transform = transform is not None and (
                    Affine is None or transform != Affine.identity()
                )
                detail.update(
                    driver=dataset.driver,
                    width=int(dataset.width),
                    height=int(dataset.height),
                    count=int(dataset.count),
                    dtype=str(dataset.dtypes[0]) if dataset.dtypes else None,
                    nodata=dataset.nodata,
                    scale=(dataset.scales[0] if dataset.scales else None),
                    offset=(dataset.offsets[0] if dataset.offsets else None),
                    units=(dataset.units[0] if dataset.units else None),
                    crs=dataset.crs.to_string() if dataset.crs else None,
                    bounds=list(dataset.bounds) if dataset.count else None,
                    georeferenced=bool(dataset.crs and has_transform),
                )
        except Exception as exc:
            detail["error"] = str(exc)[:240]
        details.append(detail)
    return details


def _probe_uploaded_dataset(primary: Path, scratch: Path) -> dict[str, Any]:
    """Classify an upload using signatures and the installed providers.

    The extension is only a routing hint. GDAL/Rasterio is tried first for
    raster and multidimensional containers; pyogrio/DuckDB then probes vector
    data. The returned path may point into an extracted archive so companion
    files remain beside the dataset during conversion.
    """
    probe_path = primary
    if primary.suffix.lower() == ".zip":
        extracted = _zip_candidate(primary, scratch / "archive")
        if extracted is not None:
            probe_path = extracted

    lower_name = probe_path.name.lower()
    if lower_name.endswith(".mbtiles"):
        try:
            import sqlite3

            connection = sqlite3.connect(f"file:{probe_path}?mode=ro", uri=True)
            try:
                metadata = dict(connection.execute("SELECT name, value FROM metadata").fetchall())
            finally:
                connection.close()
            tile_format = str(metadata.get("format", "")).strip().lower()
            if tile_format in {"pbf", "mvt", "application/vnd.mapbox-vector-tile"}:
                return {
                    "kind": "vector-tiles",
                    "path": str(probe_path),
                    "reader": "MBTiles/MVT native tile provider",
                    "format": tile_format,
                }
            return {
                "kind": "mbtiles",
                "path": str(probe_path),
                "reader": "GDAL MBTiles/raster tile mosaic",
                "format": tile_format or None,
            }
        except Exception as exc:
            raise HTTPException(
                status_code=415,
                detail=f"Could not inspect MBTiles metadata: {exc}",
            ) from exc
    if lower_name.endswith(POINT_CLOUD_EXTENSIONS):
        return {"kind": "point-cloud", "path": str(probe_path), "reader": "PDAL/native"}
    if lower_name.endswith(MESH_EXTENSIONS):
        return {"kind": "mesh", "path": str(probe_path), "reader": "MDAL/native"}

    try:
        import rasterio

        with rasterio.open(probe_path) as dataset:
            subdatasets = list(dataset.subdatasets or [])
            selected = subdatasets[0] if not dataset.count and subdatasets else str(probe_path)
            return {
                "kind": "raster" if not subdatasets else "multidimensional",
                "path": str(probe_path),
                "reader": "GDAL/Rasterio",
                "driver": dataset.driver,
                "width": dataset.width,
                "height": dataset.height,
                "count": dataset.count,
                "crs": dataset.crs.to_string() if dataset.crs else None,
                "bounds": list(dataset.bounds) if dataset.count else None,
                "subdatasets": subdatasets[:100],
                "selected_subdataset": selected,
                "sublayers": _raster_sublayer_details(probe_path, dataset, subdatasets),
            }
    except Exception as raster_error:
        raster_detail = str(raster_error)

    try:
        import pyogrio

        layers = pyogrio.list_layers(probe_path)
        if len(layers):
            layer_names = [str(row[0]) for row in layers[:100]]
            return {
                "kind": "vector",
                "path": str(probe_path),
                "reader": "GDAL/OGR",
                "layers": layer_names,
                "sublayers": [
                    {
                        "id": f"layer-{index}",
                        "index": index,
                        "name": name,
                        "description": name,
                        "kind": "vector",
                        "reader": "GDAL/OGR",
                    }
                    for index, name in enumerate(layer_names)
                ],
            }
    except Exception:
        pass

    try:
        import duckdb

        connection = duckdb.connect(":memory:")
        try:
            connection.execute("INSTALL spatial; LOAD spatial;")
            escaped = str(probe_path).replace("'", "''")
            connection.execute(f"DESCRIBE SELECT * FROM ST_Read('{escaped}') LIMIT 0")
        finally:
            connection.close()
        return {"kind": "vector", "path": str(probe_path), "reader": "DuckDB Spatial"}
    except Exception:
        pass

    raise HTTPException(
        status_code=415,
        detail=(
            f"Could not identify '{primary.name}' with the installed GDAL/OGR providers. "
            f"Raster probe: {raster_detail[:240]}"
        ),
    )


def _is_raster_or_multidimensional_input(path: str) -> bool:
    return path.lower().endswith(RASTER_OR_MULTIDIMENSIONAL_EXTENSIONS)


def _raster_vector_boundary_error(path: str) -> str:
    return (
        f'"{Path(path).name}" is a raster or multidimensional dataset. '
        "Vector conversion uses DuckDB ST_Read only for vector formats. "
        "Use /conversion/raster-to-cog or /conversion/raster-quick-add "
        "so GDAL/rasterio can select the correct bands or subdataset."
    )


def _output_extension(path: str) -> str:
    """Return the lowercased file extension (without the dot) of a path."""
    name = Path(path).name
    index = name.rfind(".")
    return name[index + 1 :].lower() if index >= 0 else ""


COG_COMPRESSIONS = {"deflate", "zstd", "lzw", "webp", "jpeg", "packbits", "raw"}
DEFAULT_COG_COMPRESSION = "deflate"

_RESULT_MARKER = "__GEOINT_CONVERSION_RESULT__"

# Single source of truth for the Shapefile field-warning helper. Each conversion
# script is a self-contained subprocess source string and cannot import from the
# module, so this definition is interpolated into both _VECTOR_SCRIPT and
# _VECTOR_TO_VECTOR_SCRIPT via the `{shapefile_field_warnings}` token (the
# scripts use `.replace`, not f-strings, so the literal `{}` inside are safe).
_SHAPEFILE_FIELD_WARNINGS_FN = """
def shapefile_field_warnings(column_names):
    # The Shapefile format caps field names at 10 characters and silently
    # truncates longer ones, which can also collapse distinct fields into one
    # name. Surface both so attribute renames/merges on write are not a surprise.
    long_names = [name for name in column_names if len(name) > 10]
    messages = []
    if long_names:
        messages.append(
            "Shapefile truncates field names to 10 characters: "
            + ", ".join(long_names)
        )
    truncated = {}
    for name in column_names:
        truncated.setdefault(name[:10].lower(), []).append(name)
    collisions = [group for group in truncated.values() if len(group) > 1]
    if collisions:
        messages.append(
            "Truncating to 10 characters produces duplicate field names: "
            + "; ".join(", ".join(group) for group in collisions)
        )
    return messages
"""

# Optional allowlist of directories that conversion inputs/outputs must live
# under, set via GEOINT_CONVERSION_ROOTS (os.pathsep-separated). Unset means
# no restriction (the default for the desktop app, where paths are the user's
# own filesystem). The bundled Docker image sets this so the sidecar — which is
# reachable same-origin through the nginx proxy — cannot read or overwrite
# arbitrary container paths.
_CONVERSION_ROOTS = [
    str(Path(root).expanduser().resolve())
    for root in os.environ.get("GEOINT_CONVERSION_ROOTS", "").split(os.pathsep)
    if root.strip()
]

_JOBS: dict[str, JobState] = {}
_JOBS_LOCK = threading.Lock()
_RUNTIME_SETUP_LOCK = threading.Lock()
MAX_RETAINED_JOBS = 100


class VectorToVectorRequest(BaseModel):
    """Request body for a generic vector-to-vector conversion.

    The input and output formats are inferred from the file extensions, so a
    single endpoint covers every vector format DuckDB's spatial extension can
    read and write — no per-format request type or hardcoded format list.

    ``input_layer`` selects one layer of a multi-layer dataset (a File
    Geodatabase or GeoPackage); ``target_srs`` reprojects the geometry to the
    given CRS (e.g. ``EPSG:4326``) before writing. ``source_srs`` declares the
    CRS to reproject *from* when set, overriding (or standing in for) the CRS
    the dataset itself declares — for layers whose spatial reference GDAL
    cannot resolve to an authority code.
    """

    input_path: str
    output_path: str
    input_layer: str | None = None
    target_srs: str | None = None
    source_srs: str | None = None


class VectorLayersRequest(BaseModel):
    """Request body for listing the layers of a multi-layer vector dataset."""

    input_path: str


class VectorToGeoParquetRequest(BaseModel):
    """Request body for a vector to GeoParquet conversion."""

    input_path: str
    output_path: str
    compression: str = DEFAULT_VECTOR_COMPRESSION
    row_group_size: int = DEFAULT_ROW_GROUP_SIZE


class VectorToFlatGeobufRequest(BaseModel):
    """Request body for a vector to FlatGeobuf conversion."""

    input_path: str
    output_path: str


class VectorToShapefileRequest(BaseModel):
    """Request body for a vector to zipped Shapefile conversion."""

    input_path: str
    output_path: str


class VectorToGeoPackageRequest(BaseModel):
    """Request body for a vector to GeoPackage conversion."""

    input_path: str
    output_path: str


class CsvToGeoParquetRequest(BaseModel):
    """Request body for a CSV (with lon/lat columns) to GeoParquet conversion."""

    input_path: str
    output_path: str
    lon_column: str
    lat_column: str
    compression: str = DEFAULT_VECTOR_COMPRESSION
    row_group_size: int = DEFAULT_ROW_GROUP_SIZE


class VectorToPmtilesRequest(BaseModel):
    """Request body for a vector to PMTiles conversion."""

    input_path: str
    output_path: str
    layer_name: str = "data"
    min_zoom: int = 0
    max_zoom: int = 14


class RasterToCogRequest(BaseModel):
    """Request body for a raster to Cloud Optimized GeoTIFF conversion.

    ``subdataset`` is optional because NetCDF/HDF/GRIB containers can expose
    several internal datasets. When omitted, the conversion worker selects the
    first readable subdataset when the top-level container has no raster bands.
    """

    input_path: str
    output_path: str
    compression: str = DEFAULT_COG_COMPRESSION
    subdataset: str | None = None


# Hilbert-sorting the rows before writing produces spatially clustered output
# (row groups for Parquet, the packed R-tree for FlatGeobuf) so range requests
# stay local. The geometry column is rebuilt from WKB or from CSV lon/lat
# columns when needed so ST_Hilbert and the writer both receive a GEOMETRY
# column. `output_format` selects the Parquet or FlatGeobuf writer.
_VECTOR_SCRIPT = """
import glob, json, os, shutil, sys, tempfile, zipfile

import duckdb
gdal_data = None
try:
    import pyogrio
    gdal_data = os.path.join(os.path.dirname(pyogrio.__file__), "gdal_data")
except ImportError:
    try:
        import rasterio
        gdal_data = os.path.join(os.path.dirname(rasterio.__file__), "gdal_data")
    except ImportError:
        pass
if gdal_data:
    os.environ.setdefault("GDAL_DATA", gdal_data)

params = json.loads(sys.argv[1])
input_path = params["input_path"]
output_path = params["output_path"]
output_format = params.get("output_format", "parquet")
source_kind = params.get("source_kind", "auto")
compression = params.get("compression", "zstd")
row_group_size = int(params.get("row_group_size", 30000))

if source_kind != "csv" and input_path.lower().endswith((
    ".tif", ".tiff", ".cog", ".img", ".vrt", ".asc", ".grd", ".grb",
    ".grib", ".hgt", ".dt0", ".dt1", ".dt2", ".nc", ".nc4", ".cdf",
    ".hdf", ".h4", ".h5", ".hdf5", ".he5", ".zarr", ".fits", ".fit",
)):
    raise SystemExit(
        f"{os.path.basename(input_path)} is raster or multidimensional data; "
        "use the GDAL/rasterio raster-to-COG path instead of ST_Read."
    )

def quote(value):
    return "'" + str(value).replace("'", "''") + "'"

def quote_ident(value):
    return '"' + str(value).replace('"', '""') + '"'

con = duckdb.connect()
con.execute("INSTALL spatial; LOAD spatial;")

if source_kind == "csv":
    lon = params["lon_column"]
    lat = params["lat_column"]
    relation = f"read_csv_auto({quote(input_path)}, header=true)"
    geometry_column = "geometry"
    quoted_geometry = quote_ident(geometry_column)
    point = (
        f"ST_Point(CAST({quote_ident(lon)} AS DOUBLE), "
        f"CAST({quote_ident(lat)} AS DOUBLE))"
    )
    source = f"SELECT *, {point} AS {quoted_geometry} FROM {relation}"
    # CSV lon/lat are WGS84. DuckDB has no ST_SetSRID, but the GeoParquet spec
    # treats an absent CRS as OGC:CRS84 (WGS84 lon/lat), so the Parquet output
    # is correct. output_srs only tags the FlatGeobuf writer below.
    output_srs = "EPSG:4326"
else:
    if input_path.lower().endswith((".parquet", ".geoparquet")):
        relation = f"read_parquet({quote(input_path)})"
    else:
        relation = f"ST_Read({quote(input_path)})"

    columns = con.execute(f"DESCRIBE SELECT * FROM {relation}").fetchall()
    # DuckDB Spatial reports CRS-annotated geometry types such as
    # GEOMETRY('EPSG:4326'), so match on the prefix rather than equality.
    def is_geometry_type(column_type):
        return str(column_type).upper().startswith("GEOMETRY")

    geometry_column = None
    geometry_is_native = True
    for name, column_type, *_ in columns:
        if is_geometry_type(column_type):
            geometry_column = name
            break
    if geometry_column is None:
        # Plain Parquet may carry geometry as a WKB blob; rebuild it as GEOMETRY.
        for name, column_type, *_ in columns:
            if name.lower() in {"geometry", "geom", "wkb_geometry"}:
                geometry_column, geometry_is_native = name, False
                break
    if geometry_column is None:
        raise SystemExit("No geometry column found in the input dataset.")

    quoted_geometry = quote_ident(geometry_column)
    geometry_expr = quoted_geometry if geometry_is_native else f"ST_GeomFromWKB({quoted_geometry})"
    selected_columns = []
    for name, *_ in columns:
        if name.lower() == "ogc_fid":
            continue
        if name == geometry_column:
            selected_columns.append(f"{geometry_expr} AS {quoted_geometry}")
        else:
            selected_columns.append(quote_ident(name))
    source = f"SELECT {', '.join(selected_columns)} FROM {relation}"
    # GeoJSON is WGS84 by spec (RFC 7946) but carries no CRS on the GEOMETRY
    # column, so a GDAL writer would emit no .prj/SRS; tag it explicitly. Other
    # formats keep the CRS embedded in their geometry and need no override.
    if input_path.lower().endswith((".geojson", ".json")):
        output_srs = "EPSG:4326"
    else:
        output_srs = None

# GDAL-backed writers share a single COPY path; the SRS clause tags the output
# CRS (CSV lon/lat are WGS84; other sources keep the geometry's embedded CRS).
GDAL_DRIVERS = {
    "flatgeobuf": "FlatGeobuf",
    "geopackage": "GPKG",
    "shapefile": "ESRI Shapefile",
}

{shapefile_field_warnings}

if output_format in GDAL_DRIVERS:
    srs_clause = f", SRS {quote(output_srs)}" if output_srs else ""
    to_clause = f"(FORMAT GDAL, DRIVER '{GDAL_DRIVERS[output_format]}'{srs_clause})"
else:
    to_clause = (
        f"(FORMAT PARQUET, COMPRESSION {quote(compression)}, "
        f"ROW_GROUP_SIZE {row_group_size})"
    )

# DuckDB advertises FlatGeobuf as creatable, but its bundled GDAL writer
# returns EACCES even for a writable path in the current 1.5.x runtime. The
# pyogrio/GDAL writer shipped with this service succeeds and still produces a
# standards-compliant FlatGeobuf with its spatial index, so use it only for
# this affected output format. The source is first materialized through the
# same DuckDB projection above, preserving all input routing and OGC_FID
# filtering.
if output_format == "flatgeobuf":
    import geopandas as gpd
    import pyogrio

    fallback_dir = tempfile.mkdtemp(prefix="geoint-flatgeobuf-")
    fallback_geojson = os.path.join(fallback_dir, "source.geojson")
    try:
        srs_clause = f", SRS {quote(output_srs)}" if output_srs else ""
        con.execute(
            f"COPY ({source}) TO {quote(fallback_geojson)} "
            f"(FORMAT GDAL, DRIVER 'GeoJSON'{srs_clause});"
        )
        frame = gpd.read_file(fallback_geojson)
        pyogrio.write_dataframe(
            frame,
            output_path,
            driver="FlatGeobuf",
            layer=os.path.splitext(os.path.basename(output_path))[0] or "layer",
        )
        count = len(frame)
    finally:
        shutil.rmtree(fallback_dir, ignore_errors=True)
    print(f"Wrote {count} features to {output_path} using pyogrio FlatGeobuf fallback")
    print(
        "{marker}"
        + json.dumps(
            {
                "feature_count": count,
                "geometry_column": geometry_column,
                "output_path": output_path,
                "warnings": [],
            }
        )
    )
    raise SystemExit(0)

warnings = []
tmp_dir = None
if output_format == "shapefile":
    # source_kind for shapefile output is always "auto", so `columns` (from the
    # DESCRIBE above) is defined here.
    warnings = shapefile_field_warnings(
        [name for name, *_ in columns if name != geometry_column]
    )
    for message in warnings:
        print(f"Warning: {message}")
    # The Shapefile driver writes a .shp plus .shx/.dbf/.prj/.cpg sidecars, so
    # write into a temp directory and zip them into the requested output path.
    tmp_dir = tempfile.mkdtemp(prefix="geoint-shapefile-")
    stem = os.path.splitext(os.path.basename(output_path))[0] or "layer"
    copy_target = os.path.join(tmp_dir, stem + ".shp")
else:
    copy_target = output_path

print(f"Converting {input_path} -> {output_path} ({output_format})")

try:
    # COPY returns the number of rows written, so the feature count comes for
    # free rather than costing a second full scan of the dataset.
    copy_result = con.execute(
        f\"\"\"
        COPY (
          WITH src AS ({source}),
          b AS (SELECT ST_Extent(ST_Extent_Agg({quoted_geometry})) AS box FROM src)
          SELECT * FROM src
          ORDER BY ST_Hilbert({quoted_geometry}, (SELECT box FROM b))
        ) TO {quote(copy_target)} {to_clause};
        \"\"\"
    ).fetchone()
    count = copy_result[0] if copy_result else None
    if output_format == "shapefile":
        with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for sidecar in sorted(glob.glob(os.path.join(tmp_dir, stem + ".*"))):
                archive.write(sidecar, os.path.basename(sidecar))
finally:
    if tmp_dir:
        shutil.rmtree(tmp_dir, ignore_errors=True)

print(f"Wrote {count} Hilbert-sorted features to {output_path}")
print(
    "{marker}"
    + json.dumps(
        {
            "feature_count": count,
            "geometry_column": geometry_column,
            "output_path": output_path,
            "warnings": warnings,
        }
    )
)
""".replace("{shapefile_field_warnings}", _SHAPEFILE_FIELD_WARNINGS_FN).replace(
    "{marker}", _RESULT_MARKER
)


# Generic vector-to-vector conversion. The input format is detected by ST_Read
# (or read_parquet) and the output format is whatever GDAL driver the caller
# resolved from the output extension. The driver is validated against
# ST_Drivers() so the supported set is exactly what this DuckDB spatial build
# can create, not a hardcoded list. Rows are Hilbert-sorted before writing for
# spatial locality, mirroring _VECTOR_SCRIPT.
_VECTOR_TO_VECTOR_SCRIPT = """
import glob, json, os, re, shutil, sys, tempfile, zipfile

import duckdb
gdal_data = None
try:
    import pyogrio
    gdal_data = os.path.join(os.path.dirname(pyogrio.__file__), "gdal_data")
except ImportError:
    try:
        import rasterio
        gdal_data = os.path.join(os.path.dirname(rasterio.__file__), "gdal_data")
    except ImportError:
        pass
if gdal_data:
    os.environ.setdefault("GDAL_DATA", gdal_data)

params = json.loads(sys.argv[1])
input_path = params["input_path"]
output_path = params["output_path"]
output_kind = params["output_kind"]  # "parquet" or "gdal"
output_driver = params.get("output_driver", "")
zip_shapefile = bool(params.get("zip_shapefile", False))
input_layer = params.get("input_layer") or None
target_srs = params.get("target_srs") or None
source_srs_override = params.get("source_srs") or None

if input_path.lower().endswith((
    ".tif", ".tiff", ".cog", ".img", ".vrt", ".asc", ".grd", ".grb",
    ".grib", ".hgt", ".dt0", ".dt1", ".dt2", ".nc", ".nc4", ".cdf",
    ".hdf", ".h4", ".h5", ".hdf5", ".he5", ".zarr", ".fits", ".fit",
)):
    raise SystemExit(
        f"{os.path.basename(input_path)} is raster or multidimensional data; "
        "use the GDAL/rasterio raster-to-COG path instead of ST_Read."
    )

def quote(value):
    return "'" + str(value).replace("'", "''") + "'"

def quote_ident(value):
    return '"' + str(value).replace('"', '""') + '"'

{shapefile_field_warnings}

con = duckdb.connect()
con.execute("INSTALL spatial; LOAD spatial;")

# Confirm the requested driver can actually be created by this spatial build so
# an unsupported format fails with a clear, listed error instead of a raw GDAL
# message. read_parquet output skips this (it is not a GDAL driver).
if output_kind == "gdal":
    creatable = {
        row[0]
        for row in con.execute(
            "SELECT short_name FROM ST_Drivers() WHERE can_create"
        ).fetchall()
    }
    if output_driver not in creatable:
        raise SystemExit(
            f"DuckDB spatial cannot write the '{output_driver}' driver in this "
            f"build. Creatable drivers: {', '.join(sorted(creatable))}"
        )

low = input_path.lower()
layer_arg = f", layer={quote(input_layer)}" if input_layer else ""
if low.endswith((".parquet", ".geoparquet")):
    relation = f"read_parquet({quote(input_path)})"
elif low.endswith(".zip"):
    # A zipped vector dataset (a zipped Shapefile or File Geodatabase) is read
    # through GDAL's /vsizip/ virtual filesystem; a bare path fails to open.
    relation = f"ST_Read({quote('/vsizip/' + input_path)}{layer_arg})"
else:
    # A bare path covers single files and directory datasets (a .gdb folder);
    # GDAL detects the format either way.
    relation = f"ST_Read({quote(input_path)}{layer_arg})"

columns = con.execute(f"DESCRIBE SELECT * FROM {relation}").fetchall()

def is_geometry_type(column_type):
    return str(column_type).upper().startswith("GEOMETRY")

geometry_column = None
geometry_is_native = True
for name, column_type, *_ in columns:
    if is_geometry_type(column_type):
        geometry_column = name
        break
if geometry_column is None:
    # Plain Parquet may carry geometry as a WKB blob; rebuild it as GEOMETRY.
    for name, column_type, *_ in columns:
        if name.lower() in {"geometry", "geom", "wkb_geometry"}:
            geometry_column, geometry_is_native = name, False
            break
if geometry_column is None:
    raise SystemExit("No geometry column found in the input dataset.")

quoted_geometry = quote_ident(geometry_column)
geometry_expr = quoted_geometry
if not geometry_is_native:
    geometry_expr = f"ST_GeomFromWKB({geometry_expr})"

is_geojson_input = low.endswith(
    (".geojson", ".json", ".geojsonl", ".geojsons", ".ndjson")
)

if target_srs:
    # An explicit source_srs wins; otherwise DuckDB spatial annotates the
    # geometry's CRS in its DESCRIBE type, e.g. GEOMETRY('EPSG:4326') — that
    # is the only place the dataset's own CRS is exposed.
    source_srs = source_srs_override
    if source_srs is None:
        for name, column_type, *_ in columns:
            if name == geometry_column:
                match = re.search(r"GEOMETRY\\('([^']+)'\\)", str(column_type))
                if match:
                    source_srs = match.group(1)
                break
    if source_srs is None and is_geojson_input:
        # GeoJSON carries no CRS annotation but is WGS84 by spec (RFC 7946).
        source_srs = "EPSG:4326"
    if source_srs is None and input_layer and not low.endswith((".parquet", ".geoparquet")):
        # Last resort: GDAL's layer metadata. The DESCRIBE annotation and
        # st_read_meta's geometry_fields[].crs are two different surfaces, and
        # the layer-listing endpoint resolves CRS from the latter — falling
        # back to the same surface here keeps the two paths agreeing on
        # whether a layer's CRS is resolvable. Only attempted for an explicit
        # layer (exact name match); a metadata failure just leaves the clear
        # error below.
        if low.endswith(".zip"):
            meta_target = "/vsizip/" + input_path
        elif os.path.isdir(input_path):
            # Forward-slash join (not os.path.join): GDAL/DuckDB accept "/" on
            # every platform, while a backslash-joined glob is untested on a
            # Windows sidecar.
            meta_target = input_path.replace("\\\\", "/") + "/*.gdbtable"
        else:
            meta_target = input_path
        try:
            for (layer_list,) in con.execute(
                f"SELECT layers FROM st_read_meta({quote(meta_target)})"
            ).fetchall():
                for meta_layer in layer_list or []:
                    if meta_layer.get("name") != input_layer:
                        continue
                    fields = meta_layer.get("geometry_fields") or []
                    crs = (fields[0].get("crs") or {}) if fields else {}
                    auth_name = crs.get("auth_name")
                    auth_code = crs.get("auth_code")
                    if auth_name and auth_code:
                        source_srs = f"{auth_name}:{auth_code}"
                    break
        except Exception:
            pass
    if source_srs is None:
        raise SystemExit(
            "Cannot reproject: the input dataset does not declare a CRS."
        )
    if source_srs != target_srs:
        geometry_expr = (
            f"ST_Transform({geometry_expr}, {quote(source_srs)}, "
            f"{quote(target_srs)}, always_xy := true)"
        )

selected_columns = []
for name, *_ in columns:
    if name.lower() == "ogc_fid":
        continue
    if name == geometry_column:
        selected_columns.append(f"{geometry_expr} AS {quoted_geometry}")
    else:
        selected_columns.append(quote_ident(name))
source = f"SELECT {', '.join(selected_columns)} FROM {relation}"

# When reprojecting, tag the output with the requested CRS. Otherwise GeoJSON /
# GeoJSONSeq inputs are WGS84 by spec (RFC 7946) but carry no CRS on the
# GEOMETRY column, so a GDAL writer would emit no .prj/SRS; tag them explicitly.
# Parquet is NOT always WGS84 (GeoParquet embeds its own CRS, e.g. a projected
# dataset), so it is left untagged like every other input and the GDAL writer
# uses whatever CRS the geometry carries rather than a hardcoded one.
if target_srs:
    output_srs = target_srs
elif is_geojson_input:
    output_srs = "EPSG:4326"
else:
    output_srs = None

if output_kind == "gdal" and output_driver == "FlatGeobuf":
    import geopandas as gpd
    import pyogrio

    fallback_dir = tempfile.mkdtemp(prefix="geoint-flatgeobuf-")
    fallback_geojson = os.path.join(fallback_dir, "source.geojson")
    try:
        srs_clause = f", SRS {quote(output_srs)}" if output_srs else ""
        con.execute(
            f"COPY ({source}) TO {quote(fallback_geojson)} "
            f"(FORMAT GDAL, DRIVER 'GeoJSON'{srs_clause});"
        )
        frame = gpd.read_file(fallback_geojson)
        pyogrio.write_dataframe(
            frame,
            output_path,
            driver="FlatGeobuf",
            layer=os.path.splitext(os.path.basename(output_path))[0] or "layer",
        )
        count = len(frame)
    finally:
        shutil.rmtree(fallback_dir, ignore_errors=True)
    print(f"Wrote {count} features to {output_path} using pyogrio FlatGeobuf fallback")
    print(
        "{marker}"
        + json.dumps(
            {
                "feature_count": count,
                "geometry_column": geometry_column,
                "output_path": output_path,
                "warnings": [],
            }
        )
    )
    raise SystemExit(0)

# DXF cannot carry arbitrary attribute columns. Export a geometry-only layer
# through the pyogrio/GDAL writer, which also supplies the DXF template files.
if output_kind == "gdal" and output_driver == "DXF":
    import geopandas as gpd
    import pyogrio

    fallback_dir = tempfile.mkdtemp(prefix="geoint-dxf-")
    fallback_geojson = os.path.join(fallback_dir, "source.geojson")
    try:
        srs_clause = f", SRS {quote(output_srs)}" if output_srs else ""
        con.execute(
            f"COPY ({source}) TO {quote(fallback_geojson)} "
            f"(FORMAT GDAL, DRIVER 'GeoJSON'{srs_clause});"
        )
        frame = gpd.read_file(fallback_geojson)
        geometry_name = frame.geometry.name
        pyogrio.write_dataframe(
            frame[[geometry_name]],
            output_path,
            driver="DXF",
            layer=os.path.splitext(os.path.basename(output_path))[0] or "layer",
        )
        count = len(frame)
    finally:
        shutil.rmtree(fallback_dir, ignore_errors=True)
    print(f"Wrote {count} geometry features to {output_path}; DXF attributes omitted")
    print(
        "{marker}"
        + json.dumps(
            {
                "feature_count": count,
                "geometry_column": geometry_column,
                "output_path": output_path,
                "warnings": ["DXF does not support arbitrary attribute columns; geometry only was exported."],
            }
        )
    )
    raise SystemExit(0)

# GPX only permits the standard GPX fields and well-known layer names. Keep a
# supported `name` column when present and discard unrelated attributes rather
# than failing the whole export. Point data becomes waypoints; line data uses
# tracks. Polygon GPX export is rejected by the driver with a clear error.
if output_kind == "gdal" and output_driver == "GPX":
    import geopandas as gpd
    import pyogrio

    fallback_dir = tempfile.mkdtemp(prefix="geoint-gpx-")
    fallback_geojson = os.path.join(fallback_dir, "source.geojson")
    try:
        srs_clause = f", SRS {quote(output_srs)}" if output_srs else ""
        con.execute(
            f"COPY ({source}) TO {quote(fallback_geojson)} "
            f"(FORMAT GDAL, DRIVER 'GeoJSON'{srs_clause});"
        )
        frame = gpd.read_file(fallback_geojson)
        geometry_name = frame.geometry.name
        supported_fields = [
            name for name in (
                "name", "cmt", "desc", "src", "sym", "type", "ele", "time",
                "magvar", "geoidheight", "link1_href", "link1_text",
                "link1_type", "link2_href", "link2_text", "link2_type",
                "fix", "sat", "hdop", "vdop", "pdop", "ageofdgpsdata", "dgpsid",
            )
            if name in frame.columns
        ]
        geometry_types = set(frame.geometry.geom_type.dropna().tolist())
        if geometry_types and geometry_types <= {"Point", "MultiPoint"}:
            layer_name = "waypoints"
        elif geometry_types and geometry_types <= {"LineString", "MultiLineString"}:
            layer_name = "tracks"
        else:
            raise SystemExit("GPX export supports only point or line geometries.")
        columns = [*supported_fields, geometry_name]
        pyogrio.write_dataframe(
            frame[columns],
            output_path,
            driver="GPX",
            layer=layer_name,
        )
        count = len(frame)
        warnings = []
        omitted = [name for name in frame.columns if name not in columns]
        if omitted:
            warnings.append("GPX omitted unsupported attributes: " + ", ".join(omitted))
    finally:
        shutil.rmtree(fallback_dir, ignore_errors=True)
    print(f"Wrote {count} {layer_name} to {output_path}")
    print(
        "{marker}"
        + json.dumps(
            {
                "feature_count": count,
                "geometry_column": geometry_column,
                "output_path": output_path,
                "warnings": warnings,
            }
        )
    )
    raise SystemExit(0)

if output_kind == "parquet":
    to_clause = "(FORMAT PARQUET, COMPRESSION 'zstd', ROW_GROUP_SIZE 30000)"
else:
    srs_clause = f", SRS {quote(output_srs)}" if output_srs else ""
    # The CSV driver drops geometry unless told how to write it; emit it as a
    # WKT column so the conversion is lossless rather than failing with
    # "Could not set geometry".
    lco = (
        ", LAYER_CREATION_OPTIONS 'GEOMETRY=AS_WKT'"
        if output_driver == "CSV"
        else ""
    )
    to_clause = f"(FORMAT GDAL, DRIVER {quote(output_driver)}{srs_clause}{lco})"

# Surface Shapefile field-name truncation for any Shapefile output (bare .shp or
# zipped .zip), where GDAL silently caps field names at 10 characters.
warnings = []
if output_driver == "ESRI Shapefile":
    warnings = shapefile_field_warnings(
        [name for name, *_ in columns if name != geometry_column]
    )
    for message in warnings:
        print(f"Warning: {message}")

tmp_dir = None
is_shapefile = output_driver == "ESRI Shapefile"
if is_shapefile:
    # The Shapefile driver writes a .shp plus .shx/.dbf/.prj/.cpg sidecars. Write
    # the whole set into a temp directory first so a mid-write failure leaves
    # nothing behind in the user's directory (the outer cleanup only unlinks
    # output_path, not the sidecars). On success the bundle is zipped into
    # output_path (.zip) or moved next to it (.shp).
    tmp_dir = tempfile.mkdtemp(prefix="geoint-shapefile-")
    stem = os.path.splitext(os.path.basename(output_path))[0] or "layer"
    copy_target = os.path.join(tmp_dir, stem + ".shp")
else:
    copy_target = output_path

print(f"Converting {input_path} -> {output_path} ({output_driver or 'Parquet'})")

try:
    # COPY returns the number of rows written, so the feature count comes for
    # free rather than costing a second full scan of the dataset.
    copy_result = con.execute(
        f\"\"\"
        COPY (
          WITH src AS ({source}),
          b AS (SELECT ST_Extent(ST_Extent_Agg({quoted_geometry})) AS box FROM src)
          SELECT * FROM src
          ORDER BY ST_Hilbert({quoted_geometry}, (SELECT box FROM b))
        ) TO {quote(copy_target)} {to_clause};
        \"\"\"
    ).fetchone()
    count = copy_result[0] if copy_result else None
    if is_shapefile:
        produced = sorted(glob.glob(os.path.join(tmp_dir, stem + ".*")))
        if zip_shapefile:
            with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as archive:
                for sidecar in produced:
                    archive.write(sidecar, os.path.basename(sidecar))
        else:
            # Move the .shp and every sidecar next to output_path, keeping the
            # output's basename stem. Only happens after a successful COPY, so a
            # failure never scatters partial sidecars in the user's directory.
            out_dir = os.path.dirname(output_path) or "."
            for sidecar in produced:
                ext = os.path.splitext(sidecar)[1]
                shutil.move(sidecar, os.path.join(out_dir, stem + ext))
finally:
    if tmp_dir:
        shutil.rmtree(tmp_dir, ignore_errors=True)

print(f"Wrote {count} Hilbert-sorted features to {output_path}")
print(
    "{marker}"
    + json.dumps(
        {
            "feature_count": count,
            "geometry_column": geometry_column,
            "output_path": output_path,
            "warnings": warnings,
        }
    )
)
""".replace("{shapefile_field_warnings}", _SHAPEFILE_FIELD_WARNINGS_FN).replace(
    "{marker}", _RESULT_MARKER
)


# List the layers of a multi-layer vector dataset (a File Geodatabase or
# GeoPackage) without reading any features, so the frontend can offer a layer
# picker before converting. GDB_* system tables are FileGDB's internal catalog;
# they are filtered out here because reading one through ST_Read crashes DuckDB
# spatial, so they must never be offered as a choice.
_VECTOR_LAYERS_SCRIPT = """
import json, os, sys

import duckdb
gdal_data = None
try:
    import pyogrio
    gdal_data = os.path.join(os.path.dirname(pyogrio.__file__), "gdal_data")
except ImportError:
    try:
        import rasterio
        gdal_data = os.path.join(os.path.dirname(rasterio.__file__), "gdal_data")
    except ImportError:
        pass
if gdal_data:
    os.environ.setdefault("GDAL_DATA", gdal_data)

params = json.loads(sys.argv[1])
input_path = params["input_path"]

if input_path.lower().endswith((
    ".tif", ".tiff", ".cog", ".img", ".vrt", ".asc", ".grd", ".grb",
    ".grib", ".hgt", ".dt0", ".dt1", ".dt2", ".nc", ".nc4", ".cdf",
    ".hdf", ".h4", ".h5", ".hdf5", ".he5", ".zarr", ".fits", ".fit",
)):
    raise SystemExit(
        f"{os.path.basename(input_path)} is raster or multidimensional data; "
        "use the GDAL/rasterio raster path instead of ST_Read_Meta."
    )

def quote(value):
    return "'" + str(value).replace("'", "''") + "'"

con = duckdb.connect()
con.execute("INSTALL spatial; LOAD spatial;")

low = input_path.lower()
if low.endswith(".zip"):
    meta_target = "/vsizip/" + input_path
elif os.path.isdir(input_path):
    # st_read_meta globs for files and returns no rows for a bare directory
    # dataset, so a .gdb folder is enumerated per .gdbtable file instead; each
    # one reports the single layer it stores. Forward-slash join (not
    # os.path.join): GDAL/DuckDB accept "/" on every platform, while a
    # backslash-joined glob is untested on a Windows sidecar.
    meta_target = input_path.replace("\\\\", "/") + "/*.gdbtable"
else:
    meta_target = input_path

layers = []
seen = set()
# ORDER BY file_name: the glob's match order is not guaranteed, and without it
# the "first" layer of a per-file-enumerated .gdb could vary run to run.
for (layer_list,) in con.execute(
    f"SELECT layers FROM st_read_meta({quote(meta_target)}) ORDER BY file_name"
).fetchall():
    for layer in layer_list or []:
        name = layer.get("name")
        if not name or name in seen or name.startswith("GDB_"):
            continue
        seen.add(name)
        geometry_fields = layer.get("geometry_fields") or []
        first_geometry = geometry_fields[0] if geometry_fields else {}
        crs = first_geometry.get("crs") or {}
        auth_name = crs.get("auth_name")
        auth_code = crs.get("auth_code")
        layers.append(
            {
                "name": name,
                "feature_count": layer.get("feature_count"),
                "geometry_type": first_geometry.get("type"),
                "crs": f"{auth_name}:{auth_code}" if auth_name and auth_code else None,
            }
        )

print(f"Found {len(layers)} layer(s)")
print("{marker}" + json.dumps({"layers": layers}))
""".replace("{marker}", _RESULT_MARKER)


# Vector to PMTiles via freestiler (pip-installable Rust engine). The input is
# first materialized to a temporary GeoParquet through DuckDB so any vector
# format ST_Read understands is accepted, then freestiler tiles it.
_PMTILES_SCRIPT = """
import json, os, shutil, sys, tempfile, uuid

import duckdb
gdal_data = None
try:
    import pyogrio
    gdal_data = os.path.join(os.path.dirname(pyogrio.__file__), "gdal_data")
except ImportError:
    try:
        import rasterio
        gdal_data = os.path.join(os.path.dirname(rasterio.__file__), "gdal_data")
    except ImportError:
        pass
if gdal_data:
    os.environ.setdefault("GDAL_DATA", gdal_data)
try:
    import freestiler
except ImportError:
    raise SystemExit(
        "freestiler is not installed. PMTiles tiling requires freestiler, "
        "which has no linux/arm64 wheel; it is available on amd64."
    )

params = json.loads(sys.argv[1])
input_path = params["input_path"]
output_path = params["output_path"]
layer_name = params.get("layer_name") or "data"
min_zoom = int(params.get("min_zoom", 0))
max_zoom = int(params.get("max_zoom", 14))

if input_path.lower().endswith((
    ".tif", ".tiff", ".cog", ".img", ".vrt", ".asc", ".grd", ".grb",
    ".grib", ".hgt", ".dt0", ".dt1", ".dt2", ".nc", ".nc4", ".cdf",
    ".hdf", ".h4", ".h5", ".hdf5", ".he5", ".zarr", ".fits", ".fit",
)):
    raise SystemExit(
        f"{os.path.basename(input_path)} is raster or multidimensional data; "
        "use the GDAL/rasterio raster path instead of ST_Read."
    )

def quote(value):
    return "'" + str(value).replace("'", "''") + "'"

con = duckdb.connect()
con.execute("INSTALL spatial; LOAD spatial;")

if input_path.lower().endswith((".parquet", ".geoparquet")):
    relation = f"read_parquet({quote(input_path)})"
else:
    relation = f"ST_Read({quote(input_path)})"

tmp_dir = tempfile.mkdtemp(prefix="geoint-pmtiles-")
tmp_parquet = os.path.join(tmp_dir, uuid.uuid4().hex + ".parquet")
# try/finally so the temp dir is removed even if tiling raises or is killed.
try:
    print(f"Preparing {input_path} for tiling")
    con.execute(
        f"COPY (SELECT * FROM {relation}) TO {quote(tmp_parquet)} (FORMAT PARQUET)"
    )

    print(f"Tiling to PMTiles (z{min_zoom}-{max_zoom}) as layer {layer_name}")
    freestiler.freestile_file(
        tmp_parquet,
        output_path,
        layer_name=layer_name,
        min_zoom=min_zoom,
        max_zoom=max_zoom,
        quiet=True,
    )
finally:
    shutil.rmtree(tmp_dir, ignore_errors=True)

print(f"Wrote PMTiles to {output_path}")
print(
    "{marker}"
    + json.dumps({"output_path": output_path, "layer_name": layer_name})
)
""".replace("{marker}", _RESULT_MARKER)


_MBTILES_SCRIPT = """
import io, json, math, sqlite3, sys
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from rasterio.transform import Affine
from rio_cogeo.cogeo import cog_translate, cog_validate
from rio_cogeo.profiles import cog_profiles

params = json.loads(sys.argv[1])
input_path = params["input_path"]
output_path = params["output_path"]
compression = params["compression"]
intermediate_path = output_path + ".mbtiles-source.tif"
world_size = 40075016.68557849
max_pixels = 16_777_216

def read_metadata(connection):
    rows = connection.execute("SELECT name, value FROM metadata").fetchall()
    return {str(name): str(value) for name, value in rows}

def available_zoom(connection, requested):
    rows = connection.execute(
        "SELECT DISTINCT zoom_level FROM tiles WHERE zoom_level <= ? ORDER BY zoom_level DESC",
        (requested,),
    ).fetchall()
    return [int(row[0]) for row in rows]

try:
    connection = sqlite3.connect(f"file:{input_path}?mode=ro", uri=True)
    try:
        metadata = read_metadata(connection)
        requested_zoom = int(metadata.get("maxzoom", "0"))
        chosen_zoom = None
        tile_rows = []
        tile_size = None
        for zoom in available_zoom(connection, requested_zoom):
            candidate_rows = connection.execute(
                "SELECT tile_column, tile_row, tile_data FROM tiles WHERE zoom_level = ?",
                (zoom,),
            ).fetchall()
            if not candidate_rows:
                continue
            sample = Image.open(io.BytesIO(candidate_rows[0][2]))
            sample.load()
            candidate_tile_size = sample.width
            min_column = min(int(row[0]) for row in candidate_rows)
            max_column = max(int(row[0]) for row in candidate_rows)
            min_row = min(int(row[1]) for row in candidate_rows)
            max_row = max(int(row[1]) for row in candidate_rows)
            width = (max_column - min_column + 1) * candidate_tile_size
            height = (max_row - min_row + 1) * candidate_tile_size
            if width * height <= max_pixels:
                chosen_zoom = zoom
                tile_rows = candidate_rows
                tile_size = candidate_tile_size
                break
        if chosen_zoom is None:
            raise SystemExit("MBTiles has no usable raster tiles within the safe 4096x4096 import limit")

        min_column = min(int(row[0]) for row in tile_rows)
        max_column = max(int(row[0]) for row in tile_rows)
        min_row = min(int(row[1]) for row in tile_rows)
        max_row = max(int(row[1]) for row in tile_rows)
        width = (max_column - min_column + 1) * tile_size
        height = (max_row - min_row + 1) * tile_size
        canvas = np.zeros((height, width, 4), dtype=np.uint8)
        for column, row, tile_data in tile_rows:
            image = Image.open(io.BytesIO(tile_data)).convert("RGBA")
            if image.size != (tile_size, tile_size):
                raise SystemExit("MBTiles contains inconsistent tile dimensions")
            # MBTiles rows are TMS (south-to-north); the image canvas is north-to-south.
            top = (max_row - int(row)) * tile_size
            left = (int(column) - min_column) * tile_size
            canvas[top:top + tile_size, left:left + tile_size] = np.asarray(image)
    finally:
        connection.close()

    scale = world_size / (tile_size * (2 ** chosen_zoom))
    origin_x = -world_size / 2 + min_column * tile_size * scale
    slippy_top_row = (2 ** chosen_zoom - 1) - max_row
    origin_y = world_size / 2 - slippy_top_row * tile_size * scale
    transform = Affine(scale, 0, origin_x, 0, -scale, origin_y)
    with rasterio.open(
        intermediate_path,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=4,
        dtype="uint8",
        crs="EPSG:3857",
        transform=transform,
        tiled=True,
        blockxsize=256,
        blockysize=256,
        compress="deflate",
    ) as target:
        target.write(canvas.transpose(2, 0, 1))

    profile = cog_profiles.get(compression)
    cog_translate(intermediate_path, output_path, profile, in_memory=False, quiet=True, use_cog_driver=False)
    valid, errors, warnings = cog_validate(output_path, quiet=True)
    for message in warnings:
        print(f"Warning: {message}")
    for message in errors:
        print(f"Error: {message}")
    if not valid:
        raise SystemExit("Output failed COG validation: " + "; ".join(errors))
    print(f"Converted MBTiles zoom {chosen_zoom} to a valid Cloud Optimized GeoTIFF")
    print(
        "{marker}"
        + json.dumps({
            "valid": valid,
            "warnings": warnings,
            "output_path": output_path,
            "source_path": input_path,
            "crs": "EPSG:3857",
            "bounds": [origin_x, origin_y - height * scale, origin_x + width * scale, origin_y],
            "width": width,
            "height": height,
            "count": 4,
            "georeferenced": True,
            "zoom": chosen_zoom,
        })
    )
finally:
    Path(intermediate_path).unlink(missing_ok=True)
""".replace("{marker}", _RESULT_MARKER)


_RASTER_SCRIPT = """
import json, sys

import rasterio
from rio_cogeo.cogeo import cog_translate, cog_validate
from rio_cogeo.profiles import cog_profiles

params = json.loads(sys.argv[1])
input_path = params["input_path"]
output_path = params["output_path"]
compression = params["compression"]
subdataset = params.get("subdataset") or None
source_path = subdataset or input_path

# GDAL-backed containers such as NetCDF, HDF5 and GRIB may expose no bands at
# the root and instead advertise internal raster subdatasets. Resolve the first
# one only when the caller did not select one explicitly. This keeps ordinary
# GeoTIFF/COG conversion unchanged while preventing ST_Read-style failures for
# multidimensional satellite products. The selected name is printed so the
# job log is actionable and reproducible.
if subdataset is None:
    try:
        with rasterio.open(input_path) as dataset:
            if dataset.subdatasets:
                source_path = dataset.subdatasets[0]
                print(f"Selected first GDAL subdataset: {source_path}")
    except Exception as exc:
        # Let cog_translate produce the detailed GDAL error for a genuinely
        # unsupported dataset; this probe is only a subdataset convenience.
        print(f"Could not inspect subdatasets for {input_path}: {exc}")

source_metadata = {
    "crs": None,
    "bounds": None,
    "width": None,
    "height": None,
    "count": None,
    "georeferenced": False,
}
try:
    from rasterio.transform import Affine

    with rasterio.open(source_path) as dataset:
        source_metadata.update(
            {
                "crs": dataset.crs.to_string() if dataset.crs else None,
                "bounds": list(dataset.bounds),
                "width": dataset.width,
                "height": dataset.height,
                "count": dataset.count,
                # A CRS plus a non-identity affine transform is safe to place
                # on a geographic map. A swath with only corner metadata is
                # intentionally reported as unlocated; silently stretching it
                # over its footprint would create a visually plausible but
                # wrong map.
                "georeferenced": bool(dataset.crs and dataset.transform != Affine.identity()),
            }
        )
except Exception as exc:
    print(f"Could not inspect georeferencing for {source_path}: {exc}")

profile = cog_profiles.get(compression)
print(f"Converting {source_path} using the {compression} COG profile")
cog_translate(
    source_path,
    output_path,
    profile,
    in_memory=False,
    quiet=True,
    use_cog_driver=False,
)
valid, errors, warnings = cog_validate(output_path, quiet=True)
for message in warnings:
    print(f"Warning: {message}")
for message in errors:
    print(f"Error: {message}")
if not valid:
    raise SystemExit("Output failed COG validation: " + "; ".join(errors))
print(f"Wrote valid Cloud Optimized GeoTIFF to {output_path}")
print(
    "{marker}"
    + json.dumps(
        {
            "valid": valid,
            "warnings": warnings,
            "output_path": output_path,
            "source_path": source_path,
            **source_metadata,
        }
    )
)
""".replace("{marker}", _RESULT_MARKER)


def _managed_runtime_dir() -> Path:
    """Return the managed conversion runtime environment directory."""
    configured = os.environ.get("GEOINT_CONVERSION_ENV")
    if configured:
        return Path(configured).expanduser()
    return _runtime_cache_root() / "conversion-runtime"


def _check_runtime_import(python_executable: str) -> None:
    """Raise if a Python executable cannot import the core conversion stack.

    Only ``duckdb`` and ``rio_cogeo`` are required for the runtime to be
    "available" (both ship linux/arm64 wheels). ``freestiler`` powers PMTiles
    only and is checked when that job runs, so an arm64 container without it can
    still serve the GeoParquet/FlatGeobuf/COG conversions.
    """
    try:
        completed = subprocess.run(
            [python_executable, "-c", "import duckdb, rio_cogeo"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_clean_env(),
            timeout=RUNTIME_DISCOVERY_TIMEOUT_SECS,
            **_subprocess_startup_kwargs(),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeBootstrapError(
            f"{python_executable}: import timed out after {RUNTIME_DISCOVERY_TIMEOUT_SECS} seconds"
        ) from exc
    if completed.returncode != 0:
        detail = (
            completed.stderr.strip()
            or completed.stdout.strip()
            or "duckdb / rio-cogeo import failed"
        )
        raise RuntimeBootstrapError(f"{python_executable}: {detail}")


def _run_runtime_setup_command(command: list[str]) -> None:
    """Run a uv command used to create or update the conversion runtime."""
    completed = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_runtime_setup_env(),
        timeout=RUNTIME_SETUP_TIMEOUT_SECS,
        **_subprocess_startup_kwargs(),
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise RuntimeBootstrapError(
            f"Conversion runtime setup failed while running {' '.join(command)}. {detail}"
        )


def _ensure_managed_runtime() -> str:
    """Create or update the managed conversion runtime and return its Python."""
    env_dir = _managed_runtime_dir()
    python = _venv_python(env_dir)
    with _RUNTIME_SETUP_LOCK:
        if python.exists():
            try:
                _check_runtime_import(str(python))
                return str(python)
            except RuntimeBootstrapError:
                pass

        uv = _uv_executable()
        env_dir.parent.mkdir(parents=True, exist_ok=True)
        if not python.exists():
            _run_runtime_setup_command(
                [uv, "venv", "--python", CONVERSION_PYTHON_VERSION, str(env_dir)]
            )
        _run_runtime_setup_command(
            [
                uv,
                "pip",
                "install",
                "--python",
                str(python),
                *CONVERSION_RUNTIME_PACKAGES,
            ]
        )
        _check_runtime_import(str(python))
        return str(python)


_CHECKED_RUNTIME_PYTHON: str | None = None
_CHECKED_RUNTIME_PYTHON_LOCK = threading.Lock()


def _runtime_python() -> str:
    """Return the Python executable used for conversions.

    The import check spawns a subprocess, so the verified interpreter is cached
    to avoid that cost on every status poll and job start. Double-checked
    locking keeps concurrent cold-start callers (FastAPI runs sync handlers in
    a thread pool) from each spawning that subprocess.
    """
    global _CHECKED_RUNTIME_PYTHON
    cached = _CHECKED_RUNTIME_PYTHON
    # Drop a cached interpreter whose file has since disappeared (e.g. the
    # managed venv was wiped) so the next call re-bootstraps cleanly.
    if cached is not None and os.path.isfile(cached):
        return cached
    with _CHECKED_RUNTIME_PYTHON_LOCK:
        cached = _CHECKED_RUNTIME_PYTHON
        if cached is not None and os.path.isfile(cached):
            return cached
        _CHECKED_RUNTIME_PYTHON = None
        configured = os.environ.get("GEOINT_CONVERSION_PYTHON")
        if configured:
            resolved = str(Path(configured).expanduser())
            if os.path.isfile(resolved) and os.access(resolved, os.X_OK):
                _check_runtime_import(resolved)
                _CHECKED_RUNTIME_PYTHON = resolved
                return resolved
            raise RuntimeBootstrapError(
                f"Configured conversion Python is not executable: {configured}"
            )
        resolved = _ensure_managed_runtime()
        _CHECKED_RUNTIME_PYTHON = resolved
        return resolved


def _is_within_roots(path: Path) -> bool:
    """Return whether a resolved path lives under an allowlisted root.

    Uses ``Path.is_relative_to`` so filesystem roots (``/``, a Windows drive)
    work — naive ``startswith(root + sep)`` would produce ``//`` and reject
    valid descendants.
    """
    if not _CONVERSION_ROOTS:
        return True
    resolved = path.resolve()
    return any(
        resolved == Path(root) or resolved.is_relative_to(root) for root in _CONVERSION_ROOTS
    )


def _validate_input_path(input_path: str) -> str:
    """Validate a conversion input path and return it resolved.

    Accepts a regular file or an Esri File Geodatabase, which is a directory
    with a ``.gdb`` suffix rather than a single file. Other directories are
    rejected — no other supported input format is directory-based.
    """
    if not input_path.strip():
        raise HTTPException(status_code=400, detail="input_path is required")
    source = Path(input_path).expanduser()
    # When an allowlist is configured, confine reads to those roots so a
    # same-origin caller cannot probe arbitrary files. Checked BEFORE the
    # existence test so out-of-root paths always get the same 403 — a 400/403
    # split would otherwise leak whether a path outside the sandbox exists.
    if not _is_within_roots(source):
        raise HTTPException(
            status_code=403,
            detail="Path is outside the allowed conversion directories",
        )
    is_gdb_directory = source.is_dir() and source.suffix.lower() == ".gdb"
    if not source.is_file() and not is_gdb_directory:
        raise HTTPException(status_code=400, detail=f"Input file not found: {input_path}")
    return str(source.resolve())


def _validate_paths(input_path: str, output_path: str) -> tuple[str, str]:
    """Validate conversion input/output paths and return them normalized."""
    resolved_input = _validate_input_path(input_path)
    source = Path(resolved_input)
    if not output_path.strip():
        raise HTTPException(status_code=400, detail="output_path is required")
    target = Path(output_path).expanduser()
    # The input was already confined by _validate_input_path; the output (and
    # the failure-cleanup unlink) must live under the same allowlisted roots.
    # Checked BEFORE the existence test for the same reason as the input: a
    # 400/403 split would leak whether a directory outside the sandbox exists.
    if not _is_within_roots(target):
        raise HTTPException(
            status_code=403,
            detail="Path is outside the allowed conversion directories",
        )
    if not target.parent.is_dir():
        raise HTTPException(
            status_code=400,
            detail=f"Output folder does not exist: {target.parent}",
        )
    # Reading from and writing to the same file would truncate the input.
    if source.resolve() == target.resolve():
        raise HTTPException(
            status_code=400,
            detail="input_path and output_path must be different files",
        )
    # Return canonical paths so the subprocess and the failure-cleanup unlink
    # operate on the same resolved paths the allowlist check approved.
    return str(source.resolve()), str(target.resolve())


def _reject_raster_vector_input(input_path: str) -> None:
    if _is_raster_or_multidimensional_input(input_path):
        raise HTTPException(status_code=400, detail=_raster_vector_boundary_error(input_path))


def _job_update(job_id: str, **patch: Any) -> None:
    """Update an in-memory conversion job."""
    with _JOBS_LOCK:
        job = _JOBS[job_id]
        # model_copy(update=...) mirrors _append_job_message and skips the full
        # re-validation that model_dump() + JobState(**data) would incur.
        _JOBS[job_id] = job.model_copy(update={**patch, "updated_at": _utc_now()})


def _append_job_message(job_id: str, message: str) -> None:
    """Append a progress line to a job message log."""
    with _JOBS_LOCK:
        job = _JOBS[job_id]
        _JOBS[job_id] = job.model_copy(
            update={"messages": [*job.messages, message], "updated_at": _utc_now()}
        )


def _evict_finished_jobs_locked() -> None:
    """Drop the oldest finished jobs once the retention cap is exceeded.

    The caller must hold ``_JOBS_LOCK``. Running and pending jobs are never
    evicted; only ``succeeded``/``failed`` jobs are removed, oldest first.
    """
    excess = len(_JOBS) - MAX_RETAINED_JOBS
    if excess <= 0:
        return
    # Sort by creation time so the genuinely oldest finished jobs are evicted;
    # dict order is UUID-keyed insertion order, not chronological.
    finished = sorted(
        (
            (job.created_at, job_id)
            for job_id, job in _JOBS.items()
            if job.status in {"succeeded", "failed"}
        ),
    )
    for _created_at, job_id in finished[:excess]:
        _JOBS.pop(job_id, None)


def _run_conversion_job(
    job_id: str,
    script: str,
    params: dict[str, Any],
    output_name: str,
) -> None:
    """Run a conversion script in the managed runtime and record the result."""
    process: subprocess.Popen[str] | None = None
    timed_out = threading.Event()
    try:
        _job_update(job_id, status="running")
        summary = params.get("detection_summary")
        if summary:
            _append_job_message(job_id, str(summary))
        python = _runtime_python()
        process = subprocess.Popen(
            [python, "-c", script, json.dumps(params)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_clean_env(),
            bufsize=1,
            **_subprocess_startup_kwargs(),
        )
        # A watchdog kills the subprocess if it exceeds the deadline. Reading
        # process.stdout blocks until the pipe closes, so without this a hung
        # DuckDB or cog_translate call (one that emits no further output) would
        # tie up this background thread indefinitely; process.wait()'s own
        # timeout cannot fire because the loop has already drained stdout.
        watchdog = threading.Timer(
            CONVERSION_RUN_TIMEOUT_SECS,
            lambda: (timed_out.set(), process.kill()),
        )
        watchdog.daemon = True
        watchdog.start()
        result: Any = None
        if process.stdout is None:
            raise RuntimeError("Conversion subprocess stdout is unexpectedly None")
        try:
            for line in process.stdout:
                line = line.rstrip("\r\n")
                if not line:
                    continue
                if line.startswith(_RESULT_MARKER):
                    try:
                        result = json.loads(line[len(_RESULT_MARKER) :])
                    except json.JSONDecodeError:
                        result = line[len(_RESULT_MARKER) :]
                else:
                    _append_job_message(job_id, line)
            returncode = process.wait()
        finally:
            watchdog.cancel()
        if timed_out.is_set():
            raise RuntimeError(f"Conversion timed out after {CONVERSION_RUN_TIMEOUT_SECS} seconds")
        if returncode != 0:
            with _JOBS_LOCK:
                messages = list(_JOBS[job_id].messages)
            raise RuntimeError(messages[-1] if messages else f"Conversion exited with {returncode}")
        # Metadata-only jobs (layer listing) have no output file to report.
        output_path = params.get("output_path")
        _job_update(
            job_id,
            status="succeeded",
            result=result,
            outputs={output_name: {"path": output_path}} if output_path else {},
        )
    except Exception as exc:
        _job_update(job_id, status="failed", error=str(exc))
        # Remove a partial output so a retry starts clean and stale bytes do not
        # confuse downstream tools.
        output_path = params.get("output_path")
        if output_path:
            try:
                Path(output_path).unlink(missing_ok=True)
            except OSError:
                pass
        scratch_dir = params.get("scratch_dir")
        if scratch_dir:
            shutil.rmtree(str(scratch_dir), ignore_errors=True)
    finally:
        # Guard against leaking a still-running subprocess if an exception is
        # raised before it exits (e.g. during streaming or a job-state update).
        if process is not None and process.poll() is None:
            process.kill()


def _start_job(
    tool_id: str,
    script: str,
    params: dict[str, Any],
    output_name: str,
) -> JobState:
    """Register a conversion job and run it in a background thread."""
    job_id = str(uuid.uuid4())
    now = _utc_now()
    with _JOBS_LOCK:
        _JOBS[job_id] = JobState(
            id=job_id,
            status="pending",
            tool_id=tool_id,
            created_at=now,
            updated_at=now,
        )
        _evict_finished_jobs_locked()
    thread = threading.Thread(
        target=_run_conversion_job,
        args=(job_id, script, params, output_name),
        daemon=True,
    )
    thread.start()
    # The worker may have already flipped the job to "running" by the time this
    # lock is re-acquired, so callers must not assume the response is "pending".
    with _JOBS_LOCK:
        return _JOBS[job_id]


# --- "Add any format" (issue: QGIS-parity data support) ---------------------
#
# Everything below reuses vector_to_vector/_VECTOR_TO_VECTOR_SCRIPT completely
# unchanged -- ST_Read (DuckDB spatial) already reads GeoPackage, GML, MapInfo
# TAB/MIF, DXF, a File Geodatabase (zipped or a bare .gdb directory), and raw
# OSM extracts today, and vector_to_vector already reprojects via target_srs.
# The one real gap was that those formats only reached the platform through
# the Conversion tool's server-side-path workflow (convert a file already on
# disk under GEOINT_CONVERSION_ROOTS to another file on disk) -- there was no
# way to hand it a file the browser just picked and get a map layer straight
# back. These two endpoints close exactly that gap: stage the upload inside an
# allowed root (so the existing, unmodified path-validation still applies),
# run the same vector-to-vector conversion targeting GeoJSON + EPSG:4326, and
# let the caller fetch the small result back over HTTP instead of needing
# filesystem access to read it.

# Uploads are staged under a dedicated subdirectory of the first allowed root
# (falling back to the OS temp directory when GEOINT_CONVERSION_ROOTS is unset,
# e.g. the unrestricted desktop app) -- never directly in a root's own top
# level, so a stray scratch file is never mistaken for user data when browsing
# that root for something else.
_QUICKADD_SUBDIR = ".geoint-quickadd"
_QUICKADD_SCRATCH_TTL_SECONDS = int(
    os.environ.get("GEOINT_QUICKADD_TTL_SECONDS", "3600")
)


def _quickadd_scratch_dir() -> Path:
    """A fresh, empty directory to stage one quick-add upload and its result.

    Guaranteed to satisfy ``_is_within_roots`` when roots are configured, so
    the existing, unmodified ``_validate_paths`` continues to be the one place
    that enforces the confinement -- this helper only decides *where* new
    scratch directories are created, it does not weaken that check itself.
    """
    base = Path(_CONVERSION_ROOTS[0]) / _QUICKADD_SUBDIR if _CONVERSION_ROOTS else Path(tempfile.gettempdir())
    base.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - max(_QUICKADD_SCRATCH_TTL_SECONDS, 60)
    for stale in base.iterdir():
        try:
            if stale.is_dir() and stale.stat().st_mtime < cutoff:
                shutil.rmtree(stale, ignore_errors=True)
        except OSError:
            # A concurrent result fetch or another worker may have removed it.
            continue
    scratch = Path(tempfile.mkdtemp(prefix="upload-", dir=str(base)))
    return scratch


# Browser quick-add accepts arbitrarily large files by default. Set this to a
# positive byte count in the environment when an installation wants an explicit
# deployment-specific quota; zero means no application upload limit. Nginx is
# configured consistently, so large satellite rasters are not rejected upstream.
_QUICKADD_MAX_UPLOAD_BYTES = int(
    os.environ.get("GEOINT_QUICKADD_MAX_UPLOAD_BYTES", "0")
)


def _unique_upload_path(scratch: Path, filename: str, used: set[str]) -> Path:
    """Create a collision-free, safe path for an uploaded file."""
    safe = _safe_upload_name(filename)
    stem, suffix = Path(safe).stem, Path(safe).suffix
    candidate = safe
    index = 2
    while candidate.lower() in used or (scratch / candidate).exists():
        candidate = f"{stem}-{index}{suffix}"
        index += 1
    used.add(candidate.lower())
    return scratch / candidate


async def _stage_quickadd_uploads(
    files: list[UploadFile],
    primary_filename: str | None,
) -> tuple[Path, Path]:
    """Stage one logical dataset and return its scratch directory and primary."""
    if not files:
        raise HTTPException(status_code=400, detail="At least one uploaded file is required.")
    scratch = _quickadd_scratch_dir()
    used: set[str] = set()
    staged: list[tuple[str, Path]] = []
    total_size = 0
    try:
        for upload in files:
            target = _unique_upload_path(scratch, upload.filename or "upload.bin", used)
            with target.open("wb") as output:
                while chunk := await upload.read(1024 * 1024):
                    total_size += len(chunk)
                    if _QUICKADD_MAX_UPLOAD_BYTES > 0 and total_size > _QUICKADD_MAX_UPLOAD_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail=(
                                f"Combined upload exceeds {_QUICKADD_MAX_UPLOAD_BYTES // (1024 * 1024)} MB. "
                                "Use the NAS/path-based conversion workflow for large datasets."
                            ),
                        )
                    output.write(chunk)
            staged.append((upload.filename or target.name, target))

        wanted = _safe_upload_name(primary_filename or "") if primary_filename else ""
        primary = next(
            (path for name, path in staged if _safe_upload_name(name).lower() == wanted.lower()),
            None,
        )
        return scratch, primary or staged[0][1]
    except Exception:
        shutil.rmtree(scratch, ignore_errors=True)
        raise


def _public_sublayers(detection: dict[str, Any], primary: Path) -> list[dict[str, Any]]:
    """Return bounded metadata suitable for the browser layer picker."""
    layers = detection.get("sublayers")
    if isinstance(layers, list) and layers:
        return layers[:100]
    if detection.get("kind") == "mbtiles":
        return [
            {
                "id": "layer-0",
                "index": 0,
                "name": primary.stem,
                "description": primary.name,
                "kind": "raster",
                "reader": detection.get("reader", "GDAL"),
                "georeferenced": True,
            }
        ]
    return []


# Raster quick-add reuses raster_to_cog/_RASTER_SCRIPT unchanged: cog_translate
# opens the input with rasterio, i.e. GDAL, so every format the installed GDAL
# build already reads works here with zero new code -- confirmed live against
# this exact container's GDAL build: GeoTIFF, GRIB, ERDAS IMAGINE (.img),
# ENVI, DTED/SRTM (.hgt), HDF5, and NetCDF all report as registered drivers.
# (HDF4 is the one common one this GDAL build does not have -- manylinux wheels
# generally don't bundle libhdf4 -- so a .hdf (HDF4) upload will fail at
# cog_translate with a clear GDAL "unsupported format" error rather than
# silently misreading it.)


# Media type per quick-add output kind, keyed by the same name _start_job's
# ``output_name`` uses (job.outputs' single key) -- job_result_file looks this
# up instead of assuming "geojson", so both quick_add and raster_quick_add (and
# any future quick-add kind) share the one result-fetching endpoint below.
_QUICKADD_RESULT_MEDIA_TYPES = {
    "geojson": "application/geo+json",
    "cog": "image/tiff; application=geotiff",
}


