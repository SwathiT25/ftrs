# ## Changes
# - Added content_hash column to CrawledURL model.
# - Updated all DateTime columns to include timezone=True.
# - Replaced datetime.utcnow with datetime.now(timezone.utc).

from datetime import datetime, timezone
from sqlalchemy import Column, Integer, String, Boolean, DateTime, Float, ForeignKey, Text, UniqueConstraint, Index
from sqlalchemy.orm import relationship
from backend.database import Base, POSTGRES_SCHEMA, IS_POSTGRES

# Explicitly schema-qualify every table (rather than relying solely on the
# connection's search_path, which is not guaranteed to be honored across
# every pooled connection / external tool) — mirrors the same pattern
# already used for ScrapedNews in postgres_integration.py.
_SCHEMA = POSTGRES_SCHEMA if IS_POSTGRES else None
_TABLE_ARGS = {"schema": _SCHEMA} if _SCHEMA else {}


def _fk(table_dot_column: str) -> str:
    """Schema-qualifies a ForeignKey target when running against Postgres."""
    return f"{_SCHEMA}.{table_dot_column}" if _SCHEMA else table_dot_column


class SearchQuery(Base):
    __tablename__ = "search_queries"
    __table_args__ = _TABLE_ARGS

    id = Column(Integer, primary_key=True, index=True)
    keyword = Column(String, nullable=False, index=True)
    match_type = Column(String, default="phrase")  # "phrase" or "boolean"
    case_sensitive = Column(Boolean, default=False)
    exact_match = Column(Boolean, default=False)
    domains_filter = Column(Text, nullable=True)  # JSON-serialized inclusion/exclusion list
    languages_filter = Column(Text, nullable=True)  # JSON-serialized language list
    date_range_start = Column(DateTime(timezone=True), nullable=True)
    date_range_end = Column(DateTime(timezone=True), nullable=True)
    engine = Column(String, default="fast")  # "fast" (requests) or "dynamic" (selenium)
    source_type = Column(String, default="search")  # "search" (engine scrape) or "direct" (custom list)
    direct_urls = Column(Text, nullable=True)  # Multiline list of raw URLs/sitemaps
    ignore_robots = Column(Boolean, default=False)
    proxy_url = Column(Text, nullable=True)
    status = Column(String, default="pending")  # "pending", "processing", "completed", "failed"
    total_urls_found = Column(Integer, default=0)
    total_urls_crawled = Column(Integer, default=0)
    total_urls_matched = Column(Integer, default=0)
    # Live PostgreSQL sync tracking (incremental scraped_news sync)
    scraped_news = Column(Integer, default=0)  # count of articles synced to news_media.scraped_news so far
    last_synced_crawled_url_id = Column(Integer, default=0)  # high-water mark for incremental sync
    last_synced_at = Column(DateTime(timezone=True), nullable=True)
    error_message = Column(Text, nullable=True)
    status_message = Column(Text, nullable=True)
    # Per-domain/per-keyword resume position for adapter-driven crawls
    # (backend/adapters/), e.g. {"eastmojo.com": {"china": {"next_page": 4}}}.
    # Lets a restarted job resume mid-archive instead of re-collecting pages
    # it already paginated through. NULL/empty for jobs with no adapter site.
    adapter_cursor = Column(Text, nullable=True)
    # Which SearchSchedule (Trusted Sources scheduler) created this row, if
    # any -- NULL for a manually-submitted search. Deliberately not an FK,
    # same as PipelineRun.schedule_id, since schedules are hard-deletable
    # and a deleted schedule's past runs should stay intact. Lets
    # process_search_query() propagate schedule_id/trigger="schedule" onto
    # its PipelineRun row so GET /schedules/{id}/runs (previously always
    # empty -- nothing ever set this) can actually find them.
    schedule_id = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    # Relationships
    crawled_urls = relationship("CrawledURL", back_populates="search_query", cascade="all, delete-orphan")
    keyword_progress = relationship("KeywordProgress", back_populates="search_query", cascade="all, delete-orphan")


class CrawledURL(Base):
    __tablename__ = "crawled_urls"
    __table_args__ = (
        Index("ix_crawled_urls_status_discovered_at", "status", "discovered_at"),
        _TABLE_ARGS,
    )

    id = Column(Integer, primary_key=True, index=True)
    search_id = Column(Integer, ForeignKey(_fk("search_queries.id"), ondelete="CASCADE"), nullable=False, index=True)
    url = Column(Text, nullable=False)
    url_hash = Column(String(64), nullable=True, index=True)
    domain = Column(String, nullable=False, index=True)
    title = Column(String, nullable=True)
    snippet = Column(Text, nullable=True)
    occurrences = Column(Integer, default=0)
    found_in_title = Column(Boolean, default=False)
    found_in_description = Column(Boolean, default=False)
    found_in_body = Column(Boolean, default=False)
    found_in_url = Column(Boolean, default=False)
    language = Column(String, nullable=True)
    status = Column(String, default="pending", index=True)  # "pending", "crawling", "matched", "skipped", "failed"
    error_message = Column(Text, nullable=True)
    relevance_score = Column(Float, default=0.0)
    is_duplicate = Column(Boolean, default=False)  # TRUE only for genuine repeated/near-duplicate content within the current result set — never used to mean "reused from DB"
    result_source = Column(String, default="NEWLY_SCRAPED")  # "NEWLY_SCRAPED" or "ALREADY_IN_DB" — where the row's data came from. Independent of `status`.
    content_hash = Column(String, nullable=True, index=True)
    simhash = Column(String(16), nullable=True, index=True)
    description = Column(Text, nullable=True)
    full_content = Column(Text, nullable=True)
    raw_html = Column(Text, nullable=True)
    author = Column(String, nullable=True)
    image_url = Column(Text, nullable=True)
    image_links = Column(Text, nullable=True)
    video_links = Column(Text, nullable=True)
    discovered_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    matched_keywords = Column(Text, nullable=True)
    # The genuinely-extracted publish date, or NULL when none could be
    # verified. Unlike discovered_at (which always falls back to crawl time
    # so the UI has something to sort by), this column must stay NULL when
    # unverified -- it is the field date-window logic (e.g. the Chinese-site
    # 3-month cutoff) and PostgreSQL sync should trust.
    published_date = Column(DateTime(timezone=True), nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))
    etag = Column(String(255), nullable=True)
    last_modified = Column(String(255), nullable=True)
    revision_count = Column(Integer, default=1)

    # Relationships
    search_query = relationship("SearchQuery", back_populates="crawled_urls")


class SearchSchedule(Base):
    __tablename__ = "search_schedules"
    __table_args__ = _TABLE_ARGS

    id = Column(Integer, primary_key=True, index=True)
    keyword = Column(String, nullable=False)
    frequency = Column(String, nullable=False)  # "daily", "weekly", "monthly"
    active = Column(Boolean, default=True)
    engine = Column(String, default="fast")  # "fast" or "dynamic"
    config_json = Column(Text, nullable=False)  # JSON-serialized filter parameters
    last_run = Column(DateTime(timezone=True), nullable=True)
    next_run = Column(DateTime(timezone=True), nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class KeywordProgress(Base):
    __tablename__ = "keyword_progress"
    __table_args__ = _TABLE_ARGS

    id = Column(Integer, primary_key=True, index=True)
    search_query_id = Column(Integer, ForeignKey(_fk("search_queries.id"), ondelete="CASCADE"), nullable=False, index=True)
    keyword = Column(String, nullable=False, index=True)
    status = Column(String, default="pending")  # "pending", "processing", "completed", "failed"
    articles_found = Column(Integer, default=0)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    # Relationships
    search_query = relationship("SearchQuery", back_populates="keyword_progress")


class DiscoveryCache(Base):
    """
    Persistent, DB-backed discovery cache. Stores discovery sources found
    for a domain (category pages, archive pages, HTML sitemap pages, RSS
    feeds, pagination/listing pages, and known article URLs) so that a
    repeat crawl can refresh known discovery pages and discover only NEW
    article URLs instead of rediscovering the entire website from scratch.
    Survives application restarts (stored in the database, not memory).
    """
    __tablename__ = "discovery_cache"
    __table_args__ = (
        UniqueConstraint("domain", "url", name="uq_discovery_cache_domain_url"),
        Index("ix_discovery_cache_domain_type", "domain", "page_type"),
        Index("ix_discovery_cache_domain_status", "domain", "status"),
        _TABLE_ARGS,
    )

    id = Column(Integer, primary_key=True, index=True)
    domain = Column(String, nullable=False, index=True)
    url = Column(Text, nullable=False)
    # "homepage", "category", "html_sitemap", "archive", "pagination",
    # "rss_feed", "listing" (generic), or "article".
    page_type = Column(String, nullable=False, default="listing")
    # "active" (still usable as a discovery source) or "dead" (retired —
    # 404/410/repeated challenge/repeated failure; never reused again).
    status = Column(String, nullable=False, default="active", index=True)
    fail_count = Column(Integer, default=0)
    last_discovered_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    last_checked_at = Column(DateTime(timezone=True), nullable=True)
    last_success_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))


class PipelineRun(Base):
    """
    One row per process_search_query() invocation, regardless of caller
    (live queue worker or tools/verify_site.py) -- see app.md AD-1. Written
    by backend/pipeline_logger.py, never by the crawl logic itself.
    """
    __tablename__ = "pipeline_runs"
    __table_args__ = (
        Index("ix_pipeline_runs_started", "started_at"),
        Index("ix_pipeline_runs_status", "status"),
        Index("ix_pipeline_runs_name_started", "pipeline_name", "started_at"),
        _TABLE_ARGS,
    )

    id = Column(Integer, primary_key=True, index=True)
    run_id = Column(String(36), nullable=False, unique=True, index=True)
    batch_id = Column(String(36), nullable=True, index=True)
    pipeline_name = Column(String(64), nullable=False, index=True)  # "crawl" | "verify_site"
    trigger = Column(String(32), nullable=False, default="manual")  # "manual" | "schedule" | "cli" | "retry"
    search_id = Column(Integer, ForeignKey(_fk("search_queries.id"), ondelete="SET NULL"), nullable=True, index=True)
    schedule_id = Column(Integer, nullable=True)  # deliberately not an FK -- schedules are hard-deletable
    host = Column(String(128), nullable=True)
    pid = Column(Integer, nullable=True)

    started_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    finished_at = Column(DateTime(timezone=True), nullable=True)
    duration_seconds = Column(Integer, nullable=True)
    status = Column(String(20), nullable=False, default="RUNNING")  # RUNNING|SUCCESS|PARTIAL_SUCCESS|FAILED|ABORTED
    status_message = Column(Text, nullable=True)

    sites_total = Column(Integer, nullable=False, default=0)
    sites_succeeded = Column(Integer, nullable=False, default=0)
    sites_failed = Column(Integer, nullable=False, default=0)
    sites_empty = Column(Integer, nullable=False, default=0)
    urls_discovered = Column(Integer, nullable=False, default=0)
    urls_crawled = Column(Integer, nullable=False, default=0)
    urls_matched = Column(Integer, nullable=False, default=0)
    urls_skipped = Column(Integer, nullable=False, default=0)
    urls_failed = Column(Integer, nullable=False, default=0)
    duplicates_skipped = Column(Integer, nullable=False, default=0)
    rows_synced = Column(Integer, nullable=False, default=0)

    keywords_total = Column(Integer, nullable=False, default=0)
    keywords_with_hits = Column(Integer, nullable=False, default=0)
    keywords_zero_hits = Column(Integer, nullable=False, default=0)

    warnings = Column(Integer, nullable=False, default=0)
    errors = Column(Integer, nullable=False, default=0)
    warning_summary = Column(Text, nullable=True)  # JSON {friendly_msg: count}
    error_summary = Column(Text, nullable=True)  # JSON {friendly_msg: count}
    keyword_stats = Column(Text, nullable=True)  # JSON {keyword: total_matches}

    log_file = Column(Text, nullable=True)  # e.g. "logs/2026/08/TrustedSources.log"
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class PipelineRunSite(Base):
    """One row per (run, domain) -- per-site detail for a PipelineRun."""
    __tablename__ = "pipeline_run_sites"
    __table_args__ = (
        UniqueConstraint("run_id", "domain", name="uq_pipeline_run_sites_run_domain"),
        Index("ix_pipeline_run_sites_domain", "domain"),
        _TABLE_ARGS,
    )

    id = Column(Integer, primary_key=True, index=True)
    run_id = Column(String(36), nullable=False, index=True)  # -> pipeline_runs.run_id (not an FK: text key, cross-engine)
    domain = Column(String(255), nullable=False)
    seed_url = Column(Text, nullable=True)
    source_id = Column(Integer, nullable=True)  # config/urls.json entry id

    batch_number = Column(Integer, nullable=True, index=True)
    batch_name = Column(String(100), nullable=True)
    site_timeout_sec = Column(Integer, nullable=True)

    adapter_used = Column(String(64), nullable=True)  # "wordpress"|"declarative"|... NULL = generic pipeline
    transport_notes = Column(Text, nullable=True)  # e.g. "batch=1 cat=A timeout=120s"

    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    duration_seconds = Column(Integer, nullable=True)

    status = Column(String(20), nullable=False, default="RUNNING")  # RUNNING|SUCCESS|PARTIAL_SUCCESS|EMPTY|FAILED
    failure_class = Column(String(64), nullable=True)
    reason_summary = Column(Text, nullable=True)
    urls_discovered = Column(Integer, nullable=False, default=0)
    urls_crawled = Column(Integer, nullable=False, default=0)
    urls_matched = Column(Integer, nullable=False, default=0)
    urls_failed = Column(Integer, nullable=False, default=0)
    articles_stored = Column(Integer, nullable=False, default=0)
    new_articles_count = Column(Integer, nullable=False, default=0)
    updated_articles_count = Column(Integer, nullable=False, default=0)
    duplicate_urls_count = Column(Integer, nullable=False, default=0)

    keyword_matches = Column(Text, nullable=True)  # JSON {keyword: match_count}
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class Notification(Base):
    """Server-side, globally-read notification (single-tenant tool -- see app.md OQ-8)."""
    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_notifications_dedup_key"),
        Index("ix_notifications_created", "created_at"),
        Index("ix_notifications_read", "read_at"),
        _TABLE_ARGS,
    )

    id = Column(Integer, primary_key=True, index=True)
    dedup_key = Column(String(512), nullable=False)  # "{kind}:{entity_type}:{entity_id}"
    kind = Column(String(64), nullable=False, index=True)  # pipeline_failed | pipeline_partial | keyword_no_match
    severity = Column(String(16), nullable=False, default="info")  # info | warning | error
    title = Column(String(255), nullable=False)
    body = Column(Text, nullable=True)
    entity_type = Column(String(32), nullable=True)  # "pipeline_run" | "keyword" | "source"
    entity_id = Column(String(128), nullable=True)
    link_path = Column(String(255), nullable=True)  # e.g. "/ts/sources/pipelines?run=<uuid>"
    read_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)


class User(Base):
    __tablename__ = "users"
    __table_args__ = _TABLE_ARGS

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, nullable=False, index=True)
    hashed_password = Column(String, nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class ScheduledExecutionClaim(Base):
    """
    Prevents duplicate runs across processes, application workers, and restarts.
    Only one scheduler instance can claim a given (schedule_id, scheduled_for) execution slot.
    """
    __tablename__ = "scheduled_execution_claims"
    __table_args__ = (
        UniqueConstraint("schedule_id", "scheduled_for", name="uq_schedule_execution_claim"),
        Index("ix_scheduled_execution_claims_schedule_dt", "schedule_id", "scheduled_for"),
        _TABLE_ARGS,
    )

    id = Column(Integer, primary_key=True, index=True)
    schedule_id = Column(Integer, nullable=False, index=True)
    scheduled_for = Column(DateTime(timezone=True), nullable=False)
    claimed_by = Column(String(255), nullable=False)
    claimed_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    status = Column(String(32), default="CLAIMED")  # CLAIMED, EXECUTED, SKIPPED


class ValidationExecution(Base):
    """
    Persisted log of every URL or Keyword validation execution attempt,
    including diagnostic metadata, adapter detection results, and sample extraction.
    """
    __tablename__ = "validation_executions"
    __table_args__ = (
        Index("ix_validation_executions_type_status", "validation_type", "status"),
        Index("ix_validation_executions_created_at", "created_at"),
        Index("ix_validation_executions_target", "target_identifier"),
        _TABLE_ARGS,
    )

    id = Column(Integer, primary_key=True, index=True)
    validation_type = Column(String(32), nullable=False, default="URL")  # "URL" or "KEYWORD"
    target_identifier = Column(Text, nullable=False)  # URL or keyword text
    target_name = Column(String(255), nullable=True)  # Website name or keyword category/label
    status = Column(String(32), nullable=False)  # "PASS", "BLOCKED", "FAILED", "NEEDS_REVIEW", "DUPLICATE", etc.
    failure_reason = Column(Text, nullable=True)
    diagnostic_code = Column(String(64), nullable=True)
    urls_discovered = Column(Integer, default=0)
    articles_extracted = Column(Integer, default=0)
    articles_persisted = Column(Integer, default=0)
    duration_seconds = Column(Float, default=0.0)
    adapter_detected = Column(String(64), nullable=True)
    adapter_class = Column(String(128), nullable=True)
    adapter_config_file = Column(String(255), nullable=True)
    adapter_valid = Column(Boolean, default=False)
    discovery_method = Column(String(64), nullable=True)
    sample_article_json = Column(Text, nullable=True)
    payload_json = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
