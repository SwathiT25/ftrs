"""xmin freshness detector: operation-by-operation proof and a differential fuzz against an independent oracle.

staging_db tests COMMIT to a throwaway tmc_stage_* schema (dropped afterwards). Run:  TMC_STAGING_TESTS=1 pytest tests/test_freshness.py
FUZZ_OPS (default 100000) sets the number of random operations in the fuzz test.
"""

import os
import random
import threading
import time

import psycopg
import pytest
from psycopg.rows import dict_row

from tests.staging_support import ST, World, throwaway_schema
from tmc.ingest import freshness as fr
from tmc.ingest import source_plane as sp

pytestmark = pytest.mark.staging_db


@pytest.fixture
def world(dsn):
    with throwaway_schema(dsn) as s:
        w = World(dsn, s)
        try:
            yield w
        finally:
            w.close()


def test_baseline_pass_finds_nothing_and_stores_one_digest_per_window(world):
    r = world.reconcile()
    assert r["present_observations"] == 0 and r["missing_observations"] == 0
    assert r["windows_verified"] >= 3
    assert world.digest_changed() == []                          # nothing changed since the baseline
    assert world.view_eligible() == set(world.label) == world.oracle_eligible()


def test_content_update_makes_the_label_ineligible_immediately(world):
    world.reconcile()
    world.set(10, content="brand new body")
    r = world.reconcile()
    assert r["present_observations"] == 1
    assert 10 not in world.view_eligible() and world.view_eligible() == world.oracle_eligible()


def test_title_update_is_caught_for_fingerprinted_labels_but_not_for_legacy_labels(world):
    world.reconcile()
    world.set(20, title="new title")                              # 20: fingerprinted (even id)
    world.set(21, title="new title")                              # 21: legacy (no old title stored)
    r = world.reconcile()
    assert r["windows_changed"] >= 1 and r["present_observations"] == 1
    el = world.view_eligible()
    assert 20 not in el and 21 in el                              # the documented blind spot of legacy labels
    assert el == world.oracle_eligible()


def test_non_content_update_and_noop_update_flag_the_window_but_create_no_observation(world):
    world.reconcile()
    world.w.execute(f"UPDATE {world.s}.src_trusted SET other = 'changed' WHERE id = 30")
    world.w.execute(f"UPDATE {world.s}.src_trusted SET article_content = article_content WHERE id = 31")      # no-op update
    assert world.digest_changed(), "an UPDATE must change xmin/ctid even when no value changed"
    r = world.reconcile()
    assert r["windows_changed"] >= 1 and r["present_observations"] == 0
    assert world.view_eligible() == world.oracle_eligible() == set(world.label)


def test_update_then_rollback_is_invisible(world):
    world.reconcile()
    with pytest.raises(RuntimeError):
        with world.w.transaction():
            world.w.execute(f"UPDATE {world.s}.src_trusted SET article_content = 'tmp' WHERE id = 40")
            raise RuntimeError("rollback")
    assert world.digest_changed() == []


def test_row_lock_does_not_change_the_digest(world):
    world.reconcile()
    with world.w.transaction():
        world.w.execute(f"SELECT * FROM {world.s}.src_trusted WHERE id = 50 FOR UPDATE")
    assert world.digest_changed() == []                          # a lock sets xmax, not xmin: correctly not a change


def test_update_back_to_the_original_is_flagged_but_needs_no_observation(world):
    world.reconcile()
    world.set(60, content="temporary")
    world.set(60, content=world.orig[60][1])
    assert world.digest_changed()
    r = world.reconcile()
    assert r["present_observations"] == 0 and world.view_eligible() == set(world.label)


def test_change_then_revert_between_passes_restores_eligibility(world):
    world.reconcile()
    world.set(70, content="changed")
    world.reconcile()
    assert 70 not in world.view_eligible()
    world.set(70, content=world.orig[70][1])
    r = world.reconcile()
    assert r["present_observations"] == 1                         # the revert is itself an observation
    assert world.view_eligible() == set(world.label) == world.oracle_eligible()


def test_delete_becomes_source_missing_and_undelete_restores(world):
    world.reconcile()
    world.delete(80)
    r = world.reconcile()
    assert r["missing_observations"] == 1 and 80 not in world.view_eligible()
    world.undelete(80, *world.orig[80])
    world.reconcile()
    assert 80 in world.view_eligible() and world.view_eligible() == world.oracle_eligible()


def test_insert_of_an_unlabelled_row_changes_nothing(world):
    world.reconcile()
    world.w.execute(f"INSERT INTO {world.s}.src_trusted (id, article_title, article_content) VALUES (99999, 't', 'c')")
    assert world.digest_changed() == []


def test_in_flight_uncommitted_update_is_invisible_until_commit(world):
    world.reconcile()
    other = psycopg.connect(world.dsn, row_factory=dict_row)
    try:
        other.execute(f"UPDATE {world.s}.src_trusted SET article_content = 'in flight' WHERE id = 90")
        r = world.reconcile()
        assert r["present_observations"] == 0 and 90 in world.view_eligible()
        other.commit()
        world.state[90] = (world.state[90][0], "in flight")
        r = world.reconcile()
        assert r["present_observations"] == 1 and 90 not in world.view_eligible()
    finally:
        other.close()


def test_vacuum_freeze_vacuum_full_cluster_and_rewrite_never_hide_a_change(world):
    world.reconcile()
    xmin_before = world.w.execute(f"SELECT xmin::text AS x FROM {world.s}.src_trusted WHERE id = 100").fetchone()["x"]
    world.w.execute(f"VACUUM (FREEZE) {world.s}.src_trusted")
    xmin_after = world.w.execute(f"SELECT xmin::text AS x FROM {world.s}.src_trusted WHERE id = 100").fetchone()["x"]
    r = world.reconcile()
    assert r["present_observations"] == 0 and world.view_eligible() == set(world.label)
    world.w.execute(f"VACUUM FULL {world.s}.src_trusted")
    world.w.execute(f"CLUSTER {world.s}.src_trusted USING src_trusted_pkey")
    r = world.reconcile()
    assert r["present_observations"] == 0
    world.set(110, content="after maintenance")                   # a real change after every maintenance operation is still caught
    world.reconcile()
    assert 110 not in world.view_eligible() and world.view_eligible() == world.oracle_eligible()
    print(f"xmin of id 100 before/after VACUUM FREEZE: {xmin_before} -> {xmin_after}")


def test_table_rewrite_and_restore_flag_everything_but_miss_nothing(world):
    world.reconcile()
    world.w.execute(f"CREATE TABLE {world.s}.copy AS SELECT * FROM {world.s}.src_trusted")
    world.w.execute(f"ALTER TABLE {world.s}.copy ADD PRIMARY KEY (id)")
    world.w.execute(f"DROP TABLE {world.s}.src_trusted")
    world.w.execute(f"ALTER TABLE {world.s}.copy RENAME TO src_trusted")
    assert len(world.digest_changed()) >= 3                       # every window looks new after a restore
    r = world.reconcile()
    assert r["present_observations"] == 0 and world.view_eligible() == set(world.label)


def test_xid_advance_guard_forces_a_full_rehash(world, monkeypatch):
    world.reconcile()
    monkeypatch.setattr(fr, "XID_ADVANCE_LIMIT", 0)               # every stored digest is "too old to trust"
    world.set(120, content="changed while the guard is forced")
    r = world.reconcile()
    assert r["xid_guard_forced"] >= 3 and r["windows_changed"] >= 3 and r["present_observations"] == 1


def test_concurrent_writer_during_reconcile_loses_nothing(world):
    world.reconcile()
    stop = threading.Event()
    rng = random.Random(5)
    written = []

    def writer():
        c = psycopg.connect(world.dsn, autocommit=True, row_factory=dict_row)
        i = 0
        while not stop.is_set() and i < 150:
            k = rng.randint(1, 4200)
            c.execute(f"UPDATE {world.s}.src_trusted SET article_content = %s WHERE id = %s", (f"concurrent {i}", k))
            written.append((k, f"concurrent {i}"))
            i += 1
            time.sleep(0.002)
        c.close()

    th = threading.Thread(target=writer)
    th.start()
    for _ in range(3):
        world.reconcile()
    stop.set()
    th.join()
    for k, c in written:                                          # later writes win, as in the table
        world.state[k] = (world.state[k][0], c)
    world.reconcile()                                             # quiet pass picks up anything after the last snapshot
    world.reconcile()
    assert world.view_eligible() == world.oracle_eligible()


def test_fuzz_zero_missed_changes_over_many_random_operations(dsn):
    n_ops = int(os.environ.get("FUZZ_OPS", "100000"))
    rng = random.Random(20261026)
    with throwaway_schema(dsn) as s:
        w = World(dsn, s, n=4200)
        try:
            w.reconcile()
            ids = list(range(1, 4201))
            counts = {}
            checked = misses = 0
            for op_no in range(1, n_ops + 1):
                i = rng.choice(ids)
                r = rng.random()
                if w.state[i] is None:
                    op = "undelete"
                    t, c = w.orig[i]
                    w.undelete(i, t, c if rng.random() < 0.5 else c + " (edited while deleted)")
                elif r < 0.22:
                    op = "content"
                    w.set(i, content=f"c{op_no}")
                elif r < 0.34:
                    op = "title"
                    w.set(i, title=f"t{op_no}")
                elif r < 0.46:
                    op = "other"
                    w.w.execute(f"UPDATE {s}.src_trusted SET other = %s WHERE id = %s", (str(op_no), i))
                elif r < 0.56:
                    op = "noop"
                    w.w.execute(f"UPDATE {s}.src_trusted SET article_title = article_title WHERE id = %s", (i,))
                elif r < 0.68:
                    op = "revert"
                    w.set(i, title=w.orig[i][0], content=w.orig[i][1])
                elif r < 0.74:
                    op = "ws_only"                                  # whitespace-only change: body hash identical, tokens identical
                    t, c = w.state[i]
                    w.set(i, content=c.replace(" ", "  ", 1))
                elif r < 0.80:
                    op = "delete"
                    w.delete(i)
                elif r < 0.88:
                    op = "rollback"
                    try:
                        with w.w.transaction():
                            w.w.execute(f"UPDATE {s}.src_trusted SET article_content = 'rolled back' WHERE id = %s", (i,))
                            raise RuntimeError
                    except RuntimeError:
                        pass
                elif r < 0.93:
                    op = "lock"
                    with w.w.transaction():
                        w.w.execute(f"SELECT 1 FROM {s}.src_trusted WHERE id = %s FOR UPDATE", (i,))
                elif r < 0.95:
                    op = "insert_new"
                    nid = 100000 + op_no
                    w.w.execute(f"INSERT INTO {s}.src_trusted (id, article_title, article_content) VALUES (%s, 'n', 'n')", (nid,))
                elif r < 0.9955:
                    op = "none"
                elif r < 0.9975:
                    op = "vacuum_freeze"
                    w.w.execute(f"VACUUM (FREEZE) {s}.src_trusted")
                elif r < 0.9988:
                    op = "vacuum_full"
                    w.w.execute(f"VACUUM FULL {s}.src_trusted")
                else:
                    op = "cluster"
                    w.w.execute(f"CLUSTER {s}.src_trusted USING src_trusted_pkey")
                counts[op] = counts.get(op, 0) + 1
                if op_no % 250 == 0 or op_no == n_ops:
                    w.reconcile()
                    checked += 1
                    got, want = w.view_eligible(), w.oracle_eligible()
                    if got != want:
                        misses += len(got ^ want)
                        pytest.fail(f"after op {op_no}: detector/view disagree with the oracle on {sorted(got ^ want)[:10]} "
                                    f"(missed={sorted(want - got)[:5]}, wrongly eligible={sorted(got - want)[:5]})")
            w.reconcile()
            w.reconcile()
            assert w.view_eligible() == w.oracle_eligible()
            assert sum(counts.values()) == n_ops and misses == 0
            print(f"FUZZ ops={n_ops} reconcile_checks={checked} misses={misses} op_mix={counts}")
        finally:
            w.close()
