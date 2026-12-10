"""HTTP routes (thin handlers). The logic lives in geoint.modules.imagery.application.sql_ops."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from typing import Any
from geoint.modules.imagery.application import sql_ops as svc
from geoint.modules.imagery.application.sql_ops import SqlRunRequest

router = APIRouter(prefix="/sql", tags=["sql"])

@router.get("/status")
def sql_status() -> dict[str, Any]:
    """Return spatial-SQL (SedonaDB) runtime availability."""
    import_error = svc.sedona_ops.sedonadb_import_error()
    if import_error is None:
        return {
            "available": True,
            "message": "Spatial SQL runtime (SedonaDB) is available.",
        }
    svc.logger.info("SedonaDB runtime unavailable: %s", import_error)
    return {
        "available": False,
        "message": "Spatial SQL runtime (SedonaDB) is not installed.",
    }


@router.post("/run")
def sql_run(request: SqlRunRequest) -> dict[str, Any]:
    """Run a single Sedona spatial SQL statement and return rows + GeoJSON.

    Intentionally a plain ``def``: SedonaDB query execution is CPU-bound and
    synchronous, so FastAPI dispatches this to its thread pool and the event
    loop is not blocked. The ``MAX_FEATURES`` cap in :mod:`sedona_ops` bounds the
    per-layer registration cost.
    """
    import_error = svc.sedona_ops.sedonadb_import_error()
    if import_error is not None:
        svc.logger.info("SedonaDB runtime unavailable: %s", import_error)
        raise HTTPException(
            status_code=503,
            detail="SedonaDB is not installed in the sidecar.",
        )

    if not request.sql or not request.sql.strip():
        raise HTTPException(status_code=400, detail="A SQL statement is required.")

    try:
        return svc.sedona_ops.run_sql(
            request.sql,
            [{"name": layer.name, "geojson": layer.geojson} for layer in request.layers],
        )
    except svc.SqlInputTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - surface a stable error to the client
        svc.logger.exception("Sedona SQL failed")
        raise HTTPException(status_code=400, detail=f"Spatial SQL failed: {exc}") from exc
