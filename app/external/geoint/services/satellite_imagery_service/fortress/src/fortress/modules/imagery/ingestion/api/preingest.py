"""Pre-ingested catalog synchronization APIs."""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import tempfile
import time
from datetime import date, datetime, timezone
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, BackgroundTasks, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, field_validator, model_validator
from shapely import wkt as shapely_wkt
from shapely.geometry import mapping

from geoint.sdk import scope as _scope
from geoint.sdk.core import roots
from geoint.sdk.core.alerts_service import configured_alert_recipients
from geoint.sdk.core.bundle import build_fortress_change_zip, change_bundle_filename, review_files, write_fortress_change_zip_to_file
from geoint.sdk.core.mosaic_catalog import sync_live_filesystem
from geoint.sdk.core.ops_schema import ensure_schema, new_id, ops_db_path, with_ops_read, with_ops_write
from geoint.sdk.core.planet_adapter import validate_credentials
from fortress.modules.medium_resolution.daily_scan.application.pipeline import (
    create_preingest_sync_job,
    create_scan_run,
    get_preingest_sync_job,
    get_preingest_sync_state,
    retry_unsent_fortress_alerts,
    run_preingest_sync_job,
    run_timings,
    sync_live_catalog_to_ops,
)
from fortress.modules.medium_resolution.daily_scan.domain import schedule as _schedule

logger = logging.getLogger("geoint.fortress.api")

router = APIRouter()

@router.post("/preingest/sync", status_code=202)
def preingest_sync(
    background_tasks: BackgroundTasks,
    location_ids: list[int] | None = Query(default=None),
) -> dict[str, Any]:
    """Queue one background scan of historical mosaics and annotations."""
    selected = {int(value) for value in (location_ids or [])}
    job = create_preingest_sync_job(selected or None)
    if job.get("created"):
        background_tasks.add_task(run_preingest_sync_job, str(job["job_id"]), selected or None)
    return job


@router.get("/preingest/status")
def preingest_status() -> dict[str, Any]:
    """Expose the persisted one-time sync state for the Settings panel."""
    return get_preingest_sync_state()


@router.get("/preingest/sync/{job_id}")
def preingest_sync_status(job_id: str) -> dict[str, Any]:
    """Return persisted progress for the combined historical sync job."""
    result = get_preingest_sync_job(job_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Pre-ingest sync job not found")
    return result


