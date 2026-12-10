from fastapi import APIRouter

from socialmon_backend.services.rocketchat_statistics_service import get_statistics

router = APIRouter(
    prefix="/platforms/rocket-chat/statistics",
    tags=["Rocket.Chat Statistics"],
)


@router.get("")
def statistics(
    dateRange: str | None = None,   # what the React app sends
    groupBy: str | None = None,     # what the React app sends
    date_range: str | None = None,  # snake_case also accepted
    group_by: str | None = None,
    pipeline: str = "all",
):
    return get_statistics(
        date_range=dateRange or date_range or "7d",
        pipeline=pipeline,
        group_by=groupBy or group_by or "day",
    )