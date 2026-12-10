"""
backend/services/multi_article_service.py

Service for Multi-Article Collection from Newly Added and Configured Websites:
1. Multi-article discovery and collection using user-selected date ranges.
2. Consistent IST and UTC timezone boundaries:
   - "today": Calendar day in IST (00:00:00 IST to 23:59:59 IST).
   - "last_1_day": Rolling 24 hours back from collection timestamp.
   - "last_7_days": Rolling 7 days back from collection timestamp.
   - "last_15_days": Rolling 15 days back from collection timestamp.
   - "custom": User-supplied start and end calendar days in IST.
3. Automatic reuse of existing adapters (Feed, WordPress, Quintype, Declarative, Bespoke)
   and fallback to multi-stage generic discovery (RSS/Atom feeds, XML sitemaps, HTML links).
4. Full article content and description extraction without truncation.
5. Database ingestion through existing SearchQuery and CrawledURL pipeline with
   provenance tracking, deduplication (URL & SimHash/content_hash), and safe updates.
6. Diagnostic detection and reporting for unsupported or anti-bot protected websites.
7. Zero side-effects on scheduled crawls or Schedule ID 155.
"""

import email.utils
import json
import logging
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.adapters.base import ArticleRecord, SiteAdapter
from backend.adapters.platforms.declarative import DeclarativeAdapter
from backend.adapters.registry import get_adapter_for_domain
from backend.crawler import Crawler
from backend.models import CrawledURL, SearchQuery
from backend.security import (
    SecurityValidationError,
    safe_fetch_page,
    validate_safe_url,
)
from backend.services.single_article_service import (
    check_trusted_source,
    extract_canonical_url,
    extract_category,
    extract_modified_date,
    extract_tags,
    extract_website_name,
    generate_article_preview,
    normalize_domain_input,
)
from backend.services.trusted_sources_config import add_source, load_sources
from backend.simhash_dedup import compute_simhash
from backend.sitemap_discovery import discover_from_feeds, discover_from_sitemap
from backend.url_classifier import (
    bare_domain,
    classify_page_type,
    is_non_news_url,
    is_same_domain,
    _looks_like_article_path,
)

logger = logging.getLogger("keywordscout.multi_article_service")

# Indian Standard Time (UTC+05:30)
IST_TZ = timezone(timedelta(hours=5, minutes=30))


def resolve_date_range(
    option: str,
    custom_start: Optional[str] = None,
    custom_end: Optional[str] = None,
    reference_time: Optional[datetime] = None,
) -> Tuple[datetime, datetime, Dict[str, Any]]:
    """
    Resolves start and end boundaries in UTC and IST.
    Supports:
      - 'today': Calendar-day range in IST (00:00:00 to 23:59:59.999999 IST).
      - 'last_1_day': Rolling 24-hour window prior to reference_time.
      - 'last_7_days': Rolling 7-day window prior to reference_time.
      - 'last_15_days': Rolling 15-day window prior to reference_time.
      - 'custom': Calendar-day range in IST from custom_start 00:00:00 to custom_end 23:59:59.999999 IST.

    Returns:
      (since_utc, until_utc, metadata_dict)
    """
    ref_utc = reference_time or datetime.now(timezone.utc)
    if ref_utc.tzinfo is None:
        ref_utc = ref_utc.replace(tzinfo=timezone.utc)
    now_ist = ref_utc.astimezone(IST_TZ)

    clean_option = (option or "today").strip().lower()

    if clean_option == "today":
        start_ist = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
        end_ist = now_ist.replace(hour=23, minute=59, second=59, microsecond=999999)
        since_utc = start_ist.astimezone(timezone.utc)
        until_utc = end_ist.astimezone(timezone.utc)
        definition = "Calendar day in Indian Standard Time (IST) from 00:00:00 IST to 23:59:59 IST"
        label = "Today (Calendar Day IST)"

    elif clean_option in ("last_1_day", "last_1_days", "1day"):
        since_utc = ref_utc - timedelta(days=1)
        until_utc = ref_utc
        definition = "Rolling 24-hour period prior to current time"
        label = "Last 1 Day (Rolling 24h)"

    elif clean_option in ("last_7_days", "7days"):
        since_utc = ref_utc - timedelta(days=7)
        until_utc = ref_utc
        definition = "Rolling 7-day period prior to current time"
        label = "Last 7 Days (Rolling 7d)"

    elif clean_option in ("last_15_days", "15days"):
        since_utc = ref_utc - timedelta(days=15)
        until_utc = ref_utc
        definition = "Rolling 15-day period prior to current time"
        label = "Last 15 Days (Rolling 15d)"

    elif clean_option == "custom":
        if not custom_start:
            raise ValueError("Custom date range requires a start date (YYYY-MM-DD)")
        if not custom_end:
            custom_end = custom_start

        try:
            start_date_obj = datetime.strptime(custom_start.strip(), "%Y-%m-%d").date()
            end_date_obj = datetime.strptime(custom_end.strip(), "%Y-%m-%d").date()
        except Exception as exc:
            raise ValueError(f"Invalid custom date format (must be YYYY-MM-DD): {exc}")

        if start_date_obj > end_date_obj:
            raise ValueError(f"Start date ({custom_start}) cannot be after end date ({custom_end})")

        start_ist = datetime(
            start_date_obj.year, start_date_obj.month, start_date_obj.day, 0, 0, 0, 0, tzinfo=IST_TZ
        )
        end_ist = datetime(
            end_date_obj.year, end_date_obj.month, end_date_obj.day, 23, 59, 59, 999999, tzinfo=IST_TZ
        )
        since_utc = start_ist.astimezone(timezone.utc)
        until_utc = end_ist.astimezone(timezone.utc)
        definition = f"Calendar-day range in IST from {custom_start} 00:00:00 to {custom_end} 23:59:59 IST"
        label = f"Custom: {custom_start} to {custom_end} (IST)"

    else:
        raise ValueError(
            f"Unsupported date range option '{option}'. Supported options: today, last_1_day, last_7_days, last_15_days, custom"
        )

    duration_hours = (until_utc - since_utc).total_seconds() / 3600.0
    meta = {
        "option": clean_option,
        "label": label,
        "definition": definition,
        "is_calendar_day": clean_option in ("today", "custom"),
        "duration_hours": round(duration_hours, 2),
        "timezone": "Asia/Kolkata (IST, UTC+05:30)",
        "since_utc": since_utc.isoformat(),
        "until_utc": until_utc.isoformat(),
        "since_ist": since_utc.astimezone(IST_TZ).strftime("%Y-%m-%d %I:%M:%S %p IST"),
        "until_ist": until_utc.astimezone(IST_TZ).strftime("%Y-%m-%d %I:%M:%S %p IST"),
    }
    return since_utc, until_utc, meta


def select_adapter_strategy(
    domain: str,
    custom_selectors: Optional[Dict[str, str]] = None,
) -> Tuple[Optional[SiteAdapter], str, str]:
    """
    Selects the most suitable adapter strategy:
    1. Prefer registered website-specific or platform adapter from registry.
    2. If custom selectors provided, build a dynamic DeclarativeAdapter.
    3. Fallback to generic multi-source discovery.

    Returns:
      (adapter_instance_or_none, strategy_code, adapter_name)
    """
    clean_dom = bare_domain(domain)

    # 1. Check registry
    adapter = get_adapter_for_domain(clean_dom)
    if adapter:
        name = getattr(adapter, "name", type(adapter).__name__)
        return adapter, "registered_adapter", name

    # 2. Check custom selectors (declarative)
    if custom_selectors and isinstance(custom_selectors, dict):
        tpl = custom_selectors.get("listing_url_template")
        link_sel = custom_selectors.get("article_link_selector")
        if tpl and link_sel:
            spec = {
                "listing_url_template": tpl,
                "article_link_selector": link_sel,
                "title_selector": custom_selectors.get("title_selector"),
                "content_selector": custom_selectors.get("content_selector"),
                "date_selector": custom_selectors.get("date_selector"),
                "date_attr": custom_selectors.get("date_attr", "datetime"),
                "max_pages": 3,
            }
            try:
                dec_adapter = DeclarativeAdapter(spec)
                return dec_adapter, "custom_declarative", "declarative:custom_user_spec"
            except Exception as exc:
                logger.warning("Failed to initialize custom declarative adapter: %s", exc)

    # 3. Generic fallback
    return None, "generic_discovery", "generic:feeds+sitemaps+html"


def _is_url_in_date_range(
    url: str,
    since_utc: datetime,
    until_utc: datetime,
    page_pub_date: Optional[datetime] = None,
) -> Tuple[bool, Optional[datetime], str]:
    """
    Validates if an article is within the date boundaries [since_utc, until_utc].
    Returns (is_in_range, effective_date, date_status).
    """
    if page_pub_date is not None:
        if page_pub_date.tzinfo is None:
            page_pub_date = page_pub_date.replace(tzinfo=timezone.utc)
        in_range = since_utc <= page_pub_date <= until_utc
        return in_range, page_pub_date, "VERIFIED_DATE"

    # Fallback to date embedded in URL path (e.g. /2026/10/12/...)
    url_date = Crawler.extract_date_from_url(url) if hasattr(Crawler, "extract_date_from_url") else None
    if url_date is not None:
        if url_date.tzinfo is None:
            url_date = url_date.replace(tzinfo=timezone.utc)
        in_range = since_utc <= url_date <= until_utc
        return in_range, url_date, "URL_EMBEDDED_DATE"

    # Cannot verify date reliably
    return True, None, "UNVERIFIED_DATE"


def collect_multi_articles_from_website(
    domain_or_url: str = "",
    url_or_domain: str = "",
    date_range_option: str = "today",
    custom_start: Optional[str] = None,
    custom_end: Optional[str] = None,
    max_articles: int = 30,
    custom_selectors: Optional[Dict[str, str]] = None,
    db: Optional[Session] = None,
    persist: bool = True,
    custom_html: Optional[str] = None,  # for testing/fixtures
    reference_time: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Main Multi-Article Collection Pipeline:
    1. Validates and normalizes target website domain.
    2. Resolves start/end boundaries according to user selection in IST/UTC.
    3. Selects adapter or generic cascade.
    4. Discovers candidate article URLs across feeds, sitemaps, and HTML links.
    5. Extracts complete article content and metadata without truncation.
    6. Filters articles by publication date (identifies unverified dates separately).
    7. Persists articles to database with deduplication, update protection, and statistics.
    8. Handles unsupported sites gracefully with diagnostic classification.
    """
    collection_start_time = reference_time or datetime.now(timezone.utc)
    raw_target = (domain_or_url or url_or_domain or "").strip()
    if not raw_target:
        raise ValueError("Website domain is required")

    domain = normalize_domain_input(raw_target)
    base_url = f"https://{domain}"

    # 1. Date range resolution
    since_utc, until_utc, date_meta = resolve_date_range(
        option=date_range_option,
        custom_start=custom_start,
        custom_end=custom_end,
        reference_time=collection_start_time,
    )

    # 2. Check if already configured in Trusted Sources
    is_configured, source_id, source_label, source_group = check_trusted_source(domain)

    # 3. Adapter selection
    adapter, strategy, adapter_name = select_adapter_strategy(domain, custom_selectors)

    # Diagnostics tracking
    diagnostic_info: Dict[str, Any] = {
        "domain": domain,
        "is_configured": is_configured,
        "strategy": strategy,
        "adapter_name": adapter_name,
        "unsupported": False,
        "unsupported_reason": None,
        "remedy_suggestion": None,
    }

    discovered_urls: List[str] = []
    seen_urls: Set[str] = set()
    feed_entry_dates: Dict[str, datetime] = {}
    adapter_collected_records: List[ArticleRecord] = []

    # 4. Collection Execution
    # Phase A: Try Adapter if available
    if adapter is not None and custom_html is None:
        try:
            logger.info("Executing adapter '%s' for domain '%s'", adapter_name, domain)
            for rec in adapter.collect(
                seed_url=base_url,
                keywords=[],
                since=since_utc,
                until=until_utc,
                full_dump=True,
                cursor=None,
            ):
                if rec and rec.url and rec.url not in seen_urls:
                    adapter_collected_records.append(rec)
                    discovered_urls.append(rec.url)
                    seen_urls.add(rec.url)
                    if len(adapter_collected_records) >= max_articles:
                        break
        except Exception as exc:
            logger.warning("Adapter '%s' execution failed on '%s': %s; falling back to generic cascade", adapter_name, domain, exc)

    # Phase B: Generic Multi-Article Discovery Cascade (if adapter returned 0 or no adapter)
    if not adapter_collected_records:
        if custom_html is not None:
            # Test / mock mode fixture
            soup = BeautifulSoup(custom_html, "html.parser")
            for a in soup.find_all("a", href=True):
                href = a["href"].strip()
                if href and not href.startswith(("#", "javascript:", "mailto:")):
                    full_u = urljoin(base_url, href)
                    if full_u not in seen_urls:
                        discovered_urls.append(full_u)
                        seen_urls.add(full_u)
        else:
            # Step 1: Feeds
            try:
                feed_urls = discover_from_feeds(
                    base_url,
                    max_urls=max_articles * 2,
                    cutoff_date=since_utc,
                    allowed_domain=domain,
                    entry_dates=feed_entry_dates,
                )
                for u in feed_urls:
                    if u not in seen_urls and is_same_domain(u, domain) and not is_non_news_url(u):
                        discovered_urls.append(u)
                        seen_urls.add(u)
            except Exception as f_err:
                logger.debug("Generic feed discovery error on %s: %s", domain, f_err)

            # Step 2: Sitemaps
            try:
                sitemap_urls = discover_from_sitemap(
                    base_url,
                    max_urls=max_articles * 2,
                    cutoff_date=since_utc,
                    allowed_domain=domain,
                )
                for u in sitemap_urls:
                    if u not in seen_urls and is_same_domain(u, domain) and not is_non_news_url(u):
                        discovered_urls.append(u)
                        seen_urls.add(u)
            except Exception as sm_err:
                logger.debug("Generic sitemap discovery error on %s: %s", domain, sm_err)

            # Step 3: Homepage and Category / News section links
            try:
                html_text, final_home_url, resp_hdr = safe_fetch_page(base_url)
                if (
                    "Just a moment..." in html_text
                    or "cf-browser-verification" in html_text
                    or "enable JavaScript and Cookies" in html_text
                    or ("Cloudflare" in html_text and "challenge" in html_text.lower())
                    or "Attention Required! | Cloudflare" in html_text
                    or "ShieldSquare" in html_text
                    or "PerimeterX" in html_text
                ):
                    diagnostic_info["unsupported"] = True
                    diagnostic_info["code"] = "BOT_PROTECTION_BLOCKED"
                    diagnostic_info["reason"] = "Anti-bot verification challenge detected"
                    diagnostic_info["details"] = "Cloudflare / WAF JavaScript challenge prevents direct automated HTTP extraction."
                    diagnostic_info["recommendation"] = "Configure an authorized RSS/Atom feed or declarative proxy for this domain."
                else:
                    soup = BeautifulSoup(html_text, "html.parser")
                    for a in soup.find_all("a", href=True):
                        raw_h = a["href"].strip()
                        if not raw_h or raw_h.startswith(("#", "javascript:", "mailto:", "tel:")):
                            continue
                        full_link = urljoin(final_home_url, raw_h)
                        if full_link not in seen_urls and is_same_domain(full_link, domain) and not is_non_news_url(full_link):
                            path_c = urlparse(full_link).path.strip("/")
                            if classify_page_type(full_link) == "article" or _looks_like_article_path(path_c):
                                discovered_urls.append(full_link)
                                seen_urls.add(full_link)
            except Exception as home_err:
                err_str = str(home_err)
                logger.warning("Homepage fetch error on '%s': %s", domain, home_err)
                if any(code in err_str for code in ("403", "401", "Access is blocked", "anti-bot")):
                    diagnostic_info["unsupported"] = True
                    diagnostic_info["code"] = "BOT_PROTECTION_BLOCKED"
                    diagnostic_info["reason"] = "Anti-bot verification or WAF restriction (HTTP 403/401)"
                    diagnostic_info["details"] = f"Cloudflare / server returned access denied error: {err_str}"
                    diagnostic_info["recommendation"] = "Configure custom feed URL or declarative selector adapter"
                elif "50" in err_str or "timed out" in err_str:
                    diagnostic_info["unsupported_reason"] = f"Temporary server or network connectivity issue: {err_str}"

    total_discovered_count = len(discovered_urls)

    # 5. Extract and Filter Articles
    extracted_articles: List[Dict[str, Any]] = []
    articles_eligible_count = 0
    date_filtered_out_count = 0
    extraction_failed_count = 0

    crawler = Crawler()
    try:
        # A. Process Adapter Records if available
        if adapter_collected_records:
            for rec in adapter_collected_records:
                in_range, eff_date, date_status = _is_url_in_date_range(rec.url, since_utc, until_utc, rec.published_date)
                if not in_range:
                    date_filtered_out_count += 1
                    continue

                articles_eligible_count += 1
                full_text = (rec.full_content or "").strip()
                desc = (rec.description or "").strip()
                if not full_text and not desc:
                    extraction_failed_count += 1
                    continue

                preview = generate_article_preview(full_text or desc)
                content_hash = Crawler.calculate_content_hash(full_text or desc or rec.title or rec.url)

                extracted_articles.append({
                    "url": rec.url,
                    "canonical_url": rec.url,
                    "title": rec.title or "Untitled",
                    "website_name": source_label or domain,
                    "domain": domain,
                    "author": rec.author if rec.author and rec.author != "Unknown" else None,
                    "published_date": eff_date.isoformat() if eff_date else None,
                    "published_date_ist": eff_date.astimezone(IST_TZ).strftime("%Y-%m-%d %I:%M:%S %p IST") if eff_date else None,
                    "is_date_verified": date_status == "VERIFIED_DATE",
                    "date_status": date_status,
                    "description": desc or None,
                    "content": full_text or desc,
                    "preview": preview,
                    "word_count": len(full_text.split()) if full_text else 0,
                    "char_count": len(full_text),
                    "language": rec.language or "en",
                    "image_url": rec.image_url,
                    "content_hash": content_hash,
                    "extraction_status": "SUCCESS" if len(full_text) >= 30 else "PARTIAL_SUCCESS (description only)",
                    "extraction_method": f"adapter:{adapter_name}",
                })

        # B. Process Discovered URLs from Generic Cascade
        else:
            candidates_to_process = discovered_urls[:max_articles]
            for target_url in candidates_to_process:
                try:
                    # 1. Fetch
                    if custom_html is not None:
                        html_doc = custom_html
                        final_page_url = target_url
                        page_headers: Dict[str, str] = {}
                    else:
                        html_doc, final_page_url, page_headers = safe_fetch_page(target_url)

                    # 2. Extract metadata
                    soup = BeautifulSoup(html_doc, "html.parser")
                    analysis = crawler.analyze_page(html_content=html_doc, url=final_page_url, keyword="")

                    # Declarative selector override if user provided
                    if custom_selectors:
                        if custom_selectors.get("title_selector"):
                            tn = soup.select_one(custom_selectors["title_selector"])
                            if tn and tn.get_text(strip=True):
                                analysis["title"] = tn.get_text(strip=True)
                        if custom_selectors.get("content_selector"):
                            cn = soup.select(custom_selectors["content_selector"])
                            if cn:
                                analysis["full_content"] = "\n\n".join(c.get_text(strip=True) for c in cn if c.get_text(strip=True))

                    full_text = (analysis.get("full_content") or "").strip()
                    desc = (analysis.get("description") or "").strip()
                    title = analysis.get("title") or soup.title.string if soup.title else "Untitled"
                    author = analysis.get("author") or "Unknown"

                    # Publication date
                    pub_d = feed_entry_dates.get(target_url) or analysis.get("raw_pub_date") or analysis.get("published_date") or Crawler.detect_date(soup, final_page_url)
                    if custom_selectors and custom_selectors.get("date_selector"):
                        dn = soup.select_one(custom_selectors["date_selector"])
                        if dn:
                            attr_k = custom_selectors.get("date_attr", "datetime")
                            d_val = dn.get(attr_k) if attr_k else dn.get_text(strip=True)
                            parsed_iso = Crawler._parse_iso_date(str(d_val)) if d_val else None
                            if parsed_iso:
                                pub_d = parsed_iso

                    # Check date range
                    in_range, eff_date, date_status = _is_url_in_date_range(target_url, since_utc, until_utc, pub_d)
                    if not in_range:
                        date_filtered_out_count += 1
                        continue

                    articles_eligible_count += 1

                    if not full_text and not desc:
                        extraction_failed_count += 1
                        continue

                    canon_u = extract_canonical_url(soup, final_page_url)
                    site_name = extract_website_name(soup, source_label, domain)
                    preview = generate_article_preview(full_text or desc)
                    content_hash = Crawler.calculate_content_hash(full_text or desc or title or final_page_url)

                    extracted_articles.append({
                        "url": final_page_url,
                        "canonical_url": canon_u,
                        "title": title.strip(),
                        "website_name": site_name,
                        "domain": domain,
                        "author": author if author and author != "Unknown" else None,
                        "published_date": eff_date.isoformat() if eff_date else None,
                        "published_date_ist": eff_date.astimezone(IST_TZ).strftime("%Y-%m-%d %I:%M:%S %p IST") if eff_date else None,
                        "is_date_verified": date_status == "VERIFIED_DATE",
                        "date_status": date_status,
                        "description": desc or None,
                        "content": full_text or desc,
                        "preview": preview,
                        "word_count": len(full_text.split()) if full_text else 0,
                        "char_count": len(full_text),
                        "language": analysis.get("language") or "en",
                        "image_url": analysis.get("image_url"),
                        "content_hash": content_hash,
                        "extraction_status": "SUCCESS" if len(full_text) >= 30 else "PARTIAL_SUCCESS (description only)",
                        "extraction_method": "generic:trafilatura+bs4",
                    })

                except Exception as art_err:
                    logger.warning("Article extraction failed for %s: %s", target_url, art_err)
                    extraction_failed_count += 1

    finally:
        crawler.close()

    # 6. Database Ingestion & Persistence
    articles_inserted = 0
    articles_updated = 0
    duplicates_skipped = 0
    persistence_failed = 0
    query_id = None

    if persist and db is not None and extracted_articles:
        try:
            # Create parent SearchQuery row
            search_query = SearchQuery(
                keyword=f"[Multi-Article] {domain} ({date_meta['label']})",
                match_type="phrase",
                source_type="multi_article",
                direct_urls=base_url,
                engine="fast",
                date_range_start=since_utc,
                date_range_end=until_utc,
                status="completed",
                total_urls_found=total_discovered_count,
                total_urls_crawled=len(extracted_articles),
                total_urls_matched=len(extracted_articles),
                created_at=collection_start_time,
                updated_at=datetime.now(timezone.utc),
            )
            db.add(search_query)
            db.flush()
            query_id = search_query.id

            for item in extracted_articles:
                try:
                    target_u = item["url"]
                    chash = item["content_hash"]
                    shash = compute_simhash(item["content"] or "")

                    # Check exact URL
                    existing_by_url = db.scalars(
                        select(CrawledURL).where(CrawledURL.url == target_u).order_by(CrawledURL.id.desc())
                    ).first()

                    if existing_by_url:
                        # If existing record has empty or very brief content while new has full text -> safe update
                        if (not existing_by_url.full_content or len(existing_by_url.full_content) < 50) and len(item["content"]) >= 50:
                            existing_by_url.full_content = item["content"]
                            existing_by_url.snippet = (item["description"] or item["preview"] or "")[:500]
                            existing_by_url.title = item["title"][:200]
                            existing_by_url.description = item["description"]
                            existing_by_url.author = (item["author"] or "Unknown")[:100]
                            existing_by_url.content_hash = chash
                            existing_by_url.simhash = shash
                            articles_updated += 1
                            item["persistence_status"] = "UPDATED"
                        else:
                            duplicates_skipped += 1
                            item["persistence_status"] = "DUPLICATE_SKIPPED"
                        continue

                    # Check content hash
                    if chash:
                        existing_by_hash = db.scalars(
                            select(CrawledURL).where(CrawledURL.content_hash == chash).order_by(CrawledURL.id.desc())
                        ).first()
                        if existing_by_hash:
                            duplicates_skipped += 1
                            item["persistence_status"] = "DUPLICATE_SKIPPED"
                            continue

                    # Insert new record
                    new_rec = CrawledURL(
                        search_id=search_query.id,
                        url=target_u,
                        domain=domain,
                        title=item["title"][:200],
                        snippet=(item["description"] or item["preview"] or "")[:500],
                        description=item["description"],
                        full_content=item["content"],
                        author=(item["author"] or "Unknown")[:100],
                        image_url=item["image_url"],
                        language=item["language"],
                        published_date=datetime.fromisoformat(item["published_date"]) if item["published_date"] else None,
                        discovered_at=collection_start_time,
                        content_hash=chash,
                        simhash=shash,
                        status="matched",
                        result_source="NEWLY_SCRAPED",
                        is_duplicate=False,
                    )
                    db.add(new_rec)
                    articles_inserted += 1
                    item["persistence_status"] = "INSERTED"

                except Exception as item_db_err:
                    logger.warning("Failed to persist article %s: %s", item.get("url"), item_db_err)
                    persistence_failed += 1
                    item["persistence_status"] = "PERSISTENCE_FAILED"

            db.commit()

            # Optional incremental Postgres sync if configured
            try:
                from backend.postgres_integration import export_search_to_postgres
                export_search_to_postgres(search_query.id, db)
            except Exception as pg_err:
                logger.debug("PostgreSQL export skipped or failed: %s", pg_err)

        except Exception as db_err:
            db.rollback()
            logger.error("Failed to commit multi-article collection to DB: %s", db_err)
            persistence_failed += len(extracted_articles)
            for item in extracted_articles:
                item["persistence_status"] = "PERSISTENCE_FAILED"

    collection_end_time = datetime.now(timezone.utc)
    duration_sec = round((collection_end_time - collection_start_time).total_seconds(), 2)

    # 7. Final Status Determination
    if diagnostic_info["unsupported"]:
        overall_status = "UNSUPPORTED"
    elif total_discovered_count == 0:
        overall_status = "DISCOVERY_FAILURE"
        diagnostic_info["unsupported_reason"] = "No articles, feeds, or sitemaps could be discovered from this domain"
        diagnostic_info["remedy_suggestion"] = "Verify domain spelling or provide custom listing URL and CSS selectors"
    elif len(extracted_articles) == 0:
        if date_filtered_out_count > 0:
            overall_status = "ZERO_MATCHES_IN_DATE_RANGE"
        else:
            overall_status = "EXTRACTION_FAILURE"
    elif persistence_failed > 0 and (articles_inserted + articles_updated) == 0:
        overall_status = "PERSISTENCE_FAILURE"
    elif extraction_failed_count > 0 or date_filtered_out_count > 0:
        overall_status = "PARTIAL_SUCCESS"
    else:
        overall_status = "SUCCESS"

    return {
        "success": len(extracted_articles) > 0,
        "status": overall_status,
        "domain": domain,
        "is_configured_source": is_configured,
        "source_id": source_id,
        "date_range": date_meta,
        "stats": {
            "urls_discovered": total_discovered_count,
            "articles_eligible": articles_eligible_count,
            "articles_extracted": len(extracted_articles),
            "date_filtered_out": date_filtered_out_count,
            "extraction_failed": extraction_failed_count,
            "duplicates_skipped": duplicates_skipped,
            "articles_inserted": articles_inserted,
            "articles_updated": articles_updated,
            "persistence_failed": persistence_failed,
        },
        "statistics": {
            "urls_discovered": total_discovered_count,
            "articles_eligible": articles_eligible_count,
            "articles_extracted": len(extracted_articles),
            "date_filtered_out": date_filtered_out_count,
            "extraction_failed": extraction_failed_count,
            "duplicates_skipped": duplicates_skipped,
            "articles_inserted": articles_inserted,
            "articles_updated": articles_updated,
            "persistence_failed": persistence_failed,
        },
        "articles": extracted_articles,
        "diagnostic": diagnostic_info if diagnostic_info.get("unsupported") or diagnostic_info.get("code") else None,
        "diagnostics": diagnostic_info,
        "collection_metadata": {
            "query_id": query_id,
            "started_at": collection_start_time.isoformat(),
            "completed_at": collection_end_time.isoformat(),
            "duration_seconds": duration_sec,
            "adapter_used": adapter_name,
            "strategy": strategy,
        },
    }


def register_new_website_as_trusted_source(
    url_or_domain: str,
    label: Optional[str] = None,
    group: Optional[str] = "General News",
    custom_selectors: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    Registers a validated website into Trusted Sources config/urls.json.
    Optionally saves custom declarative selectors to config/site_adapters/.
    """
    domain = normalize_domain_input(url_or_domain)
    clean_url = f"https://{domain}"
    clean_label = label or domain

    # Check if already in urls.json
    sources = load_sources().get("urls", [])
    for s in sources:
        if bare_domain(s.get("url", "")) == domain:
            return {
                "success": True,
                "already_configured": True,
                "source": s,
                "message": f"Website '{domain}' is already configured as a Trusted Source.",
            }

    # Add to config/urls.json
    new_entry = {
        "url": clean_url,
        "label": clean_label,
        "group": group or "General News",
        "type": "news",
        "language": "en",
        "enabled": True,
    }
    created = add_source(new_entry)

    # If custom selectors provided, record declarative spec
    if custom_selectors and custom_selectors.get("listing_url_template") and custom_selectors.get("article_link_selector"):
        spec_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "config", "site_adapters", "site_adapters_batch_d_confirmed.json")
        try:
            with open(spec_path, "r", encoding="utf-8") as fh:
                specs_list = json.load(fh)
        except Exception:
            specs_list = []

        # Remove existing if present
        specs_list = [sp for sp in specs_list if bare_domain(sp.get("domain", "")) != domain]
        specs_list.append({
            "domain": domain,
            "adapter": "declarative",
            "spec": {
                "listing_url_template": custom_selectors["listing_url_template"],
                "article_link_selector": custom_selectors["article_link_selector"],
                "title_selector": custom_selectors.get("title_selector"),
                "content_selector": custom_selectors.get("content_selector"),
                "date_selector": custom_selectors.get("date_selector"),
                "date_attr": custom_selectors.get("date_attr", "datetime"),
            }
        })
        try:
            with open(spec_path, "w", encoding="utf-8") as fh:
                json.dump(specs_list, fh, indent=2)
            logger.info("Saved custom declarative spec for domain %s", domain)
        except Exception as exc:
            logger.warning("Could not persist custom declarative spec: %s", exc)

    return {
        "success": True,
        "already_configured": False,
        "source": created,
        "message": f"Website '{domain}' successfully added to Trusted Sources.",
    }
