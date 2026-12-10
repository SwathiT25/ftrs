from fastapi import APIRouter

from socialmon_backend.services.baidu_video_log_service import get_logs, get_log_metadata

router = APIRouter(prefix="/platforms/baidu-video", tags=["Baidu Video Logs"])


@router.get("/logs/metadata")
def log_metadata():
    return get_log_metadata()


@router.get("/logs")
def logs(
    pipeline: str = "all",
    year: str | None = None,
    month: str | None = None,
    day: str | None = None,
    hour: str | None = None,
    level: str | None = None,
    search: str | None = None,
    page: int = 1,
):
    return get_logs(
        pipeline=pipeline,
        year=year or None,
        month=month or None,
        day=day or None,
        hour=int(hour) if hour not in (None, "") else None,
        level=level or None,
        search=search or None,
        page=page,
    )