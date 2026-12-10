# ## Changes (Trafilatura Integration — KeywordScout v2.0 Upgrade)
# - Added sitemap and feed source type discovery options to process_search_query.
# - Implemented in-memory SimHash fuzzy near-duplicate checks in the crawled items processor loop.
# - Added site-native search detection gate in process_search_query() direct branch.
#   SiteSearchDetector runs before link-expansion; returns None → existing logic unchanged.
#   Returns List[str] → candidate_urls populated from site search results, link-expansion skipped.
# ## Changes
# - Integrated url_classifier.filter_candidate_urls() after deduplication in
#   process_search_query(). Catches search pages from all candidate URL sources
#   (site search discovery, link-expansion, and site-restricted search_web).
# - Imported re, Tuple, Any, List, Dict, Set, and timezone from typing/datetime.
# - Renamed stop event to _queue_stop_event to avoid collision with scheduler.
# - Replaced datetime.utcnow() with datetime.now(timezone.utc).
# - Implemented database-atomic counter increments for crawled and matched counters using sqlalchemy.update.
# - Filtered candidate URLs with domains_filter inclusions and exclusions.
# - Filtered crawl results post-parse by languages_filter, date_range_start, and date_range_end.
# - Added unhandled worker crash safety net in queue_worker_loop to mark crashed queries as failed.

import time
import re
import threading
import json
import heapq
import itertools
import requests
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Set, Tuple, Any,Optional
from urllib.parse import urlparse, urljoin
import xml.etree.ElementTree as ET
from sqlalchemy.orm import Session
from sqlalchemy import update, select, func
from concurrent.futures import (
    ThreadPoolExecutor, ProcessPoolExecutor, as_completed, wait as futures_wait,
    FIRST_COMPLETED, TimeoutError as FuturesTimeoutError,
)

from backend.database import SessionLocal
from backend.models import SearchQuery, CrawledURL, KeywordProgress
from backend.search_engine import search_web
from backend.crawler import Crawler
from bs4 import BeautifulSoup
from backend.site_search_detector import SiteSearchDetector
from backend.url_classifier import (
    filter_candidate_urls, is_chinese_url, bare_domain, is_same_domain,
    is_same_domain_any, is_non_news_url, is_challenge_or_verification_page,
    classify_page_type, classify_invalid_discovery_reason, PAGE_TYPE_PRIORITY,
    _looks_like_article_body, strip_trailing_boilerplate,
)
from backend.sitemap_discovery import extract_date_from_url as _shared_extract_date_from_url
from backend import discovery_cache

# ── Configurable discovery limits ────────────────────────────────────────────
# All discovery caps are configurable via environment variables. Any of them
# left unset (or explicitly set to "", "0", "none", "unlimited") means NO
# CAP — the full sitemap/feed/search-result set is discovered.
import os as _os_config


def _env_int(name: str, default: Optional[int] = None) -> Optional[int]:
    raw = _os_config.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    val = raw.strip().lower()
    if val in ("none", "unlimited", "0"):
        return None
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: Optional[float] = None) -> Optional[float]:
    raw = _os_config.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    val = raw.strip().lower()
    if val in ("none", "unlimited", "0"):
        return None
    try:
        return float(raw)
    except ValueError:
        return default


def _sitemap_max_urls() -> Optional[int]:
    return _env_int("KS_SITEMAP_MAX_URLS", None)


def _feed_max_urls() -> Optional[int]:
    return _env_int("KS_FEED_MAX_URLS", None)


def _max_pending_cache_seed() -> int:
    # Bounds how many DiscoveryCache "pending article" rows (found by a
    # previous run's background sitemap/feed check but never crawled) get
    # seeded as candidates in one run. See the call site's comment --
    # unbounded seeding lets a domain with a huge accumulated backlog burn
    # its whole time budget on pre-filtering old candidates instead of
    # reaching genuinely new content.
    return _env_int("KS_MAX_PENDING_CACHE_SEED", 300) or 300


def _candidate_url_cap() -> Optional[int]:
    return _env_int("KS_MAX_CANDIDATE_URLS", None)


def _homepage_link_limit() -> Optional[int]:
    return _env_int("KS_HOMEPAGE_LINK_LIMIT", None)


def _search_engine_max_results() -> Optional[int]:
    # Was a hardcoded 50/100 at the two search_web() call sites below --
    # keyword-based crawls must have no cap (see plan.md). Still
    # env-overridable for anyone who wants to bound search-engine-fallback
    # discovery specifically.
    return _env_int("KS_SEARCH_ENGINE_MAX_RESULTS", None)


# ── Incremental PostgreSQL sync (scraped_news) ───────────────────────────────
# Runs export_search_to_postgres() in the background during a crawl instead
# of waiting for 100% completion, so news_media.scraped_news reflects live
# progress. Triggered every N newly-matched articles OR every T seconds,
# whichever comes first — both configurable, never blocks crawling.
def _sync_every_n_matches() -> int:
    return _env_int("KS_SYNC_EVERY_N_MATCHES", 25) or 25


def _sync_every_seconds() -> int:
    return _env_int("KS_SYNC_EVERY_SECONDS", 45) or 45


def _final_sync_max_wait_seconds() -> int:
    # Bound on how long the single-threaded queue worker will block inside a
    # blocking=True final sync (abort/crash/completion paths). Without this,
    # a large search_id whose abandoned crawl threads (can't be force-killed,
    # same documented limitation as the 300s adapter-dispatch budget) keep
    # feeding the sync a growing backlog could wedge the ENTIRE queue worker
    # for as long as those threads kept running -- observed live: 40+
    # minutes, once a full server hang. Past this bound, the sync keeps
    # running to completion on its own thread (still commits real progress,
    # just no longer blocks the next job in the queue).
    return _env_int("KS_FINAL_SYNC_MAX_WAIT_SECONDS", 120) or 120


_incremental_sync_lock = threading.Lock()
_incremental_sync_state: Dict[int, Dict[str, Any]] = {}


def _get_sync_state(search_id: int) -> Dict[str, Any]:
    with _incremental_sync_lock:
        state = _incremental_sync_state.get(search_id)
        if state is None:
            state = {
                "last_sync_time": time.time(),
                "matched_since_sync": 0,
                "syncing": False,
                "job_lock": threading.Lock(),
            }
            _incremental_sync_state[search_id] = state
        return state


def _clear_sync_state(search_id: int) -> None:
    with _incremental_sync_lock:
        _incremental_sync_state.pop(search_id, None)


def _run_sync_job(search_id: int, state: Dict[str, Any]) -> None:
    """
    Executes one incremental sync pass. Always runs in its own thread/DB
    session so it never blocks article extraction. Any failure (e.g.
    PostgreSQL temporarily unreachable) is logged and swallowed — the
    crawler keeps running and the next scheduled sync will retry, picking
    up from the last successfully synced id.
    """
    print(f"[Incremental Sync] Started sync pass for search {search_id}")
    sync_db = SessionLocal()
    try:
        query_row = sync_db.scalars(select(SearchQuery).where(SearchQuery.id == search_id)).first()
        if not query_row:
            print(f"[Incremental Sync] search {search_id} no longer exists — skipping sync pass.")
            return
        since_id = query_row.last_synced_crawled_url_id or 0

        # TEMP DIAGNOSTIC: report how many new matched rows are queued for
        # export before actually calling export_search_to_postgres(), so we
        # can confirm the incremental path is really picking up fresh rows
        # mid-crawl (and not only at final completion).
        pending_export_count = sync_db.execute(
            select(func.count(CrawledURL.id)).where(
                CrawledURL.search_id == search_id,
                CrawledURL.status == "matched",
                CrawledURL.id > since_id,
            )
        ).scalar() or 0
        print(f"[Incremental Sync] Exporting {pending_export_count} new record(s) for search {search_id} (since id={since_id})")

        try:
            from backend.postgres_integration import export_search_to_postgres
            upserted, failed, max_synced_id = export_search_to_postgres(search_id, sync_db, since_id=since_id)
        except Exception as sync_err:
            print(f"[Incremental Sync] PostgreSQL sync failed for search {search_id}, will retry next cycle: {sync_err}")
            return

        if upserted > 0 or max_synced_id != since_id:
            query_row.scraped_news = (query_row.scraped_news or 0) + upserted
            query_row.last_synced_crawled_url_id = max(since_id, max_synced_id)
            query_row.last_synced_at = datetime.now(timezone.utc)
            sync_db.commit()
            print(f"[Incremental Sync] search {search_id}: +{upserted} synced (failed={failed}), "
                  f"total scraped_news={query_row.scraped_news}, high-water mark id={query_row.last_synced_crawled_url_id}")
        print(f"[Incremental Sync] Completed sync pass for search {search_id}")
    except Exception as outer_err:
        print(f"[Incremental Sync] Unexpected error during sync for search {search_id}: {outer_err}")
    finally:
        sync_db.close()
        with state["job_lock"]:
            state["syncing"] = False
            state["last_sync_time"] = time.time()
            state["matched_since_sync"] = 0


def _maybe_trigger_incremental_sync(search_id: int, newly_matched: int = 0, force: bool = False, blocking: bool = False) -> None:
    """
    Called after each batch of results is committed during a crawl, AND on
    a wall-clock cadence by the periodic scheduler (see _start_periodic_sync
    below) so syncing isn't solely dependent on crawl-completion callbacks
    firing often enough. Fires a background sync when either threshold is
    crossed:
      - >= KS_SYNC_EVERY_N_MATCHES newly matched articles since the last sync, OR
      - >= KS_SYNC_EVERY_SECONDS elapsed since the last sync
    `force=True` (used on manual stop / final completion) always syncs,
    and `blocking=True` runs it inline instead of on a background thread
    (used for the final safety-reconciliation sync).
    """
    state = _get_sync_state(search_id)
    with state["job_lock"]:
        if newly_matched:
            state["matched_since_sync"] += newly_matched

        if state["syncing"] and not blocking:
            return  # a sync is already in flight; let it finish

        elapsed = time.time() - state["last_sync_time"]
        reason = None
        if force:
            reason = "forced"
        elif state["matched_since_sync"] >= _sync_every_n_matches():
            reason = f"{state['matched_since_sync']} match(es) since last sync"
        elif elapsed >= _sync_every_seconds():
            reason = f"{elapsed:.0f}s elapsed since last sync"

        if reason is None:
            return  # neither threshold crossed yet

        print(f"[Incremental Sync] Triggered for search {search_id} ({reason})")
        state["syncing"] = True

    if blocking:
        sync_thread = threading.Thread(target=_run_sync_job, args=(search_id, state), daemon=True)
        sync_thread.start()
        wait_bound = _final_sync_max_wait_seconds()
        sync_thread.join(timeout=wait_bound)
        if sync_thread.is_alive():
            print(f"[Incremental Sync] search {search_id}: final sync exceeded the "
                  f"{wait_bound}s bound (KS_FINAL_SYNC_MAX_WAIT_SECONDS); continuing "
                  f"in the background instead of blocking the queue worker further.")
    else:
        threading.Thread(target=_run_sync_job, args=(search_id, state), daemon=True).start()


def _start_periodic_sync(search_id: int) -> None:
    """
    Starts a background scheduler thread that checks, on a wall-clock
    cadence, whether an incremental sync is due — independent of how often
    (or rarely) individual crawl-URL completions happen to call
    _maybe_trigger_incremental_sync(). This is what makes incremental
    PostgreSQL sync genuinely "periodic" rather than purely event-driven:
    previously the elapsed-time threshold was only ever evaluated as a
    side-effect of a URL finishing, so a crawl with sparse/slow completions
    could go the entire run without a single mid-crawl sync. Stopped via
    _stop_periodic_sync() in process_search_query's outer `finally` block.
    """
    state = _get_sync_state(search_id)
    stop_event = threading.Event()
    state["stop_event"] = stop_event
    poll_interval = max(1, min(10, _sync_every_seconds() // 4 or 1))

    def _loop():
        print(f"[Incremental Sync] Started periodic scheduler for search {search_id} "
              f"(every {_sync_every_n_matches()} matches or {_sync_every_seconds()}s, polling every {poll_interval}s)")
        while not stop_event.is_set():
            if stop_event.wait(poll_interval):
                break
            try:
                _maybe_trigger_incremental_sync(search_id)
            except Exception as e:
                print(f"[Incremental Sync] Periodic scheduler tick failed for search {search_id}: {e}")
        print(f"[Incremental Sync] Periodic scheduler stopped for search {search_id}")

    threading.Thread(target=_loop, name=f"IncrementalSyncScheduler-{search_id}", daemon=True).start()


def _stop_periodic_sync(search_id: int) -> None:
    with _incremental_sync_lock:
        state = _incremental_sync_state.get(search_id)
    if state and state.get("stop_event"):
        state["stop_event"].set()




def _discovery_max_depth() -> int:
    # How many link "hops" from the seed URL the multi-level crawl follows
    # (homepage -> category -> archive/pagination -> article, etc.).
    return _env_int("KS_DISCOVERY_MAX_DEPTH", 6) or 6


def _max_sitemap_discovery_seconds() -> float:
    # Fix 4: hard ceiling on how long a single domain's sitemap discovery
    # may block the crawl before homepage/category discovery takes over.
    # Was 20s, tuned when every fetch here was plain `requests`; curl_cffi's
    # real-Chrome TLS handshake (now used as a 403/429 fallback throughout
    # sitemap_discovery.py) is inherently slower per request, and a large
    # WordPress/Yoast numbered sitemap index can need several sequential
    # sub-sitemap fetches even with the newest-first ordering fix -- live-
    # caught on irrawaddy.com repeatedly missing the old 20s window by a few
    # seconds and falling back to a background-only discovery that the
    # in-progress crawl never benefits from.
    raw = _env_int("KS_MAX_SITEMAP_DISCOVERY_SECONDS", 35)
    return float(raw) if raw else 35.0


def _max_feed_discovery_seconds() -> float:
    raw = _env_int("KS_MAX_FEED_DISCOVERY_SECONDS", 15)
    return float(raw) if raw else 15.0


def _crawl_task_watchdog_seconds() -> float:
    # How long a single crawl_url_task may spend in *actual* fetch+analyze
    # execution before the per-keyword watchdog gives up waiting on it.
    # 45s was tuned for a plain HTTP fetch, but a URL that gets a 403 on the
    # fast path and falls through to the Selenium fallback inside
    # Crawler.fetch_page() legitimately needs driver startup + a 30s page
    # load timeout + explicit waits — routinely 60-90s — so 45s was killing
    # (and permanently marking "failed") pages that would have succeeded
    # seconds later. Raised to a realistic worst case; still configurable.
    raw = _env_int("KS_CRAWL_TASK_WATCHDOG_SECONDS", 90)
    return float(raw) if raw else 90.0


def _adapter_site_timeout_seconds(override_seconds: Optional[float] = None) -> float:
    """Per-domain wall-clock execution budget in seconds.
    Defaults to 600.0 seconds (10 minutes) for all future scheduled, manual, and retry runs.
    Can be overridden via schedule config, function argument, or KS_ADAPTER_SITE_TIMEOUT_SECONDS env var.
    """
    if override_seconds is not None and override_seconds > 0:
        return float(override_seconds)
    raw = _env_int("KS_ADAPTER_SITE_TIMEOUT_SECONDS", 600)
    return float(raw) if raw else 600.0


def is_recoverable_failure(status: str, error_msg: Optional[str]) -> bool:
    """Determine if a website failure is transient and eligible for bounded recovery retry.
    Strictly never retries permanent codes (CF_BLOCK, HTTP_403, HTTP_404, ROBOTS_DISALLOWED,
    GEO_BLOCKED_NO_VPN, DNS_NXDOMAIN, SSL_ERROR).
    """
    if status != "FAILED" or not error_msg:
        return False
    from backend.failure_classifier import classify_failure_code, is_code_retryable
    code = classify_failure_code(error_msg)
    return is_code_retryable(code, error_msg)


def _max_site_retries() -> int:
    """Bounded per-site transient failure retry passes within one run (up to 3 configurable retries)."""
    from backend.services.execution_config import get_max_site_retries
    return get_max_site_retries()


KS_CONCURRENT_SITE_WORKERS: int = 3


def _concurrent_site_workers() -> int:
    """Fixed controlled website worker pool: defaults to 3 concurrent website crawls."""
    return _env_int("KS_CONCURRENT_SITE_WORKERS", KS_CONCURRENT_SITE_WORKERS) or KS_CONCURRENT_SITE_WORKERS


_scraper_flock_fd: Optional[int] = None
_scraper_flock_mutex = threading.Lock()


def _scraper_lock_file_path() -> str:
    return _os_config.environ.get("KS_PROCESS_LOCK_PATH", "/tmp/trusted_sources_scraper_execution.lock")


def is_scraper_process_locked() -> bool:
    """Checks non-blockingly whether any process currently holds the single-scraper OS lock."""
    import fcntl
    path = _scraper_lock_file_path()
    with _scraper_flock_mutex:
        if _scraper_flock_fd is not None:
            return True
    try:
        fd = _os_config.open(path, _os_config.O_CREAT | _os_config.O_RDWR, 0o664)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        except BlockingIOError:
            return True
        finally:
            _os_config.close(fd)
    except Exception:
        return False


def acquire_scraper_process_lock() -> bool:
    """Acquires an exclusive OS-level lock ensuring only one scraper runs at a time."""
    global _scraper_flock_fd
    import fcntl
    path = _scraper_lock_file_path()
    with _scraper_flock_mutex:
        if _scraper_flock_fd is not None:
            return True
        try:
            fd = _os_config.open(path, _os_config.O_CREAT | _os_config.O_RDWR, 0o664)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                _os_config.ftruncate(fd, 0)
                _os_config.write(fd, f"{_os_config.getpid()}\n".encode("ascii"))
                _scraper_flock_fd = fd
                return True
            except BlockingIOError:
                _os_config.close(fd)
                return False
        except Exception as e:
            print(f"[ProcessLock] Warning: could not acquire flock {path}: {e}")
            return True


def release_scraper_process_lock() -> None:
    """Releases the exclusive scraper OS lock if held by this process."""
    global _scraper_flock_fd
    import fcntl
    with _scraper_flock_mutex:
        if _scraper_flock_fd is not None:
            try:
                fcntl.flock(_scraper_flock_fd, fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                _os_config.close(_scraper_flock_fd)
            except Exception:
                pass
            _scraper_flock_fd = None


_active_crawling_domains: Set[str] = set()
_active_crawling_domains_lock = threading.Lock()

_active_search_ids: Set[int] = set()
_active_search_ids_lock = threading.Lock()


def is_domain_actively_crawling(domain: str) -> bool:
    """Returns True if the domain is currently held in memory by an active crawl worker."""
    with _active_crawling_domains_lock:
        return domain in _active_crawling_domains


def get_active_crawling_domains() -> Set[str]:
    """Returns a snapshot of domains currently being crawled."""
    with _active_crawling_domains_lock:
        return set(_active_crawling_domains)


def is_search_actively_running(search_id: int) -> bool:
    """Returns True if the search_id is actively being processed by a queue worker."""
    with _active_search_ids_lock:
        return search_id in _active_search_ids


def _mark_search_active(search_id: int) -> None:
    with _active_search_ids_lock:
        _active_search_ids.add(search_id)


def _mark_search_inactive(search_id: int) -> None:
    with _active_search_ids_lock:
        _active_search_ids.discard(search_id)


def _acquire_crawling_domain(domain: str) -> bool:
    """Thread-safe acquisition of active website crawl lock. Returns False if
    the website is already actively crawling in this or another run."""
    with _active_crawling_domains_lock:
        if domain in _active_crawling_domains:
            return False
        _active_crawling_domains.add(domain)
        return True


def _release_crawling_domain(domain: str) -> None:
    """Releases active website crawl lock in a finally block."""
    with _active_crawling_domains_lock:
        _active_crawling_domains.discard(domain)


def _get_domain_last_success_time(db, domain: str) -> Optional[datetime]:
    """Determines the last successful/valid crawl time for a specific website
    from historical PipelineRunSite and CrawledURL rows.
    Returns datetime with UTC timezone or None if no valid history exists.

    Phase 2 / Phase 3 Empty-Record & Historical Invariants:
    1. If a website has ZERO matched articles in the database (no CrawledURL with
       status='matched' and no PipelineRunSite with urls_matched > 0 / articles_stored > 0 /
       status='SUCCESS'), any prior EMPTY or FAILED runs must NOT advance the checkpoint
       to an 18-hour incremental window. The function must return None so the website
       receives its full 90-day initial historical collection.
    2. If a website DOES have established matched articles in the database,
       an EMPTY run represents a legitimate zero-article incremental run (no new
       articles published in the recency window) and correctly advances the
       checkpoint to prevent repeatedly re-crawling the 90-day archive.
    3. FAILED runs, timeouts, and 'skipped' non-article URLs (such as index/landing
       pages) NEVER advance the checkpoint.
    """
    from backend.models import PipelineRunSite, CrawledURL
    from sqlalchemy import or_

    # Step 1: Check if this domain has ever produced matched articles.
    # Check PipelineRunSite first (fast, indexed on domain)
    has_prior_matched = db.scalars(
        select(PipelineRunSite.id).where(
            PipelineRunSite.domain == domain,
            or_(
                PipelineRunSite.status == "SUCCESS",
                PipelineRunSite.urls_matched > 0,
                PipelineRunSite.articles_stored > 0,
            ),
        ).limit(1)
    ).first() is not None

    if not has_prior_matched:
        # Check CrawledURL for matched articles (e.g. from manual/verify_site runs)
        has_prior_matched = db.scalars(
            select(CrawledURL.id).where(
                CrawledURL.domain == domain,
                CrawledURL.status == "matched",
            ).limit(1)
        ).first() is not None

    # If the website has NO matched articles in the database, it has no valid
    # historical success checkpoint yet. Return None so it receives its full 90-day initial collection.
    if not has_prior_matched:
        return None

    # Step 2: For an established website with historical matched articles,
    # find its most recent successful or empty crawl checkpoint.
    prs = db.scalars(
        select(PipelineRunSite).where(
            PipelineRunSite.domain == domain,
            PipelineRunSite.status.in_(["SUCCESS", "PARTIAL_SUCCESS", "EMPTY"]),
            PipelineRunSite.finished_at.isnot(None),
        ).order_by(PipelineRunSite.finished_at.desc())
    ).first()
    if prs and prs.finished_at:
        dt = prs.finished_at
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt

    # Step 3: Fallback to most recent genuinely matched article in CrawledURL
    curl = db.scalars(
        select(CrawledURL).where(
            CrawledURL.domain == domain,
            CrawledURL.status == "matched",
        ).order_by(CrawledURL.id.desc())
    ).first()
    if curl:
        dt = curl.published_date or curl.discovered_at or curl.created_at
        if dt:
            return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt

    return None


def reconcile_stale_pipeline_runs(db, max_stale_seconds: int = 900) -> Dict[str, Any]:
    """Recovers stale RUNNING tasks without interrupting active crawls.
    A PipelineRunSite row marked RUNNING is stale if:
      - its domain is NOT in _active_crawling_domains, AND
      - its parent SearchQuery is NOT actively executing, OR
      - its started_at is older than max_stale_seconds (default 15 minutes).
    A PipelineRun marked RUNNING is stale if:
      - its search_id is NOT in _active_search_ids AND its started_at is older than max_stale_seconds, OR
      - all its site rows are resolved (none RUNNING).
    """
    from backend.models import PipelineRun, PipelineRunSite, SearchQuery
    now_utc = datetime.now(timezone.utc)
    reconciled_sites = 0
    reconciled_runs = 0

    with _active_crawling_domains_lock:
        active_domains = set(_active_crawling_domains)
    with _active_search_ids_lock:
        active_searches = set(_active_search_ids)

    # 1. Recover stale PipelineRunSite rows
    running_sites = db.scalars(
        select(PipelineRunSite).where(PipelineRunSite.status == "RUNNING")
    ).all()

    for site in running_sites:
        is_domain_active = site.domain in active_domains
        s_time = site.started_at
        if s_time is not None and s_time.tzinfo is None:
            s_time = s_time.replace(tzinfo=timezone.utc)
        age = (now_utc - s_time).total_seconds() if s_time else 999999

        parent_run = db.scalars(
            select(PipelineRun).where(PipelineRun.run_id == site.run_id)
        ).first()
        is_search_active = bool(parent_run and parent_run.search_id in active_searches)

        if not is_domain_active and (not is_search_active or age > max_stale_seconds):
            site.status = "FAILED"
            fin = (s_time + timedelta(seconds=min(int(age), 180))) if s_time else now_utc
            site.finished_at = fin
            site.duration_seconds = int((fin - s_time).total_seconds()) if s_time else 180
            site.error_message = site.error_message or "Crawl worker timed out or disconnected before completion."
            reconciled_sites += 1

    if reconciled_sites > 0:
        db.commit()

    # 2. Recover stale PipelineRun rows
    running_runs = db.scalars(
        select(PipelineRun).where(PipelineRun.status == "RUNNING")
    ).all()

    for run in running_runs:
        is_search_active = run.search_id in active_searches
        r_start = run.started_at
        if r_start is not None and r_start.tzinfo is None:
            r_start = r_start.replace(tzinfo=timezone.utc)
        age = (now_utc - r_start).total_seconds() if r_start else 999999

        still_running_count = db.scalar(
            select(func.count(PipelineRunSite.id)).where(
                PipelineRunSite.run_id == run.run_id,


                
                PipelineRunSite.status == "RUNNING"
            )
        ) or 0

        if not is_search_active and (age > max_stale_seconds or (still_running_count == 0 and age > 60)):
            all_sites = db.scalars(
                select(PipelineRunSite).where(PipelineRunSite.run_id == run.run_id)
            ).all()

            for s in all_sites:
                if s.status == "RUNNING":
                    s.status = "FAILED"
                    s_fin = (s.started_at + timedelta(seconds=180)) if s.started_at else now_utc
                    s.finished_at = s_fin
                    s.duration_seconds = 180
                    s.error_message = s.error_message or "Crawl worker timed out or disconnected before completion."

            succeeded = sum(1 for s in all_sites if s.status in ("SUCCESS", "EMPTY", "STALE"))
            empty = sum(1 for s in all_sites if s.status in ("EMPTY", "STALE"))
            failed = sum(1 for s in all_sites if s.status == "FAILED")
            total = len(all_sites)

            if failed > 0:
                run.status = "PARTIAL_SUCCESS" if succeeded > 0 else "FAILED"
                run.status_message = f"{failed} site(s) failed."
            else:
                run.status = "SUCCESS"
                run.status_message = "Completed normally."

            fin_times = [s.finished_at for s in all_sites if s.finished_at]
            max_fin = max(fin_times, default=now_utc)
            if max_fin and max_fin.tzinfo is None:
                max_fin = max_fin.replace(tzinfo=timezone.utc)
            run.finished_at = max_fin
            run.duration_seconds = int((max_fin - r_start).total_seconds()) if r_start else 0

            run.sites_total = total
            run.sites_succeeded = succeeded
            run.sites_empty = empty
            run.sites_failed = failed
            run.urls_crawled = sum(s.urls_crawled or 0 for s in all_sites)
            run.urls_matched = sum(s.urls_matched or 0 for s in all_sites)
            run.urls_failed = sum(s.urls_failed or 0 for s in all_sites)

            if run.search_id:
                sq = db.scalars(select(SearchQuery).where(SearchQuery.id == run.search_id)).first()
                if sq and sq.status in ("processing", "pending"):
                    sq.status = "completed"
                    sq.status_message = None
                    sq.updated_at = max_fin
                    sq.total_urls_crawled = run.urls_crawled
                    sq.total_urls_matched = run.urls_matched

            reconciled_runs += 1

    if reconciled_sites > 0 or reconciled_runs > 0:
        db.commit()

    return {
        "reconciled_sites": reconciled_sites,
        "reconciled_runs": reconciled_runs,
    }



def _vpn_phase_max_seconds() -> int:
    # Wall-clock budget for the entire Chinese-sources VPN phase (Phase 1,
    # process_search_query). Without a cap, a slow/stuck Chinese-domain crawl
    # under the Singapore VPN connection could run for hours, starving the
    # Normal Phase (every other domain) of a turn entirely -- the queue
    # worker processes one SearchQuery at a time, and both phases live inside
    # that same one call. Past this budget, remaining Chinese URLs are left
    # "pending" for a future run rather than blocking everything else.
    raw = _env_int("KS_VPN_PHASE_MAX_SECONDS", 2700)  # 45 minutes
    return int(raw) if raw else 2700


_INVALID_URL_SCHEMES_RE = re.compile(r"^\s*(mailto:|javascript:|tel:|data:|#)", re.IGNORECASE)


def _is_valid_discovery_url(u: str) -> bool:
    """
    Fix 10: reject obviously-invalid discovery/candidate URLs before they
    are ever enqueued — mailto/javascript/tel/data/anchor-only links,
    malformed URLs, and anything not http(s).
    """
    if not u or not isinstance(u, str):
        return False
    if _INVALID_URL_SCHEMES_RE.match(u):
        return False
    try:
        parsed = urlparse(u)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if not parsed.netloc:
        return False
    return True


def _frontier_concurrency() -> int:
    # Fix 1/9: how many frontier pages (potentially on different hosts) are
    # fetched in parallel per "wave". This is what keeps one slow/dead
    # subdomain from serializing discovery behind 45s/91s/136s... heartbeats
    # — dead hosts within the same wave time out concurrently instead of
    # one after another.
    return _env_int("KS_DISCOVERY_FRONTIER_CONCURRENCY", 6) or 6


def _discovery_min_articles_before_stop() -> int:
    # Fix 4: once this many article URLs have already been found AND only
    # unproven/unknown-host pages remain in the frontier, stop discovery
    # early instead of grinding through every remaining low-value host.
    return _env_int("KS_DISCOVERY_MIN_ARTICLES_BEFORE_STOP", 40) or 40


def _max_hosts_per_domain() -> int:
    # Issue 1c: cap on how many distinct NEW subdomains get onboarded per
    # seed domain per discovery pass (enforced in _should_explore_new_host).
    # Without this, a large multi-subdomain site's BFS can wander into 20+
    # distinct regional/department subdomains with no natural stopping point
    # (confirmed live: chinadaily.com.cn, fmprc.gov.cn). The seed domain's
    # own primary host, and any host already proven healthy in a prior crawl
    # (DiscoveryCache), are exempt from this cap -- it only throttles
    # onboarding brand-new, unproven hosts.
    return _env_int("KS_MAX_HOSTS_PER_DOMAIN", 8) or 8


# Fix 2: subdomain prefixes that essentially never carry news articles on a
# media site. A newly-discovered host with one of these prefixes is skipped
# outright (never fetched) unless it's already proven productive in the
# Discovery Cache — no request is wasted proving what the name already
# tells us.
_NON_CONTENT_SUBDOMAIN_PREFIXES = frozenset({
    "cartoon", "js", "css", "video", "img", "image", "images", "static",
    "cdn", "subscription", "subscribe", "bbs", "forum", "mail", "ftp",
    "admin", "api", "ads", "ad", "tracker", "sso", "login", "account",
    "assets", "widget", "widgets", "player", "download", "downloads",
    "status", "help", "support", "shop", "store", "jobs", "careers",
})

# ── CloakBrowser discovery seed for known Cloudflare/TLS/JS-blocked domains ──
# Confirmed via a full 61-source sitemap/feed/CloakBrowser survey to yield
# zero URLs from plain-HTTP sitemap/feed/multi-level-crawl discovery below,
# but real article links through cloakbrowser_service's stealth-Chromium
# fetch. A static list for now -- revisit with DiscoveryCache-driven
# self-correction (record per-domain "needs cloakbrowser" state and let it
# adapt) if this set starts to drift from reality.
CLOAKBROWSER_SEED_DOMAINS = frozenset({
    "irrawaddy.com", "mod.go.jp", "defencejournalbd.com", "dvb.no",
    "nepjol.info", "fmprc.gov.cn", "ndri.org.np", "unglobalcompact.org",
    "sangar.info", "dhakatribune.com", "freebalochistan.com",
    "understandingwar.org",
    # erd.gov.lk removed 2026-08-20: re-probed live and plain HTTP now
    # fetches its configured seed URL (a Joomla
    # "index.php?option=com_content&view=category&..." listing) directly,
    # no WAF/403 at all -- confirmed 48 real "view=article&id=" links on a
    # single fetch, which the Joomla-URL fix above (is_news_article_url())
    # already recognizes correctly. Whatever originally required
    # CloakBrowser for this domain appears to no longer apply, and the seed
    # step's ~50-60s (3 sequential cloakbrowser_service calls: homepage +
    # 2 sitemap-path guesses) was eating a meaningful slice of every run's
    # time budget for zero net benefit -- confirmed live: with this domain
    # still registered, a 180s verification run timed out with 0 articles
    # despite the DiscoveryCache already holding 116 legitimate,
    # never-yet-fetched candidate article URLs for it.
})


def _uses_single_slot_browser(url: str) -> bool:
    """True for any domain routed through a shared, one-fetch-at-a-time
    browser service (botasaurus_service or cloakbrowser_service) -- these
    need a much smaller worker pool than a normal domain, or most workers
    just fail-fast against a busy single resource instead of getting real
    work done."""
    from backend.url_classifier import bare_domain
    try:
        from backend.botasaurus_routing import is_botasaurus_routed
        if is_botasaurus_routed(url):
            return True
    except Exception:
        pass
    return bare_domain(url) in CLOAKBROWSER_SEED_DOMAINS

# Domains whose real content is scanned PDFs, not HTML article text --
# mod.gov.np and pri.gov.np's actual PDF link is injected client-side by JS
# (never present in the plain server HTML at all -- confirmed live, the
# real URL lives on a different CDN subdomain, e.g. giwmscdnone.gov.np),
# and nepjol.info's OJS platform serves full-text PDFs from a download
# controller route. See backend/pdf_ocr.py for the OCR fallback itself;
# this set only gates which domains pay CloakBrowser+OCR's real cost (OCR
# alone runs ~60-90s/page on CPU) when their normal HTML extraction comes
# back thin.
PDF_OCR_DOMAINS = frozenset({"mod.gov.np", "pri.gov.np", "nepjol.info"})

# error_message substrings that mean a "matched"/"skipped"/"duplicate" row
# was NEVER actually fetched/analyzed -- it's a bookkeeping artifact, not a
# real prior result. The cross-run reuse lookup (~line 2880s) must never
# treat one of these as "already handled" and skip re-crawling the URL, or
# the fake result self-perpetuates across every future run forever. Started
# as a single inline "landing page content" check; generalized here after
# "Crawl interrupted or skipped." (end-of-run cleanup marking still-pending
# rows) was confirmed doing the exact same thing to idsa.in/turdef.com/
# nepjol.info -- ~1676+ rows across several runs, permanently starving those
# domains of any real re-crawl.
_NEVER_ACTUALLY_FETCHED_MARKERS = (
    "landing page content",
    "Crawl interrupted or skipped",
    "Job aborted by user",
)

# pri.gov.np's own publication-listing pages reliably 403 on the fast-only
# discovery-time fetch (no Selenium/CloakBrowser escalation allowed during
# discovery), which trips the generic "3 independent path failures"
# host-unavailable retirement (_HOST_FAIL_THRESHOLD) and stops the BFS from
# ever reaching the rest of them within a run. Force-seeding them as
# candidates directly guarantees each one gets a real, fully-escalating
# crawl_url_task attempt (which DOES have permission to fall through to
# Selenium/CloakBrowser) regardless of how discovery's own fetch attempts
# go. NOTE: pri.gov.np's actual PDF links turned out to live on the bare
# homepage itself (a "latest publications" widget), not on these category
# pages directly -- see is_likely_pdf_ocr_candidate() in pdf_ocr.py, which
# is the real fix for that. These stay registered as a cheap, harmless
# extra chance in case any of them individually links a publication too.
PDF_OCR_SEED_URLS = {
    # The bare homepage is included here too: it's the real PDF source
    # (see is_likely_pdf_ocr_candidate's note), but the seed URL / d_url
    # never turns into its own crawl_url_task candidate through the normal
    # discovery path -- confirmed live, no crawled_urls row is ever created
    # for it even though it gets its own analyze_page() call somewhere
    # during discovery. Seeding it explicitly forces it through the same
    # db_urls_to_crawl -> crawl_url_task pipeline every other candidate
    # uses, which is what actually runs the PDF-OCR gate.
    "pri.gov.np": [
        "https://pri.gov.np/",
        "https://pri.gov.np/category/publication",
        "https://pri.gov.np/category/policy-review-report",
        "https://pri.gov.np/category/research-report",
        "https://pri.gov.np/category/annual-reports",
        "https://pri.gov.np/category/other-publications",
    ],
}


def _cloakbrowser_seed_links(entry_url: str, domain: str) -> List[str]:
    """
    One-shot CloakBrowser fetch of the homepage (plus a couple of common
    sitemap paths) for a domain known to block plain-HTTP discovery
    entirely. Seeds the discovery frontier with real links so the crawl has
    something to work with. Never raises -- if cloakbrowser_service isn't
    reachable (e.g. Docker not running on this machine), this silently
    returns an empty list and plain-HTTP discovery proceeds unchanged.
    """
    from backend import cloakbrowser_client

    links: List[str] = []
    seen: set = set()
    parsed = urlparse(entry_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    for target in (entry_url, origin + "/sitemap.xml", origin + "/sitemap_index.xml"):
        try:
            result = cloakbrowser_client.fetch(target, wait_seconds=6.0, max_links=500)
        except Exception as e:
            print(f"[CloakBrowserSeed] Fetch failed for {target}: {e}")
            continue
        if result.get("challenged") or result.get("error"):
            continue
        for u in (result.get("sample_links") or []):
            if isinstance(u, str):
                u = u.strip()
            if isinstance(u, str) and u.startswith("http") and u not in seen and is_same_domain(u, domain):
                seen.add(u)
                links.append(u)
    if links:
        print(f"[CloakBrowserSeed] {domain}: seeded {len(links)} link(s) via cloakbrowser_service.")
    return links


def _botasaurus_seed_links(entry_url: str, domain: str) -> List[str]:
    """
    Mirrors _cloakbrowser_seed_links() above, but for the botasaurus_service
    container (config/botasaurus_routed_domains.json) -- mizzima.com and
    bdnews24.com's Cloudflare Turnstile challenge blocks discovery-time
    fetches (sitemap.xml, listing pages) the same way it blocks a plain page
    fetch, so without this, crawler.py's per-page botasaurus fallback only
    ever sees the single bare homepage seed URL itself, with nothing else
    ever discovered to crawl (confirmed live 2026-08-25: both domains showed
    discovered=1, crawled=1 -- just the homepage). This extracts real
    article links directly from the botasaurus-fetched homepage HTML.
    Never raises -- if botasaurus_service isn't reachable, this silently
    returns an empty list and discovery proceeds unchanged.
    """
    from backend import botasaurus_client
    from bs4 import BeautifulSoup

    def _extract(wait_seconds: float) -> List[str]:
        found: List[str] = []
        seen_local: set = set()
        try:
            # busy_timeout: without an override this used botasaurus_client's
            # 2s default, which is far too short here specifically -- this
            # call runs right after the sitemap discovery step above hands
            # off an unfinished fetch to a background thread (see the
            # "Sitemap discovery exceeded ...s budget" log line), and that
            # background thread is very likely still holding the single
            # botasaurus_service browser slot when this seed call starts
            # seconds later, for any domain in botasaurus_routed_domains.json.
            # A single botasaurus fetch can legitimately take up to 100s
            # (see botasaurus_client.fetch()'s own request timeout), so a 2s
            # wait here almost always loses that race and gets a spurious
            # "busy -- skipping" failure that then cascades into the whole
            # host being marked unavailable -- confirmed live on scramble.nl
            # 2026-09-11, in an otherwise-isolated single-site test run.
            # 60s gives this call a real chance to wait its turn instead.
            result = botasaurus_client.fetch(entry_url, wait_seconds=wait_seconds, include_html=True, busy_timeout=60.0)
        except Exception as e:
            print(f"[BotasaurusSeed] Fetch failed for {entry_url}: {e}")
            return found
        if result.get("challenged") or result.get("error") or not result.get("html"):
            return found
        try:
            soup = BeautifulSoup(result["html"], "html.parser")
            parsed = urlparse(entry_url)
            origin = f"{parsed.scheme}://{parsed.netloc}"
            for a in soup.find_all("a", href=True):
                u = urljoin(origin, a["href"].strip())
                if u.startswith("http") and u not in seen_local and is_same_domain(u, domain):
                    seen_local.add(u)
                    found.append(u)
        except Exception as e:
            print(f"[BotasaurusSeed] Link extraction failed for {entry_url}: {e}")
        return found

    # A fixed 6s wait can catch the homepage mid-render on a JS-heavy site
    # under real contention (the shared botasaurus browser serves one fetch
    # at a time -- another domain's fetch competing for that slot changes
    # timing run to run) -- confirmed live 2026-08-28 on bdnews24.com: one
    # run's seed grabbed only nav/category links (no article-shaped URLs at
    # all), while an isolated retest of the exact same domain got real
    # article links fine. Retry once with a longer wait if literally nothing
    # here looks like an article -- cheap insurance against a single bad
    # render costing the domain its entire run.
    links = _extract(6.0)
    if links and not any(is_news_article_url(u) for u in links):
        print(f"[BotasaurusSeed] {domain}: first pass found {len(links)} link(s), none article-shaped "
              f"(likely caught homepage mid-render) -- retrying with a longer wait.")
        retry_links = _extract(12.0)
        if retry_links:
            links = retry_links
    if links:
        print(f"[BotasaurusSeed] {domain}: seeded {len(links)} link(s) via botasaurus_service.")
    return links


def _discovery_max_pages() -> Optional[int]:
    # Total number of *listing* pages (category/archive/pagination) the
    # multi-level crawl will visit while expanding a "direct" seed URL that
    # has no sitemap. None/unset = unlimited (crawl until the frontier is
    # naturally exhausted).
    return _env_int("KS_DISCOVERY_MAX_PAGES", 3000)


def _listing_refresh_window_seconds() -> int:
    # A cached listing/category/archive/pagination page that was already
    # successfully checked within this window is reused as-is (its cached
    # article URLs / links are trusted) instead of being re-fetched and
    # re-expanded again this run. This is what makes a second crawl of the
    # same domain dramatically faster instead of rebuilding almost the
    # entire discovery frontier every time. The homepage is always
    # refreshed regardless of this window (single cheap request, and the
    # most likely place brand-new category links first appear).
    return _env_int("KS_LISTING_REFRESH_SECONDS", 6 * 3600) or 6 * 3600


# ── 3-month ("recent articles only") config-scrape filter ───────────────────
# Extracted to backend/recency_policy.py so the per-site adapter tier
# (adapters/dispatch.py) applies the exact same keyword-vs-no-keyword rule
# instead of its own separate China-specific variant. Aliased back to the
# original names here so none of this file's existing call sites change.
from backend.recency_policy import (
    no_keyword_max_age_days,
    no_keyword_max_age_days as _no_keyword_max_age_days,
    no_keyword_cutoff_date as _no_keyword_cutoff_date,
    active_recency_cutoff as _active_recency_cutoff,
    is_keyword_free as _is_keyword_free,
    is_no_keyword_config_query as _is_no_keyword_config_query,
    schedule_incremental_overlap_hours,
)


_LISTING_DATE_ISO_RE = re.compile(r'(\d{4})-(\d{2})-(\d{2})')


def _parse_listing_date_hint(value: Optional[str]) -> Optional[datetime]:
    """Best-effort parse of a date string found in listing-page markup (ISO
    datetime attribute, JSON-LD date field, or plain YYYY-MM-DD substring).
    Returns None (never raises) on anything unparseable — an unparseable
    hint simply means no pre-filter signal, not a false rejection."""
    if not value:
        return None
    value = value.strip()
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        pass
    m = _LISTING_DATE_ISO_RE.search(value)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
        except Exception:
            return None
    return None


def _extract_listing_page_jsonld_dates(soup) -> Dict[str, datetime]:
    """
    Lightweight, best-effort extraction of per-article publish dates a
    listing/category/archive page sometimes exposes via JSON-LD
    (ItemList/NewsArticle teaser blocks) WITHOUT downloading the full
    article. Never raises — a parse failure just yields fewer hints.
    Returns {absolute_url: date}.
    """
    hints: Dict[str, datetime] = {}
    try:
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                raw = script.string or script.get_text() or ""
                if not raw.strip():
                    continue
                payload = json.loads(raw)
            except Exception:
                continue
            items = payload if isinstance(payload, list) else [payload]
            for item in items:
                if not isinstance(item, dict):
                    continue
                nodes = item.get("itemListElement") if isinstance(item.get("itemListElement"), list) else [item]
                for node in nodes:
                    if not isinstance(node, dict):
                        continue
                    inner = node.get("item") if isinstance(node.get("item"), dict) else node
                    node_url = inner.get("url") or node.get("url")
                    date_str = (inner.get("datePublished") or inner.get("dateCreated")
                                or inner.get("dateModified") or node.get("datePublished"))
                    if node_url and date_str:
                        parsed = _parse_listing_date_hint(str(date_str))
                        if parsed:
                            hints[node_url] = parsed
    except Exception:
        pass
    return hints


def _extract_listing_anchor_date_hint(a) -> Optional[datetime]:
    """
    Lightweight, best-effort per-link date hint from a listing page's
    markup near a single <a> tag — a <time datetime="...">/data-* attribute
    on the link itself, or a nearby <time> element — again WITHOUT
    downloading the linked article.
    """
    try:
        for attr in ("datetime", "data-date", "data-published", "data-pubdate", "data-publish-date"):
            v = a.get(attr)
            if v:
                parsed = _parse_listing_date_hint(v)
                if parsed:
                    return parsed
        time_tag = a.find("time")
        if time_tag is None and a.parent is not None:
            time_tag = a.parent.find("time")
        if time_tag is not None:
            parsed = _parse_listing_date_hint(time_tag.get("datetime") or time_tag.get_text())
            if parsed:
                return parsed
    except Exception:
        pass
    return None


# Thread-safe shared state variables
_shared_aborted_jobs = {}
_shared_aborted_reasons: Dict[int, str] = {}
_shared_aborted_lock = threading.Lock()
_shared_domain_last_crawl = {}
_shared_domain_lock = threading.Lock()
_shared_process_stop_event = threading.Event()

# Tracks the wall-clock time each url_id actually began fetching (i.e. *after*
# clearing the domain rate-limit gate), keyed by url_id. This is distinct from
# "submitted to the executor" time: with many URLs sharing one domain under a
# strict per-domain rate limit, a task can legitimately sit waiting for its
# turn far longer than the watchdog's execution budget. The watchdog must
# only count time spent actually fetching/parsing, not time spent queued.
_shared_task_started = {}
_shared_task_started_lock = threading.Lock()

# url_ids the watchdog has given up waiting on. future.cancel() is a no-op
# once a task is already running, so the underlying thread (and, if it got
# as far as a Selenium fallback, its browser process) keeps executing in the
# background even after the caller stops waiting for it and marks the row
# "failed". A thread can't be force-killed from here, but crawl_url_task
# checks this set at its retry-loop boundary and bails out immediately
# instead of starting another attempt — bounding (though not eliminating)
# how long an abandoned task keeps running.
_shared_abandoned_urls = set()
_shared_abandoned_lock = threading.Lock()

# Fallback structures for non-multiprocessed local tasks
DOMAIN_LAST_CRAWL: Dict[str, float] = {}
domain_lock = threading.Lock()

# Fix 7: lightweight, thread-safe live discovery progress so the UI doesn't
# appear frozen while discovery runs. Keyed by search_id. Counters are
# best-effort (int increments from multiple discovery worker threads); exact
# precision isn't required for a progress indicator.
_discovery_progress: Dict[int, Dict[str, int]] = {}
_discovery_progress_lock = threading.Lock()


def _progress_init(search_id: int):
    with _discovery_progress_lock:
        _discovery_progress[search_id] = {
            "sources_checked": 0, "sources_total": 0,
            "candidate_urls": 0, "queued": 0, "crawler_started": 0,
            "sites_done": 0, "sites_total": 0, "current_site": None,
        }


def _progress_update(search_id: int, **deltas_or_values):
    """Pass positive ints as deltas (added to the running count) via
    kwargs ending in '_delta', or absolute values via plain kwargs."""
    with _discovery_progress_lock:
        row = _discovery_progress.setdefault(search_id, {
            "sources_checked": 0, "sources_total": 0,
            "candidate_urls": 0, "queued": 0, "crawler_started": 0,
            "sites_done": 0, "sites_total": 0, "current_site": None,
        })
        for k, v in deltas_or_values.items():
            if k.endswith("_delta"):
                base_key = k[: -len("_delta")]
                row[base_key] = row.get(base_key, 0) + v
            else:
                row[k] = v


def get_discovery_progress(search_id: int) -> Dict[int, int]:
    with _discovery_progress_lock:
        return dict(_discovery_progress.get(search_id, {}))


def _progress_clear(search_id: int):
    with _discovery_progress_lock:
        _discovery_progress.pop(search_id, None)

def request_job_stop(search_id: int, reason: Optional[str] = None):
    with _shared_aborted_lock:
        _shared_aborted_jobs[search_id] = True
        if reason:
            _shared_aborted_reasons[search_id] = str(reason)

    # Reclaim any Chrome/chromedriver processes already launched for this
    # job right away rather than waiting out process_reaper's normal
    # multi-minute age ceiling -- a stop signal means nothing should still
    # legitimately need an open browser, but an abandoned thread can't be
    # force-killed and won't check this flag on its own (documented
    # limitation throughout this module). Several short-delay passes catch
    # a driver that was mid-launch (not yet registered) at the moment of
    # the stop call, without this app ever running more than one
    # SearchQuery at a time, so it's always safe to reap everything
    # currently tracked. Confirmed necessary live 2026-08-25: 36 chrome.exe
    # processes were already running within ~90s of a full-dump run
    # starting, and stayed alive well past a Stop click before this existed.
    def _delayed_reap():
        from backend import process_reaper
        for delay in (2, 10, 30):
            time.sleep(delay)
            process_reaper.reap_all_registered_now(grace_seconds=2.0)

    threading.Thread(target=_delayed_reap, name="StopReap", daemon=True).start()


def get_job_stop_reason(search_id: int) -> Optional[str]:
    with _shared_aborted_lock:
        return _shared_aborted_reasons.get(search_id)


def is_job_stopped(search_id: int) -> bool:
    with _shared_aborted_lock:
        return _shared_aborted_jobs.get(search_id, False)


def run_discovery_pool(pool: ThreadPoolExecutor, futures: list, query_id: int, label: str,
                       diagnostic_log_interval_seconds: float = 45.0, on_progress=None):
    """
    Waits for a batch of *discovery* futures (sitemap fetch, category/archive/
    pagination crawling, HTML sitemap discovery, Selenium fallback, feed
    parsing, etc.) submitted to `pool`, collecting every future's result as
    it actually finishes.

    Completion is driven ENTIRELY by real task state. This function returns
    only when one of the following is true:
      1. Every submitted future has finished (success or exception) — i.e.
         the discovery queue/frontier is empty and all work is done.
      2. The job was explicitly cancelled by the user via `request_job_stop`
         (the only case where we stop collecting and let already-running
         threads finish on their own without blocking further).
      3. A future raises an exception — captured per-future into `errors`
         and treated as that task's outcome; it does not stop the other
         in-flight tasks from being collected.

    There is NO wall-clock limit on the overall discovery batch. Deep,
    multi-level discovery (category crawling, archive crawling, HTML
    sitemap discovery, pagination, Selenium fallback, retries, anti-bot
    handling) can legitimately run far longer than 45 seconds, and this
    function will keep waiting for as long as it takes.

    `diagnostic_log_interval_seconds` does NOT bound execution and is never
    used to cancel, abandon, or mark discovery "complete". It only controls
    how often a heartbeat line is printed to the log (repeating, not a
    one-shot warning) so long-running discovery is visible in the logs
    instead of looking hung. Genuinely stuck individual requests are still
    bounded by the normal per-request HTTP/Selenium timeouts inside the
    fetch code itself — this function only waits on futures, it does not
    impose any timeout of its own.

    `on_progress(completed_count, total_count)`, if given, is called once
    right after each individual future resolves (success or exception) --
    purely additive, best-effort UI instrumentation (app.md-style: never
    allowed to affect control flow). Any exception raised by the callback
    itself is swallowed so a broken progress hook can never break discovery.

    Returns:
        (results, errors) — results is a list of whatever each future
        returned; errors is a list of exceptions raised by any future that
        genuinely failed.
    """
    pending = list(futures)
    total_count = len(futures)
    start_time = time.time()
    last_heartbeat = start_time
    results = []
    errors = []
    try:
        while pending:
            if is_job_stopped(query_id):
                # Genuine, intentional cancellation requested by the user.
                # This is the ONLY condition under which we stop collecting.
                for f in pending:
                    f.cancel()
                break

            now = time.time()
            if diagnostic_log_interval_seconds and (now - last_heartbeat) >= diagnostic_log_interval_seconds:
                last_heartbeat = now
                elapsed = now - start_time
                print(f"[Discovery Heartbeat] {label} still running after {elapsed:.0f}s "
                      f"({len(pending)} task(s) still in flight). This is expected for deep "
                      f"multi-level discovery — no time limit is applied; waiting for real completion.")

            done, pending = futures_wait(pending, timeout=1.0, return_when=FIRST_COMPLETED)
            for fut in done:
                try:
                    results.append(fut.result())
                except Exception as ex:
                    print(f"[WARNING] {label} task genuinely failed: {ex}")
                    errors.append(ex)
                if on_progress:
                    try:
                        on_progress(len(results) + len(errors), total_count)
                    except Exception:
                        pass
    finally:
        # Only skip waiting on shutdown when the job was explicitly stopped.
        # Otherwise we always block until every worker thread has truly
        # exited, guaranteeing no discovery work continues in the background
        # after this function returns.
        wait_on_shutdown = not is_job_stopped(query_id)
        pool.shutdown(wait=wait_on_shutdown)

    return results, errors


# Worker thread variables
_worker_thread = None
_queue_stop_event = threading.Event()

def parse_sitemap_urls(xml_content: str) -> List[str]:
    """Parses URLs from an XML sitemap."""
    urls = []
    try:
        # Remove namespace prefixes for easier parsing if they exist
        xml_content_clean = re.sub(r'\sxmlns="[^"]+"', '', xml_content, count=1)
        root = ET.fromstring(xml_content_clean.encode('utf-8'))
        for url_node in root.findall('.//url/loc'):
            if url_node.text:
                urls.append(url_node.text.strip())
    except Exception as e:
        print(f"Error parsing XML sitemap: {e}")
    return urls

def fetch_direct_urls(url_list_str: str, session: Session, query = None) -> List[str]:
    """
    Parses and sanitizes input URLs.
    If a URL is an XML sitemap, it fetches and extracts all URLs inside it.
    """
    if not url_list_str:
        return []
        
    raw_urls = [line.strip() for line in url_list_str.split("\n") if line.strip()]
    plain_urls = []
    sitemap_urls_to_fetch = []

    for url in raw_urls:
        if not (url.startswith("http://") or url.startswith("https://")):
            continue
        parsed = urlparse(url)
        path = parsed.path.lower()
        if path.endswith(".xml") or "sitemap" in path:
            sitemap_urls_to_fetch.append(url)
        else:
            plain_urls.append(url)

    # Fetch all sitemaps in parallel
    def _fetch_sitemap(sm_url):
        local_crawler = Crawler(proxy_url=getattr(query, 'proxy_url', None))
        try:
            xml_text = local_crawler.fetch_page(sm_url, engine="fast", ignore_robots=True,
                                                 allow_selenium_fallback=False, discovery=True)
            return parse_sitemap_urls(xml_text)
        except Exception as e:
            print(f"Failed to fetch sitemap {sm_url}: {e}")
            return [sm_url]  # Fallback to direct URL
        finally:
            local_crawler.close()

    sm_results = []
    if sitemap_urls_to_fetch:
        sm_pool = ThreadPoolExecutor(max_workers=min(5, len(sitemap_urls_to_fetch)))
        sm_futures = [sm_pool.submit(_fetch_sitemap, u) for u in sitemap_urls_to_fetch]
        results, _errors = run_discovery_pool(
            sm_pool, sm_futures, query.id if query else None,
            label="Parallel sitemap fetching in fetch_direct_urls",
        )
        for url_list in results:
            sm_results.extend(url_list)

    final_urls = plain_urls + sm_results
    return list(dict.fromkeys(final_urls))  # Deduplicate


def is_news_article_url(url: str) -> bool:
    """
    Heuristic to determine if a URL represents a news article page (not a homepage or category index).
    """
    from urllib.parse import urlparse, unquote
    import re

    parsed = urlparse(url)
    path = parsed.path.lower()
    path_clean = path.strip('/')

    # Homepage check
    if not path_clean:
        return False

    # Short index files
    if path_clean in ("index.html", "index.shtml", "index.htm", "default.html", "default.shtml"):
        return False
    # Document/file downloads (PDFs, Word docs, spreadsheets, presentations) --
    # never news articles regardless of digits in the filename or path depth.
    # Live-caught on jamaat-e-islami.org: paths like
    # "publication/file/93_Eid Sanka-2016.doc" and "en/pdf/95_..._form.doc"
    # satisfied the digit-based article heuristic further down and got
    # misclassified as articles, displacing real news articles once
    # candidate-cap prioritization started favoring "article-shaped" URLs.
    _NON_ARTICLE_FILE_EXTENSIONS = (
        ".doc", ".docx", ".pdf", ".xls", ".xlsx", ".ppt", ".pptx", ".zip", ".rar"
    )
    if path_clean.endswith(_NON_ARTICLE_FILE_EXTENSIONS):
        return False

    # Pagination paths (e.g. /category/nagaland-news/page/2/, ?page=2) --
    # must be rejected before the digit-based article heuristic below, since
    # a trailing page number ("page/2") otherwise satisfies "has_digits" and
    # gets misclassified as an article. Live-caught on nagalandpost.com:
    # category/pagination listing pages were being stored as matched
    # articles because of this. Same regexes url_classifier.py already uses
    # for discovery-frontier page-type classification.
    if re.search(r'/page/\d+/?$', path) or re.search(r'(?:^|[?&])(page|p|paged)=\d+', parsed.query or ""):
        return False

    # Date-archive index pages (e.g. "/2026/08/", "/2026/") -- a bare
    # year or year/month path is a chronological archive listing, not an
    # article, but otherwise satisfies the digit-based article heuristic
    # below (a short, all-digit last path segment). Must be rejected before
    # that heuristic runs, same reasoning as the pagination guard above.
    if re.match(r'^\d{4}(/\d{2})?/?$', path_clean):
        return False

    # Author/contributor archive pages -- never an article regardless of
    # what the digit heuristic below sees in the username slug. Live-caught
    # on mizzima.com: /author/waiminhan17gmail-com got misclassified as an
    # article because "17" in the username satisfied has_digits.
    if re.match(r'^author/', path_clean):
        return False

    # WordPress "Modern Events Calendar" plugin event pages (/events/<id>)
    # -- these are calendar event announcements, not editorial/commentary
    # articles, and use plugin-specific markup (div.mec-single-event-
    # description) that the generic content extractor doesn't recognize as
    # a content container. Live-caught on niice.org.np: /events/12538
    # extracted a sidebar widget's text instead of the real event
    # description, storing junk as if it were a real article. The site's
    # actual commentary articles live at /archives/<id> instead, unaffected
    # by this exclusion.
    if re.match(r'^events/\d+$', path_clean):
        return False

    # Drupal taxonomy/term listing pages (category-equivalent) -- never an
    # article regardless of the digit heuristic below. Live-caught on
    # elevenmyanmar.com: /taxonomy/term/29 has digits in its last segment and
    # satisfied the "deep path + has_digits" article heuristic further down.
    if re.match(r'^taxonomy/term(?:/|$)', path_clean):
        return False

    # CMS front-controller query-string articles (e.g. Joomla
    # "index.php?option=com_content&view=article&id=26..."). The article
    # identifier lives entirely in the query string, not the path, so every
    # heuristic below (path segments, digits in the last path segment) would
    # otherwise misclassify every real article on the whole site as a
    # category/index page. Live-caught on erd.gov.lk: CloakBrowser correctly
    # seeded 69 real article URLs (confirmed real content on direct fetch),
    # all of which were being skipped before ever being fetched, purely
    # because of this.
    if path_clean == "index.php":
        query = parsed.query.lower()
        if re.search(r'(?:^|&)view=article(?:&|$)', query) and re.search(r'(?:^|&)id=\d+', query):
            return True

    # bmj.bmu.edu.bd (Bangladesh Medical University Journal) front-controller
    # articles, e.g. "article-single-issue.php?Articleid=57" -- same shape as
    # the Joomla case just above: the article identifier lives entirely in
    # the query string, not the path, so the path-segment/digit heuristics
    # below would otherwise reject every real article on this journal
    # platform as a bare filename with no path structure. Live-caught on
    # bmu.edu.bd: discovery found 202 real links across 203 pages visited,
    # but zero were ever recognized as articles, purely because of this gap.
    if path_clean == "article-single-issue.php":
        query = parsed.query.lower()
        if re.search(r'(?:^|&)articleid=\d+', query):
            return True

    # OJS (Open Journal Systems) journal landing pages, e.g.
    # "index.php/kcj/index" (kcj = the journal's short code) -- this is the
    # journal's homepage, not an article. Every real article lives at
    # "index.php/<journal>/article/view/<id>" instead. Live-caught on
    # nepjol.info (a 60,000+-article OJS platform hosting hundreds of
    # independent journals): without this, the generic pipeline's homepage
    # crawl found dozens of these landing-page links, each satisfying no
    # other exclusion here, and stored their generic "About this journal"
    # boilerplate as if it were real article content.
    if re.match(r'^index\.php/[^/]+/index$', path_clean):
        return False

    # Every other OJS system/utility controller -- "index.php/<journal>/
    # user/setLocale/<lang>" (a language-switcher link), "/about/...",
    # "/announcement/...", "/search/...", "/oai", "/manager/...", etc.
    # These have 3+ path segments and no digits, so without this they fall
    # through to the generic "3+-segment deep path = article" heuristic
    # below and get misclassified. Live-caught on nepjol.info: the
    # homepage's language-switcher link (index.php/index/user/setLocale/ne)
    # was stored as a 229KB "matched article" -- setLocale redirects back
    # to whatever page linked it, so its "content" was really the entire
    # journal homepage. Real OJS articles always live at
    # "index.php/<journal>/article/...", so anything else under
    # "index.php/" is never an article regardless of segment count.
    if path_clean.startswith("index.php/"):
        _ojs_parts = path_clean.split("/")
        if len(_ojs_parts) >= 3 and _ojs_parts[2] != "article":
            return False

    # Category paths
    parts = path_clean.split('/')

    # If the path has no directory/file structure or is extremely short, check if it has digits.
    # Decode percent-encoding first: a non-Latin-script slug (Burmese, Bengali,
    # Chinese, ...) still percent-encoded (e.g. "%e1%80%9e") is FULL of literal
    # ASCII digit characters purely from the encoding syntax itself ("80", "9e",
    # ...), which made every such category/tag page in a non-English script
    # register as "has_digits" and get misclassified as an article. Live-caught
    # on mizzima.com's Burmese-language /category/... pages. Decoding first
    # means only genuine numerals in the visible slug count.
    last_part_decoded = unquote(parts[-1]) if parts else ""
    has_digits = any(c.isdigit() for c in last_part_decoded)
    
    # Check date patterns in path: /2026/07/27/, /2026-07-27/, /202607/ etc.
    has_date_in_path = bool(re.search(r'/\d{4}[-/]?\d{2}[-/]?\d{2}/|/\d{4}\d{2}/|/page/\d{6}/|/a/\d{6}/', path))
    
    # Common article extensions
    ends_with_html = any(path_clean.endswith(ext) for ext in (".html", ".shtml", ".htm"))

    # A long, sentence-like final slug is itself a strong article signal on
    # flat WordPress permalinks (domain.com/some-long-headline-slug/, no
    # category prefix, no digits, no extension) -- real article slugs read
    # like headlines (many hyphen-separated words); menu/category slugs are
    # consistently short ("news", "aims-and-objectives", "become-a-volunteer").
    # Live-caught on freebalochistan.com: articles like
    # /free-balochistan-movement-to-approach-pro-independence-parties-for-
    # unity-to-defeat-enemies-of-baloch/ have zero digits, one path segment,
    # and no extension, so nothing else here would catch them.
    is_long_slug = len(last_part_decoded.split('-')) >= 6

    # If it clearly has a publication date pattern in the path
    if has_date_in_path:
        return True

    # FMPRC statements format (e.g. t20260727_11234567.shtml)
    if bool(re.search(r't\d{8}_', path)):
        return True

    # If it is a category index page (e.g. /world, /world/, /opinion) --
    # but NOT when it ends in a page extension (.html/.shtml/.htm) or reads
    # like a long headline slug, since either is a real article, not a
    # category. Live-caught on irrawaddy.com:
    # /business/regime-cronies-join-min-aung-hlaing-on-bangkok-trip.html has
    # no digits anywhere in its slug and was being misclassified as a
    # category page before ever reaching the ends_with_html check below.
    if len(parts) <= 2 and not has_digits and not has_date_in_path and not ends_with_html and not is_long_slug:
        return False
        
    # Deep file paths ending in typical page extensions with digits in the filename
    if len(parts) >= 2 and (has_digits or ends_with_html):
        return True

    # A 1-segment flat permalink that bypassed the category-index rejection
    # above only did so because of is_long_slug -- confirm it here too, since
    # nothing else below covers this shape.
    if len(parts) == 1 and is_long_slug:
        return True

    # A 2-segment path (category-prefix/long-headline-slug, e.g.
    # "/blog/the-ideological-engine-exceptionalism-religion-and-the-
    # civilisational-alternative") with no digits and no extension is a
    # real article, not a category page -- the category-index rejection
    # earlier in this function already let it through specifically because
    # is_long_slug was True (a category name doesn't read like a full
    # headline), but nothing after that point actually confirmed it as an
    # article for the 2-segment case: only 1-segment and 3+-segment long
    # slugs were covered. Live-caught on thepeninsula.org.in: discovery
    # found 76 real links but only 1 was ever recognized as an article,
    # because its publication/blog URLs consistently use exactly this
    # "single-category-prefix + long headline slug" shape.
    if len(parts) == 2 and is_long_slug:
        return True

    # A 3+-segment clean WordPress-style permalink (category/subcategory/
    # article-slug/, no digits, no extension) is a real article -- category
    # and subcategory listing pages on this kind of site are consistently
    # shallow (1-2 segments), so going a level deeper is itself the signal,
    # independent of digits or a file extension. Live-caught on
    # defencejournalbd.com: /geopolitics-security/situation-report-sitrep/
    # tatmadaw-chindwin-corridor-mass-displacement/ has zero digits and no
    # extension anywhere and was falling through to the final `return False`.
    if len(parts) >= 3:
        return True

    return False


# `extract_date_from_url` now lives in sitemap_discovery.py (shared with the
# discovery layer so the 3-month cutoff can be applied BEFORE a URL is ever
# queued for crawling). Kept as a module-level name here for backward
# compatibility with any other code that imports it from queue_manager.
extract_date_from_url = _shared_extract_date_from_url


class _ChallengePageDetected(Exception):
    """Internal control-flow signal: html_content matched a Cloudflare/anti-bot
    challenge-page marker after fetch, so it must be skipped, not analyzed."""
    pass


def crawl_url_task(
    url_id: int,
    search_id: int,
    keyword: str,
    match_type: str,
    case_sensitive: bool,
    exact_match: bool,
    engine: str,
    ignore_robots: bool = False,
    proxy_url: str = None,                  # NEW — add here
    languages_filter: List[str] = None,
    date_range_start: datetime = None,
    date_range_end: datetime = None,
    domain_rate_limit: float = None,  # None → read from env, fallback 1.0s
    shared_aborted_jobs_dict = None,
    shared_aborted_lock = None,
    shared_domain_last_crawl_dict = None,
    shared_domain_lock = None,
    shared_process_stop_event = None,
    shared_task_started_dict = None,
    shared_task_started_lock = None,
    shared_abandoned_urls_set = None,
    shared_abandoned_lock = None
) -> Tuple[int, Dict[str, Any]]:
    """
    Runs within a worker process. Fetches a URL with rate limiting,
    analyzes keyword content, and returns results.
    """
    def check_stopped() -> bool:
        if shared_process_stop_event is not None and shared_process_stop_event.is_set():
            return True
        if shared_aborted_jobs_dict is not None and shared_aborted_lock is not None:
            with shared_aborted_lock:
                return shared_aborted_jobs_dict.get(search_id, False)
        return is_job_stopped(search_id)

    def check_abandoned() -> bool:
        """True once the watchdog has already given up on this url_id and
        marked it failed. Checked at retry-loop boundaries so a task that
        already blew its budget doesn't burn a second attempt."""
        if shared_abandoned_urls_set is None or shared_abandoned_lock is None:
            return False
        with shared_abandoned_lock:
            return url_id in shared_abandoned_urls_set

    db = None
    result = {"status": "failed", "error_message": None}
    try:
        db = SessionLocal()
        crawled_url = db.scalars(select(CrawledURL).where(CrawledURL.id == url_id)).first()
        if not crawled_url:
            db.close()
            db = None
            return url_id, {"status": "failed", "error_message": "URL record not found in database."}

        if check_stopped():
            db.close()
            db = None
            return url_id, {"status": "skipped", "error_message": "Job aborted by user."}

        url = crawled_url.url
        domain = crawled_url.domain

        # Retrieve source_type from search query details
        query_record = db.scalars(select(SearchQuery).where(SearchQuery.id == search_id)).first()
        source_type = query_record.source_type if query_record else "direct"

        # Close DB session early and safely now that we have read the attributes
        db.close()
        db = None

        # Apply article-only check if no-keyword config run is active
        is_keyword_free = not keyword or not keyword.strip() or keyword == "__config__"
        is_no_keyword_config = (source_type == "direct" and is_keyword_free)
        # PDF_OCR_DOMAINS' real documents don't always follow a normal
        # "article page" URL shape -- pri.gov.np's actual PDF links sit
        # directly on its bare homepage (a "latest publications" widget,
        # confirmed live via CloakBrowser), which is_news_article_url()
        # would otherwise reject outright as a homepage before the PDF-OCR
        # retry below ever gets a chance to run. But the exemption must be
        # scoped to exactly is_likely_pdf_ocr_candidate()'s own patterns,
        # not the whole domain -- live-caught on nepjol.info: exempting the
        # ENTIRE domain let its own bare homepage (a totally different
        # page -- the platform's generic "browse all journals" directory,
        # ~230K chars of boilerplate, no PDF widget at all) through as if
        # it were a real article, storing that boilerplate as a fake
        # 230KB "match" every run.
        from backend.pdf_ocr import is_likely_pdf_ocr_candidate as _is_pdf_ocr_candidate
        _pdf_ocr_gate_exempt = domain in PDF_OCR_DOMAINS and _is_pdf_ocr_candidate(url, domain)
        if is_no_keyword_config and not _pdf_ocr_gate_exempt:
            if not is_news_article_url(url):
                return url_id, {
                    "status": "skipped",
                    "error_message": "Skipped: Homepage or category/index landing page content."
                }

        # Resolve effective rate limit (env override → passed arg → hardcoded default)
        import os as _os
        if domain_rate_limit is None:
            try:
                domain_rate_limit = float(_os.environ.get("KS_DOMAIN_RATE_LIMIT", "1.0"))
            except (TypeError, ValueError):
                domain_rate_limit = 1.0

        # 1. Enforce Domain Rate Limiting
        while True:
            if check_stopped():
                return url_id, {"status": "skipped", "error_message": "Job aborted by user."}
                
            if shared_domain_last_crawl_dict is not None and shared_domain_lock is not None:
                with shared_domain_lock:
                    now = time.time()
                    last_crawl = shared_domain_last_crawl_dict.get(domain, 0.0)
                    elapsed = now - last_crawl
                    remaining = domain_rate_limit - elapsed
                    if remaining <= 0:
                        shared_domain_last_crawl_dict[domain] = now
                        break
            else:
                with domain_lock:
                    now = time.time()
                    last_crawl = DOMAIN_LAST_CRAWL.get(domain, 0.0)
                    elapsed = now - last_crawl
                    remaining = domain_rate_limit - elapsed
                    if remaining <= 0:
                        DOMAIN_LAST_CRAWL[domain] = now
                        break
                        
            # Sleep for the exact remaining duration to avoid active spinning
            time.sleep(max(0.01, remaining))

        # The rate-limit gate has now been cleared and real work (fetch +
        # analyze) is about to begin. Record this moment so the watchdog in
        # _process_single_keyword() can measure actual execution time instead
        # of time spent waiting in the domain queue.
        if shared_task_started_dict is not None and shared_task_started_lock is not None:
            with shared_task_started_lock:
                shared_task_started_dict[url_id] = time.time()

        crawler = Crawler(proxy_url=proxy_url)
        
        # 2. Fetch page with retries (up to 2 retries, exponential backoff)
        max_retries = 2
        retry_delay = 1.0
        html_content = ""
        
        for attempt in range(max_retries):
            if check_stopped():
                result = {"status": "skipped", "error_message": "Job aborted by user."}
                break
            if attempt > 0 and check_abandoned():
                # The watchdog already marked this url_id "failed" and moved
                # on while attempt 0 was still running. Don't spend a second
                # retry (with its own backoff + possible Selenium fallback)
                # on work nothing is waiting for anymore — close out fast.
                break
            try:
                html_content = crawler.fetch_page(url, engine=engine, ignore_robots=ignore_robots)
                result["error_message"] = None
                break  # Success
            except PermissionError as pe:
                result = {"status": "skipped", "error_message": "Forbidden by robots.txt"}
                break
            except Exception as e:
                result["error_message"] = str(e)
                
                # Check if it is a non-retryable HTTP status code
                is_retryable = True
                # Check if exception has response attribute (indicating an HTTPError)
                response = getattr(e, "response", None)
                if response is not None:
                    status_code = getattr(response, "status_code", None)
                    if status_code in (404, 410, 401, 403):
                        is_retryable = False
                
                if is_retryable and attempt < max_retries - 1:
                    time.sleep(retry_delay)
                    retry_delay *= 2  # Double delay (4s, 8s)
                else:
                    result["status"] = "failed"
                    break
                    
        crawler.close()
        
        # 3. Analyze page content if fetch was successful
        if html_content:
            try:
                # Cloudflare/anti-bot challenge pages that pass fetch_page()'s
                # is_error_page() gate (which requires the literal word
                # "cloudflare" alongside specific signal phrases) can still be
                # a challenge interstitial -- live-caught on eurasiareview.com
                # and theshillongtimes.com, both stored as "matched" articles.
                # is_challenge_or_verification_page() uses broader markers
                # ("just a moment...", "verifying you are human", etc.) that
                # don't require "cloudflare" to co-occur, so check it here too
                # -- not just at discovery-frontier expansion time.
                if is_challenge_or_verification_page(html_content):
                    result["status"] = "skipped"
                    result["error_message"] = "Skipped: Cloudflare/anti-bot challenge page detected."
                    raise _ChallengePageDetected()

                effective_keyword = "" if keyword == "__config__" else keyword
                analysis = crawler.analyze_page(
                    html_content=html_content,
                    url=url,
                    keyword=effective_keyword,
                    match_type=match_type,
                    case_sensitive=case_sensitive,
                    exact_match=exact_match
                )

                # A 200 OK response that's really a JS-only shell (no
                # server-rendered article body -- confirmed live on
                # dvb.no's www.dvb.no mirror, ~1.4K chars of markdown-
                # wrapped boilerplate vs. ~7K for the real page through
                # CloakBrowser) never raises an exception, so the
                # HTTP->Selenium->CloakBrowser fallback chain in
                # Crawler.fetch_page() never triggers for it. Catch it here
                # instead -- but ONLY for domains already in
                # CLOAKBROWSER_SEED_DOMAINS (known candidates for this),
                # not every one of the 61 sources: cloakbrowser_service is a
                # single-threaded browser instance, and retrying every
                # legitimately-short article across all sources would
                # bottleneck the whole crawl for no benefit on domains that
                # already work fine over plain HTTP. A thin extraction gets
                # one retry through cloakbrowser_service's real browser, and
                # only replaces the original result if it actually found
                # substantially more content.
                _thin_min_chars = _env_int("KS_THIN_CONTENT_MIN_CHARS", 2000)
                if (
                    domain in CLOAKBROWSER_SEED_DOMAINS
                    and domain not in PDF_OCR_DOMAINS
                    and len(analysis.get("full_content") or "") < _thin_min_chars
                ):
                    try:
                        cloak_html = crawler._fetch_via_cloakbrowser(url)
                        cloak_analysis = crawler.analyze_page(
                            html_content=cloak_html,
                            url=url,
                            keyword=effective_keyword,
                            match_type=match_type,
                            case_sensitive=case_sensitive,
                            exact_match=exact_match,
                        )
                        if len(cloak_analysis.get("full_content") or "") > len(analysis.get("full_content") or ""):
                            print(f"[CloakBrowser] Thin content ({len(analysis.get('full_content') or '')} chars) "
                                  f"for {url} -- retried via cloakbrowser_service, got "
                                  f"{len(cloak_analysis.get('full_content') or '')} chars instead.")
                            analysis = cloak_analysis
                    except Exception as cloak_retry_err:
                        print(f"[CloakBrowser] Thin-content retry failed for {url}: {cloak_retry_err}")

                # PDF-OCR fallback (backend/pdf_ocr.py): mod.gov.np/
                # pri.gov.np/nepjol.info's real content is scanned PDFs, not
                # HTML article text -- confirmed live, mod.gov.np's actual
                # PDF link isn't even in the plain server HTML, only shown
                # once fetched through a real browser. Same "only replace if
                # it actually found more" guard as the CloakBrowser retry
                # above, and gated to PDF_OCR_DOMAINS only: OCR is far more
                # expensive (~60-90s/page on CPU) than a plain CloakBrowser
                # fetch, so running it speculatively on every thin page
                # across all 61 sources would be a serious cost with no
                # benefit to domains that simply don't have a PDF to find.
                if (domain in PDF_OCR_DOMAINS
                        and len(analysis.get("full_content") or "") < _thin_min_chars):
                    from backend.pdf_ocr import (
                        find_and_ocr_pdf,
                        build_synthetic_html,
                        is_likely_pdf_ocr_candidate,
                    )
                    if is_likely_pdf_ocr_candidate(url, domain):
                        try:
                            # Same 90-day (or --months N) recency cutoff the
                            # no-keyword-config gate below applies after the
                            # fact -- passing it in lets extract_pdf_text()
                            # skip OCR entirely for a PDF whose own metadata
                            # date is already out of window, instead of
                            # paying 60-250s only to have the result
                            # discarded a few lines later anyway. A listing
                            # page (pri.gov.np's /category/... publication
                            # pages host several PDFs directly, unlike a
                            # per-document /content/ page) gets a higher
                            # per-visit cap so more than one document can be
                            # found per page fetched.
                            _ocr_cutoff = (
                                datetime.now(timezone.utc) - timedelta(days=_no_keyword_max_age_days())
                                if is_no_keyword_config else None
                            )
                            _ocr_max_pdfs = 5 if "/category/" in url.lower() else 1
                            # Capped to 1 page here (extract_pdf_text's own
                            # default is 2) so a single job's worst case
                            # stays predictable (~100-140s incl. the
                            # CloakBrowser round-trip) -- with several crawl
                            # threads legitimately queueing for the one
                            # shared browser (busy_timeout=200 in
                            # pdf_ocr.py), a 2-page (~250s) job ahead in
                            # line could starve every waiter past its own
                            # patience budget. Confirmed live on pri.gov.np:
                            # every queued document lost its wait this way
                            # before this cap was added.
                            ocr_text, ocr_date, ocr_title = find_and_ocr_pdf(
                                url, already_fetched_html=html_content,
                                max_pdfs=_ocr_max_pdfs, min_date=_ocr_cutoff,
                                max_ocr_pages=1,
                            )
                            if ocr_text and len(ocr_text) > len(analysis.get("full_content") or ""):
                                ocr_analysis = crawler.analyze_page(
                                    html_content=build_synthetic_html(ocr_text, ocr_date, ocr_title),
                                    url=url,
                                    keyword=effective_keyword,
                                    match_type=match_type,
                                    case_sensitive=case_sensitive,
                                    exact_match=exact_match,
                                )
                                print(f"[PDF OCR] Thin content ({len(analysis.get('full_content') or '')} chars) "
                                      f"for {url} -- found and OCR'd a PDF, got "
                                      f"{len(ocr_text)} chars instead.")
                                analysis = ocr_analysis
                        except Exception as ocr_retry_err:
                            print(f"[PDF OCR] Retry failed for {url}: {ocr_retry_err}")

                # Issue 2b: boilerplate/widget content (a "Related Articles"
                # sidebar, a paywall gate, a "[...]"-truncated teaser) can
                # pass every check above -- fetch succeeds, it's not a
                # challenge page, it's long enough to clear the thin-content
                # retry threshold -- and still not be a real article body.
                # Checked against the FINAL `analysis` (after any
                # CloakBrowser/PDF-OCR thin-content retry above), not the
                # first pass, so a genuinely thin-but-fixable page isn't
                # rejected before it gets its retry.
                # A trailing "ALSO READ: <related title>..." teaser or a
                # decorative "···········" divider (the actual source of the
                # "content ends with ..." symptom -- the real article body
                # above it is complete, confirmed by direct inspection) gets
                # trimmed off the stored content here, before the boilerplate
                # gate below even runs.
                analysis["full_content"] = strip_trailing_boilerplate(analysis.get("full_content") or "")

                if not _looks_like_article_body(analysis.get("full_content") or ""):
                    result["status"] = "skipped"
                    result["error_message"] = "Skipped: Content looks like boilerplate/widget text, not a real article body."
                    raise _ChallengePageDetected()

                result.update(analysis)
                # If matched, status is "matched", else "skipped"
                result["status"] = "matched" if analysis["matched"] else "skipped"
                # Persist the genuinely-extracted publish date (NULL when
                # unverified) onto CrawledURL.published_date, distinct from
                # "discovered_at" which always falls back to crawl time.
                result["published_date"] = analysis.get("raw_pub_date")

                # Apply language filter
                if languages_filter and analysis.get("language"):
                    if analysis["language"] not in languages_filter:
                        result["status"] = "skipped"
                        result["error_message"] = f"Language '{analysis['language']}' not in filter."

                # Apply date range filters
                pub_date = analysis.get("discovered_at")
                if not pub_date or not isinstance(pub_date, datetime):
                    pub_date = extract_date_from_url(url)

                if is_no_keyword_config:
                    # `analysis["discovered_at"]` (== `pub_date` above) is a
                    # display-oriented field that ALWAYS contains a usable
                    # datetime — Crawler.analyze_page falls back to the
                    # crawl timestamp (i.e. "now") whenever no real publish
                    # date could be extracted from the page. Using it here
                    # made every undated page look like it was "published
                    # today", which trivially passes any 90-day cutoff —
                    # silently defeating the 3-month restriction for exactly
                    # the pages that most need it (config-scrape sites with
                    # no reliable date metadata). For this gate we must use
                    # the genuinely-extracted date only, which is None when
                    # nothing was actually found on the page.
                    verified_pub_date = analysis.get("raw_pub_date")
                    if not verified_pub_date or not isinstance(verified_pub_date, datetime):
                        verified_pub_date = extract_date_from_url(url)

                    if not verified_pub_date:
                        result["status"] = "skipped"
                        result["error_message"] = "Skipped: UNKNOWN_DATE - Unable to verify article publication date."
                        # Business rule: an unverifiable/too-old article must not be
                        # stored at all for a no-keyword config scrape — flag this
                        # row for deletion once the caller applies `result`.
                        result["_discard_not_store"] = True
                    else:
                        if verified_pub_date.tzinfo is None:
                            verified_pub_date = verified_pub_date.replace(tzinfo=timezone.utc)
                        from backend.date_filter import classify_publication_date
                        cls_code, is_acc, reason = classify_publication_date(verified_pub_date)
                        if not is_acc:
                            result["status"] = "skipped"
                            result["error_message"] = f"Skipped: {cls_code} - {reason}"
                            result["_discard_not_store"] = True
                        else:
                            result["status"] = "matched"
                        # Store the verified date so the DB row (and UI)
                        # reflect the article's real publish date instead of
                        # the crawl-time fallback, now that we have it.
                        pub_date = verified_pub_date
                        result["discovered_at"] = verified_pub_date
                        result["published_date"] = verified_pub_date


                if result["status"] == "matched" and pub_date and isinstance(pub_date, datetime):
                    # If pub_date is timezone-naive, make it timezone-aware to match date_range_start/end
                    if pub_date.tzinfo is None:
                        pub_date = pub_date.replace(tzinfo=timezone.utc)
                    
                    # Only filter by start date if the user explicitly set one.
                    # date_range_start=None means "no restriction" — do NOT default
                    # to a 90-day window, or genuinely matching older articles get
                    # silently downgraded to "skipped".
                    start_date = date_range_start
                    if start_date is not None:
                        if start_date.tzinfo is None:
                            start_date = start_date.replace(tzinfo=timezone.utc)
                        if pub_date < start_date:
                            result["status"] = "skipped"
                            result["error_message"] = "Page date before date_range_start."
                    if date_range_end:
                        end_date = date_range_end
                        if end_date.tzinfo is None:
                            end_date = end_date.replace(tzinfo=timezone.utc)
                        if pub_date > end_date:
                            result["status"] = "skipped"
                            result["error_message"] = "Page date after date_range_end."
            except _ChallengePageDetected:
                pass
            except Exception as e:
                result["status"] = "failed"
                result["error_message"] = f"Parsing Error: {str(e)}"

    finally:
        if db is not None:
            db.close()
        # Self-cleanup: whether or not the watchdog abandoned this task, it
        # ends here — drop it from the abandoned-set so that set doesn't grow
        # by one entry for every abandoned task for the life of the process.
        if shared_abandoned_urls_set is not None and shared_abandoned_lock is not None:
            with shared_abandoned_lock:
                shared_abandoned_urls_set.discard(url_id)
    return url_id, result

def run_direct_discovery(unique_raw_urls: List[str], query) -> Tuple[Dict[str, List[str]], Set[str]]:
    """
    Runs keyword-independent URL discovery (sitemap, feed, or link expansion)
    once per unique URL.
    Returns:
      - A dict mapping d_url -> List[discovered_urls]
      - A set of bare domains of the direct URLs
    """
    discovered_candidates = {}
    searched_domains = set()

    # Config-file scrape + no keyword => apply the 3-month recency filter at
    # discovery time; an explicit query.date_range_start (keyword searches
    # included) uses that same pre-download filtering instead of only being
    # applied after a full crawl. A plain keyword search with no date
    # filter set gets cutoff_date=None — i.e. unchanged behavior.
    cutoff_date = _active_recency_cutoff(query)
    sitemap_cap = _sitemap_max_urls()
    feed_cap = _feed_max_urls()

    # ── Host-level failure classification ────────────────────────────────
    # A domain (e.g. "chinadaily.com.cn") can span several distinct hosts
    # (cartoon.chinadaily.com.cn, news.chinadaily.com.cn, ...). Retiring an
    # entire host is a big hammer — a single URL like
    # "chinadaily.com.cn/life" returning a challenge or 404 must NOT take
    # down every other section of that host (Issue 2). A host is only
    # retired immediately when the failure is inherently host-wide (DNS
    # resolution never even reached the host, or the homepage/root itself —
    # or robots.txt for the whole host — is unreachable/blocked). Anything
    # else (per-path 403/404/challenge/timeout/captcha/etc.) only retires
    # the host once it has failed on enough DISTINCT, independent paths to
    # indicate the whole host — not just one section — is down.
    _HOST_FAIL_IMMEDIATE = {"dns_error"}
    _HOST_FAIL_THRESHOLD_REASONS = {
        "connection_error", "connect_timeout", "read_timeout", "403",
        "robots_forbidden", "cloudflare_challenge", "meta_refresh_challenge",
        "captcha", "login_required", "access_denied",
    }
    # Number of distinct, independent paths on a host that must fail before
    # the whole host is retired.
    _HOST_FAIL_THRESHOLD = 3

    def _host_key(u: str) -> str:
        try:
            h = urlparse(u).netloc.lower()
            return h[4:] if h.startswith("www.") else h
        except Exception:
            return ""

    def _is_homepage_url(u: str) -> bool:
        try:
            p = urlparse(u)
            return p.path in ("", "/") and not p.query
        except Exception:
            return False

    def _classify_host_failure(exc: Optional[BaseException] = None,
                                status_code: Optional[int] = None,
                                text: str = "") -> Optional[str]:
        """Maps a discovery-fetch failure to a host-level failure reason."""
        if isinstance(exc, PermissionError):
            return "robots_forbidden"
        if isinstance(exc, requests.exceptions.ConnectTimeout):
            return "connect_timeout"
        if isinstance(exc, requests.exceptions.ReadTimeout):
            return "read_timeout"
        if isinstance(exc, requests.exceptions.ConnectionError):
            msg = str(exc).lower()
            if "name or service not known" in msg or "nodename nor servname" in msg \
                    or "getaddrinfo failed" in msg or "temporary failure in name resolution" in msg:
                return "dns_error"
            return "connection_error"
        if status_code == 403:
            return "403"
        tl = (text or "").lower()
        if "cloudflare" in tl:
            return "cloudflare_challenge"
        if "meta-refresh" in tl or "meta_refresh" in tl:
            return "meta_refresh_challenge"
        if "captcha" in tl:
            return "captcha"
        if "login" in tl and ("required" in tl or "sign in" in tl or "log in" in tl):
            return "login_required"
        if "access denied" in tl or "permission denied" in tl:
            return "access_denied"
        return None


    def _discover_single(d_url: str) -> Tuple[str, List[str], Optional[str]]:
        _worker_t0 = time.time()
        result = _discover_single_impl(d_url)
        print(f"[DiscoveryTiming] Worker completed ...... {time.time() - _worker_t0:.1f}s ({d_url})")
        return result

    def _discover_single_impl(d_url: str) -> Tuple[str, List[str], Optional[str]]:
        if is_job_stopped(query.id):
            return d_url, [], None

        if not (d_url.startswith("http://") or d_url.startswith("https://")):
            return d_url, [], None

        parsed = urlparse(d_url)
        path = parsed.path.lower()

        # Get bare domain
        od = parsed.netloc.lower()
        domain = od[4:] if od.startswith("www.") else od

        # Sitemap check
        if path.endswith(".xml") or "sitemap" in path:
            try:
                from backend.sitemap_discovery import discover_from_sitemap
                if is_job_stopped(query.id):
                    return d_url, [], domain
                print(f"[Discovery] Using sitemap... ({d_url})")
                urls = discover_from_sitemap(d_url, max_urls=sitemap_cap, cutoff_date=cutoff_date, allowed_domain=domain)
                print(f"[Discovery] Sitemap found {len(urls)} URLs (within recency window): {d_url}")
                return d_url, urls, domain
            except Exception as e:
                print(f"[Discovery] Sitemap failed for {d_url}: {e}")
                return d_url, [d_url], domain

        # Feed check
        elif "rss" in path or "feed" in path or "atom" in path or path.endswith("/feed") or path.endswith("/feed/"):
            try:
                from backend.sitemap_discovery import discover_from_feeds
                if is_job_stopped(query.id):
                    return d_url, [], domain
                urls = discover_from_feeds(d_url, max_urls=feed_cap, cutoff_date=cutoff_date, allowed_domain=domain)
                print(f"[FeedDiscovery] Found {len(urls)} URLs for feed: {d_url}")
                return d_url, urls, domain
            except Exception as e:
                print(f"[FeedDiscovery] Failed for {d_url}: {e}")
                return d_url, [d_url], domain

        # Regular URL -> full-site discovery: sitemap first, then (whether or
        # not a sitemap existed) multi-level crawling of HTML sitemap pages,
        # category pages, archive pages, pagination, and internal article
        # links, continuing until the frontier is naturally exhausted.
        #
        # Driven by the persistent Discovery Cache (Fix 2): known-good
        # listing sources from previous crawls seed the frontier directly
        # (instead of restarting from just the homepage), and every
        # page fetch outcome (success/failure) is written back to the cache
        # so future crawls refresh known pages and discover only NEW
        # articles rather than rediscovering the whole site every run.
        else:
            candidates = [d_url]
            seen_candidates = {d_url}

            # Per-crawl "failed discovery cache" (Fix 1, requirement 2): once
            # a discovery/listing page fails in THIS crawl it is never
            # retried or expanded again, no matter how many other pages
            # link to it.
            failed_discovery_urls: set = set()

            # Host-level failure tracking (Issue 3): stored alongside
            # failed_discovery_urls. Once a HOST (not just a single URL) is
            # confirmed unreachable/blocked, every further discovery URL on
            # that host is skipped immediately instead of retrying each
            # scheme/path variant individually. `host_failure_paths` tracks
            # the set of DISTINCT paths that have failed per host (Issue 2)
            # so one repeatedly-retried path can't masquerade as "multiple
            # independent path failures".
            failed_hosts: set = set()
            host_failure_paths: Dict[str, set] = {}

            def _record_host_failure(host: str, reason: Optional[str], url: str = "", is_homepage: bool = False):
                if not host or not reason or host in failed_hosts:
                    return

                # Host-wide by nature: DNS resolution never reached the host
                # at all, or it's the homepage/root itself — or robots.txt
                # for the whole host — that failed. These retire the host
                # immediately regardless of which specific reason fired.
                if reason in _HOST_FAIL_IMMEDIATE or is_homepage:
                    failed_hosts.add(host)
                    why = "homepage/root failed" if is_homepage else reason
                    print(f"[Discovery] Host marked unavailable ({why}) — skipping all further URLs on: {host}")
                    try:
                        discovery_cache.record_host_result(cache_db, domain, host, success=False)
                    except Exception:
                        pass
                    return

                if reason in _HOST_FAIL_THRESHOLD_REASONS:
                    try:
                        failed_path = urlparse(url).path or "/"
                    except Exception:
                        failed_path = url or reason
                    paths = host_failure_paths.setdefault(host, set())
                    paths.add(failed_path)
                    if len(paths) >= _HOST_FAIL_THRESHOLD:
                        failed_hosts.add(host)
                        print(f"[Discovery] Host marked unavailable (repeated failures across "
                              f"{len(paths)} independent paths, latest: {reason}) — skipping all further URLs on: {host}")
                        try:
                            discovery_cache.record_host_result(cache_db, domain, host, success=False)
                        except Exception:
                            pass
                    else:
                        print(f"[Discovery] Path-level failure ({reason}) on {host}{failed_path} "
                              f"({len(paths)}/{_HOST_FAIL_THRESHOLD} independent path(s) failed) — "
                              f"retiring only this URL, host stays available.")

            # Newly-discovered article URLs, batched and written to the
            # persistent Discovery Cache once discovery for this domain
            # finishes (Fix 2).
            newly_found_articles: set = set()

            cache_db = SessionLocal()
            try:
                known_articles = discovery_cache.get_known_article_urls(cache_db, domain)
                cached_sources = discovery_cache.get_active_listing_sources(cache_db, domain)
                pending_cached_articles = discovery_cache.get_pending_article_urls(cache_db, domain)
                known_healthy_hosts = discovery_cache.get_healthy_hosts(cache_db, domain)
                known_dead_hosts = discovery_cache.get_dead_hosts(cache_db, domain)
                hosts_due_for_revalidation = discovery_cache.get_hosts_due_for_revalidation(cache_db, domain)
            except Exception as cache_load_ex:
                print(f"[DiscoveryCache] Failed to load cache for {domain}: {cache_load_ex}")
                known_articles = set()
                cached_sources = []
                pending_cached_articles = []
                known_healthy_hosts = set()
                known_dead_hosts = set()
                hosts_due_for_revalidation = set()

            # Fix 1: host-aware discovery scheduler state. `healthy_hosts`
            # (primary domain + anything previously/already proven
            # productive) is explored eagerly; unknown hosts are explored
            # but deprioritized; hosts in `failed_hosts` are never fetched
            # at all. Dead hosts due for revalidation get one more try this
            # crawl (Fix 3) instead of being permanently blacklisted.
            healthy_hosts: set = set(known_healthy_hosts) | {domain}
            # Never pre-fail this run's own primary seed domain -- a fresh
            # run explicitly targeting e.g. bdnews24.com must always get a
            # real shot at it, not be silently excluded for up to 14 days
            # just because a prior run cached it as "dead". Also force
            # revalidation regardless of that 14-day window for any
            # botasaurus-routed host: those domains are known to have a
            # narrow, flaky success path (a single shared browser instance,
            # a real interactive challenge), so a stale "dead" verdict is
            # far more likely to be wrong/outdated than for an ordinary host.
            from backend.botasaurus_routing import is_botasaurus_routed
            _force_revalidate_hosts = {
                h for h in known_dead_hosts if is_botasaurus_routed(h)
            }
            failed_hosts |= (
                known_dead_hosts
                - set(hosts_due_for_revalidation)
                - {domain}
                - _force_revalidate_hosts
            )
            if known_dead_hosts:
                print(f"[Discovery] {len(known_dead_hosts - set(hosts_due_for_revalidation) - {domain} - _force_revalidate_hosts)} known-dead host(s) "
                      f"for {domain} skipped from the start"
                      + (f"; {len(hosts_due_for_revalidation)} due for revalidation this run." if hosts_due_for_revalidation else "."))

            # Issue 1c: distinct NEW hosts admitted this discovery pass for
            # this seed domain. The primary domain and anything already in
            # `healthy_hosts` are always allowed (checked first, below) and
            # never counted against this cap -- it only limits how many
            # brand-new, unproven subdomains get onboarded beyond that.
            _onboarded_hosts: set = set()

            def _should_explore_new_host(host: str) -> bool:
                """Fix 2: gate on whether a newly-discovered host is worth
                visiting at all. Never called for the primary domain (always
                explored) or hosts already in `failed_hosts` (already
                filtered before this is reached)."""
                if host in healthy_hosts:
                    return True
                prefix = host.split(".", 1)[0] if "." in host else host
                if prefix in _NON_CONTENT_SUBDOMAIN_PREFIXES:
                    # A subdomain like cartoon.example.com / js.example.com —
                    # skip it outright, no request spent proving it's empty.
                    failed_hosts.add(host)
                    print(f"[Discovery] Skipping non-content subdomain (never explored): {host}")
                    return False
                if host not in _onboarded_hosts and len(_onboarded_hosts) >= _max_hosts_per_domain():
                    print(f"[Discovery] Reached the {_max_hosts_per_domain()}-host cap for "
                          f"{domain} — not onboarding new host: {host}")
                    return False
                _onboarded_hosts.add(host)
                return True  # unknown but plausible — allowed, just deprioritized

            def _host_tier(host: str) -> int:
                """Fix 1/5: primary domain and proven-healthy hosts are
                explored first; unknown/unproven hosts are explored last
                (but still explored) so they never delay productive work."""
                if host == domain or host in healthy_hosts:
                    return 0
                return 1

            def _add_candidate(u: str) -> bool:
                """Adds u only if same-domain, not-seen, not a static asset,
                not a non-news page (login/register/member/account/
                subscribe/subscription/forum/bbs/profile/admin/search/tag/
                rss/feed/captcha/etc.), not a previously-failed discovery
                source, and not an article already known-good from a prior
                crawl (persistent cache — only NEW articles are added)."""
                # Strip the URL fragment first -- it's never sent to the
                # server and never changes which resource is fetched, so
                # ".../post/#" and ".../post/#content" are the same page.
                # Without this they pass every dedup check below as
                # "different" URLs and both get crawled/extracted in full.
                # Live-caught on freebalochistan.com: most of its listing
                # links carry a same-page anchor, roughly doubling real
                # crawl work for zero new articles.
                u = u.split("#", 1)[0]
                if u in seen_candidates:
                    return False
                if not _is_valid_discovery_url(u):
                    return False
                if not is_same_domain(u, domain):
                    return False
                if is_non_news_url(u):
                    return False
                if u in failed_discovery_urls:
                    return False
                if u in known_articles and u != d_url:
                    # Already discovered and successfully crawled in a
                    # previous run — skip rediscovering it; the persistent
                    # cache means "crawl only new articles".
                    return False
                candidates.append(u)
                seen_candidates.add(u)
                return True

            # Seed candidates from any article URLs a PREVIOUS run's
            # background sitemap/feed discovery found but never actually
            # crawled (discovered after that run's own time budget expired,
            # so bulk_record_articles() cached them for "next crawl" without
            # this run existing yet to consume them). Without this, that
            # background path was write-only -- confirmed live on dvb.no,
            # where a slow sitemap check found 858 real articles that then
            # sat cached and unused across three separate crawls in a row.
            if pending_cached_articles:
                # Cap how many pending-cache candidates a single run seeds --
                # without this, a domain whose DiscoveryCache has accumulated
                # a huge backlog (confirmed live on chinadaily.com.cn: 24,496
                # pending candidates after repeated test runs) spends its
                # entire time budget pre-filtering/skipping that backlog and
                # never gets to actually re-fetch the live homepage/listing
                # pages for genuinely new content -- the exact opposite of
                # this seeding's intent. A bounded sample still gives the
                # intended "head start on known-but-uncrawled articles"
                # benefit without letting backlog size alone cause a TIMEOUT.
                _pending_cap = _max_pending_cache_seed()
                # Cheap pre-filter: drop anything whose URL itself carries a
                # parseable date clearly outside the recency window BEFORE
                # taking the capped slice, so the budget isn't spent on
                # obviously-stale URLs when get_pending_article_urls() (now
                # newest-discovered-first) still has plenty of undropped
                # backlog ahead of them. A URL with no determinable date is
                # always kept -- this is only a cheap pre-filter, the
                # per-page fetch+analyze step already has its own real date
                # check for the undated case.
                _pending_all = list(pending_cached_articles)
                if cutoff_date is not None:
                    _pending_prefiltered = []
                    for u in _pending_all:
                        _u_date = extract_date_from_url(u)
                        if _u_date is not None:
                            if _u_date.tzinfo is None:
                                _u_date = _u_date.replace(tzinfo=timezone.utc)
                            if _u_date < cutoff_date:
                                continue
                        _pending_prefiltered.append(u)
                    _pending_all = _pending_prefiltered
                _pending_list = _pending_all[:_pending_cap]
                _seeded_from_cache = sum(1 for u in _pending_list if _add_candidate(u))
                if _seeded_from_cache:
                    _total_pending = len(pending_cached_articles)
                    _capped_note = f" (capped from {_total_pending} pending)" if _total_pending > _pending_cap else ""
                    print(f"[Discovery] Seeded {_seeded_from_cache} article candidate(s) for {domain} "
                          f"from a previous run's background discovery cache{_capped_note}.")

            if domain in PDF_OCR_SEED_URLS:
                _pdf_seeded = sum(1 for u in PDF_OCR_SEED_URLS[domain] if _add_candidate(u))
                if _pdf_seeded:
                    print(f"[Discovery] Force-seeded {_pdf_seeded} known publication-listing "
                          f"candidate(s) for {domain} (PDF_OCR_SEED_URLS).")

            # 1. Try the site's sitemap first (via robots.txt declaration or common
            #    guessed paths). Strictly domain-isolated.
            #
            # Fix 4/9: bounded by KS_MAX_SITEMAP_DISCOVERY_SECONDS. Sitemap
            # discovery runs in its own worker thread so a slow/huge sitemap
            # index can never block this domain's homepage/category
            # discovery (or article crawling) past the configured budget —
            # if it's still running when the budget expires we simply stop
            # waiting and move on; the thread finishes on its own and its
            # results are merged into the persistent Discovery Cache in the
            # background for the next crawl.
            sitemap_had_results = False
            _sitemap_budget = _max_sitemap_discovery_seconds()
            _sitemap_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="SitemapBudget")
            _sitemap_future = None
            try:
                if not is_job_stopped(query.id):
                    from backend.sitemap_discovery import discover_from_sitemap
                    print(f"[Discovery] Using sitemap... ({d_url})")
                    _sitemap_future = _sitemap_pool.submit(
                        discover_from_sitemap, d_url, sitemap_cap, cutoff_date, domain
                    )
                    try:
                        sitemap_urls = _sitemap_future.result(timeout=_sitemap_budget)
                        for su in sitemap_urls:
                            if _add_candidate(su):
                                newly_found_articles.add(su)
                        if sitemap_urls:
                            sitemap_had_results = True
                            print(f"[Discovery] Sitemap found {len(sitemap_urls)} URLs: {d_url}")
                        else:
                            print(f"[Discovery] No sitemap found for {d_url} — falling back to full multi-level crawl.")
                    except FuturesTimeoutError:
                        print(f"[Discovery] Sitemap discovery exceeded {_sitemap_budget:.0f}s budget for "
                              f"{d_url} — continuing with homepage/category discovery immediately. "
                              f"The sitemap check keeps running in the background and will be cached "
                              f"for the next crawl if it eventually finds anything.")

                        def _finish_sitemap_in_background(fut=_sitemap_future, domain=domain, d_url=d_url):
                            try:
                                late_urls = fut.result()
                            except Exception as bg_ex:
                                print(f"[Discovery] Background sitemap discovery failed for {d_url}: {bg_ex}")
                                return
                            if late_urls:
                                bg_db = SessionLocal()
                                try:
                                    discovery_cache.bulk_record_articles(bg_db, domain, late_urls)
                                finally:
                                    bg_db.close()
                                print(f"[Discovery] Background sitemap discovery finished late "
                                      f"({len(late_urls)} urls) for {d_url}; cached for next crawl.")

                        threading.Thread(target=_finish_sitemap_in_background, daemon=True,
                                          name=f"SitemapBG-{domain}").start()
            except Exception as ex:
                print(f"[Discovery] Sitemap discovery failed for {d_url}: {ex}")
            finally:
                # Never block on the sitemap thread here — it either already
                # finished (fast path) or is left running in the background
                # (timeout path, handled above).
                _sitemap_pool.shutdown(wait=False)

            # 1.5. CloakBrowser seed: for domains already known to block
            # plain-HTTP discovery entirely (CLOAKBROWSER_SEED_DOMAINS),
            # fetch the homepage + common sitemap paths through
            # cloakbrowser_service's stealth-Chromium browser instead of
            # relying on the multi-level crawl below to (re-)discover that
            # it's blocked. A no-op for every other domain.
            cloakbrowser_seed_succeeded = False
            if domain in CLOAKBROWSER_SEED_DOMAINS and not is_job_stopped(query.id):
                try:
                    seed_links = _cloakbrowser_seed_links(d_url, domain)
                except Exception as e:
                    seed_links = []
                    print(f"[CloakBrowserSeed] Unexpected error for {domain}: {e}")
                cloakbrowser_seed_succeeded = bool(seed_links)
                for su in seed_links:
                    if _add_candidate(su) and is_news_article_url(su):
                        newly_found_articles.add(su)

            # 1.6. Botasaurus seed: same idea as the CloakBrowser seed just
            # above, for the narrower set of domains with a genuine
            # interactive Cloudflare Turnstile challenge that specifically
            # requires botasaurus_service (config/botasaurus_routed_domains.json)
            # -- see crawler.py's _fetch_http() and CLAUDE.md's
            # "botasaurus_service" section. Without this, only the bare
            # homepage seed URL itself ever gets discovered for these
            # domains (confirmed live 2026-08-25).
            botasaurus_seed_succeeded = False
            if not is_job_stopped(query.id):
                try:
                    from backend.botasaurus_routing import is_botasaurus_routed
                    if is_botasaurus_routed(d_url):
                        seed_links = _botasaurus_seed_links(d_url, domain)
                        botasaurus_seed_succeeded = bool(seed_links)
                        for su in seed_links:
                            if _add_candidate(su) and is_news_article_url(su):
                                newly_found_articles.add(su)
                except Exception as e:
                    print(f"[BotasaurusSeed] Unexpected error for {domain}: {e}")

            # RSS/Atom feeds are optional and must NEVER block discovery
            # (Fix 2). Kick feed discovery off in a fully background thread
            # right away; if it finishes in time it's just a cache warm-up
            # for future crawls, and if it's still running once article
            # crawling has started, newly-found URLs are appended to the
            # Discovery Cache as soon as they're found (Fix 5/6) so the next
            # scheduled crawl of this domain picks them up without ever
            # having delayed this one.
            def _run_feed_discovery_background(d_url=d_url, domain=domain, cutoff_date=cutoff_date, feed_cap=feed_cap):
                try:
                    from backend.sitemap_discovery import discover_from_feeds
                    feed_urls = discover_from_feeds(d_url, max_urls=feed_cap, cutoff_date=cutoff_date, allowed_domain=domain)
                    bg_db = SessionLocal()
                    try:
                        if feed_urls:
                            discovery_cache.bulk_record_articles(bg_db, domain, feed_urls)
                        discovery_cache.record_feed_yield(bg_db, domain, d_url, len(feed_urls))
                    finally:
                        bg_db.close()
                    if feed_urls:
                        print(f"[FeedDiscovery] Background feed discovery found {len(feed_urls)} urls for "
                              f"{domain}; cached for the crawl queue.")
                except Exception as feed_ex:
                    print(f"[FeedDiscovery] Background feed discovery failed for {domain}: {feed_ex}")

            threading.Thread(target=_run_feed_discovery_background, daemon=True,
                              name=f"FeedBG-{domain}").start()

            # 2. Multi-level crawl: HTML sitemap / category / archive / pagination
            #    pages are followed (not just the homepage) so discovery continues
            #    until it naturally runs out of new listing pages to visit, instead
            #    of stopping after a single homepage link-expansion pass. This runs
            #    even when a sitemap WAS found, since it also picks up
            #    homepage-featured links a sitemap might miss or lag on.
            print(f"[Discovery] Using crawler... (multi-level discovery for {d_url})")
            local_crawler = Crawler(proxy_url=getattr(query, 'proxy_url', None))
            try:
                _link_limit = _homepage_link_limit()
                max_depth = _discovery_max_depth()
                max_pages = _discovery_max_pages()
                # Pre-download date pre-filter cutoff (None = no restriction,
                # never skip on date grounds).
                _recency_cutoff = _active_recency_cutoff(query)

                # Priority frontier of *listing*-type pages: (priority, seq,
                # url, depth), ordered so discovery is driven primarily by
                # live pages in this order: Homepage -> current category
                # pages -> HTML sitemap -> Archive pages -> Pagination ->
                # Article pages. Heap-ordered (lower priority pops first);
                # `seq` breaks ties in discovery order. Article links are
                # added straight to candidates without being queued for
                # expansion.
                _seq = itertools.count()
                frontier: list = []

                def _push(url: str, depth: int, page_type: str):
                    tier = _host_tier(_host_key(url))
                    heapq.heappush(frontier, (tier, PAGE_TYPE_PRIORITY.get(page_type, 5), next(_seq), url, depth))

                def _pop():
                    _tier, _prio, _, url, depth = heapq.heappop(frontier)
                    return url, depth

                def _frontier_min_tier() -> Optional[int]:
                    return frontier[0][0] if frontier else None

                visited_pages: set = {d_url}
                _push(d_url, 0, "homepage")

                # Seed the frontier with known-good listing sources from the
                # persistent Discovery Cache — but only ones that are
                # actually worth re-fetching this run. A cached listing page
                # checked within the refresh window is trusted as-is and
                # skipped entirely (not re-fetched, not re-expanded, not
                # re-enqueued); only the homepage (always) and stale/never-
                # checked cached pages are pushed onto the frontier. This is
                # what makes a repeat crawl discover only NEW listing pages
                # instead of rebuilding almost the entire frontier every run.
                _refresh_cutoff = datetime.now(timezone.utc) - timedelta(seconds=_listing_refresh_window_seconds())
                _reused_from_cache = 0
                for cached_row in cached_sources:
                    c_url = cached_row.url
                    if c_url in visited_pages or c_url in failed_discovery_urls:
                        continue
                    last_checked = cached_row.last_checked_at
                    # SQLite's DateTime(timezone=True) returns a naive
                    # datetime on read-back (PostgreSQL doesn't have this
                    # problem) -- comparing it against the aware
                    # _refresh_cutoff below raises TypeError. Same
                    # naive-to-aware guard used elsewhere for this documented
                    # bug class; live-caught here via dvb.no's repeat crawl,
                    # which crashed multi-level discovery outright.
                    if last_checked is not None and last_checked.tzinfo is None:
                        last_checked = last_checked.replace(tzinfo=timezone.utc)
                    is_stale = last_checked is None or last_checked < _refresh_cutoff
                    visited_pages.add(c_url)
                    if cached_row.page_type != "homepage" and not is_stale:
                        # Recently verified — reuse the cached page/article
                        # relationship without spending a request on it again.
                        _reused_from_cache += 1
                        continue
                    _push(c_url, 1, cached_row.page_type or classify_page_type(c_url))

                if _reused_from_cache:
                    print(f"[Discovery] Reusing {_reused_from_cache} recently-verified cached listing page(s) "
                          f"for {domain} without re-fetching (checked within "
                          f"{_listing_refresh_window_seconds()}s); only new/stale listing pages will be crawled.")

                pages_crawled = 0
                total_links_added = 0
                _crawl_t0 = time.time()
                _min_articles_before_stop = _discovery_min_articles_before_stop()
                _wave_concurrency = _frontier_concurrency()
                if _uses_single_slot_browser(d_url):
                    _wave_concurrency = min(_wave_concurrency, 2)
                _last_heartbeat = _crawl_t0

                def _fetch_one(page_url: str):
                    """Runs in a wave worker thread — network I/O only, no
                    shared-state mutation (that all happens back on the main
                    thread once the wave completes)."""
                    try:
                        html_text = local_crawler.fetch_page(
                            page_url, engine="fast",
                            ignore_robots=getattr(query, 'ignore_robots', False),
                            allow_selenium_fallback=False,
                            discovery=True,
                        )
                        return page_url, html_text, None, None
                    except requests.exceptions.HTTPError as http_err:
                        status_code = http_err.response.status_code if http_err.response is not None else None
                        return page_url, "", http_err, status_code
                    except RuntimeError as runtime_err:
                        # Raised by Crawler.fetch_page() when the fetched
                        # content itself looks like an error/block/challenge
                        # page (e.g. soft-404, Cloudflare block, access denied).
                        return page_url, "", runtime_err, None
                    except Exception as fetch_ex:
                        return page_url, "", fetch_ex, None

                # Fix 1/9: process the frontier in host-aware, concurrent
                # "waves" instead of one page at a time. Pages on different
                # hosts are fetched in parallel, so a dead/slow subdomain
                # times out alongside its wave-mates instead of serializing
                # 45s+91s+136s... behind every other host in the queue.
                while frontier:
                    if is_job_stopped(query.id):
                        break
                    if max_pages is not None and pages_crawled >= max_pages:
                        print(f"[Discovery] Reached KS_DISCOVERY_MAX_PAGES cap ({max_pages}) for {d_url}")
                        break

                    # Fix 4/6: stop discovery once productive work is done —
                    # if we already have enough article candidates and every
                    # remaining frontier entry is on an unproven/unknown
                    # host, further discovery is diminishing returns.
                    if (
                        len(newly_found_articles) >= _min_articles_before_stop
                        and _frontier_min_tier() is not None
                        and _frontier_min_tier() >= 1
                    ):
                        print(f"[Discovery] {len(newly_found_articles)} articles already found and only "
                              f"unproven/unknown-host pages remain ({len(frontier)} queued) — stopping "
                              f"discovery early for {d_url}.")
                        break

                    # Same idea, but for a large single-domain site whose own
                    # navigation never runs out of same-domain (tier 0)
                    # category/tag pages to queue -- the check above can
                    # never fire because the frontier's minimum tier never
                    # rises above 0, so discovery just keeps BFS-ing the
                    # site's internal structure well past the point of
                    # having plenty of real candidates, leaving no time
                    # budget left for the actual crawl/extraction phase.
                    # Confirmed live on chinadaily.com.cn: 1262 candidate
                    # articles found within 47s, discovery still running
                    # (and extraction never starting) until the 300s
                    # timeout. Only applied in recency-windowed (no-keyword
                    # config-scrape / full_dump) mode -- a real keyword
                    # search's "no caps" behavior (cutoff_date is None) is
                    # untouched, and the bar is a generous multiple of the
                    # normal threshold so a genuinely rich site isn't cut
                    # off the moment it clears the bare minimum.
                    if (
                        _recency_cutoff is not None
                        and len(newly_found_articles) >= _min_articles_before_stop * 5
                    ):
                        print(f"[Discovery] {len(newly_found_articles)} articles already found in "
                              f"recency-windowed mode (well past the {_min_articles_before_stop}-article "
                              f"minimum) — stopping discovery early for {d_url} regardless of remaining "
                              f"same-domain frontier entries ({len(frontier)} queued) so extraction gets "
                              f"a chance to run within the time budget.")
                        break

                    now = time.time()
                    if now - _last_heartbeat >= 45.0:
                        _last_heartbeat = now
                        _known_left = sum(1 for row in frontier if row[0] == 0)
                        _unknown_left = len(frontier) - _known_left
                        print(f"[Discovery Heartbeat] Multi-level crawl for {d_url}: "
                              f"{pages_crawled} pages visited, {len(newly_found_articles)} articles found, "
                              f"{_known_left} known-good page(s) and {_unknown_left} unproven/unknown-host "
                              f"page(s) still queued ({time.time() - _crawl_t0:.0f}s elapsed).")

                    # Assemble one wave: pop up to `_wave_concurrency` fetchable
                    # pages, applying host gating (Fix 2) before spending any
                    # request. Non-content subdomains and already-dead hosts
                    # are dropped here at zero cost.
                    batch: List[Tuple[str, int]] = []
                    while frontier and len(batch) < _wave_concurrency:
                        if max_pages is not None and pages_crawled + len(batch) >= max_pages:
                            break
                        page_url, depth = _pop()
                        if page_url in failed_discovery_urls:
                            continue  # Never retried within the same crawl (Fix 1, req. 1-2).
                        host = _host_key(page_url)
                        if host in failed_hosts:
                            failed_discovery_urls.add(page_url)
                            continue
                        if host != domain and host not in healthy_hosts and not _should_explore_new_host(host):
                            failed_discovery_urls.add(page_url)
                            continue
                        batch.append((page_url, depth))
                    if not batch:
                        continue  # frontier still has entries, just none fetchable this round

                    pages_crawled += len(batch)
                    _progress_update(query.id, sources_checked_delta=len(batch),
                                      sources_total=pages_crawled + len(frontier),
                                      candidate_urls=len(candidates))

                    depth_by_url = dict(batch)
                    with ThreadPoolExecutor(max_workers=len(batch), thread_name_prefix="DiscoveryWave") as wave_pool:
                        wave_results = list(wave_pool.map(lambda pu: _fetch_one(pu), [u for u, _ in batch]))

                    for page_url, html_text, fetch_exception, status_code in wave_results:
                        depth = depth_by_url[page_url]
                        host = _host_key(page_url)

                        if is_job_stopped(query.id):
                            break

                        if fetch_exception is not None:
                            reason = classify_invalid_discovery_reason(
                                status_code=status_code, error_text=str(fetch_exception)
                            ) or "other_error"
                            print(f"[Discovery] Invalid discovery source ({reason}) — retiring, will not retry/expand: {page_url}")
                            failed_discovery_urls.add(page_url)
                            _record_host_failure(
                                host,
                                _classify_host_failure(exc=fetch_exception, status_code=status_code,
                                                        text=str(fetch_exception)),
                                url=page_url,
                                # A CloakBrowser seed that already succeeded this
                                # run is direct proof the domain has real,
                                # fetchable content -- a single transient
                                # homepage-fetch failure afterward (rate limit,
                                # one-off timeout) must not instantly blacklist
                                # the whole host and discard those candidates.
                                # Live-caught on irrawaddy.com: CloakBrowser
                                # seeded 195 real article links, then the plain
                                # homepage fetch failed once and wiped out every
                                # one of them via instant host retirement.
                                is_homepage=_is_homepage_url(page_url) and not (cloakbrowser_seed_succeeded or botasaurus_seed_succeeded),
                            )
                            try:
                                discovery_cache.record_failure(
                                    cache_db, domain, page_url, reason,
                                    page_type=classify_page_type(page_url)
                                )
                            except Exception:
                                pass
                            continue

                        if not html_text:
                            continue

                        if is_challenge_or_verification_page(html_text):
                            sample_lower = html_text[:3000].lower()
                            reason = "cloudflare_challenge" if "cloudflare" in sample_lower else "captcha"
                            print(f"[Discovery] Skipping challenge/verification/captcha page ({reason}) — retiring: {page_url}")
                            failed_discovery_urls.add(page_url)
                            _record_host_failure(
                                host, reason, url=page_url,
                                is_homepage=_is_homepage_url(page_url) and not (cloakbrowser_seed_succeeded or botasaurus_seed_succeeded),
                            )
                            try:
                                discovery_cache.record_failure(
                                    cache_db, domain, page_url, reason,
                                    page_type=classify_page_type(page_url)
                                )
                            except Exception:
                                pass
                            continue

                        # Page is alive and valid — record success at both the
                        # page level and the host level (Fix 3) in the
                        # persistent Discovery Cache.
                        page_type = classify_page_type(page_url)
                        try:
                            discovery_cache.record_success(cache_db, domain, page_url, page_type=page_type)
                            discovery_cache.record_host_result(cache_db, domain, host, success=True)
                        except Exception:
                            pass
                        healthy_hosts.add(host)

                        soup = BeautifulSoup(html_text, "html.parser")
                        # Listing/category/archive page metadata (Requirement
                        # 1): try to pull per-article publish dates this page
                        # already exposes (JSON-LD teaser blocks) WITHOUT
                        # downloading any of the linked articles.
                        _listing_jsonld_dates = (
                            _extract_listing_page_jsonld_dates(soup) if _recency_cutoff is not None else {}
                        )
                        count = 0
                        for a in soup.find_all("a"):
                            if is_job_stopped(query.id):
                                break
                            if _link_limit is not None and count >= _link_limit:
                                break
                            href = a.get("href")
                            if not href:
                                continue
                            abs_url = urljoin(page_url, href.strip())
                            parsed_abs = urlparse(abs_url)
                            if parsed_abs.scheme not in ("http", "https"):
                                continue
                            if not is_same_domain(abs_url, domain):
                                continue
                            if abs_url in failed_discovery_urls:
                                continue

                            abs_url_type = classify_page_type(abs_url)
                            is_article_link = abs_url_type == "article" or is_news_article_url(abs_url)

                            # Pre-download date pre-filter (Requirement 1-4):
                            # only ever acts on links already classified as
                            # articles, and only ever SKIPS when a date was
                            # confidently determined without downloading the
                            # article — from the URL path, or from listing-page
                            # metadata (JSON-LD / nearby <time> tag/attribute).
                            # An undated/uncertain link always falls through
                            # unchanged to the existing full-crawl date check.
                            if is_article_link and _recency_cutoff is not None:
                                _hint_date = extract_date_from_url(abs_url)
                                if _hint_date is None:
                                    _hint_date = _listing_jsonld_dates.get(abs_url)
                                if _hint_date is None:
                                    _hint_date = _extract_listing_anchor_date_hint(a)
                                if _hint_date is not None:
                                    if _hint_date.tzinfo is None:
                                        _hint_date = _hint_date.replace(tzinfo=timezone.utc)
                                    if _hint_date < _recency_cutoff:
                                        print(f"[Discovery] Skipping old article (pre-filter): {abs_url}")
                                        continue

                            added = _add_candidate(abs_url)
                            if added:
                                count += 1
                                total_links_added += 1

                            if added and is_article_link:
                                newly_found_articles.add(abs_url)

                            # Decide whether to keep expanding through this link:
                            # anything that doesn't look like a finished article
                            # page (category index, archive index, pagination,
                            # HTML sitemap page, tag page, etc.) is queued as a
                            # further listing page, up to max_depth hops from the
                            # seed — ordered live: primary domain -> healthy
                            # hosts -> unknown hosts, and within a host: category
                            # -> HTML sitemap -> archive -> pagination -> article
                            # (Fix 1/5). This is what lets discovery continue
                            # past the homepage into category/archive/pagination
                            # trees, driven by pages that are actually alive.
                            abs_host = _host_key(abs_url)
                            if (
                                added
                                and depth + 1 <= max_depth
                                and abs_url not in visited_pages
                                and abs_url not in failed_discovery_urls
                                and not is_article_link
                                and abs_host not in failed_hosts
                                and (abs_host == domain or abs_host in healthy_hosts or _should_explore_new_host(abs_host))
                            ):
                                visited_pages.add(abs_url)
                                _push(abs_url, depth + 1, abs_url_type)

                _crawl_elapsed = time.time() - _crawl_t0
                print(
                    f"[Discovery] Multi-level crawl visited {pages_crawled} listing pages "
                    f"({len(failed_discovery_urls)} retired as invalid, {len(failed_hosts)} host(s) marked unavailable), "
                    f"added {total_links_added} links; "
                    f"{len(candidates)} total URLs (sitemap + multi-level links) for: {d_url}"
                )
                print(f"[DiscoveryTiming] Crawler discovery ..... {_crawl_elapsed:.1f}s ({pages_crawled} pages) [{d_url}]")

                # Fix 2: persist newly-discovered article URLs so the NEXT
                # crawl of this domain can skip rediscovering them.
                try:
                    discovery_cache.bulk_record_articles(cache_db, domain, list(newly_found_articles))
                except Exception as cache_write_ex:
                    print(f"[DiscoveryCache] Failed to persist discovered articles for {domain}: {cache_write_ex}")
            except Exception as ex:
                print(f"[Discovery] Multi-level crawler discovery failed for {d_url}: {ex}")
            finally:
                cache_db.close()
                local_crawler.close()

            return d_url, candidates, domain

    # Concurrently run discovery for each direct URL (I/O bound)
    if unique_raw_urls:
        exp_pool = ThreadPoolExecutor(max_workers=min(16, len(unique_raw_urls)))
        futures = [exp_pool.submit(_discover_single, u) for u in unique_raw_urls]
        # NOTE: deliberately no on_progress hook here. The live "N/61 sites
        # done" counter is set once, upstream, in process_search_query()'s
        # adapter-dispatch loop -- which already gives every seed (adapter-
        # handled AND generic-fallback alike) one increment as its turn
        # finishes. Wiring a second, independent counter into this smaller
        # fallback-only batch (whatever's left after adapter dispatch) would
        # overwrite that already-complete sites_done/sites_total with a much
        # smaller total, making the UI's progress bar jump backward.
        results, _errors = run_discovery_pool(
            exp_pool, futures, query.id,
            label="Direct URL discovery (run_direct_discovery)",
        )
        for d_url, candidates, domain in results:
            discovered_candidates[d_url] = list(dict.fromkeys(candidates))
            if domain:
                searched_domains.add(domain)

    return discovered_candidates, searched_domains

def _process_single_keyword(
    search_id: int,
    kw: str,
    query,
    languages_filter,
    seen_content_hashes: set,
    seen_simhashes: list,
    seen_lock: threading.Lock,
    total_keyword_count: int,
    pre_discovered_candidates: Dict[str, List[str]] = None,
    pre_discovered_domains: Set[str] = None,
    discover_only: bool = False,
    crawl_only: bool = False,
    chinese_only: Optional[bool] = None,
    discovered_urls: Optional[List[str]] = None,
    mark_completed: bool = True,
) -> List[str]:
    """
    Processes a single keyword within a search job: discovers candidate URLs,
    crawls them, deduplicates results, and writes to DB.
    Designed to run concurrently with other keywords via ThreadPoolExecutor.
    """
    candidate_urls: List[str] = []
    db = SessionLocal()
    try:
        if _queue_stop_event.is_set() or is_job_stopped(search_id):
            return []

        kp_record = db.scalars(select(KeywordProgress).where(
            KeywordProgress.search_query_id == search_id,
            KeywordProgress.keyword == kw
        )).first()

        if kp_record and kp_record.status == "completed":
            print(f"Skipping completed keyword '{kw}' for search {search_id}")
            return []

        if kp_record:
            kp_record.status = "processing"
            kp_record.started_at = datetime.now(timezone.utc)
            kp_record.completed_at = None
            db.commit()

        # Parse domains_filter
        domains_include = []
        domains_exclude = []
        if query.domains_filter:
            try:
                df = json.loads(query.domains_filter)
                domains_include = [d.lower() for d in df.get("include", []) if d.strip()]
                domains_exclude = [d.lower() for d in df.get("exclude", []) if d.strip()]
            except Exception as e:
                print(f"Error parsing domains_filter: {e}")

        # ── Step 1: Gather candidate URLs ──
        candidate_urls = []
        if crawl_only and discovered_urls is not None:
            candidate_urls = list(dict.fromkeys(discovered_urls))
        elif query.source_type == "direct":
            searched_domains = set()
            if pre_discovered_candidates is not None:
                raw_direct_urls = list(pre_discovered_candidates.keys())
                searched_domains = set(pre_discovered_domains or [])
                
                # Check site-native search detection for each raw direct URL if keyword is active
                site_search_urls = []
                site_search_domains_to_skip_expansion = set()
                
                if kw.strip() and kw != "__config__":
                    def _check_site_search(d_url):
                        local_crawler = Crawler(proxy_url=query.proxy_url)
                        try:
                            _detector = SiteSearchDetector(local_crawler)
                            _ss_cutoff = _active_recency_cutoff(query)
                            print(f"[Discovery] Using native site search... ({d_url})")
                            _discovered = _detector.discover(
                                url=d_url, keyword=kw,
                                engine=query.engine, ignore_robots=query.ignore_robots,
                                cutoff_date=_ss_cutoff,
                            )
                            if _discovered:
                                print(f"[Discovery] Native site search (HTML form) succeeded — {len(_discovered)} URLs: {d_url}")
                                return d_url, _discovered

                            # Static HTML form not found — try a Selenium-driven
                            # detector that can operate JS search widgets (icons
                            # that open overlays, AJAX/React/Algolia-style search).
                            print(f"[Discovery] No static search form found — trying JS-driven site search... ({d_url})")
                            _discovered_js = _detector.discover_dynamic(url=d_url, keyword=kw, cutoff_date=_ss_cutoff)
                            if _discovered_js:
                                print(f"[Discovery] Native site search (JS-driven) succeeded — {len(_discovered_js)} URLs: {d_url}")
                                return d_url, _discovered_js

                            print(f"[Discovery] No usable native site search on {d_url} — will fall back to sitemap/crawler/DuckDuckGo.")
                        except Exception as ex:
                            print(f"[WARNING] Site-native search check failed for {d_url}: {ex}")
                        finally:
                            local_crawler.close()
                        return d_url, None

                    # Concurrently check site search
                    ss_pool = ThreadPoolExecutor(max_workers=min(8, len(raw_direct_urls) or 1))
                    ss_futures = [ss_pool.submit(_check_site_search, u) for u in raw_direct_urls]
                    from concurrent.futures import wait, FIRST_COMPLETED
                    pending = list(ss_futures)
                    try:
                        while pending:
                            if is_job_stopped(search_id):
                                for f in pending:
                                    f.cancel()
                                break
                            done, pending = wait(pending, timeout=1.0, return_when=FIRST_COMPLETED)
                            for fut in done:
                                try:
                                    d_url, discovered_urls = fut.result()
                                    if discovered_urls:
                                        site_search_urls.extend(discovered_urls)
                                        site_search_domains_to_skip_expansion.add(d_url)
                                except Exception as ex:
                                    print(f"[WARNING] Site search future failed: {ex}")
                    finally:
                        wait_on_shutdown = not is_job_stopped(search_id)
                        ss_pool.shutdown(wait=wait_on_shutdown)

                # Build candidate_urls list:
                for d_url in raw_direct_urls:
                    if d_url in site_search_domains_to_skip_expansion:
                        pass
                    else:
                        candidate_urls.extend(pre_discovered_candidates.get(d_url, [d_url]))

                # Add the site_search_urls
                candidate_urls.extend(site_search_urls)
                
            else:
                # Fallback implementation — for keyword searches this is the
                # primary path (process_search_query no longer pre-runs full
                # discovery when a keyword is active). For each raw direct
                # URL, resolve candidates in strict priority order:
                #   1. Native site search (static HTML form, then JS-driven).
                #   2. Search-engine fallback restricted to that domain.
                #   3. Full keyword-independent site discovery (sitemap/RSS/
                #      homepage/category/multi-level crawl) — ONLY if both
                #      1 and 2 failed for that URL, or no keyword is active.
                raw_direct_urls = [line.strip() for line in (query.direct_urls or "").split("\n") if line.strip()]
                unique_raw_urls = list(dict.fromkeys(raw_direct_urls))

                site_search_urls = []
                site_search_domains_to_skip_expansion = set()
                engine_fallback_urls = []
                engine_fallback_domains_to_skip_expansion = set()
                urls_needing_full_discovery = list(unique_raw_urls)

                if kw.strip() and kw != "__config__":
                    def _resolve_keyword_source(d_url):
                        # Step 1: native site search.
                        local_crawler = Crawler(proxy_url=query.proxy_url)
                        try:
                            _detector = SiteSearchDetector(local_crawler)
                            _ss_cutoff = _active_recency_cutoff(query)
                            print(f"[Discovery] Using native site search... ({d_url})")
                            _discovered = _detector.discover(
                                url=d_url, keyword=kw,
                                engine=query.engine, ignore_robots=query.ignore_robots,
                                cutoff_date=_ss_cutoff,
                            )
                            if _discovered:
                                print(f"[Discovery] Native site search (HTML form) succeeded — {len(_discovered)} URLs: {d_url}")
                                return d_url, "site_search", _discovered

                            print(f"[Discovery] No static search form found — trying JS-driven site search... ({d_url})")
                            _discovered_js = _detector.discover_dynamic(url=d_url, keyword=kw, cutoff_date=_ss_cutoff)
                            if _discovered_js:
                                print(f"[Discovery] Native site search (JS-driven) succeeded — {len(_discovered_js)} URLs: {d_url}")
                                return d_url, "site_search", _discovered_js

                            print(f"[Discovery] No usable native site search on {d_url} — trying search-engine fallback...")
                        except Exception as ex:
                            print(f"[WARNING] Site-native search check failed for {d_url}: {ex}")
                        finally:
                            local_crawler.close()

                        # Step 2: native search unavailable/failed — try the
                        # search-engine fallback restricted to this domain
                        # BEFORE ever falling back to full site discovery.
                        try:
                            domain = bare_domain(d_url)
                            _tor_proxies = None
                            try:
                                from backend.tor_router import TOR_REQUESTS_PROXIES, is_tor_proxy_url
                                if is_tor_proxy_url(query.proxy_url or ""):
                                    _tor_proxies = TOR_REQUESTS_PROXIES
                            except ImportError:
                                pass
                            print(f"[Discovery] Using search-engine fallback... (site:{domain} {kw})")
                            _engine_results = search_web(f"{kw} site:{domain}", max_results=_search_engine_max_results(), tor_proxies=_tor_proxies)
                            if _engine_results:
                                print(f"[Discovery] Search-engine fallback found {len(_engine_results)} URLs for '{domain}'")
                                return d_url, "search_engine", _engine_results
                            print(f"[Discovery] Search-engine fallback found 0 URLs for '{domain}' — falling back to full site discovery.")
                        except Exception as sex:
                            print(f"[WARNING] Search-engine fallback failed for {d_url}: {sex}")

                        return d_url, "full_discovery", None

                    urls_needing_full_discovery = []
                    rs_pool = ThreadPoolExecutor(max_workers=min(8, len(unique_raw_urls) or 1))
                    rs_futures = [rs_pool.submit(_resolve_keyword_source, u) for u in unique_raw_urls]
                    from concurrent.futures import wait, FIRST_COMPLETED
                    pending = list(rs_futures)
                    try:
                        while pending:
                            if is_job_stopped(search_id):
                                for f in pending:
                                    f.cancel()
                                break
                            done, pending = wait(pending, timeout=1.0, return_when=FIRST_COMPLETED)
                            for fut in done:
                                try:
                                    d_url, source, discovered = fut.result()
                                    if source == "site_search" and discovered:
                                        site_search_urls.extend(discovered)
                                        site_search_domains_to_skip_expansion.add(d_url)
                                    elif source == "search_engine" and discovered:
                                        engine_fallback_urls.extend(discovered)
                                        engine_fallback_domains_to_skip_expansion.add(d_url)
                                    else:
                                        urls_needing_full_discovery.append(d_url)
                                except Exception as ex:
                                    print(f"[WARNING] Keyword source resolution future failed: {ex}")
                    finally:
                        wait_on_shutdown = not is_job_stopped(search_id)
                        rs_pool.shutdown(wait=wait_on_shutdown)

                # Step 3: full keyword-independent site discovery — only for
                # URLs with no active keyword, or where both native search
                # and the search-engine fallback failed above.
                temp_candidates = {}
                if urls_needing_full_discovery:
                    print(f"[Discovery] Running full-site discovery for {len(urls_needing_full_discovery)} URL(s) "
                          f"(native search & search-engine fallback unavailable or exhausted)...")
                    temp_candidates, _ = run_direct_discovery(urls_needing_full_discovery, query)

                for d_url in unique_raw_urls:
                    if (d_url in site_search_domains_to_skip_expansion
                            or d_url in engine_fallback_domains_to_skip_expansion):
                        continue
                    candidate_urls.extend(temp_candidates.get(d_url, [d_url]))
                candidate_urls.extend(site_search_urls)
                candidate_urls.extend(engine_fallback_urls)

            candidate_urls = list(dict.fromkeys(candidate_urls))
            candidate_urls = filter_candidate_urls(candidate_urls)

        elif query.source_type == "sitemap":
            base_url = (query.direct_urls or "").strip().splitlines()[0].strip()
            if pre_discovered_candidates is not None and base_url in pre_discovered_candidates:
                candidate_urls = pre_discovered_candidates[base_url]
            else:
                from backend.sitemap_discovery import discover_from_sitemap
                _cutoff = _active_recency_cutoff(query)
                candidate_urls = list(dict.fromkeys(
                    discover_from_sitemap(base_url, max_urls=_sitemap_max_urls(), cutoff_date=_cutoff, allowed_domain=bare_domain(base_url))
                ))
        elif query.source_type == "feed":
            base_url = (query.direct_urls or "").strip().splitlines()[0].strip()
            if pre_discovered_candidates is not None and base_url in pre_discovered_candidates:
                candidate_urls = pre_discovered_candidates[base_url]
            else:
                from backend.sitemap_discovery import discover_from_feeds
                _cutoff = _active_recency_cutoff(query)
                candidate_urls = list(dict.fromkeys(
                    discover_from_feeds(base_url, max_urls=_feed_max_urls(), cutoff_date=_cutoff, allowed_domain=bare_domain(base_url))
                ))
        else:
            if kw == "__config__":
                candidate_urls = []
            else:
                search_query = kw
                if domains_include:
                    if len(domains_include) == 1:
                        search_query = f"{kw} site:{domains_include[0]}"
                    else:
                        search_query = f"{kw} (" + " OR ".join(f"site:{d}" for d in domains_include) + ")"
                # Resolve tor_proxies: inject when job's proxy_url is the Tor SOCKS5 address
                _tor_proxies = None
                try:
                    from backend.tor_router import TOR_REQUESTS_PROXIES, is_tor_proxy_url
                    if is_tor_proxy_url(query.proxy_url or ""):
                        _tor_proxies = TOR_REQUESTS_PROXIES
                except ImportError:
                    pass
                candidate_urls = search_web(search_query, max_results=_search_engine_max_results(), tor_proxies=_tor_proxies)

        # User-supplied include/exclude domain filters — strict subdomain-aware
        # matching (NOT a bare str.endswith(), which would wrongly let
        # "fakechinadaily.com.cn" match an include filter of "chinadaily.com.cn").
        if domains_include:
            candidate_urls = [u for u in candidate_urls if is_same_domain_any(u, domains_include)]
        if domains_exclude:
            candidate_urls = [u for u in candidate_urls if not is_same_domain_any(u, domains_exclude)]

        # ── Strict domain isolation (always enforced, independent of
        # domains_filter) ────────────────────────────────────────────────────
        # For direct/sitemap/feed source types, the site(s) the user selected
        # in `direct_urls` are the ONLY domains that may ever enter the crawl
        # queue. This is a final, unconditional gate applied after every
        # discovery path (sitemap, feed, multi-level link expansion, native
        # site search, DuckDuckGo site-restricted fallback, DB/cache reuse) so
        # no discovery source — however it was reached — can leak another
        # site's URLs into this crawl.
        if query.source_type in ("direct", "sitemap", "feed"):
            seed_domains = {
                bare_domain(line.strip())
                for line in (query.direct_urls or "").split("\n")
                if line.strip()
            }
            seed_domains.discard("")
            if seed_domains:
                _before_isolation = len(candidate_urls)
                candidate_urls = [u for u in candidate_urls if is_same_domain_any(u, seed_domains)]
                _dropped_isolation = _before_isolation - len(candidate_urls)
                if _dropped_isolation:
                    print(f"[Domain Isolation] Dropped {_dropped_isolation} off-domain URL(s); "
                          f"only {sorted(seed_domains)} may enter the crawl queue for '{kw}'.")

        # Pre-download date pre-filter — final pass over the merged
        # candidate list (Requirement 1-5). discover_from_sitemap/
        # discover_from_feeds already drop anything whose <lastmod>/pubDate
        # proves it's too old at the source; the multi-level crawler now
        # also pre-filters article links using listing-page metadata (see
        # _extract_listing_page_jsonld_dates / _extract_listing_anchor_date_hint
        # above). This is the final safety-net pass that also catches
        # anything that reached this point another way (native site search
        # results, search-engine fallback results) but does carry a date in
        # the URL path itself (e.g. /2014/05/12/headline). Uses the same
        # cutoff as the rest of discovery (_active_recency_cutoff): the
        # no-keyword 3-month rule for a config-file scrape, or an explicit
        # date_range_start the user already set — never a new restriction
        # for a plain keyword search with no date filter. URLs with no
        # determinable date are always left for the page-level check after
        # crawl (never skipped on an uncertain/missing date).
        # Dedup before the recency filter below -- candidate_urls is merged
        # from several independent sources (cached listing-page reuse,
        # sitemap/feed discovery, pending-cache seed, live multi-level
        # crawl), and the same popular/pinned article can legitimately
        # appear on many different listing pages (e.g. a "most read"
        # sidebar widget shown on every category page). Without this, the
        # date-filter loop below re-processes and re-prints the same
        # handful of URLs once per listing page that happened to link them
        # -- confirmed live on chinadaily.com.cn: ~26 unique URLs generated
        # 15,000+ near-identical "Skipping old article" log lines (each one
        # a real, if cheap, iteration + print), burning most of a 280s
        # budget on pure redundant work before ever reaching new content.
        _before_dedup = len(candidate_urls)
        candidate_urls = list(dict.fromkeys(candidate_urls))
        if _before_dedup - len(candidate_urls) > 0:
            print(f"[Discovery] Deduped {_before_dedup - len(candidate_urls)} repeated candidate URL(s) "
                  f"(same article linked from multiple listing pages).")

        _cutoff = _active_recency_cutoff(query)
        if _cutoff is not None and candidate_urls:
            _kept = []
            _dropped = 0
            for u in candidate_urls:
                u_date = extract_date_from_url(u)
                if u_date is not None:
                    if u_date.tzinfo is None:
                        u_date = u_date.replace(tzinfo=timezone.utc)
                    if u_date < _cutoff:
                        print(f"[Discovery] Skipping old article (pre-filter): {u}")
                        _dropped += 1
                        continue
                _kept.append(u)
            candidate_urls = _kept
            if _dropped:
                print(f"[3-Month Filter] Discarded {_dropped} URL(s) older than the recency window before crawling.")

                # Candidate cap — configurable via KS_MAX_CANDIDATE_URLS; unset/None = unlimited.
                _max_candidates = _candidate_url_cap()
                if _max_candidates is not None and len(candidate_urls) > _max_candidates:
                    print(f"[Cap] Trimming {len(candidate_urls)} to {_max_candidates} for '{kw}'")
                    # Prioritize article-shaped URLs so a bounded cap keeps real
                    # articles over category/listing pages regardless of the order
                    # they happened to be discovered in.
                    _article_urls = [u for u in candidate_urls if is_news_article_url(u)]
                    _other_urls = [u for u in candidate_urls if not is_news_article_url(u)]
                    candidate_urls = (_article_urls + _other_urls)[:_max_candidates]

        if not candidate_urls:
            if not crawl_only and mark_completed:
                if kp_record:
                    kp_record.status = "completed"
                    kp_record.articles_found = 0
                    kp_record.completed_at = datetime.now(timezone.utc)
                    db.commit()
            return []

        # ── Step 2: Initialize DB records — bulk approach ───────────────────────────
        db_urls = []
        if crawl_only:
            if candidate_urls:
                # Retrieve ONLY rows that still need to be crawled. The discovery phase
                # (discover_only=True) already resolved every URL for this keyword: fresh
                # URLs were inserted as "pending", and URLs already known-good from a prior
                # run were inserted straight as "matched"/"skipped" (result_source =
                # "ALREADY_IN_DB") with their total_urls_matched increment already applied.
                # Without this status filter, those already-resolved rows would be re-fetched
                # here, re-crawled over the network for no reason, and — since the crawl
                # completion handler increments total_urls_matched again for any row that
                # ends up "matched" — counted a SECOND time, inflating "Matches Found" to
                # roughly double the number of distinct matched rows actually visible in the
                # results table.
                db_urls = db.scalars(select(CrawledURL).where(
                    CrawledURL.search_id == search_id,
                    CrawledURL.url.in_(candidate_urls),
                    CrawledURL.status == "pending"
                )).all()
        else:
            # Single query to find already-existing URLs for this search_id
            existing_records = {
                r.url: r for r in db.scalars(select(CrawledURL).where(
                    CrawledURL.search_id == search_id
                )).all()
            }

            # ── Cross-run duplicate lookup ──────────────────────────────────────
            # If a URL was already crawled successfully (matched/skipped/duplicate)
            # in ANY earlier search run, don't fetch it again — that would cost a
            # fresh network request and, if the site is flaky/blocking, could come
            # back as a misleading "failed" for an article we already have good
            # data for. Instead, reuse the prior result and label it "duplicate".
            urls_needing_lookup = [u for u in candidate_urls if u not in existing_records]
            prior_success_by_url = {}
            if urls_needing_lookup:
                prior_rows = db.scalars(select(CrawledURL).where(
                    CrawledURL.url.in_(urls_needing_lookup),
                    CrawledURL.search_id != search_id,
                    CrawledURL.status.in_(("matched", "skipped", "duplicate"))
                )).all()
                for r in prior_rows:
                    # A "skipped" row from is_news_article_url() rejecting the
                    # URL before it was ever fetched is not a real prior
                    # result to reuse -- unlike every other "skipped" reason
                    # (language filter, etc.), which does reflect an actual
                    # fetch+analyze attempt. Reusing it here is the same bug
                    # class as the DiscoveryCache record_success() issue:
                    # a URL that was never really crawled gets permanently
                    # treated as "already handled" across every future run,
                    # even after whatever caused the false rejection is fixed.
                    if r.status == "skipped" and any(
                        marker in (r.error_message or "") for marker in _NEVER_ACTUALLY_FETCHED_MARKERS
                    ):
                        continue
                    prev = prior_success_by_url.get(r.url)
                    if prev is None or (
                        r.discovered_at and prev.discovered_at and r.discovered_at > prev.discovered_at
                    ):
                        prior_success_by_url[r.url] = r

            new_records = []
            for url in candidate_urls:
                if url in existing_records:
                    existing = existing_records[url]
                    if existing.status in ("pending", "failed"):
                          db_urls.append(existing)
                else:
                    parsed = urlparse(url)
                    domain_val = parsed.netloc.lower()
                    if domain_val.startswith("www."):
                        domain_val = domain_val[4:]

                    prior = prior_success_by_url.get(url)
                    if prior is not None:
                        # Already known-good from a previous run — copy its
                        # data over and skip re-crawling entirely.
                        #
                        # `status` is the REAL processing outcome ("matched" or
                        # "skipped") and must never be replaced by anything that
                        # describes where the data came from. That provenance
                        # is tracked entirely separately, in `result_source`
                        # ("ALREADY_IN_DB" here vs "NEWLY_SCRAPED" for a fresh
                        # crawl). `is_duplicate` is intentionally left FALSE for
                        # this row: reusing a prior result for a URL that only
                        # appears once in this run's result set is not a
                        # duplicate — it's a single legitimate match sourced
                        # from the database. is_duplicate is reserved for
                        # genuine repeated/near-duplicate content detected
                        # within the current run (see the content-hash/simhash
                        # check further below).
                        prior_status = prior.status
                        if prior_status not in ("matched", "skipped"):
                            # Backward-compat: rows created before this fix
                            # had status hardcoded to "duplicate", losing the
                            # real matched/skipped distinction. Recover it
                            # heuristically from the copied match data.
                            has_keywords = bool(prior.matched_keywords) and prior.matched_keywords not in ("[]", "null")
                            prior_status = "matched" if (has_keywords or (prior.relevance_score or 0) > 0) else "skipped"

                        new_rec = CrawledURL(
                            search_id=search_id,
                            url=url,
                            domain=domain_val,
                            status=prior_status,
                            is_duplicate=False,
                            result_source="ALREADY_IN_DB",
                            # Preserved so the "was this skip a real
                            # is_news_article_url() false-negative" filter
                            # above can still detect it after N generations
                            # of reuse -- previously omitted here, so it was
                            # silently dropped to None on the very first
                            # reuse copy and every later reuse of THAT copy
                            # could never be identified as poisoned again.
                            error_message=prior.error_message,
                            title=prior.title,
                            snippet=prior.snippet,
                            occurrences=prior.occurrences,
                            found_in_title=prior.found_in_title,
                            found_in_description=prior.found_in_description,
                            found_in_body=prior.found_in_body,
                            found_in_url=prior.found_in_url,
                            language=prior.language,
                            relevance_score=prior.relevance_score,
                            description=prior.description,
                            full_content=None,  # Not re-storing full text for already-known articles (preserved in Postgres)
                            author=prior.author,
                            image_url=prior.image_url,
                            image_links=prior.image_links,
                            video_links=prior.video_links,
                            matched_keywords=prior.matched_keywords,
                            content_hash=prior.content_hash,
                            simhash=prior.simhash,
                            # Also missing until now -- same "reuse copy silently
                            # drops a field" bug as error_message above, just for
                            # date_coverage instead of the cache-poison filter.
                            # Live-caught on kachinnews.com: 267 reused rows with
                            # perfectly real content all showed published_date=
                            # None because every repeat crawl re-copied from a
                            # prior copy that had already lost it.
                            published_date=prior.published_date,
                            discovered_at=prior.discovered_at,
                        )
                        new_records.append(new_rec)
                        # Intentionally NOT appended to db_urls — no crawl_url_task for this one.
                    else:
                        new_rec = CrawledURL(
                            search_id=search_id,
                            url=url,
                            domain=domain_val,
                            status="pending"
                        )
                        new_records.append(new_rec)
                        db_urls.append(new_rec)

            if new_records:
                db.add_all(new_records)
                db.commit()
                # Reload to get DB-assigned IDs
                for r in new_records:
                    db.refresh(r)

            unique_urls_count = db.execute(select(func.count(CrawledURL.id)).where(CrawledURL.search_id == search_id)).scalar() or 0
            # Rows reused from a prior run (result_source == "ALREADY_IN_DB") still count as
            # crawled/matched for THIS run's stats — they're legitimate results, just sourced
            # from the database instead of a fresh fetch. "Matches Found" must include them.
            reused_count = sum(1 for r in new_records if r.result_source == "ALREADY_IN_DB")
            reused_matched_count = sum(1 for r in new_records if r.result_source == "ALREADY_IN_DB" and r.status == "matched")
            db.execute(
                update(SearchQuery)
                .where(SearchQuery.id == search_id)
                .values(
                    total_urls_found=unique_urls_count,
                    total_urls_crawled=SearchQuery.total_urls_crawled + reused_count,
                    total_urls_matched=SearchQuery.total_urls_matched + reused_matched_count,
                )
            )
            db.commit()
            if reused_count:
                print(f"[DB Reuse] {reused_count} URL(s) already existed in the database — reused prior results instead of re-crawling ({reused_matched_count} were genuine keyword matches).")
                if reused_matched_count:
                    _maybe_trigger_incremental_sync(search_id, newly_matched=reused_matched_count)

        if discover_only:
            return candidate_urls

        # ── Step 3: Crawl pool ──────────────────────────────────────────────────────
        # Filter URLs to crawl based on Chinese classification phase
        db_urls_to_crawl = []
        for db_url in db_urls:
            is_chinese = is_chinese_url(db_url.url)
            if chinese_only is not None:
                if chinese_only and not is_chinese:
                    continue
                if not chinese_only and is_chinese:
                    continue
            db_urls_to_crawl.append(db_url)

        if not db_urls_to_crawl:
            return candidate_urls

        import os as _os_w
        if query.engine == "fast":
            base_max = int(_os_w.environ.get("KS_FAST_WORKERS", "25"))
        elif query.engine == "lightpanda":
            base_max = int(_os_w.environ.get("KS_LIGHTPANDA_WORKERS", "10"))
        else:
            base_max = int(_os_w.environ.get("KS_SELENIUM_WORKERS", "4"))

        # Adaptive formula to prevent thread explosion (total threads capped ~150)
        url_workers = max(8, min(30, 150 // max(1, total_keyword_count)))
        max_workers = min(base_max, url_workers)

        # botasaurus_service (mizzima.com/bdnews24.com's only working fetch
        # path -- see backend/botasaurus_routing.py) serves ONE fetch at a
        # time by design (single persistent browser). Confirmed live
        # 2026-08-28: with the normal ~25-worker pool, 25 threads all raced
        # for that one slot at once, so almost all of them simply spent their
        # entire retry budget queued and still timed out -- not because
        # botasaurus/Turnstile failed, but because a serialized ~12s-per-
        # fetch resource mathematically cannot serve 25 concurrent callers
        # inside a 90s task budget. Capping the pool when any URL in this
        # batch needs botasaurus turns that into a real queue a handful of
        # workers can actually clear, instead of a stampede that starves
        # itself. Small workers count (not 1) so a couple of fetches can
        # still overlap the ~5s non-network parts of crawl_url_task.
        #
        # 2026-08-29: this used to collapse max_workers for the WHOLE batch
        # the instant ANY url needed a single-slot browser. In full-dump mode
        # there's exactly one keyword, so db_urls_to_crawl is the entire batch
        # across all ~80+ domains for that phase -- with CLOAKBROWSER_SEED_DOMAINS
        # holding a dozen entries, that condition fired almost every run and
        # throttled every unrelated domain down to 3 workers too (an ~8x
        # slowdown applied indiscriminately). Confirmed live: starved
        # bdnews24.com (a normal, non-single-slot domain) of real crawl time.
        # Fix: partition into two pools instead of collapsing the one pool --
        # single-slot URLs get their own small executor, everything else
        # keeps the normal-sized one. Both executors' futures are merged into
        # the same `futures`/`pending` bookkeeping below, so nothing past
        # this point (progress tracking, DB writes, the watchdog, shutdown)
        # needs to know there are two pools.
        _single_slot_urls = []
        _normal_urls = []
        for _du in db_urls_to_crawl:
            try:
                _is_single_slot = _uses_single_slot_browser(_du.url)
            except Exception:
                _is_single_slot = False
            (_single_slot_urls if _is_single_slot else _normal_urls).append(_du)

        # Pre-warm Selenium driver before the pool starts (avoids 25-thread lock contention
        # on first driver init; driver is cached on the Crawler instance after first call)
        if query.engine == "dynamic":
            try:
                _warmup_crawler = Crawler(proxy_url=query.proxy_url)
                _warmup_crawler._get_selenium_driver()
                _warmup_crawler.close()
            except Exception as _warmup_err:
                print(f"[Selenium Warmup] Pre-warm failed (non-fatal): {_warmup_err}")

        futures = {}
        executors = []
        if _normal_urls:
            executors.append((ThreadPoolExecutor(max_workers=max_workers), _normal_urls))
        if _single_slot_urls:
            executors.append((ThreadPoolExecutor(max_workers=min(max_workers, 3)), _single_slot_urls))
        has_abandoned = False
        try:
            for _executor, _url_batch in executors:
                for db_url in _url_batch:
                    future = _executor.submit(
                        crawl_url_task,
                        url_id=db_url.id,
                        search_id=search_id,
                        keyword=kw,
                        match_type=query.match_type,
                        case_sensitive=query.case_sensitive,
                        exact_match=query.exact_match,
                        engine=query.engine,
                        ignore_robots=query.ignore_robots,
                        proxy_url=query.proxy_url,
                        languages_filter=languages_filter,
                        date_range_start=query.date_range_start,
                        date_range_end=query.date_range_end,
                        domain_rate_limit=None,
                        shared_aborted_jobs_dict=_shared_aborted_jobs,
                        shared_aborted_lock=_shared_aborted_lock,
                        shared_domain_last_crawl_dict=_shared_domain_last_crawl,
                        shared_domain_lock=_shared_domain_lock,
                        shared_process_stop_event=_shared_process_stop_event,
                        shared_task_started_dict=_shared_task_started,
                        shared_task_started_lock=_shared_task_started_lock,
                        shared_abandoned_urls_set=_shared_abandoned_urls,
                        shared_abandoned_lock=_shared_abandoned_lock
                    )
                    futures[future] = {"url_id": db_url.id, "start_time": time.time(), "domain": db_url.domain}

            from concurrent.futures import wait, FIRST_COMPLETED

            pending = list(futures.keys())
            while pending:
                if _queue_stop_event.is_set() or is_job_stopped(search_id):
                    # Cancel outstanding tasks on abort/stop
                    for fut in pending:
                        fut.cancel()
                        with _shared_task_started_lock:
                            _shared_task_started.pop(futures[fut]["url_id"], None)
                    db.commit()
                    break

                done, pending = wait(pending, timeout=1.0, return_when=FIRST_COMPLETED)

                for future in done:
                    info = futures[future]
                    url_id = info["url_id"]
                    try:
                        url_id, result = future.result()
                    except Exception as fut_err:
                        print(f"[ERROR] Crawl task future failed: {fut_err}")
                        result = {"status": "failed", "error_message": f"Task error: {str(fut_err)}"}
                    finally:
                        # Task has finished (success or error) — remove its
                        # entry from the watchdog's actual-start tracking dict.
                        with _shared_task_started_lock:
                            _shared_task_started.pop(url_id, None)

                    # Dedup check with shared cross-keyword lock
                    if result.get("content_hash") and result["status"] in ("matched", "skipped"):
                        h = result["content_hash"]
                        is_dup = False
                        with seen_lock:
                            if h in seen_content_hashes:
                                is_dup = True
                            else:
                                if result.get("simhash"):
                                    from backend.simhash_dedup import is_near_duplicate
                                    for existing_sh in seen_simhashes:
                                        if is_near_duplicate(result["simhash"], existing_sh):
                                            is_dup = True
                                            break
                                if not is_dup:
                                    seen_content_hashes.add(h)
                                    if result.get("simhash"):
                                        seen_simhashes.append(result["simhash"])
                        if is_dup:
                            result["status"] = "skipped"
                            result["is_duplicate"] = True
                            result["error_message"] = "Duplicate page content detected."

                    db_item = db.scalars(select(CrawledURL).where(CrawledURL.id == url_id)).first()
                    if db_item:
                        if result.get("_discard_not_store"):
                            # 3-month recency rule: this URL was fetched to verify its
                            # date but turned out to be too old (or undated). Per the
                            # business rule it must not be stored or shown in Results
                            # at all — delete the row rather than keeping it as
                            # status="skipped".
                            _discarded_domain, _discarded_url = db_item.domain, db_item.url
                            if _discarded_domain in PDF_OCR_DOMAINS:
                                # PDF_OCR_DOMAINS (mod.gov.np/pri.gov.np/
                                # nepjol.info) can basically never produce a
                                # dated article now that OCR is disabled
                                # (2026-08-28) -- deleting the row here, as
                                # every other domain does, means 100% of
                                # these domains' crawled pages vanish with
                                # zero CrawledURL rows left behind, so the
                                # domain disappears from
                                # _compute_site_outcomes()/the Sites table
                                # with no trace it was ever attempted. Keep
                                # the row as a real, visible "skipped" record
                                # instead of deleting it. Scoped to
                                # PDF_OCR_DOMAINS only -- every other domain
                                # keeps the existing aggressive delete
                                # behavior unchanged.
                                db_item.status = "skipped"
                                db_item.error_message = (
                                    "Discarded: no extractable/dated content "
                                    "(scanned PDF, OCR disabled)."
                                )
                                db.flush()
                                db.execute(
                                    update(SearchQuery)
                                    .where(SearchQuery.id == search_id)
                                    .values(total_urls_crawled=SearchQuery.total_urls_crawled + 1)
                                )
                                db.commit()
                                continue
                            db.delete(db_item)
                            db.flush()
                            db.execute(
                                update(SearchQuery)
                                .where(SearchQuery.id == search_id)
                                .values(total_urls_crawled=SearchQuery.total_urls_crawled + 1)
                            )
                            db.commit()
                            # It really was fetched and verified too old/undated,
                            # not skipped-without-checking -- without this,
                            # get_pending_article_urls() (backend/discovery_cache.py)
                            # keeps returning the exact same URL as "pending" on
                            # every future crawl of this domain forever, since
                            # last_success_at never gets stamped. Live-caught on
                            # mmbiztoday.com/nepjol.info: a background sitemap check
                            # cached ~400-700 genuinely-2019-2022 article URLs as
                            # pending, and every full-dump crawl re-fetched, re-
                            # extracted, and re-discarded the same 300 (the seed
                            # cap) of them from scratch, burning the whole time
                            # budget and turning a domain that should fail fast
                            # with 0 articles into one that hits TIMEOUT instead.
                            # Same accepted cache-poisoning tradeoff already made
                            # for "skipped" URLs above (see the erd.gov.lk note).
                            # PDF_OCR_DOMAINS (backend/pdf_ocr.py) exempts
                            # category/listing pages from the earlier
                            # is_news_article_url() gate so they can be
                            # checked for an attached PDF -- but a listing
                            # page has no article-like date metadata of its
                            # own, so when no PDF is found (or the OCR
                            # attempt loses the race for the shared
                            # CloakBrowser session) it lands here as
                            # "undated" every time. Marking THAT as
                            # record_success would poison it exactly like
                            # the bug this block exists to avoid -- confirmed
                            # live on pri.gov.np's /category/publication,
                            # which has real, current PDFs but kept getting
                            # cached as a "known-good, nothing left to find"
                            # article after a single unlucky run.
                            _pdf_ocr_never_really_checked = (
                                _discarded_domain in PDF_OCR_DOMAINS
                                and len(result.get("full_content") or "") < 500
                            )
                            if _discarded_domain and _discarded_url and not _pdf_ocr_never_really_checked:
                                try:
                                    discovery_cache.record_success(db, _discarded_domain, _discarded_url, page_type="article")
                                except Exception as cache_err:
                                    print(f"[DiscoveryCache] Failed to record checked-but-too-old article for {_discarded_url}: {cache_err}")
                            continue

                        for key, val in result.items():
                            if key == "_discard_not_store":
                                continue
                            if hasattr(db_item, key):
                                setattr(db_item, key, val)
                        db.flush()

                        if db_item.status != "pending":
                            inc_crawled = 1
                        else:
                            inc_crawled = 0
                        
                        if db_item.status == "matched":
                            inc_matched = 1
                        else:
                            inc_matched = 0

                        # Write progress incrementally to DB per-page
                        if inc_crawled > 0 or inc_matched > 0:
                            db.execute(
                                update(SearchQuery)
                                .where(SearchQuery.id == search_id)
                                .values(
                                    total_urls_crawled=SearchQuery.total_urls_crawled + inc_crawled,
                                    total_urls_matched=SearchQuery.total_urls_matched + inc_matched
                                )
                            )
                            if inc_matched > 0:
                                db.execute(
                                    update(KeywordProgress)
                                    .where(KeywordProgress.search_query_id == search_id)
                                    .where(KeywordProgress.keyword == kw)
                                    .values(articles_found=KeywordProgress.articles_found + inc_matched)
                                )
                            db.commit()

                            # Discovery Cache (Issue 3): mark this article URL
                            # as a known-good, successfully-crawled page. This
                            # is what get_known_article_urls(only_successful=True)
                            # relies on in run_direct_discovery() to skip
                            # rediscovering/re-queuing already-crawled
                            # articles on the NEXT crawl of this domain.
                            # bulk_record_articles() alone only stamps
                            # last_discovered_at (an article merely being
                            # *linked to*), never last_success_at — so without
                            # this call every article was rediscovered from
                            # scratch on every repeat crawl regardless of the
                            # cache. "failed" (fetch/parse error) is
                            # deliberately excluded so a transient failure
                            # doesn't get permanently cached as known-good and
                            # hide a real article from future crawls.
                            # A "skipped" URL that was rejected by
                            # is_news_article_url() (no-keyword config mode
                            # deciding this looks like a homepage/category
                            # page) was NEVER actually fetched/analyzed --
                            # caching it as record_success anyway permanently
                            # poisons DiscoveryCache into treating it as a
                            # known-good, already-crawled article, so it's
                            # silently excluded from every future crawl's
                            # candidate list even after the classifier that
                            # rejected it is fixed. Live-caught on
                            # erd.gov.lk: fixing is_news_article_url()'s
                            # Joomla-URL blind spot didn't help, because 70
                            # article URLs had already been wrongly stamped
                            # last_success_at by an earlier (buggy) run.
                            _not_really_an_article = (
                                db_item.status == "skipped"
                                and db_item.error_message
                                and "landing page content" in db_item.error_message
                            )
                            # PDF_OCR_DOMAINS (backend/pdf_ocr.py): a thin
                            # result here doesn't mean "no PDF exists" -- it
                            # can just as easily mean this task lost the
                            # race for the single shared CloakBrowser
                            # session and never actually got to check.
                            # Marking it record_success anyway would
                            # permanently poison DiscoveryCache into
                            # treating it as "already successfully
                            # crawled," so get_pending_article_urls()/
                            # _add_candidate() would never surface it again
                            # for a future crawl to retry -- exactly the
                            # user-reported symptom of only one of several
                            # real PDFs on a domain ever getting OCR'd.
                            # Leaving it un-cached costs nothing but a
                            # redundant re-check next crawl; the multi-pass
                            # backlog-burn-down pattern already relied on
                            # elsewhere in this file handles that fine.
                            _pdf_ocr_still_thin = (
                                db_item.domain in PDF_OCR_DOMAINS
                                and len(db_item.full_content or "") < 500
                            )
                            if (db_item.status in ("matched", "skipped") and not _not_really_an_article
                                    and not _pdf_ocr_still_thin
                                    and db_item.url and db_item.domain):
                                try:
                                    discovery_cache.record_success(db, db_item.domain, db_item.url, page_type="article")
                                except Exception as cache_err:
                                    print(f"[DiscoveryCache] Failed to record article success for {db_item.url}: {cache_err}")
                            elif _not_really_an_article and db_item.url and db_item.domain:
                                # This URL is cached (e.g. from a CloakBrowser/
                                # botasaurus homepage seed) as page_type='article',
                                # but a real fetch just proved it's actually a
                                # nav/category/index page. Correct the cache row
                                # in place so get_pending_article_urls() stops
                                # re-surfacing it as a "new article" candidate on
                                # every future run -- otherwise this becomes the
                                # same self-perpetuating poisoning loop this skip
                                # was already trying to avoid, just one level up.
                                try:
                                    discovery_cache.reclassify_page_type(
                                        db, db_item.domain, db_item.url,
                                        classify_page_type(db_item.url)
                                    )
                                except Exception as cache_err:
                                    print(f"[DiscoveryCache] Failed to reclassify page type for {db_item.url}: {cache_err}")

                            # Incremental PostgreSQL sync: check thresholds (every N
                            # matches / every T seconds) and fire a non-blocking
                            # background sync if due. Never blocks extraction.
                            _maybe_trigger_incremental_sync(search_id, newly_matched=inc_matched)

                # Watchdog check for tasks that have been *actually executing*
                # (fetch + analyze) for more than the configured budget. Time
                # spent waiting for the per-domain rate-limit gate to clear
                # does NOT count against this budget — with many URLs sharing
                # one domain, that queueing delay can legitimately exceed the
                # budget and is not a hang. We only start the clock once
                # crawl_url_task records its real start time in
                # _shared_task_started (right after it clears the rate
                # limiter, in crawl_url_task itself).
                _watchdog_budget = _crawl_task_watchdog_seconds()
                now = time.time()
                still_pending = []
                with _shared_task_started_lock:
                    started_snapshot = dict(_shared_task_started)
                for future in pending:
                    info = futures[future]
                    url_id = info["url_id"]
                    actual_start = started_snapshot.get(url_id)
                    if actual_start is None:
                        # Still queued / waiting on the domain rate limiter —
                        # not yet doing real work, so it cannot have hung.
                        still_pending.append(future)
                        continue

                    # CloakBrowser-only domains fetch every 403'd article
                    # through cloakbrowser_service's single-threaded browser
                    # instance -- concurrent fetches queue behind each other,
                    # so the same 90s budget that's plenty for a normal fetch
                    # (or even one Selenium hop) routinely isn't enough once
                    # several of a domain's articles are waiting on that one
                    # browser at once. Live-caught on irrawaddy.com: every
                    # real article candidate was being abandoned at 90s with
                    # 0 matched, even after removing the slower Selenium hop.
                    task_domain = info.get("domain") or ""
                    task_budget = _watchdog_budget
                    if task_domain in CLOAKBROWSER_SEED_DOMAINS:
                        task_budget = max(_watchdog_budget, 240)
                    # Same reasoning as the CloakBrowser branch just above,
                    # for botasaurus_service instead: it's the identical
                    # shape of shared resource (config/
                    # botasaurus_routed_domains.json domains fetch through
                    # ONE single-threaded browser, so concurrent article
                    # fetches queue behind each other), and a single real
                    # fetch there can legitimately take up to ~100s on its
                    # own (see botasaurus_client.fetch()'s own request
                    # timeout) before any queueing delay is even counted --
                    # without this extension the 90s default abandons tasks
                    # that were never actually stuck, just waiting a fair
                    # turn on the one shared browser. Confirmed live on
                    # scramble.nl/tandfonline.com 2026-09-11: several tasks
                    # hit the plain 90s watchdog mid-fetch even after the
                    # busy_timeout patience fix, purely from this budget
                    # being too tight for the resource they're sharing.
                    try:
                        from backend.botasaurus_routing import is_botasaurus_routed
                        if is_botasaurus_routed(task_domain):
                            task_budget = max(task_budget, 240)
                    except Exception:
                        pass
                    # PDF OCR (backend/pdf_ocr.py) runs ~60-120s/page on
                    # CPU, and pdf_ocr.py's CloakBrowser call now patiently
                    # waits up to 200s for the single shared browser session
                    # instead of failing fast (so concurrent documents queue
                    # for a turn instead of only the first one ever getting
                    # checked) -- worst case is ~200s queued + ~250s for a
                    # 2-page OCR + overhead, so 400s isn't enough margin.
                    if task_domain in PDF_OCR_DOMAINS:
                        task_budget = max(task_budget, 600)

                    elapsed = now - actual_start
                    if elapsed > task_budget:
                        has_abandoned = True
                        future.cancel()  # Best-effort; no-op if already running
                        print(f"[Watchdog] Crawl task for URL ID {url_id} exceeded {task_budget:.0f}s of active execution and was abandoned.")

                        # future.cancel() can't stop an already-running thread —
                        # flag it so crawl_url_task's own retry loop notices at
                        # its next boundary and bails out instead of spending a
                        # second attempt on work nothing is waiting for.
                        with _shared_abandoned_lock:
                            _shared_abandoned_urls.add(url_id)

                        db_item = db.scalars(select(CrawledURL).where(CrawledURL.id == url_id)).first()
                        if db_item and db_item.status == "pending":
                            db_item.status = "failed"
                            db_item.error_message = f"Task exceeded maximum duration of {_watchdog_budget:.0f} seconds."
                            db.flush()

                            db.execute(
                                update(SearchQuery)
                                .where(SearchQuery.id == search_id)
                                .values(total_urls_crawled=SearchQuery.total_urls_crawled + 1)
                            )
                            db.commit()

                        with _shared_task_started_lock:
                            _shared_task_started.pop(url_id, None)
                    else:
                        still_pending.append(future)
                pending = still_pending
        finally:
            wait_on_shutdown = not (is_job_stopped(search_id) or _queue_stop_event.is_set() or has_abandoned)
            for _executor, _ in executors:
                _executor.shutdown(wait=wait_on_shutdown)

        # Mark keyword progress
        if mark_completed or is_job_stopped(search_id):
            if is_job_stopped(search_id):
                if kp_record:
                    kp_record.status = "failed"
                    kp_record.completed_at = datetime.now(timezone.utc)
                    db.commit()
            else:
                kw_matched = db.execute(select(func.count(CrawledURL.id)).where(
                    CrawledURL.search_id == search_id,
                    CrawledURL.id.in_([u.id for u in db_urls]),
                    CrawledURL.status == "matched"
                )).scalar() or 0
                if kp_record:
                    kp_record.status = "completed"
                    kp_record.articles_found = kw_matched
                    kp_record.completed_at = datetime.now(timezone.utc)
                    db.commit()

    except Exception as e:
        print(f"[ERROR] _process_single_keyword failed for '{kw}': {e}")
        if kp_record:
            try:
                kp_record.status = "failed"
                kp_record.completed_at = datetime.now(timezone.utc)
                db.commit()
            except Exception:
                pass
    finally:
        db.close()

    return candidate_urls


_STALE_DOMAINS_CACHE: Optional[frozenset] = None


def _known_stale_domains() -> frozenset:
    """Domains confirmed reachable/extractable but genuinely stale (no new
    content in the crawl window) -- see config/known_stale_domains.json for
    the rationale per domain. Lets _compute_site_outcomes() report these
    honestly as STALE instead of an unexplained EMPTY/failure-looking row.
    Cached in a module global (not functools.lru_cache -- this module
    imports `os` locally per-function rather than at module scope, and a
    plain global avoids adding a new top-level import for one small cache)."""
    global _STALE_DOMAINS_CACHE
    if _STALE_DOMAINS_CACHE is None:
        import os as _os_stale
        path = _os_stale.path.join(_os_stale.path.dirname(_os_stale.path.dirname(__file__)), "config", "known_stale_domains.json")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                _STALE_DOMAINS_CACHE = frozenset(d.lower() for d in json.load(fh).get("domains", []))
        except Exception:
            _STALE_DOMAINS_CACHE = frozenset()
    return _STALE_DOMAINS_CACHE


_BLOCKED_DOMAINS_CACHE: Dict[str, Any] = {"mtime": None, "domains": frozenset()}


def _known_blocked_domains() -> frozenset:
    """Domains whose failure is known and not fixable from our side (see
    config/known_blocked_domains.json). A final FAILED for one of these is
    stored/displayed as BLOCKED so the monitoring UI does not highlight a known
    limitation as a pipeline failure. Re-read when the file changes."""
    import os as _os_blk
    path = _os_blk.path.join(_os_blk.path.dirname(_os_blk.path.dirname(__file__)), "config", "known_blocked_domains.json")
    try:
        mt = _os_blk.path.getmtime(path)
        if _BLOCKED_DOMAINS_CACHE["mtime"] != mt:
            with open(path, "r", encoding="utf-8") as fh:
                doms = json.load(fh).get("domains", {})
            _BLOCKED_DOMAINS_CACHE["domains"] = frozenset(str(d).lower() for d in (doms.keys() if isinstance(doms, dict) else doms))
            _BLOCKED_DOMAINS_CACHE["reasons"] = {str(k).lower(): str(v) for k, v in doms.items()} if isinstance(doms, dict) else {}
            _BLOCKED_DOMAINS_CACHE["mtime"] = mt
    except Exception:
        return frozenset()
    return _BLOCKED_DOMAINS_CACHE["domains"]


def _known_blocked_reason(domain: str) -> str:
    d = (domain or "").strip().lower()
    if d.startswith("www."):
        d = d[4:]
    _known_blocked_domains()
    return (_BLOCKED_DOMAINS_CACHE.get("reasons") or {}).get(d, "")


def _is_known_blocked(domain: str) -> bool:
    d = (domain or "").strip().lower()
    if d.startswith("www."):
        d = d[4:]
    return d in _known_blocked_domains()


def _compute_site_outcomes(db, search_id: int) -> Dict[str, Dict[str, Any]]:
    """Read-only, single-GROUP-BY classification of this run's real
    per-domain outcome from CrawledURL -- SUCCESS/FAILED/EMPTY plus a
    best-effort human-readable reason, e.g. "Skipped: Cloudflare/anti-bot
    challenge page detected." (reused verbatim from CrawledURL.error_message,
    not guessed). Callable at ANY time, including mid-run: this is what lets
    the UI show honest, real success/failure info while a job is still
    "processing" instead of only once the whole run finishes -- previously
    the only thing shown live was a raw "N sites dispatched" counter
    (queue_manager.get_discovery_progress) which reaches its max the moment
    every seed has been *attempted*, regardless of whether any of them
    actually produced results. Confirmed live (2026-08-25): a run showed
    "61/61" in the UI while still "processing" 22+ hours later, having
    produced results for only a fraction of those 61 sites.
    """
    # Attribute each crawled host back to whichever REGISTERED source
    # domain it belongs to (from this run's own direct_urls), so e.g.
    # caijing.chinadaily.com.cn / cn.chinadaily.com.cn / regional.chinadaily
    # .com.cn all roll up into one "chinadaily.com.cn" row instead of each
    # becoming its own top-level "site" -- confirmed live 2026-08-25:
    # chinadaily.com.cn's ~30 regional/language subdomains and cgtn.com's
    # handful were each showing as separate entries, turning a ~61-source
    # run into a 100+-row table and making "sites succeeded/total" numbers
    # meaningless. Falls back to the crawled domain itself if it doesn't
    # match any registered source (never silently drop a row over it).
    registered_domains: frozenset = frozenset()
    sq_record = db.scalars(select(SearchQuery).where(SearchQuery.id == search_id)).first()
    if sq_record and sq_record.direct_urls:
        registered_domains = frozenset(
            bare_domain(line.strip()) for line in sq_record.direct_urls.split("\n") if line.strip()
        )
    is_search_running = (sq_record.status in ("processing", "running", "pending")) if sq_record else False

    def _attribute(crawled_domain: str) -> str:
        # Defensive strip -- confirmed live 2026-08-28: some CrawledURL rows
        # carry a stray trailing space in their stored domain (e.g.
        # "bdnews24.com " vs "bdnews24.com"), which fails both the exact-
        # match and endswith checks below and produces a spurious duplicate
        # row in the Sites table for what's really the same domain.
        crawled_domain = (crawled_domain or "").strip()
        if crawled_domain in registered_domains:
            return crawled_domain
        for reg in registered_domains:
            if crawled_domain.endswith("." + reg):
                return reg
        return crawled_domain

    rows = db.execute(
        select(CrawledURL.domain, CrawledURL.status, func.count(CrawledURL.id))
        .where(CrawledURL.search_id == search_id)
        .group_by(CrawledURL.domain, CrawledURL.status)
    ).all()
    per_domain: Dict[str, Dict[str, int]] = {}
    for domain, status, count in rows:
        bucket = per_domain.setdefault(_attribute(domain), {})
        bucket[status] = bucket.get(status, 0) + count

    # Most frequent non-null error_message per (registered) domain -- so
    # one unrelated one-off network blip doesn't drown out the real,
    # repeated reason (e.g. a Cloudflare challenge hit on 40 of 42
    # attempts).
    error_rows = db.execute(
        select(CrawledURL.domain, CrawledURL.error_message, func.count(CrawledURL.id))
        .where(
            CrawledURL.search_id == search_id,
            CrawledURL.status == "failed",
            CrawledURL.error_message.isnot(None),
        )
        .group_by(CrawledURL.domain, CrawledURL.error_message)
    ).all()
    error_counts_by_domain: Dict[str, Dict[str, int]] = {}
    for domain, msg, count in error_rows:
        bucket = error_counts_by_domain.setdefault(_attribute(domain), {})
        bucket[msg] = bucket.get(msg, 0) + count
    best_error: Dict[str, Tuple[str, int]] = {
        reg_domain: max(msgs.items(), key=lambda kv: kv[1])
        for reg_domain, msgs in error_counts_by_domain.items()
    }

    outcomes: Dict[str, Dict[str, Any]] = {}
    for domain, counts in per_domain.items():
        matched = counts.get("matched", 0)
        failed = counts.get("failed", 0)
        crawled = matched + counts.get("skipped", 0) + failed
        discovered = crawled + counts.get("pending", 0) + counts.get("crawling", 0)
        reason = None
        if matched > 0:
            site_status = "SUCCESS"
        elif failed > 0:
            site_status = "FAILED"
            reason = best_error.get(domain, (None, 0))[0] or (
                "Crawl attempts failed for this site; see per-URL errors for detail."
            )
        elif crawled == 0:
            site_status = "EMPTY"
            reason = (
                "No pages were fetched for this site in this run (discovery found "
                "nothing to crawl, or the run ended before any fetch started)."
            )
        elif domain in _known_stale_domains():
            site_status = "STALE"
            reason = (
                "Site is reachable and extractable, but confirmed to have no new "
                "content within the recency window on repeated independent checks "
                "(not a pipeline bug -- see config/known_stale_domains.json)."
            )
        else:
            site_status = "EMPTY"
            reason = (
                "Pages were fetched successfully but none matched the active "
                "keyword/date filters (e.g. no recent content in the crawl window)."
            )
        outcomes[domain] = {
            "status": site_status, "discovered": discovered, "crawled": crawled,
            "matched": matched, "failed": failed, "reason": reason,
        }

    # Ensure every registered domain in this search receives an outcome so
    # no site is left unfinalized or in an ambiguous status if discovery found 0 URLs
    for reg_domain in registered_domains:
        if reg_domain not in outcomes:
            if is_search_running:
                outcomes[reg_domain] = {
                    "status": "PENDING",
                    "discovered": 0,
                    "crawled": 0,
                    "matched": 0,
                    "failed": 0,
                    "reason": "Crawl queued / pending execution in active run.",
                }
            else:
                outcomes[reg_domain] = {
                    "status": "EMPTY",
                    "discovered": 0,
                    "crawled": 0,
                    "matched": 0,
                    "failed": 0,
                    "reason": "Discovery completed; no new matching content found in recency window.",
                }

    if is_search_running:
        from backend.models import PipelineRun, PipelineRunSite
        active_pr = db.scalars(select(PipelineRun).where(PipelineRun.search_id == search_id)).first()
        if active_pr:
            running_sites = db.scalars(
                select(PipelineRunSite.domain).where(
                    PipelineRunSite.run_id == active_pr.run_id,
                    PipelineRunSite.status == "RUNNING"
                )
            ).all()
            for r_dom in running_sites:
                r_att = _attribute(r_dom)
                if r_att in outcomes and outcomes[r_att]["status"] in ("PENDING", "EMPTY"):
                    outcomes[r_att]["status"] = "RUNNING"
                    outcomes[r_att]["reason"] = "Crawling in progress..."

    return outcomes


def get_live_site_outcomes(search_id: int) -> List[Dict[str, Any]]:
    """Public, read-only entry point for the Trusted Sources API: real
    per-domain success/failed/empty classification with a reason, safe to
    call whether the run is still RUNNING or already finished. See
    _compute_site_outcomes() for the classification rules."""
    db = SessionLocal()
    try:
        outcomes = _compute_site_outcomes(db, search_id)
        return [{"domain": domain, **o} for domain, o in sorted(outcomes.items())]
    finally:
        db.close()


def _populate_pipeline_run_sites(run, db, search_id: int) -> int:
    """Feeds _compute_site_outcomes()'s classification into the
    PipelineRunLogger as site_finish() calls. If site tasks were already
    finalized individually during seed execution, preserves their records
    and simply returns the count of failed sites.
    """
    from backend.models import PipelineRunSite
    existing_sites = db.scalars(
        select(PipelineRunSite).where(PipelineRunSite.run_id == run.run_id)
    ).all()
    if existing_sites and len(existing_sites) >= run._counters.get("sites_total", 0):
        return sum(1 for s in existing_sites if s.status == "FAILED")

    outcomes = _compute_site_outcomes(db, search_id)
    sites_failed = 0
    for domain, o in outcomes.items():
        if o["status"] == "FAILED":
            sites_failed += 1
        run.site_finish(
            domain, status=o["status"], urls_discovered=o["discovered"], urls_crawled=o["crawled"],
            urls_matched=o["matched"], urls_failed=o["failed"], articles_stored=o["matched"],
            error_message=o["reason"],
        )
    return sites_failed


def _populate_pipeline_run_keywords(run, db, search_id: int) -> None:
    """Feeds this run's per-keyword match totals (already tracked by
    KeywordProgress, see app.md 2.3) into the PipelineRunLogger's keyword
    efficacy block -- this is the "verify keyword search is genuinely
    working" signal, and needs no new counters."""
    rows = db.scalars(select(KeywordProgress).where(KeywordProgress.search_query_id == search_id)).all()
    # A blank keyword is the no-keyword/full-dump config sentinel (source_type
    # == "direct" with an empty query.keyword parses to keywords_list == [""],
    # see the top of process_search_query) -- it is not a real search term,
    # so it must not appear in keyword efficacy or trigger a future
    # keyword_no_match notification (app.md AD-11).
    run.record_keyword_progress({r.keyword: (r.articles_found or 0) for r in rows if r.keyword.strip()})


def _seed_interrupted_cursors_from_prior_run(db: Session, query: SearchQuery) -> None:
    """Preserves incomplete domain checkpoints from an immediately preceding
    aborted/interrupted scheduled run so interrupted sites resume cleanly while
    completed websites keep their finished status & incremental window."""
    if not getattr(query, "schedule_id", None) or query.adapter_cursor:
        return
    try:
        from backend.models import PipelineRun, PipelineRunSite
        prior_q = db.scalars(
            select(SearchQuery)
            .where(
                SearchQuery.schedule_id == query.schedule_id,
                SearchQuery.id < query.id,
                SearchQuery.adapter_cursor.isnot(None),
            )
            .order_by(SearchQuery.id.desc())
        ).first()
        if not prior_q or prior_q.status not in ("aborted", "failed"):
            return
        prior_cursors = json.loads(prior_q.adapter_cursor or "{}")
        if not isinstance(prior_cursors, dict) or not prior_cursors:
            return
        prior_run = db.scalars(
            select(PipelineRun).where(PipelineRun.search_id == prior_q.id)
        ).first()
        finished_ok_domains: Set[str] = set()
        if prior_run:
            site_rows = db.scalars(
                select(PipelineRunSite).where(PipelineRunSite.run_id == prior_run.run_id)
            ).all()
            finished_ok_domains = {
                s.domain for s in site_rows if s.status in ("SUCCESS", "EMPTY", "STALE")
            }
        carried: Dict[str, Any] = {}
        for dom, c_val in prior_cursors.items():
            if dom in finished_ok_domains or not isinstance(c_val, dict):
                continue
            cleaned = dict(c_val)
            # Clear top-level or bucket-level done markers on incomplete sites so they resume
            cleaned.pop("done", None)
            for sub_k, sub_v in list(cleaned.items()):
                if isinstance(sub_v, dict) and sub_v.get("done"):
                    sub_copy = dict(sub_v)
                    sub_copy.pop("done", None)
                    cleaned[sub_k] = sub_copy
            if cleaned:
                carried[dom] = cleaned
        if carried:
            query.adapter_cursor = json.dumps(carried)
            db.commit()
            print(f"[Checkpoint] Carried forward {len(carried)} interrupted domain checkpoint(s) into search {query.id}.")
    except Exception as cp_err:
        print(f"[Checkpoint] Non-fatal error carrying forward checkpoints: {cp_err}")


def _load_vpn_flagged_urls_from_config() -> Set[str]:
    """Reads any explicit vpn_required / requires_vpn / use_vpn URLs from config/urls.json."""
    try:
        from backend.services.trusted_sources_config import load_sources
        urls = load_sources().get("urls", [])
        return {
            str(u.get("url", "")).strip()
            for u in urls
            if u.get("vpn_required") or u.get("requires_vpn") or u.get("use_vpn")
        }
    except Exception:
        return set()


def _is_vpn_required_seed(url: str, config_vpn_urls: Optional[Set[str]] = None) -> bool:
    """Identifies websites belonging in the separate VPN-required queue."""
    from backend.warp_routing import is_warp_routed
    from backend.url_classifier import get_vpn_requirement_info
    return bool(
        is_chinese_url(url)
        or is_warp_routed(url)
        or (get_vpn_requirement_info(url) is not None)
        or (config_vpn_urls and url.strip() in config_vpn_urls)
    )


def process_search_query(search_id: int):
    """
    Pulls candidate URLs (from search engine or direct inputs),
    spawns a thread pool to crawl them, detects duplicates, updates progress,
    and handles final query status. Enforces single-process execution lock.
    """
    lock_acquired = False
    for _wait_i in range(10):
        if acquire_scraper_process_lock():
            lock_acquired = True
            break
        time.sleep(0.5)
    if not lock_acquired:
        print(f"[ProcessLock] Skipping search {search_id}: another scraper process holds the execution lock.")
        return

    db = SessionLocal()
    query = db.scalars(select(SearchQuery).where(SearchQuery.id == search_id)).first()
    if not query:
        db.close()
        release_scraper_process_lock()
        return

    # Update state to processing
    process_search_query._batch_counter = 0
    query.status = "processing"
    query.updated_at = datetime.now(timezone.utc)
    db.commit()

    _seed_interrupted_cursors_from_prior_run(db, query)

    _progress_init(search_id)  # Fix 7: live discovery progress, cleared in `finally` below.
    _mark_search_active(search_id)

    # Guarded at module scope of this call so the except/finally handlers
    # below can safely check "is there a run to finish" even if an
    # exception fires before the real PipelineRunLogger is constructed
    # further down (app.md Phase 2 -- additive instrumentation only).
    _pipeline_run = None

    try:
        # Parse list of search keywords
        keywords_list = []
        try:
            # Check if keyword is a JSON list
            parsed_json = json.loads(query.keyword)
            if isinstance(parsed_json, list):
                keywords_list = [str(k).strip() for k in parsed_json if str(k).strip()]
            else:
                keywords_list = [str(parsed_json).strip()]
        except Exception:
            # If not JSON, check if it's comma-separated or newline-separated
            if "," in query.keyword or "\n" in query.keyword:
                keywords_list = [k.strip() for k in re.split(r'[,\n]', query.keyword) if k.strip()]
            else:
                keywords_list = [query.keyword.strip()]

        # Ensure KeywordProgress records exist for all keywords in the query
        for kw in keywords_list:
            kp_record = db.scalars(select(KeywordProgress).where(
                KeywordProgress.search_query_id == search_id,
                KeywordProgress.keyword == kw
            )).first()
            if not kp_record:
                kp_record = KeywordProgress(
                    search_query_id=search_id,
                    keyword=kw,
                    status="pending",
                    articles_found=0
                )
                db.add(kp_record)
            else:
                kp_record.status = "pending"
                kp_record.articles_found = 0
                kp_record.started_at = None
                kp_record.completed_at = None
        db.commit()

        # Pipeline-run logging (backend/pipeline_logger.py, app.md Phase 2).
        # Additive only: this object's methods never alter control flow.
        # When process_search_query() is invoked directly by
        # tools/verify_site.py (which already opened its own ambient run),
        # this run silently becomes a delegate of that outer run instead of
        # writing its own row -- see PipelineRunLogger.start().
        from backend.pipeline_logger import PipelineRunLogger
        # query.schedule_id is stamped by build_search_query_kwargs_for_schedule()
        # (backend/services/trusted_sources_config.py) for every SearchQuery a
        # Trusted Sources schedule creates, whether via its recurring fire or
        # "Run Now" -- None for a manually-submitted search. Propagating it
        # here is what lets GET /schedules/{id}/runs and the Scheduler page's
        # live-progress view find the right PipelineRun row at all; previously
        # trigger was hardcoded to "manual" and schedule_id was never set, so
        # that endpoint always returned an empty list regardless of how many
        # times the schedule had actually fired.
        _query_schedule_id = getattr(query, "schedule_id", None)
        _status_msg = getattr(query, "status_message", "") or ""
        _query_batch_id = None
        _query_trigger = "schedule" if _query_schedule_id else "manual"
        if _status_msg.startswith("retry_parent:"):
            _query_batch_id = _status_msg.split("retry_parent:", 1)[1].strip()
            _query_trigger = "retry"
        _pipeline_run = PipelineRunLogger(
            pipeline_name="crawl", search_id=search_id, schedule_id=_query_schedule_id,
            trigger=_query_trigger, batch_id=_query_batch_id,
        )
        _pipeline_run.start(keywords_total=len(keywords_list))

        seen_content_hashes: Set[str] = {
            c.content_hash for c in db.scalars(select(CrawledURL).where(
                CrawledURL.search_id == search_id,
                CrawledURL.content_hash.isnot(None)
            )).all()
        }
        seen_simhashes: List[str] = []

        # Parse languages_filter from JSON once
        languages_filter = None
        if query.languages_filter:
            try:
                languages_filter = json.loads(query.languages_filter)
            except Exception as e:
                print(f"Error parsing languages_filter: {e}")

        # Pre-discover keyword-independent candidate URLs if source_type == "direct" or sitemap/feed
        pre_discovered_candidates = None
        pre_discovered_domains = None

        # Config-file scrape + no keyword => apply the 3-month recency filter
        # right at discovery. Keyword searches are untouched (cutoff stays None).
        _query_cutoff_date = _no_keyword_cutoff_date() if _is_no_keyword_config_query(query) else None

        # ── Per-site adapter dispatch (backend/adapters/) ────────────────────
        # Runs BEFORE the generic source_type dispatch below, and only for
        # source_type="direct". Domains with a registered adapter (see
        # config/site_adapters/*.json) are fully collected here -- discovery
        # AND extraction, straight to CrawledURL rows -- and dropped from
        # `query.direct_urls` so the generic pipeline below never sees them
        # (this does persist the trimmed URL list on the SearchQuery row --
        # an accepted side effect, not required for correctness). Domains
        # with no adapter are untouched: this block is a no-op for them,
        # same as before adapters existed. See backend/adapters/dispatch.py
        # and plan.md Phase 1b.
        if query.source_type == "direct" and (query.direct_urls or "").strip():
            from backend.adapters.dispatch import try_adapter_crawl
            _seed_urls = list(dict.fromkeys(
                line.strip() for line in (query.direct_urls or "").split("\n") if line.strip()
            ))
            _remaining_seed_urls = []
            _remaining_lock = threading.Lock()

            _progress_update(query.id, sites_done=0, sites_total=len(_seed_urls))
            if _pipeline_run is not None:
                _pipeline_run.set_sites_total(len(_seed_urls))

            _sched_timeout = None
            if getattr(query, "schedule_id", None):
                try:
                    with SessionLocal() as _sdb:
                        _sched = _sdb.get(SearchSchedule, query.schedule_id)
                        if _sched and _sched.config_json:
                            _scfg = json.loads(_sched.config_json)
                            _sched_timeout = _scfg.get("site_timeout_seconds")
                except Exception:
                    pass

            _adapter_timeout = _adapter_site_timeout_seconds(_sched_timeout)
            _site_workers = _concurrent_site_workers()
            _recoverable_failed_seeds: List[Dict[str, Any]] = []
            _recoverable_lock = threading.Lock()
            # "Second chance" pass (2026-11-30): sites that failed on a code that is
            # usually a transient WAF/rate-limit/DNS blip (not a dead origin) are retried
            # ONCE after all batches finish, at low concurrency after a cool-down. The
            # in-batch retries above never cover 403/CF/DNS (classed permanent) or Cat F
            # (0 retries), and retry only 5-20s after the failure, so a burst-triggered
            # block turned into that day's failure and the failing set changed daily.
            _SECOND_CHANCE_CODES = frozenset({
                "HTTP_403", "CF_BLOCK", "DNS_NXDOMAIN", "HTTP_429", "HTTP_5XX",
                "CONNECTION_ERROR", "HARD_TIMEOUT", "SOFT_TIMEOUT",
            })
            _second_chance_seeds: List[Dict[str, Any]] = []
            # Catch-up pass (2026-12-01): sites that stopped at their per-site soft-stop (PARTIAL_SUCCESS,
            # or EMPTY with nothing crawled) are re-run ONCE after every batch, using the idle time left in
            # the schedule window, with the ORIGINAL recency window. A catch-up result only replaces the
            # first-pass row when it is an improvement; otherwise the first-pass row is restored unchanged.
            _catchup_seeds: List[Dict[str, Any]] = []
            _catchup_t0 = time.monotonic()
            # Snapshot immutable query scalars upfront so main-thread db.commit() never
            # expires ORM attributes while concurrent batch worker threads read them.
            _q_id = query.id
            _q_keyword = query.keyword or ""
            _q_match_type = query.match_type or "phrase"
            _q_case_sensitive = bool(query.case_sensitive)
            _q_exact_match = bool(query.exact_match)
            _q_engine = query.engine or "fast"
            _q_ignore_robots = bool(query.ignore_robots)
            _q_proxy_url = query.proxy_url
            _q_schedule_id = getattr(query, "schedule_id", None)
            _q_date_range_start = query.date_range_start
            _q_source_type = query.source_type or "direct"
            from backend.services.execution_config import get_db_session_pool_cap, compute_exponential_backoff, env_bool
            from backend.failure_classifier import (
                BATCH_EXECUTION_TIERS,
                TIER_BY_CATEGORY,
                build_human_reason_summary,
                classify_failure_code,
                resolve_site_tier,
            )
            from backend.site_policy import get_site_policy
            from backend.article_upsert import should_recheck_discovered_url, upsert_crawled_article
            _db_session_sem = threading.BoundedSemaphore(get_db_session_pool_cap())

            def _run_adapter_crawl_isolated(_seed_url, _deadline_blown, _site_since=None, _stats_out=None):
                def _should_stop() -> bool:
                    return bool(
                        _deadline_blown.is_set()
                        or is_job_stopped(search_id)
                        or _shared_process_stop_event.is_set()
                    )

                with _db_session_sem:
                    _seed_db = SessionLocal()
                    try:
                        _seed_query = _seed_db.scalars(
                            select(SearchQuery).where(SearchQuery.id == search_id)
                        ).first()
                        return try_adapter_crawl(
                            _seed_db, _seed_query, _seed_url, keywords_list, search_id, seen_content_hashes,
                            should_stop=_should_stop, since_override=_site_since, stats_out=_stats_out,
                        )
                    finally:
                        _seed_db.close()

            def _run_generic_site_crawl_isolated(
                _seed_url,
                _deadline_blown,
                _site_since=None,
                *,
                soft_stop_seconds: Optional[float] = None,
                hard_timeout_seconds: Optional[float] = None,
                from_adapter_fallback: bool = False,
            ):
                def _should_stop() -> bool:
                    return bool(
                        _deadline_blown.is_set()
                        or is_job_stopped(search_id)
                        or _shared_process_stop_event.is_set()
                    )

                _domain = bare_domain(_seed_url)
                _local_crawler = Crawler(proxy_url=_q_proxy_url)
                _crawled_count = 0
                _matched_count = 0
                _inserted_count = 0
                _updated_count = 0
                _dup_count = 0
                _failed_count = 0
                _urls_discovered_count = 0
                _seed_fetch_error = None
                _error_msg = None
                _hit_soft_deadline = False
                _start_ts = time.monotonic()
                from backend.services.execution_config import get_checkpoint_interval_seconds
                _cp_interval = get_checkpoint_interval_seconds()
                _last_cp_ts = _start_ts
                _eff_hard = float(hard_timeout_seconds or _adapter_timeout)
                _eff_soft = float(soft_stop_seconds) if soft_stop_seconds else max(45.0, _eff_hard - 20.0)
                _soft_deadline = _start_ts + _eff_soft
                _pending_batch = 0
                _MICRO_BATCH_SIZE = 5

                with _db_session_sem:
                    _isolated_db = SessionLocal()
                    try:
                        candidate_urls = []

                        if not from_adapter_fallback:
                            # 1. Sitemap discovery (domain isolated, bounded by recency cutoff)
                            try:
                                from backend.sitemap_discovery import discover_from_sitemap
                                _sm_cap = _sitemap_max_urls()
                                _sm_urls = discover_from_sitemap(
                                    _seed_url, max_urls=_sm_cap, cutoff_date=_site_since, allowed_domain=_domain
                                )
                                if _sm_urls:
                                    candidate_urls.extend([u for u in _sm_urls if not is_non_news_url(u)])
                            except Exception as _sm_err:
                                print(f"[GenericCrawl] Sitemap discovery failed for {_domain}: {_sm_err}")

                            # 2. Feed discovery (domain isolated, bounded by recency cutoff)
                            if not _should_stop():
                                try:
                                    from backend.sitemap_discovery import discover_from_feeds
                                    _fd_cap = _feed_max_urls()
                                    _fd_urls = discover_from_feeds(
                                        _seed_url, max_urls=_fd_cap, cutoff_date=_site_since, allowed_domain=_domain
                                    )
                                    if _fd_urls:
                                        candidate_urls.extend([u for u in _fd_urls if not is_non_news_url(u)])
                                except Exception as _fd_err:
                                    print(f"[GenericCrawl] Feed discovery failed for {_domain}: {_fd_err}")

                        # 3. Listing/seed discovery (strictly depth-1 & 20-link cap when invoked as adapter 0-match fallback)
                        if not _should_stop() and time.monotonic() < _soft_deadline:
                            try:
                                _listing_queue = [(_seed_url, 1)]
                                _visited_listings = {_seed_url}
                                _hp_limit = 20 if from_adapter_fallback else _homepage_link_limit()
                                _max_depth = 1 if from_adapter_fallback else 10

                                while _listing_queue and not _should_stop() and time.monotonic() < _soft_deadline:
                                    if _hp_limit is not None and len(candidate_urls) >= _hp_limit:
                                        break
                                    _curr_listing, _curr_depth = _listing_queue.pop(0)
                                    try:
                                        _list_html = _local_crawler.fetch_page(
                                            _curr_listing, engine=_q_engine, ignore_robots=_q_ignore_robots, discovery=True
                                        )
                                    except Exception as _l_err:
                                        if _curr_listing == _seed_url and not candidate_urls:
                                            _seed_fetch_error = str(_l_err)
                                        print(f"[GenericCrawl] Listing fetch failed for {_curr_listing}: {_l_err}")
                                        continue
                                    if not _list_html:
                                        if _curr_listing == _seed_url and not candidate_urls and not _seed_fetch_error:
                                            _seed_fetch_error = "Empty HTML returned from seed URL"
                                        continue

                                    _soup = BeautifulSoup(_list_html, "html.parser")
                                    _next_candidates = []

                                    if _curr_depth < _max_depth:
                                        for link_tag in _soup.find_all(["link", "a"]):
                                            _rel = link_tag.get("rel", "")
                                            if isinstance(_rel, list):
                                                _rel = " ".join(_rel)
                                            if "next" in _rel.lower():
                                                _href = link_tag.get("href")
                                                if _href:
                                                    _next_url = urljoin(_curr_listing, _href.strip()).split("#", 1)[0]
                                                    if is_same_domain(_next_url, _domain) and not is_non_news_url(_next_url) and _next_url not in _visited_listings:
                                                        _next_candidates.append(_next_url)

                                    _all_older = True
                                    _has_dated = False

                                    for a_tag in _soup.find_all("a", href=True):
                                        href = a_tag["href"].strip()
                                        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                                            continue
                                        abs_url = urljoin(_curr_listing, href).split("#", 1)[0]
                                        if not is_same_domain(abs_url, _domain) or is_non_news_url(abs_url):
                                            continue

                                        _ptype = classify_page_type(abs_url)
                                        if is_news_article_url(abs_url) or _ptype == "article":
                                            if _site_since:
                                                u_date = extract_date_from_url(abs_url)
                                                if u_date:
                                                    _has_dated = True
                                                    if u_date.tzinfo is None:
                                                        u_date = u_date.replace(tzinfo=timezone.utc)
                                                    if u_date < _site_since:
                                                        continue
                                                    _all_older = False
                                                else:
                                                    _all_older = False
                                            else:
                                                _all_older = False

                                            if abs_url not in candidate_urls:
                                                candidate_urls.append(abs_url)
                                                if _hp_limit is not None and len(candidate_urls) >= _hp_limit:
                                                    break
                                        elif _curr_depth < _max_depth and (
                                            _ptype in ("pagination", "category", "archive") or any(
                                                p_ind in abs_url.lower() for p_ind in ("/page/", "page=", "paged=", "/archive", "/category/", "/section/")
                                            )
                                        ):
                                            if _site_since:
                                                p_date = extract_date_from_url(abs_url)
                                                if p_date:
                                                    if p_date.tzinfo is None:
                                                        p_date = p_date.replace(tzinfo=timezone.utc)
                                                    if p_date < _site_since:
                                                        continue
                                            if abs_url not in _visited_listings and len(_visited_listings) < 100:
                                                _next_candidates.append(abs_url)

                                    if _curr_depth < _max_depth:
                                        for nu in _next_candidates:
                                            if nu not in _visited_listings:
                                                _visited_listings.add(nu)
                                                if not (_has_dated and _all_older and "page" in nu.lower()):
                                                    _listing_queue.append((nu, _curr_depth + 1))
                            except Exception as _list_exc:
                                if not candidate_urls and not _seed_fetch_error:
                                    _seed_fetch_error = str(_list_exc)
                                print(f"[GenericCrawl] Listing/pagination discovery failed for {_domain}: {_list_exc}")

                        # Deduplicate candidate URLs and filter junk/non-news URLs
                        candidate_urls = [u for u in dict.fromkeys(candidate_urls) if not is_non_news_url(u)]
                        _urls_discovered_count = len(candidate_urls)

                        # Apply strict 20-candidate cap for adapter 0-match fallback OR configured cap
                        if from_adapter_fallback:
                            candidate_urls = candidate_urls[:20]
                        else:
                            _cap = _candidate_url_cap()
                            if _cap is not None:
                                candidate_urls = candidate_urls[:_cap]

                        if not candidate_urls:
                            if _seed_fetch_error:
                                _fc = classify_failure_code(_seed_fetch_error, urls_discovered=0, matched=0)
                                return {
                                    "crawled": 0, "matched": 0, "failed": 1,
                                    "urls_discovered": 0,
                                    "error": f"[{_fc}] {_seed_fetch_error}",
                                    "error_code": _fc,
                                    "hit_soft_deadline": False,
                                }
                            return {
                                "crawled": 0, "matched": 0, "failed": 0,
                                "urls_discovered": 0,
                                "error": None,
                                "error_code": "CLEAN_EMPTY",
                                "hit_soft_deadline": False,
                            }

                        is_keyword_free = not _q_keyword or not _q_keyword.strip() or _q_keyword == "__config__"
                        full_dump = (_q_source_type == "direct" and is_keyword_free)

                        def _flush_batch(force_cp: bool = False):
                            nonlocal _pending_batch, _last_cp_ts
                            if _pending_batch > 0 or force_cp:
                                try:
                                    if force_cp:
                                        _isolated_db.execute(
                                            update(SearchQuery).where(SearchQuery.id == search_id).values(updated_at=datetime.now(timezone.utc))
                                        )
                                    _isolated_db.commit()
                                except Exception:
                                    _isolated_db.rollback()
                                _pending_batch = 0

                        # 4. Crawl candidates with 24h discovery refresh gate, micro-batching (5), and soft_stop partial flush
                        for cand_url in candidate_urls:
                            if _should_stop():
                                _flush_batch()
                                break
                            if time.monotonic() >= _soft_deadline:
                                _hit_soft_deadline = True
                                _flush_batch()
                                break
                            _now_cp = time.monotonic()
                            if (_now_cp - _last_cp_ts) >= _cp_interval:
                                _flush_batch(force_cp=True)
                                _last_cp_ts = _now_cp

                            if _site_since:
                                u_date = extract_date_from_url(cand_url)
                                if u_date:
                                    if u_date.tzinfo is None:
                                        u_date = u_date.replace(tzinfo=timezone.utc)
                                    if u_date < _site_since:
                                        continue

                            existing = _isolated_db.scalars(
                                select(CrawledURL).where(CrawledURL.search_id == search_id, CrawledURL.url == cand_url)
                            ).first()
                            if existing:
                                continue

                            # Rolling 24h refresh gate: skip unchanged archives older than 24h immediately
                            do_recheck, _recheck_reason, _prior_row = should_recheck_discovered_url(
                                _isolated_db, cand_url, rolling_hours=24
                            )
                            if not do_recheck:
                                _dup_count += 1
                                continue

                            # Fetch fresh
                            html = None
                            fetch_err = None
                            _robots_disallowed = False
                            try:
                                html = _local_crawler.fetch_page(
                                    cand_url, engine=_q_engine, ignore_robots=_q_ignore_robots
                                )
                            except PermissionError as _pe:
                                _robots_disallowed = True
                                fetch_err = str(_pe)
                            except Exception as _fe:
                                fetch_err = str(_fe)

                            if _robots_disallowed:
                                new_rec = CrawledURL(
                                    search_id=search_id,
                                    url=cand_url,
                                    domain=_domain,
                                    status="skipped",
                                    error_message=fetch_err or "Disallowed by robots.txt",
                                )
                                _isolated_db.add(new_rec)
                                _pending_batch += 1
                                if _pending_batch >= _MICRO_BATCH_SIZE:
                                    _flush_batch()
                                continue

                            if not html or fetch_err:
                                _failed_count += 1
                                new_rec = CrawledURL(
                                    search_id=search_id,
                                    url=cand_url,
                                    domain=_domain,
                                    status="failed",
                                    error_message=fetch_err or "Empty page content returned",
                                )
                                _isolated_db.add(new_rec)
                                _pending_batch += 1
                                if _pending_batch >= _MICRO_BATCH_SIZE:
                                    _flush_batch()
                                continue

                            analysis = _local_crawler.analyze_page(
                                html, cand_url,
                                keyword=_q_keyword,
                                match_type=_q_match_type,
                                case_sensitive=_q_case_sensitive,
                                exact_match=_q_exact_match,
                            )

                            # Relaxed Date Filter: use raw_pub_date; undated live articles default published_at -> discovered_at UTC
                            pub_date = analysis.get("raw_pub_date") or analysis.get("published_date")
                            if pub_date and _site_since:
                                if pub_date.tzinfo is None:
                                    pub_date = pub_date.replace(tzinfo=timezone.utc)
                                if pub_date < _site_since:
                                    continue

                            ch = analysis.get("content_hash")
                            if ch and ch in seen_content_hashes:
                                _dup_count += 1
                                continue

                            matched_count_in_page = analysis.get("occurrences", 0)
                            is_matched = bool(matched_count_in_page > 0) if (not full_dump and _q_keyword) else True
                            st = "matched" if is_matched else "skipped"
                            hdr_meta = _local_crawler.last_response_headers.get(cand_url, {})

                            action, _upserted_row = upsert_crawled_article(
                                _isolated_db,
                                search_id=search_id,
                                url=cand_url,
                                domain=_domain,
                                title=analysis.get("title"),
                                full_content=analysis.get("full_content", ""),
                                snippet=analysis.get("snippet") or "",
                                description=analysis.get("description") or "",
                                author=analysis.get("author") or "Unknown",
                                language=analysis.get("language"),
                                image_url=analysis.get("image_url"),
                                image_links=analysis.get("image_links"),
                                video_links=analysis.get("video_links"),
                                published_date=pub_date,
                                discovered_at=datetime.now(timezone.utc),
                                status=st,
                                matched_keywords=([_q_keyword] if (_q_keyword and is_matched) else []),
                                relevance_score=100.0 if is_matched else 0.0,
                                simhash=analysis.get("simhash"),
                                etag=hdr_meta.get("etag"),
                                last_modified=hdr_meta.get("last_modified"),
                                occurrences=matched_count_in_page,
                                found_in_title=analysis.get("found_in_title", False),
                                found_in_description=analysis.get("found_in_description", False),
                                found_in_body=analysis.get("found_in_body", False),
                                found_in_url=analysis.get("found_in_url", False),
                                commit=False,
                            )
                            if ch:
                                seen_content_hashes.add(ch)
                            if action == "skipped_unchanged":
                                _dup_count += 1
                                _crawled_count += 1
                                continue

                            _pending_batch += 1
                            if _pending_batch >= _MICRO_BATCH_SIZE:
                                _flush_batch()
                            _crawled_count += 1
                            if is_matched:
                                _matched_count += 1
                                if action == "updated":
                                    _updated_count += 1
                                else:
                                    _inserted_count += 1

                        _flush_batch()
                    except Exception as _exc:
                        _error_msg = f"Single site generic crawl error: {_exc}"
                        print(f"[GenericCrawl] {_domain} error: {_error_msg}")
                    finally:
                        if _pending_batch > 0:
                            try:
                                _isolated_db.commit()
                            except Exception:
                                _isolated_db.rollback()
                        _local_crawler.close()
                        _isolated_db.close()

                _final_err = _error_msg or _seed_fetch_error
                _final_code = classify_failure_code(
                    "SOFT_TIMEOUT" if _hit_soft_deadline else _final_err,
                    urls_discovered=_urls_discovered_count,
                    matched=_matched_count,
                )
                return {
                    "crawled": _crawled_count,
                    "matched": _matched_count,
                    "new_articles": _inserted_count,
                    "updated_articles": _updated_count,
                    "duplicates": _dup_count,
                    "failed": _failed_count,
                    "urls_discovered": _urls_discovered_count,
                    "error": _final_err,
                    "error_code": _final_code,
                    "hit_soft_deadline": _hit_soft_deadline,
                }

            def _await_site_future_with_deadline(fut, timeout_sec: float):
                """Enforces independent per-site deadline using asyncio.wait_for with Future fallback."""
                import asyncio as _asyncio
                try:
                    async def _wait():
                        loop = _asyncio.get_running_loop()
                        wrapped = _asyncio.futures.wrap_future(fut, loop=loop)
                        return await _asyncio.wait_for(wrapped, timeout=timeout_sec)
                    return _asyncio.run(_wait())
                except _asyncio.TimeoutError as te:
                    raise FuturesTimeoutError(f"Per-site deadline {timeout_sec:.0f}s exceeded") from te
                except RuntimeError:
                    return fut.result(timeout=timeout_sec)

            def _dispatch_seed(
                _seed_url: str,
                is_retry: bool = False,
                retry_attempt: int = 1,
                previous_error: Optional[str] = None,
                queue_tag: str = "normal",
                tier_spec: Optional[Dict[str, Any]] = None,
                retry_collector: Optional[List[Dict[str, Any]]] = None,
                since_override: Optional[datetime] = None,
                first_result: Optional[Dict[str, Any]] = None,
            ):
                if is_job_stopped(search_id) or _queue_stop_event.is_set() or _shared_process_stop_event.is_set():
                    return

                _domain = bare_domain(_seed_url)
                _tier = tier_spec or TIER_BY_CATEGORY["B"]
                _site_timeout = float(_tier["timeout_s"])
                _site_soft_stop = float(_tier["soft_stop_s"])
                _tier_max_retries = int(_tier.get("max_retries", 0))
                if _tier.get("category") == "G":
                    # Cat G: 0 retries on clean EMPTY; up to 1 retry only for genuine transient errors
                    _effective_max_retries = min(1, _max_site_retries())
                else:
                    _effective_max_retries = min(_tier_max_retries, _max_site_retries())

                # 1. Prevent duplicate concurrent crawls (Section 6)
                _domain_acquired = False
                for _attempt in range(8):
                    if is_job_stopped(search_id) or _queue_stop_event.is_set() or _shared_process_stop_event.is_set():
                        return
                    if _acquire_crawling_domain(_domain):
                        _domain_acquired = True
                        break
                    time.sleep(2.0)

                if not _domain_acquired:
                    if queue_tag == "catch_up":
                        return  # keep the first-pass row untouched
                    print(f"[DuplicatePrevention] {_domain} is already active in another crawl; deferred safely.")
                    if _pipeline_run is not None:
                        _pipeline_run.site_start(_domain, seed_url=_seed_url)
                        _pipeline_run.site_finish(
                            _domain,
                            status="SKIPPED",
                            transport_notes=f"batch={_tier['batch_num']} cat={_tier['category']} timeout={int(_site_timeout)}s | queue={queue_tag} | duplicate locked",
                            error_message="Skipped: domain actively crawling in another concurrent run to prevent conflicts.",
                        )
                    if not is_retry:
                        _progress_update(_q_id, sites_done_delta=1)
                    return

                _policy = get_site_policy(_seed_url)
                _pre_net_flag = (_policy.get("network_flag") or "").upper()
                _pre_access = (_policy.get("access_status") or "").upper()

                def _record_site_finish(
                    status: str,
                    discovered: int = 0,
                    crawled: int = 0,
                    matched: int = 0,
                    failed: int = 0,
                    stored: int = 0,
                    new_articles: int = 0,
                    updated_articles: int = 0,
                    duplicates: int = 0,
                    err_msg: Optional[str] = None,
                ):
                    nonlocal _crawl_completed
                    _crawl_completed = True
                    if queue_tag == "catch_up" and first_result is not None:
                        _cu_improved = (
                            status in ("SUCCESS", "PARTIAL_SUCCESS")
                            and matched >= 1
                            and (first_result.get("status") == "EMPTY" or matched >= int(first_result.get("urls_matched") or 0))
                        )
                        if not _cu_improved:
                            # Never make a site worse: put the first-pass result back exactly as it was.
                            if _pipeline_run is not None:
                                _pipeline_run.site_finish(_domain, **first_result)
                            print(f"[CatchUp] {_domain}: no improvement ({status}, matched={matched}); first-pass result kept.")
                            return
                    _total_allowed_attempts = 1 + _effective_max_retries
                    _is_stopping_now = bool(is_job_stopped(search_id) or _queue_stop_event.is_set() or _shared_process_stop_event.is_set())
                    _elapsed_site_s = max(0, int(time.monotonic() - _site_exec_t0))
                    if status in ("EMPTY", "STALE"):
                        _err_code = "CLEAN_EMPTY"
                    elif status == "PARTIAL_SUCCESS":
                        _err_code = "PARTIAL_SUCCESS"
                    elif status == "FAILED":
                        _err_code = classify_failure_code(err_msg, urls_discovered=discovered, matched=matched)
                    else:
                        _err_code = None

                    _reason_sum = build_human_reason_summary(
                        status=status,
                        failure_class=_err_code,
                        site_meta=_policy,
                        duration_sec=_elapsed_site_s,
                        soft_stop_sec=int(_site_soft_stop),
                        timeout_sec=int(_site_timeout),
                        new_articles=new_articles,
                        updated_articles=updated_articles,
                        duplicates=duplicates,
                        error_message=err_msg,
                    )

                    _is_geo_no_vpn = bool(
                        _pre_net_flag == "GEO_BLOCKED_NO_VPN"
                        or _pre_access == "GEO_BLOCKED_NO_VPN"
                        or _err_code == "GEO_BLOCKED_NO_VPN"
                    )

                    if (
                        status == "FAILED"
                        and queue_tag not in ("second_chance", "catch_up")
                        and _err_code in _SECOND_CHANCE_CODES
                        and not _is_geo_no_vpn
                        and not _is_stopping_now
                        and not _is_known_blocked(_domain)
                    ):
                        with _recoverable_lock:
                            _second_chance_seeds.append({
                                "seed_url": _seed_url,
                                "domain": _domain,
                                "first_error": err_msg,
                                "tier_spec": _tier,
                            })

                    _target_retry_list = retry_collector if retry_collector is not None else _recoverable_failed_seeds
                    if _effective_max_retries > 0 and status == "FAILED" and not _is_geo_no_vpn and is_recoverable_failure(status, err_msg) and not _is_stopping_now:
                        if not is_retry:
                            note = f"batch={_tier['batch_num']} cat={_tier['category']} timeout={int(_site_timeout)}s | attempt=1/{_total_allowed_attempts} (queued for recovery)"
                            with _recoverable_lock:
                                _target_retry_list.append({
                                    "seed_url": _seed_url,
                                    "domain": _domain,
                                    "first_error": err_msg,
                                    "queue_tag": queue_tag,
                                    "tier_spec": _tier,
                                    "next_attempt": 2,
                                })
                        elif retry_attempt < _total_allowed_attempts:
                            with _recoverable_lock:
                                _target_retry_list.append({
                                    "seed_url": _seed_url,
                                    "domain": _domain,
                                    "first_error": err_msg or previous_error,
                                    "queue_tag": queue_tag,
                                    "tier_spec": _tier,
                                    "next_attempt": retry_attempt + 1,
                                })
                            note = f"batch={_tier['batch_num']} cat={_tier['category']} timeout={int(_site_timeout)}s | attempt={retry_attempt}/{_total_allowed_attempts} (retry queued)"
                        else:
                            note = f"batch={_tier['batch_num']} cat={_tier['category']} timeout={int(_site_timeout)}s | attempt={retry_attempt}/{_total_allowed_attempts} (retries exhausted)"
                    elif status == "FAILED":
                        reason_tag = "geo-blocked/no-vpn: no retry" if _is_geo_no_vpn else "permanent/fail-fast: no retry"
                        note = f"batch={_tier['batch_num']} cat={_tier['category']} timeout={int(_site_timeout)}s | {reason_tag}"
                    elif is_retry and status in ("SUCCESS", "PARTIAL_SUCCESS", "EMPTY", "STALE"):
                        note = f"batch={_tier['batch_num']} cat={_tier['category']} timeout={int(_site_timeout)}s | attempt={retry_attempt}/{_total_allowed_attempts} (recovered)"
                    else:
                        note = f"batch={_tier['batch_num']} cat={_tier['category']} timeout={int(_site_timeout)}s | soft_stop={int(_site_soft_stop)}s"
                    if queue_tag == "catch_up":
                        note = f"{note} | catch-up pass"

                    # Known, unfixable limitation (config/known_blocked_domains.json): store/display
                    # BLOCKED instead of FAILED. Only a final FAILED is relabelled (self-healing list).
                    _final_status = status
                    _final_reason = _reason_sum
                    if status == "FAILED" and _is_known_blocked(_domain):
                        _final_status = "BLOCKED"
                        _kb = _known_blocked_reason(_domain)
                        _final_reason = f"Known limitation, not a pipeline failure: {_kb}" if _kb else _reason_sum
                        note = f"{note} | known blocked (see config/known_blocked_domains.json)"

                    if _pipeline_run is not None:
                        _pipeline_run.site_finish(
                            _domain,
                            status=_final_status,
                            urls_discovered=discovered,
                            urls_crawled=crawled,
                            urls_matched=matched,
                            urls_failed=failed,
                            articles_stored=stored,
                            adapter_used=(_adapter_stats.get("adapter") if isinstance(_adapter_stats, dict) else None),
                            transport_notes=note,
                            error_message=err_msg,
                            batch_number=_tier["batch_num"],
                            batch_name=_tier["batch_name"],
                            site_timeout_sec=int(_site_timeout),
                            failure_class=_err_code,
                            reason_summary=_final_reason,
                            new_articles_count=new_articles,
                            updated_articles_count=updated_articles,
                            duplicate_urls_count=duplicates,
                        )

                    # Catch-up candidates: first-pass sites that ran out of their soft-stop budget.
                    try:
                        if (
                            env_bool("KS_CATCHUP_PASS", True)
                            and not is_retry
                            and queue_tag not in ("second_chance", "catch_up")
                            and not _is_stopping_now
                            and not _is_geo_no_vpn
                            and (
                                status == "PARTIAL_SUCCESS"
                                or (status == "EMPTY" and crawled == 0 and _site_soft_stop > 0
                                    and _elapsed_site_s >= 0.9 * _site_soft_stop)
                            )
                        ):
                            try:
                                _cu_since = _site_since
                            except NameError:
                                _cu_since = None
                            if _cu_since is not None:
                                with _recoverable_lock:
                                    _catchup_seeds.append({
                                        "seed_url": _seed_url,
                                        "domain": _domain,
                                        "tier_spec": _tier,
                                        "since": _cu_since,
                                        "first_status": status,
                                        "first_result": dict(
                                            status=status,
                                            urls_discovered=discovered,
                                            urls_crawled=crawled,
                                            urls_matched=matched,
                                            urls_failed=failed,
                                            articles_stored=stored,
                                            adapter_used=(_adapter_stats.get("adapter") if isinstance(_adapter_stats, dict) else None),
                                            transport_notes=note,
                                            error_message=err_msg,
                                            batch_number=_tier["batch_num"],
                                            batch_name=_tier["batch_name"],
                                            site_timeout_sec=int(_site_timeout),
                                            failure_class=_err_code,
                                            reason_summary=_reason_sum,
                                            new_articles_count=new_articles,
                                            updated_articles_count=updated_articles,
                                            duplicate_urls_count=duplicates,
                                        ),
                                    })
                    except Exception as _cu_reg_err:
                        print(f"[CatchUp] candidate registration skipped for {_domain}: {_cu_reg_err}")

                _adapter_stats: Dict[str, Any] = {}
                _site_exec_t0 = time.monotonic()
                try:
                    # 2. Per-website recency determination
                    with _db_session_sem:
                        _check_db = SessionLocal()
                        try:
                            _last_success = _get_domain_last_success_time(_check_db, _domain)
                        finally:
                            _check_db.close()

                    if _last_success is not None:
                        _site_since = _last_success - timedelta(hours=schedule_incremental_overlap_hours())
                    else:
                        _site_since = datetime.now(timezone.utc) - timedelta(days=no_keyword_max_age_days())

                    if _q_date_range_start and not _q_schedule_id:
                        _site_since = _q_date_range_start
                    if since_override is not None:
                        _site_since = since_override  # catch-up: keep the ORIGINAL recency window

                    if _pipeline_run is not None and queue_tag == "catch_up":
                        # Do NOT flip the stored row to RUNNING: if the service were restarted mid catch-up,
                        # reconcile_stale_pipeline_runs() would turn it into FAILED. Only restart the in-memory timer.
                        try:
                            _pipeline_run.reset_site_timer(_domain)
                        except Exception:
                            pass
                    elif _pipeline_run is not None:
                        _pipeline_run.site_start(
                            _domain,
                            seed_url=_seed_url,
                            source_id=_policy.get("id"),
                            batch_number=_tier["batch_num"],
                            batch_name=_tier["batch_name"],
                            site_timeout_sec=int(_site_timeout),
                        )
                    _progress_update(_q_id, current_site=_seed_url)

                    _deadline_blown = threading.Event()
                    _handled_count = None
                    _crawl_completed = False

                    def _count_site_rows_in_db() -> Tuple[int, int]:
                        try:
                            with _db_session_sem:
                                with SessionLocal() as _check_db:
                                    m = _check_db.scalar(
                                        select(func.count(CrawledURL.id)).where(
                                            CrawledURL.search_id == _q_id,
                                            CrawledURL.domain == _domain,
                                            CrawledURL.status == "matched",
                                        )
                                    ) or 0
                                    c = _check_db.scalar(
                                        select(func.count(CrawledURL.id)).where(
                                            CrawledURL.search_id == _q_id,
                                            CrawledURL.domain == _domain,
                                        )
                                    ) or 0
                                    return int(m), int(c)
                        except Exception:
                            return 0, 0

                    # Check if domain has registered adapter
                    from backend.adapters.registry import get_adapter_for_domain
                    if get_adapter_for_domain(_domain) is not None:
                        _soft_timer = threading.Timer(_site_soft_stop, _deadline_blown.set)
                        _soft_timer.daemon = True
                        _soft_timer.start()
                        _seed_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"Site-{_domain[:15]}")
                        try:
                            _fut_ad = _seed_pool.submit(
                                _run_adapter_crawl_isolated, _seed_url, _deadline_blown, _site_since, _adapter_stats
                            )
                            _handled_count = _await_site_future_with_deadline(_fut_ad, _site_timeout)
                        except FuturesTimeoutError:
                            _deadline_blown.set()
                            _site_matched, _site_crawled = _count_site_rows_in_db()
                            if _site_matched >= 1:
                                _p_msg = f"[PARTIAL_SUCCESS] {_domain} hit hard timeout ({_site_timeout:.0f}s) with {_site_matched} article(s) persisted."
                                _record_site_finish(
                                    "PARTIAL_SUCCESS",
                                    discovered=_adapter_stats.get("urls_discovered", _site_crawled),
                                    crawled=_site_crawled,
                                    matched=_site_matched,
                                    failed=0,
                                    stored=_site_matched,
                                    err_msg=_p_msg,
                                )
                            else:
                                _timeout_msg = f"[HARD_TIMEOUT] Adapter {_domain} exceeded {_site_timeout:.0f}s budget."
                                if _pipeline_run is not None:
                                    _pipeline_run.warning(_timeout_msg)
                                _record_site_finish(
                                    "FAILED",
                                    discovered=_adapter_stats.get("urls_discovered", 0),
                                    crawled=_site_crawled,
                                    matched=0,
                                    failed=1,
                                    stored=0,
                                    err_msg=_timeout_msg,
                                )
                        except Exception as _site_exc:
                            _site_matched, _site_crawled = _count_site_rows_in_db()
                            _err_code = classify_failure_code(str(_site_exc), urls_discovered=_adapter_stats.get("urls_discovered", 0), matched=_site_matched)
                            _err_msg = f"[{_err_code}] Site crawl error: {_site_exc}"
                            if _site_matched >= 1 and _deadline_blown.is_set():
                                _record_site_finish(
                                    "PARTIAL_SUCCESS",
                                    discovered=_adapter_stats.get("urls_discovered", _site_crawled),
                                    crawled=_site_crawled,
                                    matched=_site_matched,
                                    failed=0,
                                    stored=_site_matched,
                                    err_msg=_err_msg,
                                )
                            else:
                                _record_site_finish(
                                    "FAILED",
                                    discovered=_adapter_stats.get("urls_discovered", 0),
                                    crawled=_site_crawled,
                                    matched=_site_matched,
                                    failed=1,
                                    stored=_site_matched,
                                    err_msg=_err_msg,
                                )
                        finally:
                            _soft_timer.cancel()
                            _seed_pool.shutdown(wait=False)

                        if not _crawl_completed and _handled_count is not None:
                            _ad_disc = _adapter_stats.get("urls_discovered", _handled_count)
                            _ad_ins = _adapter_stats.get("inserted_count", _handled_count)
                            _ad_upd = _adapter_stats.get("updated_count", 0)
                            _ad_dups = _adapter_stats.get("duplicates_count", _adapter_stats.get("unchanged_count", 0))
                            _ad_stopped = bool(_adapter_stats.get("stopped_by_deadline"))
                            _ad_err = _adapter_stats.get("error")
                            if _handled_count > 0:
                                if _ad_stopped:
                                    _record_site_finish(
                                        "PARTIAL_SUCCESS",
                                        discovered=_ad_disc,
                                        crawled=_handled_count + _ad_dups,
                                        matched=_handled_count,
                                        failed=0,
                                        stored=_handled_count,
                                        new_articles=_ad_ins,
                                        updated_articles=_ad_upd,
                                        duplicates=_ad_dups,
                                        err_msg=f"[PARTIAL_SUCCESS] Reached soft_stop ({_site_soft_stop:.0f}s) with {_handled_count} article(s) persisted.",
                                    )
                                else:
                                    _record_site_finish(
                                        "SUCCESS",
                                        discovered=_ad_disc,
                                        crawled=_handled_count + _ad_dups,
                                        matched=_handled_count,
                                        failed=0,
                                        stored=_handled_count,
                                        new_articles=_ad_ins,
                                        updated_articles=_ad_upd,
                                        duplicates=_ad_dups,
                                    )
                            elif _ad_dups > 0 and not _ad_err:
                                _record_site_finish(
                                    "EMPTY",
                                    discovered=_ad_disc,
                                    crawled=_ad_dups,
                                    matched=0,
                                    failed=0,
                                    stored=0,
                                    new_articles=0,
                                    updated_articles=0,
                                    duplicates=_ad_dups,
                                    err_msg=f"[CLEAN_EMPTY] HTTP 200 — all {_ad_dups} discovered URL(s) already exist unchanged.",
                                )
                            elif _ad_err:
                                _ac = classify_failure_code(_ad_err, urls_discovered=_ad_disc, matched=0)
                                _record_site_finish(
                                    "FAILED",
                                    discovered=_ad_disc,
                                    crawled=0,
                                    matched=0,
                                    failed=1,
                                    stored=0,
                                    duplicates=_ad_dups,
                                    err_msg=f"[{_ac}] {_ad_err}",
                                )
                            else:
                                _record_site_finish(
                                    "EMPTY",
                                    discovered=_ad_disc,
                                    crawled=0,
                                    matched=0,
                                    failed=0,
                                    stored=0,
                                    err_msg="[CLEAN_EMPTY] Adapter ran successfully; no new matching content found in recency window.",
                                )

                    # Fallback or native generic site execution
                    if not _crawl_completed:
                        _is_ad_fallback = bool(
                            _adapter_stats.get("from_adapter_zero_match")
                            or (_handled_count is None and get_adapter_for_domain(_domain) is not None)
                        )
                        _adapter_prior_err = _adapter_stats.get("error")
                        _gen_deadline_blown = threading.Event()
                        _gen_soft_timer = threading.Timer(_site_soft_stop, _gen_deadline_blown.set)
                        _gen_soft_timer.daemon = True
                        _gen_soft_timer.start()
                        _gen_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"Gen-{_domain[:15]}")
                        try:
                            _fut_gen = _gen_pool.submit(
                                _run_generic_site_crawl_isolated,
                                _seed_url,
                                _gen_deadline_blown,
                                _site_since,
                                soft_stop_seconds=_site_soft_stop,
                                hard_timeout_seconds=_site_timeout,
                                from_adapter_fallback=_is_ad_fallback,
                            )
                            _gen_stats = _await_site_future_with_deadline(_fut_gen, _site_timeout)
                            _crawled = _gen_stats.get("crawled", 0)
                            _matched = _gen_stats.get("matched", 0)
                            _g_ins = _gen_stats.get("new_articles", _matched)
                            _g_upd = _gen_stats.get("updated_articles", 0)
                            _g_dups = _gen_stats.get("duplicates", 0)
                            _failed = _gen_stats.get("failed", 0)
                            _disc = _gen_stats.get("urls_discovered", _crawled)
                            _err = _gen_stats.get("error") or (_adapter_prior_err if _matched == 0 and _disc == 0 else None)
                            _hit_soft = bool(_gen_stats.get("hit_soft_deadline"))

                            if _hit_soft and _matched >= 1:
                                _record_site_finish(
                                    "PARTIAL_SUCCESS",
                                    discovered=_disc,
                                    crawled=_crawled,
                                    matched=_matched,
                                    failed=_failed,
                                    stored=_matched,
                                    new_articles=_g_ins,
                                    updated_articles=_g_upd,
                                    duplicates=_g_dups,
                                    err_msg=f"[PARTIAL_SUCCESS] Generic crawl hit soft_stop ({_site_soft_stop:.0f}s) with {_matched} article(s) persisted.",
                                )
                            elif _hit_soft and _matched == 0:
                                _record_site_finish(
                                    "FAILED",
                                    discovered=_disc,
                                    crawled=_crawled,
                                    matched=0,
                                    failed=_failed or 1,
                                    stored=0,
                                    duplicates=_g_dups,
                                    err_msg=f"[SOFT_TIMEOUT] Reached soft_stop ({_site_soft_stop:.0f}s) with 0 matched articles.",
                                )
                            elif _crawled > 0 or _g_dups > 0:
                                if _matched > 0:
                                    _record_site_finish(
                                        "SUCCESS",
                                        discovered=_disc,
                                        crawled=_crawled,
                                        matched=_matched,
                                        failed=_failed,
                                        stored=_matched,
                                        new_articles=_g_ins,
                                        updated_articles=_g_upd,
                                        duplicates=_g_dups,
                                    )
                                else:
                                    _record_site_finish(
                                        "EMPTY",
                                        discovered=_disc,
                                        crawled=_crawled,
                                        matched=0,
                                        failed=_failed,
                                        stored=0,
                                        duplicates=_g_dups,
                                        err_msg="[CLEAN_EMPTY] Generic crawl finished; 0 new articles in recency window.",
                                    )
                            elif _failed > 0 or _err:
                                _gc = classify_failure_code(_err, urls_discovered=_disc, matched=0)
                                _err_formatted = _err if (_err and _err.startswith("[")) else f"[{_gc}] {_err or f'{_failed} page(s) failed during crawl.'}"
                                _record_site_finish(
                                    "FAILED",
                                    discovered=_disc,
                                    crawled=0,
                                    matched=0,
                                    failed=_failed or 1,
                                    err_msg=_err_formatted,
                                )
                            else:
                                _record_site_finish(
                                    "EMPTY",
                                    discovered=_disc,
                                    crawled=0,
                                    matched=0,
                                    failed=0,
                                    stored=0,
                                    err_msg="[CLEAN_EMPTY] No new article content discovered within recency window.",
                                )
                        except FuturesTimeoutError:
                            _gen_deadline_blown.set()
                            _site_matched, _site_crawled = _count_site_rows_in_db()
                            if _site_matched >= 1:
                                _p_msg = f"[PARTIAL_SUCCESS] {_domain} hit hard timeout ({_site_timeout:.0f}s) with {_site_matched} article(s) persisted."
                                _record_site_finish(
                                    "PARTIAL_SUCCESS",
                                    discovered=_site_crawled,
                                    crawled=_site_crawled,
                                    matched=_site_matched,
                                    failed=0,
                                    stored=_site_matched,
                                    err_msg=_p_msg,
                                )
                            else:
                                _t_msg = f"[HARD_TIMEOUT] GenericCrawl {_domain} exceeded {_site_timeout:.0f}s budget."
                                if _pipeline_run is not None:
                                    _pipeline_run.warning(_t_msg)
                                _record_site_finish(
                                    "FAILED",
                                    discovered=_site_crawled,
                                    crawled=_site_crawled,
                                    matched=0,
                                    failed=1,
                                    stored=0,
                                    err_msg=_t_msg,
                                )
                        except Exception as _g_exc:
                            _gc = classify_failure_code(str(_g_exc))
                            _ge_msg = f"[{_gc}] Generic crawl error for {_domain}: {_g_exc}"
                            _record_site_finish(
                                "FAILED",
                                discovered=0,
                                crawled=0,
                                matched=0,
                                failed=1,
                                err_msg=_ge_msg,
                            )
                        finally:
                            _gen_soft_timer.cancel()
                            _gen_pool.shutdown(wait=False)

                    if not is_retry:
                        _progress_update(_q_id, sites_done_delta=1)
                finally:
                    _release_crawling_domain(_domain)

            import os as _os_vpn
            _disable_vpn = _os_vpn.environ.get("KS_DISABLE_VPN", "false").lower() == "true"
            _config_vpn_urls = _load_vpn_flagged_urls_from_config()

            def _should_abort_now() -> bool:
                return bool(is_job_stopped(search_id) or _queue_stop_event.is_set() or _shared_process_stop_event.is_set())

            # Build historical per-domain duration/status cache once for dynamic tiering (Batches 1-7)
            _hist_durs: Dict[str, List[float]] = {}
            _hist_sts: Dict[str, List[str]] = {}
            try:
                with _db_session_sem:
                    with SessionLocal() as _hdb:
                        from backend.models import PipelineRunSite
                        _hrows = _hdb.execute(
                            select(
                                PipelineRunSite.domain,
                                PipelineRunSite.status,
                                PipelineRunSite.duration_seconds,
                            ).order_by(PipelineRunSite.id.desc()).limit(2500)
                        ).all()
                        for _hdom, _hst, _hdur in _hrows:
                            if len(_hist_sts.get(_hdom, [])) < 6:
                                _hist_sts.setdefault(_hdom, []).append(_hst)
                                if _hdur is not None:
                                    _hist_durs.setdefault(_hdom, []).append(float(_hdur))
            except Exception as _hexc:
                print(f"[BatchPlanner] Warning reading historical site stats: {_hexc}")

            _total_batches = len(BATCH_EXECUTION_TIERS)
            _use_batch_tiers = env_bool("KS_ENABLE_BATCH_TIERS", True)
            if _use_batch_tiers:
                _batch_buckets: Dict[int, List[Tuple[str, Dict[str, Any]]]] = {t["batch_num"]: [] for t in BATCH_EXECUTION_TIERS}
                for _su in _seed_urls:
                    _sdom = bare_domain(_su)
                    _spol = get_site_policy(_su)
                    _tier = resolve_site_tier(_spol, _hist_durs.get(_sdom), _hist_sts.get(_sdom))
                    _batch_buckets[_tier["batch_num"]].append((_su, _tier))

                for _tier_def in BATCH_EXECUTION_TIERS:
                    _bnum = _tier_def["batch_num"]
                    _items = _batch_buckets.get(_bnum) or []
                    if not _items or _should_abort_now():
                        continue
                    _cat_d_only = all(x[1].get("category") == "D" for x in _items)
                    _target_conc = 3 if _cat_d_only else int(_tier_def["concurrency"])
                    _bconc = max(1, min(_target_conc, get_db_session_pool_cap()))
                    _batch_retries: List[Dict[str, Any]] = []
                    print(
                        f"[Batch {_bnum}/{_total_batches}] Starting {_tier_def['batch_name']}: {len(_items)} site(s), "
                        f"concurrency={_bconc}, timeout={_tier_def.get('timeout_label') or str(_tier_def['timeout_s']) + 's'}"
                    )
                    if _pipeline_run is not None:
                        _pipeline_run.info(
                            f"[Batch {_bnum}/{_total_batches}] {_tier_def['batch_name']}: {len(_items)} site(s) | "
                            f"conc={_bconc}, timeout={_tier_def.get('timeout_label') or str(_tier_def['timeout_s']) + 's'}"
                        )
                    query.status_message = f"{_tier_def['batch_name']} ({len(_items)} sites)"
                    db.commit()

                    with ThreadPoolExecutor(max_workers=_bconc, thread_name_prefix=f"Batch{_bnum}") as _bpool:
                        _bfuts = [
                            _bpool.submit(
                                _dispatch_seed,
                                _su,
                                queue_tag=f"batch_{_bnum}",
                                tier_spec=_stier,
                                retry_collector=_batch_retries,
                            )
                            for _su, _stier in _items
                        ]
                        for _bf in as_completed(_bfuts):
                            if _should_abort_now():
                                for _pf in _bfuts:
                                    _pf.cancel()
                                break
                            try:
                                _bf.result()
                            except Exception as _berr:
                                print(f"[Batch {_bnum}] Worker error: {_berr}")

                    # Per-batch bounded transient recovery retries (strictly respecting retry_policy)
                    _b_backoff_list = _tier_def.get("backoff_seconds") or []
                    _b_round = 1
                    _b_allowed_rounds = min(
                        (1 if _tier_def["category"] == "G" else int(_tier_def.get("max_retries", 0))),
                        _max_site_retries(),
                    )
                    while _batch_retries and _b_round <= _b_allowed_rounds and not _should_abort_now():
                        _cur_retries = list(_batch_retries)
                        _batch_retries.clear()
                        _wait_s = _b_backoff_list[_b_round - 1] if (_b_round - 1) < len(_b_backoff_list) else compute_exponential_backoff(_b_round, 5.0)
                        print(f"[AutoRecovery][Batch {_bnum}] Round {_b_round}/{_b_allowed_rounds}: retrying {len(_cur_retries)} transient site(s) after {_wait_s}s backoff.")
                        if _pipeline_run is not None:
                            _pipeline_run.info(
                                f"[AutoRecovery] Batch {_bnum} retry round {_b_round}/{_b_allowed_rounds} for {len(_cur_retries)} site(s)."
                            )
                        if _wait_s > 0:
                            time.sleep(_wait_s)
                        if _should_abort_now():
                            break
                        with ThreadPoolExecutor(max_workers=_bconc, thread_name_prefix=f"Batch{_bnum}Retry") as _rpool:
                            _rfuts = [
                                _rpool.submit(
                                    _dispatch_seed,
                                    item["seed_url"],
                                    is_retry=True,
                                    retry_attempt=item.get("next_attempt", _b_round + 1),
                                    previous_error=item["first_error"],
                                    queue_tag=f"batch_{_bnum}_retry",
                                    tier_spec=item.get("tier_spec") or _tier_def,
                                    retry_collector=_batch_retries,
                                )
                                for item in _cur_retries
                            ]
                            for _rf in as_completed(_rfuts):
                                if _should_abort_now():
                                    for _pf in _rfuts:
                                        _pf.cancel()
                                    break
                                try:
                                    _rf.result()
                                except Exception as _rerr:
                                    print(f"[AutoRecovery][Batch {_bnum}] Retry worker error: {_rerr}")
                        _b_round += 1

                # Second-chance pass: one last low-concurrency retry of sites that failed on a
                # transient-looking code, after a cool-down (see _SECOND_CHANCE_CODES above).
                # Sites that already failed in each of their last 5 runs are skipped: those are
                # deterministic (dead/blocked) and re-hitting them daily only adds load.
                if env_bool("KS_SECOND_CHANCE_PASS", True) and _second_chance_seeds and not _should_abort_now():
                    _sc_by_domain: Dict[str, Dict[str, Any]] = {}
                    for _sc in _second_chance_seeds:
                        _sc_by_domain.setdefault(_sc["domain"], _sc)
                    _sc_items: List[Dict[str, Any]] = []
                    _sc_skipped: List[str] = []
                    for _scdom, _sc in _sc_by_domain.items():
                        _hist5 = (_hist_sts.get(_scdom) or [])[:5]
                        if len(_hist5) >= 5 and all(s == "FAILED" for s in _hist5):
                            _sc_skipped.append(_scdom)
                        else:
                            _sc_items.append(_sc)
                    _sc_max = _env_int("KS_SECOND_CHANCE_MAX_SITES", 40) or 40
                    _sc_items = _sc_items[:_sc_max]
                    if _sc_items:
                        _sc_cool = float(_env_int("KS_SECOND_CHANCE_COOLDOWN_SECONDS", 90) or 0)
                        _sc_workers = max(1, _env_int("KS_SECOND_CHANCE_WORKERS", 2) or 2)
                        print(
                            f"[SecondChance] Retrying {len(_sc_items)} site(s) after {_sc_cool:.0f}s cool-down "
                            f"(workers={_sc_workers}); skipped {len(_sc_skipped)} persistently-failing: {_sc_skipped}"
                        )
                        if _pipeline_run is not None:
                            _pipeline_run.info(
                                f"[SecondChance] Retrying {len(_sc_items)} transient-failed site(s) "
                                f"(skipped {len(_sc_skipped)} that failed their last 5 runs)."
                            )
                        query.status_message = f"Second-chance retry ({len(_sc_items)} sites)"
                        db.commit()
                        _sc_waited = 0.0
                        while _sc_waited < _sc_cool and not _should_abort_now():
                            time.sleep(min(2.0, _sc_cool - _sc_waited))
                            _sc_waited += 2.0
                        if not _should_abort_now():
                            with ThreadPoolExecutor(max_workers=_sc_workers, thread_name_prefix="SecondChance") as _scpool:
                                _scfuts = [
                                    _scpool.submit(
                                        _dispatch_seed,
                                        _sc["seed_url"],
                                        is_retry=True,
                                        retry_attempt=2,
                                        previous_error=_sc["first_error"],
                                        queue_tag="second_chance",
                                        tier_spec=_sc["tier_spec"],
                                        retry_collector=[],
                                    )
                                    for _sc in _sc_items
                                ]
                                for _scf in as_completed(_scfuts):
                                    if _should_abort_now():
                                        for _pf in _scfuts:
                                            _pf.cancel()
                                        break
                                    try:
                                        _scf.result()
                                    except Exception as _scerr:
                                        print(f"[SecondChance] Worker error: {_scerr}")

                # Catch-up pass: sites that stopped at their per-site soft-stop (PARTIAL_SUCCESS, or EMPTY with
                # nothing crawled) get ONE more run with a larger budget, using the idle time left in the schedule
                # window, and with their ORIGINAL recency window. Anything that is not a clear improvement keeps
                # its first-pass result. Fully guarded: an error here can never affect the first-pass results.
                if env_bool("KS_CATCHUP_PASS", True) and _catchup_seeds and not _should_abort_now():
                    try:
                        _cu_by_domain: Dict[str, Dict[str, Any]] = {}
                        for _cu in _catchup_seeds:
                            _cu_by_domain[_cu["domain"]] = _cu
                        _cu_items = sorted(
                            _cu_by_domain.values(),
                            key=lambda _x: 0 if _x["first_status"] == "PARTIAL_SUCCESS" else 1,
                        )
                        _cu_items = _cu_items[: (_env_int("KS_CATCHUP_MAX_SITES", 60) or 60)]
                        _cu_window = float(_env_int("KS_CATCHUP_WINDOW_SECONDS", 25200) or 25200)
                        _cu_site_to = float(_env_int("KS_CATCHUP_SITE_TIMEOUT_SECONDS", 600) or 600)
                        _cu_min_left = float(_env_int("KS_CATCHUP_MIN_REMAINING_SECONDS", 150) or 150)
                        _cu_workers = max(1, _env_int("KS_CATCHUP_WORKERS", 3) or 3)
                        print(
                            f"[CatchUp] Re-running {len(_cu_items)} time-limited site(s) with up to {_cu_site_to:.0f}s each "
                            f"(workers={_cu_workers}, window {_cu_window:.0f}s)."
                        )
                        if _pipeline_run is not None:
                            _pipeline_run.info(f"[CatchUp] Re-running {len(_cu_items)} site(s) that stopped at their time limit.")
                        query.status_message = f"Catch-up pass ({len(_cu_items)} time-limited sites)"
                        db.commit()

                        def _cu_run(_it):
                            _left = _cu_window - (time.monotonic() - _catchup_t0)
                            if _left < _cu_min_left or _should_abort_now():
                                return
                            _to = max(30.0, min(_cu_site_to, _left - 30.0))
                            _tier_cu = dict(_it["tier_spec"])
                            _tier_cu["timeout_s"] = int(_to)
                            _tier_cu["soft_stop_s"] = int(max(20.0, _to - 40.0))
                            _tier_cu["max_retries"] = 0
                            _dispatch_seed(
                                _it["seed_url"],
                                is_retry=True,
                                retry_attempt=1,
                                previous_error=None,
                                queue_tag="catch_up",
                                tier_spec=_tier_cu,
                                retry_collector=[],
                                since_override=_it["since"],
                                first_result=_it["first_result"],
                            )

                        with ThreadPoolExecutor(max_workers=_cu_workers, thread_name_prefix="CatchUp") as _cupool:
                            _cufuts = [_cupool.submit(_cu_run, _it) for _it in _cu_items]
                            for _cuf in as_completed(_cufuts):
                                if _should_abort_now():
                                    for _pf in _cufuts:
                                        _pf.cancel()
                                    break
                                try:
                                    _cuf.result()
                                except Exception as _cuerr:
                                    print(f"[CatchUp] Worker error (first-pass result kept): {_cuerr}")
                    except Exception as _cu_exc:
                        print(f"[CatchUp] Pass skipped due to error (first-pass results kept): {_cu_exc}")
            else:
                # Direct parallel execution path when batch tiers are disabled (no legacy VPN SKIPPED pre-filter)
                if _seed_urls and not _should_abort_now():
                    with ThreadPoolExecutor(max_workers=_site_workers, thread_name_prefix="SiteWorker") as site_pool:
                        _site_futures = [site_pool.submit(_dispatch_seed, u, queue_tag="normal") for u in _seed_urls]
                        for _fut in as_completed(_site_futures):
                            if _should_abort_now():
                                for _pf in _site_futures:
                                    _pf.cancel()
                                break
                            try:
                                _fut.result()
                            except Exception as _w_err:
                                print(f"[SiteWorker] Worker pool error: {_w_err}")

            query.direct_urls = ""
            db.commit()

        if query.source_type == "direct":
            raw_direct_urls = [line.strip() for line in (query.direct_urls or "").split("\n") if line.strip()]
            unique_raw_urls = list(dict.fromkeys(raw_direct_urls))
            if _is_no_keyword_config_query(query):
                # No keyword provided (Scrape All / config-file mode): run
                # full keyword-independent discovery (sitemap, RSS, homepage,
                # category, multi-level crawl) upfront, as before.
                print(f"[Direct Discovery] Running keyword-independent discovery for {len(unique_raw_urls)} unique URLs...")
                pre_discovered_candidates, pre_discovered_domains = run_direct_discovery(unique_raw_urls, query)
                _total_candidates = sum(len(v) for v in pre_discovered_candidates.values())
                _progress_update(search_id, candidate_urls=_total_candidates, queued=_total_candidates,
                                  crawler_started=1)
            else:
                # A keyword is active: do NOT run full-site discovery
                # upfront. Each keyword is resolved in _process_single_keyword
                # via native site search first, then a search-engine
                # fallback, and only drops to full discovery if both fail.
                print(f"[Keyword Search] Deferring full-site discovery for {len(unique_raw_urls)} unique URL(s); "
                      f"attempting native site search / search-engine fallback first...")
                pre_discovered_candidates = None
                pre_discovered_domains = None
        elif query.source_type == "sitemap":
            from backend.sitemap_discovery import discover_from_sitemap
            base_url = (query.direct_urls or "").strip().splitlines()[0].strip()
            domain_val = bare_domain(base_url)
            if _pipeline_run is not None:
                _pipeline_run.site_start(domain_val, seed_url=base_url)
            print(f"[Sitemap Discovery] Pre-discovering URLs from sitemap: {base_url} ...")
            sitemap_urls = list(dict.fromkeys(
                discover_from_sitemap(base_url, max_urls=_sitemap_max_urls(), cutoff_date=_query_cutoff_date, allowed_domain=domain_val)
            ))
            pre_discovered_candidates = {base_url: sitemap_urls}
            pre_discovered_domains = {domain_val}
        elif query.source_type == "feed":
            from backend.sitemap_discovery import discover_from_feeds
            base_url = (query.direct_urls or "").strip().splitlines()[0].strip()
            domain_val = bare_domain(base_url)
            if _pipeline_run is not None:
                _pipeline_run.site_start(domain_val, seed_url=base_url)
            print(f"[Feed Discovery] Pre-discovering URLs from feed: {base_url} ...")
            feed_urls = list(dict.fromkeys(
                discover_from_feeds(base_url, max_urls=_feed_max_urls(), cutoff_date=_query_cutoff_date, allowed_domain=domain_val)
            ))
            pre_discovered_candidates = {base_url: feed_urls}
            pre_discovered_domains = {domain_val}

        # Parallel keyword processing
        # Keywords are independent; run them concurrently to eliminate N×serial cost.
        # Shared dedup state is protected by seen_lock.
        seen_lock = threading.Lock()
        import os
        _kw_max_workers = min(len(keywords_list), int(
            os.environ.get("KS_MAX_KEYWORD_WORKERS", "8")
        ))

        # 1. DISCOVERY PHASE
        # Concurrently discover all candidate URLs across all keywords.
        keyword_candidates = {}
        kw_pool = ThreadPoolExecutor(max_workers=_kw_max_workers, thread_name_prefix="KWDiscover")
        try:
            kw_futures = {
                kw_pool.submit(
                    _process_single_keyword,
                    search_id=search_id,
                    kw=kw,
                    query=query,
                    languages_filter=languages_filter,
                    seen_content_hashes=seen_content_hashes,
                    seen_simhashes=seen_simhashes,
                    seen_lock=seen_lock,
                    total_keyword_count=len(keywords_list),
                    pre_discovered_candidates=pre_discovered_candidates,
                    pre_discovered_domains=pre_discovered_domains,
                    discover_only=True,
                ): kw
                for kw in keywords_list
                if not (_queue_stop_event.is_set() or is_job_stopped(search_id))
            }
            for fut in as_completed(kw_futures):
                if _queue_stop_event.is_set() or is_job_stopped(search_id):
                    for f in kw_futures:
                        f.cancel()
                    break
                kw_label = kw_futures[fut]
                try:
                    candidates = fut.result()
                    keyword_candidates[kw_label] = candidates if isinstance(candidates, list) else []
                except Exception as kw_err:
                    print(f"[ERROR] Discovery worker '{kw_label}' raised: {kw_err}")
                    keyword_candidates[kw_label] = []
        finally:
            wait_on_shutdown = not (is_job_stopped(search_id) or _queue_stop_event.is_set())
            kw_pool.shutdown(wait=wait_on_shutdown)

        # Discovery is complete and CrawledURL rows now exist to sync — start
        # the wall-clock incremental PostgreSQL sync scheduler only now
        # (Issue 1). Starting it during discovery just produced repeated
        # "[Incremental Sync] Exporting 0 new record(s)" noise since nothing
        # had been crawled yet. Stopped unconditionally in the outer
        # `finally` below regardless of how the job ends.
        _start_periodic_sync(search_id)

        # Classify candidate URLs to see if we have Chinese or normal URLs
        has_chinese = False
        has_normal = False
        
        for kw_label, cand_list in keyword_candidates.items():
            for url in (cand_list or []):
                if url and is_chinese_url(url):
                    has_chinese = True
                elif url:
                    has_normal = True

        # Direct egress execution (removes legacy VPN pre-filter skip unless explicit VPN phase forced)
        import os as _os_env
        disable_vpn = _os_env.environ.get("KS_DISABLE_VPN", "false").lower() == "true" or env_bool("KS_ENABLE_BATCH_TIERS", True)

        # Phase flags
        run_vpn_phase = has_chinese and not disable_vpn and not (_queue_stop_event.is_set() or is_job_stopped(search_id))
        run_normal_phase = (has_normal or (has_chinese and disable_vpn)) and not (_queue_stop_event.is_set() or is_job_stopped(search_id))

        import backend.expressvpn_router as evpn

        # Phase 1: VPN Phase
        if run_vpn_phase:
            query.status_message = "Connecting to Singapore VPN..."
            db.commit()
            
            _vpn_phase_deadline = time.time() + _vpn_phase_max_seconds()
            try:
                with evpn.VPNLockContext() as lock:
                    evpn.connect_singapore_with_retry()

                    query.status_message = "Crawling Chinese sources via Singapore"
                    db.commit()

                    # Run crawls for Chinese URLs in parallel
                    kw_pool = ThreadPoolExecutor(max_workers=_kw_max_workers, thread_name_prefix="KWVPN")
                    try:
                        mark_comp = not run_normal_phase
                        kw_futures = {
                            kw_pool.submit(
                                _process_single_keyword,
                                search_id=search_id,
                                kw=kw,
                                query=query,
                                languages_filter=languages_filter,
                                seen_content_hashes=seen_content_hashes,
                                seen_simhashes=seen_simhashes,
                                seen_lock=seen_lock,
                                total_keyword_count=len(keywords_list),
                                pre_discovered_candidates=pre_discovered_candidates,
                                pre_discovered_domains=pre_discovered_domains,
                                crawl_only=True,
                                chinese_only=True,
                                discovered_urls=keyword_candidates.get(kw) or [],
                                mark_completed=mark_comp,
                            ): kw
                            for kw in keywords_list
                            if not (_queue_stop_event.is_set() or is_job_stopped(search_id))
                        }
                        for fut in as_completed(kw_futures):
                            if _queue_stop_event.is_set() or is_job_stopped(search_id):
                                for f in kw_futures:
                                    f.cancel()
                                break
                            if time.time() > _vpn_phase_deadline:
                                _vpn_timeout_msg = (
                                    f"[VPN Phase] Exceeded {_vpn_phase_max_seconds()}s budget -- "
                                    "leaving remaining Chinese URLs pending for a future run "
                                    "instead of starving the Normal Phase."
                                )
                                print(_vpn_timeout_msg)
                                if _pipeline_run is not None:
                                    _pipeline_run.warning(_vpn_timeout_msg)
                                for f in kw_futures:
                                    f.cancel()
                                break
                            kw_label = kw_futures[fut]
                            try:
                                fut.result()
                            except Exception as kw_err:
                                print(f"[ERROR] VPN crawl worker '{kw_label}' raised: {kw_err}")
                    finally:
                        wait_on_shutdown = not (is_job_stopped(search_id) or _queue_stop_event.is_set())
                        kw_pool.shutdown(wait=wait_on_shutdown)
                    
                    query.status_message = "Disconnecting VPN..."
                    db.commit()
                    
                    evpn.disconnect()
                    evpn.verify_normal_ip()
                    
            except Exception as vpn_err:
                # Previously this gave up on the WHOLE VPN phase and marked
                # every pending Chinese URL "failed" outright the instant
                # evpn.connect_singapore() raised for ANY reason -- including
                # ExpressVPN simply not being logged into an account on this
                # host (confirmed live 2026-08-25: "This command requires a
                # logged in account" took down 20+ chinadaily.com.cn/cgtn.com/
                # fmprc.gov.cn subdomains in one run). Per this file's own
                # adapter-tier notes, most Chinese sources don't actually
                # need VPN at all -- curl_cffi's TLS impersonation already
                # gets past most of them directly (fmprc.gov.cn's own
                # declarative adapter fetches with 100% content retention
                # with no VPN involved). So: if the VPN connection itself
                # couldn't be established, don't give up on these URLs --
                # retry them through the exact same crawl path the Normal
                # Phase below uses, just without the VPN wrapper, and only
                # mark whatever's still pending afterward as genuinely
                # failed.
                print(f"[ERROR] VPN phase failed: {vpn_err} -- retrying Chinese sources without VPN")
                try:
                    _fallback_pool = ThreadPoolExecutor(max_workers=_kw_max_workers, thread_name_prefix="KWVPNFallback")
                    try:
                        _fallback_futures = {
                            _fallback_pool.submit(
                                _process_single_keyword,
                                search_id=search_id,
                                kw=kw,
                                query=query,
                                languages_filter=languages_filter,
                                seen_content_hashes=seen_content_hashes,
                                seen_simhashes=seen_simhashes,
                                seen_lock=seen_lock,
                                total_keyword_count=len(keywords_list),
                                pre_discovered_candidates=pre_discovered_candidates,
                                pre_discovered_domains=pre_discovered_domains,
                                crawl_only=True,
                                chinese_only=True,
                                discovered_urls=keyword_candidates.get(kw) or [],
                                mark_completed=not run_normal_phase,
                            ): kw
                            for kw in keywords_list
                            if not (_queue_stop_event.is_set() or is_job_stopped(search_id))
                        }
                        for fut in as_completed(_fallback_futures):
                            if _queue_stop_event.is_set() or is_job_stopped(search_id):
                                for f in _fallback_futures:
                                    f.cancel()
                                break
                            kw_label = _fallback_futures[fut]
                            try:
                                fut.result()
                            except Exception as kw_err:
                                print(f"[ERROR] No-VPN fallback crawl worker '{kw_label}' raised: {kw_err}")
                    finally:
                        _fallback_pool.shutdown(wait=not (is_job_stopped(search_id) or _queue_stop_event.is_set()))
                except Exception as fallback_err:
                    print(f"[ERROR] No-VPN fallback pass itself failed: {fallback_err}")

                # Gather whatever's STILL pending after the fallback attempt
                # and mark only those as genuinely failed.
                try:
                    db_fresh = SessionLocal()
                    chinese_urls = db_fresh.scalars(select(CrawledURL).where(
                        CrawledURL.search_id == search_id,
                        CrawledURL.status == "pending"
                    )).all()

                    failed_count = 0
                    for c_url in chinese_urls:
                        if is_chinese_url(c_url.url):
                            c_url.status = "failed"
                            c_url.error_message = f"VPN unavailable ({vpn_err}) and the no-VPN fallback fetch also failed."
                            failed_count += 1

                    if failed_count > 0:
                        db_fresh.execute(
                            update(SearchQuery)
                            .where(SearchQuery.id == search_id)
                            .values(
                                total_urls_crawled=SearchQuery.total_urls_crawled + failed_count
                            )
                        )
                        db_fresh.commit()
                    db_fresh.close()
                except Exception as db_err:
                    print(f"[ERROR] Failed to mark Chinese URLs as failed: {db_err}")

        # Phase 2: Normal Phase
        if run_normal_phase:
            query.status_message = "Crawling remaining sources"
            db.commit()

            kw_pool = ThreadPoolExecutor(max_workers=_kw_max_workers, thread_name_prefix="KWNormal")
            try:
                kw_futures = {
                    kw_pool.submit(
                        _process_single_keyword,
                        search_id=search_id,
                        kw=kw,
                        query=query,
                        languages_filter=languages_filter,
                        seen_content_hashes=seen_content_hashes,
                        seen_simhashes=seen_simhashes,
                        seen_lock=seen_lock,
                        total_keyword_count=len(keywords_list),
                        pre_discovered_candidates=pre_discovered_candidates,
                        pre_discovered_domains=pre_discovered_domains,
                        crawl_only=True,
                        chinese_only=None if disable_vpn else False,
                        discovered_urls=keyword_candidates.get(kw) or [],
                        mark_completed=True,
                    ): kw
                    for kw in keywords_list
                    if not (_queue_stop_event.is_set() or is_job_stopped(search_id))
                }
                for fut in as_completed(kw_futures):
                    if _queue_stop_event.is_set() or is_job_stopped(search_id):
                        for f in kw_futures:
                            f.cancel()
                        break
                    kw_label = kw_futures[fut]
                    try:
                        fut.result()
                    except Exception as kw_err:
                        print(f"[ERROR] Normal crawl worker '{kw_label}' raised: {kw_err}")
            finally:
                wait_on_shutdown = not (is_job_stopped(search_id) or _queue_stop_event.is_set())
                kw_pool.shutdown(wait=wait_on_shutdown)

        # Clean up remaining pending URLs
        pending_urls = db.scalars(select(CrawledURL).where(
            CrawledURL.search_id == search_id,
            CrawledURL.status == "pending"
        )).all()
        for p_url in pending_urls:
            # These rows were NEVER actually fetched -- "failed" (not
            # "skipped") so the cross-run reuse lookup's
            # status.in_(("matched", "skipped", "duplicate")) filter
            # excludes them at the source, instead of relying solely on the
            # _NEVER_ACTUALLY_FETCHED_MARKERS error_message check to catch
            # them after the fact. Confirmed live: idsa.in/turdef.com/
            # nepjol.info were permanently starved of real re-crawls because
            # a prior "skipped" row here got reused as a legitimate prior
            # result on every subsequent run.
            p_url.status = "failed"
            p_url.error_message = "Crawl interrupted or skipped."
        if pending_urls:
            db.commit()

        # Recalculate and update total_urls_crawled
        crawled_count = db.execute(select(func.count(CrawledURL.id)).where(
            CrawledURL.search_id == search_id,
            CrawledURL.status != "pending"
        )).scalar() or 0
        matched_count = db.execute(select(func.count(CrawledURL.id)).where(
            CrawledURL.search_id == search_id,
            CrawledURL.status == "matched"
        )).scalar() or 0
        query.total_urls_crawled = crawled_count
        query.total_urls_matched = matched_count

        # Complete run if not stopped/aborted
        if is_job_stopped(search_id):
            _stop_reason = get_job_stop_reason(search_id) or "Manually stopped."
            query.status = "aborted"
            query.status_message = _stop_reason[:500]
            query.updated_at = datetime.now(timezone.utc)
            db.commit()

            if _pipeline_run is not None:
                _populate_pipeline_run_sites(_pipeline_run, db, search_id)
                _populate_pipeline_run_keywords(_pipeline_run, db, search_id)
                _pipeline_run.finish_aborted(_stop_reason)

            # Manual stop: perform one final synchronous synchronization so
            # whatever was matched before the stop still lands in scraped_news.
            try:
                _maybe_trigger_incremental_sync(search_id, force=True, blocking=True)
                print(f"[PostgreSQL Final Sync] Completed final sync after manual stop for search {search_id}.")
            except Exception as pg_err:
                print(f"[PostgreSQL Final Sync Warning] Failed final sync after stop for search {search_id}: {pg_err}")
            finally:
                _clear_sync_state(search_id)
        elif not _queue_stop_event.is_set():
            query.status = "completed"
            query.status_message = None
            query.updated_at = datetime.now(timezone.utc)
            db.commit()

            if _pipeline_run is not None:
                _sites_failed = _populate_pipeline_run_sites(_pipeline_run, db, search_id)
                _populate_pipeline_run_keywords(_pipeline_run, db, search_id)
                # Mirrors the reference's 3-way rule (app.md 3.1/Phase 2):
                # an empty run with zero failed sites is still a SUCCESS,
                # not a FAILURE -- only an actual failed site makes it
                # partial.
                # Canonical per-site failed count from deduplicated pipeline_run_sites rows
                _total_sites_failed = _sites_failed
                _pipeline_run._counters["sites_failed"] = _sites_failed
                if _total_sites_failed > 0:
                    _pipeline_run.finish_partial_success(f"{_total_sites_failed} site(s) failed.")
                else:
                    _pipeline_run.finish_success("Completed normally.")

            # Final synchronization — kept as a safety reconciliation pass even
            # though incremental sync ran throughout the crawl, in case the last
            # batch of matches hadn't crossed a sync threshold yet.
            try:
                _maybe_trigger_incremental_sync(search_id, force=True, blocking=True)
                print(f"[PostgreSQL Final Sync] Successfully reconciled search {search_id} results.")
            except Exception as pg_err:
                print(f"[PostgreSQL Final Sync Warning] Failed final reconciliation sync for search {search_id}: {pg_err}")
            finally:
                _clear_sync_state(search_id)
        else:
            # Worker is shutting down mid-job (not a manual stop/abort) --
            # previously this left query.status at "processing" forever,
            # with no sync of whatever was already matched. Sync what we
            # have, then mark failed so a human/scheduler decides whether to
            # re-run it (no auto-retry).
            query.status = "failed"
            query.status_message = None
            query.error_message = "Queue worker shut down before this job finished."
            query.updated_at = datetime.now(timezone.utc)
            db.commit()

            if _pipeline_run is not None:
                _populate_pipeline_run_sites(_pipeline_run, db, search_id)
                _populate_pipeline_run_keywords(_pipeline_run, db, search_id)
                _pipeline_run.finish_failed("Queue worker shut down before this job finished.")
            try:
                _maybe_trigger_incremental_sync(search_id, force=True, blocking=True)
                print(f"[PostgreSQL Final Sync] Synced partial results for search {search_id} before worker shutdown.")
            except Exception as pg_err:
                print(f"[PostgreSQL Final Sync Warning] Failed final sync before shutdown for search {search_id}: {pg_err}")
            finally:
                _clear_sync_state(search_id)

    except Exception as e:
        # If `e` itself came from a failed flush/commit, the session is left
        # in "pending rollback" state -- any further use without rolling
        # back first raises PendingRollbackError, which previously escaped
        # this handler entirely (skipping the crash-recovery status update
        # and sync below, not just the pending_urls cleanup).
        try:
            db.rollback()
        except Exception:
            pass
        try:
            pending_urls = db.scalars(select(CrawledURL).where(
                CrawledURL.search_id == search_id,
                CrawledURL.status == "pending"
            )).all()
            for p_url in pending_urls:
                p_url.status = "failed"
                p_url.error_message = f"Queue worker crash: {str(e)}"
            db.commit()

            crawled_count = db.execute(select(func.count(CrawledURL.id)).where(
                CrawledURL.search_id == search_id,
                CrawledURL.status != "pending"
            )).scalar() or 0
            query.total_urls_crawled = crawled_count
        except Exception:
            pass

        query.status = "failed"
        query.status_message = None
        query.error_message = f"Queue Worker Error: {str(e)}"
        query.updated_at = datetime.now(timezone.utc)
        db.commit()

        if _pipeline_run is not None:
            try:
                _populate_pipeline_run_sites(_pipeline_run, db, search_id)
                _populate_pipeline_run_keywords(_pipeline_run, db, search_id)
            except Exception:
                pass  # best-effort -- db may still be in a degraded state after the crash
            _pipeline_run.error("Queue worker crashed", exc=e)
            _pipeline_run.finish_failed(f"Queue Worker Error: {e}")

        # Recover whatever was matched before the crash -- previously a
        # mid-collect exception orphaned already-matched rows permanently
        # since only the completed/aborted paths forced a final sync.
        try:
            _maybe_trigger_incremental_sync(search_id, force=True, blocking=True)
            print(f"[PostgreSQL Final Sync] Synced partial results for search {search_id} after crash.")
        except Exception as pg_err:
            print(f"[PostgreSQL Final Sync Warning] Failed final sync after crash for search {search_id}: {pg_err}")
        finally:
            _clear_sync_state(search_id)
    finally:
        try:
            with _shared_aborted_lock:
                _shared_aborted_jobs.pop(search_id, None)
                _shared_aborted_reasons.pop(search_id, None)
        except Exception:
            pass
        _stop_periodic_sync(search_id)
        _clear_sync_state(search_id)
        _progress_clear(search_id)
        _mark_search_inactive(search_id)
        if _pipeline_run is not None:
            _pipeline_run.close()  # no-op if a finish_*() above already closed it out
        db.close()
        release_scraper_process_lock()

def queue_worker_loop():
    """Background worker loop polling for pending jobs."""
    _last_reconcile = 0.0
    while not _queue_stop_event.is_set():
        now_ts = time.time()
        if now_ts - _last_reconcile > 60:
            _last_reconcile = now_ts
            try:
                rec_db = SessionLocal()
                try:
                    reconcile_stale_pipeline_runs(rec_db, max_stale_seconds=900)
                finally:
                    rec_db.close()
            except Exception as e:
                print(f"[QueueWorker] Error in reconcile_stale_pipeline_runs: {e}")

        db = SessionLocal()
        try:
            # Query for first pending task
            pending_query = db.scalars(select(SearchQuery).where(SearchQuery.status == "pending")).first()
            if pending_query:
                db.close()  # Close session before starting heavy thread process
                try:
                    process_search_query(pending_query.id)
                except Exception as e:
                    # Safety net to recover query state in case of worker crash
                    recovery_db = SessionLocal()
                    try:
                        q = recovery_db.scalars(select(SearchQuery).where(SearchQuery.id == pending_query.id)).first()
                        if q and q.status not in ("completed", "failed"):
                            q.status = "failed"
                            q.error_message = f"Unhandled worker crash: {str(e)}"
                            q.updated_at = datetime.now(timezone.utc)
                            recovery_db.commit()
                        reconcile_stale_pipeline_runs(recovery_db, max_stale_seconds=0)
                    except Exception as commit_err:
                        print(f"Error recovering query in queue safety net: {commit_err}")
                    finally:
                        recovery_db.close()
            else:
                db.close()
                time.sleep(2.0)  # Wait 2 seconds before polling again
        except Exception as e:
            print(f"Error in queue worker loop: {e}")
            try:
                db.close()
            except Exception:
                pass
            time.sleep(5.0)

def start_queue_worker():
    """Starts the queue manager background thread."""
    global _worker_thread
    if _worker_thread is None or not _worker_thread.is_alive():
        try:
            init_db = SessionLocal()
            try:
                reconcile_stale_pipeline_runs(init_db, max_stale_seconds=900)
            finally:
                init_db.close()
        except Exception as e:
            print(f"[QueueWorker] Error reconciling on start: {e}")
        _queue_stop_event.clear()
        _shared_process_stop_event.clear()
        _worker_thread = threading.Thread(target=queue_worker_loop, name="QueueWorkerThread", daemon=True)
        _worker_thread.start()
        print("Queue Worker Thread started successfully.")

def stop_queue_worker():
    """Stops the queue manager background thread."""
    global _worker_thread
    _queue_stop_event.set()
    _shared_process_stop_event.set()
    if _worker_thread:
        _worker_thread.join(timeout=10)
        _worker_thread = None
        print("Queue Worker Thread stopped.")