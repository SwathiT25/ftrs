from fastapi import APIRouter

from socialmon_backend.services.facebook_statistics_service import get_statistics


router = APIRouter(
    prefix="/platforms/facebook/statistics",
    tags=["Facebook Statistics"],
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
