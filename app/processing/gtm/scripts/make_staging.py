#!/usr/bin/env python3
"""Build the staging schema `tmc_stage` (PARTIAL data, production-like shape). Production (`tmc`, `raw`) is only READ.

  .venv/bin/python scripts/make_staging.py --recreate [--runs 1474 1484 1499] [--sample-percent 5]
  .venv/bin/python scripts/make_staging.py --drop

What it creates (all server-side INSERT ... SELECT, nothing is transferred to the client):
  * the pre-v5 DDL, then article_label rebuilt with LIKE tmc.article_label so its PHYSICAL COLUMN ORDER equals production's (the
    migration's in-place view replacement depends on it); v5 is NOT applied: scripts/migrate_v5.py is rehearsed on this shape;
  * run_log, gate_config, taxonomy_node, pipeline_watermark;
  * article_label rows of the given classify runs, ALL trusted labels of the 10% id slice used in the measurements, and a
    deterministic percentage sample of everything else, plus their article_event_map / article_gkg_map / event_label;
  * throwaway COPIES of the source rows (src_trusted, src_plain) so UPDATE / DELETE / VACUUM tests never touch raw.*.
The counts are printed and written to reports/staging_build_<schema>.json: staging is a SUBSET and proves functional behaviour only.
"""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config.settings import REPORTS_DIR, get_logger, resolve_dsn, schema_name  # noqa: E402
from tmc import db, schema  # noqa: E402

log = get_logger("make_staging")
PROD = "tmc"


def guard(stage):
    if not stage.startswith("tmc_stage") or stage == PROD:
        raise SystemExit(f"refusing: staging schema must start with 'tmc_stage' (got {stage!r}); production is never written")


def cols(cur, s, t):
    cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position", (s, t))
    return [r["column_name"] for r in cur.fetchall()]


def copy(cur, t, where="", params=None, order=""):
    common = [c for c in cols(cur, PROD, t) if c in set(cols(cur, STAGE, t))]
    cl = ", ".join(common)
    cur.execute(f"INSERT INTO {STAGE}.{t} ({cl}) SELECT {', '.join('p.' + c for c in common)} FROM {PROD}.{t} p {where} {order}", params or {})
    return cur.rowcount


def build(dsn, stage, runs, pct, slice_mod):
    global STAGE
    STAGE = stage
    rep = dict(schema=stage, evidence_class="S (staging, PARTIAL data)", runs=runs, sample_percent=pct, trusted_slice_mod=slice_mod, counts={})
    t0 = time.time()
    with db.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(f"DROP SCHEMA IF EXISTS {stage} CASCADE")
            schema.apply(conn, stage, with_v5=False)
            # production-like physical column order of article_label (LIKE copies order, defaults, PK and indexes)
            cur.execute(f"DROP VIEW IF EXISTS {stage}.v_article_scoped")
            cur.execute(f"DROP TABLE {stage}.article_label")
            cur.execute(f"CREATE TABLE {stage}.article_label (LIKE {PROD}.article_label INCLUDING ALL)")
            # production has been migrated to v5: drop its three v5 columns so staging starts from the PRE-v5 shape (the migration is rehearsed on it)
            cur.execute(f"ALTER TABLE {stage}.article_label DROP COLUMN IF EXISTS classification_input_hash, DROP COLUMN IF EXISTS inference_config_id, DROP COLUMN IF EXISTS embedding_provenance")
            cur.execute(f"ALTER TABLE {stage}.article_label ADD CONSTRAINT article_label_run_id_fkey FOREIGN KEY (run_id) REFERENCES {stage}.run_log (run_id)")
            cur.execute(f"ALTER TABLE {stage}.article_label ADD CONSTRAINT article_label_gate_fkey FOREIGN KEY (gate_version_at_run) REFERENCES {stage}.gate_config (gate_version)")
            cur.execute(f"""CREATE TRIGGER article_label_immutable BEFORE UPDATE OR DELETE ON {stage}.article_label
                            FOR EACH ROW EXECUTE FUNCTION {stage}.forbid_prediction_mutation()""")
            view_sql = schema.render(stage).split(f"CREATE VIEW {stage}.v_article_scoped")[1].split(";")[0]
            cur.execute(f"CREATE VIEW {stage}.v_article_scoped{view_sql}")
            conn.commit()
            # reference data
            rep["counts"]["run_log"] = copy(cur, "run_log", order="ORDER BY run_id")
            cur.execute(f"SELECT setval(pg_get_serial_sequence('{stage}.run_log', 'run_id'), (SELECT max(run_id) FROM {stage}.run_log))")
            cur.execute(f"ALTER TABLE {stage}.article_label DISABLE TRIGGER USER")      # the copy is an INSERT; triggers only guard UPDATE/DELETE
            cur.execute(f"ALTER TABLE {stage}.article_label ENABLE TRIGGER USER")
            cur.execute(f"DELETE FROM {stage}.gate_config")
            rep["counts"]["gate_config"] = copy(cur, "gate_config")
            rep["counts"]["taxonomy_node"] = copy(cur, "taxonomy_node", order="ORDER BY CASE tier WHEN 'domain' THEN 0 WHEN 'topic' THEN 1 WHEN 'category' THEN 2 ELSE 3 END")
            rep["counts"]["pipeline_watermark"] = copy(cur, "pipeline_watermark")
            conn.commit()
            # the label subset: the given runs + the trusted 10% id slice + a deterministic sample
            rep["counts"]["article_label"] = copy(cur, "article_label", """WHERE p.run_id = ANY(%(runs)s)
                   OR (p.source_table = 'scraped_articles_trusted' AND p.article_id %% %(m)s = 0)
                   OR (abs(hashtext(p.source_table || ':' || p.article_id)) %% 100) < %(pct)s""", dict(runs=runs, m=slice_mod, pct=pct))
            conn.commit()
            cur.execute(f"CREATE TEMP TABLE stage_keys AS SELECT DISTINCT source_table, article_id FROM {stage}.article_label")
            cur.execute("CREATE INDEX ON stage_keys (source_table, article_id)")
            rep["counts"]["article_event_map"] = copy(cur, "article_event_map", f"JOIN stage_keys k ON k.source_table = p.source_table AND k.article_id = p.article_id")
            rep["counts"]["article_gkg_map"] = copy(cur, "article_gkg_map", f"JOIN stage_keys k ON k.source_table = p.source_table AND k.article_id = p.article_id")
            rep["counts"]["event_label"] = copy(cur, "event_label", f"WHERE p.globaleventid IN (SELECT globaleventid FROM {stage}.article_event_map)")
            conn.commit()
            # throwaway copies of the SOURCE rows, restricted to the staged labels
            cur.execute(f"""CREATE TABLE {stage}.src_trusted AS SELECT id, sourceurl, article_title, article_content, scraped_at, updated_at, created_at
                              FROM raw.scraped_articles_trusted WHERE id IN (SELECT article_id FROM stage_keys WHERE source_table = 'scraped_articles_trusted')""")
            cur.execute(f"ALTER TABLE {stage}.src_trusted ADD PRIMARY KEY (id)")
            rep["counts"]["src_trusted"] = cur.rowcount
            cur.execute(f"""CREATE TABLE {stage}.src_plain AS SELECT id, sourceurl, article_title, article_content, scraped_at
                              FROM raw.scraped_articles WHERE id IN (SELECT article_id FROM stage_keys WHERE source_table = 'scraped_articles')""")
            cur.execute(f"ALTER TABLE {stage}.src_plain ADD PRIMARY KEY (id)")
            conn.commit()
            for t in ("article_label", "article_event_map", "event_label", "src_trusted", "src_plain"):
                cur.execute(f"ANALYZE {stage}.{t}")
            for t in ("article_label", "article_event_map", "article_gkg_map", "event_label", "src_trusted", "src_plain", "run_log"):
                cur.execute(f"SELECT count(*) AS n FROM {stage}.{t}")
                rep["counts"][t] = cur.fetchone()["n"]
            cur.execute(f"SELECT count(*) AS n FROM {stage}.article_label WHERE source_table = 'scraped_articles_trusted'")
            rep["counts"]["trusted_labels_staged"] = cur.fetchone()["n"]
            conn.commit()
    rep["source_tables_env"] = json.dumps({"scraped_articles_trusted": {"table": f"{stage}.src_trusted"},
                                           "scraped_articles": {"table": f"{stage}.src_plain", "mutable": False}})
    rep["seconds"] = round(time.time() - t0, 1)
    (REPORTS_DIR / f"staging_build_{stage}.json").write_text(json.dumps(rep, indent=2, default=str))
    return rep


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--schema", default=None, help="default: TMC_SCHEMA")
    ap.add_argument("--runs", type=int, nargs="*", default=[1474, 1484, 1499])
    ap.add_argument("--sample-percent", type=int, default=5)
    ap.add_argument("--trusted-slice-mod", type=int, default=10)
    ap.add_argument("--recreate", action="store_true")
    ap.add_argument("--drop", action="store_true")
    a = ap.parse_args()
    stage = a.schema or schema_name()
    guard(stage)
    dsn = resolve_dsn()
    if a.drop:
        with db.connect(dsn) as conn:
            conn.execute(f"DROP SCHEMA IF EXISTS {stage} CASCADE")
            conn.commit()
        print(f"dropped {stage}")
        return 0
    if not a.recreate:
        raise SystemExit("pass --recreate to (re)build the staging schema")
    rep = build(dsn, stage, a.runs, a.sample_percent, a.trusted_slice_mod)
    print(json.dumps(rep, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
