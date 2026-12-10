"""
routers/translation.py
-----------------------
FastAPI router exposing translation pipeline statistics from translation_logs.

Endpoints
---------
GET /api/translation/stats               – aggregated summary (totals, rates)
GET /api/translation/language-breakdown  – rows per source language
GET /api/translation/recent-logs         – paginated log table (newest first)
GET /api/translation/daily-trend         – daily rows_translated for a chart
"""

from typing import Optional
from fastapi import APIRouter, Query

from socialmon_backend.services.translation_service import (
    get_translation_stats,
    get_language_breakdown,
    get_recent_translation_logs,
    get_daily_translation_trend,
)


router = APIRouter(
    prefix="/api/translation",
    tags=["Translation"],
)


@router.get("/stats")
def translation_stats(
    platform: Optional[str] = Query(default="all", description="Platform filter (all, youtube, telegram, facebook, instagram, linkedin, snapchat)"),
):
    """
    Aggregated totals and rates across translation_logs entries,
    optionally filtered by platform.
    """
    return get_translation_stats(platform=platform)


@router.get("/language-breakdown")
def language_breakdown(
    platform: Optional[str] = Query(default="all", description="Platform filter"),
):
    """
    Per-source-language row counts (successful translations only),
    sorted by row_count descending, optionally filtered by platform.
    """
    return get_language_breakdown(platform=platform)


@router.get("/recent-logs")
def recent_logs(
    limit:    int = Query(default=50, ge=1, le=200, description="Max rows to return"),
    offset:   int = Query(default=0,  ge=0,          description="Pagination offset"),
    platform: Optional[str] = Query(default="all", description="Platform filter"),
):
    """
    Most recent translation log entries (newest first),
    optionally filtered by platform.
    """
    return get_recent_translation_logs(limit=limit, offset=offset, platform=platform)


@router.get("/daily-trend")
def daily_trend(
    days:     int = Query(default=30, ge=1, le=365, description="Number of past days to include"),
    platform: Optional[str] = Query(default="all", description="Platform filter"),
):
    """
    Daily aggregated rows_translated for the last `days` calendar days,
    optionally filtered by platform.
    """
    return get_daily_translation_trend(days=days, platform=platform)