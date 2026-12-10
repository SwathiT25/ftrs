from fastapi import APIRouter

from socialmon_backend.services.baidu_tieba_statistics_service import get_statistics

router = APIRouter(
    prefix="/platforms/baidu-tieba/statistics",
    tags=["Baidu Tieba Statistics"],
)


@router.get("")
def statistics(
    date_range: str = "7d",
    pipeline: str = "all",
    group_by: str = "day",
    # The frontend filters object uses camelCase names; accept those too so
    # changing the Date Range / Group By dropdowns actually has an effect.
    dateRange: str | None = None,
    groupBy: str | None = None,
):
    return get_statistics(
        date_range=dateRange or date_range,
        pipeline=pipeline,
        group_by=groupBy or group_by,
    )