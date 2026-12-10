from fastapi import APIRouter

from socialmon_backend.services.truecaller_statistics_service import get_statistics

router = APIRouter(
    prefix="/platforms/truecaller/statistics",
    tags=["Truecaller Statistics"],
)


@router.get("")
def statistics(
    date_range: str = "7d",
    pipeline: str = "all",
    group_by: str = "day",
    # The Truecaller page sends camelCase names (dateRange / groupBy); without these two the router ignored the Date Range and
    # Group By dropdowns and always answered 7d by day. Same pattern as baidu_tieba_statistics.py.
    dateRange: str | None = None,
    groupBy: str | None = None,
):
    return get_statistics(
        date_range=dateRange or date_range,
        pipeline=pipeline,
        group_by=groupBy or group_by,
    )
