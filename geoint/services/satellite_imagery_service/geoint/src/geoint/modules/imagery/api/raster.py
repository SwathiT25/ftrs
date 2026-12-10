"""HTTP routes (thin handlers). The logic lives in geoint.modules.imagery.raster_processing.bands."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from typing import Any
from geoint.modules.imagery.raster_processing import bands as svc
from geoint.modules.imagery.raster_processing.bands import RasterToolRequest

router = APIRouter(prefix="/raster", tags=["raster"])

@router.get("/status")
def raster_status():
    """Return raster (rasterio + contourpy) runtime availability."""
    try:
        python = svc._runtime_python()
        svc._check_raster_import(python)
        return {
            "available": True,
            "message": "Raster runtime (rasterio + contourpy) is available.",
        }
    except svc.RuntimeBootstrapError as exc:
        svc.logger.warning("Raster runtime unavailable: %s", exc)
        return {
            "available": False,
            "message": "Raster runtime is unavailable. Check the sidecar logs.",
        }
    except Exception:
        svc.logger.exception("Unexpected error while checking raster runtime")
        return {
            "available": False,
            "message": "Raster runtime status check failed.",
        }


@router.post("/run")
def raster_run(request: RasterToolRequest):
    """Run a single raster processing tool as a background job.

    Reuses the conversion job store and runner, so the result is polled via
    ``GET /conversion/jobs/{job_id}``.
    """
    script = svc._RASTER_TOOL_SCRIPTS.get(request.tool_id)
    if script is None:
        raise HTTPException(status_code=400, detail=f"Unknown raster tool: {request.tool_id}")

    input_path, output_path = svc._validate_paths(request.input_path, request.output_path)
    params: dict[str, Any] = {
        **request.parameters,
        "input_path": input_path,
        "output_path": output_path,
    }

    # Validate any secondary file-path parameters (clip mask, zonal zones,
    # raster-calc operands, mosaic inputs) against the path allowlist and the
    # expected extension. An empty optional value is passed through as "".
    for name, label, exts, required in svc._EXTRA_INPUTS.get(request.tool_id, []):
        raw = str(request.parameters.get(name, "") or "").strip()
        if not raw:
            if required:
                raise HTTPException(status_code=400, detail=f"{label} is required")
            params[name] = ""
            continue
        params[name] = svc._validate_extra_input(raw, label, allowed_extensions=exts)

    # Interpolation reads a point GeoJSON (every other raster tool takes a
    # GeoTIFF). Reject a non-JSON primary input here with a clear 400 instead of
    # letting json.load fail with an opaque JSONDecodeError inside the job.
    if request.tool_id == "interpolate" and svc.Path(input_path).suffix.lower() not in {
        ".geojson",
        ".json",
    }:
        raise HTTPException(
            status_code=400,
            detail="Interpolation input must be a GeoJSON (.geojson/.json) file",
        )

    output_name = svc._OUTPUT_NAMES.get(request.tool_id, "raster")
    return svc._start_job(request.tool_id, script, params, output_name)
