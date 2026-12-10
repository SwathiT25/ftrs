#!/usr/bin/env python3
"""Schema v3 -> v4 for a live tmc schema (additive; targeted, so the running pipeline's view/trigger are never dropped).

  .venv/bin/python scripts/migrate_v4.py --dry-run     # everything in ONE transaction that is rolled back; prints what it would do
  .venv/bin/python scripts/migrate_v4.py               # apply

  1. tmc.taxonomy_node       created (constraints + parent-tier trigger) and loaded from assets/taxonomy_v41.json; read back and verified
                             (10/38/105/297 nodes, hierarchy sound).
  2. event_label.first_labelled_at  column added (nullable), then BACKFILLED in batches: the earliest classified_at among the event's
                             in-scope linked articles (the same rule tmc/events/aggregate.py applies to new rows). Batches use
                             FOR UPDATE SKIP LOCKED, so a concurrent map run is never blocked or deadlocked; skipped rows are picked up by
                             the next pass. Rows that cannot be derived (none expected) fall back to computed_at and are counted.
  3. a short locked step      LOCK TABLE (SHARE ROW EXCLUSIVE) -> backfill stragglers -> DEFAULT now() -> NOT NULL, then schema_version = 4.
Idempotent: re-running changes nothing that is already migrated. Nothing outside tmc is touched.
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.settings import EXPECTED_TIER_COUNTS, MODEL_VERSION, TAXONOMY_VERSION, get_logger, resolve_dsn, schema_name  # noqa: E402
from tmc import assets, db, taxonomy_node  # noqa: E402

log = get_logger("migrate_v4")

TAXONOMY_DDL_MARK = "-- ---------------------------------------------------------------- taxonomy nodes"
BACKFILL_SQL = """
WITH batch AS (
    SELECT globaleventid, model_version, gate_version FROM {s}.event_label
     WHERE first_labelled_at IS NULL ORDER BY globaleventid LIMIT %(n)s FOR UPDATE SKIP LOCKED
), fl AS (
    SELECT m.globaleventid, v.model_version, min(v.classified_at) AS t
      FROM {s}.article_event_map m
      JOIN {s}.v_article_scoped v ON v.source_table = m.source_table AND v.article_id = m.article_id
     WHERE v.in_scope AND m.globaleventid IN (SELECT globaleventid FROM batch)
     GROUP BY m.globaleventid, v.model_version
)
UPDATE {s}.event_label el SET first_labelled_at = fl.t
  FROM batch b JOIN fl ON fl.globaleventid = b.globaleventid AND fl.model_version = b.model_version
 WHERE el.globaleventid = b.globaleventid AND el.model_version = b.model_version AND el.gate_version = b.gate_version
"""


def taxonomy_ddl(schema):
    """the taxonomy_node section of schema.sql, rendered (single source of truth for the DDL)"""
    sql = (Path(__file__).resolve().parent.parent / "tmc" / "sql" / "schema.sql").read_text()
    i = sql.index(TAXONOMY_DDL_MARK)
    j = sql.index("-- ---------------------------------------------------------------- validation / retraining labels")
    return sql[i:j].replace("{schema}", schema)


def step_taxonomy(conn, s):
    with conn.cursor() as cur:
        cur.execute(taxonomy_ddl(s))
    nodes, _ = assets.load_taxonomy()
    rows = taxonomy_node.rows_from_nodes(nodes, TAXONOMY_VERSION)
    n = taxonomy_node.load(conn, s, rows)
    v = taxonomy_node.verify(conn, s, EXPECTED_TIER_COUNTS)
    if v["problems"]:
        raise RuntimeError(f"taxonomy_node verification failed: {v['problems'][:5]}")
    log.info("taxonomy_node: %d rows loaded and verified %s", n, v["counts"])
    return dict(loaded=n, **v)


def step_column(conn, s):
    with conn.cursor() as cur:
        cur.execute("SET lock_timeout = '20s'")
        cur.execute(f"ALTER TABLE {s}.event_label ADD COLUMN IF NOT EXISTS first_labelled_at TIMESTAMPTZ")


def step_backfill(dsn, s, batch, dry):
    """batched backfill, one short transaction per batch; dry-run does one batch and rolls it back"""
    total, passes, t0 = 0, 0, time.time()
    while True:
        with db.connect(dsn) as c:
            with c.cursor() as cur:
                cur.execute(BACKFILL_SQL.format(s=s), dict(n=batch))
                n = cur.rowcount
            if dry:
                c.rollback()
                return dict(batch_rows=n, dry_run=True)
            c.commit()
        total += n
        passes += 1
        if passes % 10 == 0 or n == 0:
            log.info("backfilled %d rows so far (%.0fs)", total, time.time() - t0)
        if n == 0:                                                   # nothing derivable and unlocked is left
            return dict(backfilled=total, passes=passes, seconds=round(time.time() - t0))


def step_finalise(dsn, s):
    """under a table lock: straggler backfill, fallback, default, NOT NULL, schema version"""
    for attempt in range(1, 6):
        try:
            with db.connect(dsn) as c:
                with c.cursor() as cur:
                    cur.execute("SET lock_timeout = '30s'")
                    cur.execute(f"LOCK TABLE {s}.event_label IN SHARE ROW EXCLUSIVE MODE")
                    while True:
                        cur.execute(BACKFILL_SQL.format(s=s), dict(n=200000))
                        if cur.rowcount == 0:
                            break
                    cur.execute(f"UPDATE {s}.event_label SET first_labelled_at = computed_at WHERE first_labelled_at IS NULL")
                    fallback = cur.rowcount
                    cur.execute(f"ALTER TABLE {s}.event_label ALTER COLUMN first_labelled_at SET DEFAULT now()")
                    cur.execute(f"ALTER TABLE {s}.event_label ALTER COLUMN first_labelled_at SET NOT NULL")
                    cur.execute(f"INSERT INTO {s}.schema_meta (key, value) VALUES ('schema_version', '4') "
                                f"ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()")
                c.commit()
            return dict(fallback_to_computed_at=fallback, attempts=attempt)
        except Exception as exc:                                     # lock timeout / concurrent writer: retry
            log.warning("finalise attempt %d failed (%s); retrying", attempt, str(exc)[:120])
            time.sleep(10 * attempt)
    raise RuntimeError("could not finalise event_label (table lock never acquired)")


def report(dsn, s):
    r = db.fetch_one(dsn, f"""SELECT count(*) AS rows, count(*) FILTER (WHERE first_labelled_at IS NULL) AS null_first,
                              min(first_labelled_at) AS first_min, max(first_labelled_at) AS first_max FROM {s}.event_label""")
    meta = db.fetch_one(dsn, f"SELECT value FROM {s}.schema_meta WHERE key = 'schema_version'")
    return dict(event_label=r, schema_version=meta["value"] if meta else None)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--batch", type=int, default=50000)
    a = ap.parse_args()
    dsn, s = resolve_dsn(), schema_name()
    out = {}
    with db.connect(dsn) as conn:                                    # taxonomy_node + column in one transaction
        out["taxonomy_node"] = step_taxonomy(conn, s)
        step_column(conn, s)
        if a.dry_run:
            conn.rollback()
        else:
            conn.commit()
    if a.dry_run:
        with db.connect(dsn) as conn:                                # re-run the DDL in a rolled-back transaction to try the backfill on a batch
            step_column(conn, s)
            out["backfill_batch"] = None
            with conn.cursor() as cur:
                cur.execute(BACKFILL_SQL.format(s=s), dict(n=min(a.batch, 50000)))
                out["backfill_batch"] = dict(rows=cur.rowcount)
            conn.rollback()
        print(out)
        return 0
    out["backfill"] = step_backfill(dsn, s, a.batch, False)
    out["finalise"] = step_finalise(dsn, s)
    out["after"] = report(dsn, s)
    print(out)
    return 0



if __name__ == "__main__":
    sys.exit(main())
