"""Read API for the centralized scraper run and monthly log tables."""
import uuid
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from socialmon_backend.database import engine
from socialmon_backend.dependencies import require_module_access

router = APIRouter(prefix="/api/central", tags=["Central Pipeline Logs"], dependencies=[Depends(require_module_access)])

def _platform_key(value: str) -> str:
    """Central tables use hyphenated keys (baidu-tieba); monitor_targets and the
    UI routes use underscores (baidu_tieba). Accept both."""
    return value.strip().lower().replace("_", "-")


@router.get("/pipeline-runs")
def pipeline_runs(platform: str | None = None, status: str | None = None,
                 start: datetime | None = None, end: datetime | None = None,
                 limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    clauses, params = ["1=1"], {"limit": limit, "offset": offset}
    if platform: clauses.append("platform = :platform"); params["platform"] = _platform_key(platform)
    if status: clauses.append("status = :status"); params["status"] = status.upper()
    if start: clauses.append("started_at >= :start"); params["start"] = start
    if end: clauses.append("started_at < :end"); params["end"] = end
    where = " AND ".join(clauses)
    with engine.begin() as conn:
        rows = conn.execute(text(f"SELECT run_id, platform, scraper_name, started_at, finished_at, status, targets_loaded, targets_processed, items_processed, items_saved, duplicates, errors, error_summary, log_file FROM scraper_runs WHERE {where} ORDER BY started_at DESC LIMIT :limit OFFSET :offset"), params).mappings().all()
        total = conn.execute(text(f"SELECT count(*) FROM scraper_runs WHERE {where}"), {k:v for k,v in params.items() if k not in ("limit","offset")}).scalar_one()
    return {"items": [dict(r) for r in rows], "total": total, "limit": limit, "offset": offset}

@router.get("/logs")
def logs(platform: str | None = None, run_id: str | None = None, level: str | None = None,
         start: datetime | None = None, end: datetime | None = None, search: str | None = None,
         limit: int = Query(200, ge=1, le=1000), offset: int = Query(0, ge=0)):
    clauses, params = ["1=1"], {"limit": limit, "offset": offset}
    if platform: clauses.append("platform = :platform"); params["platform"] = _platform_key(platform)
    if run_id:
        try:
            run_id = str(uuid.UUID(run_id))
        except ValueError:
            raise HTTPException(status_code=422, detail="run_id must be a UUID")
        clauses.append("run_id = CAST(:run_id AS uuid)"); params["run_id"] = run_id
    if level: clauses.append("level = :level"); params["level"] = level.upper()
    if start: clauses.append("logged_at >= :start"); params["start"] = start
    if end: clauses.append("logged_at < :end"); params["end"] = end
    if search: clauses.append("message ILIKE :search"); params["search"] = f"%{search}%"
    where = " AND ".join(clauses)
    with engine.begin() as conn:
        rows = conn.execute(text(f"SELECT logged_at, platform, scraper_name, run_id, level, message, details FROM platform_log_entries WHERE {where} ORDER BY logged_at DESC LIMIT :limit OFFSET :offset"), params).mappings().all()
        total = conn.execute(text(f"SELECT count(*) FROM platform_log_entries WHERE {where}"), {k:v for k,v in params.items() if k not in ("limit","offset")}).scalar_one()
    return {"items": [dict(r) for r in rows], "total": total, "limit": limit, "offset": offset}

@router.get("/logs/metadata")
def log_metadata():
    # Read the small per-month file table, not DISTINCT over millions of log rows.
    with engine.begin() as conn:
        platforms = conn.execute(text("SELECT DISTINCT platform FROM platform_log_files ORDER BY platform")).scalars().all()
        months = conn.execute(text("SELECT DISTINCT to_char(log_month, 'YYYY-MM') FROM platform_log_files ORDER BY 1 DESC")).scalars().all()
    return {"platforms": platforms, "levels": ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"], "months": months}
