from fastapi import APIRouter
from pydantic import BaseModel

from socialmon_backend.services.discord_service import (
    get_health,
    get_overview,
    get_pipeline_runs,
)

from socialmon_backend.services.discord_keyword_service import (
    get_keywords,
    create_keyword,
    edit_keyword,
    remove_keyword,
    enable_disable_keyword,
)


router = APIRouter(
    prefix="/platforms/discord",
    tags=["Discord"],
)


class KeywordRequest(BaseModel):
    keyword: str
    group: str = "general"


# ============================================================
# HEALTH / DIAGNOSTICS
# Open http://localhost:8000/platforms/discord/health to see which
# database the backend uses and which keywords/log files it found.
# ============================================================

@router.get("/health")
def health():
    return get_health()


# ============================================================
# OVERVIEW
# ============================================================

@router.get("/overview")
def overview():
    return get_overview()


# ============================================================
# PIPELINE RUNS
# ============================================================

@router.get("/pipeline-runs")
def pipeline_runs():
    return get_pipeline_runs()


# ============================================================
# KEYWORDS
# ============================================================

@router.get("/keywords")
def keywords():
    return get_keywords()


@router.post("/keywords")
def create_keyword_endpoint(request: KeywordRequest):
    return {
        "success": create_keyword(request.keyword, request.group)
    }


@router.put("/keywords/{keyword_id}")
def update_keyword_endpoint(
    keyword_id: int,
    request: KeywordRequest,
):
    return {
        "success": edit_keyword(keyword_id, request.keyword, request.group)
    }


@router.delete("/keywords/{keyword_id}")
def delete_keyword_endpoint(keyword_id: int):
    return {
        "success": remove_keyword(keyword_id)
    }


@router.patch("/keywords/{keyword_id}/toggle")
def toggle_keyword_endpoint(keyword_id: int):
    return {
        "success": enable_disable_keyword(keyword_id)
    }