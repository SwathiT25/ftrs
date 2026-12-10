from fastapi import APIRouter
from pydantic import BaseModel

from socialmon_backend.services.tiktok_service import (
    get_overview,
    get_pipeline_runs,
)

from socialmon_backend.services.tiktok_keyword_service import (
    get_keywords,
    create_keyword,
    edit_keyword,
    remove_keyword,
    enable_disable_keyword,
)


router = APIRouter(
    prefix="/platforms/tiktok",
    tags=["TikTok"]
)


class KeywordRequest(BaseModel):

    keyword: str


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
def create_keyword_endpoint(
    request: KeywordRequest,
):

    success = create_keyword(
        request.keyword
    )

    return {
        "success": success
    }


@router.put("/keywords/{keyword_id}")
def update_keyword_endpoint(

    keyword_id: int,

    request: KeywordRequest,

):

    success = edit_keyword(

        keyword_id,

        request.keyword,

    )

    return {

        "success": success

    }


@router.delete("/keywords/{keyword_id}")
def delete_keyword_endpoint(

    keyword_id: int,

):

    success = remove_keyword(

        keyword_id

    )

    return {

        "success": success

    }


@router.patch("/keywords/{keyword_id}/toggle")
def toggle_keyword_endpoint(

    keyword_id: int,

):

    success = enable_disable_keyword(

        keyword_id

    )

    return {

        "success": success

    }
