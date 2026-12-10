from fastapi import APIRouter, Depends

from socialmon_backend.dependencies import get_current_user
from socialmon_backend.services.youtube_service import get_overview


router = APIRouter(
    prefix="/api/platforms/youtube",
    tags=["YouTube"],
    dependencies=[Depends(get_current_user)],
)


@router.get("/overview")
def overview():

    return get_overview()