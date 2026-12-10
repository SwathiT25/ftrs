"""
backend/routers/multi_article.py

API router for Multi-Article Collection from Newly Added and Configured Websites.
Provides:
  - POST /api/multi-article/collect
  - POST /api/multi-article/save-source
  - GET  /api/multi-article/date-ranges
"""

import logging
from typing import Any, Dict, List, Optional
import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from backend.auth import get_current_user
from backend.database import get_db
from backend.models import User
from backend.security import SecurityValidationError
from backend.services.multi_article_service import (
    collect_multi_articles_from_website,
    register_new_website_as_trusted_source,
    resolve_date_range,
)

logger = logging.getLogger("keywordscout.multi_article_router")

router = APIRouter(tags=["Multi Article Collection"])


class MultiArticleCollectRequest(BaseModel):
    domain: Optional[str] = None
    url: Optional[str] = None
    date_range: Optional[str] = "today"
    custom_start: Optional[str] = None
    custom_end: Optional[str] = None
    max_articles: Optional[int] = 30
    persist: Optional[bool] = True
    custom_selectors: Optional[Dict[str, Any]] = None

    model_config = ConfigDict(extra="ignore")


class SaveSourceRequest(BaseModel):
    domain: Optional[str] = None
    url: Optional[str] = None
    label: Optional[str] = None
    group: Optional[str] = "General News"
    custom_selectors: Optional[Dict[str, Any]] = None

    model_config = ConfigDict(extra="ignore")


@router.get("/date-ranges")
def get_supported_date_ranges():
    """
    Returns available date-range choices and timezone definitions.
    """
    return {
        "timezone": "Asia/Kolkata (IST, UTC+05:30)",
        "options": [
            {
                "id": "today",
                "label": "Today",
                "description": "Full calendar day in IST (00:00:00 to 23:59:59 IST)",
                "type": "calendar_day_ist",
            },
            {
                "id": "last_1_day",
                "label": "Last 1 Day",
                "description": "Rolling 24 hours prior to current collection time",
                "type": "rolling_hours_24",
            },
            {
                "id": "last_7_days",
                "label": "Last 7 Days",
                "description": "Rolling 7 days (168 hours) prior to current collection time",
                "type": "rolling_days_7",
            },
            {
                "id": "last_15_days",
                "label": "Last 15 Days",
                "description": "Rolling 15 days (360 hours) prior to current collection time",
                "type": "rolling_days_15",
            },
            {
                "id": "custom",
                "label": "Custom Date Range",
                "description": "Specific start and end calendar days in IST (inclusive)",
                "type": "custom_calendar_range_ist",
            },
        ],
    }


@router.post("/collect")
@router.post("/collect/", include_in_schema=False)
def handle_multi_article_collect(
    payload: MultiArticleCollectRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Executes on-demand multi-article collection from a website domain or URL
    within a user-selected date range.
    Reuses existing adapters and generic discovery mechanisms.
    Extracts full article content and descriptions.
    Persists articles into existing database tables with deduplication and tracking.
    """
    target = (payload.domain or payload.url or "").strip()
    if not target:
        raise HTTPException(status_code=400, detail="Website domain or URL is required.")

    try:
        result = collect_multi_articles_from_website(
            url_or_domain=target,
            date_range_option=payload.date_range or "today",
            custom_start=payload.custom_start,
            custom_end=payload.custom_end,
            max_articles=min(max(payload.max_articles or 30, 1), 100),
            persist=payload.persist if payload.persist is not None else True,
            custom_selectors=payload.custom_selectors,
            db=db,
        )
        return result
    except SecurityValidationError as sec_err:
        logger.warning("Security validation failed for multi-article collect '%s': %s", target, sec_err)
        raise HTTPException(status_code=400, detail=str(sec_err))
    except ValueError as val_err:
        logger.warning("Validation failed for multi-article collect '%s': %s", target, val_err)
        raise HTTPException(status_code=400, detail=str(val_err))
    except requests.Timeout:
        logger.warning("Timeout connecting to target website '%s'", target)
        raise HTTPException(status_code=504, detail="Connection timed out while connecting to the target website server.")
    except requests.RequestException as req_err:
        logger.warning("Network failure connecting to '%s': %s", target, req_err)
        raise HTTPException(status_code=502, detail=f"Failed to connect to the target website: {req_err}")
    except Exception as exc:
        logger.exception("Unexpected error in multi-article collection for '%s'", target)
        raise HTTPException(status_code=500, detail=f"Multi-article collection failed: {str(exc)}")


@router.post("/save-source")
@router.post("/save-source/", include_in_schema=False)
def handle_save_source(
    payload: SaveSourceRequest,
    current_user: User = Depends(get_current_user),
):
    """
    Saves a validated website into config/urls.json as an enabled Trusted Source.
    Optionally stores custom declarative selectors in config/site_adapters/.
    """
    target = (payload.domain or payload.url or "").strip()
    if not target:
        raise HTTPException(status_code=400, detail="Website domain or URL is required.")

    try:
        result = register_new_website_as_trusted_source(
            url_or_domain=target,
            label=payload.label,
            group=payload.group or "General News",
            custom_selectors=payload.custom_selectors,
        )
        return result
    except Exception as exc:
        logger.exception("Failed to register website '%s' as trusted source", target)
        raise HTTPException(status_code=500, detail=f"Failed to register website: {str(exc)}")
