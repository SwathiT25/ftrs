import logging

from fastapi import APIRouter, HTTPException, Query

from socialmon_backend.services.baidu_image_statistics_service import get_statistics

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/platforms/baidu-image/statistics",
    tags=["Baidu Image Statistics"],
)

VALID_RANGES = {"24h", "7d", "30d", "90d", "all"}
VALID_GROUPS = {"hour", "day", "week", "month"}


@router.get("")
def statistics(
    date_range: str = Query("7d", alias="dateRange"),
    pipeline: str = Query("all"),
    group_by: str = Query("day", alias="groupBy"),
):
    if date_range not in VALID_RANGES:
        date_range = "7d"
    if group_by not in VALID_GROUPS:
        group_by = "day"

    try:
        return get_statistics(
            date_range=date_range,
            pipeline=pipeline,
            group_by=group_by,
        )
    except Exception:
        logger.exception("Baidu Image statistics request failed")
        raise HTTPException(
            status_code=500,
            detail="Failed to load Baidu Image statistics",
        )