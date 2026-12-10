from fastapi import APIRouter, Depends

from socialmon_backend.dependencies import get_current_user
from socialmon_backend.services.linkedin_statistics_service import get_statistics


router = APIRouter(
    prefix="/platforms/linkedin/statistics",
    tags=["LinkedIn Statistics"],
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