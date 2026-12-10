"""
translation_service.py
----------------------
Reads aggregated statistics from the `translation_logs` table that is written
by the translation_pipeline (translation_pipeline/db.py → insert_translation_log).

The table schema is:
    id              BIGSERIAL    PRIMARY KEY
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
    table_name      VARCHAR(100)
    source_language VARCHAR(20)
    target_language VARCHAR(20)  NOT NULL
    rows_translated INTEGER      NOT NULL DEFAULT 0
    characters_count BIGINT      NOT NULL DEFAULT 0
    words_count     BIGINT       NOT NULL DEFAULT 0
    latency_ms      BIGINT       NOT NULL DEFAULT 0
    status          VARCHAR(20)  NOT NULL DEFAULT 'success'
    error_message   TEXT
"""

from typing import Optional
from socialmon_backend.database import SessionLocal
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _table_exists(db) -> bool:
    """Returns True if translation_logs exists in the current DB."""
    try:
        result = db.execute(text("""
            SELECT 1
            FROM information_schema.tables
            WHERE table_name = 'translation_logs'
        """))
        return result.fetchone() is not None
    except Exception:
        return False


def _ensure_translation_logs_table(db):
    """
    Auto-provision the translation_logs table when the Social Monitoring
    backend is connected to the same DB as the translation_pipeline.
    Safe to call repeatedly — checks existence first and handles race conditions.
    """
    if _table_exists(db):
        return

    try:
        db.execute(text("""
            CREATE TABLE IF NOT EXISTS translation_logs (
                id               BIGSERIAL    PRIMARY KEY,
                created_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
                table_name       VARCHAR(100),
                source_language  VARCHAR(20),
                target_language  VARCHAR(20)  NOT NULL,
                rows_translated  INTEGER      NOT NULL DEFAULT 0,
                characters_count BIGINT       NOT NULL DEFAULT 0,
                words_count      BIGINT       NOT NULL DEFAULT 0,
                latency_ms       BIGINT       NOT NULL DEFAULT 0,
                status           VARCHAR(20)  NOT NULL DEFAULT 'success',
                error_message    TEXT
            )
        """))
        db.execute(text(
            "ALTER TABLE translation_logs ADD COLUMN IF NOT EXISTS table_name VARCHAR(100);"
        ))
        db.execute(text(
            "CREATE INDEX IF NOT EXISTS idx_tl_created_at ON translation_logs (created_at DESC)"
        ))
        db.execute(text(
            "CREATE INDEX IF NOT EXISTS idx_tl_status ON translation_logs (status)"
        ))
        db.execute(text(
            "CREATE INDEX IF NOT EXISTS idx_tl_source_lang ON translation_logs (source_language)"
        ))
        db.execute(text(
            "CREATE INDEX IF NOT EXISTS idx_tl_table_name ON translation_logs (table_name)"
        ))
        db.commit()
    except Exception:
        db.rollback()


_PLATFORM_TABLE_PATTERNS: dict[str, list[str]] = {
    "twitter": ["%twitter%", "x_posts%"],
    "facebook": ["%facebook%"],
    "youtube": ["%youtube%"],
    "snapchat": ["%snapchat%", "snap_%"],
    "truthsocial": ["%truthsocial%", "%truth_social%"],
    "baidu_image": ["%baidu_image%"],
    "baidu_tieba": ["%baidu_tieba%"],
    "baidu_video": ["%baidu_video%"],
    "element": ["%element%", "%kashmirfight%"],
    "rocketchat": ["%rocketchat%", "%rocket_chat%"],
    "rocket-chat": ["%rocketchat%", "%rocket_chat%"],
    "truecaller": ["%truecaller%"],
    "wechat": ["%wechat%"],
}


def _get_platform_condition(platform: Optional[str]):
    """
    Returns SQL clause and params for filtering by platform table_name.
    If platform is None or 'all', returns empty condition.
    """
    if not platform or platform.strip().lower() == "all":
        return "", {}
    p = platform.strip().lower()
    patterns = _PLATFORM_TABLE_PATTERNS.get(p)
    if patterns:
        clauses = []
        params = {}
        for idx, pat in enumerate(patterns):
            key = f"platform_pattern_{idx}"
            clauses.append(f"lower(table_name) LIKE :{key}")
            params[key] = pat
        return f"AND ({' OR '.join(clauses)})", params
    return "AND lower(table_name) LIKE :platform_pattern", {"platform_pattern": f"%{p}%"}


# ---------------------------------------------------------------------------
# Public service functions
# ---------------------------------------------------------------------------

def get_translation_stats(platform: Optional[str] = None):
    """
    Returns an aggregated summary of translation activity (optionally filtered by platform):
        total_rows_translated
        total_characters
        total_words
        avg_latency_ms
        success_count
        failed_count
        success_rate  (0-100 float)
        last_run      (ISO timestamp string or None)
    """
    db = SessionLocal()
    try:
        _ensure_translation_logs_table(db)

        cond, params = _get_platform_condition(platform)

        # Exclude English rows from statistics
        exclude_eng = "(source_language IS NULL OR lower(source_language) NOT IN ('en', 'english'))"
        where_clause = f"WHERE {exclude_eng} {cond}"

        query = f"""
            SELECT
                COALESCE(SUM(rows_translated), 0)       AS total_rows_translated,
                COALESCE(SUM(characters_count), 0)      AS total_characters,
                COALESCE(SUM(words_count), 0)           AS total_words,
                COALESCE(AVG(latency_ms), 0)            AS avg_latency_ms,
                COUNT(*) FILTER (WHERE status = 'success') AS success_count,
                COUNT(*) FILTER (WHERE status = 'failed')  AS failed_count,
                MAX(created_at)                         AS last_run
            FROM translation_logs
            {where_clause}
        """

        result = db.execute(text(query), params)
        row = result.fetchone()
        if row is None:
            return _empty_stats()

        d = dict(row._mapping)
        total = (d["success_count"] or 0) + (d["failed_count"] or 0)
        success_rate = round((d["success_count"] / total * 100), 1) if total > 0 else 0.0

        return {
            "total_rows_translated": int(d["total_rows_translated"] or 0),
            "total_characters":      int(d["total_characters"] or 0),
            "total_words":           int(d["total_words"] or 0),
            "avg_latency_ms":        round(float(d["avg_latency_ms"] or 0), 1),
            "success_count":         int(d["success_count"] or 0),
            "failed_count":          int(d["failed_count"] or 0),
            "success_rate":          success_rate,
            "last_run":              d["last_run"].isoformat() if d["last_run"] else None,
        }

    except ProgrammingError:
        return _empty_stats()
    finally:
        db.close()


def _empty_stats():
    return {
        "total_rows_translated": 0,
        "total_characters":      0,
        "total_words":           0,
        "avg_latency_ms":        0.0,
        "success_count":         0,
        "failed_count":          0,
        "success_rate":          0.0,
        "last_run":              None,
    }


def get_language_breakdown(platform: Optional[str] = None):
    """
    Returns a list of { source_language, row_count } sorted by row_count desc
    for non-English source languages, optionally filtered by platform.
    Recognized languages are grouped under their display name; anything else
    (unrecognized/combined codes, or missing/blank detections) is grouped
    into a single "Other" bucket so the total reconciles with the overall
    translation stats instead of silently dropping rows.
    """
    db = SessionLocal()
    try:
        _ensure_translation_logs_table(db)

        cond, params = _get_platform_condition(platform)

        query = f"""
            SELECT
                source_language,
                SUM(rows_translated) AS row_count
            FROM translation_logs
            WHERE status = 'success'
              AND (source_language IS NULL OR lower(source_language) NOT IN ('en', 'english'))
              {cond}
            GROUP BY source_language
            HAVING SUM(rows_translated) > 0
            ORDER BY row_count DESC
        """

        result = db.execute(text(query), params)

        LANGUAGE_MAP = {
            'zh': 'Chinese', 'chinese': 'Chinese',
            'as': 'Assamese', 'assamese': 'Assamese',
            'hi': 'Hindi', 'hindi': 'Hindi',
            'ne': 'Nepali', 'nepali': 'Nepali',
            'ru': 'Russian', 'russian': 'Russian',
            'pa': 'Punjabi', 'punjabi': 'Punjabi',
            'ar': 'Arabic', 'arabic': 'Arabic',
            'ur': 'Urdu', 'urdu': 'Urdu',
            'mni': 'Manipuri', 'manipuri': 'Manipuri',
            'ta': 'Tamil', 'tamil': 'Tamil',
            'te': 'Telugu', 'telugu': 'Telugu',
            'bn': 'Bengali', 'bengali': 'Bengali',
            'kn': 'Kannada', 'kannada': 'Kannada',
            'my': 'Burmese', 'burmese': 'Burmese',
            'bal': 'Baluchi', 'baluchi': 'Baluchi',
            'ps': 'Pashto', 'pashto': 'Pashto',
            'mizo': 'Mizo', 'lus': 'Mizo',
            'ml': 'Malayalam', 'malayalam': 'Malayalam',
        }

        OTHER_LABEL = "Other"

        breakdown_dict = {}
        for row in result:
            raw_lang = row._mapping["source_language"]
            row_count = int(row._mapping["row_count"] or 0)

            lang_lower = raw_lang.strip().lower() if raw_lang else ""
            mapped_lang = LANGUAGE_MAP.get(lang_lower, OTHER_LABEL)

            breakdown_dict[mapped_lang] = breakdown_dict.get(mapped_lang, 0) + row_count

        breakdown_list = [
            {
                "source_language": lang,
                "row_count":       count,
            }
            for lang, count in breakdown_dict.items()
        ]
        breakdown_list.sort(key=lambda x: x["row_count"], reverse=True)
        return breakdown_list

    except ProgrammingError:
        return []
    finally:
        db.close()


def get_recent_translation_logs(limit: int = 50, offset: int = 0, platform: Optional[str] = None):
    """
    Returns the most recent `limit` rows from translation_logs, newest first.
    Optionally filtered by platform table_name.
    """
    limit  = min(max(limit,  1), 200)
    offset = max(offset, 0)

    db = SessionLocal()
    try:
        _ensure_translation_logs_table(db)

        cond, params = _get_platform_condition(platform)
        exclude_eng = "(source_language IS NULL OR lower(source_language) NOT IN ('en', 'english'))"
        where_clause = f"WHERE {exclude_eng} {cond}"

        params["limit"] = limit
        params["offset"] = offset

        query = f"""
            SELECT
                id,
                created_at,
                table_name,
                source_language,
                target_language,
                rows_translated,
                characters_count,
                words_count,
                latency_ms,
                status,
                error_message
            FROM translation_logs
            {where_clause}
            ORDER BY created_at DESC
            LIMIT :limit OFFSET :offset
        """

        result = db.execute(text(query), params)

        LANGUAGE_MAP = {
            'zh': 'Chinese', 'chinese': 'Chinese',
            'as': 'Assamese', 'assamese': 'Assamese',
            'hi': 'Hindi', 'hindi': 'Hindi',
            'ne': 'Nepali', 'nepali': 'Nepali',
            'ru': 'Russian', 'russian': 'Russian',
            'pa': 'Punjabi', 'punjabi': 'Punjabi',
            'ar': 'Arabic', 'arabic': 'Arabic',
            'ur': 'Urdu', 'urdu': 'Urdu',
            'mni': 'Manipuri', 'manipuri': 'Manipuri',
            'ta': 'Tamil', 'tamil': 'Tamil',
            'te': 'Telugu', 'telugu': 'Telugu',
            'bn': 'Bengali', 'bengali': 'Bengali',
            'kn': 'Kannada', 'kannada': 'Kannada',
            'my': 'Burmese', 'burmese': 'Burmese',
            'bal': 'Baluchi', 'baluchi': 'Baluchi',
            'ps': 'Pashto', 'pashto': 'Pashto',
            'mizo': 'Mizo', 'lus': 'Mizo',
            'ml': 'Malayalam', 'malayalam': 'Malayalam',
            'en': 'English', 'english': 'English',
        }

        rows = []
        for row in result:
            d = dict(row._mapping)
            d["created_at"] = d["created_at"].isoformat() if d["created_at"] else None
            
            # Map source language code to full form
            if d.get("source_language"):
                src_lower = d["source_language"].lower()
                d["source_language"] = LANGUAGE_MAP.get(src_lower, d["source_language"].capitalize())
                
            # Map target language code to full form
            if d.get("target_language"):
                tgt_lower = d["target_language"].lower()
                d["target_language"] = LANGUAGE_MAP.get(tgt_lower, d["target_language"].capitalize())
                
            rows.append(d)
        return rows

    except ProgrammingError:
        return []
    finally:
        db.close()


def get_daily_translation_trend(days: int = 30, platform: Optional[str] = None):
    """
    Returns daily aggregated rows_translated for the last `days` calendar days,
    optionally filtered by platform.
    """
    days = min(max(days, 1), 365)

    db = SessionLocal()
    try:
        _ensure_translation_logs_table(db)

        cond, params = _get_platform_condition(platform)
        params["days"] = days

        query = f"""
            SELECT
                DATE(created_at)           AS date,
                SUM(rows_translated)       AS rows_translated,
                SUM(characters_count)      AS characters_count,
                SUM(words_count)           AS words_count
            FROM translation_logs
            WHERE
                created_at >= NOW() - (:days || ' days')::INTERVAL
                AND status = 'success'
                AND (source_language IS NULL OR lower(source_language) NOT IN ('en', 'english'))
                {cond}
            GROUP BY DATE(created_at)
            ORDER BY date ASC
        """

        result = db.execute(text(query), params)

        return [
            {
                "date":             str(row._mapping["date"]),
                "rows_translated":  int(row._mapping["rows_translated"] or 0),
                "characters_count": int(row._mapping["characters_count"] or 0),
                "words_count":      int(row._mapping["words_count"] or 0),
            }
            for row in result
        ]

    except ProgrammingError:
        return []
    finally:
        db.close()