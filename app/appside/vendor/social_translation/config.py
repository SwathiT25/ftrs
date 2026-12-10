import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

DB_CONFIG = {
    "host": os.getenv("DB_HOST", ""),
    "database": os.getenv("DB_NAME", ""),
    "user": os.getenv("DB_USER", "postgres"),
    "password": os.getenv("DB_PASSWORD", ""),
    "port": int(os.getenv("DB_PORT", "")),
}

TRANSLATE_SERVICE_URL = os.getenv("TRANSLATE_SERVICE_URL", "http://localhost:8048")
TARGET_LANG = os.getenv("TARGET_LANG", "en")

# Optional list of specific table names to translate (e.g. "telegram_posts,youtube_posts,facebook_posts").
# If empty, auto-discovers all tables in the database.
_target_tables_str = os.getenv("TARGET_TABLES", "").strip()
TARGET_TABLES = [t.strip() for t in _target_tables_str.split(",") if t.strip()] if _target_tables_str else []

# Tables with a huge historical backlog where only recent rows should be language-detected / translated, so the
# backlog does not crowd out fresh posts from the other tables (all tables share one worker pool and a time cap).
# Format (env TRANSLATE_SINCE, comma separated):  table:timestamp_column:ISO_timestamp
#   e.g. TRANSLATE_SINCE=baidu_images:collected_time:2026-11-25T00:00:00+05:30
# Set TRANSLATE_SINCE=none to switch the default off. Tables not listed are processed in full, as before.
TABLE_SINCE = {"baidu_images": ("collected_time", "2026-11-25T00:00:00+05:30")}
_since_str = os.getenv("TRANSLATE_SINCE")
if _since_str is not None:
    TABLE_SINCE = {}
    for _item in _since_str.split(","):
        _parts = _item.strip().split(":", 2)
        if len(_parts) == 3 and all(_parts):
            TABLE_SINCE[_parts[0]] = (_parts[1], _parts[2])

# Concurrent translate_text() calls in flight at once. Validated against the
# actual service with 10-30 concurrent requests (including realistic
# entity-heavy text) with 100% success - 10 is a conservative starting point
# given the GPU backing Gemma is shared with other, unrelated workloads.
MAX_WORKERS = int(os.getenv("MAX_WORKERS", "4"))

# Per-request HTTP read timeout in seconds for the translation service.
# 90s was the original default (covers long fallback chains: gemma -> indictrans2 -> sarvam).
# Lower this (e.g. 30-60) if the service is fast and stable; the retry logic
# in translate_client.py will handle transient slowness.
TRANSLATE_TIMEOUT = int(os.getenv("TRANSLATE_TIMEOUT", "180"))

# Column names (in any table) treated as translatable, provided their SQL type
# is text/character varying. Can be overridden or extended via .env: CANDIDATE_TEXT_FIELDS=col1,col2
_candidate_text_str = os.getenv("CANDIDATE_TEXT_FIELDS", "").strip()
if _candidate_text_str:
    CANDIDATE_TEXT_FIELDS = [f.strip() for f in _candidate_text_str.split(",") if f.strip()]
else:
    CANDIDATE_TEXT_FIELDS = [
        "text", "caption", "captions", "main_text", "title", "description",
        "message", "message_rich", "content", "content_text", "body", "comment_text",
        "video_title", "video_description", "post_text", "full_text", "tweet_text", "tweet",
        "desc", "text_plain", "spoiler_text",
        "source_page_title"  # baidu_images: Chinese title of the page the image came from
    ]

# Candidate primary key/ID column names. Can be overridden or extended via .env: CANDIDATE_ID_FIELDS=id1,id2
_candidate_id_str = os.getenv("CANDIDATE_ID_FIELDS", "").strip()
if _candidate_id_str:
    CANDIDATE_ID_FIELDS = [f.strip() for f in _candidate_id_str.split(",") if f.strip()]
else:
    CANDIDATE_ID_FIELDS = [
        "tweet_id", "comment_id", "post_id", "video_id", "message_id",
        "channel_id", "guid", "uuid", "id", "url", "pin_id"
    ]
