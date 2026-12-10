from fastapi import APIRouter, Depends

from socialmon_backend.dependencies import get_current_user
from socialmon_backend.models import PipelineFailure
from socialmon_backend.services.notification_service import get_pipeline_failures


router = APIRouter(
    prefix="/api/notifications",
    tags=["Notifications"],
    dependencies=[Depends(get_current_user)],
)


@router.get("/pipeline-failures", response_model=list[PipelineFailure])
def pipeline_failures():

    return get_pipeline_failures()
