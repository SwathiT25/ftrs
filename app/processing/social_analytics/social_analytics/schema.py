"""
Idempotent PostgreSQL DDL for all Social Media Analytics & Risk Profiling tables.
"""
from __future__ import annotations

import logging
from sqlalchemy import text
from social_analytics.db import engine

logger = logging.getLogger(__name__)

_DDL_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS public.analytics_pipeline_runs (
        id SERIAL PRIMARY KEY,
        stage VARCHAR(64) NOT NULL,
        status VARCHAR(32) NOT NULL DEFAULT 'running',
        started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        finished_at TIMESTAMPTZ,
        duration_sec DOUBLE PRECISION,
        rows_affected BIGINT DEFAULT 0,
        details JSONB,
        error TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_apr_stage_started ON public.analytics_pipeline_runs (stage, started_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS public.post_enrichment (
        post_uid VARCHAR(128) PRIMARY KEY,
        platform VARCHAR(64),
        native_id VARCHAR(255),
        posted_at TIMESTAMPTZ,
        tone_score NUMERIC,
        tone_valid BOOLEAN DEFAULT TRUE,
        tone_model VARCHAR(128),
        hate_score NUMERIC DEFAULT 0,
        hate_valid BOOLEAN DEFAULT TRUE,
        hate_model VARCHAR(128),
        readability_score NUMERIC,
        word_count INTEGER DEFAULT 0,
        topic TEXT,
        subtopic TEXT,
        virality_percentile NUMERIC,
        is_viral BOOLEAN DEFAULT FALSE,
        viewless_engagement BIGINT DEFAULT 0,
        has_engagement BOOLEAN DEFAULT FALSE,
        enriched_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_post_enrichment_lookup ON public.post_enrichment (platform, native_id)",
    "CREATE INDEX IF NOT EXISTS idx_post_enrichment_date ON public.post_enrichment (posted_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_post_enrichment_topic ON public.post_enrichment (topic, posted_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS public.comment_enrichment (
        comment_uid VARCHAR(128) PRIMARY KEY,
        post_uid VARCHAR(128),
        platform VARCHAR(64),
        native_comment_id VARCHAR(255),
        is_reply BOOLEAN DEFAULT FALSE,
        tone_score NUMERIC,
        sentiment_label VARCHAR(32),
        label_confidence NUMERIC,
        scored_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_comment_enrichment_post ON public.comment_enrichment (post_uid)",
    """
    CREATE TABLE IF NOT EXISTS public.metrics_daily (
        day DATE NOT NULL,
        topic TEXT NOT NULL,
        subtopic TEXT NOT NULL DEFAULT '',
        platform VARCHAR(64) NOT NULL,
        v INTEGER DEFAULT 0,
        v_rate DOUBLE PRECISION DEFAULT 0,
        effort INTEGER DEFAULT 0,
        growth DOUBLE PRECISION,
        growth_7d DOUBLE PRECISION,
        momentum DOUBLE PRECISION,
        accel DOUBLE PRECISION,
        surprise_q DOUBLE PRECISION,
        alert_flag BOOLEAN DEFAULT FALSE,
        emergence_score DOUBLE PRECISION,
        emergence_flag BOOLEAN DEFAULT FALSE,
        burst_state SMALLINT DEFAULT 0,
        burst_intensity DOUBLE PRECISION,
        tone_mean DOUBLE PRECISION,
        hate_mean DOUBLE PRECISION,
        readability_mean DOUBLE PRECISION,
        n_authors INTEGER DEFAULT 0,
        observed_views BIGINT DEFAULT 0,
        engagement_proxy DOUBLE PRECISION DEFAULT 0,
        updated_at TIMESTAMPTZ DEFAULT NOW(),
        PRIMARY KEY (day, topic, subtopic, platform)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_metrics_daily_day_topic ON public.metrics_daily (day DESC, topic)",
    "CREATE INDEX IF NOT EXISTS idx_metrics_daily_platform ON public.metrics_daily (platform, day DESC)",
    """
    CREATE TABLE IF NOT EXISTS public.audience_metrics_daily (
        day DATE NOT NULL,
        platform VARCHAR(64) NOT NULL,
        layer VARCHAR(64) NOT NULL,
        n_posts INTEGER DEFAULT 0,
        n_scored INTEGER DEFAULT 0,
        pos_pct DOUBLE PRECISION DEFAULT 0,
        neu_pct DOUBLE PRECISION DEFAULT 0,
        neg_pct DOUBLE PRECISION DEFAULT 0,
        net_sentiment DOUBLE PRECISION DEFAULT 0,
        mean_tone DOUBLE PRECISION DEFAULT 0,
        gap_mean DOUBLE PRECISION DEFAULT 0,
        updated_at TIMESTAMPTZ DEFAULT NOW(),
        PRIMARY KEY (day, platform, layer)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS public.alert_candidates (
        id SERIAL PRIMARY KEY,
        day DATE NOT NULL,
        topic TEXT,
        platform VARCHAR(64),
        metric_key VARCHAR(64),
        value DOUBLE PRECISION,
        surprise_q DOUBLE PRECISION,
        severity VARCHAR(32),
        rationale TEXT,
        support_n INTEGER,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_alerts_day_severity ON public.alert_candidates (day DESC, severity)",
    """
    CREATE TABLE IF NOT EXISTS public.burst_episodes (
        episode_id VARCHAR(128) PRIMARY KEY,
        topic TEXT,
        platform VARCHAR(64),
        start_day DATE,
        peak_day DATE,
        end_day DATE,
        peak_v INTEGER,
        total_v INTEGER,
        n_days INTEGER,
        onset_slope DOUBLE PRECISION,
        decay_lambda DOUBLE PRECISION,
        half_life_days DOUBLE PRECISION,
        r2 DOUBLE PRECISION,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS public.cross_platform_stories (
        story_id VARCHAR(128) PRIMARY KEY,
        snippet TEXT,
        n_platforms INTEGER,
        n_posts INTEGER,
        n_unique_posts INTEGER,
        origin_platform VARCHAR(64),
        origin_time TIMESTAMPTZ,
        spread_duration_hours DOUBLE PRECISION,
        platforms JSONB,
        total_engagement BIGINT DEFAULT 0,
        observed_views BIGINT DEFAULT 0,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS public.cross_platform_posts (
        story_id VARCHAR(128) NOT NULL,
        post_uid VARCHAR(128) NOT NULL,
        platform VARCHAR(64),
        posted_at TIMESTAMPTZ,
        PRIMARY KEY (story_id, post_uid)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS public.cross_platform_url_links (
        link_id VARCHAR(128) PRIMARY KEY,
        url TEXT,
        host VARCHAR(255),
        match_confidence VARCHAR(32),
        n_platforms INTEGER,
        n_posts INTEGER,
        n_unique_posts INTEGER,
        n_authors INTEGER,
        platforms TEXT[],
        origin_platform VARCHAR(64),
        origin_scrape_lag_days DOUBLE PRECISION,
        origin_time TIMESTAMPTZ,
        spread_duration_hours DOUBLE PRECISION,
        observed_views BIGINT DEFAULT 0,
        total_engagement INTEGER DEFAULT 0,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS public.cross_platform_url_posts (
        link_id VARCHAR(128) NOT NULL,
        post_uid VARCHAR(128) NOT NULL,
        platform VARCHAR(64),
        posted_at TIMESTAMPTZ,
        PRIMARY KEY (link_id, post_uid)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS public.cross_platform_semantic_events (
        event_id VARCHAR(128) PRIMARY KEY,
        snippet TEXT,
        n_platforms INTEGER,
        n_posts INTEGER,
        origin_platform VARCHAR(64),
        origin_time TIMESTAMPTZ,
        spread_duration_hours DOUBLE PRECISION,
        match_confidence DOUBLE PRECISION,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS public.cross_platform_semantic_posts (
        event_id VARCHAR(128) NOT NULL,
        post_uid VARCHAR(128) NOT NULL,
        platform VARCHAR(64),
        posted_at TIMESTAMPTZ,
        PRIMARY KEY (event_id, post_uid)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS public.entity_tracking_summary (
        id SERIAL PRIMARY KEY,
        platform TEXT NOT NULL,
        entity_name TEXT NOT NULL,
        category TEXT NOT NULL,
        subcategory TEXT NOT NULL,
        post_date DATE,
        mention_count INT NOT NULL DEFAULT 1,
        avg_score REAL NOT NULL DEFAULT 0.0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS public.entity_aggregate_rollup (
        entity_name TEXT NOT NULL,
        category TEXT NOT NULL,
        subcategory TEXT NOT NULL,
        total_mentions BIGINT NOT NULL DEFAULT 0,
        confidence NUMERIC,
        source_platforms TEXT[],
        is_verified BOOLEAN DEFAULT FALSE,
        verified_by TEXT,
        verified_at TIMESTAMPTZ,
        min_date DATE,
        max_date DATE
    )
    """,
]


def ensure_analytics_schema() -> None:
    """Create any missing companion analytics tables and indexes."""
    with engine.begin() as conn:
        for stmt in _DDL_STATEMENTS:
            conn.execute(text(stmt))
    logger.info("Analytics pipeline schema verified.")
