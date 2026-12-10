"""HTTP routes (thin handlers). The logic lives in geoint.modules.imagery.vector_processing.buffer."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from typing import Optional
from geoint.modules.imagery.vector_processing import buffer as svc
from geoint.modules.imagery.vector_processing.buffer import VectorToolRequest, WriteVectorRequest

router = APIRouter(prefix="/vector", tags=["vector"])

@router.get("/status")
def vector_status():
    """Return vector (GeoPandas) runtime availability."""
    import_error = svc.vector_ops.geopandas_import_error()
    if import_error is None:
        return {
            "available": True,
            "message": "Vector runtime (GeoPandas) is available.",
        }
    svc.logger.info("GeoPandas runtime unavailable: %s", import_error)
    return {
        "available": False,
        "message": "Vector runtime (GeoPandas) is not installed.",
    }


@router.post("/run")
def vector_run(request: VectorToolRequest):
    """Run a single vector geometry operation and return the result GeoJSON.

    Intentionally a plain ``def``: GeoPandas/Shapely are CPU-bound and
    synchronous, so FastAPI dispatches this to its thread pool and the event
    loop is not blocked. Do not convert this to ``async def`` without moving the
    work to an executor. The ``MAX_FEATURES`` cap in :mod:`vector_ops` bounds the
    per-request cost.
    """
    import_error = svc.vector_ops.geopandas_import_error()
    if import_error is not None:
        svc.logger.info("GeoPandas runtime unavailable: %s", import_error)
        raise HTTPException(
            status_code=503,
            detail="GeoPandas is not installed in the sidecar.",
        )

    try:
        geojson, messages = svc.vector_ops.run_vector_tool(
            request.tool_id,
            request.geojson,
            request.overlay,
            request.parameters,
        )
    except svc.VectorInputTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except ValueError as exc:
        # Unknown tool id, missing features, or invalid parameters.
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - surface a stable error to the client
        svc.logger.exception("Vector tool %s failed", request.tool_id)
        raise HTTPException(status_code=400, detail=f"Vector tool failed: {exc}") from exc

    return {"geojson": geojson, "messages": messages}


@router.post("/write")
def vector_write(request: WriteVectorRequest):
    """Commit an edited GeoJSON layer back to its local source file.

    Overwrites the layer's original GeoPackage or GeoJSON file in place,
    preserving the source CRS and (for a multi-layer GeoPackage) sibling tables.
    The write is atomic and confined to ``GEOINT_CONVERSION_ROOTS`` when set.

    A plain ``def`` for the same reason as :func:`vector_run`: GeoPandas/OGR are
    synchronous and CPU/IO-bound, so FastAPI runs this in its thread pool.
    """
    import_error = svc.vector_ops.geopandas_import_error()
    if import_error is not None:
        svc.logger.info("GeoPandas runtime unavailable: %s", import_error)
        raise HTTPException(
            status_code=503,
            detail="GeoPandas is not installed in the sidecar.",
        )

    target = svc._validate_write_path(request.path)
    features = request.geojson.get("features") if request.geojson else None
    if not features:
        raise HTTPException(status_code=400, detail="No features to write.")
    if len(features) > svc.vector_ops.MAX_FEATURES:
        raise HTTPException(
            status_code=413,
            detail=f"Layer exceeds the {svc.vector_ops.MAX_FEATURES}-feature limit",
        )

    layer_name: Optional[str] = None
    try:
        if target.suffix.lower() == ".gpkg":
            count, layer_name = svc._write_geopackage(target, request.geojson, request.layer)
        else:
            count = svc._write_geojson(target, request.geojson)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - surface a stable error to the client
        svc.logger.exception("Write-back to %s failed", target)
        raise HTTPException(status_code=400, detail=f"Write-back failed: {exc}") from exc

    return {
        "path": str(target),
        "layer": layer_name,
        "feature_count": count,
        "messages": [f"Saved {count} feature(s) to {target.name}"],
    }
