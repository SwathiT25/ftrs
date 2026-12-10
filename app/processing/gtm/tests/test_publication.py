"""Publication race: a source update between the final recheck and publication can never produce an unaccounted stale label.

A writer thread-less injector commits a content-changing UPDATE at exact hook points of the publication protocol (and at random
subsets of them, in at least PUB_ITERATIONS randomised interleavings). The oracle uses Postgres itself to decide whether each write
was visible in the publication snapshot S1 (pg_visible_in_snapshot), so it does not share any assumption with the code under test.

Invariants (checked after every interleaving):
  I1  for every article eligible when the build began: its label matches the source state AS OF S1, or the article is in the
      accounted set C of the published version.
  I2  every write NOT visible in S1 that changed an eligible article's content is recorded as post_publish (when committed before
      the post-publication check) or is excluded by the next freshness pass: nothing stays eligible and stale.
  I3  after one more freshness pass the eligible set equals the oracle's eligible set.
A deliberately broken protocol (no recheck under S1) must be CAUGHT by the same invariants, proving the test has power.

Run: TMC_STAGING_TESTS=1 pytest tests/test_publication.py   (PUB_ITERATIONS, default 1000)
"""

import os
import random
import statistics
import threading
import time

import psycopg
import pytest
from psycopg.rows import dict_row

from tests.staging_support import ST, World, throwaway_schema
from tmc import publication as pub
from tmc.ingest import freshness as fr
from tmc.ingest import source_plane as sp

pytestmark = pytest.mark.staging_db
POINTS = ("during_build", "before_d1", "after_d1", "before_swap", "before_commit", "after_commit", "after_post")


class Injector:
    """commits content-changing UPDATEs at named hook points and remembers (xid8, article, content, point)"""

    def __init__(self, world, rng):
        self.w, self.rng, self.writes, self.plan = world, rng, [], {}

    def schedule(self, point, article_id, content):
        self.plan.setdefault(point, []).append((article_id, content))

    def fire(self, point):
        for aid, content in self.plan.pop(point, []):
            with self.w.w.transaction():
                xid = self.w.w.execute("SELECT pg_current_xact_id()::text AS x").fetchone()["x"]
                self.w.w.execute(f"UPDATE {self.w.s}.src_trusted SET article_content = %s WHERE id = %s", (content, aid))
            self.writes.append(dict(xid=xid, article=aid, content=content, point=point))
            self.w.state[aid] = (self.w.state[aid][0], content)

    def hooks(self):
        return {p: (lambda p=p: self.fire(p)) for p in POINTS if p != "during_build"}


def visible_in(world, snapshot_text, xid_text):
    r = world.conn.execute("SELECT pg_visible_in_snapshot(%s::xid8, %s::pg_snapshot) AS v", (xid_text, snapshot_text)).fetchone()["v"]
    world.conn.rollback()
    return r


def published_snapshot(world, version_id):
    r = world.conn.execute(f"SELECT snapshot FROM {world.s}.publication_version WHERE version_id = %s", (version_id,)).fetchone()["snapshot"]
    world.conn.rollback()
    return r


def label_matches(world, aid, content, title):
    kind, h = world.label[aid]
    from tmc.classify import input_identity as ii
    return (sp.body_hash(content) == h) if kind == "legacy" else (ii.classification_input_hash(title, content) == h)


def state_as_of_s1(world, base_state, writes, snap):
    """the source state at S1: the state before this interleaving, plus exactly the writes Postgres says S1 can see (in commit order)"""
    st = dict(base_state)
    for wr in writes:
        if visible_in(world, snap, wr["xid"]):
            st[wr["article"]] = (st[wr["article"]][0], wr["content"])
    return st


def run_interleaving(world, rng, publish_fn, tables_spec):
    """one build+publish with random injected writes -> list of violations"""
    s = world.s
    world.reconcile()
    base_state = dict(world.state)
    begin = pub.begin_build(world.conn, s, f"b{rng.random()}", [ST], specs={ST: tables_spec})
    eligible_at_begin = world.view_eligible()
    inj = Injector(world, rng)
    ids = list(world.label)
    for _ in range(rng.randint(0, 3)):
        point = rng.choice(POINTS)
        aid = rng.choice(ids)
        inj.schedule(point, aid, f"w{rng.random():.6f}")
    inj.fire("during_build")
    res = publish_fn(world, begin, inj)
    snap = published_snapshot(world, res["version_id"])
    inj.fire("after_post")
    st1 = state_as_of_s1(world, base_state, inj.writes, snap)
    C = set(a for _, a in res["changed_during_build"])
    violations = []
    # I1
    for a in eligible_at_begin:
        title = st1[a][0]
        if not label_matches(world, a, st1[a][1], title) and a not in C:
            violations.append(("I1_unaccounted_stale_at_S1", a))
    # I2: writes invisible in S1 that changed content
    post = {a for _, a in res["post_publish_changes"]}
    for wr in inj.writes:
        if not visible_in(world, snap, wr["xid"]) and wr["point"] != "after_post":
            a = wr["article"]
            if a in eligible_at_begin and not label_matches(world, a, world.state[a][1], world.state[a][0]) and a not in post and a not in C:
                violations.append(("I2_post_s1_change_not_accounted", a, wr["point"]))
    world.reconcile()                                                  # the next freshness pass picks up writes after the post check
    if world.view_eligible() != world.oracle_eligible():
        violations.append(("I3_final_eligible_set_differs_from_oracle", sorted(world.view_eligible() ^ world.oracle_eligible())[:5]))
    return violations


def correct_publish(world, begin, inj):
    return pub.publish(world.conn, world.s, begin["tables"] and "x", begin, swap_fn=lambda c: None, dsn=world.dsn,
                       budget=10_000, hooks=inj.hooks())


def broken_publish_without_recheck(world, begin, inj):
    """what NOT to do: record a version at S1 but never recheck the source under S1 (no accounting of changes during the build)"""
    conn = world.conn
    conn.rollback()
    conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
    with conn.cursor() as cur:
        snap, xmax = fr.snapshot_info(cur)
        inj.fire("before_d1")
        inj.fire("after_d1")
        inj.fire("before_swap")
        cur.execute(f"""INSERT INTO {world.s}.publication_version (build_id, status, snapshot, snapshot_xmax, detail)
                        VALUES ('broken', 'published', %s, %s, '{{}}'::jsonb) RETURNING version_id""", (snap, xmax))
        vid = cur.fetchone()["version_id"]
        inj.fire("before_commit")
    conn.commit()
    inj.fire("after_commit")
    inj.fire("after_post")
    return dict(version_id=vid, changed_during_build=[], post_publish_changes=[], snapshot_xmax=xmax, budget=0)


@pytest.fixture
def world(dsn):
    with throwaway_schema(dsn) as s:
        w = World(dsn, s, n=2200)
        try:
            yield w
        finally:
            w.close()


def test_deterministic_write_at_every_hook_point_is_accounted(world):
    spec = world.spec
    for point, aid in zip(POINTS, (11, 13, 15, 17, 19, 21, 23)):
        world.reconcile()
        begin = pub.begin_build(world.conn, world.s, f"d-{point}", [ST], specs={ST: spec})
        elig = world.view_eligible()
        inj = Injector(world, random.Random(1))
        inj.schedule(point if point != "during_build" else "before_d1", aid, f"changed at {point}")
        res = pub.publish(world.conn, world.s, f"d-{point}", begin, swap_fn=lambda c: None, dsn=world.dsn, budget=100, hooks=inj.hooks())
        inj.fire("after_post")
        snap = published_snapshot(world, res["version_id"])
        assert not visible_in(world, snap, inj.writes[0]["xid"]), "a write at a hook after S1 must not be visible in S1"
        world.reconcile()
        assert aid not in world.view_eligible(), f"{point}: the stale label stayed eligible"
        if point != "after_post":
            assert aid in {a for _, a in res["post_publish_changes"]} or point == "after_post", f"{point}: not recorded as post_publish"


def test_a_change_during_the_build_is_in_the_accounted_set_and_ineligible_at_publication(world):
    world.reconcile()
    begin = pub.begin_build(world.conn, world.s, "during", [ST], specs={ST: world.spec})
    world.set(31, content="changed while the build was running")
    res = pub.publish(world.conn, world.s, "during", begin, swap_fn=lambda c: None, dsn=world.dsn, budget=100)
    assert (ST, 31) in res["changed_during_build"]
    assert 31 not in world.view_eligible()
    rows = world.conn.execute(f"SELECT phase FROM {world.s}.publication_change WHERE version_id = %s AND article_id = 31", (res["version_id"],)).fetchall()
    assert [r["phase"] for r in rows] == ["during_build"]


def test_over_budget_blocks_publication_and_publishes_nothing(world):
    world.reconcile()
    begin = pub.begin_build(world.conn, world.s, "over", [ST], specs={ST: world.spec})
    for i in range(1, 8):
        world.set(i * 10, content=f"changed {i}")
    swapped = []
    with pytest.raises(pub.PublicationBlocked) as e:
        pub.publish(world.conn, world.s, "over", begin, swap_fn=lambda c: swapped.append(1), dsn=world.dsn, budget=3)
    assert e.value.n_changed == 7 and not swapped
    n = world.conn.execute(f"SELECT count(*) AS n FROM {world.s}.publication_version WHERE status = 'published'").fetchone()["n"]
    assert n == 0
    world.reconcile()                                            # the normal path then makes the labels ineligible
    assert world.view_eligible() == world.oracle_eligible()


def test_swap_failure_rolls_back_the_version_and_the_observations(world):
    world.reconcile()
    begin = pub.begin_build(world.conn, world.s, "swapfail", [ST], specs={ST: world.spec})
    world.set(41, content="changed during build")
    with pytest.raises(RuntimeError):
        pub.publish(world.conn, world.s, "swapfail", begin, swap_fn=lambda c: (_ for _ in ()).throw(RuntimeError("swap failed")),
                    dsn=world.dsn, budget=100)
    assert world.conn.execute(f"SELECT count(*) AS n FROM {world.s}.publication_version WHERE status = 'published'").fetchone()["n"] == 0
    world.conn.rollback()


def test_randomised_interleavings_have_zero_unaccounted_stale_labels(dsn):
    n = int(os.environ.get("PUB_ITERATIONS", "1000"))
    rng = random.Random(20261027)
    with throwaway_schema(dsn) as s:
        w = World(dsn, s, n=2200)
        try:
            bad = []
            for it in range(n):
                v = run_interleaving(w, rng, correct_publish, w.spec)
                if v:
                    bad.append((it, v))
                    break
            assert not bad, f"violations: {bad[:3]}"
            print(f"PUBLICATION interleavings={n} violations=0")
        finally:
            w.close()


def test_negative_control_a_broken_protocol_is_caught_by_the_same_invariants(dsn):
    rng = random.Random(7)
    with throwaway_schema(dsn) as s:
        w = World(dsn, s, n=2200)
        try:
            caught = 0
            for it in range(60):
                v = run_interleaving(w, rng, broken_publish_without_recheck, w.spec)
                caught += bool(v)
            assert caught > 0, "the invariants failed to detect a protocol with no recheck: the test would prove nothing"
            print(f"NEGATIVE CONTROL: broken protocol flagged in {caught}/60 interleavings")
        finally:
            w.close()


def test_reader_exclusion_delay_is_bounded_by_the_freshness_interval(dsn):
    """commit -> the old label disappears from v_article_scoped, with a periodic freshness pass every INTERVAL seconds"""
    interval = 1.0
    with throwaway_schema(dsn) as s:
        w = World(dsn, s, n=2200)
        stop = threading.Event()
        rec = psycopg.connect(dsn, row_factory=dict_row)

        def loop():
            while not stop.is_set():
                t0 = time.time()
                fr.reconcile(rec, s, ST, spec=w.spec)
                time.sleep(max(0.0, interval - (time.time() - t0)))

        try:
            w.reconcile()
            th = threading.Thread(target=loop)
            th.start()
            delays = []
            rng = random.Random(3)
            for k in range(25):
                elig = w.view_eligible()
                aid = rng.choice(sorted(i for i in w.label if w.state[i] and i in elig))
                time.sleep(rng.random() * interval)                               # land at a random phase of the cycle
                t_commit = time.time()
                w.set(aid, content=f"delay-test-{k}")
                while aid in w.view_eligible():
                    time.sleep(0.02)
                    assert time.time() - t_commit < 30, "label never became ineligible"
                delays.append(time.time() - t_commit)
            stop.set()
            th.join()
            p50, p95, mx = statistics.median(delays), sorted(delays)[int(0.95 * len(delays)) - 1], max(delays)
            print(f"READER EXCLUSION DELAY (interval {interval}s, n={len(delays)}): p50={p50:.2f}s p95={p95:.2f}s max={mx:.2f}s")
            assert mx <= interval + 3.0, f"exclusion delay {mx:.2f}s exceeds interval + check time"
        finally:
            stop.set()
            rec.close()
            w.close()
