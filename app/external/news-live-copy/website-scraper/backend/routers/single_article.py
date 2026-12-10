"""
backend/routers/single_article.py

API router for Single-Article Fetch feature.
Provides POST /api/article/fetch and POST /api/single-article/fetch
"""
import logging
from typing import List, Optional
import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, HttpUrl
from sqlalchemy.orm import Session

from backend.auth import get_current_user
from backend.database import get_db
from backend.models import User
from backend.security import SecurityValidationError
from backend.services.single_article_service import fetch_single_article

logger = logging.getLogger("keywordscout.single_article_router")

router = APIRouter(tags=["Single Article Fetch"])


class SingleArticleRequest(BaseModel):
    domain: Optional[str] = None
    url: Optional[str] = None
    input_mode: Optional[str] = "domain"
    source_type: Optional[str] = "configured"

    model_config = ConfigDict(extra="ignore")


class ArticleDetail(BaseModel):
    title: str
    website_name: str
    domain: str
    url: str
    canonical_url: str
    discovered_url: Optional[str] = None
    author: Optional[str] = None
    published_date: Optional[str] = None
    modified_date: Optional[str] = None
    description: Optional[str] = None
    category: Optional[str] = None
    tags: List[str] = []
    language: Optional[str] = None
    image_url: Optional[str] = None
    content: str
    preview: str
    is_configured_source: bool = False
    source_id: Optional[int] = None


class CollectionDetail(BaseModel):
    scrape_date: str
    scrape_time: str
    fetch_started_at: str
    fetch_completed_at: str
    duration_seconds: float
    status: str
    extraction_method: str
    adapter_used: Optional[str] = None
    collection_id: Optional[int] = None
    result_source: str = "NEWLY_SCRAPED"
    is_duplicate: bool = False


class SingleArticleResponse(BaseModel):
    success: bool
    status: str
    article: ArticleDetail
    collection: CollectionDetail


@router.post("/fetch", response_model=SingleArticleResponse)
@router.post("/fetch/", response_model=SingleArticleResponse, include_in_schema=False)
def handle_single_article_fetch(
    payload: SingleArticleRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Discovers and extracts a single article from a website domain or fetches
    a specific article directly via URL without triggering a full crawl or
    mutating crawl schedules/sources.
    Supports configured trusted sources as well as unconfigured new websites.
    """
    raw_mode = (payload.input_mode or "").strip().lower()
    url_input = (payload.url or "").strip()
    domain_input = (payload.domain or "").strip()

    if raw_mode == "url" or (url_input and not domain_input):
        target = url_input or domain_input
        mode = "url"
    else:
        target = domain_input or url_input
        mode = "domain"

    if not target:
        if mode == "url":
            raise HTTPException(status_code=400, detail="Article URL is required")
        raise HTTPException(status_code=400, detail="Website domain is required")

    try:
        from backend.services.single_article_service import discover_and_fetch_one_article
        result = discover_and_fetch_one_article(
            domain_or_url=target,
            source_type=payload.source_type,
            input_mode=mode,
            db=db,
            persist=True
        )
        return result
    except SecurityValidationError as sec_err:
        logger.warning("Security validation failed for '%s': %s", target, sec_err)
        raise HTTPException(status_code=400, detail=str(sec_err))
    except ValueError as val_err:
        logger.warning("Validation or discovery failed for '%s': %s", target, val_err)
        err_msg = str(val_err)
        if "No discoverable articles" in err_msg:
            raise HTTPException(status_code=404, detail=err_msg)
        raise HTTPException(status_code=400, detail=err_msg)
    except requests.Timeout:
        logger.warning("Timeout connecting to '%s'", target)
        raise HTTPException(status_code=504, detail="Request timed out while connecting to the target website server")
    except requests.HTTPError as http_err:
        status_code = http_err.response.status_code if http_err.response is not None else 502
        logger.warning("HTTP error %s fetching '%s'", status_code, target)
        detail_msg = f"The target website returned an HTTP {status_code} error."
        if status_code in (401, 403):
            detail_msg += " Access is blocked or protected by anti-bot verification."
        elif status_code == 404:
            detail_msg += " The requested page or articles were not found."
        raise HTTPException(status_code=502, detail=detail_msg)
    except requests.RequestException as req_err:
        logger.warning("Network failure connecting to '%s': %s", target, req_err)
        raise HTTPException(status_code=502, detail=f"Failed to connect to the target website: {req_err}")
    except Exception as exc:
        logger.exception("Unexpected error discovering/extracting article from '%s'", target)
        raise HTTPException(status_code=500, detail=f"Failed to extract article content: {str(exc)}")
