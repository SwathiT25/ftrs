import os
from sqlalchemy.dialects.postgresql import JSONB
from dotenv import load_dotenv
from pathlib import Path

from sqlalchemy import (
    create_engine,
    MetaData,
    Table,
    Column,
    Integer,
    BigInteger,
    String,
    Text,
    TIMESTAMP,
    Date
)

BASE_DIR = Path(__file__).resolve().parent      # snapchat/config
load_dotenv(dotenv_path=BASE_DIR.parent / ".env")  # snapchat/.env ✅

DB_HOST = os.getenv("SNAPCHAT_DB_HOST")
DB_PORT = os.getenv("SNAPCHAT_DB_PORT")
DB_NAME = os.getenv("SNAPCHAT_DB_NAME")
DB_USER = os.getenv("SNAPCHAT_DB_USER")
DB_PASSWORD = os.getenv("SNAPCHAT_DB_PASSWORD")

DATABASE_URL = (
    f"postgresql+psycopg2://{DB_USER}:{DB_PASSWORD}"
    f"@{DB_HOST}:{DB_PORT}/{DB_NAME}"
)

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True
)

metadata = MetaData()

# snap_search_results_table = Table(
#     "snap_search_results",
#     metadata,

#     Column("crawler_run_id", String),
#     Column("collected_at_utc", TIMESTAMP),
#     Column("search_term", Text),
#     Column("spotlight_url", Text, primary_key=True),
#     Column("anchor_text", Text),
# )

# Renamed from snap_spotlight_metadata -> snapchat_posts to match the
# naming convention used by other platforms (e.g. linkedin_posts) and
# the table created in setup_database.py.
# snapchat_posts_table = Table(
#     "snapchat_posts",
#     metadata,

#     Column(
#         "id",
#         BigInteger,
#         primary_key=True,
#         autoincrement=True
#     ),

#     Column(
#         "spotlight_url",
#         Text,
#         unique=True,
#         nullable=False
#     ),

#     Column("platform", Text),
#     Column("search_term", Text),
#     Column("crawler_run_id", Text),
#     Column("collected_at_utc", TIMESTAMP),

#     Column("title", Text),
#     Column("caption", Text),
#     Column("language", Text),

#     Column("creator", Text),
#     Column("posted_at", Date),

#     Column("hashtags", Text),

#     Column("view_count", BigInteger),
#     Column("likes", BigInteger),
#     Column("comments", BigInteger),
#     Column("shares", BigInteger),

#     Column("embedded_comments", Integer),

#     Column("top_comments", JSONB),

#     Column("scraped_at_utc", TIMESTAMP),
# )


snapchat_posts = Table(
    "snapchat_posts",
    metadata,

    Column("id", BigInteger, primary_key=True, autoincrement=True),

    Column("keyword", Text),
    Column("spotlight_url", Text, nullable=False),

    Column("platform", Text),
    Column("search_term", Text),
    Column("crawler_run_id", Text),
    Column("collected_at_utc", TIMESTAMP(timezone=True)),

    Column("title", Text),
    Column("caption", Text),
    Column("language", Text),
    Column("creator", Text),

    Column("view_count", Integer),
    Column("likes", Integer),
    Column("comments", Integer),
    Column("shares", Integer),
    Column("comment_count", Integer),

    Column("embedded_comments", JSONB),
    Column("top_comments", JSONB),
    Column("top_comments_text", JSONB),
    Column("hashtags", JSONB),

    Column("posted_at", TIMESTAMP(timezone=True)),
    Column("scraped_at", TIMESTAMP(timezone=True)),
    Column("scraped_at_utc", TIMESTAMP(timezone=True)),
    # ingested_at, embedding, text_search, entities: DB-managed / enrichment — leave OUT
)