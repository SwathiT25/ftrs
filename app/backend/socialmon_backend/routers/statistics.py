from fastapi import APIRouter, Depends

from socialmon_backend.dependencies import get_current_user
from socialmon_backend.services.statistics_service import get_statistics

router = APIRouter(
    # /api like every other platform router: the page calls /api/youtube/statistics (it was served at
    # /youtube/statistics, so the YouTube Statistics page got 404 and showed "--").
    prefix="/api/youtube/statistics",
    tags=["Statistics"],
    dependencies=[Depends(get_current_user)],
)


@router.get("")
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