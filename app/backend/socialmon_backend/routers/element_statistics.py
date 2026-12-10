from fastapi import APIRouter, Query

from socialmon_backend.services.element_statistics_service import get_statistics

router = APIRouter(
    prefix="/platforms/element/statistics",
    tags=["Element Statistics"],
)


@router.get("")
def statistics(
    # The frontend sends camelCase (dateRange / groupBy); snake_case still works.
    date_range: str = Query("7d", alias="dateRange"),
    pipeline: str = "all",
    group_by: str = Query("day", alias="groupBy"),
):
    return get_statistics(date_range=date_range, pipeline=pipeline, group_by=group_by)