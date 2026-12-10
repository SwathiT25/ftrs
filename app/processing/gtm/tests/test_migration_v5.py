"""scripts/migrate_v5.py on probe schemas (every test runs in a transaction that is rolled back): additive, idempotent, history-preserving,
trigger-preserving, in-place view replacement on a table with PRODUCTION's physical column order, safe failure, guarded rollback, production guard."""

import importlib.util
from argparse import Namespace
from pathlib import Path

import psycopg
import pytest

from tests.staging_support import MODEL, insert_label, new_run
from tmc import db, schema, schema_v5

spec = importlib.util.spec_from_file_location("migrate_v5", Path(__file__).resolve().parent.parent / "scripts" / "migrate_v5.py")
mig = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mig)
ST = "scraped_articles_trusted"


def v4_schema(conn, s, production_order=False):
    """the pre-v5 shape; production_order=True rebuilds article_label with LIKE tmc.article_label (production's physical column order)"""
    schema.apply(conn, s, with_v5=False)
    if production_order:
        conn.execute(f"DROP VIEW {s}.v_article_scoped")
        conn.execute(f"DROP TABLE {s}.article_label")
        conn.execute(f"CREATE TABLE {s}.article_label (LIKE tmc.article_label INCLUDING ALL)")
        # production has been migrated since: drop the three v5 columns again so this is still the PRE-v5 shape (the first 27 columns keep their order)
        conn.execute(f"ALTER TABLE {s}.article_label DROP COLUMN IF EXISTS classification_input_hash, DROP COLUMN IF EXISTS inference_config_id, DROP COLUMN IF EXISTS embedding_provenance")
        conn.execute(f"ALTER TABLE {s}.article_label ADD FOREIGN KEY (run_id) REFERENCES {s}.run_log (run_id)")
        conn.execute(f"ALTER TABLE {s}.article_label ADD FOREIGN KEY (gate_version_at_run) REFERENCES {s}.gate_config (gate_version)")
        conn.execute(f"CREATE TRIGGER article_label_immutable BEFORE UPDATE OR DELETE ON {s}.article_label FOR EACH ROW EXECUTE FUNCTION {s}.forbid_prediction_mutation()")
        body = schema.render(s).split(f"CREATE VIEW {s}.v_article_scoped")[1].split(";")[0]
        conn.execute(f"CREATE VIEW {s}.v_article_scoped{body}")
    run = new_run(conn, s)
    for i in range(1, 6):
        insert_label(conn, s, run, i, f"hash{i}")


def v5_objects(conn, s):
    r = conn.execute("SELECT to_regclass(%s) AS a, to_regclass(%s) AS b", (f"{s}.article_label_revision", f"{s}.v_article_label_current")).fetchone()
    return r["a"], r["b"]


@pytest.mark.live_db
@pytest.mark.parametrize("production_order", [False, True])
def test_apply_is_additive_idempotent_and_keeps_pk_indexes_triggers_rows_and_view_rows(dsn, probe_schema, production_order):
    with db.connect(dsn) as conn:
        try:
            v4_schema(conn, probe_schema, production_order)
            pre = mig.preflight(conn, probe_schema)
            assert pre["ok"] and not pre["already_v5"]
            r1 = mig.apply(conn, probe_schema, dry=False)
            assert r1["ok"] and r1["unchanged_pk_indexes_triggers"] and r1["before"] == r1["after"] == dict(label_rows=5, scoped_rows=5)
            assert r1["view"]["view_replaced"] == "in_place"
            r2 = mig.apply(conn, probe_schema, dry=False)                              # rerun: nothing changes
            assert r2["ok"] and r2["after"] == r1["after"] and r2["sidecar_rows"] == r1["sidecar_rows"]
            assert mig.preflight(conn, probe_schema)["already_v5"]
            cols = schema_v5._view_columns(conn, probe_schema, "v_article_scoped")
            assert cols[-5:] == list(schema_v5.TAIL_COLUMNS) and cols[-7:-5] == ["gate_version", "in_scope"] and len(cols) == 34
        finally:
            conn.rollback()


@pytest.mark.live_db
def test_historical_rows_are_unchanged_by_the_migration(dsn, probe_schema):
    """every original column of every label row is identical before and after; the three new columns are NULL (legacy)"""
    with db.connect(dsn) as conn:
        try:
            v4_schema(conn, probe_schema)
            orig_cols = ", ".join(schema_v5.label_columns(conn, probe_schema))
            q = f"SELECT md5(string_agg(t::text, '|' ORDER BY article_id)) AS h FROM (SELECT {orig_cols} FROM {probe_schema}.article_label) t"
            before = conn.execute(q).fetchone()["h"]
            mig.apply(conn, probe_schema, dry=False)
            assert conn.execute(q).fetchone()["h"] == before
            n = conn.execute(f"""SELECT count(*) AS n FROM {probe_schema}.article_label WHERE classification_input_hash IS NULL
                                 AND inference_config_id IS NULL AND embedding_provenance IS NULL""").fetchone()["n"]
            assert n == 5
        finally:
            conn.rollback()


def _rejected(conn, sql):
    try:
        with conn.transaction():
            conn.execute(sql)
    except psycopg.errors.RaiseException as e:
        return "append-only" in str(e)
    return False


@pytest.mark.live_db
def test_append_only_triggers_stay_enforced_and_a_revision_insert_does_not_touch_the_base_primary_key(dsn, probe_schema):
    with db.connect(dsn) as conn:
        try:
            v4_schema(conn, probe_schema)
            pk = lambda: conn.execute("SELECT pg_get_constraintdef(oid) AS d FROM pg_constraint WHERE conrelid = %s::regclass AND contype = 'p'",
                                      (f"{probe_schema}.article_label",)).fetchone()["d"]
            before = pk()
            mig.apply(conn, probe_schema, dry=False)
            assert pk() == before == "PRIMARY KEY (source_table, article_id, model_version)"
            assert _rejected(conn, f"UPDATE {probe_schema}.article_label SET category_id = category_id")
            assert _rejected(conn, f"DELETE FROM {probe_schema}.article_label")
            # a revision label for an article that already has a base label inserts fine (different table, own key) ...
            row = conn.execute(f"SELECT * FROM {probe_schema}.article_label WHERE article_id = 1").fetchone()
            row.update(classification_input_hash="i", inference_config_id="c", embedding_provenance={})
            conn.execute(f"INSERT INTO {probe_schema}.inference_config (config_id, model_version, spec) VALUES ('c', %s, '{{}}'::jsonb)", (MODEL,))
            cols = list(row)
            conn.execute(f"INSERT INTO {probe_schema}.article_label_revision ({','.join(cols)}) VALUES ({','.join(['%s'] * len(cols))})",
                         [psycopg.types.json.Jsonb(v) if k in ("top3", "embedding_provenance") else v for k, v in row.items()])
            # ... and the sidecar tables are append-only as well
            assert _rejected(conn, f"UPDATE {probe_schema}.article_label_revision SET category_id = category_id")
            assert _rejected(conn, f"DELETE FROM {probe_schema}.article_label_revision")
            conn.execute(f"INSERT INTO {probe_schema}.rewrite_gate_event (kind) VALUES ('probe')")
            assert _rejected(conn, f"UPDATE {probe_schema}.rewrite_gate_event SET kind = 'x'")
            assert _rejected(conn, f"DELETE FROM {probe_schema}.rewrite_gate_event")
            # the revision row is a second label of the same article: the base table still holds exactly one
            assert conn.execute(f"SELECT count(*) AS n FROM {probe_schema}.article_label WHERE article_id = 1").fetchone()["n"] == 1
        finally:
            conn.rollback()


@pytest.mark.live_db
def test_a_failure_between_steps_leaves_no_half_state(dsn, probe_schema, monkeypatch):
    with db.connect(dsn) as conn:
        try:
            v4_schema(conn, probe_schema)
            cols_before = schema_v5._view_columns(conn, probe_schema, "v_article_scoped")
            monkeypatch.setattr(schema_v5, "seed_legacy_config", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("failure after the DDL")))
            with pytest.raises(RuntimeError):
                mig.apply(conn, probe_schema, dry=False)
            conn.rollback()                                                            # the migration is one transaction: it rolls back whole
            v4_schema(conn, probe_schema)
            assert v5_objects(conn, probe_schema) == (None, None)
            assert schema_v5._view_columns(conn, probe_schema, "v_article_scoped") == cols_before
        finally:
            conn.rollback()


@pytest.mark.live_db
def test_rollback_restores_the_pre_v5_shape_but_refuses_once_sidecar_rows_exist(dsn, probe_schema):
    with db.connect(dsn) as conn:
        try:
            v4_schema(conn, probe_schema)
            cols_before = schema_v5._view_columns(conn, probe_schema, "v_article_scoped")
            mig.apply(conn, probe_schema, dry=False)
            out = mig.rollback(conn, probe_schema)
            assert out["rolled_back"] and out["scoped_rows"] == 5
            assert schema_v5._view_columns(conn, probe_schema, "v_article_scoped") == cols_before
            assert v5_objects(conn, probe_schema) == (None, None)
            mig.apply(conn, probe_schema, dry=False)
            conn.execute(f"INSERT INTO {probe_schema}.rewrite_gate_event (kind) VALUES ('x')")
            with pytest.raises(SystemExit, match="rollback refused"):
                mig.rollback(conn, probe_schema)
        finally:
            conn.rollback()


def test_the_production_schema_is_refused_without_both_the_flag_and_the_environment_variable(monkeypatch):
    monkeypatch.delenv("TMC_ALLOW_PRODUCTION_MIGRATION", raising=False)
    with pytest.raises(SystemExit):
        mig.refuse_production("tmc", Namespace(production=False))
    with pytest.raises(SystemExit):
        mig.refuse_production("tmc", Namespace(production=True))                      # flag without the environment variable
    monkeypatch.setenv("TMC_ALLOW_PRODUCTION_MIGRATION", "1")
    with pytest.raises(SystemExit):
        mig.refuse_production("tmc", Namespace(production=False))                     # environment variable without the flag
    mig.refuse_production("tmc", Namespace(production=True))                          # both: allowed
    mig.refuse_production("tmc_stage", Namespace(production=False))                   # staging never needs either
