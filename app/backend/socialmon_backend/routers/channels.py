from fastapi import APIRouter, Depends
from socialmon_backend.services.channel_service import (
    get_channels,
    create_channel,
    edit_channel,
    remove_channel,
    enable_disable_channel,
)

from socialmon_backend.dependencies import get_current_user
from pydantic import BaseModel


class CreateChannelRequest(BaseModel):

    name: str

    url: str

    channel_id: str


class UpdateChannelRequest(BaseModel):

    name: str

    url: str

    channel_id: str

router = APIRouter(
    prefix="/api/channels",
    tags=["Channels"],
    dependencies=[Depends(get_current_user)],
)


@router.get("")
def channels():

    return get_channels()


@router.post("")
def add_channel_endpoint(
    request: CreateChannelRequest,
):

    success = create_channel(
        request.name,
        request.url,
        request.channel_id,
    )

    return {
        "success": success,
    }


@router.put("/{channel_id}")
def update_channel_endpoint(
    channel_id: int,
    request: UpdateChannelRequest,
):

    success = edit_channel(
        channel_id,
        request.name,
        request.url,
        request.channel_id,
    )

    return {
        "success": success,
    }


@router.delete("/{channel_id}")
def delete_channel_endpoint(
    channel_id: int,
):

    success = remove_channel(channel_id)

    return {
        "success": success,
    }


@router.patch("/{channel_id}/toggle")
def toggle_channel_endpoint(
    channel_id: int,
):

    success = enable_disable_channel(channel_id)

    return {
        "success": success,
    }