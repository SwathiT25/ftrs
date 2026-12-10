"""Eight small tables folded into engine_meta / reference: the old names still behave exactly as before, and an old database moves over losslessly."""
import datetime as dt
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import news_meta as META  # noqa: E402
from test_news_single_clustering import st  # noqa: E402,F401

UTC = dt.timezone.utc
T = pd.Timestamp("2026-11-10 12:00", tz="UTC")

LEGACY_DDL = """
CREATE TABLE state (key text PRIMARY KEY, value text, updated_at timestamptz);
CREATE TABLE checkpoint (stage text, scope text, day date, status text, n_in bigint, n_out bigint, run_id text, updated_at timestamptz, error text, PRIMARY KEY (stage, scope, day));
CREATE TABLE taxonomy_node (code text PRIMARY KEY, tier text, name text, parent text, sort_order integer, is_catch_all boolean, in_scope boolean, taxonomy_version text, loaded_at timestamptz);
CREATE TABLE aoi_def (aoi_id text PRIMARY KEY, kind text, key text, name text, mode text, min_precision text, adhoc boolean, iso2 text, parent_aoi text, geometry_json text, registered_at timestamptz);
CREATE TABLE corpus_day (day date PRIMARY KEY, n_dated_total bigint, n_action_country bigint, n_action_geo bigint, n_mention_country bigint, source text, measured_at timestamptz);
CREATE TABLE data_quality (run_id text, key text, value text, recorded_at timestamptz, PRIMARY KEY (run_id, key));
CREATE TABLE metric_meta (metric_key text PRIMARY KEY, display_name text, family text, formula text, units text, grain text, direction text, caveats text, support_gate text);
CREATE TABLE v2_window_done (window_start timestamptz PRIMARY KEY, status text, n_articles integer, n_clustered integer, n_clusters integer, n_no_vector integer, run_id text, finished_at timestamptz);
"""
LEGACY_ROWS = """
INSERT INTO state VALUES ('schema_version', '4', now()), ('ingest_wm:all', '2026-11-10T11:00:00+00:00', now()), ('empty', NULL, now());
INSERT INTO checkpoint VALUES ('ingest', 'all', '2026-11-09', 'done', 100, 90, 'r1', now(), NULL), ('ingest', 'all', '2026-11-10', 'failed', 5, 0, 'r2', now(), 'boom'),
                              ('geo', 'x', '2026-11-10', 'done', NULL, NULL, 'r3', now(), NULL);
INSERT INTO taxonomy_node VALUES ('D01', 'domain', 'Conflict', NULL, 1, false, true, 'v4.1', now()), ('D01.T01', 'topic', 'Topic', 'D01', 2, false, true, 'v4.1', now());
INSERT INTO aoi_def VALUES ('country:IN:event', 'country', 'IN', 'India', 'event', 'country', false, 'IN', NULL, '{"type":"x"}', now()), ('topic:D01', 'topic', 'D01', 'Conflict', 'event', NULL, true, NULL, 'country:IN:event', NULL, now());
INSERT INTO corpus_day VALUES ('2026-11-09', 1000, 400, 300, 600, 'measured', now()), ('2026-11-10', 5, NULL, 0, 1, NULL, now());
INSERT INTO data_quality VALUES ('r1', 'a', '{"x": 1}', now()), ('r1', 'b', '[1,2]', now()), ('r2', 'a', '"s"', now());
INSERT INTO metric_meta VALUES ('m1', 'Metric one', 'fam', 'x = y', 'units', 'day', 'up', 'careful', 'gate'), ('m2', 'Metric two', NULL, NULL, NULL, NULL, NULL, NULL, NULL);
INSERT INTO v2_window_done VALUES ('2026-11-10 00:00+00', 'done', 500, 450, 30, 50, 'r1', now()), ('2026-11-10 12:00+00', 'open', 20, 18, 2, 2, 'r2', NULL);
"""
OLD = list(META.LEGACY)


def snapshot(st):
    return {t: st.df(f"SELECT * FROM {t} ORDER BY 1, 2").astype(object).where(lambda d: d.notna(), None).to_dict("records") for t in OLD}


def to_legacy(st):
    """Turn the fresh (folded) schema back into the old layout, with rows in it."""
    for t in OLD:
        st.con.execute(f"DROP VIEW IF EXISTS {t}")
    st.con.execute("DROP TABLE engine_meta")
    st.con.execute("DROP TABLE reference")
    for stmt in LEGACY_DDL.strip().split(";\n"):
        st.con.execute(stmt)
    for stmt in LEGACY_ROWS.strip().split(";\n"):
        st.con.execute(stmt)


def test_fresh_schema_has_two_tables_and_the_old_names_as_views(st):
    tables = {r[0] for r in st.con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = ? AND table_type = 'BASE TABLE'", [st.schema]).fetchall()}
    views = {r[0] for r in st.con.execute("SELECT table_name FROM information_schema.views WHERE table_schema = ?", [st.schema]).fetchall()}
    assert {"engine_meta", "reference"} <= tables and not (set(OLD) & tables)
    assert set(OLD) <= views
    assert st.columns("checkpoint") == ["stage", "scope", "day", "status", "n_in", "n_out", "run_id", "updated_at", "error"]
    assert st.columns("aoi_def") == ["aoi_id", "kind", "key", "name", "mode", "min_precision", "adhoc", "iso2", "parent_aoi", "geometry_json", "registered_at"]
    assert st.columns("v2_window_done")[:3] == ["window_start", "status", "n_articles"]


def test_key_value_checkpoint_and_quality_writes_read_back_through_the_old_names(st):
    st.set_kv("a", "1"); st.set_kv("a", "2"); st.set_kv("b", None)
    assert st.get_kv("a") == "2" and st.get_kv("b") is None and st.get_kv("zzz") is None
    assert {k: v for k, v in st.all_state().items() if k in ("a", "b")} == {"a": "2", "b": None}
    assert st.scalar("SELECT value FROM state WHERE key = 'a'") == "2"
    d = dt.date(2026, 11, 9)
    st.mark_stage("ingest", "all", d, "failed", "r1", 10, 0, "err")
    assert not st.stage_done("ingest", "all", d)
    st.mark_stage("ingest", "all", d, "done", "r2", 10, 9)
    assert st.stage_done("ingest", "all", d) and st.stage_done("ingest", "all", pd.Timestamp(d))
    r = st.df("SELECT * FROM checkpoint WHERE stage = 'ingest'").iloc[0]
    assert (pd.Timestamp(r["day"]).date(), r["status"], r["n_in"], r["n_out"], r["run_id"]) == (d, "done", 10, 9, "r2") and pd.isna(r["error"])
    st.record_quality("r2", "k", {"x": 1}); st.record_quality("r2", "k", {"x": 2})
    q = st.df("SELECT * FROM data_quality WHERE run_id = 'r2'")
    assert len(q) == 1 and json.loads(q.iloc[0]["value"]) == {"x": 2}


def test_upserts_in_the_old_shape_land_in_the_two_tables_and_read_back_equal(st):
    st.upsert("taxonomy_node", pd.DataFrame([{"code": "D01", "tier": "domain", "name": "Conflict", "parent": None, "sort_order": 1, "is_catch_all": False,
                                              "in_scope": True, "taxonomy_version": "v4.1", "loaded_at": T}]))
    st.upsert("taxonomy_node", pd.DataFrame([{"code": "D01", "tier": "domain", "name": "Conflict 2", "parent": None, "sort_order": 1, "is_catch_all": False,
                                              "in_scope": True, "taxonomy_version": "v4.1", "loaded_at": T}]))
    st.upsert("aoi_def", pd.DataFrame([{"aoi_id": "country:IN:event", "kind": "country", "key": "IN", "name": "India", "mode": "event", "min_precision": "country",
                                        "adhoc": False, "iso2": "IN", "parent_aoi": None, "geometry_json": None, "registered_at": T}]))
    st.upsert("metric_meta", pd.DataFrame([{"metric_key": "m", "display_name": "M", "family": "f", "formula": "x", "units": "u", "grain": "g", "direction": "up",
                                            "caveats": "c", "support_gate": "s"}]))
    st.upsert("corpus_day", pd.DataFrame([{"day": dt.date(2026, 11, 9), "n_dated_total": 10, "n_action_country": 4, "n_action_geo": 3, "n_mention_country": 6,
                                           "source": "x", "measured_at": T}]))
    st.upsert("v2_window_done", pd.DataFrame([{"window_start": T, "status": "open", "n_articles": 5, "n_clustered": 4, "n_clusters": 1, "n_no_vector": 1,
                                               "run_id": "r", "finished_at": T}]))
    assert st.df("SELECT name FROM taxonomy_node").iloc[0, 0] == "Conflict 2" and len(st.df("SELECT * FROM taxonomy_node")) == 1
    a = st.df("SELECT * FROM aoi_def").iloc[0]
    assert (a["aoi_id"], a["kind"], a["key"], a["mode"], a["iso2"]) == ("country:IN:event", "country", "IN", "event", "IN") and not a["adhoc"]
    assert st.df("SELECT * FROM metric_meta").iloc[0]["display_name"] == "M"
    c = st.df("SELECT * FROM corpus_day").iloc[0]
    assert (pd.Timestamp(c["day"]).date(), c["n_dated_total"], c["n_mention_country"], c["source"]) == (dt.date(2026, 11, 9), 10, 6, "x")
    w = st.df("SELECT * FROM v2_window_done").iloc[0]
    assert pd.Timestamp(w["window_start"]) == T and w["status"] == "open" and w["n_clustered"] == 4 and w["run_id"] == "r"
    # the engine's own update and delete statements on the old name
    st.con.execute("UPDATE v2_window_done SET status = 'done', finished_at = ? WHERE window_start = ?", [T + pd.Timedelta(hours=1), T.to_pydatetime()])
    assert st.scalar("SELECT status FROM v2_window_done") == "done"
    st.delete_where("v2_window_done", "window_start >= ?", [T.to_pydatetime()])
    assert st.scalar("SELECT count(*) FROM v2_window_done") == 0
    with pytest.raises(KeyError):
        st.upsert("aoi_def", pd.DataFrame([{"nope": 1}]))


def test_existing_database_moves_over_without_losing_anything_and_is_idempotent(st, tmp_path):
    to_legacy(st)
    before = snapshot(st)
    assert all(before[t] for t in OLD)
    out = META.migrate(st, tmp_path / "rb", log=lambda m: None)
    assert out["moved"] == {t: len(before[t]) for t in OLD} and Path(out["rollback"]).exists()
    assert snapshot(st) == before                                          # every row, every column, through the old names
    assert not any(st._is_table(t) for t in OLD) and st._is_table("engine_meta") and st._is_table("reference")
    assert not st.scalar("SELECT count(*) FROM information_schema.tables WHERE table_schema = ? AND table_name LIKE '_meta_old_%'", [st.schema])
    assert json.loads(Path(out["rollback"]).read_text())["state"][0]["key"]
    assert META.migrate(st, tmp_path / "rb", log=lambda m: None)["moved"] == {} and snapshot(st) == before
    assert st.get_kv("ingest_wm:all") == "2026-11-10T11:00:00+00:00"


def test_a_difference_rolls_the_whole_migration_back(st, tmp_path, monkeypatch):
    to_legacy(st)
    before = snapshot(st)
    broken = dict(META._COPY)
    broken["state"] = broken["state"].replace("value, updated_at FROM", "'changed', updated_at FROM")
    monkeypatch.setattr(META, "_COPY", broken)
    with pytest.raises(RuntimeError, match="check failed for state"):
        META.migrate(st, None, log=lambda m: None)
    assert all(st._is_table(t) for t in OLD) and not st._is_table("engine_meta")      # untouched: old tables still there
    assert snapshot(st) == before


def test_store_start_migrates_an_old_schema_by_itself(st, tmp_path, monkeypatch):
    from lib import news_store as S
    to_legacy(st)
    monkeypatch.setenv("NEWS_STATE_DIR", str(tmp_path / "state"))
    S._ENSURED.clear()
    st.set_kv_backup = None
    s2 = S.Store(st.path if hasattr(st, "path") else None)
    try:
        assert not any(s2._is_table(t) for t in OLD) and s2.get_kv("schema_version") == str(S.SCHEMA_VERSION)
        assert s2.get_kv("ingest_wm:all") == "2026-11-10T11:00:00+00:00" and list((tmp_path / "state").glob("meta_rollback_*.json"))
    finally:
        s2.close()
