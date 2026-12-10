"""Change detection module API."""

from fastapi import APIRouter
from geoint.modules.medium_resolution.api.change_client import router as changedetect_router
from geoint.modules.medium_resolution.api.change_outputs import router as assistant_outputs_router

router = APIRouter()
router.include_router(changedetect_router)
router.include_router(assistant_outputs_router)

__all__ = ["router", "changedetect_router", "assistant_outputs_router"]

