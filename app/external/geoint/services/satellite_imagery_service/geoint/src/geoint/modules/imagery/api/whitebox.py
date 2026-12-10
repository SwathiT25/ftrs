"""HTTP routes (thin handlers). The logic lives in geoint.modules.imagery.geoprocessing.surface."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
import json
import os
import threading
import uuid
from geoint.modules.imagery.geoprocessing import surface as svc
from geoint.modules.imagery.geoprocessing.surface import WhiteboxRunRequest

router = APIRouter(prefix="/whitebox", tags=["whitebox"])

@router.get("/status")
def whitebox_status():
    """Return Whitebox runtime availability."""
    try:
        python, message = svc._runtime_import_status()
        return {
            "available": True,
            "message": message,
            "capabilities": None,
            "python": python,
        }
    except Exception:
        svc.logger.warning("Whitebox runtime unavailable", exc_info=True)
        return {
            "available": False,
            "message": "Whitebox runtime is unavailable",
            "capabilities": None,
            "python": None,
        }


@router.get("/tools")
def whitebox_tools(include_pro: bool = False, tier: str = "open"):
    """Return the Whitebox toolbox catalog."""
    try:
        tools = svc._load_catalog(include_pro=include_pro, tier=tier)
    except Exception as exc:
        svc.logger.warning("Failed to load Whitebox tool catalog", exc_info=True)
        raise HTTPException(status_code=503, detail="Whitebox tool catalog is unavailable") from exc
    return {"tools": tools, "tool_count": len(tools)}


@router.get("/tools/{tool_id}")
def whitebox_tool(tool_id: str, include_pro: bool = False, tier: str = "open"):
    """Return metadata for one Whitebox tool."""
    try:
        session = svc.create_runtime_session(include_pro=include_pro, tier=tier)
        metadata = svc._parse_json_maybe(session.get_tool_metadata_json(tool_id))
    except Exception as exc:
        svc.logger.warning("Failed to load metadata for Whitebox tool %s", tool_id, exc_info=True)
        raise HTTPException(
            status_code=503, detail="Whitebox tool metadata is unavailable"
        ) from exc
    return metadata


@router.post("/run")
def whitebox_run(request: WhiteboxRunRequest):
    """Start a background Whitebox tool run."""
    tool_id = request.tool_id.strip()
    if not tool_id:
        raise HTTPException(status_code=400, detail="tool_id is required")
    job_id = str(uuid.uuid4())
    now = svc._utc_now()
    with svc._JOBS_LOCK:
        svc._JOBS[job_id] = svc.JobState(
            id=job_id,
            status="pending",
            tool_id=tool_id,
            created_at=now,
            updated_at=now,
        )
        svc._evict_finished_jobs_locked()
    thread = threading.Thread(target=svc._run_job, args=(job_id, request), daemon=True)
    thread.start()
    with svc._JOBS_LOCK:
        return svc._JOBS[job_id]


@router.get("/jobs/{job_id}")
def whitebox_job(job_id: str):
    """Return state for a Whitebox background job."""
    with svc._JOBS_LOCK:
        job = svc._JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.get("/output")
def whitebox_output(path: str):
    """Read a JSON or GeoJSON Whitebox output file."""
    output_path = svc._normalize_output_path(path)
    if svc.Path(output_path).suffix.lower() not in {".json", ".geojson"}:
        raise HTTPException(status_code=400, detail="Only JSON outputs can be read")
    if output_path not in svc._known_output_paths():
        raise HTTPException(status_code=403, detail="Path is not a known Whitebox output")
    # Reject a symlinked final component before reading. Combined with the
    # O_NOFOLLOW open this closes the symlink-swap TOCTOU on POSIX; on Windows
    # it is the sole mitigation. A swapped intermediate directory is out of
    # scope (it requires write access to the output's parent directory).
    if os.path.islink(output_path):
        raise HTTPException(status_code=403, detail="Output path must not be a symbolic link")
    try:
        return json.loads(svc._read_text_no_symlink(output_path))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Output file not found") from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
