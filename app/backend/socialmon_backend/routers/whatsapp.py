from fastapi import APIRouter
from pydantic import BaseModel

from socialmon_backend.services.whatsapp_service import (
    get_overview,
    get_pipeline_runs,
)

from socialmon_backend.services.whatsapp_channel_service import (
    get_channels,
    create_channel,
    edit_channel,
    remove_channel,
    enable_disable_channel,
)

from socialmon_backend.services.whatsapp_statistics_service import get_statistics

from socialmon_backend.services.whatsapp_log_service import (
    get_log_metadata,
    get_logs,
)


router = APIRouter(
    prefix="/platforms/whatsapp",
    tags=["WhatsApp"]
)


class ChannelRequest(BaseModel):

    name: str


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


#
# WhatsApp only needs channel monitoring (matches the channels configured
# in data-scraping.py's config.json under "whatsapp.channels") — there is
# no keyword monitoring for WhatsApp.
#

@router.get("/channels")
def channels():

    return get_channels()


@router.post("/channels")
def create_channel_endpoint(
    request: ChannelRequest,
):

    success = create_channel(
        request.name,
    )

    return {
        "success": success
    }


@router.put("/channels/{channel_id}")
def update_channel_endpoint(

    channel_id: int,

    request: ChannelRequest,

):

    success = edit_channel(

        channel_id,

        request.name,

    )

    return {

        "success": success

    }


@router.delete("/channels/{channel_id}")
def delete_channel_endpoint(

    channel_id: int,

):

    success = remove_channel(

        channel_id

    )

    return {

        "success": success

    }


@router.patch("/channels/{channel_id}/toggle")
def toggle_channel_endpoint(

    channel_id: int,

):

    success = enable_disable_channel(

        channel_id

    )

    return {

        "success": success

    }
