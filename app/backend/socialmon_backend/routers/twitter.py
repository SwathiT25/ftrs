from fastapi import APIRouter
from pydantic import BaseModel

from socialmon_backend.services.twitter_service import (
    get_overview,
    get_pipeline_runs,
)

from socialmon_backend.services.twitter_profile_service import (
    get_profiles,
    create_profile,
    edit_profile,
    remove_profile,
    enable_disable_profile,
)

router = APIRouter(
    prefix="/platforms/twitter",
    tags=["Twitter"]
)


class ProfileRequest(BaseModel):
    username: str


@router.get("/overview")
def overview():
    return get_overview()


@router.get("/pipeline-runs")
def pipeline_runs():
    return get_pipeline_runs()


@router.get("/profiles")
def profiles():
    return get_profiles()


@router.post("/profiles")
def create_profile_endpoint(request: ProfileRequest):
    success = create_profile(request.username)
    return {"success": success}


@router.put("/profiles/{profile_id}")
def update_profile_endpoint(profile_id: int, request: ProfileRequest):
    success = edit_profile(profile_id, request.username)
    return {"success": success}


@router.delete("/profiles/{profile_id}")
def delete_profile_endpoint(profile_id: int):
    success = remove_profile(profile_id)
    return {"success": success}


@router.patch("/profiles/{profile_id}/toggle")
def toggle_profile_endpoint(profile_id: int):
    success = enable_disable_profile(profile_id)
    return {"success": success}