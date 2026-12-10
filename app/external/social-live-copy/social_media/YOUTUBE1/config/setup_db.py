import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent          # YOUTUBE1/config
load_dotenv(dotenv_path=BASE_DIR.parent / ".env")    # YOUTUBE1/.env  ✅

DB_HOST = os.getenv("YOUTUBE_DB_HOST")
DB_PORT = os.getenv("YOUTUBE_DB_PORT")
DB_NAME = os.getenv("YOUTUBE_DB_NAME")
DB_USER = os.getenv("YOUTUBE_DB_USER")
DB_PASSWORD = os.getenv("YOUTUBE_DB_PASSWORD")

DATABASE_URL = (
    f"postgresql+psycopg2://{DB_USER}:{DB_PASSWORD}"
    f"@{DB_HOST}:{DB_PORT}/{DB_NAME}"
)

engine = create_engine(DATABASE_URL)


CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS youtube_monitoring_data (
    id SERIAL PRIMARY KEY,

    keyword_group TEXT,
    source TEXT,

    channel_name TEXT,
    channel_id TEXT,

    video_id TEXT,
    video_title TEXT,
    video_description TEXT,

    video_view_count BIGINT,
    video_like_count BIGINT,
    video_comment_count BIGINT,
    video_url TEXT,

    comment_id TEXT UNIQUE,
    parent_id TEXT,
    is_reply BOOLEAN,

    author_display_name TEXT,
    author_channel_id TEXT,

    comment_text TEXT,

    like_count INTEGER,

    published_at TIMESTAMP,
    updated_at TIMESTAMP,
    extraction_time TIMESTAMP,

    video_published_at TIMESTAMP
);
"""


CREATE_PIPELINE_RUNS_SQL = """
CREATE TABLE IF NOT EXISTS pipeline_runs
(
    id                  BIGSERIAL PRIMARY KEY,

    run_id              UUID NOT NULL UNIQUE,

    pipeline_name       VARCHAR(100) NOT NULL,

    started_at          TIMESTAMP NOT NULL,

    finished_at         TIMESTAMP,

    duration_seconds    INTEGER,

    status              VARCHAR(20) NOT NULL,

    item_type           VARCHAR(30),

    items_loaded        INTEGER NOT NULL DEFAULT 0,

    items_processed     INTEGER NOT NULL DEFAULT 0,

    rows_inserted       INTEGER NOT NULL DEFAULT 0,

    duplicates_skipped  INTEGER NOT NULL DEFAULT 0,

    warnings            INTEGER NOT NULL DEFAULT 0,

    warning_summary     JSONB DEFAULT '{}'::jsonb,

    errors              INTEGER NOT NULL DEFAULT 0,

    error_summary       JSONB DEFAULT '{}'::jsonb,

    status_message      TEXT,

    created_at          TIMESTAMP NOT NULL DEFAULT NOW(),

    rows_collected      INTEGER NOT NULL DEFAULT 0,

    video_metadata_upserted INTEGER NOT NULL DEFAULT 0
);
"""


# Migration statements for existing databases where pipeline_runs
# may already exist without these columns/defaults.
ALTER_PIPELINE_RUNS_SQL = [
    """
    ALTER TABLE pipeline_runs
    ADD COLUMN IF NOT EXISTS rows_collected INTEGER NOT NULL DEFAULT 0;
    """,

    """
    ALTER TABLE pipeline_runs
    ADD COLUMN IF NOT EXISTS video_metadata_upserted INTEGER NOT NULL DEFAULT 0;
    """,

    """
    ALTER TABLE pipeline_runs
    ALTER COLUMN warning_summary SET DEFAULT '{}'::jsonb;
    """,

    """
    ALTER TABLE pipeline_runs
    ALTER COLUMN error_summary SET DEFAULT '{}'::jsonb;
    """
]


CREATE_INDEXES_SQL = [
    """
    CREATE INDEX IF NOT EXISTS idx_youtube_video_id
    ON youtube_monitoring_data(video_id);
    """,

    """
    CREATE INDEX IF NOT EXISTS idx_youtube_channel_id
    ON youtube_monitoring_data(channel_id);
    """,

    """
    CREATE INDEX IF NOT EXISTS idx_youtube_published_at
    ON youtube_monitoring_data(published_at);
    """,

    """
    CREATE INDEX IF NOT EXISTS idx_youtube_video_published_at
    ON youtube_monitoring_data(video_published_at);
    """,

    """
    CREATE INDEX IF NOT EXISTS idx_youtube_keyword_group
    ON youtube_monitoring_data(keyword_group);
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_pipeline_runs_pipeline
    ON pipeline_runs(pipeline_name);
    """,

    """
    CREATE INDEX IF NOT EXISTS idx_pipeline_runs_started
    ON pipeline_runs(started_at DESC);
    """,

    """
    CREATE INDEX IF NOT EXISTS idx_pipeline_runs_status
    ON pipeline_runs(status);
    """
]


def main():
    print("Connecting to PostgreSQL...")

    with engine.begin() as conn:

        conn.execute(text(CREATE_TABLE_SQL))

        conn.execute(text(CREATE_PIPELINE_RUNS_SQL))

        for sql in ALTER_PIPELINE_RUNS_SQL:
            conn.execute(text(sql))

        for sql in CREATE_INDEXES_SQL:
            conn.execute(text(sql))

    print("youtube_monitoring_data table ready.")
    print("pipeline_runs table ready and migrated.")
    print("Indexes ready.")
    print("Setup completed successfully.")


if __name__ == "__main__":
    main()