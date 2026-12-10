from fastapi import APIRouter
from pydantic import BaseModel

from socialmon_backend.services.baidu_tieba_service import (
    get_overview,
    get_pipeline_runs,
)

from socialmon_backend.services.baidu_tieba_config_service import describe_source

from socialmon_backend.services.baidu_tieba_keyword_service import (
    get_keywords,
    create_keyword,
    edit_keyword,
    remove_keyword,
    enable_disable_keyword,
)


router = APIRouter(
    prefix="/platforms/baidu-tieba",
    tags=["Baidu Tieba"],
)


class KeywordRequest(BaseModel):
    keyword: str
    group: str = "general"


class KeywordUpdateRequest(BaseModel):
    keyword: str
    # None = keep the keyword in its current category.
    group: str | None = None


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


@router.get("/keywords/debug")
def keywords_debug():
    """Shows where the keywords come from (monitor_targets) and how many there are."""
    return describe_source()


@router.post("/keywords")
def create_keyword_endpoint(request: KeywordRequest):
    return {
        "success": create_keyword(
            request.keyword,
            request.group,
        )
    }


@router.put("/keywords/{keyword_id}")
def update_keyword_endpoint(
    keyword_id: int,
    request: KeywordUpdateRequest,
):
    return {
        "success": edit_keyword(
            keyword_id,
            request.keyword,
            request.group,
        )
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