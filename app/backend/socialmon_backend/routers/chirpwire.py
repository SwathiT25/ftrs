from fastapi import APIRouter
from pydantic import BaseModel

from socialmon_backend.services.chirpwire_service import (
    get_overview,
    get_pipeline_runs,
)

from socialmon_backend.services.chirpwire_hashtag_service import (
    get_hashtags,
    create_hashtag,
    edit_hashtag,
    remove_hashtag,
    enable_disable_hashtag,
)


router = APIRouter(
    prefix="/platforms/chirpwire",
    tags=["ChirpWire"]
)


class HashtagRequest(BaseModel):

    hashtag: str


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
        request.hashtag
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

        request.hashtag,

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
