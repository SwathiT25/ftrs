from fastapi import APIRouter
from pydantic import BaseModel

from socialmon_backend.services.instagram_service import (
    get_overview,
    get_pipeline_runs,
)

from socialmon_backend.services.instagram_hashtag_service import (
    get_hashtags,
    create_hashtag,
    edit_hashtag,
    remove_hashtag,
    enable_disable_hashtag,
)

from socialmon_backend.services.instagram_profile_service import (
    get_profiles,
    create_profile,
    edit_profile,
    remove_profile,
    enable_disable_profile,
)


router = APIRouter(
    prefix="/platforms/instagram",
    tags=["Instagram"]
)


class HashtagRequest(BaseModel):

    keyword: str


class ProfileRequest(BaseModel):

    profile: str


@router.get("/overview")
def overview():

    return get_overview()


@router.get("/pipeline-runs")
def pipeline_runs():

    return get_pipeline_runs()


@router.get("/hashtags")
def hashtags():

    return get_hashtags()


@router.post("/hashtags")
def create_hashtag_endpoint(
    request: HashtagRequest,
):

    success = create_hashtag(
        request.keyword
    )

    return {
        "success": success
    }


@router.put("/hashtags/{hashtag_id}")
def update_hashtag_endpoint(

    hashtag_id: int,

    request: HashtagRequest,

):

    success = edit_hashtag(

        hashtag_id,

        request.keyword,

    )

    return {

        "success": success

    }


@router.delete("/hashtags/{hashtag_id}")
def delete_hashtag_endpoint(

    hashtag_id: int,

):

    success = remove_hashtag(

        hashtag_id

    )

    return {

        "success": success

    }


@router.patch("/hashtags/{hashtag_id}/toggle")
def toggle_hashtag_endpoint(

    hashtag_id: int,

):

    success = enable_disable_hashtag(

        hashtag_id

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

        request.profile,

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

        request.profile,

    )

    return {

        "success": success

    }


@router.delete("/profiles/{profile_id}")
def delete_profile_endpoint(

    profile_id: int,

):

    success = remove_profile(

        profile_id,

    )

    return {

        "success": success

    }


@router.patch("/profiles/{profile_id}/toggle")
def toggle_profile_endpoint(

    profile_id: int,

):

    success = enable_disable_profile(

        profile_id,

    )

    return {

        "success": success

    }
