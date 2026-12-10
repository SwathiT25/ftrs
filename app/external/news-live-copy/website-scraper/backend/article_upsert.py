"""
backend/article_upsert.py

Canonical URL/content hashing, 24-hour discovery-refresh gating, relaxed publication
date fallback, and hash-based INSERT / UPDATE / SKIP persistence for CrawledURL.
"""
import hashlib
import json
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from backend.models import CrawledURL

_TRACKING_QUERY_PREFIXES = ("utm_", "fbclid", "gclid", "mc_cid", "mc_eid", "ref_src")


def canonicalize_url(url: str) -> str:
    """Normalizes URL for deterministic hashing (lowercase host, strip fragments & tracking params)."""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        p = urllib.parse.urlsplit(raw)
        scheme = (p.scheme or "https").lower()
        netloc = p.netloc.lower()
        path = p.path or "/"
        if len(path) > 1:
            path = path.rstrip("/")
        q_pairs = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
        filtered_q = [
            (k, v)
            for k, v in q_pairs
            if not any(k.lower().startswith(pref) for pref in _TRACKING_QUERY_PREFIXES)
        ]
        filtered_q.sort()
        query = urllib.parse.urlencode(filtered_q, doseq=True)
        return urllib.parse.urlunsplit((scheme, netloc, path, query, ""))
    except Exception:
        return raw.split("#", 1)[0].strip()


def compute_url_hash(url: str) -> str:
    """Returns SHA-256 hex digest of canonicalized URL."""
    canon = canonicalize_url(url)
    return hashlib.sha256(canon.encode("utf-8", errors="ignore")).hexdigest()


def compute_article_content_hash(title: Optional[str], body: Optional[str]) -> str:
    """Returns SHA-256 hex digest of normalized title + body."""
    norm_title = " ".join((title or "").lower().split())
    norm_body = " ".join((body or "").lower().split())
    payload = f"{norm_title}\n{norm_body}"
    return hashlib.sha256(payload.encode("utf-8", errors="ignore")).hexdigest()


def _aware_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def should_recheck_discovered_url(
    db: Session,
    url: str,
    feed_lastmod: Optional[datetime] = None,
    feed_headline: Optional[str] = None,
    rolling_hours: int = 24,
) -> Tuple[bool, str, Optional[CrawledURL]]:
    """
    Discovery-time gating against CrawledURL:
    - Re-checks URL if never seen before ('NEW').
    - Re-checks URL if feed <lastmod>/pubDate is newer than stored timestamps ('FEED_DATE_UPDATED')
      or if feed/listing headline differs from stored title ('HEADLINE_CHANGED').
    - Re-checks URL if first discovered or last updated within rolling 24h window ('WITHIN_24H_WINDOW').
    - Skips immediately if older than 24h with unchanged feed metadata ('SKIP_UNCHANGED_OLD').
    """
    uh = compute_url_hash(url)
    prior = db.scalars(
        select(CrawledURL)
        .where(
            or_(CrawledURL.url_hash == uh, CrawledURL.url == url),
            CrawledURL.status.in_(("matched", "skipped")),
        )
        .order_by(CrawledURL.id.desc())
        .limit(1)
    ).first()

    if prior is None:
        return True, "NEW", None

    now_utc = datetime.now(timezone.utc)
    ref_dt = _aware_utc(prior.updated_at or prior.discovered_at or prior.published_at or prior.published_date)
    lm_utc = _aware_utc(feed_lastmod)
    if lm_utc is not None and ref_dt is not None and lm_utc > ref_dt + timedelta(seconds=60):
        return True, "FEED_DATE_UPDATED", prior

    if feed_headline and prior.title:
        if " ".join(feed_headline.lower().split()) != " ".join(prior.title.lower().split()):
            return True, "HEADLINE_CHANGED", prior

    if ref_dt is not None and (now_utc - ref_dt) <= timedelta(hours=rolling_hours):
        return True, "WITHIN_24H_WINDOW", prior

    return False, "SKIP_UNCHANGED_OLD", prior


def _is_prior_content_unchanged(
    prior_row: CrawledURL,
    clean_title: str,
    ch: str,
) -> Tuple[bool, bool]:
    """
    Compares incoming content_hash `ch` against an existing CrawledURL row without falsely
    treating legacy MD5/NULL content hashes or identical headline shells as content updates.
    Returns (is_unchanged, needs_sha256_backfill).
    """
    if prior_row.content_hash == ch:
        return True, False
    if (prior_row.full_content or "").strip():
        prior_sha = compute_article_content_hash(prior_row.title, prior_row.full_content)
        if prior_sha == ch:
            return True, True
        return False, False
    if prior_row.content_hash is None or len(str(prior_row.content_hash)) != 64:
        norm_old_t = " ".join((prior_row.title or "").lower().split())
        norm_new_t = " ".join((clean_title or "").lower().split())
        if norm_old_t and norm_old_t == norm_new_t:
            return True, False
    return False, False


def upsert_crawled_article(
    db: Session,
    *,
    search_id: int,
    url: str,
    domain: str,
    title: Optional[str],
    full_content: Optional[str],
    snippet: str = "",
    description: str = "",
    author: str = "Unknown",
    language: Optional[str] = None,
    image_url: Optional[str] = None,
    image_links: Optional[str] = None,
    video_links: Optional[str] = None,
    published_date: Optional[datetime] = None,
    discovered_at: Optional[datetime] = None,
    status: str = "matched",
    matched_keywords: Optional[List[str]] = None,
    relevance_score: float = 100.0,
    simhash: Optional[str] = None,
    etag: Optional[str] = None,
    last_modified: Optional[str] = None,
    occurrences: int = 0,
    found_in_title: bool = False,
    found_in_description: bool = False,
    found_in_body: bool = False,
    found_in_url: bool = False,
    commit: bool = False,
    update_existing_across_runs: bool = False,
) -> Tuple[str, Optional[CrawledURL]]:
    """
    Hash-based article upsert for CrawledURL:
    - Computes url_hash (SHA-256 of canonical URL) and content_hash (SHA-256 of normalized title + body).
    - Relaxes missing publish dates by defaulting published_at -> discovered_at (current UTC).
    - Same search_id (or update_existing_across_runs=True):
        * Identical content_hash -> SKIP DB write ('skipped_unchanged').
        * Changed content_hash   -> UPDATE title, body, content_hash, updated_at, increment revision_count ('updated').
    - New to this search_id:
        * Check prior run row by url_hash:
          - If prior content_hash identical -> reuse/skip heavy write ('skipped_unchanged' or prior ref).
          - If prior content_hash changed   -> INSERT row with revision_count = prior.revision_count + 1 ('updated_new_row').
        * Completely new url_hash -> INSERT row with revision_count = 1 ('inserted').
    Note: Caller handles batched commit when commit=False (e.g., micro-batches of 5-10).
    """
    now_utc = datetime.now(timezone.utc)
    clean_title = (title or "Untitled").strip()[:200]
    clean_body = full_content or ""
    disc_dt = _aware_utc(discovered_at) or now_utc
    pub_dt = _aware_utc(published_date) or disc_dt

    uh = compute_url_hash(url)
    ch = compute_article_content_hash(clean_title, clean_body)
    kw_json = json.dumps(matched_keywords or [])

    # 1. Check same-search row first (or global latest row if update_existing_across_runs=True)
    if update_existing_across_runs:
        existing = db.scalars(
            select(CrawledURL)
            .where(or_(CrawledURL.url_hash == uh, CrawledURL.url == url))
            .order_by(CrawledURL.id.desc())
            .limit(1)
        ).first()
    else:
        existing = db.scalars(
            select(CrawledURL)
            .where(
                CrawledURL.search_id == search_id,
                or_(CrawledURL.url_hash == uh, CrawledURL.url == url),
            )
            .limit(1)
        ).first()

    if existing is not None:
        unchanged, needs_backfill = _is_prior_content_unchanged(existing, clean_title, ch)
        if unchanged:
            if needs_backfill:
                existing.url_hash = uh
                existing.content_hash = ch
                if commit:
                    db.commit()
            return "skipped_unchanged", existing
        existing.url_hash = uh
        existing.title = clean_title
        existing.snippet = (snippet or description or "")[:500]
        existing.description = description or existing.description or ""
        existing.full_content = clean_body
        existing.content_hash = ch
        if simhash is not None:
            existing.simhash = simhash
        if etag is not None:
            existing.etag = etag[:255]
        if last_modified is not None:
            existing.last_modified = str(last_modified)[:255]
        if published_date is not None:
            existing.published_date = pub_dt
        if existing.published_at is None:
            existing.published_at = pub_dt
        existing.updated_at = now_utc
        existing.revision_count = (existing.revision_count or 1) + 1
        existing.status = status
        existing.matched_keywords = kw_json
        existing.relevance_score = relevance_score
        existing.result_source = "UPDATED_CONTENT"
        if commit:
            db.commit()
        return "updated", existing

    # 2. Check cross-run prior row by url_hash
    prior = db.scalars(
        select(CrawledURL)
        .where(
            CrawledURL.search_id != search_id,
            or_(CrawledURL.url_hash == uh, CrawledURL.url == url),
            CrawledURL.status == "matched",
        )
        .order_by(CrawledURL.id.desc())
        .limit(1)
    ).first()

    if prior is not None:
        prior_unchanged, prior_backfill = _is_prior_content_unchanged(prior, clean_title, ch)
        if prior_unchanged:
            if prior_backfill:
                prior.url_hash = uh
                prior.content_hash = ch
                if commit:
                    db.commit()
            return "skipped_unchanged", prior

    rev_num = ((prior.revision_count or 1) + 1) if prior is not None else 1
    res_src = "UPDATED_CONTENT" if prior is not None else "NEWLY_SCRAPED"

    row = CrawledURL(
        search_id=search_id,
        url=url,
        url_hash=uh,
        domain=domain,
        title=clean_title,
        snippet=(snippet or description or "")[:500],
        occurrences=occurrences,
        found_in_title=found_in_title,
        found_in_description=found_in_description,
        found_in_body=found_in_body,
        found_in_url=found_in_url,
        language=language,
        status=status,
        relevance_score=relevance_score,
        is_duplicate=False,
        result_source=res_src,
        content_hash=ch,
        simhash=simhash,
        description=description or "",
        full_content=clean_body,
        author=(author or "Unknown")[:100],
        image_url=image_url,
        image_links=image_links,
        video_links=video_links,
        discovered_at=disc_dt,
        published_date=published_date or pub_dt,
        published_at=pub_dt,
        updated_at=now_utc,
        revision_count=rev_num,
        etag=etag[:255] if etag else None,
        last_modified=str(last_modified)[:255] if last_modified else None,
        matched_keywords=kw_json,
    )
    db.add(row)
    if commit:
        db.commit()
    return ("updated" if prior is not None else "inserted"), row
