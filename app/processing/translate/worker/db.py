import os
import logging

import psycopg2
from psycopg2 import sql

from config import CANDIDATE_TEXT_FIELDS, DB_CONFIG

logger = logging.getLogger("translation_pipeline.db")

TEXT_TYPES = ("text", "character varying")


def get_connection():
    # application_name feeds the landing envelope columns (_lane/_feed) on the translated tables
    return psycopg2.connect(application_name=os.getenv("TRANSLATE_APP_NAME", "processing.translate#translate-news"), **DB_CONFIG)


def list_tables(conn):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT table_name FROM information_schema.tables
            WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
            """
        )
        return [row[0] for row in cur.fetchall()]


def get_columns(conn, table_name, schema="public"):
    """Returns {column_name: data_type} for a table in the given schema."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT column_name, data_type FROM information_schema.columns
            WHERE table_schema = %s AND table_name = %s
            """,
            (schema, table_name),
        )
        return {row[0]: row[1] for row in cur.fetchall()}


def get_translatable_columns(conn, table_name):
    """Text/varchar columns whose name matches a known content field."""
    columns = get_columns(conn, table_name)
    return [
        name
        for name in CANDIDATE_TEXT_FIELDS
        if name in columns and columns[name] in TEXT_TYPES
    ]


def ensure_column(conn, table_name, column_name, sql_type="TEXT", schema="public"):
    """Ensures a single column exists on schema.table_name. No-op if present.
    schema defaults to 'public' for backward compatibility with existing
    callers that operate on unqualified/public tables; pass the real
    schema (e.g. 'raw') for anything created via _qualified()."""
    existing = get_columns(conn, table_name, schema=schema)
    if column_name in existing:
        return
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL("ALTER TABLE {} ADD COLUMN {} " + sql_type).format(
                _qualified(schema, table_name), sql.Identifier(column_name)
            )
        )
    conn.commit()
    logger.info(f"{schema}.{table_name}: added column {column_name}")


def ensure_translated_columns(conn, table_name, source_columns):
    """Ensures a translated_<col> TEXT column exists for each source column.
    Returns {source_col: translated_col}."""
    mapping = {col: f"translated_{col}" for col in source_columns}
    for translated_col in mapping.values():
        ensure_column(conn, table_name, translated_col)
    return mapping


def get_primary_key_columns(conn, table_name):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT a.attname
            FROM   pg_index i
            JOIN   pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
            WHERE  i.indrelid = %s::regclass AND i.indisprimary
            """,
            (table_name,),
        )
        return [row[0] for row in cur.fetchall()]


def ensure_translation_logs_table(conn):
    """Creates the translation_logs table and indexes if they do not already exist.

    Optional: the processing role has no CREATE on public (infra/db/processing_hba.md section 3b), so when the table is
    missing and cannot be created the worker carries on without run-summary logs (insert_translation_log is already
    best-effort)."""
    try:
        _ensure_translation_logs_table(conn)
    except psycopg2.Error as e:
        conn.rollback()
        logger.warning("translation_logs unavailable (%s) - continuing without run summaries", str(e).strip().splitlines()[0])


def _ensure_translation_logs_table(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.translation_logs') IS NOT NULL")
        if cur.fetchone()[0]:
            conn.commit()
            return
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS translation_logs (
                id              BIGSERIAL    PRIMARY KEY,
                created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
                table_name      VARCHAR(100),
                source_language VARCHAR(20),
                target_language VARCHAR(20)  NOT NULL,
                rows_translated INTEGER      NOT NULL DEFAULT 0,
                characters_count BIGINT      NOT NULL DEFAULT 0,
                words_count     BIGINT       NOT NULL DEFAULT 0,
                latency_ms      BIGINT       NOT NULL DEFAULT 0,
                status          VARCHAR(20)  NOT NULL DEFAULT 'success',
                error_message   TEXT
            )
            """
        )
        cur.execute(
            """
            ALTER TABLE translation_logs ADD COLUMN IF NOT EXISTS table_name VARCHAR(100);
            """
        )
        cur.execute(
            """
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM information_schema.columns
                    WHERE table_name = 'translation_logs' AND column_name = 'translation_time_ms'
                ) THEN
                    ALTER TABLE translation_logs RENAME COLUMN translation_time_ms TO latency_ms;
                END IF;
            END $$;
            """
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_tl_created_at ON translation_logs (created_at DESC)"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_tl_status ON translation_logs (status)"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_tl_source_lang ON translation_logs (source_language)"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_tl_table_name ON translation_logs (table_name)"
        )
    conn.commit()
    logger.info("translation_logs table ready")


def insert_translation_log(
    conn,
    *,
    table_name=None,
    source_language=None,
    target_language,
    rows_translated=0,
    characters_count=0,
    words_count=0,
    latency_ms=0,
    status="success",
    error_message=None,
):
    """Inserts one summary record into translation_logs.

    Uses a savepoint so that a logging failure never rolls back a
    translation that has already been committed to the target table.
    """
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO translation_logs
                    (table_name, source_language, target_language, rows_translated,
                     characters_count, words_count, latency_ms,
                     status, error_message)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    table_name,
                    source_language,
                    target_language,
                    rows_translated,
                    characters_count,
                    words_count,
                    latency_ms,
                    status,
                    error_message,
                ),
            )
        conn.commit()
    except Exception as exc:
        conn.rollback()
        logger.error(f"insert_translation_log failed (log entry lost, translations safe): {exc}")


# =====================================================================
# Article translation pipeline: raw.<source table> (read-only)
# -> raw.<translated table> (language flags, then translated text)
#
# Generalized to support multiple independent sources (trusted, GDELT, ...)
# via schema/table parameters - nothing here is hardcoded to one source.
# =====================================================================

def _qualified(schema, table):
    """Safely quoted schema.table identifier for use in sql.SQL(...)."""
    return sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(table))


def ensure_translated_data_table(conn, schema, table):
    """Creates the translated_data-style tracking table if missing, and
    ensures the multi-language-detection columns exist on it too (harmless
    no-op for sources that don't use them). Never touches the source table."""
    qualified = _qualified(schema, table)
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass(%s) IS NOT NULL", (f'"{schema}"."{table}"',))
        exists = cur.fetchone()[0]
    if not exists:  # CREATE TABLE IF NOT EXISTS would still demand CREATE on the schema, which the processing role lacks
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL(
                    """
                    CREATE TABLE IF NOT EXISTS {} (
                        id BIGSERIAL PRIMARY KEY,
                        source_id BIGINT NOT NULL UNIQUE,
                        sourceurl TEXT NOT NULL UNIQUE,
                        detected_language TEXT,
                        translation_required BOOLEAN,
                        translated_title TEXT,
                        translated_content TEXT,
                        target_language TEXT DEFAULT 'en',
                        translation_status TEXT DEFAULT 'pending',
                        translated_at TIMESTAMP,
                        error_message TEXT
                    )
                    """
                ).format(qualified)
            )
    conn.commit()

    # Multi-language detection support (used by GDELT; harmless elsewhere).
    ensure_column(conn, table, "language_confidence", "DOUBLE PRECISION", schema=schema)
    ensure_column(conn, table, "language_candidates", "TEXT", schema=schema)

    logger.info(f"{schema}.{table} ready")


def fetch_articles_needing_detection(
    conn,
    source_schema,
    source_table,
    translated_schema,
    translated_table,
    limit=None,
    since=None,
    since_column="scraped_at",
):
    """SELECT-only read from the read-only source table: articles that do
    not yet have a corresponding row in translated_data. Never writes to
    the source table.

    If `since` is given (a datetime), only rows where
    `since_column >= since` are considered - use this to only process
    newly-ingested content going forward, leaving an existing backlog
    untouched."""
    source_q = _qualified(source_schema, source_table)
    translated_q = _qualified(translated_schema, translated_table)
    query = sql.SQL(
        """
        SELECT s.id, s.sourceurl, s.article_title, s.article_content
        FROM {} s
        WHERE NOT EXISTS (
            SELECT 1 FROM {} t WHERE t.source_id = s.id
        )
        """
    ).format(source_q, translated_q)

    params = []
    if since is not None:
        query = sql.SQL("{} AND s.{} >= %s").format(query, sql.Identifier(since_column))
        params.append(since)

    query = sql.SQL("{} ORDER BY s.id").format(query)

    if limit is not None:
        query = sql.SQL("{} LIMIT %s").format(query)
        params.append(limit)

    with conn.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchall()


def upsert_language_detection(
    conn,
    schema,
    table,
    source_id,
    sourceurl,
    detected_language,
    translation_required,
    translation_status,
    language_confidence=None,
    language_candidates=None,
):
    """Inserts/updates a translated_data row with language-detection
    results only. Never touches translated_title/translated_content.

    language_confidence: top-guess confidence (0-1), stored for review.
    language_candidates: optional JSON string of the top-k candidates
    (used by multi-language detection sources like GDELT)."""
    qualified = _qualified(schema, table)
    query = sql.SQL(
        """
        INSERT INTO {} (
            source_id, sourceurl, detected_language, translation_required,
            translation_status, language_confidence, language_candidates
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (source_id) DO UPDATE SET
            sourceurl = EXCLUDED.sourceurl,
            detected_language = EXCLUDED.detected_language,
            translation_required = EXCLUDED.translation_required,
            translation_status = EXCLUDED.translation_status,
            language_confidence = EXCLUDED.language_confidence,
            language_candidates = EXCLUDED.language_candidates
        """
    ).format(qualified)
    with conn.cursor() as cur:
        cur.execute(
            query,
            (
                source_id,
                sourceurl,
                detected_language,
                translation_required,
                translation_status,
                language_confidence,
                language_candidates,
            ),
        )
    conn.commit()


def fetch_pending_translation_rows(
    conn, schema, table, limit=None,
    source_schema=None, source_table=None, since=None, since_column="scraped_at",
):
    """Rows still needing translation: translation_required = true AND
    translation_status = 'pending'/'failed'/NULL. Failed rows stay 'failed'
    until reset back to 'pending' (e.g. directly in SQL) so they are
    retryable without being silently re-picked up forever. Rows marked
    'low_confidence' are NOT included here - they were deliberately held
    back because the language guess wasn't trustworthy enough.

    If `since` is given (a datetime) along with `source_schema`/
    `source_table`, this joins back to the source table and only returns
    rows whose ORIGINAL article satisfies `since_column >= since` - i.e.
    it only translates content flagged from that cutoff onward, even if
    older rows are also sitting there as 'pending' (e.g. from a backlog
    flagged before a cutoff was introduced). Omit `since` to translate
    everything pending, cutoff or not (used to deliberately work through
    an old backlog on demand)."""
    qualified = _qualified(schema, table)

    if since is not None and source_schema and source_table:
        source_q = _qualified(source_schema, source_table)
        query = sql.SQL(
            """
            SELECT t.source_id, t.sourceurl
            FROM {} t
            JOIN {} s ON s.id = t.source_id
            WHERE t.translation_required = true
            AND (
                t.translation_status = 'pending'
                OR t.translation_status IS NULL
                OR t.translation_status = 'failed'
            )
            AND s.{} >= %s
            ORDER BY t.id
            """
        ).format(qualified, source_q, sql.Identifier(since_column))
        params = [since]
    else:
        query = sql.SQL(
            """
            SELECT source_id, sourceurl
            FROM {}
            WHERE translation_required = true
            AND (
                translation_status = 'pending'
                OR translation_status IS NULL
                OR translation_status = 'failed'
            )
            ORDER BY id
            """
        ).format(qualified)
        params = []

    if limit is not None:
        query = sql.SQL("{} LIMIT %s").format(query)
        params.append(limit)

    with conn.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchall()


def fetch_source_article(conn, source_schema, source_table, source_id):
    """SELECT-only read of one article's title/content from the read-only
    source table, keyed by source_id."""
    source_q = _qualified(source_schema, source_table)
    query = sql.SQL(
        "SELECT article_title, article_content FROM {} WHERE id = %s"
    ).format(source_q)
    with conn.cursor() as cur:
        cur.execute(query, (source_id,))
        return cur.fetchone()


def mark_translation_success(conn, schema, table, source_id, translated_title, translated_content):
    qualified = _qualified(schema, table)
    query = sql.SQL(
        """
        UPDATE {} SET
            translated_title = %s,
            translated_content = %s,
            translation_status = 'translated',
            translated_at = NOW(),
            error_message = NULL
        WHERE source_id = %s
        """
    ).format(qualified)
    with conn.cursor() as cur:
        cur.execute(query, (translated_title, translated_content, source_id))
    conn.commit()


def mark_translation_failed(conn, schema, table, source_id, error_message):
    qualified = _qualified(schema, table)
    query = sql.SQL(
        """
        UPDATE {} SET
            translation_status = 'failed',
            error_message = %s
        WHERE source_id = %s
        """
    ).format(qualified)
    with conn.cursor() as cur:
        cur.execute(query, (error_message[:2000] if error_message else None, source_id))
    conn.commit()