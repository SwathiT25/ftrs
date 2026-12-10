"""HTTP routes (thin handlers). The logic lives in geoint.modules.imagery.application.conversion."""

from __future__ import annotations

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from typing import Any
from fastapi.responses import Response
import shutil
from geoint.modules.imagery.application import conversion as svc
from geoint.modules.imagery.application.conversion import CsvToGeoParquetRequest, RasterToCogRequest, VectorLayersRequest, VectorToFlatGeobufRequest, VectorToGeoPackageRequest, VectorToGeoParquetRequest, VectorToPmtilesRequest, VectorToShapefileRequest, VectorToVectorRequest

router = APIRouter(prefix="/conversion", tags=["conversion"])

@router.get("/status")
def conversion_status():
    """Return conversion runtime availability."""
    try:
        # Resolve the runtime to confirm availability, but do not return the
        # interpreter path — the frontend only needs available/message, and the
        # absolute path is needless filesystem recon for a caller.
        svc._runtime_python()
        return {
            "available": True,
            "message": "Conversion runtime (DuckDB + rio-cogeo) is available.",
        }
    except svc.RuntimeBootstrapError as exc:
        # Log the detailed bootstrap error server-side but return a stable
        # message rather than leaking local runtime/setup specifics.
        svc.logger.warning("Conversion runtime unavailable: %s", exc)
        return {
            "available": False,
            "message": "Conversion runtime is unavailable. Check the sidecar logs.",
        }
    except Exception:
        svc.logger.exception("Unexpected error while checking conversion runtime")
        return {
            "available": False,
            "message": "Conversion runtime status check failed.",
        }


@router.post("/vector-layers")
def vector_layers(request: VectorLayersRequest):
    """List the layers of a multi-layer vector dataset without reading features.

    Supports every input ``ST_Read`` understands, including a File Geodatabase
    (a ``.gdb`` directory or a zipped one). Returns a job whose result carries
    ``layers``: name, feature count, geometry type, and CRS per layer.

    The feature counts come from ``st_read_meta``, i.e. whatever the GDAL
    driver reports. FileGDB stores row counts in its catalog so the primary
    ``.gdb`` case is metadata-only, but a driver without a fast feature count
    (e.g. a GeoPackage with stale ``gpkg_ogr_contents``) may scan the layer to
    produce it, making this probe slower than "metadata-only" suggests.
    """
    input_path = svc._validate_input_path(request.input_path)
    svc._reject_raster_vector_input(input_path)
    return svc._start_job("vector-layers", svc._VECTOR_LAYERS_SCRIPT, {"input_path": input_path}, "layers")


@router.post("/vector-to-vector")
def vector_to_vector(request: VectorToVectorRequest):
    """Convert any vector format to another, inferring both from file extensions.

    The output format is resolved from the output file's extension: Parquet
    extensions use DuckDB's native writer, everything else maps to a GDAL driver
    validated against ``ST_Drivers()`` inside the job. Input format detection is
    handled entirely by ``ST_Read`` (or ``read_parquet``), so no input format
    needs to be declared.
    """
    input_path, output_path = svc._validate_paths(request.input_path, request.output_path)
    svc._reject_raster_vector_input(input_path)
    extension = svc._output_extension(output_path)
    if not extension:
        raise HTTPException(
            status_code=400,
            detail="Output path needs a file extension to select the format.",
        )

    if extension in svc.PARQUET_OUTPUT_EXTENSIONS:
        params = {
            "input_path": input_path,
            "output_path": output_path,
            "output_kind": "parquet",
            "output_driver": "",
            "zip_shapefile": False,
            "input_layer": request.input_layer,
            "target_srs": request.target_srs,
            "source_srs": request.source_srs,
        }
        output_name = "geoparquet"
    else:
        driver = svc.VECTOR_OUTPUT_DRIVERS.get(extension)
        if not driver:
            supported = ", ".join(sorted(set(svc.VECTOR_OUTPUT_DRIVERS) | svc.PARQUET_OUTPUT_EXTENSIONS))
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unsupported output extension '.{extension}'. "
                    f"Supported extensions: {supported}"
                ),
            )
        params = {
            "input_path": input_path,
            "output_path": output_path,
            "output_kind": "gdal",
            "output_driver": driver,
            # A .zip output is delivered as a zipped Shapefile bundle; a bare
            # .shp writes the .shp plus its sidecars in place.
            "zip_shapefile": extension == "zip",
            "input_layer": request.input_layer,
            "target_srs": request.target_srs,
            "source_srs": request.source_srs,
        }
        output_name = extension

    return svc._start_job("vector-to-vector", svc._VECTOR_TO_VECTOR_SCRIPT, params, output_name)


@router.post("/inspect-upload")
async def inspect_upload(
    files: list[UploadFile] = File(...),
    primary_filename: str | None = Form(None),
):
    """Inspect an uploaded dataset and list selectable inner layers."""
    scratch, primary = await svc._stage_quickadd_uploads(files, primary_filename)
    try:
        detection = svc._probe_uploaded_dataset(primary, scratch)
        kind = detection["kind"]
        if kind in {"point-cloud", "mesh", "vector-tiles"}:
            raise HTTPException(
                status_code=415,
                detail=(
                    f"{primary.name} is a {kind} dataset and uses its dedicated viewer; "
                    "it is not a raster/vector upload."
                ),
            )
        return {
            "kind": kind,
            "reader": detection.get("reader"),
            "driver": detection.get("driver"),
            "primary_filename": primary.name,
            "sublayers": svc._public_sublayers(detection, primary),
        }
    except HTTPException:
        raise
    except Exception:
        svc.logger.exception("Could not inspect upload layers for %r", primary.name)
        raise HTTPException(status_code=500, detail="Could not inspect the uploaded dataset layers.")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


@router.post("/auto-quick-add")
async def auto_quick_add(
    files: list[UploadFile] = File(...),
    primary_filename: str | None = Form(None),
    layer_index: int | None = Form(None),
):
    """Upload one dataset (and optional companion files) and auto-route it.

    This is the preferred browser import endpoint. It accepts a Shapefile plus
    sidecars, an ENVI/ESRI GRID companion set, a zipped dataset, or a single
    raster/vector file. Provider probing determines whether the output is a
    WGS84 GeoJSON layer or a validated COG; no file extension is trusted as the
    reader selection.
    """
    scratch, primary = await svc._stage_quickadd_uploads(files, primary_filename)
    try:
        detection = svc._probe_uploaded_dataset(primary, scratch)
        kind = detection["kind"]
        if kind in {"point-cloud", "mesh", "vector-tiles"}:
            detail = (
                f"{primary.name} is a vector MBTiles/MVT dataset. Local vector-tile "
                "viewing is not bundled; convert it to PMTiles or use a remote vector-tile URL."
                if kind == "vector-tiles"
                else (
                    f"{primary.name} is a {kind} dataset. Use the native {detection['reader']} "
                    "viewer; it must not be converted through the raster/vector importer."
                )
            )
            raise HTTPException(status_code=415, detail=detail)
        if kind not in {"raster", "multidimensional", "mbtiles", "vector"}:
            raise HTTPException(status_code=415, detail=f"Unsupported dataset kind: {kind}")

        selected_subdataset = detection.get("selected_subdataset")
        selected_vector_layer = None
        if layer_index is not None:
            if layer_index < 0:
                raise HTTPException(status_code=422, detail="layer_index must be zero or greater.")
            if kind in {"raster", "multidimensional", "mbtiles"}:
                subdatasets = list(detection.get("subdatasets") or [])
                choices = subdatasets or [detection["path"]]
                if layer_index >= len(choices):
                    raise HTTPException(status_code=422, detail="Selected raster layer does not exist.")
                selected_subdataset = choices[layer_index]
            elif kind == "vector":
                layers = list(detection.get("layers") or [])
                if layer_index >= len(layers):
                    raise HTTPException(status_code=422, detail="Selected vector layer does not exist.")
                selected_vector_layer = layers[layer_index]

        if kind in {"raster", "multidimensional", "mbtiles"}:
            output_path = scratch / "layer.tif"
            params = {
                "input_path": detection["path"],
                "output_path": str(output_path),
                "compression": svc.DEFAULT_COG_COMPRESSION,
                "subdataset": selected_subdataset,
                "scratch_dir": str(scratch),
                "detection_summary": (
                    f"Detected {kind} with {detection.get('reader', 'provider')}; "
                    + ("mosaicing tiles to a georeferenced COG." if kind == "mbtiles" else "converting to COG.")
                ),
            }
            worker = svc._MBTILES_SCRIPT if kind == "mbtiles" else svc._RASTER_SCRIPT
            return svc._start_job("auto-quick-add", worker, params, "cog")

        output_path = scratch / "layer.geojson"
        params = {
            "input_path": detection["path"],
            "output_path": str(output_path),
            "output_kind": "gdal",
            "output_driver": "GeoJSON",
            "zip_shapefile": False,
            "input_layer": selected_vector_layer,
            "target_srs": "EPSG:4326",
            "source_srs": None,
            "scratch_dir": str(scratch),
            "detection_summary": f"Detected vector with {detection.get('reader', 'provider')}; converting to WGS84 GeoJSON.",
        }
        return svc._start_job("auto-quick-add", svc._VECTOR_TO_VECTOR_SCRIPT, params, "geojson")
    except HTTPException:
        shutil.rmtree(scratch, ignore_errors=True)
        raise
    except Exception:
        shutil.rmtree(scratch, ignore_errors=True)
        svc.logger.exception("Could not stage or identify auto-import upload")
        raise HTTPException(status_code=500, detail="Could not inspect the uploaded dataset.")


@router.post("/quick-add")
async def quick_add(file: UploadFile = File(...)):
    """Stage an uploaded vector file and start converting it to a WGS84
    GeoJSON layer, reusing vector_to_vector/_VECTOR_TO_VECTOR_SCRIPT unchanged.

    Returns a job the caller polls via the existing ``GET /jobs/{job_id}``,
    exactly like every other conversion here -- once it succeeds, fetch the
    small result with ``GET /jobs/{job_id}/result-file``.
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="Uploaded file has no name.")
    if svc._is_raster_or_multidimensional_input(file.filename):
        raise HTTPException(status_code=400, detail=svc._raster_vector_boundary_error(file.filename))
    scratch = svc._quickadd_scratch_dir()
    input_path = scratch / svc._safe_upload_name(file.filename)
    size = 0
    try:
        with input_path.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if svc._QUICKADD_MAX_UPLOAD_BYTES > 0 and size > svc._QUICKADD_MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=(
                            f"File exceeds the {svc._QUICKADD_MAX_UPLOAD_BYTES // (1024 * 1024)} MB "
                            "quick-add limit. Convert a large dataset through the Conversion "
                            "tool against a NAS path instead."
                        ),
                    )
                out.write(chunk)
    except HTTPException:
        shutil.rmtree(scratch, ignore_errors=True)
        raise
    except Exception:
        shutil.rmtree(scratch, ignore_errors=True)
        svc.logger.exception("Could not stage quick-add upload %r", file.filename)
        raise HTTPException(status_code=500, detail="Could not save the uploaded file.")

    output_path = str(scratch / "layer.geojson")
    params = {
        "input_path": str(input_path),
        "output_path": output_path,
        "output_kind": "gdal",
        "output_driver": "GeoJSON",
        "zip_shapefile": False,
        "input_layer": None,
        "target_srs": "EPSG:4326",
        "source_srs": None,
        "scratch_dir": str(scratch),
    }
    return svc._start_job("vector-quick-add", svc._VECTOR_TO_VECTOR_SCRIPT, params, "geojson")


@router.post("/raster-quick-add")
async def raster_quick_add(file: UploadFile = File(...)):
    """Stage an uploaded raster file and start converting it to a valid,
    compressed Cloud Optimized GeoTIFF, reusing raster_to_cog/_RASTER_SCRIPT
    unchanged. Poll and fetch exactly like ``quick_add`` above."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="Uploaded file has no name.")
    scratch = svc._quickadd_scratch_dir()
    input_path = scratch / svc._safe_upload_name(file.filename)
    size = 0
    try:
        with input_path.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if svc._QUICKADD_MAX_UPLOAD_BYTES > 0 and size > svc._QUICKADD_MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=(
                            f"File exceeds the {svc._QUICKADD_MAX_UPLOAD_BYTES // (1024 * 1024)} MB "
                            "quick-add limit. Convert a large dataset through the Conversion "
                            "tool against a NAS path instead."
                        ),
                    )
                out.write(chunk)
    except HTTPException:
        shutil.rmtree(scratch, ignore_errors=True)
        raise
    except Exception:
        shutil.rmtree(scratch, ignore_errors=True)
        svc.logger.exception("Could not stage raster quick-add upload %r", file.filename)
        raise HTTPException(status_code=500, detail="Could not save the uploaded file.")

    output_path = str(scratch / "layer.tif")
    params = {
        "input_path": str(input_path),
        "output_path": output_path,
        "compression": svc.DEFAULT_COG_COMPRESSION,
        # The worker auto-selects the first GDAL subdataset for NetCDF/HDF/GRIB
        # containers when this is omitted.
        "subdataset": None,
        "scratch_dir": str(scratch),
    }
    return svc._start_job("raster-quick-add", svc._RASTER_SCRIPT, params, "cog")


@router.get("/jobs/{job_id}/result-file")
def job_result_file(job_id: str):
    """Read back a succeeded quick-add job's output file, then delete its
    whole scratch directory -- the one piece quick-add needs that the existing
    job/status polling does not already provide (every other conversion here
    writes to a path the caller already has filesystem access to; a quick-add
    caller only has the browser, so the content has to come back over HTTP).
    """
    with svc._JOBS_LOCK:
        job = svc._JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="No such job.")
    if job.status != "succeeded":
        raise HTTPException(status_code=409, detail=f"Job is '{job.status}', not succeeded.")
    output_kind = next((k for k in svc._QUICKADD_RESULT_MEDIA_TYPES if k in job.outputs), None)
    if output_kind is None:
        raise HTTPException(status_code=404, detail="This job has no quick-add output file.")
    output_path = (job.outputs.get(output_kind) or {}).get("path")
    if not output_path:
        raise HTTPException(status_code=404, detail="This job has no output file.")
    resolved = svc.Path(output_path)
    if not svc._is_within_roots(resolved) or not resolved.is_file():
        raise HTTPException(status_code=404, detail="Output file not found.")
    try:
        content = resolved.read_bytes()
    finally:
        # The whole scratch directory (staged upload + result) is single-use;
        # remove it now rather than leaking one directory per quick-add call.
        shutil.rmtree(resolved.parent, ignore_errors=True)
    return Response(content=content, media_type=svc._QUICKADD_RESULT_MEDIA_TYPES[output_kind])


@router.post("/vector-to-geoparquet")
def vector_to_geoparquet(request: VectorToGeoParquetRequest):
    """Convert a vector dataset to a Hilbert-sorted, compressed GeoParquet."""
    compression = request.compression.strip().lower() or svc.DEFAULT_VECTOR_COMPRESSION
    if compression not in svc.VECTOR_COMPRESSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported Parquet compression: {request.compression}",
        )
    if request.row_group_size <= 0:
        raise HTTPException(status_code=400, detail="row_group_size must be a positive integer")
    input_path, output_path = svc._validate_paths(request.input_path, request.output_path)
    svc._reject_raster_vector_input(input_path)
    return svc._start_job(
        "vector-to-geoparquet",
        svc._VECTOR_SCRIPT,
        {
            "input_path": input_path,
            "output_path": output_path,
            "output_format": "parquet",
            "source_kind": "auto",
            "compression": compression,
            "row_group_size": request.row_group_size,
        },
        "geoparquet",
    )


@router.post("/vector-to-flatgeobuf")
def vector_to_flatgeobuf(request: VectorToFlatGeobufRequest):
    """Convert a vector dataset to a Hilbert-sorted FlatGeobuf."""
    input_path, output_path = svc._validate_paths(request.input_path, request.output_path)
    svc._reject_raster_vector_input(input_path)
    return svc._start_job(
        "vector-to-flatgeobuf",
        svc._VECTOR_SCRIPT,
        {
            "input_path": input_path,
            "output_path": output_path,
            "output_format": "flatgeobuf",
            "source_kind": "auto",
        },
        "flatgeobuf",
    )


@router.post("/vector-to-shapefile")
def vector_to_shapefile(request: VectorToShapefileRequest):
    """Convert a vector dataset to a Hilbert-sorted, zipped ESRI Shapefile."""
    input_path, output_path = svc._validate_paths(request.input_path, request.output_path)
    svc._reject_raster_vector_input(input_path)
    return svc._start_job(
        "vector-to-shapefile",
        svc._VECTOR_SCRIPT,
        {
            "input_path": input_path,
            "output_path": output_path,
            "output_format": "shapefile",
            "source_kind": "auto",
        },
        "shapefile",
    )


@router.post("/vector-to-geopackage")
def vector_to_geopackage(request: VectorToGeoPackageRequest):
    """Convert a vector dataset to a Hilbert-sorted GeoPackage."""
    input_path, output_path = svc._validate_paths(request.input_path, request.output_path)
    svc._reject_raster_vector_input(input_path)
    return svc._start_job(
        "vector-to-geopackage",
        svc._VECTOR_SCRIPT,
        {
            "input_path": input_path,
            "output_path": output_path,
            "output_format": "geopackage",
            "source_kind": "auto",
        },
        "geopackage",
    )


@router.post("/csv-to-geoparquet")
def csv_to_geoparquet(request: CsvToGeoParquetRequest):
    """Convert a CSV with lon/lat columns to a Hilbert-sorted GeoParquet."""
    compression = request.compression.strip().lower() or svc.DEFAULT_VECTOR_COMPRESSION
    if compression not in svc.VECTOR_COMPRESSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported Parquet compression: {request.compression}",
        )
    if request.row_group_size <= 0:
        raise HTTPException(status_code=400, detail="row_group_size must be a positive integer")
    if not request.lon_column.strip() or not request.lat_column.strip():
        raise HTTPException(status_code=400, detail="lon_column and lat_column are required")
    input_path, output_path = svc._validate_paths(request.input_path, request.output_path)
    return svc._start_job(
        "csv-to-geoparquet",
        svc._VECTOR_SCRIPT,
        {
            "input_path": input_path,
            "output_path": output_path,
            "output_format": "parquet",
            "source_kind": "csv",
            "lon_column": request.lon_column.strip(),
            "lat_column": request.lat_column.strip(),
            "compression": compression,
            "row_group_size": request.row_group_size,
        },
        "geoparquet",
    )


@router.post("/vector-to-pmtiles")
def vector_to_pmtiles(request: VectorToPmtilesRequest):
    """Convert a vector dataset to PMTiles vector tiles via freestiler."""
    if not 0 <= request.min_zoom <= request.max_zoom <= 24:
        raise HTTPException(
            status_code=400,
            detail="Zoom levels must satisfy 0 <= min_zoom <= max_zoom <= 24",
        )
    input_path, output_path = svc._validate_paths(request.input_path, request.output_path)
    svc._reject_raster_vector_input(input_path)
    return svc._start_job(
        "vector-to-pmtiles",
        svc._PMTILES_SCRIPT,
        {
            "input_path": input_path,
            "output_path": output_path,
            "layer_name": request.layer_name.strip() or "data",
            "min_zoom": request.min_zoom,
            "max_zoom": request.max_zoom,
        },
        "pmtiles",
    )


@router.get("/formats")
def format_capabilities():
    """Return provider-aware capabilities for the complete GeoInt stack.

    QGIS's provider list is build-dependent and no single backend driver can
    represent every QGIS provider. This response therefore separates backend
    conversion readers from frontend-native readers and web-service/database
    providers. The legacy ``raster.drivers`` and ``vector.drivers`` fields are
    retained for clients that only need the installed GDAL/DuckDB inventory.
    """
    raster_drivers: list[str] = []
    raster_error: str | None = None
    try:
        import rasterio

        with rasterio.Env() as env:
            raster_drivers = sorted(env.drivers().keys())
    except Exception as exc:
        raster_error = str(exc)

    vector_drivers: list[dict[str, Any]] = []
    vector_error: str | None = None
    try:
        import duckdb

        con = duckdb.connect(":memory:")
        try:
            con.execute("INSTALL spatial; LOAD spatial;")
            rows = con.execute(
                "SELECT short_name, long_name, can_open, can_create FROM ST_Drivers()"
            ).fetchall()
            vector_drivers = [
                {
                    "short_name": str(row[0]),
                    "long_name": str(row[1]),
                    "can_open": bool(row[2]),
                    "can_create": bool(row[3]),
                }
                for row in rows
            ]
        finally:
            con.close()
    except Exception as exc:
        vector_error = str(exc)

    multidimensional_drivers = sorted(
        name
        for name in raster_drivers
        if name.lower() in {"netcdf", "hdf5", "hdf4", "grib", "zarr"}
    )
    multidimensional_available = bool(multidimensional_drivers)
    vector_open = [row for row in vector_drivers if row["can_open"]]
    vector_create = [row for row in vector_drivers if row["can_create"]]

    return {
        "schema_version": 2,
        "raster": {
            "available": bool(raster_drivers),
            "reader": "GDAL/Rasterio",
            "execution": "backend",
            "drivers": raster_drivers,
            "extensions": [
                ".tif", ".tiff", ".nc", ".nc4", ".cdf", ".hdf", ".h4", ".h5", ".hdf5", ".he5",
                ".grb", ".grib", ".grb2", ".grib2", ".zarr", ".jp2", ".j2k", ".j2c", ".jpc",
                ".img", ".hdr", ".dat", ".raw", ".bil", ".bip", ".bsq", ".asc", ".adf", ".grd",
                ".sdat", ".hgt", ".dt0", ".dt1", ".dt2", ".dem", ".vrt", ".bt", ".gtx", ".gxf",
                ".pix", ".mbtiles", ".kea", ".ers", ".nat", ".dim", ".til", ".mem", ".gen", ".thf",
                ".fits", ".fit", ".fts", ".bag", ".ecw", ".sid", ".ntf", ".nitf", ".kap", ".bsb",
                ".rst", ".rdc", ".map", ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".jxl",
            ],
            "auto_detect_extensions": [".zip", ".xml", ".safe"],
            "operations": ["signature-detect", "read", "subdataset-select", "metadata", "cog-convert"],
            "error": raster_error,
            "notes": [
                "Raster pixels are never read with DuckDB ST_Read.",
                "Non-COG rasters, including raster MBTiles when the installed GDAL driver supports them, are converted to a temporary COG for MapLibre rendering.",
            ],
        },
        "vector": {
            "available": bool(vector_open),
            "reader": "DuckDB Spatial / GDAL-OGR",
            "execution": "backend-or-browser",
            "drivers": sorted(vector_drivers, key=lambda row: row["short_name"]),
            "open_drivers": sorted(row["short_name"] for row in vector_open),
            "create_drivers": sorted(row["short_name"] for row in vector_create),
            "operations": ["read", "layer-list", "reproject", "convert"],
            "error": vector_error,
            "notes": ["Vector datasets use ST_Read only after format classification."],
        },
        "multidimensional": {
            "available": multidimensional_available,
            "reader": "GDAL/Rasterio subdatasets plus browser NetCDF/HDF5/Zarr readers",
            "execution": "backend-or-browser",
            "drivers": multidimensional_drivers,
            "extensions": [".nc", ".nc4", ".cdf", ".hdf", ".h4", ".h5", ".hdf5", ".he5", ".grb", ".grib", ".zarr"],
            "operations": ["signature-detect", "variable-select", "subdataset-select", "read", "metadata", "cog-convert", "time-slice"],
            "error": raster_error if not multidimensional_available else None,
            "notes": [
                "NetCDF/HDF/GRIB containers are not vectors and are rejected by ST_Read guards.",
                "Browser NetCDF/HDF5/Zarr rendering is preferred when variable/time selection is needed.",
            ],
        },
        "point_cloud": {
            "available": True,
            "reader": "maplibre-gl-lidar",
            "execution": "frontend",
            "formats": [".las", ".laz", ".copc.laz", "EPT/ept.json"],
            "operations": ["view", "stream-copc", "classify", "intensity", "rgb"],
            "backend": {"available": False, "reader": None, "operations": []},
            "notes": ["Local LAS/LAZ/COPC files and remote COPC/EPT sources bypass ST_Read."],
        },
        "mesh": {
            "available": False,
            "reader": None,
            "execution": "none",
            "formats": [".2dm", ".xmdf", ".mesh", ".slf", ".ser", "UGRID NetCDF"],
            "operations": [],
            "backend": {"available": False, "reader": None, "operations": []},
            "notes": [
                "MDAL/native QGIS mesh support is not bundled in this deployment.",
                "Mesh files are blocked from ST_Read and report this limitation explicitly.",
            ],
        },
        "vector_tiles": {
            "available": True,
            "reader": "MapLibre native vector-tile provider",
            "execution": "frontend",
            "formats": ["PMTiles", "remote MVT/PBF", "OGC API Tiles"],
            "operations": ["view", "style", "identify-when-source-supports-it"],
            "local": {"pmtiles": True, "mbtiles": True, "mvt": False},
            "notes": [
                "PMTiles is inspected by its archive header and never sent to ST_Read.",
                "Raster MBTiles is accepted through auto-quick-add and mosaiced to a temporary COG; vector MBTiles requires PMTiles conversion or a remote tile URL.",
            ],
        },
        "three_d_tiles": {
            "available": True,
            "reader": "MapLibre 3D Tiles / Cesium-compatible tileset reader",
            "execution": "frontend",
            "formats": ["tileset.json", ".3tz", ".b3dm", ".i3dm", ".cmpt", "ArcGIS I3S"],
            "operations": ["view", "3d-navigation", "style-where-supported"],
            "notes": ["3D Tiles are URL/native-renderer data, not GDAL raster or OGR vector data."],
        },
        "databases": {
            "available": True,
            "reader": "DuckDB-WASM/browser SQL and PostGIS sidecar API",
            "execution": "frontend-or-backend",
            "providers": [
                {"name": "DuckDB", "available": True, "operations": ["query", "add-query-layer"]},
                {"name": "PostGIS", "available": True, "operations": ["list-tables", "query", "editable-layer", "write-back"]},
                {"name": "GeoPackage/SQLite", "available": bool(vector_open), "operations": ["read", "convert"]},
                {"name": "SpatiaLite", "available": False, "operations": []},
                {"name": "MSSQL/Oracle", "available": False, "operations": []},
            ],
            "notes": ["Database credentials and connections stay in the selected provider; they are not inferred from file extensions."],
        },
        "ogc_services": {
            "available": True,
            "reader": "Frontend service providers",
            "execution": "frontend",
            "protocols": ["WMS", "WMTS", "WFS", "WCS", "OGC API Features", "OGC API Tiles"],
            "operations": ["capabilities", "view", "query-where-supported"],
            "notes": ["OGC services are URL-backed providers and are not represented by GDAL driver listings."],
        },
        "model_formats": {
            "available": True,
            "reader": "Deck.gl scenegraph / 3D Tiles providers",
            "execution": "frontend",
            "formats": [".gltf", ".glb", "3D Tiles", "ArcGIS I3S"],
            "operations": ["view"],
            "notes": ["Scientific MDAL meshes and generic model assets are separate capability families."],
        },
    }


@router.post("/raster-to-cog")
def raster_to_cog(request: RasterToCogRequest):
    """Convert a raster dataset to a valid, compressed Cloud Optimized GeoTIFF."""
    compression = request.compression.strip().lower() or svc.DEFAULT_COG_COMPRESSION
    if compression not in svc.COG_COMPRESSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported COG compression: {request.compression}",
        )
    input_path, output_path = svc._validate_paths(request.input_path, request.output_path)
    return svc._start_job(
        "raster-to-cog",
        svc._RASTER_SCRIPT,
        {
            "input_path": input_path,
            "output_path": output_path,
            "compression": compression,
            "subdataset": request.subdataset,
        },
        "cog",
    )


@router.get("/jobs/{job_id}")
def conversion_job(job_id: str):
    """Return state for a conversion background job."""
    with svc._JOBS_LOCK:
        job = svc._JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job
