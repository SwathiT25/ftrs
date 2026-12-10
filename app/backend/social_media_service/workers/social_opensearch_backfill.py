"""One-time (and re-runnable) backfill: reindex every platform table's
already-embedded rows from Postgres into Social's OpenSearch index.

This is a REINDEX, not a re-embed: every row already carries its
`embedding vector(1024)` column, populated by
`workers/social_embed_ingest.py` (formerly `app/ingestion/embed_ingest.py`).
No LLM or embedding-endpoint calls happen here.

Usage:
    python -m social_media_service.workers.social_opensearch_backfill
    python -m social_media_service.workers.social_opensearch_backfill --only-tables facebook_posts,reddit_posts
    python -m social_media_service.workers.social_opensearch_backfill --batch-size 1000

Resumable per table: safe to re-run (`bulk_index_rows` indexes by the
deterministic `table:pk` document id, so a repeat run overwrites rather than
duplicates). Use `--only-tables` to retry a single table after a failure
instead of re-running the full backfill.
"""
import argparse
import logging
import sys

from social_media_service.modules.social.domain.platforms import PLATFORMS
from social_media_service.modules.social.infrastructure.db import dict_cursor, get_connection
from social_media_service.modules.social.infrastructure.opensearch import get_client

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("social_opensearch_backfill")


def _parse_vector(raw) -> list[float] | None:
    """psycopg2 + pgvector returns the embedding column as a string like
    "[0.1,0.2,...]" — same parsing `build_faiss_index.py` used.
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        return [float(x) for x in raw.strip("[]").split(",") if x.strip()]
    return [float(x) for x in raw]


def _fetch_rows(conn, table, spec, batch_size):
    """Plain LIMIT/OFFSET pagination, ordered by pk.

    Deliberately not a server-side (named) cursor: `infrastructure.db`'s pooled
    connections run with `autocommit=True`, and psycopg2 named cursors need a
    real transaction to hold their portal open. OFFSET grows linearly with
    table size, which is fine for an occasional backfill of up to ~100K rows
    per platform; switch to keyset pagination on pk if that ever changes.
    """
    text_expr = spec.text_expr()
    timestamp_select = f"{spec.timestamp_col}::text" if spec.timestamp_col else "NULL"
    offset = 0
    while True:
        sql = f"""
            SELECT {spec.pk_col}::text AS pk,
                   {text_expr} AS text,
                   {spec.embedding_col} AS embedding,
                   {timestamp_select} AS ts
            FROM {table}
            WHERE {spec.embedding_col} IS NOT NULL
            ORDER BY {spec.pk_col}
            LIMIT %s OFFSET %s
        """
        with dict_cursor(conn) as cur:
            cur.execute(sql, (batch_size, offset))
            rows = cur.fetchall()
        if not rows:
            return
        for row in rows:
            yield row
        offset += batch_size


def backfill_table(table: str, batch_size: int = 500) -> int:
    spec = PLATFORMS[table]
    client = get_client()
    conn = get_connection()
    total = 0
    batch: list[dict] = []
    try:
        for row in _fetch_rows(conn, table, spec, batch_size):
            embedding = _parse_vector(row["embedding"])
            if embedding is None or not row.get("text") or not str(row["text"]).strip():
                continue
            batch.append({
                "table": table,
                "pk": row["pk"],
                "text": row["text"],
                "embedding": embedding,
                "timestamp": row["ts"],
                "timestamp_is_estimated": spec.timestamp_is_estimated or spec.timestamp_missing,
            })
            if len(batch) >= batch_size:
                total += client.bulk_index_rows(batch)
                logger.info("%s: indexed %d rows so far", table, total)
                batch = []
        if batch:
            total += client.bulk_index_rows(batch)
    finally:
        conn.close()
    logger.info("%s: done, %d rows indexed", table, total)
    return total


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--only-tables", default="",
        help="Comma-separated subset of platform tables to backfill (default: all).",
    )
    parser.add_argument("--batch-size", type=int, default=500)
    args = parser.parse_args()

    tables = [t.strip() for t in args.only_tables.split(",") if t.strip()] or list(PLATFORMS.keys())
    unknown = [t for t in tables if t not in PLATFORMS]
    if unknown:
        logger.error("unknown platform table(s): %s (known: %s)", unknown, sorted(PLATFORMS))
        return 1

    client = get_client()
    client.ensure_index()

    grand_total = 0
    for table in tables:
        try:
            grand_total += backfill_table(table, batch_size=args.batch_size)
        except Exception:
            logger.exception("backfill failed for %s - continuing with remaining tables", table)

    counts = client.platform_counts()
    logger.info("backfill complete: %d rows indexed this run, live index counts: %s",
                grand_total, counts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
