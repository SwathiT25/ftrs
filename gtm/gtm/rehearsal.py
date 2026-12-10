"""Rehearsal: run THIS folder's cycle against a staging copy of the production state and compare its output with production's.

  create   a staging schema (v5 applied) seeded with production's small configuration tables and its cycle watermark (`cloned` = exactly where
           the live pipeline is; or `--since-minutes N` = N minutes ago, for a fast run)
  run      scripts/run_cycle.py --once against the staging schema (own advisory locks and lock file, so the live pipeline is not disturbed);
           reads production's raw GDELT tables and the OpenSearch index READ-ONLY, writes only the staging schemas
  compare  the staging labels vs production's labels for the same articles (same code + same model must give the same categories)
  drop     remove the staging schemas

Production (`tmc`, `raw`) is never written: every statement that writes names the staging schema, and the schema name must start with tmc_stage_.
"""

import json
import os
import subprocess
import time
from pathlib import Path
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.rows import dict_row

from config.settings import MODEL_VERSION, ROOT, resolve_dsn
from tmc import schema as tmc_schema
from tmc.schema_v5 import seed_legacy_config

PROD = "tmc"
CONFIG_TABLES = ("taxonomy_node", "gate_config", "inference_config", "inference_config_state", "eligibility_policy")
PY = str(ROOT / ".venv" / "bin" / "python")


def _guard(name):
    if not name.startswith("tmc_stage_") or name in (PROD, "raw"):
        raise ValueError(f"refusing: {name!r} is not a staging schema (must start with tmc_stage_)")
    return name


def names(tag):
    return _guard(f"tmc_stage_{tag}"), _guard(f"tmc_stage_raw{tag}")


def _cols(cur, schema, table):
    cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position", (schema, table))
    return [r["column_name"] for r in cur.fetchall()]


def create(dsn, tag, since_minutes=None):
    stage, raw = names(tag)
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(f"DROP SCHEMA IF EXISTS {stage} CASCADE")
            cur.execute(f"DROP SCHEMA IF EXISTS {raw} CASCADE")
        conn.commit()
        tmc_schema.apply(conn, stage)
        with conn.cursor() as cur:
            copied = {}
            for t in CONFIG_TABLES:
                common = [c for c in _cols(cur, stage, t) if c in set(_cols(cur, PROD, t))]
                cl = ", ".join(common)
                cur.execute(f"DELETE FROM {stage}.{t}")
                cur.execute(f"INSERT INTO {stage}.{t} ({cl}) SELECT {cl} FROM {PROD}.{t}")
                copied[t] = cur.rowcount
                if "seq" in common:                                   # serial key: continue after the copied rows
                    cur.execute("SELECT pg_get_serial_sequence(%s, 'seq')", (f"{stage}.{t}",))
                    seq = cur.fetchone()["pg_get_serial_sequence"]
                    if seq:
                        cur.execute(f"SELECT setval(%s, greatest((SELECT coalesce(max(seq), 0) FROM {stage}.{t}), 1))", (seq,))
            seed_legacy_config(conn, stage, MODEL_VERSION)
            cur.execute(f"SELECT stage, value FROM {PROD}.pipeline_watermark WHERE stage IN ('cycle_ingested_until', 'cycle_final_until')")
            wm = {r["stage"]: r["value"] for r in cur.fetchall()}
            if since_minutes is not None:
                start = (datetime.now(timezone.utc) - timedelta(minutes=since_minutes)).isoformat()
                wm = {"cycle_ingested_until": start, "cycle_final_until": start}
            for k, v in wm.items():
                cur.execute(f"INSERT INTO {stage}.pipeline_watermark (stage, value) VALUES (%s, %s) ON CONFLICT (stage) DO UPDATE SET value = EXCLUDED.value", (k, v))
        conn.commit()
    return dict(stage=stage, raw=raw, copied=copied, watermark=wm)


def clean_artifacts(reports_dir=None, populations_dir=None):
    """Remove what a staging run leaves in THIS folder (per-run reports, populations, cycle_status.json). Left in place they would show staging
    state as if it were production (cycle_status.json) at cutover. Refuses once production is enabled. -> number of files removed"""
    from config.settings import REPORTS_DIR
    from gtm import guard, housekeeping
    if guard.production_enabled():
        raise PermissionError("clean_artifacts: refusing while GTM_PRODUCTION=1 (these would be production files)")
    rep, pop = Path(reports_dir or REPORTS_DIR), Path(populations_dir or ROOT / "populations")
    n = 0
    for d, test in ((rep, lambda f: f.name == "cycle_status.json" or any(rx.match(f.name) for rx in housekeeping.REPORT_PATTERNS)),
                    (pop, lambda f: bool(housekeeping.POPULATION_PATTERN.match(f.name)))):
        if d.is_dir():
            for f in d.iterdir():
                if f.is_file() and test(f):
                    f.unlink()
                    n += 1
    return n


def drop(dsn, tag, clean=True):
    stage, raw = names(tag)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(f"DROP SCHEMA IF EXISTS {stage} CASCADE")
        conn.execute(f"DROP SCHEMA IF EXISTS {raw} CASCADE")
    return clean_artifacts() if clean else 0


def run_cycle(tag, metrics_days=2, timeout=3 * 3600):
    """-> dict(rc, result, seconds, log_tail). Writes only the staging schema; separate locks."""
    stage, raw = names(tag)
    env = dict(os.environ, TMC_SCHEMA=stage, GTM_RAW_SCHEMA=raw, HF_HUB_OFFLINE="1", OMP_NUM_THREADS="4", MKL_NUM_THREADS="4")
    env.pop("GTM_PRODUCTION", None)
    lock = f"/tmp/tmc_cycle_{stage}.lock"
    t0 = time.time()
    p = subprocess.run(["/usr/bin/flock", "-n", "--conflict-exit-code", "99", lock, PY, "scripts/run_cycle.py", "--once", "--metrics-days", str(metrics_days)],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout)
    out = (p.stdout or "") + (p.stderr or "")
    result = next((l.split("=", 1)[1].strip() for l in out.splitlines() if l.startswith("CYCLE_RESULT=")), None)
    return dict(rc=p.returncode, result=result, seconds=round(time.time() - t0, 1), log_tail=out.strip().splitlines()[-25:])


def compare(dsn, tag):
    """staging labels vs production labels for the same (source_table, article_id, model_version)"""
    stage, _ = names(tag)
    with psycopg.connect(dsn, row_factory=dict_row, options="-c default_transaction_read_only=on -c statement_timeout=300000") as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT count(*) AS n FROM {stage}.article_label")
            n_stage = cur.fetchone()["n"]
            cur.execute(f"""SELECT count(*) AS matched,
                                   count(*) FILTER (WHERE s.category_id = p.category_id) AS same_category,
                                   count(*) FILTER (WHERE s.domain_id = p.domain_id) AS same_domain,
                                   coalesce(avg(abs(s.category_confidence - p.category_confidence)), 0)::float8 AS mean_abs_conf_diff,
                                   coalesce(max(abs(s.category_confidence - p.category_confidence)), 0)::float8 AS max_abs_conf_diff
                              FROM {stage}.article_label s
                              JOIN {PROD}.article_label p ON p.source_table = s.source_table AND p.article_id = s.article_id AND p.model_version = s.model_version""")
            r = dict(cur.fetchone())
            cur.execute(f"""SELECT s.source_table, s.article_id, s.category_id AS stage_category, p.category_id AS prod_category,
                                   s.category_confidence AS stage_conf, p.category_confidence AS prod_conf
                              FROM {stage}.article_label s JOIN {PROD}.article_label p
                                ON p.source_table = s.source_table AND p.article_id = s.article_id AND p.model_version = s.model_version
                             WHERE s.category_id <> p.category_id ORDER BY abs(s.category_confidence - p.category_confidence) DESC LIMIT 10""")
            r["examples"] = [dict(x) for x in cur.fetchall()]
            cur.execute(f"""SELECT count(*) AS n FROM {stage}.article_label s WHERE NOT EXISTS
                              (SELECT 1 FROM {PROD}.article_label p WHERE p.source_table = s.source_table AND p.article_id = s.article_id AND p.model_version = s.model_version)""")
            r["only_in_stage"] = cur.fetchone()["n"]
    r["stage_labels"] = n_stage
    r["category_agreement"] = (r["same_category"] / r["matched"]) if r["matched"] else None
    return r


def counts(dsn, tag):
    stage, _ = names(tag)
    out = {}
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            for t in ("article_label", "article_event_map", "article_gkg_map", "event_label", "run_log", "m_event_base", "m_story_base", "m_geo_metrics", "m_event_map"):
                cur.execute("SELECT to_regclass(%s) IS NOT NULL AS e", (f"{stage}.{t}",))
                if cur.fetchone()["e"]:
                    cur.execute(f"SELECT count(*) AS n FROM {stage}.{t}")
                    out[t] = cur.fetchone()["n"]
            cur.execute(f"SELECT stage, value FROM {stage}.pipeline_watermark ORDER BY 1")
            out["watermarks"] = {r["stage"]: r["value"] for r in cur.fetchall()}
            cur.execute(f"SELECT stage, status, count(*) AS n FROM {stage}.run_log GROUP BY 1, 2 ORDER BY 1, 2")
            out["run_log"] = [dict(r) for r in cur.fetchall()]
    return out
