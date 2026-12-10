from fastapi import APIRouter
from pydantic import BaseModel
from typing import Optional

from socialmon_backend.services.telegram_service import (
    get_overview,
    get_pipeline_runs,
)

from socialmon_backend.services.telegram_channel_service import (
    get_channels,
    create_channel,
    edit_channel,
    remove_channel,
    enable_disable_channel,
)

from socialmon_backend.services.telegram_statistics_service import get_statistics

from socialmon_backend.services.telegram_log_service import (
    get_log_metadata,
    get_logs,
)

router = APIRouter(
    prefix="/platforms/telegram",
    tags=["Telegram"]
)


class ChannelRequest(BaseModel):
    name: str
    url: Optional[str] = ""
    channel_id: str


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
    pipeline: str = "telegram_pipeline",
    year: Optional[str] = None,
    month: Optional[int] = None,
    day: Optional[int] = None,
    hour: Optional[int] = None,
    level: Optional[str] = None,
    search: Optional[str] = None,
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


@router.get("/channels")
def channels():
    return get_channels()


@router.post("/channels")
def create_channel_endpoint(request: ChannelRequest):
    success = create_channel(
        request.name,
        request.url or "",
        request.channel_id,
    )
    return {"success": success}


@router.put("/channels/{channel_id}")
def update_channel_endpoint(channel_id: int, request: ChannelRequest):
    success = edit_channel(
        channel_id,
        request.name,
        request.url or "",
        request.channel_id,
    )
    return {"success": success}


@router.delete("/channels/{channel_id}")
def delete_channel_endpoint(channel_id: int):
    success = remove_channel(channel_id)
    return {"success": success}


@router.patch("/channels/{channel_id}/toggle")
def toggle_channel_endpoint(channel_id: int):
    success = enable_disable_channel(channel_id)
    return {"success": success}
