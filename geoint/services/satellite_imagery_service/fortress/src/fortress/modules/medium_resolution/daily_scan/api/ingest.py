"""Daily picture ingestion check APIs."""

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

from fortress.modules.medium_resolution.daily_scan.api.settings import _audit, _validate_scoped_scan_targets

class IngestAutoRequest(BaseModel):
    enabled: bool
    password: str = Field("", max_length=1024)
    local_time: Optional[str] = None

    @field_validator("local_time")
    @classmethod
    def _time(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError("local_time must be HH:MM")
        return value


class IngestRunRequest(BaseModel):
    model_config = {"populate_by_name": True}
    day: Optional[date] = Field(None, alias="date")
    location_ids: Optional[list[int]] = Field(None, max_length=2000)       # only these places (default: every monitored place)


@router.get("/ingest/status")
def ingest_status() -> dict[str, Any]:
    """The daily picture check: is it on, when, what it found last time."""
    from fortress.modules.medium_resolution.daily_scan.application import ingest

    return ingest.status()


@router.get("/ingest/checks/{check_id}")
def ingest_check(check_id: str) -> dict[str, Any]:
    from fortress.modules.medium_resolution.daily_scan.application import ingest

    found = ingest.get_check(check_id)
    if not found:
        raise HTTPException(status_code=404, detail="Check not found")
    return found


@router.post("/ingest/auto")
def ingest_auto(body: IngestAutoRequest) -> dict[str, Any]:
    """Switch the daily picture check. Turning it ON asks for the signed-in administrator's password; changing the time or turning it off does not."""
    from fortress.modules.medium_resolution.daily_scan.application import ingest

    if body.enabled and not ingest._config()["enabled"]:
        verdict = _scope.confirm_password(body.password)
        if verdict == "locked":
            raise HTTPException(status_code=429, detail="Too many wrong passwords. Try again later.")
        if verdict != "ok":
            raise HTTPException(status_code=403, detail="That password is not correct." if verdict == "bad" else "Password confirmation is not available.")
    return ingest.set_auto(body.enabled, body.local_time, _scope.current_actor("api") or "api")


@router.post("/ingest/run-now", status_code=202)
def ingest_run_now(body: IngestRunRequest = IngestRunRequest()) -> dict[str, Any]:
    """Check (and download what is missing) right now, for the day that has just ended or a day you choose."""
    from fortress.modules.medium_resolution.daily_scan.application import ingest

    from fortress.modules.imagery.retention.application.data_overview import _today          # "today" in the scan's own time zone (the same day the daily check and the Data page use)

    if body.day and body.day >= _today():
        raise HTTPException(status_code=422, detail=f"Choose a day that has already ended: today is {_today().isoformat()} in the scan's time zone.")
    scoped_ids = _validate_scoped_scan_targets(body.location_ids)
    check_id = ingest.start_manual(body.day, _scope.current_actor("api") or "api", scoped_ids)
    if not check_id:
        raise HTTPException(status_code=409, detail="A picture check is already running.")
    return {"check_id": check_id, "status": "running"}


@router.post("/ingest/cancel")
def cancel_ingest() -> dict[str, Any]:
    """Stop the picture check that is running. Run it again later: it only looks for what is still missing."""
    from fortress.modules.medium_resolution.daily_scan.application import ingest

    check_id = ingest.cancel_running_check()
    if not check_id:
        raise HTTPException(status_code=409, detail="No picture check is running.")
    return {"check_id": check_id, "status": "cancelling"}


