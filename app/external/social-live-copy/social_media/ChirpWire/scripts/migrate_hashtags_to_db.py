"""One-time migration: load config/hashtags.json's entries into the shared
monitor_targets DB table (platform='chirpwire', target_type='hashtag').

Idempotent - safe to re-run. Each hashtag's original JSON `id` becomes both
`sort_order` and `extra->>'src_id'` in the DB row (see chirpwire_collector/
hashtag_db.py for why: the table's own `id` is a single sequence shared
across every platform, so it can't serve as our stable per-hashtag label).

Usage:
    python scripts/migrate_hashtags_to_db.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# Windows consoles default to a legacy codepage (cp1252) that can't encode
# Arabic/Bengali/etc. hashtag text; reconfigure so printing progress never
# crashes the migration partway through regardless of terminal encoding.
sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from chirpwire_collector.config import CONFIG_DIR
from chirpwire_collector.hashtag_db import PLATFORM, TARGET_TYPE, get_connection


def main() -> int:
    hashtags_path = CONFIG_DIR / "hashtags.json"
    with open(hashtags_path, encoding="utf-8") as f:
        raw = json.load(f)

    entries = raw["hashtags"]
    print(f"Read {len(entries)} entries from {hashtags_path}")

    inserted = 0
    skipped_existing = 0
    skipped_bad = 0

    with get_connection() as conn:
        with conn.cursor() as cur:
            for entry in entries:
                src_id = entry.get("id")
                keyword = entry.get("keyword")
                enabled = entry.get("enabled", True)

                if src_id is None or not keyword:
                    print(f"  SKIP (malformed entry): {entry!r}")
                    skipped_bad += 1
                    continue

                cur.execute(
                    """
                    SELECT 1 FROM monitor_targets
                    WHERE platform = %s AND target_type = %s
                      AND (extra->>'src_id')::int = %s
                    """,
                    (PLATFORM, TARGET_TYPE, src_id),
                )
                if cur.fetchone() is not None:
                    print(f"  SKIP (already migrated): id={src_id} {keyword!r}")
                    skipped_existing += 1
                    continue

                cur.execute(
                    """
                    INSERT INTO monitor_targets
                        (platform, target_type, value, enabled, sort_order, extra)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        PLATFORM,
                        TARGET_TYPE,
                        keyword,
                        enabled,
                        src_id,
                        json.dumps({"src_id": src_id}),
                    ),
                )
                print(f"  INSERTED: id={src_id} {keyword!r} enabled={enabled}")
                inserted += 1

        conn.commit()

    print()
    print(f"Done. inserted={inserted} skipped_existing={skipped_existing} skipped_bad={skipped_bad}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
