"""HTTP routes (thin handlers). The logic lives in geoint.modules.imagery.application.duckdb_ingest."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from typing import Any, Optional
import threading
import uuid
from geoint.modules.imagery.application import duckdb_ingest as svc
from geoint.modules.imagery.application.duckdb_ingest import Dataset, IngestRunRequest, _Job

router = APIRouter(prefix="/duckdb-ingest", tags=["duckdb-ingest"])

@router.get("/status")
def duckdb_ingest_status() -> dict[str, Any]:
    try:
        svc._load_ingest_module()
        module_available = True
        module_error = None
    except Exception as exc:  # noqa: BLE001 - report, don't crash the endpoint
        module_available = False
        module_error = str(exc)

    db_files_present = {
        name: (svc.DB_DIR / cfg["db_file"]).is_file() for name, cfg in svc._DATASET_CONFIG.items()
    }
    # Each remaining dataset reports its own mount availability; annotations
    # has a separate share from mosaics.
    datasets = {
        name: {
            "db_file": cfg["db_file"],
            "nas_mount": str(cfg["mount"]),
            "nas_mount_available": cfg["mount"].is_dir(),
            "default_root": cfg["default_root"],
            "fixed_root": cfg["fixed_root"],
        }
        for name, cfg in svc._DATASET_CONFIG.items()
    }
    return {
        "available": module_available,
        "module_available": module_available,
        "module_error": module_error,
        # Kept for backward compatibility (older frontend builds read these
        # top-level fields) -- mirrors the mosaics mount for compatibility.
        "nas_mount": str(svc.NAS_MOUNT),
        "nas_mount_available": svc.NAS_MOUNT.is_dir(),
        "db_dir": str(svc.DB_DIR),
        "db_files_present": db_files_present,
        "datasets": datasets,
    }


@router.get("/browse")
def duckdb_ingest_browse(path: str = "", dataset: svc.Dataset = "mosaics") -> dict[str, Any]:
    """List subdirectories at `path` (relative to `dataset`'s own NAS mount
    root) -- the folder picker "Add Data -> Databases -> DuckDB -> Ingest
    Data" browses with, so the user can navigate to and select a root
    directory instead of typing one. Annotations uses a different NAS share from
    mosaics -- see _DATASET_CONFIG."""
    mount = svc._DATASET_CONFIG[dataset]["mount"]
    if not mount.is_dir():
        raise HTTPException(status_code=503, detail=f"Data Store not available: {mount}")
    target = svc._safe_resolve(path, mount)
    if not target.is_dir():
        raise HTTPException(status_code=404, detail=f"Not a directory: {path!r}")
    try:
        entries = sorted(
            d.name for d in target.iterdir() if d.is_dir() and not d.name.startswith(".")
        )
    except OSError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from None
    rel = target.relative_to(mount.resolve())
    return {"path": str(rel) if str(rel) != "." else "", "directories": entries}


@router.post("/run")
def duckdb_ingest_run(request: IngestRunRequest) -> dict[str, str]:
    cfg = svc._DATASET_CONFIG[request.dataset]

    try:
        ingest = svc._load_ingest_module()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"Ingestion module unavailable: {exc}") from None

    mount = cfg["mount"]
    if not mount.is_dir():
        raise HTTPException(status_code=503, detail=f"Data Store not available: {mount}")

    nas_root = svc._safe_resolve(request.nas_root, mount)
    db_path = svc.DB_DIR / cfg["db_file"]
    if not db_path.is_file():
        raise HTTPException(status_code=404, detail=f"Target database not found: {db_path}")

    job = _Job(id=str(uuid.uuid4()), dataset=request.dataset)
    with svc._jobs_lock:
        svc._jobs[job.id] = job

    fn = getattr(ingest, cfg["ingest_fn"])

    def _run() -> None:
        try:
            result = fn(str(nas_root), str(db_path), progress=job.log, dry_run=request.dry_run)
            job.result = {
                "scanned": result.scanned,
                "inserted": result.inserted,
                "would_insert": result.would_insert,
                "skipped_existing": result.skipped_existing,
                "errors": result.errors,
                "summary": result.summary(),
            }
            job.status = "succeeded"
        except Exception as exc:  # noqa: BLE001 - surface to the poller, don't crash the thread silently
            job.error = str(exc)
            job.status = "failed"

    threading.Thread(target=_run, daemon=True).start()
    return {"id": job.id, "status": job.status}


@router.get("/jobs/{job_id}")
def duckdb_ingest_job(job_id: str) -> dict[str, Any]:
    with svc._jobs_lock:
        job = svc._jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown job id.")
    return job.to_dict()


@router.post("/validate")
def duckdb_ingest_validate(dataset: Optional[svc.Dataset] = None) -> dict[str, Any]:
    """Post-ingestion integrity check (scanner.py's `validate_db`) --
    row counts + orphaned-foreign-key check, for both files by default."""
    try:
        ingest = svc._load_ingest_module()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"Ingestion module unavailable: {exc}") from None

    files = (
        {svc._DATASET_CONFIG[dataset]["db_file"]}
        if dataset
        else {cfg["db_file"] for cfg in svc._DATASET_CONFIG.values()}
    )
    return {db_file: ingest.validate_db(str(svc.DB_DIR / db_file)) for db_file in files}
