"""Policy A: every re-approval trigger, the approval-expiry and evaluation-overdue fail-safes, append-only history, and the
effect on what v_article_scoped serves. All database tests run in a transaction that is rolled back."""

from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from tests.staging_support import MODEL, insert_label, make_source, new_run, spec_for
from tmc import db, eligibility as el, schema
from tmc.schema_v5 import seed_legacy_config

ST = "scraped_articles_trusted"
GOOD = dict(stale_count=1800, flagged_count=35000, flagged_change_rate=0.0004, flagged_change_upper=0.0023,
            unflagged_change_upper=0.0038, sensitivity_lower=0.979, plane_parity=1.0, source_coverage=1.0,
            nontrusted_mutations=0, title_edit_rate=0.00076)
# one metrics override per trigger that must fire exactly that trigger
FIRES = {"T1": dict(stale_count=1499), "T2": dict(flagged_count=29999), "T3": dict(flagged_change_rate=0.0011),
         "T4": dict(unflagged_change_upper=0.0051), "T5": dict(sensitivity_lower=0.949), "T6": dict(plane_parity=0.9999),
         "T7": dict(nontrusted_mutations=1), "T8": dict(title_edit_rate=0.0031)}
EXTRA_FIRES = [("T1", dict(stale_count=2201)), ("T2", dict(flagged_count=40001)), ("T3", dict(flagged_change_upper=0.0051)),
               ("T6", dict(source_coverage=0.999))]


def test_the_registry_is_exactly_the_documented_trigger_list():
    assert set(el.TRIGGERS) == {"T1", "T2", "T3", "T4", "T5", "T6", "T7", "T8"}
    assert set(el.FAILSAFES) == {"F-A", "F-B"}
    assert set(FIRES) == set(el.TRIGGERS), "every trigger needs a firing case in this test file"


def test_good_metrics_fire_nothing_and_each_trigger_fires_exactly_itself():
    assert el.evaluate(GOOD) == []
    for tid, override in FIRES.items():
        assert [f[0] for f in el.evaluate(dict(GOOD, **override))] == [tid], tid
    for tid, override in EXTRA_FIRES:
        assert [f[0] for f in el.evaluate(dict(GOOD, **override))] == [tid], (tid, override)


def test_boundaries_are_inclusive_where_documented():
    assert el.evaluate(dict(GOOD, stale_count=1500)) == [] and el.evaluate(dict(GOOD, stale_count=2200)) == []
    assert el.evaluate(dict(GOOD, flagged_count=30000)) == [] and el.evaluate(dict(GOOD, flagged_count=40000)) == []
    assert el.evaluate(dict(GOOD, flagged_change_rate=0.001, flagged_change_upper=0.005)) == []


def test_a_missing_metric_is_an_error_not_a_pass():
    bad = dict(GOOD)
    del bad["title_edit_rate"]
    with pytest.raises(ValueError):
        el.evaluate(bad)
    with pytest.raises(ValueError):
        el.evaluate(dict(GOOD, plane_parity=None))


@pytest.fixture
def world(dsn, probe_schema):
    """a probe schema with: article 1 legacy+flagged, article 2 legacy+not flagged, article 3 fingerprinted. Always rolled back."""
    with db.connect(dsn) as conn:
        try:
            schema.apply(conn, probe_schema)
            seed_legacy_config(conn, probe_schema, MODEL)
            conn.execute(f"INSERT INTO {probe_schema}.inference_config (config_id, model_version, spec) VALUES ('c1', %s, '{{}}'::jsonb)", (MODEL,))
            conn.execute(f"INSERT INTO {probe_schema}.inference_config_state (model_version, config_id, role, decided_by) VALUES (%s, 'c1', 'active', 't')", (MODEL,))
            run = new_run(conn, probe_schema)
            insert_label(conn, probe_schema, run, 1, "h1")
            insert_label(conn, probe_schema, run, 2, "h2")
            insert_label(conn, probe_schema, run, 3, "h3", classification_input_hash="i3", inference_config_id="c1",
                         embedding_provenance='{"source": "t"}')
            conn.execute(f"INSERT INTO {probe_schema}.legacy_flag (source_table, article_id, model_version, classified_at) VALUES (%s, 1, %s, now())", (ST, MODEL))
            yield conn, probe_schema
        finally:
            conn.rollback()


def served(conn, s):
    rows = conn.execute(f"SELECT article_id, validity FROM {s}.v_article_scoped ORDER BY article_id").fetchall()
    return {r["article_id"]: r["validity"] for r in rows}


def test_without_any_policy_row_the_flagged_class_is_excluded_by_default(world):
    conn, s = world
    assert served(conn, s) == {2: "legacy_heuristic", 3: "verified_current"}


def test_an_approved_policy_serves_the_flagged_class_as_legacy_heuristic_never_as_verified(world):
    conn, s = world
    el.approve(conn, s, "owner", dict(note="policy A approved"))
    got = served(conn, s)
    assert got == {1: "legacy_heuristic", 2: "legacy_heuristic", 3: "verified_current"}
    assert [k for k, v in got.items() if v == "verified_current"] == [3]


@pytest.mark.parametrize("tid", sorted(FIRES))
def test_each_trigger_removes_the_flagged_class_until_explicit_reapproval(world, tid):
    conn, s = world
    el.approve(conn, s, "owner", {})
    assert 1 in served(conn, s)
    out = el.record_evaluation(conn, s, dict(GOOD, **FIRES[tid]))
    assert out["status"] == "reapproval_required" and out["fired"] == [tid]
    after = served(conn, s)
    assert 1 not in after and after == {2: "legacy_heuristic", 3: "verified_current"}
    assert conn.execute(f"SELECT validity FROM {s}.v_article_label_validity WHERE article_id = 1").fetchone()["validity"] == "legacy_policy_excluded"
    # a later evaluation that passes must NOT restore the class
    assert el.record_evaluation(conn, s, GOOD)["action"].startswith("none")
    assert 1 not in served(conn, s)
    el.approve(conn, s, "owner", dict(note="reviewed"))                                # only a person restores it
    assert served(conn, s)[1] == "legacy_heuristic"


def test_expired_approval_excludes_the_class(world):
    conn, s = world
    el.approve(conn, s, "owner", {}, valid_days=1, now=datetime.now(timezone.utc) - timedelta(days=2))   # valid_until yesterday
    assert 1 not in served(conn, s)                                                                      # F-A


def test_overdue_evaluation_excludes_the_class_and_a_passing_evaluation_refreshes_it(world):
    conn, s = world
    el.approve(conn, s, "owner", {}, valid_days=30, now=datetime.now(timezone.utc) - timedelta(days=9))  # evaluated 9 days ago
    assert 1 not in served(conn, s)                                                                      # F-B
    out = el.record_evaluation(conn, s, GOOD)                                                            # heartbeat: same approver
    assert out["action"] == "heartbeat" and 1 in served(conn, s)
    row = el.active_policy(conn.cursor(), s)
    assert row["approved_by"] == "owner" and row["status"] == "approved"


def test_a_heartbeat_does_not_extend_the_approval_itself(world):
    conn, s = world
    t0 = datetime.now(timezone.utc) - timedelta(days=29)
    el.approve(conn, s, "owner", {}, valid_days=30, now=t0)
    el.record_evaluation(conn, s, GOOD, now=datetime.now(timezone.utc))
    row = el.active_policy(conn.cursor(), s)
    assert abs((row["valid_until"] - (t0 + timedelta(days=30))).total_seconds()) < 1
    assert el.policy_ok(conn.cursor(), s)


def test_policy_rows_are_append_only_and_approval_needs_an_approver(world):
    conn, s = world
    el.approve(conn, s, "owner", {})
    for sql in (f"UPDATE {s}.eligibility_policy SET status = 'approved'", f"DELETE FROM {s}.eligibility_policy"):
        with pytest.raises(psycopg.errors.RaiseException):
            with conn.transaction():
                conn.execute(sql)
    with pytest.raises(ValueError):
        el.approve(conn, s, "  ", {})
    with pytest.raises(psycopg.errors.CheckViolation):                       # the table itself refuses an approved row without approver
        with conn.transaction():
            conn.execute(f"""INSERT INTO {s}.eligibility_policy (policy_name, choice, status, valid_until, evaluated_at)
                             VALUES ('legacy_same_body_flagged', 'A', 'approved', now(), now())""")


def test_flag_same_body_flags_only_unchanged_body_with_a_later_version_signal(dsn, probe_schema):
    from tmc.ingest.source_plane import body_hash
    with db.connect(dsn) as conn:
        try:
            schema.apply(conn, probe_schema)
            seed_legacy_config(conn, probe_schema, MODEL)
            make_source(conn, probe_schema)
            spec = spec_for(probe_schema)
            run = new_run(conn, probe_schema)
            now = datetime.now(timezone.utc)
            rows = [(1, "same body, version after classification", True), (2, "same body, version before classification", False),
                    (3, "body changed, version after", False)]
            for i, c, _ in rows:
                label_hash = body_hash(c) if i != 3 else body_hash("an older body")
                insert_label(conn, probe_schema, run, i, label_hash, classified_at=now - timedelta(days=10))
                conn.execute(f"INSERT INTO {probe_schema}.src_trusted (id, article_title, article_content, updated_at, scraped_at, created_at) "
                             f"VALUES (%s, 't', %s, %s, %s, %s)",
                             (i, c, (now - timedelta(days=2)) if i != 2 else (now - timedelta(days=20)),
                              now - timedelta(days=30), now - timedelta(days=30)))
            n = el.flag_same_body(conn, probe_schema, ST, spec)
            got = {r["article_id"] for r in conn.execute(f"SELECT article_id FROM {probe_schema}.legacy_flag").fetchall()}
            assert n == 1 and got == {1}
        finally:
            conn.rollback()
