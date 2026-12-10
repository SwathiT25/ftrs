import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from pathlib import Path

# =========================================================
# CONFIG
# =========================================================

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(BASE_DIR.parent / ".env")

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

# =========================================================
# TABLE
# =========================================================

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS youtube_video_metadata (

    video_id TEXT PRIMARY KEY,

    keyword_group TEXT,
    source TEXT,

    channel_name TEXT,
    channel_id TEXT,

    video_title TEXT,
    video_url TEXT,
    video_description TEXT,

    video_published_at TIMESTAMP,

    video_view_count BIGINT,
    video_like_count BIGINT,
    video_comment_count BIGINT,

    video_duration_seconds INTEGER,
    video_duration_minutes NUMERIC(10,2),

    transcript_available BOOLEAN,
    transcript_language TEXT,

    transcript_word_count INTEGER,
    transcript_length_chars INTEGER,

    transcript_text TEXT,

    importance_score NUMERIC(10,4),
    importance_bucket TEXT,

    last_transcript_attempt TIMESTAMP,
    last_enrichment_attempt TIMESTAMP,

    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW(),

    transcript_fetch_status TEXT,
    transcript_error TEXT
);
"""

# =========================================================
# INDEXES
# =========================================================

CREATE_INDEXES_SQL = [
    """
    CREATE INDEX IF NOT EXISTS idx_yvm_channel_id
    ON youtube_video_metadata(channel_id);
    """,

    """
    CREATE INDEX IF NOT EXISTS idx_yvm_keyword_group
    ON youtube_video_metadata(keyword_group);
    """,

    """
    CREATE INDEX IF NOT EXISTS idx_yvm_video_published_at
    ON youtube_video_metadata(video_published_at);
    """,

    """
    CREATE INDEX IF NOT EXISTS idx_yvm_importance_score
    ON youtube_video_metadata(importance_score);
    """,

    """
    CREATE INDEX IF NOT EXISTS idx_yvm_transcript_available
    ON youtube_video_metadata(transcript_available);
    """,

    """
    CREATE INDEX IF NOT EXISTS idx_yvm_last_enrichment_attempt
    ON youtube_video_metadata(last_enrichment_attempt);
    """
]

# =========================================================
# MAIN
# =========================================================

def main():
    print("Connecting to PostgreSQL...")

    with engine.begin() as conn:
        conn.execute(text(CREATE_TABLE_SQL))

        for sql in CREATE_INDEXES_SQL:
            conn.execute(text(sql))

    print("youtube_video_metadata table ready.")
    print("Indexes ready.")
    print("Setup completed successfully.")


if __name__ == "__main__":
    main()