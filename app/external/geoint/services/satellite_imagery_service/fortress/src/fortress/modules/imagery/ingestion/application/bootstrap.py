"""Production bootstrap of the Fortress_SICD catalog from the mounted NAS.

A new production container self-heals from the mounted NAS. Behaviour is unchanged from
the version that lived in GeoInt's ``main``; engine entry points are reached through the SDK host seam.
"""
from __future__ import annotations

import logging
import os
from typing import Any

from geoint.sdk import host
from fortress import services

from fortress.modules.imagery.mosaics.catalog import catalog_locations, ensure_all_catalog_schemas, sync_live_filesystem
from fortress.modules.imagery.ingestion.application.scanner import backfill_mosaic_stats, ingest_annotations, ingest_mosaics

run_migrations = host.run_migrations
get_preingest_sync_state = services.preingest_sync_state
sync_preingested_catalog = services.sync_preingested_catalog

# Same logger name the function used inside main.py so log routing is unchanged.
logger = logging.getLogger("geoint")


def _bootstrap_production_data(settings: Any) -> None:
    """Make a new production container self-healing from the mounted NAS."""
    if os.environ.get("FORTRESS_AUTO_INGEST_ON_STARTUP", "true").strip().lower() in {"0", "false", "no"}:
        ensure_all_catalog_schemas()
        sync_live_filesystem()
        return

    # The master already owns the complete catalog. On a normal restart, use
    # the cheap NAS signature recorded by the pre-ingest job instead of walking
    # every historical file again. A new deployment (no historical catalog)
    # and a changed NAS signature still take the full bootstrap path.
    force_bootstrap = os.environ.get("FORTRESS_FORCE_CATALOG_SYNC_ON_STARTUP", "false").strip().lower() in {"1", "true", "yes"}
    if not force_bootstrap:
        try:
            state = get_preingest_sync_state()
            historical_imagery = int(state.get("historical_imagery") or 0)
            if historical_imagery > 0:
                ensure_all_catalog_schemas()
                sync_live_filesystem()
                logger.info(
                    "Skipping full NAS bootstrap on populated catalog: historical imagery=%s changes=%s needs_sync=%s",
                    state.get("historical_imagery"),
                    state.get("historical_changes"),
                    state.get("needs_sync"),
                )
                return
        except Exception:
            logger.exception("Could not read pre-ingest state; continuing with bootstrap")

    # This runs before any long-running ingestion cursor is opened by the API.
    # The scanner uses the master query lock for the complete write cursor.
    run_migrations(settings.mosaic_db_path)
    mosaic_result = ingest_mosaics(
        settings.mosaic_mount,
        settings.mosaic_db_path,
        progress=lambda message: logger.info("%s", message),
        nas_server=settings.mosaic_smb_server,
        nas_share=settings.mosaic_smb_share,
        unc_prefix=tuple(item for item in settings.mosaic_unc_prefix.split("/") if item),
    )
    annotation_result = ingest_annotations(
        settings.annotations_mount,
        settings.mosaic_db_path,
        progress=lambda message: logger.info("%s", message),
    )
    stats_result = backfill_mosaic_stats(
        settings.mosaic_db_path,
        settings.mosaic_mount,
        progress=lambda message: logger.info("%s", message),
    )
    ensure_all_catalog_schemas()
    sync_live_filesystem()
    # A full legacy feature mirror is expensive, but the decision must be based
    # on the unified imagery catalog, not on the operations DB.  The operations
    # DB can survive a catalog reset; checking it made a fresh deployment skip
    # historical ingestion and leave the timeline with live rows only.
    # Operators can force a rebuild with FORTRESS_FORCE_CATALOG_SYNC_ON_STARTUP=true
    # or use the Fortress pre-ingest sync action.
    force_catalog_sync = os.environ.get("FORTRESS_FORCE_CATALOG_SYNC_ON_STARTUP", "false").strip().lower() in {"1", "true", "yes"}
    try:
        historical_locations = len(catalog_locations("historical"))
        if force_catalog_sync or historical_locations == 0:
            sync_preingested_catalog(force=True)
        else:
            logger.info("Skipping full Fortress catalog mirror on restart; %d historical location(s) already indexed", historical_locations)
    except Exception:
        logger.exception("Historical Fortress catalog mirror failed after NAS bootstrap")
    logger.info(
        "Production NAS bootstrap complete: mosaics=%s annotations=%s stats=%s",
        mosaic_result,
        annotation_result,
        stats_result,
    )
