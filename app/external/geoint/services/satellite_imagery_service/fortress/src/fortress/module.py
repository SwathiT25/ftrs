"""Fortress_SICD module manifest — what this customer registers into GeoInt."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from geoint.sdk import (
    SDK_VERSION,
    GuardScope,
    JobSpec,
    ModuleManifest,
    PublicInfo,
    RouterSpec,
    host,
)

from . import __version__
from ._config import module_defaults
from fortress.platform.policy import FortressAccessPolicy
from fortress.platform.regions import region_resolvers
from fortress.modules.assistant.vocabulary import FortressAssistantVocabulary
from fortress.modules.medium_resolution.border_blocks.api.borders import router as borders_router
from fortress.modules.medium_resolution.border_blocks.api.policy import route_policies as border_route_policies
from fortress.modules.medium_resolution.border_blocks.infrastructure.reference import warm_in_background as warm_border_models
from fortress.modules.medium_resolution.border_blocks.infrastructure.store import register_auto as register_border_auto_targets
from fortress.modules.imagery.mosaics.backend import FortressMosaicBackend
from fortress.modules.imagery.feeds.api.policy import route_policies as feeds_route_policies
from fortress.modules.imagery.feeds.api.routes import router as feeds_router
from fortress.modules.medium_resolution.api.flight_policy import route_policies as flight_route_policies
from fortress.modules.medium_resolution.api.flight_routes import router as flight_router
from fortress.modules.imagery.ingestion.api.internal import router as imagery_internal_router
from fortress.modules.nightlight.api.internal import router as nightlight_internal_router
from fortress.modules.nightlight.api.policy import route_policies as nightlight_route_policies
from fortress.modules.nightlight.api.routes import router as nightlight_router
from fortress.modules.osm.api.internal import router as osm_internal_router
from fortress.modules.osm.api.policy import route_policies as osm_route_policies
from fortress.modules.osm.api.monitor import router as osm_monitor_router
from fortress.modules.osm.application.monitor_facts import overview_checks as osm_overview_checks
from fortress.modules.osm.api.routes import router as osm_router
from fortress.modules.osm.infrastructure.store import ensure_schema as ensure_osm_schema
from fortress.modules.weather.api.policy import route_policies as weather_route_policies
from fortress.modules.weather.api.routes import router as weather_router
from fortress.modules.satellite_basemap.api.policy import route_policies as satellite_basemap_route_policies
from fortress.modules.satellite_basemap.api.routes import router as satellite_basemap_router
from fortress.modules.help.api.policy import route_policies as help_route_policies
from fortress.modules.help.api.routes import router as help_router
from .hooks import FortressHooks

logger = logging.getLogger("geoint")

MODULE_ID = "fortress_sicd"

# Module-owned URL space (matched after the /api/v1/satellite mirror prefix is stripped).
_MODULE_PREFIXES = (
    "/fortress", "/change-runs", "/alerts", "/mosaics", "/trend", "/duckdb-ingest",
    "/rag", "/query", "/chat", "/assistant", "/api/v1/query",
    "/changedetect",
)
# Shared GeoInt GIS routes the module may *also* protect (pack option ``protect_core_gis``).
_SHARED_GIS_PREFIXES = (
    "/conversion", "/vector", "/raster", "/whitebox", "/sql", "/postgis", "/ml", "/stitching",
    "/algorithms", "/run", "/shutdown", "/docs", "/redoc", "/openapi.json",
)
_PUBLIC_PATHS = ("/health", "/api/v1/health", "/rag/health", "/rag/api/v1/health", "/customer")


# --------------------------------------------------------------------------- background jobs
def _start_bootstrap(app: Any):
    from fortress.modules.imagery.ingestion.application.bootstrap import _bootstrap_production_data
    from fortress.modules.imagery.mosaics.catalog import ensure_all_catalog_schemas, sync_live_filesystem

    settings = host.settings()

    async def bootstrap() -> None:
        try:
            await asyncio.to_thread(_bootstrap_production_data, settings)
        except Exception:
            # A missing/unavailable NAS must not take down the UI. The next
            # production restart or a manual pre-ingest sync can retry it.
            logger.exception("Production NAS bootstrap failed; continuing with available catalogs")
            try:
                ensure_all_catalog_schemas()
                sync_live_filesystem()
            except Exception:
                logger.exception("Live filesystem catalog recovery also failed")

    return asyncio.create_task(bootstrap())


async def _stop_bootstrap(task: asyncio.Task) -> None:
    if not task.done():
        task.cancel()


def _public_info() -> PublicInfo:
    d = module_defaults()
    return PublicInfo(
        id=MODULE_ID,
        display_name="Fortress_SICD",
        version=__version__,
        branding=d.get("branding", {}),
        terminology=d.get("terminology", {}),
        features=d.get("features", {}),
    )


def _register_monitoring() -> None:
    """Hand GeoInt the monitoring behaviour (routes, scheduler, regrid, review layer) through the SDK port; GeoInt never imports this package."""
    from geoint.sdk import monitoring

    from .api.routes import _db_change_geojson, router
    from .modules.medium_resolution.daily_scan.application.pipeline import _fortress_runtime_enabled, scheduler_loop
    from fortress.modules.medium_resolution.change_detection.alerts.projection import build_alert_export, sync_alerts_projection
    from .modules.imagery.maintenance.application.regrid import start_in_background
    from .modules.medium_resolution.scans.place_trigger import analyses_root

    monitoring.register(monitoring.MonitoringProvider(
        router=router, scheduler_loop=scheduler_loop, start_regrid=start_in_background,
        runtime_enabled=_fortress_runtime_enabled, change_geojson=_db_change_geojson,
        sync_alerts_projection=sync_alerts_projection, build_alert_export=build_alert_export,
        ensure_osm_schema=ensure_osm_schema, analyses_root=analyses_root))


def build_manifest() -> ModuleManifest:
    _register_monitoring()
    mosaic_backend = FortressMosaicBackend()
    return ModuleManifest(
        id=MODULE_ID,
        display_name="Fortress_SICD",
        version=__version__,
        requires_sdk=">=1.0,<2",
        api_prefix="/fortress",
        # GeoInt engines this customer runs (GeoInt contributes their routers, startup hooks and jobs).
        routers=(RouterSpec("fortress-borders", borders_router), RouterSpec("fortress-osm", osm_router), RouterSpec("fortress-flight", flight_router), RouterSpec("fortress-feeds", feeds_router), RouterSpec("fortress-nightlight", nightlight_router), RouterSpec("fortress-osm-monitor", osm_monitor_router),
                 RouterSpec("fortress-weather", weather_router),
                 RouterSpec("fortress-satellite-basemap", satellite_basemap_router),
                 RouterSpec("fortress-help", help_router),
                 RouterSpec("fortress-osm-internal", osm_internal_router, mirror_under_api_prefix=False),
                 RouterSpec("fortress-imagery-internal", imagery_internal_router, mirror_under_api_prefix=False),
                 RouterSpec("fortress-nightlight-internal", nightlight_internal_router, mirror_under_api_prefix=False)),
        route_policies={**border_route_policies(), **osm_route_policies(), **flight_route_policies(), **feeds_route_policies(), **nightlight_route_policies(), **weather_route_policies(), **satellite_basemap_route_policies(), **help_route_policies()},
        on_startup=(register_border_auto_targets, warm_border_models, ensure_osm_schema),
        engines=("mosaics", "assistant", "ingestion", "alerts", "trend_analysis", "scans"),
        background_jobs=(JobSpec("fortress-bootstrap", _start_bootstrap, _stop_bootstrap),),
        health_checks=(mosaic_backend.health, osm_overview_checks),
        mosaic_backend=mosaic_backend,  
        access_policy=FortressAccessPolicy(),
        assistant_vocabulary=FortressAssistantVocabulary(),
        hooks=FortressHooks(),
        guard_scope=GuardScope(
            prefixes=_MODULE_PREFIXES,
            shared_gis_prefixes=_SHARED_GIS_PREFIXES,
            public_paths=_PUBLIC_PATHS,
        ),
        public_info=_public_info,
        assets_dir=str(Path(__file__).parent / "assets"),
        region_resolvers=region_resolvers(),
        database_path=lambda: str(host.ops_db_path()),
        owns_tables=(
            "catalog_locations", "catalog_mosaics", "catalog_changes",
            "locations", "mosaics", "change_detection", "feature_shapes",
        ),
    )
