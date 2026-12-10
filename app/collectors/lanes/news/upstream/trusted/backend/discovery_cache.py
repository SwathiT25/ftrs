"""
discovery_cache.py
Persistent, DB-backed Discovery Cache (Fix 2).

Stores discovery sources per domain — category pages, archive pages, HTML
sitemap pages, RSS feeds, generic listing/pagination pages, and known
article URLs — with metadata (type, status, last discovered/checked/
successful-crawl time) so a repeat crawl can:

    Load Discovery Cache
      -> Refresh known discovery pages
      -> Discover only NEW article URLs
      -> Update the cache
      -> Crawl only new articles

instead of rediscovering the entire website from scratch every run.

The cache automatically retires ("dead") pages that repeatedly fail
(404/410/Cloudflare challenge/etc.) so they are never reused again, and
survives application restarts because it lives in the database, not memory.
"""

import logging
from datetime import datetime, timezone
from typing import List, Optional, Set

from sqlalchemy.orm import Session
from sqlalchemy import select

from backend.models import DiscoveryCache

LOGGER = logging.getLogger(__name__)

# Page types that participate in the BFS discovery frontier (i.e. pages we
# fetch and expand for further links). "article" entries are terminal —
# they are crawled for content, never expanded for more links.
LISTING_TYPES = ("homepage", "category", "html_sitemap", "archive", "pagination", "rss_feed", "listing")

# A discovery source is retired ("dead") once it has failed this many
# consecutive checks. 404/410 retire it immediately (see
# url_classifier.PERMANENT_INVALID_REASONS).
MAX_CONSECUTIVE_FAILURES = 3

try:
    from backend.url_classifier import PERMANENT_INVALID_REASONS
except Exception:  # pragma: no cover - defensive fallback
    PERMANENT_INVALID_REASONS = frozenset({"404", "410"})


def get_active_listing_sources(db: Session, domain: str) -> List[DiscoveryCache]:
    """Active (non-dead) listing-type discovery sources cached for `domain`."""
    try:
        rows = db.execute(
            select(DiscoveryCache).where(
                DiscoveryCache.domain == domain,
                DiscoveryCache.status == "active",
                DiscoveryCache.page_type.in_(LISTING_TYPES),
            )
        ).scalars().all()
        return list(rows)
    except Exception as e:
        LOGGER.warning(f"[DiscoveryCache] Failed to load listing sources for {domain}: {e}")
        return []


def get_known_article_urls(db: Session, domain: str, only_successful: bool = True) -> Set[str]:
    """
    URLs already cached as page_type='article' for `domain`. Used to skip
    re-discovering (and re-queuing) articles that were already discovered
    and successfully crawled in a previous run.
    """
    try:
        q = select(DiscoveryCache.url).where(
            DiscoveryCache.domain == domain,
            DiscoveryCache.page_type == "article",
        )
        if only_successful:
            q = q.where(DiscoveryCache.last_success_at.isnot(None))
        return {row[0] for row in db.execute(q).all()}
    except Exception as e:
        LOGGER.warning(f"[DiscoveryCache] Failed to load known article URLs for {domain}: {e}")
        return set()


def get_pending_article_urls(db: Session, domain: str) -> List[str]:
    """
    URLs cached as page_type='article' for `domain` that were *discovered*
    (e.g. by a sitemap/feed check that finished after its time budget, in a
    background thread) but never actually crawled -- last_success_at is
    still NULL. Without this, the "cached for next crawl" background-
    discovery path was write-only: bulk_record_articles() recorded these
    URLs, but nothing ever read them back out as candidates, since
    get_active_listing_sources() only returns listing-type pages and
    get_known_article_urls() only serves as a "don't re-add" filter for
    already-successful ones. Confirmed live on dvb.no: a slow sitemap check
    found 858 real article URLs, cached them, and three separate crawls in
    a row still only discovered 0-3 articles each via unrelated paths.

    Ordered newest-discovered-first (by `last_discovered_at DESC`) and
    returned as a list, not an arbitrary-order set -- a domain with a large
    historical backlog (e.g. burmese.voanews.com, 18k+ items) otherwise gets
    an arbitrary sample every run once the caller caps this to a bounded
    seed count, burning the whole budget on mostly-stale URLs instead of the
    most recently discovered ones.
    """
    try:
        q = (
            select(DiscoveryCache.url)
            .where(
                DiscoveryCache.domain == domain,
                DiscoveryCache.page_type == "article",
                DiscoveryCache.last_success_at.is_(None),
                DiscoveryCache.status == "active",
            )
            .order_by(DiscoveryCache.last_discovered_at.desc())
        )
        return [row[0] for row in db.execute(q).all()]
    except Exception as e:
        LOGGER.warning(f"[DiscoveryCache] Failed to load pending article URLs for {domain}: {e}")
        return []


def _get_or_create(db: Session, domain: str, url: str, page_type: str) -> DiscoveryCache:
    row = db.execute(
        select(DiscoveryCache).where(DiscoveryCache.domain == domain, DiscoveryCache.url == url)
    ).scalar_one_or_none()
    if row is None:
        row = DiscoveryCache(domain=domain, url=url, page_type=page_type, status="active", fail_count=0)
        db.add(row)
    return row


def record_discovered(db: Session, domain: str, url: str, page_type: str) -> None:
    """Adds a newly-seen discovery source, or refreshes its type/timestamp."""
    try:
        row = _get_or_create(db, domain, url, page_type)
        row.page_type = page_type
        row.last_discovered_at = datetime.now(timezone.utc)
        db.commit()
    except Exception as e:
        LOGGER.warning(f"[DiscoveryCache] Failed to record discovery for {url}: {e}")
        db.rollback()


def record_success(db: Session, domain: str, url: str, page_type: Optional[str] = None) -> None:
    """
    Marks a discovery source as alive: resets fail_count, reactivates it if
    it had previously been marked dead, and stamps last_checked/last_success.
    """
    try:
        row = _get_or_create(db, domain, url, page_type or "listing")
        if page_type:
            row.page_type = page_type
        now = datetime.now(timezone.utc)
        row.last_checked_at = now
        row.last_success_at = now
        row.fail_count = 0
        row.status = "active"
        db.commit()
    except Exception as e:
        LOGGER.warning(f"[DiscoveryCache] Failed to record success for {url}: {e}")
        db.rollback()


def record_failure(db: Session, domain: str, url: str, reason: str, page_type: Optional[str] = None) -> None:
    """
    Records a failed discovery-page fetch (404/410/Cloudflare/CAPTCHA/login
    required/access denied/etc.). Permanent reasons (404/410) retire the
    source immediately; other reasons retire it after
    MAX_CONSECUTIVE_FAILURES. A dead source is never reused again.
    """
    try:
        row = _get_or_create(db, domain, url, page_type or "listing")
        row.last_checked_at = datetime.now(timezone.utc)
        row.fail_count = (row.fail_count or 0) + 1
        if reason in PERMANENT_INVALID_REASONS or row.fail_count >= MAX_CONSECUTIVE_FAILURES:
            row.status = "dead"
            LOGGER.info(f"[DiscoveryCache] Retiring dead discovery source ({reason}, fail_count={row.fail_count}): {url}")
        db.commit()
    except Exception as e:
        LOGGER.warning(f"[DiscoveryCache] Failed to record failure for {url}: {e}")
        db.rollback()


def bulk_record_articles(db: Session, domain: str, urls: List[str]) -> None:
    """Upserts a batch of newly-discovered article URLs into the cache."""
    if not urls:
        return
    try:
        now = datetime.now(timezone.utc)
        for url in urls:
            row = _get_or_create(db, domain, url, "article")
            row.last_discovered_at = now
        db.commit()
    except Exception as e:
        LOGGER.warning(f"[DiscoveryCache] Failed to bulk-record {len(urls)} articles for {domain}: {e}")
        db.rollback()


def reclassify_page_type(db: Session, domain: str, url: str, new_page_type: str) -> bool:
    """
    Corrects an existing DiscoveryCache row's page_type -- used when a URL
    was cached as 'article' (e.g. seeded from a homepage/listing link that
    slipped past the article heuristic at seed time) but a real fetch +
    analysis later proved it isn't one (a nav/category/index page instead).
    Without this correction, get_pending_article_urls() (which filters on
    page_type='article', last_success_at IS NULL) keeps re-surfacing the
    exact same wrong URL as a "new article to crawl" candidate on every
    future run forever -- a self-perpetuating loop confirmed live on
    bdnews24.com. Only updates a row that already exists; does not create
    one (there's nothing to correct if it was never mis-cached as an
    article to begin with). Returns True if a row was found and corrected.
    """
    try:
        row = db.execute(
            select(DiscoveryCache).where(DiscoveryCache.domain == domain, DiscoveryCache.url == url)
        ).scalar_one_or_none()
        if row is None or row.page_type == new_page_type:
            return False
        row.page_type = new_page_type
        db.commit()
        return True
    except Exception as e:
        LOGGER.warning(f"[DiscoveryCache] Failed to reclassify page type for {url}: {e}")
        db.rollback()
        return False


def record_host_result(db: Session, domain: str, host: str, success: bool) -> None:
    """
    Host-level reputation (Fix 3). Distinct from `record_success`/
    `record_failure`, which track individual *pages*: this tracks the HOST
    itself (e.g. "cartoon.chinadaily.com.cn") across every page fetch
    attempted on it during multi-level discovery, so a whole subdomain can
    be recognized as reliably healthy or reliably dead independent of which
    specific path was hit. Reuses the DiscoveryCache schema: the host string
    is stored as `url` with `page_type='host'`; `fail_count` is the
    consecutive-failure streak and `status` becomes "dead" once it crosses
    MAX_CONSECUTIVE_FAILURES, mirroring page-level retirement.
    """
    if not host:
        return
    try:
        row = _get_or_create(db, domain, host, "host")
        row.page_type = "host"
        now = datetime.now(timezone.utc)
        row.last_checked_at = now
        if success:
            row.last_success_at = now
            row.fail_count = 0
            row.status = "active"
        else:
            row.fail_count = (row.fail_count or 0) + 1
            if row.fail_count >= MAX_CONSECUTIVE_FAILURES:
                row.status = "dead"
        db.commit()
    except Exception as e:
        LOGGER.warning(f"[DiscoveryCache] Failed to record host result for {host}: {e}")
        db.rollback()


def get_healthy_hosts(db: Session, domain: str) -> Set[str]:
    """Hosts (subdomains) previously proven productive for `domain`."""
    try:
        rows = db.execute(
            select(DiscoveryCache.url).where(
                DiscoveryCache.domain == domain,
                DiscoveryCache.page_type == "host",
                DiscoveryCache.status == "active",
                DiscoveryCache.last_success_at.isnot(None),
            )
        ).all()
        return {row[0] for row in rows}
    except Exception as e:
        LOGGER.warning(f"[DiscoveryCache] Failed to load healthy hosts for {domain}: {e}")
        return set()


def get_dead_hosts(db: Session, domain: str) -> Set[str]:
    """Hosts (subdomains) retired for `domain` after repeated failures."""
    try:
        rows = db.execute(
            select(DiscoveryCache.url).where(
                DiscoveryCache.domain == domain,
                DiscoveryCache.page_type == "host",
                DiscoveryCache.status == "dead",
            )
        ).all()
        return {row[0] for row in rows}
    except Exception as e:
        LOGGER.warning(f"[DiscoveryCache] Failed to load dead hosts for {domain}: {e}")
        return set()


def get_hosts_due_for_revalidation(db: Session, domain: str, older_than_days: int = 14) -> Set[str]:
    """Dead hosts not re-checked in a while — worth one more try (Fix 3: 'occasionally revalidate retired hosts')."""
    from datetime import timedelta
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days)
        rows = db.execute(
            select(DiscoveryCache.url).where(
                DiscoveryCache.domain == domain,
                DiscoveryCache.page_type == "host",
                DiscoveryCache.status == "dead",
                DiscoveryCache.last_checked_at < cutoff,
            )
        ).all()
        return {row[0] for row in rows}
    except Exception as e:
        LOGGER.warning(f"[DiscoveryCache] Failed to load hosts due for revalidation for {domain}: {e}")
        return set()


def record_feed_yield(db: Session, domain: str, url: str, new_urls_found: int) -> None:
    """
    Adaptive feed selection (Fix 3/6). Records the outcome of checking one
    RSS/Atom feed. A feed that keeps producing zero NEW urls (empty
    responses or duplicates-only) is automatically deprioritized/retired so
    future crawls don't keep re-downloading it; a feed that produces new
    urls again is reactivated. Reuses the existing DiscoveryCache columns:
    `fail_count` doubles as "consecutive unproductive checks" for feeds,
    `status` becomes "dead" once that streak crosses MAX_CONSECUTIVE_FAILURES,
    and `last_success_at` is only stamped when the feed is actually
    productive (so it can be told apart from a feed that merely responds).
    """
    try:
        row = _get_or_create(db, domain, url, "rss_feed")
        row.page_type = "rss_feed"
        now = datetime.now(timezone.utc)
        row.last_checked_at = now
        if new_urls_found > 0:
            row.last_discovered_at = now
            row.last_success_at = now
            row.fail_count = 0
            row.status = "active"
        else:
            row.fail_count = (row.fail_count or 0) + 1
            if row.fail_count >= MAX_CONSECUTIVE_FAILURES:
                row.status = "dead"
        db.commit()
    except Exception as e:
        LOGGER.warning(f"[DiscoveryCache] Failed to record feed yield for {url}: {e}")
        db.rollback()


def get_productive_feed_urls(db: Session, domain: str) -> List[str]:
    """
    Feeds previously known to still be worth checking for `domain`: active
    (not retired) feeds, ordered so feeds that have actually produced new
    articles before are prioritized over ones that have never proven
    productive yet (Fix 3 — "prioritize feeds that historically produced
    new articles").
    """
    try:
        rows = db.execute(
            select(DiscoveryCache).where(
                DiscoveryCache.domain == domain,
                DiscoveryCache.page_type == "rss_feed",
                DiscoveryCache.status == "active",
            )
        ).scalars().all()
        rows.sort(key=lambda r: (r.last_success_at is None, r.last_success_at or r.last_discovered_at), reverse=True)
        return [r.url for r in rows]
    except Exception as e:
        LOGGER.warning(f"[DiscoveryCache] Failed to load productive feeds for {domain}: {e}")
        return []


def get_inactive_feed_urls_for_revalidation(db: Session, domain: str, older_than_days: int = 14) -> List[str]:
    """
    Feeds retired ("dead") for being unproductive, but not touched in a
    while — worth periodically re-checking in case the site started
    publishing to them again (Fix 3/6: "periodically revalidate inactive
    feeds" / "automatically reactivate feeds that become useful again").
    """
    from datetime import timedelta
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days)
        rows = db.execute(
            select(DiscoveryCache).where(
                DiscoveryCache.domain == domain,
                DiscoveryCache.page_type == "rss_feed",
                DiscoveryCache.status == "dead",
                DiscoveryCache.last_checked_at < cutoff,
            )
        ).scalars().all()
        return [r.url for r in rows]
    except Exception as e:
        LOGGER.warning(f"[DiscoveryCache] Failed to load feeds due for revalidation for {domain}: {e}")
        return []


def prune_dead_sources(db: Session, domain: str, older_than_days: int = 30) -> int:
    """
    Optional maintenance: permanently deletes 'dead' rows older than the
    given window so the table doesn't grow unbounded. Not called
    automatically from the discovery loop; safe to call periodically
    (e.g. from the scheduler) if desired.
    """
    from datetime import timedelta
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days)
        rows = db.execute(
            select(DiscoveryCache).where(
                DiscoveryCache.domain == domain,
                DiscoveryCache.status == "dead",
                DiscoveryCache.updated_at < cutoff,
            )
        ).scalars().all()
        count = len(rows)
        for row in rows:
            db.delete(row)
        db.commit()
        return count
    except Exception as e:
        LOGGER.warning(f"[DiscoveryCache] Failed to prune dead sources for {domain}: {e}")
        db.rollback()
        return 0