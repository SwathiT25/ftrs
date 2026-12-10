import traceback

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

# Services are imported INSIDE each endpoint so this router always loads
# (no more 404). If a service has a broken import, the endpoint returns a
# 500 with the exact reason instead.

router = APIRouter(
    prefix="/platforms/rocket-chat",
    tags=["Rocket.Chat"],
)


class ChannelRequest(BaseModel):
    name: str
    channel_id: str


def _fail(exc: Exception):
    traceback.print_exc()
    raise HTTPException(
        status_code=500,
        detail=f"{type(exc).__name__}: {exc}",
    )


# ---------------- OVERVIEW ----------------

@router.get("/overview")
def overview():
    try:
        from socialmon_backend.services.rocketchat_service import get_overview
        return get_overview()
    except Exception as exc:
        _fail(exc)


# ---------------- PIPELINE RUNS ----------------

@router.get("/pipeline-runs")
def pipeline_runs():
    try:
        from socialmon_backend.services.rocketchat_service import get_pipeline_runs
        return get_pipeline_runs()
    except Exception as exc:
        _fail(exc)


# ---------------- DEBUG ----------------

@router.get("/debug")
def debug():
    try:
        from socialmon_backend.services.rocketchat_debug_service import get_debug
        return get_debug()
    except Exception as exc:
        _fail(exc)


# ---------------- CHANNELS (config.json only, no DB) ----------------

@router.get("/channels")
def channels():
    try:
        from socialmon_backend.services.rocketchat_channel_service import get_channels
        return get_channels()
    except Exception as exc:
        _fail(exc)


@router.post("/channels")
def create_channel_endpoint(request: ChannelRequest):
    try:
        from socialmon_backend.services.rocketchat_channel_service import create_channel
        return {"success": create_channel(request.name, request.channel_id)}
    except Exception as exc:
        _fail(exc)


@router.put("/channels/{channel_pk}")
def update_channel_endpoint(channel_pk: int, request: ChannelRequest):
    try:
        from socialmon_backend.services.rocketchat_channel_service import edit_channel
        return {"success": edit_channel(channel_pk, request.name, request.channel_id)}
    except Exception as exc:
        _fail(exc)


@router.delete("/channels/{channel_pk}")
def delete_channel_endpoint(channel_pk: int):
    try:
        from socialmon_backend.services.rocketchat_channel_service import remove_channel
        return {"success": remove_channel(channel_pk)}
    except Exception as exc:
        _fail(exc)


@router.patch("/channels/{channel_pk}/toggle")
def toggle_channel_endpoint(channel_pk: int):
    try:
        from socialmon_backend.services.rocketchat_channel_service import enable_disable_channel
        return {"success": enable_disable_channel(channel_pk)}
    except Exception as exc:
        _fail(exc)