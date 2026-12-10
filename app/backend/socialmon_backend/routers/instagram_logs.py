from fastapi import APIRouter

from socialmon_backend.services.instagram_log_service import get_logs, get_log_metadata


router = APIRouter()

@router.get("/logs/metadata")
def log_metadata():
    return get_log_metadata()


@router.get("/logs")
def logs(

    pipeline: str = "all",

    year: str | None = None,

    month: str | None = None,

    day: str | None = None,

    hour: int | None = None,

    level: str | None = None,

    search: str | None = None,

    page: int = 1,

):

    return get_logs(

        pipeline=pipeline,

        year=year,

        month=month,

        day=day,

        hour=hour,

        level=level,

        search=search,

        page=page,

    )
