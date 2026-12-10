from fastapi import APIRouter
from pydantic import BaseModel

from socialmon_backend.services.weibo_service import get_overview, get_pipeline_runs
from socialmon_backend.services.weibo_sync_service import sync_all, maybe_sync
from socialmon_backend.services.weibo_keyword_service import (
    get_keywords,
    create_keyword,
    edit_keyword,
    remove_keyword,
    enable_disable_keyword,
)

router = APIRouter(prefix="/platforms/weibo", tags=["Weibo"])


class KeywordRequest(BaseModel):
    keyword: str


@router.get("/overview")
def overview():
    maybe_sync()
    return get_overview()


@router.get("/pipeline-runs")
def pipeline_runs():
    maybe_sync()
    return get_pipeline_runs()


@router.post("/sync")
def sync():
    """Import scraper.log runs into the DB (keywords live in monitor_targets, not synced)."""
    return sync_all()


@router.get("/keywords")
def keywords():
    return get_keywords()


@router.post("/keywords")
def create_keyword_endpoint(request: KeywordRequest):
    return {"success": create_keyword(request.keyword)}


@router.put("/keywords/{keyword_id}")
def update_keyword_endpoint(keyword_id: int, request: KeywordRequest):
    return {"success": edit_keyword(keyword_id, request.keyword)}


@router.delete("/keywords/{keyword_id}")
def delete_keyword_endpoint(keyword_id: int):
    return {"success": remove_keyword(keyword_id)}


@router.patch("/keywords/{keyword_id}/toggle")
def toggle_keyword_endpoint(keyword_id: int):
    return {"success": enable_disable_keyword(keyword_id)}