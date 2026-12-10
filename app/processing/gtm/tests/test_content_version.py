"""The eligibility view under every sequence that matters: change, revert, repeated change, failure, configuration change, revision ranking, and a
randomised property test against an independent oracle. Also: a fully covered, stable population that still contains a stale label must fail
the validity gate (coverage is not validity)."""

import random

import pytest
from psycopg.types.json import Jsonb

from tests.staging_support import MODEL, ST, World, register_config, throwaway_schema
from tmc import recovery as rec
from tmc import resolve
from tmc.classify import input_identity as ii
from tmc.ingest import source_plane as sp

pytestmark = pytest.mark.staging_db
C1, C2 = "cfg-test", "cfg-two"


@pytest.fixture
def world(dsn):
    with throwaway_schema(dsn) as s:
        w = World(dsn, s, n=200, config_id=C1)
        w.reconcile()
        try:
            yield w
        finally:
            w.close()


def set_role(w, cid, role):
    w.conn.execute(f"INSERT INTO {w.s}.inference_config (config_id, model_version, spec) VALUES (%s, %s, '{{}}'::jsonb) ON CONFLICT DO NOTHING", (cid, MODEL))
    w.conn.execute(f"INSERT INTO {w.s}.inference_config_state (model_version, config_id, role, decided_by) VALUES (%s, %s, %s, 't')", (MODEL, cid, role))
    w.conn.commit()


def add_revision(w, aid, title, content, cid, seq=0):
    row = w.conn.execute(f"SELECT * FROM {w.s}.article_label WHERE source_table = %s AND article_id = %s", (ST, aid)).fetchone()
    row.update(classification_input_hash=ii.classification_input_hash(title, content), inference_config_id=cid, embedding_provenance=Jsonb({}),
               embedding_source="8192_fallback", top3=Jsonb(row["top3"]), content_hash=sp.body_hash(content), classified_at=f"2026-10-2{seq}T00:00:00+00:00")
    cols = list(row)
    w.conn.execute(f"INSERT INTO {w.s}.article_label_revision ({','.join(cols)}) VALUES ({','.join(['%s'] * len(cols))}) ON CONFLICT DO NOTHING", list(row.values()))
    w.conn.commit()


def current(w, aid):
    rows = w.conn.execute(f"SELECT label_source, validity, inference_config_id, classification_input_hash FROM {w.s}.v_article_label_current WHERE article_id = %s", (aid,)).fetchall()
    w.conn.rollback()
    return rows


def change(w, aid, title=None, content=None):
    w.set(aid, title=title, content=content)
    w.reconcile()


FP, LEG = 2, 3             # World: even ids carry a fingerprint, odd ids are legacy


def test_fingerprinted_A_to_B_with_a_revision_serves_only_the_revision(world):
    t, c = world.state[FP]
    change(world, FP, content=c + " B")
    assert current(world, FP) == []                                             # B observed, nothing matches yet: no fallback to the old label
    add_revision(world, FP, t, c + " B", C1)
    rows = current(world, FP)
    assert [(r["label_source"], r["validity"]) for r in rows] == [("revision", "verified_current")]


def test_revert_to_A_serves_the_original_only_while_its_configuration_is_still_compatible(world):
    t, c = world.state[FP]
    change(world, FP, content=c + " B")
    add_revision(world, FP, t, c + " B", C1)
    change(world, FP, content=c)                                                # back to A
    assert [(r["label_source"], r["inference_config_id"]) for r in current(world, FP)] == [("base", C1)]
    set_role(world, C1, "retired")                                              # the configuration is retired: the original is no longer usable
    assert current(world, FP) == []
    set_role(world, C1, "compatible")                                           # explicitly made compatible again
    assert [r["label_source"] for r in current(world, FP)] == [("base")]


def test_revert_then_change_again_revives_the_revision_and_still_serves_exactly_one(world):
    t, c = world.state[FP]
    change(world, FP, content=c + " B")
    add_revision(world, FP, t, c + " B", C1)
    change(world, FP, content=c)
    change(world, FP, content=c + " B")
    assert [r["label_source"] for r in current(world, FP)] == ["revision"]


def test_legacy_A_to_B_to_A_is_eligible_again_as_a_heuristic_never_as_verified(world):
    t, c = world.state[LEG]
    change(world, LEG, content=c + " B")
    assert current(world, LEG) == []
    change(world, LEG, content=c)
    assert [(r["label_source"], r["validity"]) for r in current(world, LEG)] == [("base", "legacy_heuristic")]


def test_a_changed_article_whose_encode_failed_has_no_eligible_label_and_stays_unresolved(world):
    t, c = world.state[FP]
    change(world, FP, content=c + " B")
    assert current(world, FP) == [] and (ST, FP) in resolve.unresolved_keys(world.conn, world.s)["reclassifiable"]


def test_a_changed_active_configuration_makes_the_old_label_ineligible_until_it_is_compatible(world):
    set_role(world, C2, "active")
    set_role(world, C1, "retired")
    assert current(world, FP) == []                                             # input equal, config no longer compatible
    assert [r["validity"] for r in world.conn.execute(f"SELECT validity FROM {world.s}.v_article_label_validity WHERE article_id = %s", (FP,)).fetchall()] == ["config_stale"]
    set_role(world, C1, "compatible")
    assert [r["label_source"] for r in current(world, FP)] == ["base"]


def test_the_same_input_reclassified_under_a_new_configuration_ranks_the_active_one_first(world):
    t, c = world.state[FP]
    change(world, FP, content=c + " B")
    add_revision(world, FP, t, c + " B", C1, seq=1)
    set_role(world, C2, "active")
    set_role(world, C1, "compatible")
    add_revision(world, FP, t, c + " B", C2, seq=2)
    rows = current(world, FP)
    assert [(r["label_source"], r["inference_config_id"]) for r in rows] == [("revision", C2)]            # C1 stays as history, exactly one is served
    assert world.conn.execute(f"SELECT count(*) AS n FROM {world.s}.article_label_revision WHERE article_id = %s", (FP,)).fetchone()["n"] == 2


def test_two_revisions_for_different_inputs_only_the_current_one_is_eligible(world):
    t, c = world.state[FP]
    change(world, FP, content=c + " B")
    add_revision(world, FP, t, c + " B", C1)
    change(world, FP, content=c + " C")
    add_revision(world, FP, t, c + " C", C1, seq=1)
    rows = current(world, FP)
    assert len(rows) == 1 and rows[0]["classification_input_hash"] == ii.classification_input_hash(t, c + " C")


def test_a_deleted_source_row_and_an_opensearch_conflict_both_remove_the_label(world):
    world.delete(FP)
    world.reconcile()
    assert current(world, FP) == []
    world.conn.execute(f"""INSERT INTO {world.s}.article_plane_state (source_table, article_id, status, checked_at) VALUES (%s, %s, 'conflict', now())""", (ST, LEG))
    world.conn.commit()
    assert current(world, LEG) == []


def test_property_random_histories_serve_at_most_one_label_and_always_the_oracle_choice(dsn):
    rng = random.Random(20261026)
    with throwaway_schema(dsn) as s:
        w = World(dsn, s, n=60, config_id=C1)
        try:
            w.reconcile()
            roles = {C1: "active", C2: None}
            variants = {i: [w.state[i][1], w.state[i][1] + " V1", w.state[i][1] + " V2"] for i in w.state}
            revs = {i: [] for i in w.state}                                       # (variant index, config, seq)
            seq = 0
            hist = []
            for step in range(300):
                i = rng.choice(list(w.state))
                op = rng.random()
                hist.append((step, i, round(op, 2)))
                if op < 0.45:
                    v = rng.randrange(3)
                    w.set(i, content=variants[i][v])
                    w.reconcile()
                elif op < 0.75:
                    v, cid = rng.randrange(1, 3), rng.choice([C1, C2])
                    if roles[cid] is None:
                        set_role(w, cid, "compatible")
                        roles[cid] = "compatible"
                    seq = (seq + 1) % 9
                    w.set(i, content=variants[i][v])                                 # a revision is only ever made for an observed input
                    w.reconcile()
                    add_revision(w, i, w.state[i][0], variants[i][v], cid, seq=seq)
                    if not any(x[0] == v and x[1] == cid for x in revs[i]):          # a repeat of the same (input, config) is a no-op insert
                        revs[i].append((v, cid, seq))
                elif op < 0.9:
                    cid = rng.choice([C1, C2])
                    new = rng.choice(["active", "compatible", "retired"])
                    if cid == C2 or new != "retired" or True:
                        set_role(w, cid, new)
                        roles[cid] = new
                got = {}
                for r in w.conn.execute(f"SELECT article_id, label_source, inference_config_id FROM {w.s}.v_article_label_current").fetchall():
                    assert r["article_id"] not in got, f"two eligible labels for article {r['article_id']} at step {step}"
                    got[r["article_id"]] = (r["label_source"], r["inference_config_id"])
                w.conn.rollback()
                ok = lambda cid: roles.get(cid) in ("active", "compatible")
                for a in w.state:
                    t, c = w.state[a]
                    cand = [("revision", cid) for (v, cid, _) in revs[a] if variants[a][v] == c and ok(cid)]
                    # rank: active configuration first, then latest classified_at (seq), then config id
                    best = None
                    for (v, cid, sq) in revs[a]:
                        if variants[a][v] == c and ok(cid):
                            key = (roles[cid] != "active", -sq, cid)
                            if best is None or key < best[0]:
                                best = (key, cid)
                    if best:
                        want = ("revision", best[1])
                    elif w.label[a][0] == "fp":
                        want = ("base", C1) if ii.classification_input_hash(t, c) == w.label[a][1] and ok(C1) else None
                    else:
                        want = ("base", None) if sp.body_hash(c) == w.label[a][1] else None
                    have = got.get(a)
                    if want is None:
                        assert have is None, f"article {a} step {step}: expected no eligible label, got {have}"
                    else:
                        assert have is not None and have[0] == want[0], f"article {a} step {step}: expected {want}, got {have}; roles={roles} revs={revs[a]} cur={c[-6:]!r} hist={hist[-6:]}"
                        if want[0] == "revision":
                            assert have[1] == want[1], f"article {a} step {step}: config {have[1]} != {want[1]}; roles={roles} revs={revs[a]}"
        finally:
            w.close()


def test_a_fully_covered_stable_population_that_still_holds_a_stale_label_fails_the_validity_gate(world):
    t, c = world.state[FP]
    change(world, FP, content=c + " B")
    fresh = rec.check_freshness(world.conn, world.s, [ST], specs={ST: world.spec})
    assert fresh["passed"], "coverage is complete and the population is stable: digests are current"
    valid = rec.check_content_resolved(world.conn, world.s, None)
    assert valid["passed"] is False and valid["reclassifiable_unresolved"] >= 1        # coverage is not validity
