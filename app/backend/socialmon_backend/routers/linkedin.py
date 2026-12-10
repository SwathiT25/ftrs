from fastapi import APIRouter, Depends
from pydantic import BaseModel

from socialmon_backend.dependencies import get_current_user
from socialmon_backend.services.linkedin_service import (
    get_overview,
    get_pipeline_runs,
)

from socialmon_backend.services.linkedin_keyword_service import (
    get_keywords,
    create_keyword,
    edit_keyword,
    remove_keyword,
    enable_disable_keyword,
)

from socialmon_backend.services.linkedin_source_service import (
    get_sources,
    create_source,
    edit_source,
    remove_source,
    enable_disable_source,
)


router = APIRouter(
    prefix="/platforms/linkedin",
    tags=["LinkedIn"],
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


@router.get("/sources")
def sources():

    return get_sources()

@router.post("/sources")
def create_source_endpoint(

    request: SourceRequest,

):

    success = create_source(

        request.name,

        request.url,

    )

    return {

        "success": success

    }


@router.put("/sources/{source_id}")
def update_source_endpoint(

    source_id: int,

    request: SourceRequest,

):

    success = edit_source(

        source_id,

        request.name,

        request.url,

    )

    return {

        "success": success

    }


@router.delete("/sources/{source_id}")
def delete_source_endpoint(

    source_id: int,

):

    success = remove_source(

        source_id,

    )

    return {

        "success": success

    }


@router.patch("/sources/{source_id}/toggle")
def toggle_source_endpoint(

    source_id: int,

):

    success = enable_disable_source(

        source_id,

    )

    return {

        "success": success

    }