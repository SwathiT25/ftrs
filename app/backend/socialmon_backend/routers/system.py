from fastapi import APIRouter, Depends, Query

from socialmon_backend.dependencies import get_current_user
from socialmon_backend.services.system_service import get_platforms, get_pipeline_runs, get_pipeline_summary
from socialmon_backend.services.process_pipeline_service import (
    get_latest_process_pipeline_summary,
    get_process_pipeline_history,
)


router = APIRouter(
    prefix="/api",
    tags=["System"],
    dependencies=[Depends(get_current_user)],
)


@router.get("/platforms")
def list_platforms():

    return get_platforms()

@router.get("/pipeline-summary")
def pipeline_summary():
    return get_pipeline_summary()

@router.get("/pipeline-runs")
def pipeline_runs():
    return get_pipeline_runs()


@router.get("/system/process-pipeline-summary")
def process_pipeline_summary():
    """
    Returns the latest end-to-end pipeline run timing across all processes:
    Data Scraping → Translation → Embedding.
    Displayed on the main Platform Overview dashboard.
    """
    return get_latest_process_pipeline_summary()


@router.get("/system/process-pipeline-history")
def process_pipeline_history(
    limit: int = Query(default=10, ge=1, le=50),
):
    """
    Returns the last `limit` pipeline run records, ordered most recent first.
    Used for historical trend comparison on the dashboard.
    """
    return get_process_pipeline_history(limit=limit)