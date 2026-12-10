"""
view.py — quick inspector for the youtube_video_metadata table
=================================================================
Reads the same DB credentials YOUTUBE1's own pipelines use (YOUTUBE1/.env,
falling back to the same hardcoded defaults) and prints: column schema,
row count, and a handful of the most recently updated sample rows.

Usage:
    python view.py                  # schema + row count + 5 most recent rows
    python view.py --rows 20        # 20 rows instead of 5
    python view.py --schema-only    # columns only, no row data (fastest)
    python view.py --env-file /path/to/.env

Run this from anywhere — it locates YOUTUBE1/.env relative to its own
folder, so keep it next to (or inside) the YOUTUBE1/ project, or pass
--env-file to point at a specific .env explicitly.
"""

import argparse
import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

TABLE = "youtube_video_metadata"


def build_engine(env_file: Path | None):
    # Same resolution order the vendored pipeline scripts use: load a
    # .env if present, then fall back to hardcoded defaults so this still
    # works even without one.
    if env_file and env_file.exists():
        load_dotenv(env_file)
    else:
        here = Path(__file__).resolve().parent
        for candidate in (here / "YOUTUBE1" / ".env", here / ".env", here.parent / "YOUTUBE1" / ".env"):
            if candidate.exists():
                load_dotenv(candidate)
                break

    db_host = os.getenv("YOUTUBE_DB_HOST") or "10.10.116.170"
    db_port = os.getenv("YOUTUBE_DB_PORT") or "35432"
    db_name = os.getenv("YOUTUBE_DB_NAME") or "fortress_ntxx_db"
    db_user = os.getenv("YOUTUBE_DB_USER") or "rakshitha"
    db_password = os.environ["YOUTUBE_DB_PASSWORD"]  # required -- no hardcoded default

    url = f"postgresql+psycopg2://{db_user}:{db_password}@{db_host}:{db_port}/{db_name}"
    return create_engine(url, pool_pre_ping=True)


def print_schema(conn) -> bool:
    result = conn.execute(
        text(
            """
            SELECT column_name, data_type, is_nullable
            FROM information_schema.columns
            WHERE table_name = :table
            ORDER BY ordinal_position
            """
        ),
        {"table": TABLE},
    )
    rows = result.fetchall()
    if not rows:
        print(f"  (table '{TABLE}' does not exist)")
        return False

    print(f"  columns ({len(rows)}):")
    for col_name, data_type, is_nullable in rows:
        nullable = "NULL" if is_nullable == "YES" else "NOT NULL"
        print(f"    {col_name:<32} {data_type:<20} {nullable}")
    return True


def print_row_count(conn) -> None:
    count = conn.execute(text(f"SELECT COUNT(*) FROM {TABLE}")).scalar()
    print(f"  row count: {count}")

    pending = conn.execute(
        text(f"SELECT COUNT(*) FROM {TABLE} WHERE transcript_fetch_status IS NULL")
    ).scalar()
    print(f"  pending enrichment (transcript_fetch_status IS NULL): {pending}")


def print_sample_rows(conn, limit: int) -> None:
    result = conn.execute(
        text(f"SELECT * FROM {TABLE} ORDER BY updated_at DESC NULLS LAST LIMIT :limit"),
        {"limit": limit},
    )
    rows = result.fetchall()
    cols = result.keys()

    if not rows:
        print("  (no rows yet)")
        return

    print(f"  sample rows (most recently updated {len(rows)}):")
    for row in rows:
        print("  " + "-" * 70)
        for col, val in zip(cols, row):
            val_str = str(val)
            if len(val_str) > 120:
                val_str = val_str[:120] + "…"
            print(f"    {col:<28} = {val_str}")


def main():
    parser = argparse.ArgumentParser(description=f"Inspect the {TABLE} table.")
    parser.add_argument("--rows", type=int, default=5, help="Number of sample rows to show (default: 5)")
    parser.add_argument("--schema-only", action="store_true", help="Print columns only, skip row data")
    parser.add_argument("--env-file", type=Path, default=None, help="Path to a specific .env file to load")
    args = parser.parse_args()

    engine = build_engine(args.env_file)

    with engine.connect() as conn:
        print(f"\n=== {TABLE} ===")
        exists = print_schema(conn)
        if not exists:
            return
        if not args.schema_only:
            print_row_count(conn)
            print_sample_rows(conn, args.rows)


if __name__ == "__main__":
    main()