from fastapi import APIRouter, Depends
from pydantic import BaseModel

from socialmon_backend.dependencies import get_current_user
from socialmon_backend.services.snapchat_service import (
    get_overview,
    get_pipeline_runs,
)

from socialmon_backend.services.snapchat_keyword_service import (
    get_keywords,
    create_keyword,
    edit_keyword,
    remove_keyword,
    enable_disable_keyword,
)

from socialmon_backend.services.snapchat_statistics_service import get_statistics

from socialmon_backend.services.snapchat_log_service import (
    get_log_metadata,
    get_logs,
)


router = APIRouter(
    prefix="/platforms/snapchat",
    tags=["Snapchat"],
    dependencies=[Depends(get_current_user)],
)

class KeywordRequest(BaseModel):
    
    keyword: str


class SourceRequest(BaseModel):
    
    name: str

    url: str


@router.get("/overview")
def overview():

    return get_overview()


@router.get("/pipeline-runs")
def pipeline_runs():

    return get_pipeline_runs()

@router.get("/statistics")
def statistics(
    date_range: str = "7d",
    pipeline: str = "all",
    group_by: str = "day",
):
    return get_statistics(
        date_range=date_range,
        pipeline=pipeline,
        group_by=group_by,
    )


@router.get("/logs/metadata")
def log_metadata():
    return get_log_metadata()

@router.get("/logs")
def logs(
    pipeline: str = "all",
    year: str | None = None,
    month: int | None = None,
    day: int | None = None,
    hour: int | None = None,
    level: str | None = None,
    search: str | None = None,
    page: int = 1,
):
    return get_logs(
        pipeline=pipeline,
        year=year,
        month=month,
        day=day,
        hour=hour,
        level=level,
        search=search,
        page=page,
    )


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

