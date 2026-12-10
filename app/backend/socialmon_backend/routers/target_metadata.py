from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from socialmon_backend.dependencies import get_current_user
from socialmon_backend.services.target_metadata_service import (
    delete_target_metadata,
    get_target_metadata,
    record_target_added,
    rename_target_metadata,
    toggle_favorite,
)

router = APIRouter(
    prefix="/api/target-meta",
    tags=["Target Metadata & Favorites"],
    dependencies=[Depends(get_current_user)],
)


class TargetKeyRequest(BaseModel):
    platform: str
    target_type: str
    target_key: str


class RenameTargetKeyRequest(BaseModel):
    platform: str
    target_type: str
    old_key: str
    new_key: str


@router.get("")
def get_metadata_endpoint(
    platform: str = Query(..., description="Platform key, e.g. youtube, twitter, telegram"),
    target_type: str = Query(..., description="Target type, e.g. keyword, channel, profile, hashtag, source, room, number"),
    current_user: dict = Depends(get_current_user),
):
    return get_target_metadata(current_user, platform, target_type)


@router.post("/favorite/toggle")
def toggle_favorite_endpoint(
    req: TargetKeyRequest,
    current_user: dict = Depends(get_current_user),
):
    favorited = toggle_favorite(current_user, req.platform, req.target_type, req.target_key)
    return {"success": True, "favorited": favorited}


@router.post("/record-added")
def record_added_endpoint(
    req: TargetKeyRequest,
    current_user: dict = Depends(get_current_user),
):
    result = record_target_added(current_user, req.platform, req.target_type, req.target_key)
    return {"success": True, **result}


@router.post("/rename")
def rename_metadata_endpoint(
    req: RenameTargetKeyRequest,
):
    rename_target_metadata(req.platform, req.target_type, req.old_key, req.new_key)
    return {"success": True}


@router.post("/delete")
def delete_metadata_endpoint(
    req: TargetKeyRequest,
):
    delete_target_metadata(req.platform, req.target_type, req.target_key)
    return {"success": True}
