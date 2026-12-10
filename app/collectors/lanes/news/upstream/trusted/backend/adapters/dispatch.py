"""
backend/adapters/dispatch.py

The single integration point between the adapter system and the existing
crawl pipeline (backend/queue_manager.py::process_search_query). Deliberately
NOT wired into crawl_url_task()/analyze_page() or _resolve_keyword_source() --
those are large, load-bearing functions and touching them risks regressing
every domain that has no adapter. Instead, try_adapter_crawl() runs once per
direct_urls seed, BEFORE the existing source_type dispatch in
process_search_query(), and produces fully-formed CrawledURL rows directly:

    None returned  -> no adapter for this domain; caller leaves the seed URL
                       in place so the existing generic pipeline handles it
                       exactly as it always has (zero regression).
    int returned    -> adapter handled this domain (possibly 0 articles);
                       caller drops the seed URL from the generic pipeline's
                       input so it isn't crawled twice.

Downstream of this (dedup via content_hash, KeywordProgress/SearchQuery
counters, incremental PostgreSQL sync, the results UI) all read CrawledURL
rows the same way regardless of how they were created, so nothing else in
the pipeline needs to know adapters exist.
"""
import json
import os
import threading
import time
from datetime import datetime, timezone
from typing import Callable, List, Optional, Set

from backend.adapters.registry import get_adapter_for_domain
from backend.crawler import Crawler
from backend.models import CrawledURL, KeywordProgress, SearchQuery

_cursor_lock = threading.Lock()


def _adapter_max_articles() -> Optional[int]:
    """Optional per-run cap on how many articles try_adapter_crawl() will
    pull from adapter.collect() before stopping early -- purely a testing/
    verification knob (e.g. "does this adapter work at all" without paying
    for 600+ pages of a large WordPress site). Unset by default, meaning
    unlimited -- matches every real production crawl's existing behavior
    unchanged. Set KS_ADAPTER_MAX_ARTICLES=10 (or similar) only for a test
    run's own subprocess environment, never in production's real env."""
    raw = os.environ.get("KS_ADAPTER_MAX_ARTICLES")
    if not raw:
        return None
    try:
        n = int(raw)
        return n if n > 0 else None
    except ValueError:
        return None
from backend.recency_policy import active_recency_cutoff, is_no_keyword_config_query
from backend.simhash_dedup import compute_simhash
from backend.url_classifier import bare_domain


def _load_cursor(query) -> dict:
    if not query or not query.adapter_cursor:
        return {}
    try:
        return json.loads(query.adapter_cursor)
    except Exception:
        return {}


def _persist_domain_cursor(db, search_id: int, domain: str, cursor_payload: dict) -> None:
    """Thread-safe incremental persistence of one domain's adapter checkpoint."""
    with _cursor_lock:
        try:
            q_row = db.query(SearchQuery).filter(SearchQuery.id == search_id).first()
            if not q_row:
                return
            all_cursors = _load_cursor(q_row)
            all_cursors[domain] = cursor_payload
            q_row.adapter_cursor = json.dumps(all_cursors)
            db.commit()
        except Exception as exc:
            db.rollback()
            print(f"[AdapterCursor] {domain}: failed to persist cursor checkpoint: {exc}")


_MICRO_BATCH_SIZE = 5


def try_adapter_crawl(
    db,
    query,
    seed_url: str,
    keywords_list: List[str],
    search_id: int,
    seen_content_hashes: Set[str],
    should_stop: Optional[Callable[[], bool]] = None,
    since_override: Optional[datetime] = None,
    stats_out: Optional[dict] = None,
) -> Optional[int]:
    """Runs a registered adapter end-to-end for one seed URL's domain and
    writes CrawledURL rows directly. Returns None if no adapter is
    registered for this domain (caller should fall back to the generic
    pipeline); returns the count of new rows written otherwise (0 is a
    valid, "handled but nothing new" result -- still means don't fall back).

    `should_stop`, when given, is polled once per collected record; the
    first time it returns True the collect loop winds down cleanly (already-
    committed rows are kept) and returns. It exists because
    process_search_query()'s per-site budget (`.result(timeout=...)`) cannot
    force-kill the thread it is waiting on -- Python has no such primitive --
    so without a cooperative check the abandoned thread kept paginating the
    whole domain for minutes past its deadline, holding a DB session and
    writing rows for a run that had already moved on (observed live:
    theshillongtimes.com ran ~3 minutes past a 300s budget and committed
    9,238 articles). Default None keeps behaviour identical for every other
    caller (tools/verify_site.py, tools/verify_all_sites.py)."""
    domain = bare_domain(seed_url)
    adapter = get_adapter_for_domain(domain)
    if adapter is None:
        return None

    # Same keyword-vs-no-keyword recency rule the generic pipeline uses
    # (backend/recency_policy.py): a keyword search is never capped on
    # date, including on Chinese domains -- a no-keyword config/direct
    # scrape is capped to KS_NO_KEYWORD_MAX_AGE_DAYS (default 90) regardless
    # of domain. This replaces the old China-specific 90-day cap, which
    # wrongly capped Chinese keyword searches and left non-Chinese
    # no-keyword scrapes uncapped.
    full_dump = is_no_keyword_config_query(query)
    if since_override is not None:
        since = since_override
    else:
        since = active_recency_cutoff(query)
    until = query.date_range_end
    # SQLite's DateTime(timezone=True) round-trips as a naive datetime (no
    # tzinfo survives the write/read), unlike PostgreSQL. Every adapter
    # compares since/until against timezone-aware published_date values, so
    # a naive since/until here raises TypeError on the very first comparison
    # -- which previously surfaced as a *silent* zero-article result because
    # of a too-broad except-and-continue inside feed.py, not a visible crash.
    # Normalize here once, matching the same naive->aware pattern already
    # used throughout queue_manager.py's date-range filtering.
    if since is not None and since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)
    if until is not None and until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)

    all_cursors = _load_cursor(query)
    domain_cursor = all_cursors.get(domain, {})

    print(f"[Adapter:{adapter.name}] {domain}: starting collect (full_dump={full_dump}, since={since})")

    new_count = 0
    inserted_count = 0
    updated_count = 0
    seen_count = 0
    unchanged_count = 0
    pending_batch = 0
    stopped_early = False
    stopped_by_deadline = False
    error_note = None
    _max_articles = _adapter_max_articles()
    from backend.services.execution_config import get_checkpoint_interval_seconds
    from backend.article_upsert import compute_article_content_hash, upsert_crawled_article
    _checkpoint_interval = get_checkpoint_interval_seconds()
    _last_checkpoint_ts = time.monotonic()
    try:
        for record in adapter.collect(
            seed_url=seed_url,
            keywords=keywords_list,
            since=since,
            until=until,
            full_dump=full_dump,
            cursor=domain_cursor,
        ):
            # Cooperative deadline/abort check -- Checked BEFORE any work on this record
            # so soft_stop winds down cleanly and flushes buffered rows first.
            if should_stop is not None:
                try:
                    if should_stop():
                        stopped_early = True
                        stopped_by_deadline = True
                        print(f"[Adapter:{adapter.name}] {domain}: stopping early "
                              f"(per-site soft_stop/budget exceeded or job stopped) after {new_count} article(s).")
                        break
                except Exception:
                    pass

            if _max_articles is not None and new_count >= _max_articles:
                stopped_early = True
                print(f"[Adapter:{adapter.name}] {domain}: stopping early "
                      f"(KS_ADAPTER_MAX_ARTICLES={_max_articles} reached).")
                break

            seen_count += 1
            content_hash = compute_article_content_hash(record.title, record.full_content or record.description or record.url)
            if content_hash in seen_content_hashes:
                unchanged_count += 1
                continue

            matched_keywords = record.matched_keywords or []
            if not full_dump and keywords_list and not matched_keywords and adapter.name in ("feed", "declarative"):
                continue

            # Relax date drops: only filter when a parseable published_date actually falls outside the window.
            # Live newly discovered undated articles default published_at -> discovered_at (current UTC).
            if full_dump and record.published_date is not None:
                from backend.date_filter import classify_publication_date
                cls_code, is_acc, reason = classify_publication_date(record.published_date)
                if not is_acc:
                    continue

            now_utc = datetime.now(timezone.utc)
            action, row = upsert_crawled_article(
                db,
                search_id=search_id,
                url=record.url,
                domain=domain,
                title=record.title,
                full_content=record.full_content or "",
                snippet=record.description or "",
                description=record.description or "",
                author=record.author or "Unknown",
                language=record.language,
                image_url=record.image_url,
                published_date=record.published_date,
                discovered_at=now_utc,
                status="matched",
                matched_keywords=matched_keywords,
                relevance_score=100.0 if matched_keywords or full_dump else 0.0,
                simhash=compute_simhash(record.full_content or ""),
                occurrences=len(matched_keywords),
                found_in_body=bool(matched_keywords),
                commit=False,
            )

            seen_content_hashes.add(content_hash)
            if action == "skipped_unchanged":
                unchanged_count += 1
                continue

            if action == "updated":
                updated_count += 1
            else:
                inserted_count += 1
            new_count += 1
            pending_batch += 1

            if matched_keywords:
                for kw in matched_keywords:
                    db.query(KeywordProgress).filter(
                        KeywordProgress.search_query_id == search_id,
                        KeywordProgress.keyword == kw,
                    ).update({KeywordProgress.articles_found: KeywordProgress.articles_found + 1})

            _now_ts = time.monotonic()
            # Micro-batch commit every 5 articles (5-10 range) or on checkpoint interval
            if pending_batch >= _MICRO_BATCH_SIZE or (_now_ts - _last_checkpoint_ts) >= _checkpoint_interval:
                db.commit()
                pending_batch = 0
                if new_count % 20 == 0 or (_now_ts - _last_checkpoint_ts) >= _checkpoint_interval:
                    _persist_domain_cursor(db, search_id, domain, adapter.get_cursor())
                    _last_checkpoint_ts = _now_ts

        # Flush any remaining buffered articles cleanly (including partial yields before soft_stop)
        if pending_batch > 0:
            db.commit()
            pending_batch = 0
    except Exception as exc:
        if pending_batch > 0:
            try:
                db.commit()
            except Exception:
                db.rollback()
        else:
            db.rollback()
        error_note = f"[Adapter:{adapter.name}] {domain}: collect() failed ({exc}); falling back to bounded generic probe."
        print(error_note)
        try:
            query.status_message = error_note[:500]
            db.commit()
        except Exception:
            db.rollback()
        if stats_out is not None:
            stats_out.update({
                "adapter": adapter.name,
                "urls_discovered": seen_count,
                "new_count": new_count,
                "inserted_count": inserted_count,
                "updated_count": updated_count,
                "unchanged_count": unchanged_count,
                "duplicates_count": unchanged_count,
                "stopped_early": stopped_early,
                "stopped_by_deadline": stopped_by_deadline,
                "error": str(exc),
                "from_adapter_zero_match": (new_count == 0),
            })
        return new_count if (stopped_by_deadline and new_count > 0) else None

    _persist_domain_cursor(db, search_id, domain, adapter.get_cursor())

    print(f"[Adapter:{adapter.name}] {domain}: collected {new_count} new/updated article(s) (inserted={inserted_count}, updated={updated_count}, duplicates={unchanged_count})")

    if stats_out is not None:
        stats_out.update({
            "adapter": adapter.name,
            "urls_discovered": seen_count,
            "new_count": new_count,
            "inserted_count": inserted_count,
            "updated_count": updated_count,
            "unchanged_count": unchanged_count,
            "duplicates_count": unchanged_count,
            "stopped_early": stopped_early,
            "stopped_by_deadline": stopped_by_deadline,
            "error": error_note,
            "from_adapter_zero_match": (full_dump and new_count == 0 and unchanged_count == 0 and not stopped_early),
        })

    if full_dump and new_count == 0 and unchanged_count == 0 and not stopped_early:
        return None
    return new_count