"""One-time import: reads config/keywords.json and inserts matching rows
into the shared monitor_targets table (platform='weibo', target_type=
'keyword'), so src/db_loader.py has something to read.

Not part of the runtime app — run manually, once, after reviewing what it
will do. Defaults to a dry run (prints what would be inserted, writes
nothing); pass --execute to actually insert.

Idempotent: relies on monitor_targets' existing unique constraint on
(platform, target_type, value, group_name) and skips (ON CONFLICT DO
NOTHING) anything already present, so running this more than once is safe.

Does NOT try to preserve keywords.json's own numeric ids — monitor_targets
assigns its own via its id sequence, shared with every other platform's
rows in the same table. If a batch_state.json cursor from before this
migration still exists, its id refers to the *old* JSON-based numbering
and will not correspond to anything in the new DB-assigned ids — delete
or reset it after switching over, or the batch cursor will silently
resume from an unrelated position.

Usage:
    python scripts/import_keywords_to_db.py            # dry run
    python scripts/import_keywords_to_db.py --execute   # actually insert
"""

import argparse
import os
import sys
from pathlib import Path

import psycopg2
import psycopg2.extras
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.config_loader import ConfigError, load_keywords  # noqa: E402

PLATFORM = "weibo"
TARGET_TYPE = "keyword"


def build_extra(entry):
    extra = {}
    if entry["startDate"] is not None:
        extra["startDate"] = entry["startDate"]
    if entry["endDate"] is not None:
        extra["endDate"] = entry["endDate"]
    return extra


def main():
    # Keywords are frequently Chinese text; some Windows terminals default
    # stdout to a non-UTF-8 codepage (e.g. cp1252), which would raise
    # UnicodeEncodeError when printing them. Same fix as main.py's
    # setup_logging().
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually insert into the database. Without this flag, only prints what would happen.",
    )
    args = parser.parse_args()

    load_dotenv(PROJECT_ROOT / ".env")

    config_path = PROJECT_ROOT / "config" / "keywords.json"
    try:
        entries = load_keywords(config_path)
    except ConfigError as e:
        print(f"Failed to load {config_path}: {e}", file=sys.stderr)
        sys.exit(1)

    print(f"Loaded {len(entries)} entries from {config_path}.")
    print(f"Target: monitor_targets WHERE platform={PLATFORM!r} AND target_type={TARGET_TYPE!r}")
    print()

    rows = []
    for sort_order, entry in enumerate(entries):
        extra = build_extra(entry)
        rows.append((PLATFORM, TARGET_TYPE, entry["keyword"], entry["enabled"], sort_order, extra))

    if not args.execute:
        print("DRY RUN — nothing will be written. Pass --execute to actually insert.")
        print()
        for platform, target_type, value, enabled, sort_order, extra in rows[:10]:
            print(f"  value={value!r} enabled={enabled} sort_order={sort_order} extra={extra}")
        if len(rows) > 10:
            print(f"  ... and {len(rows) - 10} more")
        print()
        print(f"Would attempt to insert {len(rows)} row(s) (existing rows for the same "
              f"platform/target_type/value/group_name would be skipped, not duplicated or overwritten).")
        return

    conn = psycopg2.connect(
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        host=os.environ["DB_HOST"],
        port=os.environ["DB_PORT"],
    )
    try:
        with conn.cursor() as cur:
            inserted = 0
            for platform, target_type, value, enabled, sort_order, extra in rows:
                cur.execute(
                    """
                    INSERT INTO monitor_targets
                        (platform, target_type, value, enabled, sort_order, extra)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (platform, target_type, value, group_name) DO NOTHING
                    """,
                    (platform, target_type, value, enabled, sort_order, psycopg2.extras.Json(extra)),
                )
                inserted += cur.rowcount
            conn.commit()
        skipped = len(rows) - inserted
        print(f"Inserted {inserted} row(s); {skipped} already existed and were skipped.")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
