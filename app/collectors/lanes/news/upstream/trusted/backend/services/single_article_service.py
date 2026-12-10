"""
backend/services/single_article_service.py

Service for Single-Article Fetch:
1. Validates submitted URL with SSRF protection.
2. Identifies if the domain is a configured trusted source or unconfigured website.
3. Dispatches to matching site adapter (e.g. declarative spec selectors) or safe generic extractor.
4. Extracts comprehensive article metadata: title, website name, canonical URL, author,
   published date, modified date, summary, category, tags, language, image, content, preview.
5. Manages collection timestamps in UTC (start, completion, duration).
6. Preserves collection history & handles duplicate detection in accordance with existing project models.
7. Operates completely independently from full-crawl workflows.
"""
import email.utils
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.adapters.platforms.declarative import DeclarativeAdapter
from backend.adapters.registry import get_adapter_for_domain
from backend.crawler import Crawler
from backend.models import CrawledURL, SearchQuery
from backend.security import SecurityValidationError, safe_fetch_page, validate_safe_url
from backend.services.trusted_sources_config import load_sources
from backend.sitemap_discovery import discover_from_feeds, discover_from_sitemap
from backend.url_classifier import (
    bare_domain,
    classify_page_type,
    is_non_news_url,
    is_same_domain,
    _looks_like_article_path,
)

logger = logging.getLogger("keywordscout.single_article")


def extract_modified_date(soup: BeautifulSoup, headers: Optional[Dict[str, str]] = None) -> Optional[datetime]:
    """
    Extracts the last modified / updated timestamp from JSON-LD, meta tags,
    or HTTP headers. Returns timezone-aware UTC datetime or None.
    Rejects future-dated values.
    """
    now = datetime.now(timezone.utc)

    # 1. JSON-LD dateModified
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            raw = tag.string or tag.get_text() or ""
            data = json.loads(raw)
        except Exception:
            continue
        candidates = data if isinstance(data, list) else [data]
        flattened = []
        for c in candidates:
            if isinstance(c, dict) and isinstance(c.get("@graph"), list):
                flattened.extend(c["@graph"])
            else:
                flattened.append(c)
        for node in flattened:
            if isinstance(node, dict):
                raw_mod = node.get("dateModified")
                if raw_mod:
                    parsed = Crawler._parse_iso_date(str(raw_mod))
                    if parsed and parsed <= now:
                        return parsed

    # 2. Meta tags
    meta_props = [
        ("meta", {"property": "article:modified_time"}),
        ("meta", {"property": "og:updated_time"}),
        ("meta", {"name": "last-modified"}),
        ("meta", {"name": "dateModified"}),
        ("meta", {"name": "revised"}),
    ]
    for tag_name, attrs in meta_props:
        tag = soup.find(tag_name, attrs=attrs)
        if tag:
            val = tag.get("content") or tag.get("value")
            if val:
                parsed = Crawler._parse_iso_date(str(val))
                if parsed and parsed <= now:
                    return parsed

    # 3. HTTP headers Last-Modified
    if headers and "last-modified" in headers:
        try:
            parsed_hdr = email.utils.parsedate_to_datetime(headers["last-modified"])
            if parsed_hdr.tzinfo is None:
                parsed_hdr = parsed_hdr.replace(tzinfo=timezone.utc)
            if parsed_hdr <= now:
                return parsed_hdr
        except Exception:
            pass

    return None


def extract_tags(soup: BeautifulSoup) -> List[str]:
    """
    Extracts article tags/keywords from meta tags or JSON-LD.
    Returns a deduplicated list of strings.
    """
    tags: List[str] = []

    # 1. Multiple <meta property="article:tag">
    for tag in soup.find_all("meta", property="article:tag"):
        content = tag.get("content")
        if content and content.strip():
            tags.append(content.strip())

    # 2. <meta name="keywords">
    if not tags:
        kw_tag = soup.find("meta", attrs={"name": "keywords"})
        if kw_tag and kw_tag.get("content"):
            raw_kws = kw_tag.get("content")
            tags.extend([k.strip() for k in raw_kws.split(",") if k.strip()])

    # 3. JSON-LD keywords
    if not tags:
        for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
            try:
                data = json.loads(tag.string or tag.get_text() or "")
                nodes = data if isinstance(data, list) else [data]
                for n in nodes:
                    if isinstance(n, dict) and "keywords" in n:
                        kws = n["keywords"]
                        if isinstance(kws, list):
                            tags.extend([str(k).strip() for k in kws if str(k).strip()])
                        elif isinstance(kws, str):
                            tags.extend([k.strip() for k in kws.split(",") if k.strip()])
            except Exception:
                continue

    # Deduplicate while preserving order
    return list(dict.fromkeys(tags))[:25]


def extract_category(soup: BeautifulSoup, default_group: Optional[str] = None) -> Optional[str]:
    """
    Extracts article category / section from meta tags or JSON-LD.
    """
    for prop in ["article:section", "category", "section"]:
        tag = soup.find("meta", property=prop) or soup.find("meta", attrs={"name": prop})
        if tag and tag.get("content"):
            val = tag.get("content").strip()
            if val:
                return val

    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
            nodes = data if isinstance(data, list) else [data]
            for n in nodes:
                if isinstance(n, dict) and "articleSection" in n:
                    sec = n["articleSection"]
                    if isinstance(sec, list) and sec:
                        return str(sec[0]).strip()
                    elif isinstance(sec, str) and sec.strip():
                        return sec.strip()
        except Exception:
            continue

    return default_group if default_group else None


def extract_canonical_url(soup: BeautifulSoup, fallback_url: str) -> str:
    """Extracts canonical URL or falls back to provided URL."""
    canonical_tag = soup.find("link", rel=lambda r: r and "canonical" in r.lower())
    if canonical_tag and canonical_tag.get("href"):
        href = canonical_tag.get("href").strip()
        if href:
            return urljoin(fallback_url, href)

    og_url = soup.find("meta", property="og:url")
    if og_url and og_url.get("content"):
        content = og_url.get("content").strip()
        if content:
            return urljoin(fallback_url, content)

    return fallback_url


def extract_website_name(soup: BeautifulSoup, configured_label: Optional[str], domain: str) -> str:
    """Determines website name from config, og:site_name, JSON-LD, or domain."""
    if configured_label:
        return configured_label

    og_site = soup.find("meta", property="og:site_name")
    if og_site and og_site.get("content"):
        name = og_site.get("content").strip()
        if name:
            return name

    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
            nodes = data if isinstance(data, list) else [data]
            for n in nodes:
                if isinstance(n, dict):
                    pub = n.get("publisher")
                    if isinstance(pub, dict) and pub.get("name"):
                        return str(pub["name"]).strip()
        except Exception:
            continue

    return domain


def generate_article_preview(full_content: str, max_words: int = 150) -> str:
    """Generates a readable article preview from lead paragraphs."""
    if not full_content:
        return ""

    paragraphs = [p.strip() for p in full_content.split("\n\n") if p.strip()]
    if paragraphs:
        preview_parts = []
        word_count = 0
        for p in paragraphs:
            preview_parts.append(p)
            word_count += len(p.split())
            if word_count >= max_words:
                break
        return "\n\n".join(preview_parts)

    words = full_content.split()
    if len(words) <= max_words:
        return full_content
    return " ".join(words[:max_words]) + "..."


def check_trusted_source(domain: str) -> Tuple[bool, Optional[int], Optional[str], Optional[str]]:
    """
    Checks if domain matches a configured trusted source in config/urls.json.
    Returns (is_configured, source_id, label, group).
    """
    clean_domain = bare_domain(domain)
    try:
        sources_data = load_sources()
        for s in sources_data.get("urls", []):
            s_url = s.get("url")
            if s_url and bare_domain(s_url) == clean_domain:
                return True, s.get("id"), s.get("label"), s.get("group")
    except Exception as exc:
        logger.warning("Error checking trusted sources config: %s", exc)

    return False, None, None, None


def fetch_single_article(
    url: str,
    db: Optional[Session] = None,
    persist: bool = True,
    custom_html: Optional[str] = None  # for testing / mock injection
) -> Dict[str, Any]:
    """
    Executes a single article fetch and returns structured metadata and collection info.
    """
    fetch_started_at = datetime.now(timezone.utc)

    # 1. Validate URL and check SSRF
    validated_url = validate_safe_url(url)
    domain = bare_domain(validated_url)

    # 2. Check if website is configured in trusted source database
    is_configured, source_id, source_label, source_group = check_trusted_source(domain)

    # 3. Check if domain has a registered site adapter
    adapter = get_adapter_for_domain(domain)
    extraction_method: str = "generic:trafilatura+bs4"
    if adapter:
        if isinstance(adapter, DeclarativeAdapter):
            extraction_method = f"adapter:declarative ({getattr(adapter, 'name', 'declarative')})"
        else:
            extraction_method = f"adapter:{getattr(adapter, 'name', type(adapter).__name__)}"

    # 4. Fetch the page safely
    final_url = validated_url
    resp_headers: Dict[str, str] = {}
    if custom_html is not None:
        html_content = custom_html
    else:
        try:
            html_content, final_url, resp_headers = safe_fetch_page(validated_url)
        except Exception as exc:
            logger.error("Failed to fetch article from %s: %s", validated_url, exc)
            raise

    # Check Content-Type header to reject unsupported non-text media
    ctype = resp_headers.get("content-type", "").lower()
    if ctype and not any(allowed in ctype for allowed in ["text", "html", "xml", "json"]):
        raise ValueError(f"Unsupported content type '{ctype}'. The URL returned non-HTML/non-text media.")

    # 5. Extract metadata & content
    crawler = Crawler()
    try:
        is_err, err_type = crawler.is_error_page(html_content)
        if is_err:
            raise SecurityValidationError(f"The fetched page appears to be an error page ({err_type})")

        soup = BeautifulSoup(html_content, "html.parser")
        analysis = crawler.analyze_page(html_content=html_content, url=final_url, keyword="")

        # Title: check og:title / twitter:title first to get clean headline without site branding, fallback to analysis
        og_title_tag = soup.find("meta", property="og:title") or soup.find("meta", attrs={"name": "twitter:title"})
        if og_title_tag and og_title_tag.get("content") and og_title_tag.get("content").strip():
            title = og_title_tag.get("content").strip()
        else:
            title = analysis.get("title") or "Untitled"

        # Canonical URL
        canonical_url = extract_canonical_url(soup, final_url)
        # Author
        author = analysis.get("author") or "Unknown"
        # Description
        description = analysis.get("description") or ""
        # Publication Date (UTC datetime or None)
        pub_date: Optional[datetime] = analysis.get("raw_pub_date") or analysis.get("published_date") or Crawler.detect_date(soup, final_url)
        # Last Modified Date (UTC datetime or None)
        mod_date: Optional[datetime] = extract_modified_date(soup, resp_headers)
        # Category
        category = extract_category(soup, default_group=source_group)
        # Tags
        tags = extract_tags(soup)
        # Language
        language = analysis.get("language") or "en"
        # Featured image URL
        image_url = analysis.get("image_url")
        # Full content
        full_content = analysis.get("full_content") or ""

        # Declarative adapter spec selector overrides (if applicable)
        if adapter and isinstance(adapter, DeclarativeAdapter):
            spec = getattr(adapter, "spec", {})
            if spec.get("title_selector"):
                t_node = soup.select_one(spec["title_selector"])
                if t_node and t_node.get_text(strip=True):
                    title = t_node.get_text(strip=True)
            if spec.get("content_selector"):
                c_nodes = soup.select(spec["content_selector"])
                if c_nodes:
                    custom_text = "\n\n".join(n.get_text(separator=" ", strip=True) for n in c_nodes if n.get_text(strip=True))
                    if custom_text:
                        full_content = custom_text
            if spec.get("date_selector"):
                d_node = soup.select_one(spec["date_selector"])
                if d_node:
                    attr = spec.get("date_attr", "datetime")
                    d_val = d_node.get(attr) if attr else d_node.get_text(strip=True)
                    if d_val:
                        parsed_d = Crawler._parse_iso_date(str(d_val))
                        if parsed_d:
                            pub_date = parsed_d

        website_name = extract_website_name(soup, source_label, domain)
        preview = generate_article_preview(full_content)
        content_hash = Crawler.calculate_content_hash(full_content)

        # Reject empty or unextractable article content
        if not full_content or len(full_content.strip()) < 30:
            raise ValueError(
                "The fetched page does not contain extractable article text or the content is empty. "
                "The URL may be a homepage, category index, paywalled, or require JavaScript rendering."
            )
    finally:
        crawler.close()

    fetch_completed_at = datetime.now(timezone.utc)
    duration_seconds = round((fetch_completed_at - fetch_started_at).total_seconds(), 2)

    # 6. Duplicate detection & optional persistence
    result_source = "NEWLY_SCRAPED"
    is_duplicate = False
    collection_id: Optional[int] = None

    if db is not None:
        try:
            # Check by exact URL
            existing_url = db.scalars(
                select(CrawledURL).where(CrawledURL.url == final_url).order_by(CrawledURL.id.desc())
            ).first()

            if existing_url:
                result_source = "ALREADY_IN_DB"
                is_duplicate = False
            elif content_hash:
                # Check by content hash
                existing_hash = db.scalars(
                    select(CrawledURL).where(CrawledURL.content_hash == content_hash).order_by(CrawledURL.id.desc())
                ).first()
                if existing_hash:
                    result_source = "ALREADY_IN_DB"
                    is_duplicate = True

            if persist:
                # Create SearchQuery to preserve collection run history
                search_query = SearchQuery(
                    keyword=f"[Single Article] {title[:80]}",
                    match_type="phrase",
                    source_type="single_article",
                    direct_urls=final_url,
                    engine="fast",
                    status="completed",
                    total_urls_found=1,
                    total_urls_crawled=1,
                    total_urls_matched=1,
                    created_at=fetch_started_at,
                    updated_at=fetch_completed_at
                )
                db.add(search_query)
                db.flush()

                crawled_rec = CrawledURL(
                    search_id=search_query.id,
                    url=final_url,
                    domain=domain,
                    title=title,
                    snippet=description[:300] if description else (preview[:300] if preview else ""),
                    description=description,
                    full_content=full_content,
                    raw_html=None,
                    author=author,
                    image_url=image_url,
                    language=language,
                    published_date=pub_date,
                    content_hash=content_hash,
                    status="matched",
                    result_source=result_source,
                    is_duplicate=is_duplicate,
                    discovered_at=fetch_started_at
                )
                db.add(crawled_rec)
                db.commit()
                collection_id = search_query.id
        except Exception as db_err:
            db.rollback()
            logger.warning("Database persistence for single article skipped/failed: %s", db_err)

    # 7. Construct response structure
    adapter_name = getattr(adapter, "name", type(adapter).__name__) if adapter else None
    return {
        "success": True,
        "status": "success",
        "article": {
            "title": title,
            "website_name": website_name,
            "domain": domain,
            "url": final_url,
            "canonical_url": canonical_url,
            "discovered_url": final_url,
            "author": author if author and author != "Unknown" else None,
            "published_date": pub_date.isoformat() if pub_date else None,
            "modified_date": mod_date.isoformat() if mod_date else None,
            "description": description if description else None,
            "category": category,
            "tags": tags,
            "language": language,
            "image_url": image_url,
            "content": full_content,
            "preview": preview,
            "is_configured_source": is_configured,
            "source_id": source_id,
        },
        "collection": {
            "scrape_date": fetch_started_at.strftime("%Y-%m-%d"),
            "scrape_time": fetch_started_at.strftime("%H:%M:%SZ"),
            "fetch_started_at": fetch_started_at.isoformat(),
            "fetch_completed_at": fetch_completed_at.isoformat(),
            "duration_seconds": duration_seconds,
            "status": "completed",
            "extraction_method": extraction_method,
            "adapter_used": adapter_name if adapter_name else "None (Generic extractor)",
            "collection_id": collection_id,
            "result_source": result_source,
            "is_duplicate": is_duplicate,
        }
    }


def normalize_domain_input(raw: str) -> str:
    """
    Safely normalizes and validates an entered domain string.
    Accepts e.g. 'bbc.com', 'https://bbc.com/', 'news.bbc.co.uk'.
    Rejects SSRF patterns, private IPs, loopback, file/javascript schemes,
    and invalid domain characters.
    """
    clean = (raw or "").strip()
    if not clean:
        raise ValueError("Website domain is required")

    # If scheme was included, parse and extract netloc
    if "://" in clean:
        parsed = urlparse(clean)
        if parsed.scheme.lower() not in ("http", "https"):
            raise SecurityValidationError(f"Invalid scheme '{parsed.scheme}'. Only HTTP and HTTPS are permitted.")
        clean = parsed.netloc or parsed.path

    # Strip port if present
    if ":" in clean:
        clean = clean.split(":")[0]

    # Strip path or query if entered e.g. bbc.com/news
    if "/" in clean:
        clean = clean.split("/")[0]

    domain = bare_domain(clean).strip().lower()
    if domain.startswith("www."):
        domain = domain[4:]

    if not domain or "." not in domain or len(domain) < 3:
        raise ValueError(f"Invalid domain '{raw}'. Please provide a valid website domain, e.g. bbc.com")

    # Reject invalid characters or spaces
    if any(c in domain for c in (" ", "\t", "\r", "\n", "\\", "<", ">", '"', "'", "`")):
        raise ValueError(f"Domain contains forbidden characters: '{raw}'")

    # SSRF guard on domain itself
    validate_safe_url(f"https://{domain}")
    return domain


def discover_one_article_url(
    domain: str,
    is_configured: bool = False,
    custom_html: Optional[str] = None
) -> Tuple[str, str, Optional[str]]:
    """
    Discovers exactly one article URL from a website domain using:
    1. Registered site adapter (e.g. declarative spec or custom collector)
    2. RSS/Atom Feeds (discover_from_feeds)
    3. XML Sitemaps (discover_from_sitemap)
    4. Homepage HTML news link extraction
    Returns (discovered_article_url, discovery_method, adapter_name).
    """
    base_url = f"https://{domain}"

    # If custom HTML injected (mock / test mode)
    if custom_html is not None:
        soup = BeautifulSoup(custom_html, "html.parser")
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if href and not href.startswith(("#", "javascript:", "mailto:")):
                full_u = urljoin(base_url, href)
                if not is_non_news_url(full_u):
                    return full_u, "mock_custom_html", None
        return f"{base_url}/sample-article-1", "mock_custom_html", None

    # Step 1: Check registered site adapter
    adapter = get_adapter_for_domain(domain)
    adapter_name = None
    if adapter:
        adapter_name = getattr(adapter, "name", type(adapter).__name__)
        try:
            records = adapter.collect(
                seed_url=base_url,
                keywords=[],
                since=None,
                until=None,
                full_dump=False,
                cursor=None
            )
            for rec in records:
                if rec and rec.url:
                    logger.info("Discovered article via adapter '%s': %s", adapter_name, rec.url)
                    return rec.url, f"adapter:{adapter_name}", adapter_name
        except Exception as exc:
            logger.warning("Adapter discovery failed for '%s': %s; continuing to feeds/sitemaps", domain, exc)

    # Step 2: RSS / Atom Feeds
    try:
        feed_urls = discover_from_feeds(base_url, max_urls=10)
        for u in feed_urls:
            if is_same_domain(u, domain) and not is_non_news_url(u):
                if classify_page_type(u) == "article" or _looks_like_article_path(urlparse(u).path.strip('/')):
                    logger.info("Discovered article via feed on '%s': %s", domain, u)
                    return u, "rss_feed", adapter_name
        for u in feed_urls:
            if is_same_domain(u, domain) and not is_non_news_url(u):
                logger.info("Discovered candidate article via feed on '%s': %s", domain, u)
                return u, "rss_feed", adapter_name
    except Exception as exc:
        logger.debug("Feed discovery error on '%s': %s", domain, exc)

    # Step 3: XML Sitemaps
    try:
        sitemap_urls = discover_from_sitemap(base_url, max_urls=10)
        for u in sitemap_urls:
            if is_same_domain(u, domain) and not is_non_news_url(u):
                if classify_page_type(u) == "article" or _looks_like_article_path(urlparse(u).path.strip('/')):
                    logger.info("Discovered article via sitemap on '%s': %s", domain, u)
                    return u, "sitemap", adapter_name
        for u in sitemap_urls:
            if is_same_domain(u, domain) and not is_non_news_url(u):
                logger.info("Discovered candidate article via sitemap on '%s': %s", domain, u)
                return u, "sitemap", adapter_name
    except Exception as exc:
        logger.debug("Sitemap discovery error on '%s': %s", domain, exc)

    # Step 4: Homepage HTML Link Extraction
    try:
        html_content, final_url, _ = safe_fetch_page(base_url)
        soup = BeautifulSoup(html_content, "html.parser")
        candidate_links: List[str] = []
        for a in soup.find_all("a", href=True):
            raw_href = a["href"].strip()
            if not raw_href or raw_href.startswith(("#", "javascript:", "mailto:", "tel:")):
                continue
            full_link = urljoin(final_url, raw_href)
            if is_same_domain(full_link, domain) and not is_non_news_url(full_link):
                candidate_links.append(full_link)

        # High-confidence article paths
        for link in candidate_links:
            path_clean = urlparse(link).path.strip('/')
            if classify_page_type(link) == "article" or _looks_like_article_path(path_clean):
                logger.info("Discovered article via homepage on '%s': %s", domain, link)
                return link, "homepage_link", adapter_name

        # Deep paths fallback
        for link in candidate_links:
            path_clean = urlparse(link).path.strip('/')
            if "/" in path_clean and len(path_clean) > 8:
                logger.info("Discovered candidate link via homepage on '%s': %s", domain, link)
                return link, "homepage_link", adapter_name
    except Exception as exc:
        logger.warning("Homepage HTML link discovery failed for '%s': %s", domain, exc)

    raise ValueError(
        f"No discoverable articles found on '{domain}'. The website may require login, block automated crawlers, or lack accessible public articles."
    )


def discover_and_fetch_one_article(
    domain_or_url: str,
    source_type: Optional[str] = None,
    input_mode: Optional[str] = None,
    db: Optional[Session] = None,
    persist: bool = True,
    custom_html: Optional[str] = None
) -> Dict[str, Any]:
    """
    Main entry point for Single-Article Fetch:
    1. Supports two input modes: 'domain' (discover one article) and 'url' (fetch exact direct URL).
    2. Identifies if domain is configured in Trusted Sources.
    3. If configured source requested, verifies domain belongs to configured sources.
    4. Fetches and extracts metadata, full content, and collection timestamps.
    5. In direct URL mode, bypasses discovery entirely and never returns fallback articles on failure.
    6. Ensures zero side-effects on full crawls or source lists.
    """
    raw_target = (domain_or_url or "").strip()
    if not raw_target:
        raise ValueError("Website domain or article URL is required")

    adapter_name: Optional[str] = None

    # Determine input mode ('url' vs 'domain')
    mode = (input_mode or "").strip().lower()
    if not mode:
        # Auto-detect if not explicitly passed
        parsed = urlparse(raw_target if "://" in raw_target else f"https://{raw_target}")
        path_clean = parsed.path.strip('/')
        if "://" in raw_target and path_clean and len(path_clean) > 3:
            mode = "url"
        else:
            mode = "domain"

    if mode == "url":
        target_url_raw = raw_target if "://" in raw_target else f"https://{raw_target}"
        target_url = validate_safe_url(target_url_raw)
        domain = bare_domain(target_url)
        is_configured, source_id, source_label, source_group = check_trusted_source(domain)

        # Configured website tab validation: if user requested configured source, verify it
        if source_type == "configured" and not is_configured:
            raise ValueError(
                f"The article URL domain '{domain}' is not configured in Trusted Sources. "
                "Please enter an article URL from a configured website or switch to the New Website tab."
            )

        discovery_method = "direct_url"
        result = fetch_single_article(target_url, db=db, persist=persist, custom_html=custom_html)
        result["collection"]["extraction_method"] = "Direct URL Fetch (Bypassed discovery)"
        result["article"]["discovered_url"] = target_url
    else:
        domain = normalize_domain_input(raw_target)
        is_configured, source_id, source_label, source_group = check_trusted_source(domain)
        if source_type == "configured" and not is_configured:
            raise ValueError(
                f"Domain '{domain}' is not configured in Trusted Sources. "
                "Please select a configured website from the list or switch to the New Website tab."
            )
        article_url, discovery_method, adapter_name = discover_one_article_url(
            domain,
            is_configured=is_configured,
            custom_html=custom_html
        )
        result = fetch_single_article(article_url, db=db, persist=persist, custom_html=custom_html)
        result["article"]["discovered_url"] = article_url

    result["collection"]["discovery_method"] = discovery_method

    # Format adapter_used clearly
    if adapter_name:
        result["collection"]["adapter_used"] = adapter_name
    else:
        adapter = get_adapter_for_domain(domain)
        if adapter:
            result["collection"]["adapter_used"] = getattr(adapter, "name", type(adapter).__name__)
        else:
            result["collection"]["adapter_used"] = "None (Generic extractor)"

    return result

