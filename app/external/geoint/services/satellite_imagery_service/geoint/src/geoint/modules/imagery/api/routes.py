"""Geoprocessing API routing."""

from fastapi import APIRouter

from geoint.modules.imagery.api.conversion import router as conversion_router
from geoint.modules.imagery.api.ml import router as ml_router
from geoint.modules.imagery.application.ml_ops import stop_child_server
from geoint.modules.imagery.api.postgis import router as postgis_router
from geoint.modules.imagery.api.raster import router as raster_router
from geoint.modules.imagery.api.sql import router as sql_router
from geoint.modules.imagery.api.vector import router as vector_router
from geoint.modules.imagery.api.whitebox import router as whitebox_router

router = APIRouter()
router.include_router(whitebox_router)
router.include_router(conversion_router)
router.include_router(raster_router)
router.include_router(vector_router)
router.include_router(postgis_router)
router.include_router(sql_router)
router.include_router(ml_router)

__all__ = [
    "router",
    "whitebox_router",
    "conversion_router",
    "raster_router",
    "vector_router",
    "postgis_router",
    "sql_router",
    "ml_router",
    "stop_child_server",
]

