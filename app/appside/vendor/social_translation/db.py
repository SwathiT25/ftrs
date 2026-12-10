import logging

import psycopg2
from psycopg2 import sql

from config import CANDIDATE_TEXT_FIELDS, DB_CONFIG

logger = logging.getLogger("translation_pipeline.db")

TEXT_TYPES = ("text", "character varying")

# Bookkeeping tables that look like content tables (they have title/body
# columns) but only exist for scrapers' own de-duplication. Never translate.
EXCLUDED_TABLES = {"reddit_ensembledata_seen"}


def get_connection():
    return psycopg2.connect(**DB_CONFIG)


def list_tables(conn):
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT table_name FROM information_schema.tables
            WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
            """
        )
        return [row[0] for row in cur.fetchall() if row[0] not in EXCLUDED_TABLES]


def get_columns(conn, table_name):
    """Returns {column_name: data_type} for a table."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT column_name, data_type FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = %s
            """,
            (table_name,),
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


def ensure_column(conn, table_name, column_name):
    """Ensures a single TEXT column exists on table_name. No-op if present."""
    existing = get_columns(conn, table_name)
    if column_name in existing:
        return
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL("ALTER TABLE {} ADD COLUMN {} TEXT").format(
                sql.Identifier(table_name), sql.Identifier(column_name)
            )
        )
    conn.commit()
    logger.info(f"{table_name}: added column {column_name}")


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
    """Creates the translation_logs table and indexes if they do not already exist."""
    # rewamp: the processing role only holds INSERT on an existing table (not CREATE on the schema, not ownership), and the DDL below
    # is authorised against the schema/owner even when everything exists. Nothing to create when the table is already there.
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
        # Ensure table_name column exists if table was created by older schema
        cur.execute(
            """
            ALTER TABLE translation_logs ADD COLUMN IF NOT EXISTS table_name VARCHAR(100);
            """
        )
        # Migrate existing column translation_time_ms to latency_ms if present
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
        try:
            conn.rollback()
        except Exception:
            pass
        logger.error(f"insert_translation_log failed (log entry lost, translations safe): {exc}")

