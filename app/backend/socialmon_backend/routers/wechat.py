from fastapi import APIRouter
from pydantic import BaseModel

from socialmon_backend.services.wechat_keyword_service import (
    create_keyword,
    edit_keyword,
    enable_disable_keyword,
    get_keywords,
    remove_keyword,
)
from socialmon_backend.services.wechat_service import (
    get_overview,
    get_pipeline_runs,
)

router = APIRouter(
    prefix="/platforms/wechat",
    tags=["WeChat"],
)


class KeywordRequest(BaseModel):
    keyword: str
    group: str = "general"


@router.get("/overview")
def overview():
    return get_overview()


@router.get("/pipeline-runs")
def pipeline_runs():
    return get_pipeline_runs()


@router.get("/keywords")
def keywords():
    return get_keywords()


@router.post("/keywords")
def create_keyword_endpoint(request: KeywordRequest):
    return {
        "success": create_keyword(request.keyword),
    }


@router.put("/keywords/{keyword_id}")
def update_keyword_endpoint(
    keyword_id: int,
    request: KeywordRequest,
):
    return {
        "success": edit_keyword(keyword_id, request.keyword),
    }


@router.delete("/keywords/{keyword_id}")
def delete_keyword_endpoint(keyword_id: int):
    return {
        "success": remove_keyword(keyword_id),
    }


@router.patch("/keywords/{keyword_id}/toggle")
def toggle_keyword_endpoint(keyword_id: int):
    return {
        "success": enable_disable_keyword(keyword_id),
    }
