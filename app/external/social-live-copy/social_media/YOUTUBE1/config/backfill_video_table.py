import os

from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

# =========================================================
# CONFIG
# =========================================================

BASE_DIR = Path(__file__).resolve().parent.parent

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
# QUERIES
# =========================================================

COUNT_SOURCE_QUERY = text("""
SELECT COUNT(DISTINCT video_id)
FROM youtube_monitoring_data
WHERE video_id IS NOT NULL
""")

COUNT_TARGET_QUERY = text("""
SELECT COUNT(*)
FROM youtube_video_metadata
""")

BACKFILL_QUERY = text("""
INSERT INTO youtube_video_metadata
(
    video_id,

    keyword_group,
    source,

    channel_name,
    channel_id,

    video_title,
    video_url,
    video_description,

    video_published_at,

    video_view_count,
    video_like_count,
    video_comment_count
)
SELECT DISTINCT ON (video_id)

    video_id,

    keyword_group,
    source,

    channel_name,
    channel_id,

    video_title,
    video_url,
    video_description,

    video_published_at,

    video_view_count,
    video_like_count,
    video_comment_count

FROM youtube_monitoring_data

WHERE video_id IS NOT NULL

ORDER BY
    video_id,
    extraction_time DESC

ON CONFLICT (video_id)
DO NOTHING
""")

# =========================================================
# MAIN
# =========================================================

def main():

    print("\n===================================")
    print("YouTube Video Metadata Backfill")
    print("===================================\n")

    with engine.begin() as conn:

        source_videos = conn.execute(
            COUNT_SOURCE_QUERY
        ).scalar()

        before_count = conn.execute(
            COUNT_TARGET_QUERY
        ).scalar()

        conn.execute(
            BACKFILL_QUERY
        )

        after_count = conn.execute(
            COUNT_TARGET_QUERY
        ).scalar()

    inserted = after_count - before_count
    skipped = source_videos - inserted

    print(f"Videos discovered : {source_videos}")
    print(f"Videos inserted   : {inserted}")
    print(f"Videos skipped    : {skipped}")

    print("\n===================================")
    print(
        f"youtube_video_metadata rows: "
        f"{after_count}"
    )
    print("===================================\n")


if __name__ == "__main__":
    main()