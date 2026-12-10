"""Fortress API router aggregator.

Domain endpoints live under ``fortress.modules.<domain>.api``; this module
assembles them under ``/fortress`` and re-exports shared helpers/schemas for
internal callers and tests.
"""

from __future__ import annotations

from fastapi import APIRouter

from fortress.modules.medium_resolution.daily_scan.api.ingest import (
    IngestAutoRequest,
    IngestRunRequest,
    cancel_ingest,
    ingest_auto,
    ingest_check,
    ingest_run_now,
    ingest_status,
    router as _ingest_router,
)
from fortress.modules.medium_resolution.daily_scan.api.scan import (
    RunNowRequest,
    ScanPreflightRequest,
    _check_date_window,
    _location_rows,
    _max_compare_days,
    _missing_requested_imagery,
    cancel_run,
    location_scan_history,
    pause_run,
    pause_scheduler,
    resume_run,
    resume_scheduler,
    retry_alert_emails,
    run_now,
    scan_preflight,
    scan_run_timings,
    scan_status,
    scans_overview,
    router as _scan_router,
)
from fortress.modules.medium_resolution.daily_scan.api.settings import (
    AutoScanRequest,
    FortressSettingsUpdate,
    _audit,
    _get_config,
    _guard_selected_border_targets,
    _is_border_scan_admin,
    _public_mosaic_id,
    _validate_scoped_scan_targets,
    get_fortress_settings,
    list_activity_events,
    router as _settings_router,
    set_auto_scan,
    test_email,
    update_fortress_settings,
    validate_planet,
)
from fortress.modules.imagery.ingestion.api.preingest import (
    preingest_status,
    preingest_sync,
    preingest_sync_status,
    router as _preingest_router,
)
from fortress.modules.medium_resolution.api.review_routes import router as _review_router
from fortress.modules.medium_resolution.api.change_items import router as _change_items_router
from fortress.modules.medium_resolution.api.change_items import router as _change_items_router
from fortress.modules.medium_resolution.api.runs import (
    _change_run,
    _db_change_geojson,
    download_change_bundle,
    get_artifact,
    get_change_geojson,
    get_change_run,
    get_imagery_artifact,
    get_run,
    list_runs,
    router as _runs_router,
    run_picture_tile,
    run_picture_tile_info,
)
from fortress.modules.imagery.places.api.areas import router as _areas_router
from fortress.modules.imagery.places.api.locations import (
    AoiUpdate,
    ImportCommitRequest,
    ImportEditRequest,
    LocationCreate,
    LocationUpdate,
    _add_location,
    _known_locations,
    _max_places_per_person,
    _overlap_gate,
    _remove_location,
    create_location,
    delete_location,
    delete_own_location,
    export_location_template,
    export_locations,
    get_aoi,
    get_location,
    import_commit,
    import_create_commit,
    import_create_preview,
    import_edit,
    import_preview,
    list_locations,
    router as _locations_router,
    update_aoi,
    update_location,
)
from fortress.modules.imagery.retention.api.data import (
    data_places,
    data_summary,
    router as _data_router,
)
from fortress.modules.imagery.uploads.api.uploads import router as _uploads_router

router = APIRouter(prefix="/fortress", tags=["fortress"])

for _sub in (
    _settings_router,
    _ingest_router,
    _data_router,
    _scan_router,
    _locations_router,
    _preingest_router,
    _runs_router,
    _review_router,
    _change_items_router,
    _uploads_router,
    _areas_router,
):
    router.include_router(_sub)

__all__ = [
    "router",
    "AutoScanRequest",
    "AoiUpdate",
    "FortressSettingsUpdate",
    "ImportCommitRequest",
    "ImportEditRequest",
    "IngestAutoRequest",
    "IngestRunRequest",
    "LocationCreate",
    "LocationUpdate",
    "RunNowRequest",
    "ScanPreflightRequest",
    "_add_location",
    "_audit",
    "_change_run",
    "_db_change_geojson",
    "_get_config",
    "_guard_selected_border_targets",
    "_is_border_scan_admin",
    "_known_locations",
    "_check_date_window",
    "_location_rows",
    "_max_compare_days",
    "_max_places_per_person",
    "_missing_requested_imagery",
    "_overlap_gate",
    "_public_mosaic_id",
    "_remove_location",
    "_validate_scoped_scan_targets",
    "create_location",
    "delete_location",
    "delete_own_location",
    "get_location",
    "import_create_commit",
    "import_create_preview",
]
