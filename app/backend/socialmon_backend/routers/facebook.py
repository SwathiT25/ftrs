from fastapi import APIRouter
from pydantic import BaseModel

from socialmon_backend.services.facebook_service import (
    get_overview,
    get_pipeline_runs,
)

from socialmon_backend.services.facebook_keyword_service import (
    get_keywords,
    create_keyword,
    edit_keyword,
    remove_keyword,
    enable_disable_keyword,
)

from socialmon_backend.services.facebook_profile_service import (
    get_profiles,
    create_profile,
    edit_profile,
    remove_profile,
    enable_disable_profile,
)


router = APIRouter(
    prefix="/platforms/facebook",
    tags=["Facebook"]
)


class KeywordRequest(BaseModel):

    keyword: str


class ProfileRequest(BaseModel):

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


@router.get("/profiles")
def profiles():

    return get_profiles()


@router.post("/profiles")
def create_profile_endpoint(

    request: ProfileRequest,

):

    success = create_profile(

        request.name,

        request.url,

    )

    return {

        "success": success

    }


@router.put("/profiles/{profile_id}")
def update_profile_endpoint(

    profile_id: int,

    request: ProfileRequest,

):

    success = edit_profile(

        profile_id,

        request.name,

        request.url,

    )

    return {

        "success": success

    }


@router.delete("/profiles/{profile_id}")
def delete_profile_endpoint(

    profile_id: int,

):

    success = remove_profile(

        profile_id

    )

    return {

        "success": success

    }


@router.patch("/profiles/{profile_id}/toggle")
def toggle_profile_endpoint(

    profile_id: int,

):

    success = enable_disable_profile(

        profile_id

    )

    return {

        "success": success

    }
