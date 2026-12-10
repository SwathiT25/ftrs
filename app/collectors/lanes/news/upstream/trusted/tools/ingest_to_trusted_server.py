"""
Copy the local PostgreSQL sync target (news_media.scraped_news) to Shakti's
raw.scraped_articles_trusted table.

Unlike the first version of this tool, this script preserves every useful
source-table column. Before an ingestion, it compares the schemas and adds
any missing destination columns. The migration is additive only: it never
drops, renames, changes, or backfills an existing remote column.

Safe usage:
    python tools/ingest_to_trusted_server.py
        Read-only dry run. Reports the planned columns and rows.

    python tools/ingest_to_trusted_server.py --execute --schema-only
        Applies only the additive remote-column migration.

    python tools/ingest_to_trusted_server.py --execute
        Applies missing columns, then inserts local rows not already present
        on Shakti (deduplicated by URL/sourceurl).

The remote table predates this project and uses four different field names:
    local url          -> remote sourceurl
    local title        -> remote article_title
    local content      -> remote article_content
    local scraped_date -> remote scraped_at
All remaining local fields are added to the remote table with their local
name if they are absent. `id` is deliberately excluded: both tables own
their primary keys and Shakti must continue generating its own values.
"""
import argparse
import os
import re
import sys
import urllib.parse
from typing import Dict, Iterable, List, Tuple

from dotenv import load_dotenv
from sqlalchemy import create_engine, inspect, text

load_dotenv()

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.postgres_integration import (  # noqa: E402
    POSTGRES_SCHEMA as LOCAL_SCHEMA,
    engine as LOCAL_ENGINE,
)

# No hardcoded fallback values here on purpose -- these previously defaulted
# to the real Shakti host/port/user/password, which would have leaked a real
# production credential into git history the moment this file was committed
# (caught during the 2026-08-31 handover review, fixed before it ever shipped).
# Every TRUSTED_DB_* var is required; set them in `.env` (see .env.example),
# never hardcode them here.
def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(
            f"{name} is not set. This script needs TRUSTED_DB_HOST, TRUSTED_DB_PORT, "
            "TRUSTED_DB_USER, TRUSTED_DB_PASSWORD, TRUSTED_DB_NAME, TRUSTED_DB_TABLE, and "
            "TRUSTED_DB_SCHEMA set in .env -- see .env.example."
        )
    return value


TRUSTED_DB_HOST = _require_env("TRUSTED_DB_HOST")
TRUSTED_DB_PORT = _require_env("TRUSTED_DB_PORT")
TRUSTED_DB_USER = _require_env("TRUSTED_DB_USER")
TRUSTED_DB_PASSWORD = _require_env("TRUSTED_DB_PASSWORD")
TRUSTED_DB_NAME = _require_env("TRUSTED_DB_NAME")
TRUSTED_DB_TABLE = _require_env("TRUSTED_DB_TABLE")
TRUSTED_DB_SCHEMA = _require_env("TRUSTED_DB_SCHEMA")

# Source column -> pre-existing Shakti column. All other source columns use
# their own name and are created remotely if needed.
LOCAL_TO_REMOTE_FIELD_MAP = {
    "url": "sourceurl",
    "title": "article_title",
    "content": "article_content",
    "scraped_date": "scraped_at",
}
DEDUP_LOCAL_FIELD = "url"
DEDUP_REMOTE_FIELD = "sourceurl"
SERVER_MANAGED_LOCAL_FIELDS = {"id"}
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _quote_identifier(name: str) -> str:
    """Quote an identifier after rejecting anything that is not an SQL name."""
    if not _IDENTIFIER.fullmatch(name):
        raise ValueError(f"Unsafe SQL identifier: {name!r}")
    return f'"{name}"'


def _remote_table_sql() -> str:
    return f"{_quote_identifier(TRUSTED_DB_SCHEMA)}.{_quote_identifier(TRUSTED_DB_TABLE)}"


def _local_table_sql() -> str:
    return f"{_quote_identifier(LOCAL_SCHEMA)}.{_quote_identifier('scraped_news')}"


def _build_remote_engine():
    encoded_pw = urllib.parse.quote_plus(TRUSTED_DB_PASSWORD)
    url = (
        f"postgresql://{TRUSTED_DB_USER}:{encoded_pw}@{TRUSTED_DB_HOST}:"
        f"{TRUSTED_DB_PORT}/{TRUSTED_DB_NAME}"
    )
    return create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 10, "application_name": "keywordscout_trusted_ingest"},
    )


def get_columns(engine, table: str, schema: str) -> Dict[str, dict]:
    """Return inspector metadata keyed by column name, or fail clearly."""
    columns = {col["name"]: col for col in inspect(engine).get_columns(table, schema=schema)}
    if not columns:
        raise RuntimeError(f"Table {schema}.{table} was not found or has no columns.")
    return columns


def build_field_map(local_columns: Dict[str, dict]) -> Dict[str, str]:
    """Return every transferable local column and its remote destination."""
    fields = {}
    for local_name in local_columns:
        if local_name in SERVER_MANAGED_LOCAL_FIELDS:
            continue
        fields[local_name] = LOCAL_TO_REMOTE_FIELD_MAP.get(local_name, local_name)
    if DEDUP_LOCAL_FIELD not in fields or fields[DEDUP_LOCAL_FIELD] != DEDUP_REMOTE_FIELD:
        raise RuntimeError("The URL/sourceurl deduplication mapping is missing or invalid.")
    return fields


def missing_remote_columns(
    local_columns: Dict[str, dict], remote_columns: Dict[str, dict], field_map: Dict[str, str]
) -> List[Tuple[str, str, str]]:
    """Return (local name, remote name, PostgreSQL type SQL) for additions.

    New columns are intentionally nullable and have no default or constraint.
    That is safe for an established Shakti table containing existing rows,
    while preserving the local value type for rows copied by this tool.
    """
    additions = []
    for local_name, remote_name in field_map.items():
        if remote_name in remote_columns:
            continue
        local_type = local_columns[local_name].get("type")
        if local_type is None:
            raise RuntimeError(f"Could not determine SQL type for local column {local_name!r}.")
        additions.append((local_name, remote_name, str(local_type)))
    return additions


def apply_schema_additions(remote_engine, additions: Iterable[Tuple[str, str, str]]) -> None:
    additions = list(additions)
    if not additions:
        print("[Schema] Shakti already has every transferable local column.")
        return

    print("[Schema] Adding missing nullable columns to Shakti:")
    with remote_engine.begin() as conn:
        for local_name, remote_name, type_sql in additions:
            # type_sql comes from SQLAlchemy's PostgreSQL inspector, not user
            # input. Identifiers are separately validated above.
            ddl = (
                f"ALTER TABLE {_remote_table_sql()} "
                f"ADD COLUMN IF NOT EXISTS {_quote_identifier(remote_name)} {type_sql}"
            )
            conn.execute(text(ddl))
            print(f"  + {remote_name} {type_sql} (from local {local_name})")


def remote_has_unique_constraint(remote_engine, column: str) -> bool:
    query = text(
        """
        SELECT 1
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
          ON tc.constraint_name = kcu.constraint_name
         AND tc.table_schema = kcu.table_schema
        WHERE tc.table_schema = :schema
          AND tc.table_name = :table
          AND kcu.column_name = :column
          AND tc.constraint_type IN ('UNIQUE', 'PRIMARY KEY')
        LIMIT 1
        """
    )
    with remote_engine.connect() as conn:
        return conn.execute(
            query,
            {"schema": TRUSTED_DB_SCHEMA, "table": TRUSTED_DB_TABLE, "column": column},
        ).first() is not None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Permit remote writes. Without this flag, schema changes and inserts are only reported.",
    )
    parser.add_argument(
        "--schema-only",
        action="store_true",
        help="With --execute, add missing remote columns but do not transfer rows.",
    )
    parser.add_argument("--batch-size", type=int, default=500, help="Rows per INSERT batch (default: 500).")
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error("--batch-size must be at least 1")
    if args.schema_only and not args.execute:
        parser.error("--schema-only changes Shakti, so it requires --execute")

    remote_engine = _build_remote_engine()
    print(
        f"[Connect] Shakti: {TRUSTED_DB_USER}@{TRUSTED_DB_HOST}:{TRUSTED_DB_PORT}/"
        f"{TRUSTED_DB_NAME} -> {TRUSTED_DB_SCHEMA}.{TRUSTED_DB_TABLE}"
    )

    local_columns = get_columns(LOCAL_ENGINE, "scraped_news", LOCAL_SCHEMA)
    remote_columns = get_columns(remote_engine, TRUSTED_DB_TABLE, TRUSTED_DB_SCHEMA)
    field_map = build_field_map(local_columns)
    additions = missing_remote_columns(local_columns, remote_columns, field_map)

    print(f"[Schema] Local transferable fields ({len(field_map)}): {sorted(field_map)}")
    print(f"[Schema] Existing Shakti fields ({len(remote_columns)}): {sorted(remote_columns)}")
    if additions:
        print("[Schema] Missing Shakti fields:")
        for local_name, remote_name, type_sql in additions:
            print(f"  + {remote_name} {type_sql} (from local {local_name})")
    else:
        print("[Schema] No remote columns need to be added.")

    if not args.execute:
        print("[Dry run] Schema changes are only reported; nothing will be written.")
    else:
        apply_schema_additions(remote_engine, additions)
        remote_columns = get_columns(remote_engine, TRUSTED_DB_TABLE, TRUSTED_DB_SCHEMA)

    if DEDUP_REMOTE_FIELD not in remote_columns:
        raise RuntimeError(
            f"Shakti has no {DEDUP_REMOTE_FIELD!r} column after schema synchronization; "
            "aborting before any data transfer."
        )
    if args.schema_only:
        print("[Schema] Complete. --schema-only requested, so no rows were transferred.")
        return

    local_fields = list(field_map)
    local_select = ", ".join(_quote_identifier(name) for name in local_fields)
    with LOCAL_ENGINE.connect() as conn:
        local_rows = conn.execute(
            text(
                f"SELECT {local_select} FROM {_local_table_sql()} "
                f"WHERE {_quote_identifier(DEDUP_LOCAL_FIELD)} IS NOT NULL"
            )
        ).mappings().all()
    print(f"[Local] Found {len(local_rows)} row(s) with a non-null URL.")

    with remote_engine.connect() as conn:
        remote_before = conn.execute(text(f"SELECT COUNT(*) FROM {_remote_table_sql()}")).scalar()
        existing_urls = {
            row[0]
            for row in conn.execute(text(f"SELECT {_quote_identifier(DEDUP_REMOTE_FIELD)} FROM {_remote_table_sql()}"))
            if row[0] is not None
        }
    to_insert = [row for row in local_rows if row[DEDUP_LOCAL_FIELD] not in existing_urls]
    duplicate_count = len(local_rows) - len(to_insert)
    use_on_conflict = remote_has_unique_constraint(remote_engine, DEDUP_REMOTE_FIELD)
    print(f"[Remote] Current rows: {remote_before}; known URLs: {len(existing_urls)}.")
    print(f"[Dedup] {duplicate_count} existing row(s) skipped; {len(to_insert)} new row(s) planned.")

    if not args.execute:
        print("[Dry run] No data was transferred. Re-run with --execute to migrate columns and insert rows.")
        return

    remote_fields = [field_map[local_name] for local_name in local_fields]
    insert_columns = ", ".join(_quote_identifier(name) for name in remote_fields)
    placeholders = ", ".join(f":{name}" for name in local_fields)
    conflict_clause = f" ON CONFLICT ({_quote_identifier(DEDUP_REMOTE_FIELD)}) DO NOTHING" if use_on_conflict else ""
    statement = text(
        f"INSERT INTO {_remote_table_sql()} ({insert_columns}) VALUES ({placeholders}){conflict_clause}"
    )

    inserted = 0
    total_batches = (len(to_insert) + args.batch_size - 1) // args.batch_size
    print(f"[Insert] Starting {len(to_insert)} row(s) in {total_batches} batch(es) of {args.batch_size}.")
    with remote_engine.begin() as conn:
        for batch_number, start in enumerate(range(0, len(to_insert), args.batch_size), start=1):
            batch = to_insert[start:start + args.batch_size]
            params = [{name: row[name] for name in local_fields} for row in batch]
            result = conn.execute(statement, params)
            inserted += result.rowcount if result.rowcount >= 0 else len(batch)
            print(f"  [Insert] batch {batch_number}/{total_batches}: {inserted} inserted so far")

    with remote_engine.connect() as conn:
        remote_after = conn.execute(text(f"SELECT COUNT(*) FROM {_remote_table_sql()}")).scalar()
    print("\n=== Summary ===")
    print(f"Remote rows before: {remote_before}")
    print(f"Local rows:         {len(local_rows)}")
    print(f"Duplicates skipped: {duplicate_count}")
    print(f"Inserted:           {inserted}")
    print(f"Remote rows after:  {remote_after}")


if __name__ == "__main__":
    main()
