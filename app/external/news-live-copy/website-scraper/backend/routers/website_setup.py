"""
backend/routers/website_setup.py

API router for New Website Setup: validation, registration, selector testing,
and source management across the Trusted Sources Scraper architecture.
"""

import logging
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from backend.auth import get_current_user
from backend.database import get_db
from backend.models import User
from backend.security import SecurityValidationError
from backend.services.website_setup_service import (
    get_available_groups,
    get_custom_selectors_for_domain,
    register_new_website,
    save_custom_selectors_for_domain,
    test_custom_selectors_on_domain,
    validate_new_website,
)
from backend.services.trusted_sources_config import (
    find_source_by_domain,
    get_source,
    load_sources,
    toggle_source,
    update_source,
)
from backend.url_classifier import bare_domain

logger = logging.getLogger("keywordscout.website_setup_router")

router = APIRouter(tags=["New Website Setup"])


class WebsiteValidateRequest(BaseModel):
    url: str
    name: Optional[str] = ""
    feed_url: Optional[str] = None
    sitemap_url: Optional[str] = None
    group: Optional[str] = None
    custom_selectors: Optional[Dict[str, Any]] = None

    model_config = ConfigDict(extra="ignore")


class WebsiteRegisterRequest(BaseModel):
    name: str
    url: str
    feed_url: Optional[str] = None
    sitemap_url: Optional[str] = None
    enabled: bool = True
    group: Optional[str] = "general_news"
    type: Optional[str] = "news"
    language: Optional[str] = "en"
    notes: Optional[str] = ""
    custom_selectors: Optional[Dict[str, Any]] = None

    model_config = ConfigDict(extra="ignore")


class WebsiteToggleRequest(BaseModel):
    source_id: Optional[int] = None
    domain: Optional[str] = None
    enabled: Optional[bool] = None

    model_config = ConfigDict(extra="ignore")


class SelectorTestRequest(BaseModel):
    url: str
    selectors: Dict[str, Any]

    model_config = ConfigDict(extra="ignore")


class SelectorSaveRequest(BaseModel):
    domain: str
    selectors: Dict[str, Any]

    model_config = ConfigDict(extra="ignore")


@router.post("/validate")
@router.post("/validate/", include_in_schema=False)
def handle_validate_website(
    payload: WebsiteValidateRequest,
    current_user: User = Depends(get_current_user),
):
    """
    Validates a website using the project's existing adapter and scraping cascade:
    1. Matching specific adapter
    2. Custom declarative rules (if provided)
    3. RSS/Atom discovery
    4. XML sitemap discovery
    5. HTML article-link discovery
    6. Sample article extraction
    Returns one of: SUPPORTED, ADDITIONAL_CONFIGURATION_REQUIRED, UNSUPPORTED, TEMPORARY_ERROR.
    """
    raw_url = (payload.url or "").strip()
    if not raw_url:
        raise HTTPException(status_code=400, detail="Website URL is required for validation.")

    try:
        result = validate_new_website(
            url=raw_url,
            label=payload.name or "",
            feed_url=payload.feed_url,
            sitemap_url=payload.sitemap_url,
            custom_selectors=payload.custom_selectors,
        )
        return result
    except SecurityValidationError as sec_err:
        logger.warning("[WebsiteSetup] Security validation error for %s: %s", raw_url, sec_err)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Security / SSRF validation failed: {sec_err}",
        )
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except Exception as exc:
        logger.error("[WebsiteSetup] Unexpected error during validation of %s: %s", raw_url, exc, exc_info=True)
        return {
            "status": "TEMPORARY_ERROR",
            "reason": f"Internal validation error: {exc}",
            "discovered_urls_count": 0,
            "sample_articles": [],
            "missing_fields": [],
            "diagnostic_info": {
                "code": "SERVER_ERROR",
                "reason": str(exc),
                "details": "Unexpected exception encountered during website validation.",
                "recommendation": "Check website URL and server logs, then try again.",
            },
            "validation_duration_seconds": 0.0,
        }


@router.post("/register")
@router.post("/register/", include_in_schema=False)
def handle_register_website(
    payload: WebsiteRegisterRequest,
    current_user: User = Depends(get_current_user),
):
    """
    Registers a new website into authoritative config/urls.json.
    Prevents duplicates, validates URL, saves custom selectors if provided,
    and returns updated source and source counts.
    """
    raw_url = (payload.url or "").strip()
    raw_name = (payload.name or "").strip()
    if not raw_url:
        raise HTTPException(status_code=400, detail="Website URL is required for registration.")
    if not raw_name:
        raise HTTPException(status_code=400, detail="Website name is required for registration.")

    try:
        res = register_new_website(
            url=raw_url,
            label=raw_name,
            group=payload.group or "general_news",
            type=payload.type or "news",
            language=payload.language or "en",
            notes=payload.notes or "",
            enabled=payload.enabled,
            feed_url=payload.feed_url,
            sitemap_url=payload.sitemap_url,
            custom_selectors=payload.custom_selectors,
        )
        return res
    except SecurityValidationError as sec_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Security / SSRF validation failed: {sec_err}",
        )
    except ValueError as val_err:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(val_err),
        )
    except Exception as exc:
        logger.error("[WebsiteSetup] Registration failure: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to register website: {exc}",
        )


@router.post("/toggle")
@router.post("/toggle/", include_in_schema=False)
def handle_toggle_website(
    payload: WebsiteToggleRequest,
    current_user: User = Depends(get_current_user),
):
    """
    Enables or disables a configured website in config/urls.json.
    """
    source_id = payload.source_id
    if not source_id and payload.domain:
        existing = find_source_by_domain(payload.domain)
        if existing:
            source_id = existing.get("id")

    if not source_id:
        raise HTTPException(status_code=400, detail="Must provide source_id or valid domain to toggle.")

    if payload.enabled is not None:
        updated = update_source(source_id, {"enabled": bool(payload.enabled)})
    else:
        updated = toggle_source(source_id)

    if not updated:
        raise HTTPException(status_code=404, detail=f"Source with ID {source_id} not found.")

    sources = load_sources().get("urls", [])
    sources_enabled = sum(1 for s in sources if s.get("enabled", True))

    return {
        "success": True,
        "source": updated,
        "sources_enabled": sources_enabled,
        "sources_total": len(sources),
        "message": f"Website '{updated.get('label')}' is now {'enabled' if updated.get('enabled') else 'disabled'}.",
    }


@router.get("/groups")
@router.get("/groups/", include_in_schema=False)
def handle_get_groups(
    current_user: User = Depends(get_current_user),
):
    """
    Returns available website groups from config/urls.json.
    """
    groups = get_available_groups()
    return {"groups": groups}


@router.post("/selectors/test")
@router.post("/selectors/test/", include_in_schema=False)
def handle_test_selectors(
    payload: SelectorTestRequest,
    current_user: User = Depends(get_current_user),
):
    """
    Tests custom declarative CSS selectors on a domain or URL.
    """
    if not payload.url:
        raise HTTPException(status_code=400, detail="Target URL is required for testing selectors.")
    try:
        res = test_custom_selectors_on_domain(payload.url, payload.selectors)
        return res
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Testing selectors failed: {exc}")


@router.post("/selectors/save")
@router.post("/selectors/save/", include_in_schema=False)
def handle_save_selectors(
    payload: SelectorSaveRequest,
    current_user: User = Depends(get_current_user),
):
    """
    Saves custom declarative CSS selectors for a domain in config/site_adapters/custom_selectors.json.
    """
    if not payload.domain:
        raise HTTPException(status_code=400, detail="Domain is required to save custom selectors.")
    try:
        res = save_custom_selectors_for_domain(payload.domain, payload.selectors)
        return res
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to save custom selectors: {exc}")


@router.get("/selectors/{domain}")
def handle_get_selectors_for_domain(
    domain: str,
    current_user: User = Depends(get_current_user),
):
    """
    Retrieves saved custom declarative selectors for a specific domain.
    """
    selectors = get_custom_selectors_for_domain(domain)
    return {"domain": bare_domain(domain), "selectors": selectors}
