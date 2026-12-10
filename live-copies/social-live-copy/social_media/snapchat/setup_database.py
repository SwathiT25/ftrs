from config.db import engine

from sqlalchemy import text


# CREATE_SEARCH_TABLE = """
# CREATE TABLE IF NOT EXISTS snap_search_results (

#     id SERIAL PRIMARY KEY,

#     crawler_run_id TEXT,
#     collected_at_utc TIMESTAMP,

#     search_term TEXT,

#     spotlight_url TEXT UNIQUE NOT NULL,

#     anchor_text TEXT
# );
# """


# Renamed from snap_spotlight_metadata -> snapchat_posts to match the
# naming convention used by the other platforms (e.g. linkedin_posts)
# and so downstream pipeline code writes to the intended table.
CREATE_METADATA_TABLE = """
CREATE TABLE IF NOT EXISTS snapchat_posts (

    id BIGSERIAL PRIMARY KEY,

    spotlight_url TEXT UNIQUE NOT NULL,

    platform TEXT,
    search_term TEXT,
    crawler_run_id TEXT,
    collected_at_utc TIMESTAMP,

    title TEXT,
    caption TEXT,
    language TEXT,

    creator TEXT,
    posted_at DATE,

    hashtags TEXT,

    view_count TEXT,
    likes TEXT,
    comments TEXT,
    shares TEXT,

    scraped_at_utc TIMESTAMP
);
"""

# Renamed from the generic `pipeline_runs` -> `snapchat_pipeline_runs`,
# same reasoning as the LinkedIn/YouTube setup scripts: this DB is shared
# across platforms, so a generic `pipeline_runs` name meant Snapchat's
# run-log rows could collide with/land in the same table other
# platforms' pipelines write to. This does NOT affect `snapchat_posts`
# (created above).
CREATE_PIPELINE_RUNS_SQL = """
CREATE TABLE IF NOT EXISTS snapchat_pipeline_runs
(
    id BIGSERIAL PRIMARY KEY,

    run_id UUID NOT NULL UNIQUE,

    pipeline_name VARCHAR(100) NOT NULL,

    item_type VARCHAR(30),

    started_at TIMESTAMP NOT NULL,

    finished_at TIMESTAMP,

    duration_seconds INTEGER,

    status VARCHAR(20) NOT NULL,

    items_loaded INTEGER DEFAULT 0,

    items_processed INTEGER DEFAULT 0,

    rows_collected INTEGER DEFAULT 0,

    rows_inserted INTEGER DEFAULT 0,

    duplicates_skipped INTEGER DEFAULT 0,

    urls_discovered INTEGER DEFAULT 0,

    urls_fetched INTEGER DEFAULT 0,

    login_pages INTEGER DEFAULT 0,

    too_old INTEGER DEFAULT 0,

    insert_conflicts INTEGER DEFAULT 0,

    search_duration_seconds REAL DEFAULT 0,

    processing_duration_seconds REAL DEFAULT 0,

    average_fetch_seconds REAL DEFAULT 0,

    warnings INTEGER DEFAULT 0,

    warning_summary JSONB,

    errors INTEGER DEFAULT 0,

    error_summary JSONB,

    status_message TEXT,

    created_at TIMESTAMP DEFAULT NOW()
);
"""



with engine.begin() as conn:

    # conn.execute(text(CREATE_SEARCH_TABLE))

    conn.execute(text(CREATE_METADATA_TABLE))

    conn.execute(text(CREATE_PIPELINE_RUNS_SQL))

    conn.execute(text("""
        CREATE INDEX IF NOT EXISTS idx_snapchat_pipeline_runs_pipeline
        ON snapchat_pipeline_runs(pipeline_name);
    """))

    conn.execute(text("""
        CREATE INDEX IF NOT EXISTS idx_snapchat_pipeline_runs_started
        ON snapchat_pipeline_runs(started_at DESC);
    """))

    conn.execute(text("""
        CREATE INDEX IF NOT EXISTS idx_snapchat_pipeline_runs_status
        ON snapchat_pipeline_runs(status);
    """))

print("Database tables created successfully.")