"""
backend/services/website_setup_service.py

Comprehensive service for New Website Setup & Validation in Trusted Sources Scraper:
1. Validates submitted website URLs with SSRF protection and domain normalization.
2. Reuses existing adapter registry, generic discovery cascade, feeds, and sitemaps in strict order:
   - Matching existing website-specific adapter
   - Custom declarative rules / CSS selectors (if provided)
   - Existing RSS / Atom discovery (including optional user-provided feed URL)
   - Existing sitemap discovery (including optional user-provided sitemap URL)
   - Existing HTML article-link discovery on homepage
   - Sample article metadata & content extraction via existing Crawler / Trafilatura / BeautifulSoup
3. Evaluates and returns standard validation statuses:
   - SUPPORTED: Article discovery and extraction demonstrated successfully.
   - ADDITIONAL_CONFIGURATION_REQUIRED: Website needs supported custom selectors or declarative configuration.
   - UNSUPPORTED: Anti-bot challenge (Cloudflare/WAF) or architecture limitation prevents extraction.
   - TEMPORARY_ERROR: Temporary connection, timeout, or DNS error prevented validation.
4. Registers validated websites in authoritative config/urls.json with duplicate prevention and safe persistence.
5. Manages custom CSS selectors in config/site_adapters/custom_selectors.json.
6. Decoupled from full crawls -- never launches a background crawl during validation or registration.
"""

import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from backend.adapters.platforms.declarative import DeclarativeAdapter
from backend.adapters.registry import get_adapter_for_domain, get_adapter_info_for_domain
from backend.crawler import Crawler
from backend.security import SecurityValidationError, safe_fetch_page, validate_safe_url
from backend.services.trusted_sources_config import add_source, find_source_by_domain, load_sources
from backend.services.validation_service import record_validation
from backend.sitemap_discovery import discover_from_feeds, discover_from_sitemap
from backend.url_classifier import (
    bare_domain,
    classify_page_type,
    is_non_news_url,
    is_same_domain,
    _looks_like_article_path,
)

logger = logging.getLogger("keywordscout.website_setup")

_SITE_ADAPTERS_DIR = Path(__file__).resolve().parent.parent.parent / "config" / "site_adapters"
_CUSTOM_SELECTORS_FILE = _SITE_ADAPTERS_DIR / "custom_selectors.json"
_selectors_lock = threading.Lock()


def normalize_website_url(raw_url: str) -> str:
    """
    Normalizes a website URL:
    - Strips whitespace.
    - Prepends https:// if missing scheme.
    - Validates scheme is http or https.
    """
    url = (raw_url or "").strip()
    if not url:
        raise ValueError("Website URL cannot be empty.")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    parsed = urlparse(url)
    if not parsed.netloc:
        raise ValueError(f"Invalid URL structure: '{raw_url}'")
    # Clean trailing query / fragment from base URL
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/") + ("/" if not parsed.path or parsed.path == "/" else "")


def check_anti_bot_challenge(html_text: str) -> Tuple[bool, str]:
    """
    Detects aggressive bot protection (Cloudflare Turnstile, PerimeterX, ShieldSquare, etc.)
    in fetched HTML content.
    """
    if not html_text:
        return False, ""
    lower = html_text.lower()
    if (
        "just a moment..." in lower
        or "cf-browser-verification" in lower
        or "enable javascript and cookies" in lower
        or ("cloudflare" in lower and "challenge" in lower)
        or "attention required! | cloudflare" in lower
        or "turnstile" in lower
        or "shieldsquare" in lower
        or "perimeterx" in lower
        or "access denied" in lower and ("cloudflare" in lower or "waf" in lower)
    ):
        return True, "Cloudflare / WAF anti-bot challenge detected"
    return False, ""


def validate_new_website(
    url: str,
    label: Optional[str] = "",
    feed_url: Optional[str] = None,
    sitemap_url: Optional[str] = None,
    custom_selectors: Optional[Dict[str, Any]] = None,
    custom_html: Optional[str] = None,  # For unit testing / mocking
) -> Dict[str, Any]:
    """
    Validates a website using the project's existing adapter and scraping logic.
    Follows strict discovery cascade order:
    1. Matching existing website-specific adapter
    2. Custom declarative rules or CSS selectors (if provided)
    3. User-provided RSS/Atom feed URL, then standard RSS/Atom discovery
    4. User-provided sitemap URL, then standard XML sitemap discovery
    5. HTML article-link discovery on homepage
    6. Sample article extraction to confirm full extraction capability

    Returns a structured validation result with one of:
    - SUPPORTED
    - ADDITIONAL_CONFIGURATION_REQUIRED
    - UNSUPPORTED
    - TEMPORARY_ERROR
    """
    t0 = time.time()
    diagnostic_info: Dict[str, Any] = {
        "code": "OK",
        "reason": "Validation completed",
        "details": "",
        "recommendation": "",
    }

    # 1. URL Normalization & SSRF Validation
    try:
        norm_url = normalize_website_url(url)
    except Exception as exc:
        duration = round(time.time() - t0, 3)
        diag = {
            "code": "INVALID_URL",
            "reason": str(exc),
            "details": "The provided URL is not a valid web address.",
            "recommendation": "Provide a valid URL starting with http:// or https://",
        }
        val_id = record_validation(
            validation_type="URL",
            target_identifier=url or "[EMPTY]",
            target_name=label or "",
            status="FAILED",
            failure_reason=diag["reason"],
            diagnostic_code=diag["code"],
            duration_seconds=duration,
            payload={"diagnostic": diag},
        )
        return {
            "status": "UNSUPPORTED",
            "standard_status": "FAILED",
            "domain": "",
            "normalized_url": url,
            "already_registered": False,
            "existing_source_id": None,
            "existing_source_label": None,
            "discovery_channel": None,
            "discovery_method": None,
            "adapter_name": None,
            "adapter_type": "generic",
            "adapter_detected": "generic",
            "adapter_class": "GenericPipelineAdapter",
            "adapter_config_file": None,
            "adapter_valid": False,
            "discovered_links_count": 0,
            "discovered_urls_count": 0,
            "discovered_sample_links": [],
            "extracted_sample_article": None,
            "sample_articles": [],
            "missing_fields": ["url"],
            "diagnostic_info": diag,
            "validation_duration_seconds": duration,
            "validation_id": val_id,
        }

    try:
        validated_url = validate_safe_url(norm_url)
    except SecurityValidationError as sec_err:
        duration = round(time.time() - t0, 3)
        diag = {
            "code": "SSRF_RESTRICTED",
            "reason": f"Security restriction: {sec_err}",
            "details": "Private IPs, local network addresses, and cloud metadata services are disallowed.",
            "recommendation": "Target public, external web sources.",
        }
        val_id = record_validation(
            validation_type="URL",
            target_identifier=norm_url,
            target_name=label or bare_domain(norm_url),
            status="BLOCKED",
            failure_reason=diag["reason"],
            diagnostic_code=diag["code"],
            duration_seconds=duration,
            payload={"diagnostic": diag},
        )
        return {
            "status": "UNSUPPORTED",
            "standard_status": "BLOCKED",
            "domain": bare_domain(norm_url),
            "normalized_url": norm_url,
            "already_registered": False,
            "existing_source_id": None,
            "existing_source_label": None,
            "discovery_channel": None,
            "discovery_method": None,
            "adapter_name": None,
            "adapter_type": "generic",
            "adapter_detected": "generic",
            "adapter_class": "GenericPipelineAdapter",
            "adapter_config_file": None,
            "adapter_valid": False,
            "discovered_links_count": 0,
            "discovered_urls_count": 0,
            "discovered_sample_links": [],
            "extracted_sample_article": None,
            "sample_articles": [],
            "missing_fields": [],
            "diagnostic_info": diag,
            "validation_duration_seconds": duration,
            "validation_id": val_id,
        }

    domain = bare_domain(validated_url)

    # Check if already registered
    existing_entry = find_source_by_domain(domain)
    already_registered = existing_entry is not None
    existing_source_id = existing_entry.get("id") if existing_entry else None
    existing_source_label = existing_entry.get("label") if existing_entry else None

    # Inspect adapter registry for pre-configured adapter specs
    adapter_info = get_adapter_info_for_domain(domain)
    adapter_detected = adapter_info.get("adapter_type") or "generic"
    adapter_class = adapter_info.get("adapter_class") or "GenericPipelineAdapter"
    adapter_config_file = adapter_info.get("config_file")
    adapter_valid = adapter_info.get("is_valid", True)
    adapter_spec = adapter_info.get("spec")

    discovery_channel: Optional[str] = None
    adapter_name: Optional[str] = adapter_detected
    discovered_urls: List[str] = []
    seen_urls = set()

    # If custom test HTML was injected (testing mode)
    if custom_html is not None:
        soup = BeautifulSoup(custom_html, "html.parser")
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if href and not href.startswith(("#", "javascript:", "mailto:")):
                full_u = urljoin(validated_url, href)
                if full_u not in seen_urls:
                    discovered_urls.append(full_u)
                    seen_urls.add(full_u)
        discovery_channel = "Mock Test HTML"

    # Step 1: Matching existing website-specific adapter
    if not discovered_urls and custom_html is None:
        try:
            reg_adapter = get_adapter_for_domain(domain)
            if reg_adapter is not None:
                adapter_name = getattr(reg_adapter, "name", type(reg_adapter).__name__)
                records = reg_adapter.discover(
                    seed_url=validated_url,
                    keywords=[],
                    since=None,
                    until=None,
                    full_dump=False,
                    cursor=None,
                )
                for rec in records:
                    if rec and rec.url and rec.url not in seen_urls:
                        discovered_urls.append(rec.url)
                        seen_urls.add(rec.url)
                    if len(discovered_urls) >= 10:
                        break
                if discovered_urls:
                    discovery_channel = f"Site-Specific Adapter ({adapter_name})"
                    logger.info("[WebsiteSetup] %s discovered %d URLs via adapter %s", domain, len(discovered_urls), adapter_name)
        except Exception as exc:
            logger.debug("[WebsiteSetup] Adapter discovery error for %s: %s", domain, exc)

    # Step 2: Custom declarative rules or CSS selectors (if provided)
    if not discovered_urls and custom_selectors and custom_html is None:
        try:
            decl_adapter = DeclarativeAdapter(custom_selectors)
            adapter_name = "declarative:custom"
            records = decl_adapter.discover(
                seed_url=validated_url,
                keywords=[],
                since=None,
                until=None,
                full_dump=False,
                cursor=None,
            )
            for rec in records:
                if rec and rec.url and rec.url not in seen_urls:
                    discovered_urls.append(rec.url)
                    seen_urls.add(rec.url)
                if len(discovered_urls) >= 10:
                    break
            if discovered_urls:
                discovery_channel = "Custom Declarative Selectors"
                logger.info("[WebsiteSetup] %s discovered %d URLs via custom selectors", domain, len(discovered_urls))
        except Exception as exc:
            logger.debug("[WebsiteSetup] Custom selector discovery error for %s: %s", domain, exc)

    # Step 3: RSS / Atom Feeds (User-provided feed first, then standard discovery)
    if not discovered_urls and custom_html is None:
        # Check user-provided feed URL first
        if feed_url:
            try:
                norm_feed = normalize_website_url(feed_url)
                feed_links = discover_from_feeds(norm_feed, max_urls=10)
                for u in feed_links:
                    if u not in seen_urls and not is_non_news_url(u):
                        discovered_urls.append(u)
                        seen_urls.add(u)
                if discovered_urls:
                    discovery_channel = f"Provided RSS/Atom Feed ({feed_url})"
                    logger.info("[WebsiteSetup] %s discovered %d URLs via provided feed", domain, len(discovered_urls))
            except Exception as f_err:
                logger.debug("[WebsiteSetup] Provided feed error for %s: %s", domain, f_err)

        # Probe standard feed endpoints
        if not discovered_urls:
            try:
                feed_links = discover_from_feeds(validated_url, max_urls=10)
                for u in feed_links:
                    if u not in seen_urls and is_same_domain(u, domain) and not is_non_news_url(u):
                        discovered_urls.append(u)
                        seen_urls.add(u)
                if discovered_urls:
                    discovery_channel = "Auto-Discovered RSS/Atom Feed"
                    logger.info("[WebsiteSetup] %s discovered %d URLs via auto-discovered feeds", domain, len(discovered_urls))
            except Exception as f_err:
                logger.debug("[WebsiteSetup] Auto-feed error for %s: %s", domain, f_err)

    # Step 4: XML Sitemaps (User-provided sitemap first, then standard discovery)
    if not discovered_urls and custom_html is None:
        if sitemap_url:
            try:
                norm_sitemap = normalize_website_url(sitemap_url)
                sm_links = discover_from_sitemap(norm_sitemap, max_urls=10)
                for u in sm_links:
                    if u not in seen_urls and not is_non_news_url(u):
                        discovered_urls.append(u)
                        seen_urls.add(u)
                if discovered_urls:
                    discovery_channel = f"Provided XML Sitemap ({sitemap_url})"
                    logger.info("[WebsiteSetup] %s discovered %d URLs via provided sitemap", domain, len(discovered_urls))
            except Exception as sm_err:
                logger.debug("[WebsiteSetup] Provided sitemap error for %s: %s", domain, sm_err)

        if not discovered_urls:
            try:
                sm_links = discover_from_sitemap(validated_url, max_urls=10)
                for u in sm_links:
                    if u not in seen_urls and is_same_domain(u, domain) and not is_non_news_url(u):
                        discovered_urls.append(u)
                        seen_urls.add(u)
                if discovered_urls:
                    discovery_channel = "Auto-Discovered XML Sitemap"
                    logger.info("[WebsiteSetup] %s discovered %d URLs via auto-discovered sitemap", domain, len(discovered_urls))
            except Exception as sm_err:
                logger.debug("[WebsiteSetup] Auto-sitemap error for %s: %s", domain, sm_err)

    # Step 5: HTML article-link discovery on Homepage
    homepage_fetch_error = None
    homepage_has_antibot = False
    if not discovered_urls and custom_html is None:
        try:
            home_html, final_url, resp_headers = safe_fetch_page(validated_url)
            is_blocked, block_reason = check_anti_bot_challenge(home_html)
            if is_blocked:
                homepage_has_antibot = True
                diagnostic_info = {
                    "code": "BOT_PROTECTION_BLOCKED",
                    "reason": block_reason,
                    "details": "Cloudflare / WAF JavaScript verification challenge blocks automated HTTP requests.",
                    "recommendation": "Configure an authorized RSS/Atom feed URL or declarative proxy for this domain.",
                }
            else:
                soup = BeautifulSoup(home_html, "html.parser")
                for a in soup.find_all("a", href=True):
                    raw_h = a["href"].strip()
                    if not raw_h or raw_h.startswith(("#", "javascript:", "mailto:", "tel:")):
                        continue
                    full_link = urljoin(final_url, raw_h)
                    if full_link not in seen_urls and is_same_domain(full_link, domain) and not is_non_news_url(full_link):
                        path_c = urlparse(full_link).path.strip("/")
                        if classify_page_type(full_link) == "article" or _looks_like_article_path(path_c):
                            discovered_urls.append(full_link)
                            seen_urls.add(full_link)

                # Fallback: candidate deep paths on homepage
                if not discovered_urls:
                    for a in soup.find_all("a", href=True):
                        raw_h = a["href"].strip()
                        if not raw_h or raw_h.startswith(("#", "javascript:", "mailto:", "tel:")):
                            continue
                        full_link = urljoin(final_url, raw_h)
                        if full_link not in seen_urls and is_same_domain(full_link, domain) and not is_non_news_url(full_link):
                            path_c = urlparse(full_link).path.strip("/")
                            if "/" in path_c and len(path_c) > 8:
                                discovered_urls.append(full_link)
                                seen_urls.add(full_link)

                if discovered_urls:
                    discovery_channel = "Homepage HTML Article Links"
                    logger.info("[WebsiteSetup] %s discovered %d URLs via homepage links", domain, len(discovered_urls))
        except Exception as h_err:
            homepage_fetch_error = str(h_err)
            logger.warning("[WebsiteSetup] Homepage fetch failed for %s: %s", domain, h_err)

    # 6. Sample Article Extraction
    extracted_sample_article: Optional[Dict[str, Any]] = None
    missing_fields: List[str] = []

    crawler = Crawler()
    if discovered_urls:
        sample_url = discovered_urls[0]
        try:
            if custom_html is not None:
                art_html = custom_html
                art_url = sample_url
            else:
                art_html, art_url, _ = safe_fetch_page(sample_url)

            is_art_blocked, art_block_reason = check_anti_bot_challenge(art_html)
            if is_art_blocked:
                homepage_has_antibot = True
                diagnostic_info = {
                    "code": "BOT_PROTECTION_BLOCKED",
                    "reason": art_block_reason,
                    "details": "Article page returned an anti-bot challenge.",
                    "recommendation": "Configure custom selectors or an RSS feed URL.",
                }
            else:
                # Extract clean article text and metadata
                art_soup = BeautifulSoup(art_html, "html.parser")
                analysis = crawler.analyze_page(html_content=art_html, url=art_url, keyword="")
                text_content = analysis.get("full_content") or ""
                extraction_type = "crawler:analyze_page"

                og_title = art_soup.find("meta", property="og:title") or art_soup.find("meta", attrs={"name": "twitter:title"})
                if og_title and og_title.get("content") and og_title.get("content").strip():
                    title = og_title.get("content").strip()
                else:
                    title = analysis.get("title") or (art_soup.title.get_text().strip() if art_soup.title else "")

                author = analysis.get("author") or ""
                pub_date = analysis.get("raw_pub_date") or analysis.get("published_date") or Crawler.detect_date(art_soup, art_url)
                summary = analysis.get("description") or ""

                if not title or title.lower() in ("untitled", "home", "index"):
                    missing_fields.append("title")
                if not text_content or len(text_content) < 80:
                    missing_fields.append("content")
                if not pub_date:
                    missing_fields.append("published_date")
                if not author:
                    missing_fields.append("author")

                extracted_sample_article = {
                    "url": art_url,
                    "title": title or "Untitled Article",
                    "author": author,
                    "published_date": pub_date.isoformat() if pub_date else None,
                    "content_length": len(text_content or ""),
                    "snippet": (summary or (text_content[:250] + "...") if text_content else ""),
                    "full_content_preview": (text_content[:600] + "...") if len(text_content or "") > 600 else (text_content or ""),
                    "extraction_method": extraction_type,
                }
        except Exception as ext_err:
            logger.warning("[WebsiteSetup] Sample extraction error on %s: %s", sample_url, ext_err)
            missing_fields.extend(["title", "content"])

    # 7. Validation Status Determination
    status = "UNSUPPORTED"
    duration = round(time.time() - t0, 3)

    if homepage_has_antibot:
        status = "UNSUPPORTED"
        if not diagnostic_info.get("code") or diagnostic_info["code"] == "OK":
            diagnostic_info = {
                "code": "BOT_PROTECTION_BLOCKED",
                "reason": "Anti-bot challenge detected",
                "details": "Cloudflare / WAF verification prevents direct scraping.",
                "recommendation": "Configure an RSS/Atom feed or declarative proxy for this domain.",
            }
    elif homepage_fetch_error:
        err_lower = homepage_fetch_error.lower()
        if any(w in err_lower for w in ["timeout", "timed out", "connection reset", "connection refused", "502", "503", "504", "dns"]):
            status = "TEMPORARY_ERROR"
            diagnostic_info = {
                "code": "CONNECTION_TIMEOUT",
                "reason": f"Connection issue: {homepage_fetch_error}",
                "details": "The target website did not respond in time or refused the connection.",
                "recommendation": "Check website availability and retry.",
            }
        elif any(w in err_lower for w in ["403", "401", "access denied", "forbidden"]):
            status = "UNSUPPORTED"
            diagnostic_info = {
                "code": "HTTP_FORBIDDEN",
                "reason": f"Access denied (HTTP 403/401): {homepage_fetch_error}",
                "details": "The target website blocks automated scrapers or requires authentication.",
                "recommendation": "An authorized API, feed URL, or proxy is required.",
            }
        else:
            status = "TEMPORARY_ERROR"
            diagnostic_info = {
                "code": "FETCH_ERROR",
                "reason": homepage_fetch_error,
                "details": "An error occurred while fetching the website homepage.",
                "recommendation": "Verify URL spelling and retry.",
            }
    elif discovered_urls and extracted_sample_article and "title" not in missing_fields and "content" not in missing_fields:
        status = "SUPPORTED"
        diagnostic_info = {
            "code": "OK",
            "reason": f"Successfully validated via {discovery_channel or 'generic pipeline'}",
            "details": f"Discovered {len(discovered_urls)} candidate links. Sample article extracted {extracted_sample_article.get('content_length', 0)} characters.",
            "recommendation": "Ready for registration as a Trusted Source.",
        }
    elif discovered_urls:
        status = "ADDITIONAL_CONFIGURATION_REQUIRED"
        diagnostic_info = {
            "code": "SELECTORS_REQUIRED",
            "reason": "Article links discovered, but article structure requires custom selectors",
            "details": f"Found {len(discovered_urls)} candidate URLs, but full content or title extraction yielded incomplete data ({', '.join(missing_fields)} missing).",
            "recommendation": "Configure Custom CSS Selectors & Rules for listing URL template and article content.",
        }
    else:
        status = "ADDITIONAL_CONFIGURATION_REQUIRED"
        diagnostic_info = {
            "code": "NO_ARTICLES_DISCOVERED",
            "reason": "Homepage accessible, but standard feeds and generic link patterns found no articles",
            "details": "The website uses custom layouts, client-side rendering, or non-standard paths.",
            "recommendation": "Provide an RSS/Atom feed URL or configure Custom CSS Selectors & Rules.",
        }

    # Map to standard status
    if status == "SUPPORTED":
        standard_status = "PASS"
    elif status == "UNSUPPORTED":
        standard_status = "BLOCKED" if homepage_has_antibot else "FAILED"
    elif status == "TEMPORARY_ERROR":
        standard_status = "FAILED"
    elif status == "ADDITIONAL_CONFIGURATION_REQUIRED":
        standard_status = "NEEDS_REVIEW"
    else:
        standard_status = status

    # Record validation execution to database
    val_id = record_validation(
        validation_type="URL",
        target_identifier=validated_url,
        target_name=label or domain,
        status=standard_status,
        failure_reason=diagnostic_info.get("reason"),
        diagnostic_code=diagnostic_info.get("code"),
        urls_discovered=len(discovered_urls),
        articles_extracted=1 if extracted_sample_article else 0,
        articles_persisted=0,
        duration_seconds=duration,
        adapter_detected=adapter_detected,
        adapter_class=adapter_class,
        adapter_config_file=adapter_config_file,
        adapter_valid=adapter_valid,
        discovery_method=discovery_channel,
        sample_article=extracted_sample_article,
        payload={
            "diagnostic_info": diagnostic_info,
            "missing_fields": missing_fields,
            "adapter_spec": adapter_spec,
            "domain": domain,
            "already_registered": already_registered,
        },
    )

    return {
        "status": status,
        "standard_status": standard_status,
        "validation_status": standard_status,
        "domain": domain,
        "normalized_url": validated_url,
        "already_registered": already_registered,
        "existing_source_id": existing_source_id,
        "existing_source_label": existing_source_label,
        "discovery_channel": discovery_channel,
        "discovery_method": discovery_channel,
        "adapter_name": adapter_name or adapter_detected,
        "adapter_type": adapter_detected,
        "adapter_detected": adapter_detected,
        "adapter_class": adapter_class,
        "adapter_config_file": adapter_config_file,
        "adapter_valid": adapter_valid,
        "adapter_spec": adapter_spec,
        "reason": diagnostic_info.get("reason", ""),
        "discovered_links_count": len(discovered_urls),
        "discovered_urls_count": len(discovered_urls),
        "discovered_sample_links": discovered_urls[:5],
        "extracted_sample_article": extracted_sample_article,
        "sample_articles": [extracted_sample_article] if extracted_sample_article else [],
        "missing_fields": missing_fields,
        "diagnostic_info": diagnostic_info,
        "validation_duration_seconds": duration,
        "validation_id": val_id,
    }


def register_new_website(
    url: str,
    label: str,
    group: Optional[str] = "general_news",
    type: Optional[str] = "news",
    language: Optional[str] = "en",
    notes: Optional[str] = "",
    enabled: bool = False,
    feed_url: Optional[str] = None,
    sitemap_url: Optional[str] = None,
    custom_selectors: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Registers a new website in config/urls.json with duplicate prevention and safe persistence.
    If custom selectors or feed URLs are provided, also persists the declarative adapter configuration.
    """
    norm_url = normalize_website_url(url)
    validated_url = validate_safe_url(norm_url)
    domain = bare_domain(validated_url)

    # 1. Duplicate Prevention
    existing = find_source_by_domain(domain)
    if existing:
        raise ValueError(
            f"Website domain '{domain}' is already registered as '{existing.get('label')}' (ID {existing.get('id')}). Duplicate registrations are prevented."
        )

    # 2. Prepare Config Entry
    clean_label = (label or "").strip() or domain
    clean_group = (group or "").strip() or "general_news"
    clean_type = (type or "").strip() or "news"
    clean_lang = (language or "").strip() or "en"
    clean_notes = (notes or "").strip()

    entry: Dict[str, Any] = {
        "url": validated_url,
        "label": clean_label,
        "group": clean_group,
        "type": clean_type,
        "language": clean_lang,
        "notes": clean_notes,
        "enabled": bool(enabled),
    }

    if feed_url and feed_url.strip():
        entry["feed_url"] = feed_url.strip()
    if sitemap_url and sitemap_url.strip():
        entry["sitemap_url"] = sitemap_url.strip()

    # 3. Persist to config/urls.json
    created = add_source(entry)
    if not created or not created.get("id"):
        raise RuntimeError("Failed to persist source entry to config/urls.json")

    # 4. If custom selectors are provided, persist to config/site_adapters/custom_selectors.json
    if custom_selectors:
        save_custom_selectors_for_domain(domain, custom_selectors)

    # 5. Fetch updated stats
    all_sources = load_sources().get("urls", [])
    sources_enabled = sum(1 for s in all_sources if s.get("enabled", True))
    sources_total = len(all_sources)

    logger.info("[WebsiteSetup] Registered new website: ID=%d, domain=%s, label=%s, enabled=%s", created["id"], domain, clean_label, enabled)

    return {
        "success": True,
        "source": created,
        "domain": domain,
        "sources_enabled": sources_enabled,
        "sources_total": sources_total,
        "message": f"Successfully registered '{clean_label}' ({domain}) into Trusted Sources.",
    }


def get_available_groups() -> Dict[str, str]:
    """
    Returns available source groups from config/urls.json.
    """
    data = load_sources()
    return data.get("groups", {
        "general_news": "General international news outlets",
        "china": "Chinese state media and government",
        "bangladesh": "Bangladesh news, government, and civil society",
        "myanmar": "Myanmar / Burmese news and media",
        "pakistan_central_asia": "Pakistan, Balochistan, and Central Asia",
        "northeast_india": "Northeast India regional press",
        "southeast_asia": "Southeast Asia Region",
        "think_tank_global": "Global think tanks and research institutes",
        "maritime_defense_journals": "Maritime and defense academic journals",
    })


def load_all_custom_selectors() -> List[Dict[str, Any]]:
    """
    Loads all entries from config/site_adapters/custom_selectors.json.
    """
    with _selectors_lock:
        if not _CUSTOM_SELECTORS_FILE.exists():
            return []
        try:
            with open(_CUSTOM_SELECTORS_FILE, "r", encoding="utf-8") as fh:
                data = json.load(fh)
                return data if isinstance(data, list) else []
        except Exception as exc:
            logger.warning("[WebsiteSetup] Error reading %s: %s", _CUSTOM_SELECTORS_FILE, exc)
            return []


def save_custom_selectors_for_domain(domain: str, spec: Dict[str, Any]) -> Dict[str, Any]:
    """
    Saves or updates declarative adapter custom selectors for a domain
    in config/site_adapters/custom_selectors.json.
    """
    clean_domain = bare_domain(domain)
    with _selectors_lock:
        _SITE_ADAPTERS_DIR.mkdir(parents=True, exist_ok=True)
        entries = []
        if _CUSTOM_SELECTORS_FILE.exists():
            try:
                with open(_CUSTOM_SELECTORS_FILE, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                    if isinstance(raw, list):
                        entries = raw
            except Exception:
                entries = []

        # Find or create entry
        found = False
        for e in entries:
            if bare_domain(e.get("domain", "")) == clean_domain:
                e["adapter"] = "declarative"
                e["spec"] = spec
                found = True
                break

        if not found:
            entries.append({
                "domain": clean_domain,
                "adapter": "declarative",
                "spec": spec,
            })

        with open(_CUSTOM_SELECTORS_FILE, "w", encoding="utf-8") as fh:
            json.dump(entries, fh, indent=2, ensure_ascii=False)

    logger.info("[WebsiteSetup] Saved custom selectors for domain %s in %s", clean_domain, _CUSTOM_SELECTORS_FILE)
    return {"domain": clean_domain, "spec": spec, "saved": True}


def get_custom_selectors_for_domain(domain: str) -> Optional[Dict[str, Any]]:
    """
    Retrieves custom selectors for a domain if configured.
    """
    clean_domain = bare_domain(domain)
    entries = load_all_custom_selectors()
    for e in entries:
        if bare_domain(e.get("domain", "")) == clean_domain:
            return e.get("spec")
    return None


def test_custom_selectors_on_domain(domain_or_url: str, spec: Dict[str, Any]) -> Dict[str, Any]:
    """
    Tests custom declarative CSS selectors against a domain without persisting.
    """
    norm_url = normalize_website_url(domain_or_url)
    validated_url = validate_safe_url(norm_url)
    domain = bare_domain(validated_url)

    adapter = DeclarativeAdapter(spec)
    discovered: List[str] = []
    sample_article: Optional[Dict[str, Any]] = None

    try:
        records = adapter.discover(
            seed_url=validated_url,
            keywords=[],
            since=None,
            until=None,
            full_dump=False,
            cursor=None,
        )
        for rec in records:
            if rec and rec.url:
                discovered.append(rec.url)
            if len(discovered) >= 5:
                break
    except Exception as exc:
        return {
            "success": False,
            "domain": domain,
            "error": f"Discovery failed with provided selectors: {exc}",
            "discovered_urls": [],
            "sample_article": None,
        }

    if discovered:
        try:
            art_html, art_url, _ = safe_fetch_page(discovered[0])
            soup = BeautifulSoup(art_html, "html.parser")
            title = ""
            if spec.get("title_selector"):
                t_node = soup.select_one(spec["title_selector"])
                if t_node:
                    title = t_node.get_text(strip=True)
            if not title and soup.title:
                title = soup.title.get_text(strip=True)

            content = ""
            if spec.get("content_selector"):
                c_node = soup.select_one(spec["content_selector"])
                if c_node:
                    content = " ".join(c_node.get_text(strip=True).split())

            sample_article = {
                "url": art_url,
                "title": title or "Untitled",
                "content_length": len(content),
                "preview": content[:300] + ("..." if len(content) > 300 else ""),
            }
        except Exception as exc:
            logger.debug("[WebsiteSetup] Test extraction error on %s: %s", discovered[0], exc)

    return {
        "success": bool(discovered),
        "domain": domain,
        "discovered_urls_count": len(discovered),
        "discovered_urls": discovered,
        "sample_article": sample_article,
        "message": f"Found {len(discovered)} URLs using provided selectors." if discovered else "No URLs found with provided selectors.",
    }
