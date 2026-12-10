from fastapi import APIRouter
from pydantic import BaseModel

from socialmon_backend.services.element_service import (
    get_overview,
    get_pipeline_runs,
    get_debug,
)

from socialmon_backend.services.element_room_service import (
    get_rooms,
    create_room,
    edit_room,
    remove_room,
    enable_disable_room,
)


def sync_all(force: bool = False):
    """Imported lazily so a problem with the sync module can never stop the
    whole Element router (overview / pipeline-runs / rooms) from loading."""
    try:
        from socialmon_backend.services.element_sync_service import sync_all as _sync_all
    except Exception as exc:
        return {"error": f"element_sync_service could not be imported: {exc}"}
    return _sync_all(force=force)


router = APIRouter(
    prefix="/platforms/element",
    tags=["Element"],
)


class RoomRequest(BaseModel):
    room_name: str
    matrix_room_id: str          # !roomid:server or #alias:server
    room_alias: str | None = None


# ============================================================
# OVERVIEW
# ============================================================

@router.get("/overview")
def overview():
    return get_overview()


# ============================================================
# PIPELINE RUNS
# ============================================================

@router.get("/pipeline-runs")
def pipeline_runs():
    return get_pipeline_runs()


# ============================================================
# ROOMS
# ============================================================

@router.get("/rooms")
def rooms():
    return get_rooms()


@router.post("/rooms")
def create_room_endpoint(request: RoomRequest):
    return {
        "success": create_room(
            request.room_name, request.matrix_room_id, request.room_alias
        )
    }


@router.put("/rooms/{room_pk}")
def update_room_endpoint(room_pk: int, request: RoomRequest):
    return {
        "success": edit_room(
            room_pk, request.room_name, request.matrix_room_id, request.room_alias
        )
    }


@router.delete("/rooms/{room_pk}")
def delete_room_endpoint(room_pk: int):
    return {"success": remove_room(room_pk)}


@router.patch("/rooms/{room_pk}/toggle")
def toggle_room_endpoint(room_pk: int):
    return {"success": enable_disable_room(room_pk)}


# ============================================================
# SYNC + DEBUG
# ============================================================

@router.post("/sync")
def sync_now():
    """Force rooms.json -> SQLite and runs -> Postgres sync, return what happened."""
    return sync_all(force=True)


@router.get("/debug")
def debug():
    """Which folder / DB / log files / rooms.json the backend is actually reading."""
    return get_debug()