import os
from datetime import datetime, timedelta
from pathlib import Path

try:  # optional: the processing container passes everything as real env vars
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

BASE_DIR = Path(__file__).resolve().parent
if load_dotenv:
    load_dotenv(BASE_DIR / ".env")

DB_CONFIG = {
    "host": os.getenv("DB_HOST", ""),
    "database": os.getenv("DB_NAME", ""),
    "user": os.getenv("DB_USER", "postgres"),
    "password": os.getenv("DB_PASSWORD", ""),
    "port": int(os.getenv("DB_PORT") or 5432),
}

TRANSLATE_SERVICE_URL = os.getenv("TRANSLATE_SERVICE_URL", "http://localhost:8048")
TARGET_LANG = os.getenv("TARGET_LANG", "en")

# --- Legacy single-source vars (still used directly by anything not yet
# migrated to the PIPELINES registry below, e.g. existing dashboard code
# defaulting to "trusted") ---
SOURCE_SCHEMA = os.getenv("SOURCE_SCHEMA", "raw")
SOURCE_TABLE = os.getenv("SOURCE_TABLE", "scraped_articles_trusted")
TRANSLATED_SCHEMA = os.getenv("TRANSLATED_SCHEMA", "raw")
TRANSLATED_TABLE = os.getenv("TRANSLATED_TABLE", "trustedsource_translated")

_target_tables_str = os.getenv("TARGET_TABLES", "").strip()
TARGET_TABLES = [t.strip() for t in _target_tables_str.split(",") if t.strip()] if _target_tables_str else []

MAX_WORKERS = int(os.getenv("MAX_WORKERS", "6"))
TRANSLATE_TIMEOUT = int(os.getenv("TRANSLATE_TIMEOUT", "120"))

CANDIDATE_TEXT_FIELDS = [
    "text",
    "caption",
    "captions",
    "title",
    "description",
    "message",
    "message_rich",
    "content",
    "body",
    "comment_text",
    "video_title",
    "video_description",
    "post_text",
]


def _proc_since():
    """PROC_SINCE_HOURS (default 24) bounds how far back a run looks: the first run backfills that window, later runs are
    incremental because rows already in the translated table are skipped. 0 = no bound (full backlog)."""
    hrs = float(os.getenv("PROC_SINCE_HOURS", "24") or 0)
    return None if hrs <= 0 else datetime.utcnow() - timedelta(hours=hrs)


def _parse_dt(val):
    """Parses an ISO timestamp from .env (e.g. '2026-09-03T00:00:00').
    Returns None if unset/blank, meaning "no cutoff, process everything"."""
    if not val or not val.strip():
        return None
    return datetime.fromisoformat(val.strip())


# =====================================================================
# Multi-source pipeline registry.
#
# Each entry fully describes one independent source -> translated-table
# pipeline: where to read from, where to write flags/translations, how
# strict language detection should be, whether to backfill or only
# process content from a cutoff timestamp onward, and how often it
# should run unattended.
#
# `run.py --source <key> --mode ...` selects one of these by key.
# =====================================================================

PIPELINES = {
    "trusted": {
        "label": "Trusted Source",
        "source_schema": SOURCE_SCHEMA,
        "source_table": SOURCE_TABLE,
        "translated_schema": TRANSLATED_SCHEMA,
        "translated_table": TRANSLATED_TABLE,
        # Trusted-source scrapers are curated, so a single top-1 language
        # guess is normally reliable enough - keep the existing behaviour.
        "multi_lang_detection": False,
        "lang_confidence_threshold": float(os.getenv("TRUSTED_LANG_CONFIDENCE_THRESHOLD", "0.4")),
        # Column on the SOURCE table used for the "only new content" cutoff
        # below. CONFIRM this column actually exists on
        # raw.scraped_articles_trusted with this name before relying on it -
        # if it's named differently (e.g. created_at), update this value.
        "scraped_at_column": os.getenv("TRUSTED_SCRAPED_AT_COLUMN", "scraped_at"),
        # Only rows with scraped_at_column >= this timestamp are considered
        # "new" and eligible for language detection. Leave unset (blank in
        # .env) to process the full backlog; set it to "now" once, to start
        # only processing content ingested from that point forward and
        # deliberately leave the existing backlog untouched.
        "start_at": _parse_dt(os.getenv("TRUSTED_PIPELINE_START_AT")) or _proc_since(),
        # Worker-mode poll interval. 43200s = 12h = twice a day.
        "poll_interval_seconds": int(os.getenv("TRUSTED_POLL_INTERVAL_SECONDS", "43200")),
    },
    "gdelt": {
        "label": "GDELT",
        "source_schema": os.getenv("GDELT_SOURCE_SCHEMA", "raw"),
        "source_table": os.getenv("GDELT_SOURCE_TABLE", "scraped_articles"),
        "translated_schema": os.getenv("GDELT_TRANSLATED_SCHEMA", "raw"),
        "translated_table": os.getenv("GDELT_TRANSLATED_TABLE", "gdelt_translated"),
        # GDELT content is far noisier (nav menus, boilerplate, mixed-script
        # junk - see id=141 in trusted). Use fastText's top-k candidates and
        # only trust the top guess if it clears a (higher) confidence bar;
        # otherwise leave it un-translated rather than risk a wrong-language
        # mistranslation.
        "multi_lang_detection": True,
        "lang_candidates_k": int(os.getenv("GDELT_LANG_CANDIDATES_K", "3")),
        "lang_confidence_threshold": float(os.getenv("GDELT_LANG_CONFIDENCE_THRESHOLD", "0.5")),
        "scraped_at_column": os.getenv("GDELT_SCRAPED_AT_COLUMN", "scraped_at"),
        "start_at": _parse_dt(os.getenv("GDELT_PIPELINE_START_AT")) or _proc_since(),
        # 3600s = 1h.
        "poll_interval_seconds": int(os.getenv("GDELT_POLL_INTERVAL_SECONDS", "3600")),
    },
}
