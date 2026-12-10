from dotenv import load_dotenv
from pathlib import Path
import os
import psycopg2

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(dotenv_path=Path(__file__).resolve().parent / ".env")

conn = psycopg2.connect(
    host=os.getenv("LINKEDIN_DB_HOST"),
    port=os.getenv("LINKEDIN_DB_PORT"),
    dbname=os.getenv("LINKEDIN_DB_NAME"),
    user=os.getenv("LINKEDIN_DB_USER"),
    password=os.getenv("LINKEDIN_DB_PASSWORD"),
)

cur = conn.cursor()

cur.execute("""
CREATE TABLE IF NOT EXISTS linkedin_posts (
    id SERIAL PRIMARY KEY,
    platform TEXT,
    keyword TEXT,
    url TEXT,
    content_type TEXT,
    activity_urn TEXT,
    title TEXT,
    author_or_page TEXT,
    main_text TEXT,
    hashtags TEXT,
    external_links TEXT,
    media_url TEXT,
    published_date DATE,
    date_confidence TEXT,
    comment_count_hint INTEGER,
    reaction_count_hint INTEGER,
    is_verified BOOLEAN,
    collected_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(activity_urn),
    UNIQUE(url)
);
            

""")

# NOTE: this table is also self-provisioned automatically by
# linkedIn/utils/PipelineRunLogger.py the moment it's imported (see
# _ensure_pipeline_runs_table() there), so running this script is no
# longer required for linkedin_pipeline_v5.py / linkedin_source_monitor_v2.py
# to work on a fresh environment. It's kept here, in sync with that file,
# for anyone who prefers to provision the DB explicitly ahead of time —
# CREATE TABLE IF NOT EXISTS makes running both harmless.
#
# Renamed from the old generic `pipeline_runs` -> `linkedin_pipeline_runs`:
# LINKEDIN_DB_HOST/PORT/NAME/USER/PASSWORD (loaded above) actually point at
# the SAME Postgres host/db every other platform uses (fortress_ntxx_db on
# 10.10.116.170:35432 — same as ingest.py's POSTGRES_* config), so a
# generic `pipeline_runs` name meant LinkedIn's run-log rows were landing
# in the exact same table YouTube's own pipelines write to. This does NOT
# affect `linkedin_posts` (created above) or the shared `social_posts`
# table ingest.py writes to — only this run-history/bookkeeping table.
CREATE_PIPELINE_RUNS_SQL = """
CREATE TABLE IF NOT EXISTS linkedin_pipeline_runs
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
cur.execute(CREATE_PIPELINE_RUNS_SQL)

cur.execute("""
CREATE INDEX IF NOT EXISTS idx_linkedin_pipeline_runs_pipeline
ON linkedin_pipeline_runs(pipeline_name);
""")

cur.execute("""
CREATE INDEX IF NOT EXISTS idx_linkedin_pipeline_runs_started
ON linkedin_pipeline_runs(started_at DESC);
""")

cur.execute("""
CREATE INDEX IF NOT EXISTS idx_linkedin_pipeline_runs_status
ON linkedin_pipeline_runs(status);
""")

conn.commit()
cur.close()
conn.close()

print("LinkedIn table created successfully.")