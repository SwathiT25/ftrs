"""Plane parity: OpenSearch must mirror Postgres. A mismatch makes the label ineligible and NEVER falls back to treating it as valid."""

import pytest

from tests.staging_support import ST, World, throwaway_schema
from tmc.ingest import plane_parity as pp
from tmc.ingest import source_plane as sp

pytestmark = pytest.mark.staging_db
INDEX = "full-articles"


class FakeOS:
    def __init__(self, docs):
        self.docs = docs

    def search(self, index, request_timeout, body):
        filt = body["query"]["bool"]["filter"]
        st, ids = filt[0]["term"]["source_table"], set(filt[1]["terms"]["article_id"])
        hits = [{"_index": d["_index"], "_source": {k: v for k, v in d.items() if k != "_index"}}
                for d in self.docs if d["source_table"] == st and str(d["article_id"]) in ids]
        return {"hits": {"hits": hits}}


def mirror(world, index="full-articles-000002", stamp="2026-10-26T05:30:00+00:00", **over):
    docs = []
    for i, st in world.state.items():
        if st is None:
            continue
        t, c = st
        docs.append(dict(article_id=str(i), source_table=ST, content_hash=sp.body_hash(c), title=t, ingested_at=stamp,
                         ingest_version="1.2.0", embedding_model="bge-m3", embedding_truncated=False, _index=index))
    return docs


@pytest.fixture
def world(dsn):
    with throwaway_schema(dsn) as s:
        w = World(dsn, s, n=2200)
        w.reconcile()
        try:
            yield w
        finally:
            w.close()


def run(world, docs, **kw):
    return pp.run_parity(world.conn, world.s, ST, FakeOS(docs), INDEX, spec=world.spec, **kw)


def test_a_faithful_mirror_has_no_conflicts_and_writes_nothing(world):
    r = run(world, mirror(world))
    assert r["compared"] == 2200 and r["conflict"] == 0 and r["state_rows_written"] == 0 and pp.gate(r)["passed"]
    assert world.view_eligible() == set(world.label)


def test_opensearch_only_title_change_is_a_conflict_and_the_label_is_ineligible(world):
    docs = mirror(world)
    docs[5]["title"] = "an OpenSearch-only edit"
    r = run(world, docs)
    aid = int(docs[5]["article_id"])
    assert r["conflict"] == 1 and r["title_conflicts"] == 1 and r["state_rows_written"] == 1
    assert aid not in world.view_eligible()
    assert world.conn.execute(f"SELECT validity FROM {world.s}.v_article_label_validity WHERE article_id = %s", (aid,)).fetchone()["validity"] == "plane_conflict"


def test_opensearch_only_body_hash_change_is_a_conflict(world):
    docs = mirror(world)
    docs[7]["content_hash"] = "0" * 64
    r = run(world, docs)
    assert r["conflict"] == 1 and r["body_conflicts"] == 1 and int(docs[7]["article_id"]) not in world.view_eligible()


def test_postgres_ahead_of_opensearch_is_also_a_conflict(world):
    docs = mirror(world)
    world.set(9, content="postgres changed, opensearch not yet synced")
    r = run(world, docs)
    assert r["conflict"] >= 1 and 9 not in world.view_eligible()


def test_resolving_the_conflict_appends_an_ok_row_and_restores_eligibility(world):
    docs = mirror(world)
    docs[3]["title"] = "tmp"
    run(world, docs)
    aid = int(docs[3]["article_id"])
    assert aid not in world.view_eligible()
    fixed = mirror(world)
    r = run(world, fixed, checked_at=None)
    assert r["state_rows_written"] == 1 and aid in world.view_eligible()


def test_above_the_threshold_the_gate_fails_and_conflicting_labels_still_never_become_eligible(world):
    docs = mirror(world)
    for d in docs[:40]:
        d["title"] = d["title"] + " (os edit)"
    r = run(world, docs)
    g = pp.gate(r)
    assert not g["passed"] and r["conflict"] == 40 and r["conflict_rate"] > pp.MAX_CONFLICT_RATE
    conflicted = {int(d["article_id"]) for d in docs[:40]}
    assert conflicted.isdisjoint(world.view_eligible()), "a conflicting label became eligible: no fallback may ever do that"
    assert world.view_eligible() == set(world.label) - conflicted


def test_newest_copy_decides_when_an_article_has_two_copies(world):
    docs = mirror(world)
    old = dict(docs[0], _index="full-articles-000001", ingested_at="2026-08-01T00:00:00+00:00", title="old title", content_hash="f" * 64)
    r = run(world, docs + [old])
    assert r["multi_copy"] == 1 and r["conflict"] == 0
    docs2 = mirror(world)
    docs2[0]["title"] = "newest copy edited"
    older_ok = dict(docs[0], _index="full-articles-000001", ingested_at="2026-08-01T00:00:00+00:00")
    r = run(world, docs2 + [older_ok])
    assert r["conflict"] == 1


def test_whitespace_only_difference_between_planes_is_not_a_conflict(world):
    world.w.execute(f"UPDATE {world.s}.src_trusted SET article_title = 'title   2' WHERE id = 2")
    docs = mirror(world)
    docs[1]["title"] = "title 2"
    world.state[2] = ("title   2", world.state[2][1])
    assert run(world, docs)["conflict"] == 0


def test_missing_in_opensearch_is_counted_not_a_conflict_and_unvalidated_provenance_is_reported(world):
    docs = mirror(world)[:-3]
    docs[0]["ingest_version"] = "9.9.9"
    r = run(world, docs)
    assert r["missing_in_os"] == 3 and r["conflict"] == 0 and r["unvalidated_provenance"] == 1


def test_rolling_slices_cover_the_full_set_exactly_once(world):
    docs = mirror(world)
    seen = []
    for rem in range(7):
        r = run(world, docs, mod=7, rem=rem, record=False)
        seen.append(r["ids"])
    assert sum(seen) == 2200


def test_recheck_clears_a_conflict_once_the_index_has_resynced_and_keeps_a_persistent_one(world):
    """a conflict is usually sync lag: the source row changed after the writer's last sync of the index copy"""
    docs = mirror(world)
    docs[3]["content_hash"] = "0" * 64                               # lagging copy
    docs[9]["content_hash"] = "1" * 64                               # a copy that will stay wrong
    r = run(world, docs)
    a, b = int(docs[3]["article_id"]), int(docs[9]["article_id"])
    assert r["conflict"] == 2 and {a, b}.isdisjoint(world.view_eligible())
    healed = mirror(world)                                           # the writer re-syncs article a only
    healed[9]["content_hash"] = "1" * 64
    out = pp.recheck_conflicts(world.conn, world.s, ST, FakeOS(healed), INDEX, spec=world.spec)
    assert out == dict(checked=2, still_conflict=1, cleared=1)
    assert a in world.view_eligible() and b not in world.view_eligible()
    assert pp.recheck_conflicts(world.conn, world.s, ST, FakeOS(healed), INDEX, spec=world.spec)["checked"] == 1


def test_recheck_with_no_conflicts_does_nothing(world):
    assert pp.recheck_conflicts(world.conn, world.s, ST, FakeOS(mirror(world)), INDEX, spec=world.spec) == dict(checked=0, still_conflict=0, cleared=0)
