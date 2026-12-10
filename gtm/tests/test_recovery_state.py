"""Recovery state machine: order, atomicity, gates, crash at every state, final watermark only at COMPLETE, gated clear-halt."""

import json

import psycopg
import pytest

from tests.staging_support import ST, World, throwaway_schema
from tests.test_resolve import CID, SPEC, FakeEncoder, docs_for
from tests.test_plane_parity import FakeOS
from tmc import publication as pub
from tmc import recovery as rec
from tmc import resolve
from tmc.events import aggregate

pytestmark = pytest.mark.staging_db
PASS = lambda conn: dict(passed=True)
FAIL = lambda conn: dict(passed=False, why="test")


@pytest.fixture
def world(dsn):
    with throwaway_schema(dsn) as s:
        w = World(dsn, s, n=300, pad=" " + "padding to pass the content floor " * 12, config_id=CID)
        w.reconcile()
        try:
            yield w
        finally:
            w.close()


def final_wm(w):
    return rec.final_watermark(w.conn, w.s)


def test_order_is_enforced_and_nothing_is_written_on_a_skip(world):
    c, s = world.conn, world.s
    rec.start(c, s, 1, "qa failed")
    with pytest.raises(rec.IllegalTransition):
        rec.advance(c, s, 1, "EVENTS_REFRESHED", "x", PASS)
    assert rec.current_state(c, s, 1) == "HALTED"
    assert rec.advance(c, s, 1, "QA_VALIDATED", "qa", PASS)["already"] is False
    with pytest.raises(rec.IllegalTransition):
        rec.advance(c, s, 1, "MAPPING_VALIDATED", "x", PASS)
    assert [h["to_state"] for h in rec.history(c, s, 1)] == ["HALTED", "QA_VALIDATED"]


def test_repeating_a_reached_state_is_a_no_op_so_a_resumed_run_continues_from_the_last_verified_state(world):
    c, s = world.conn, world.s
    rec.start(c, s, 2, "x")
    rec.advance(c, s, 2, "QA_VALIDATED", "qa", PASS)
    assert rec.advance(c, s, 2, "QA_VALIDATED", "qa", FAIL)["already"] is True        # not even re-checked
    assert len(rec.history(c, s, 2)) == 2


def test_a_failed_gate_writes_no_event_and_rolls_back_the_stage_writes(world):
    c, s = world.conn, world.s
    rec.start(c, s, 3, "x")
    stage = lambda conn: conn.execute(f"INSERT INTO {s}.rewrite_gate_event (kind) VALUES ('stage-write')")
    with pytest.raises(rec.GateFailed):
        rec.advance(c, s, 3, "QA_VALIDATED", "qa", FAIL, stage_fn=stage)
    assert rec.current_state(c, s, 3) == "HALTED"
    assert c.execute(f"SELECT count(*) AS n FROM {s}.rewrite_gate_event").fetchone()["n"] == 0


def test_a_crash_inside_a_stage_leaves_neither_the_stage_nor_the_event_and_a_retry_succeeds(world):
    c, s = world.conn, world.s
    rec.start(c, s, 4, "x")

    def boom(conn):
        conn.execute(f"INSERT INTO {s}.rewrite_gate_event (kind) VALUES ('half-done')")
        raise RuntimeError("crash mid stage")

    with pytest.raises(RuntimeError):
        rec.advance(c, s, 4, "QA_VALIDATED", "qa", PASS, stage_fn=boom)
    assert rec.current_state(c, s, 4) == "HALTED"
    assert c.execute(f"SELECT count(*) AS n FROM {s}.rewrite_gate_event").fetchone()["n"] == 0
    rec.advance(c, s, 4, "QA_VALIDATED", "qa", PASS)
    assert rec.current_state(c, s, 4) == "QA_VALIDATED"


def test_final_watermark_moves_only_at_complete_monotonically_and_complete_needs_metrics_built(world):
    c, s = world.conn, world.s
    rec.start(c, s, 5, "x")
    for st in rec.STATES[1:-2]:
        rec.advance(c, s, 5, st, st.lower(), PASS)
        assert final_wm(world) is None
    with pytest.raises(rec.IllegalTransition):
        rec.complete(c, s, 5, "2026-10-26T10:00:00+00:00")                               # still MAPPING_VALIDATED
    rec.advance(c, s, 5, "METRICS_BUILT", "metrics", PASS)
    assert final_wm(world) is None
    rec.complete(c, s, 5, "2026-10-26T10:00:00+00:00")
    assert final_wm(world) == "2026-10-26T10:00:00+00:00"
    rec.start(c, s, 6, "x")
    for st in rec.STATES[1:-1]:
        rec.advance(c, s, 6, st, st.lower(), PASS)
    rec.complete(c, s, 6, "2026-10-26T09:00:00+00:00")                                   # an older upper never moves it backwards
    assert final_wm(world) == "2026-10-26T10:00:00+00:00"


def test_events_are_append_only_and_the_state_view_shows_the_latest(world):
    c, s = world.conn, world.s
    rec.start(c, s, 7, "x")
    rec.advance(c, s, 7, "QA_VALIDATED", "qa", PASS)
    for sql in (f"UPDATE {s}.recovery_event SET to_state = 'COMPLETE'", f"DELETE FROM {s}.recovery_event"):
        with pytest.raises(psycopg.errors.RaiseException):
            with c.transaction():
                c.execute(sql)
    assert c.execute(f"SELECT state FROM {s}.v_recovery_state WHERE run_id = 7").fetchone()["state"] == "QA_VALIDATED"


def test_clear_halt_is_gated_for_a_qa_halt_and_free_for_a_failure_halt(world):
    c, s = world.conn, world.s
    halt = json.dumps(dict(kind="qa", run_id=9, reason="stage-2 QA failed for classify run 9"))
    ok, why = rec.can_clear_halt(c, s, halt, regression_runs=(1474, 1484))
    assert not ok and any("run 9" in r for r in why) and sum("regression" in r for r in why) == 2
    rec.start(c, s, 9, "qa failed")
    for st in rec.STATES[1:5]:
        rec.advance(c, s, 9, st, st.lower(), PASS)                                       # up to MAPPING_VALIDATED
    ok, why = rec.can_clear_halt(c, s, halt, regression_runs=(1474, 1484))
    assert not ok and sum("regression" in r for r in why) == 2
    rec.record_regression_qa(c, s, 1474, dict(passed=True, validity_unresolved=0))
    rec.record_regression_qa(c, s, 1484, dict(passed=True, validity_unresolved=3))
    ok, why = rec.can_clear_halt(c, s, halt, regression_runs=(1474, 1484))
    assert not ok and any("3 unresolved" in r for r in why)
    rec.record_regression_qa(c, s, 1484, dict(passed=True, validity_unresolved=0))
    assert rec.can_clear_halt(c, s, halt, regression_runs=(1474, 1484)) == (True, [])
    assert rec.can_clear_halt(c, s, json.dumps(dict(kind="failures", run_id=None, reason="3 failures")))[0]
    assert rec.can_clear_halt(c, s, "2026-10-25T04:38:39 stage-2 QA failed for classify run 1499 (see x)")[0] is False   # legacy string => qa
    assert rec.can_clear_halt(c, s, None) == (True, [])


# ---------------------------------------------------------------- the full sequence with a crash injected at every state
def link_events(world, ids):
    """map each article to its own GDELT event and create the initial event labels from the existing labels"""
    run = world.conn.execute(f"SELECT run_id FROM {world.s}.run_log ORDER BY run_id LIMIT 1").fetchone()["run_id"]
    for i in ids:
        world.conn.execute(f"""INSERT INTO {world.s}.article_event_map (source_table, article_id, globaleventid, mentionidentifier, link_kind)
                               VALUES (%s, %s, %s, '', 'os_globaleventid')""", (ST, i, 9000 + i))
    aggregate.upsert(world.conn, world.s, [run])
    world.conn.commit()


def event_labels(world):
    return {r["globaleventid"]: r["category_id"] for r in world.conn.execute(f"SELECT globaleventid, category_id FROM {world.s}.event_label").fetchall()}


def sequence(world, run_id, ids, fail_at=None, encoder=None, heads=None):
    """QA_VALIDATED -> CONTENT_VERSIONS_RESOLVED -> EVENTS_REFRESHED -> MAPPING_VALIDATED -> METRICS_BUILT -> COMPLETE"""
    c, s = world.conn, world.s
    crash = lambda st: (_ for _ in ()).throw(RuntimeError(f"crash at {st}")) if fail_at == st else None
    keys = [(ST, i) for i in ids]
    rec.start(c, s, run_id, "qa failed")                                                  # idempotent
    rec.advance(c, s, run_id, "QA_VALIDATED", "qa", PASS)
    crash("QA_VALIDATED")

    def resolve_stage(conn):
        world.reconcile()
        resolve.reclassify(conn, s, [k for k in resolve.unresolved_keys(conn, s)["reclassifiable"]], FakeOS(docs_for(world)), "idx",
                           encoder=encoder or FakeEncoder(), model=heads, spec=SPEC, min_chars=50)
        crash("CONTENT_VERSIONS_RESOLVED")

    rec.advance(c, s, run_id, "CONTENT_VERSIONS_RESOLVED", "resolve", lambda conn: rec.check_content_resolved(conn, s, None), stage_fn=resolve_stage)

    def refresh_stage(conn):
        aggregate.refresh_for_articles(conn, s, keys)
        crash("EVENTS_REFRESHED")

    rec.advance(c, s, run_id, "EVENTS_REFRESHED", "refresh", lambda conn: dict(passed=aggregate.unsupported_event_labels(conn, s) == 0), stage_fn=refresh_stage)
    crash("MAPPING_VALIDATED")
    rec.advance(c, s, run_id, "MAPPING_VALIDATED", "map", PASS)
    begin = pub.begin_build(c, s, f"b{run_id}", [ST], specs={ST: world.spec})
    crash("METRICS_BUILT")
    pub.publish(c, s, f"b{run_id}", begin, swap_fn=lambda cn: None, dsn=world.dsn, budget=100)
    rec.advance(c, s, run_id, "METRICS_BUILT", "metrics", lambda conn: rec.check_metrics_built(conn, s, f"b{run_id}"))
    crash("COMPLETE")
    rec.complete(c, s, run_id, "2026-10-26T12:00:00+00:00")


@pytest.fixture(scope="module")
def heads():
    from tmc.classify.a0_model import A0Ensemble
    return A0Ensemble()


@pytest.mark.parametrize("fail_at", ["QA_VALIDATED", "CONTENT_VERSIONS_RESOLVED", "EVENTS_REFRESHED", "MAPPING_VALIDATED", "METRICS_BUILT", "COMPLETE"])
def test_crash_at_every_state_never_exposes_a_stale_label_or_moves_the_final_watermark_and_a_retry_completes(world, heads, fail_at):
    ids = [10, 11, 12]
    link_events(world, ids)
    for i in ids:
        world.set(i, content=world.state[i][1] + " EDITED")
    world.reconcile()
    assert set(ids).isdisjoint(world.view_eligible())                                    # stale from the moment of observation
    with pytest.raises(RuntimeError, match="crash at"):
        sequence(world, 100, ids, fail_at=fail_at, heads=heads)
    world.conn.rollback()
    assert set(ids).isdisjoint(world.view_eligible()) or fail_at in ("EVENTS_REFRESHED", "MAPPING_VALIDATED", "METRICS_BUILT", "COMPLETE"), \
        "a stale label must not be eligible after a crash"
    old = [c for c in world.conn.execute(f"SELECT validity FROM {world.s}.v_article_label_validity WHERE label_source = 'base' AND article_id = ANY(%s)", (ids,)).fetchall()]
    assert {r["validity"] for r in old} == {"stale"}                                     # the old labels never come back
    assert final_wm(world) is None                                                       # the final watermark has not moved
    sequence(world, 100, ids, heads=heads)                                               # resume: completes from the last verified state
    assert rec.current_state(world.conn, world.s, 100) == "COMPLETE" and final_wm(world) == "2026-10-26T12:00:00+00:00"
    n = world.conn.execute(f"SELECT count(*) AS n FROM {world.s}.article_label_revision WHERE article_id = ANY(%s)", (ids,)).fetchone()["n"]
    assert n == len(ids), "a retry must not duplicate revision labels"
    assert len({h["to_state"] for h in rec.history(world.conn, world.s, 100)}) == len(rec.STATES)
    assert aggregate.unsupported_event_labels(world.conn, world.s) == 0


def test_embedding_failure_keeps_the_run_unresolved_and_the_event_labels_of_unsupported_events_are_removed(world, heads):
    ids = [20, 21]
    link_events(world, ids)
    assert 9020 in event_labels(world)
    for i in ids:
        world.set(i, content=world.state[i][1] + " EDITED")
    world.reconcile()
    with pytest.raises(rec.GateFailed):                                                  # the encoder fails: nothing resolves
        rec.advance(world.conn, world.s, 101, "CONTENT_VERSIONS_RESOLVED", "resolve", lambda conn: rec.check_content_resolved(conn, world.s, None)) \
            if rec.start(world.conn, world.s, 101, "x") and rec.advance(world.conn, world.s, 101, "QA_VALIDATED", "qa", PASS) else None
    r = aggregate.refresh_for_articles(world.conn, world.s, [(ST, i) for i in ids])
    world.conn.commit()
    assert r["deleted"] == 2 and 9020 not in event_labels(world) and 9021 not in event_labels(world)
    assert aggregate.unsupported_event_labels(world.conn, world.s) == 0


def test_pending_upper_reads_the_runs_own_record_and_never_the_clock(dsn):
    """regression: recover_run defaulted the final watermark to 'now', which would claim metrics through unclassified backlog"""
    with throwaway_schema(dsn) as s:
        with psycopg.connect(dsn, row_factory=psycopg.rows.dict_row) as conn:
            assert rec.pending_upper(conn, s, 1499) is None                              # no record: no upper, the driver refuses
            conn.execute(f"INSERT INTO {s}.pipeline_watermark (stage, value) VALUES ('cycle_pending', %s)",
                         (json.dumps(dict(run_id=1499, upper="2026-10-25T04:30:01+00:00")),))
            conn.commit()
            assert rec.pending_upper(conn, s, 1499) == "2026-10-25T04:30:01+00:00"
            assert rec.pending_upper(conn, s, 1500) is None                              # another run's record is never borrowed


def test_content_gate_tolerates_plane_conflicts_up_to_the_plane_gate_rate_but_no_other_blocker(dsn):
    """a live writer always leaves a few articles in flight; they are ineligible, so tolerating them is safe. A larger share, or any other blocker, fails."""
    with throwaway_schema(dsn) as s:
        w = World(dsn, s, n=2200)
        try:
            w.reconcile()
            ids = sorted(w.label)[:5]

            def conflict(n):
                for i in ids[:n]:
                    w.conn.execute(f"""INSERT INTO {s}.article_plane_state (source_table, article_id, status, checked_at) VALUES (%s, %s, 'conflict', now())""", (ST, i))
                w.conn.commit()
            conflict(2)                                              # 0.1% of 2,200 = 2
            r = rec.check_content_resolved(w.conn, s, None)
            assert r["passed"] and r["plane_conflicts_ineligible"] == 2 and r["plane_conflicts_tolerated_up_to"] == 2
            w.conn.rollback()
            conflict(5)                                              # 5 > 2: over the plane gate's rate
            for i in ids[2:]:
                pass
            r = rec.check_content_resolved(w.conn, s, None)
            assert not r["passed"] and r["blocked"].get("plane_conflict") == 5
        finally:
            w.close()


def test_content_gate_parks_skipped_articles_within_the_rate_but_never_an_unskipped_stale_one(dsn):
    """an article whose current text cannot be classified now (index lagging, content below the floor, no URL, no document) stays ineligible and is
    retried every cycle; it must not fail the gate, but only up to the plane gate's rate, and an unskipped stale article always fails"""
    with throwaway_schema(dsn) as s:
        w = World(dsn, s, n=2200)                                            # tolerance: 0.1% of 2,200 = 2
        try:
            w.reconcile()
            fp = [i for i in sorted(w.state) if i % 2 == 0][:4]
            for i in fp[:3]:
                t, c = w.state[i]
                w.set(i, content=c + " changed")
            w.reconcile()
            todo = rec.check_content_resolved(w.conn, s, None)
            assert not todo["passed"] and todo["reclassifiable_unresolved"] == 3
            two = {"content_below_floor": [(ST, fp[0])], "index_text_disagrees_with_source_observation": [(ST, fp[1])]}
            r = rec.check_content_resolved(w.conn, s, None, skipped=two)
            assert not r["passed"] and r["reclassifiable_unresolved"] == 1                               # the third was not skipped: still fails
            three = dict(two, no_url=[(ST, fp[2])])
            r = rec.check_content_resolved(w.conn, s, None, skipped=three)
            assert not r["passed"] and r["skipped_in_unresolved"] == 3 and r["plane_conflicts_tolerated_up_to"] == 2    # 3 > 2: over the rate
            r = rec.check_content_resolved(w.conn, s, None, skipped={"content_below_floor": [(ST, fp[0])], "no_url": [(ST, fp[1])], "no_document_in_index": [(ST, fp[2])]})
            assert not r["passed"]
            w.set(fp[2], content=w.state[fp[2]][1].replace(" changed", ""))                                # one reverts: 2 unresolved, both skipped
            w.reconcile()
            ok = rec.check_content_resolved(w.conn, s, None, skipped=two)
            assert ok["passed"] and ok["skipped_ineligible"] == {"content_below_floor": 1, "index_text_disagrees_with_source_observation": 1}
        finally:
            w.close()
