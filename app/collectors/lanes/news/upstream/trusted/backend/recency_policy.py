"""
Shared "keyword search = no date cap, no-keyword scrape = capped" recency
policy, used by both the generic pipeline (queue_manager.py) and the
per-site adapter tier (adapters/dispatch.py). Extracted so both tiers apply
the exact same rule instead of dispatch.py inventing its own China-specific
variant.
"""
import os
from datetime import datetime, timedelta, timezone
from typing import Optional


def env_int(name: str, default: Optional[int] = None) -> Optional[int]:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    val = raw.strip().lower()
    if val in ("none", "unlimited", "0"):
        return None
    try:
        return int(raw)
    except ValueError:
        return default


# Business rule: for a no-keyword config-file scrape, discard any article
# older than this window immediately at discovery time — never crawl it,
# never store it. Configurable via KS_NO_KEYWORD_MAX_AGE_DAYS.
def no_keyword_max_age_days() -> int:
    return env_int("KS_NO_KEYWORD_MAX_AGE_DAYS", 90)


def no_keyword_cutoff_date() -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=no_keyword_max_age_days())


# How far before a schedule's recorded last_run an incremental re-fire's
# "since" cutoff should reach back, to absorb clock skew / late-published
# articles / a fire that ran later than its expected next_run. Used by
# backend/services/trusted_sources_config.py when building an incremental
# Trusted Sources schedule's SearchQuery — not by the legacy scheduler path.
def schedule_incremental_overlap_hours() -> int:
    return env_int("KS_SCHEDULE_INCREMENTAL_OVERLAP_HOURS", 6)


def is_keyword_free(keyword: Optional[str]) -> bool:
    return not keyword or not keyword.strip() or keyword == "__config__"


def is_no_keyword_config_query(query) -> bool:
    """
    True for a "Config File Scrape, No Keyword" run: source_type is one of
    the keyword-independent discovery modes (direct/sitemap/feed) and the
    query itself carries no keyword. Keyword searches are never affected —
    this includes keyword searches on Chinese domains, which used to get a
    separate, incorrect 90-day cap in the adapter tier regardless of keyword.
    """
    source_type = getattr(query, "source_type", "direct")
    return source_type in ("direct", "sitemap", "feed") and is_keyword_free(getattr(query, "keyword", None))


def active_recency_cutoff(query) -> Optional[datetime]:
    """
    The effective "don't bother downloading anything older than this"
    cutoff, unifying the two sources of a recency restriction so it applies
    uniformly across discovery (sitemap/RSS/multi-level/native-search) and
    every per-site adapter (WordPress/Quintype/feed/declarative/bespoke):
      - the hardcoded no-keyword-scrape window, or
      - an explicit query.date_range_start set by the user (any query,
        keyword search included — this does not add any new restriction to
        keyword search, it only lets an ALREADY-active user-chosen cutoff
        skip a download instead of discarding it after downloading it).
    Returns None ("no restriction — never skip on date grounds") whenever
    neither applies, including a plain keyword search with no explicit
    date range — no caps, no date limit, per product decision.

    When BOTH apply at once (a no-keyword query that also carries an
    explicit date_range_start — e.g. an incremental Trusted Sources
    "full dump" schedule re-firing with date_range_start=last_run), the
    MORE RECENT of the two wins, so an incremental re-fire actually skips
    already-covered old pages at discovery time instead of downloading up
    to the full 90-day window and only discarding them afterward. This is
    a pure no-op for every query that doesn't set date_range_start (i.e.
    everything before the incremental scheduler feature existed).
    """
    cutoffs = []
    if is_no_keyword_config_query(query):
        cutoffs.append(no_keyword_cutoff_date())
    start = getattr(query, "date_range_start", None)
    if start:
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        cutoffs.append(start)
    return max(cutoffs) if cutoffs else None
