from fastapi import APIRouter

from socialmon_backend.services.chirpwire_statistics_service import get_statistics


router = APIRouter(
    prefix="/platforms/chirpwire/statistics",
    tags=["ChirpWire Statistics"],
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
