"""Resolution: changed input -> fresh encode of the CURRENT text -> revision label, fail closed, idempotent, never overwriting history."""

import numpy as np
import pytest

from tests.staging_support import ST, World, throwaway_schema
from tests.test_plane_parity import FakeOS
from tmc import resolve
from tmc.classify import embed
from tmc.classify import input_identity as ii
from tmc.ingest import source_plane as sp

pytestmark = pytest.mark.staging_db
ENC = dict(model_id="BAAI/bge-m3", revision="r" * 40, weights=dict(file="pytorch_model.bin", sha256="a" * 64))


SPEC = ii.inference_spec({"heads/x": "1" * 64}, encoder=ENC)
CID = ii.inference_config_id(SPEC)


class FakeEncoder:
    """deterministic unit vectors from the text; counts what it was asked to encode"""
    identity = ENC

    def __init__(self, fail=False, nan_for=None):
        self.fail, self.nan_for, self.seen = fail, nan_for, []

    def encode(self, texts):
        if self.fail:
            raise RuntimeError("GPU out of memory")
        out = []
        for t in texts:
            self.seen.append(t)
            rng = np.random.default_rng(abs(hash(t)) % (2 ** 32))
            v = rng.normal(size=embed.EMBED_DIM).astype(np.float32)
            v /= np.linalg.norm(v)
            if self.nan_for and self.nan_for in t:
                v[:] = np.nan
            out.append(v)
        return np.stack(out)


def docs_for(world, poison=True):
    docs = []
    for i, st in world.state.items():
        if st is None:
            continue
        t, c = st
        d = dict(article_id=str(i), source_table=ST, url=f"http://x/{i}", title=t, content=c, content_hash=sp.body_hash(c),
                 ingested_at="2026-10-26T05:30:00+00:00", published_at=None, ingest_version="1.2.0", embedding_model="bge-m3",
                 embedding_truncated=False, _index="full-articles-000002")
        if poison:
            d["embedding"] = [float("nan")] * embed.EMBED_DIM            # a poisoned stored vector: must never be read
        docs.append(d)
    return docs


@pytest.fixture
def world(dsn):
    with throwaway_schema(dsn) as s:
        w = World(dsn, s, n=300, pad=" " + "padding to pass the content floor " * 12, config_id=CID)
        w.reconcile()
        try:
            yield w
        finally:
            w.close()


def make_changed(world, ids):
    for i in ids:
        world.set(i, content=world.state[i][1] + " EDITED")
    world.reconcile()


@pytest.fixture(scope="module")
def heads():
    from tmc.classify.a0_model import A0Ensemble
    return A0Ensemble()


def run_reclassify(world, keys, heads, encoder, docs=None):
    # the fake index text must satisfy the content floor but keep the same collapsed hash as the source: build docs from source state
    docs = docs if docs is not None else docs_for(world)
    # the reclassifier recomputes the input hash from the INDEX text; the source observation hashes the PG text. Make the PG rows carry the same padding.
    return resolve.reclassify(world.conn, world.s, keys, FakeOS(docs), "idx", encoder=encoder, model=heads,
                              spec=SPEC, min_chars=50)


def test_changed_articles_get_revision_labels_from_a_fresh_encode_and_the_stored_vector_is_never_read(world, heads):
    world.reconcile()
    keys = [(ST, 10), (ST, 11)]                                       # 10 fingerprinted, 11 legacy
    make_changed(world, [10, 11])
    assert {10, 11}.isdisjoint(world.view_eligible())
    assert sorted(resolve.unresolved_keys(world.conn, world.s)["reclassifiable"]) == keys
    enc = FakeEncoder()
    rep = run_reclassify(world, keys, heads, enc)
    world.conn.commit()
    assert rep["inserted"] == 2 and not rep["skipped"]
    assert len(enc.seen) == 2, "exactly the changed documents were encoded, fresh"
    rows = world.conn.execute(f"""SELECT article_id, embedding_source, classification_input_hash, inference_config_id, embedding_provenance,
                                          label_source, validity FROM {world.s}.v_article_label_current WHERE article_id IN (10, 11)
                                   ORDER BY article_id""").fetchall()
    assert [r["label_source"] for r in rows] == ["revision", "revision"] and {r["validity"] for r in rows} == {"verified_current"}
    assert all(r["embedding_source"] == "8192_fallback" and r["embedding_provenance"]["encoder"]["revision"] == "r" * 40 for r in rows)
    assert resolve.unresolved_keys(world.conn, world.s) == dict(reclassifiable=[], blocked={})
    one = world.conn.execute(f"SELECT count(*) AS n FROM (SELECT 1 FROM {world.s}.v_article_label_current GROUP BY source_table, article_id, model_version HAVING count(*) > 1) x").fetchone()["n"]
    assert one == 0


def test_history_is_preserved_the_old_label_stays_in_the_base_table_but_is_not_eligible(world, heads):
    world.reconcile()
    make_changed(world, [12])
    base_before = world.conn.execute(f"SELECT category_id FROM {world.s}.article_label WHERE article_id = 12").fetchone()["category_id"]
    run_reclassify(world, [(ST, 12)], heads, FakeEncoder())
    world.conn.commit()
    assert world.conn.execute(f"SELECT category_id FROM {world.s}.article_label WHERE article_id = 12").fetchone()["category_id"] == base_before
    allv = world.conn.execute(f"SELECT label_source, validity FROM {world.s}.v_article_label_validity WHERE article_id = 12 ORDER BY label_source").fetchall()
    assert [(r["label_source"], r["validity"]) for r in allv] == [("base", "stale"), ("revision", "verified_current")]


def test_encoder_failure_writes_no_label_and_the_article_stays_unresolved_then_a_retry_resolves_it(world, heads):
    world.reconcile()
    make_changed(world, [13])
    with pytest.raises(RuntimeError, match="GPU out of memory"):
        run_reclassify(world, [(ST, 13)], heads, FakeEncoder(fail=True))
    world.conn.rollback()
    assert world.conn.execute(f"SELECT count(*) AS n FROM {world.s}.article_label_revision").fetchone()["n"] == 0
    assert 13 not in world.view_eligible()                                              # no silent fallback to the old label
    assert resolve.unresolved_keys(world.conn, world.s)["reclassifiable"] == [(ST, 13)]
    run_reclassify(world, [(ST, 13)], heads, FakeEncoder())
    world.conn.commit()
    assert 13 in world.view_eligible()


def test_non_finite_encoder_output_is_skipped_per_article_without_blocking_the_others(world, heads):
    world.reconcile()
    make_changed(world, [14, 15])
    docs = docs_for(world)
    enc = FakeEncoder(nan_for="title 14")
    rep = run_reclassify(world, [(ST, 14), (ST, 15)], heads, enc, docs=docs)
    world.conn.commit()
    assert rep["inserted"] == 1 and rep["skipped"]["encoder_output_invalid"] == [(ST, 14)]
    el = world.view_eligible()
    assert 15 in el and 14 not in el


def test_text_below_the_content_floor_and_a_missing_document_are_not_classified(world, heads):
    world.reconcile()
    make_changed(world, [16, 17])
    docs = [d for d in docs_for(world) if d["article_id"] != "17"]
    next(d for d in docs if d["article_id"] == "16")["content"] = "short"
    rep = run_reclassify(world, [(ST, 16), (ST, 17)], heads, FakeEncoder(), docs=docs)
    assert rep["inserted"] == 0 and rep["skipped"]["content_below_floor"] == [(ST, 16)] and rep["skipped"]["no_document_in_index"] == [(ST, 17)]
    assert {16, 17}.isdisjoint(world.view_eligible())


def test_index_text_that_disagrees_with_the_source_observation_is_not_classified(world, heads):
    world.reconcile()
    make_changed(world, [18])
    docs = docs_for(world)
    next(d for d in docs if d["article_id"] == "18")["title"] = "an OpenSearch-only different title"
    rep = run_reclassify(world, [(ST, 18)], heads, FakeEncoder(), docs=docs)
    assert rep["inserted"] == 0 and rep["skipped"]["index_text_disagrees_with_source_observation"] == [(ST, 18)]


def test_retry_is_idempotent_no_duplicate_revision_rows(world, heads):
    world.reconcile()
    make_changed(world, [19])
    run_reclassify(world, [(ST, 19)], heads, FakeEncoder())
    world.conn.commit()
    rep2 = run_reclassify(world, [(ST, 19)], heads, FakeEncoder())
    world.conn.commit()
    assert rep2["inserted"] == 0
    assert world.conn.execute(f"SELECT count(*) AS n FROM {world.s}.article_label_revision WHERE article_id = 19").fetchone()["n"] == 1


def test_revert_restores_the_fingerprinted_original_and_retires_the_revision(world, heads):
    world.reconcile()
    original = world.state[20]
    make_changed(world, [20])
    run_reclassify(world, [(ST, 20)], heads, FakeEncoder())
    world.conn.commit()
    assert world.conn.execute(f"SELECT label_source FROM {world.s}.v_article_label_current WHERE article_id = 20").fetchone()["label_source"] == "revision"
    world.set(20, title=original[0], content=original[1])                      # revert the source
    world.reconcile()
    row = world.conn.execute(f"SELECT label_source, validity FROM {world.s}.v_article_label_current WHERE article_id = 20").fetchone()
    assert (row["label_source"], row["validity"]) == ("base", "verified_current")      # the revision no longer matches; the original does


def test_a_different_active_configuration_is_never_activated_implicitly(world, heads):
    world.reconcile()
    make_changed(world, [21])
    run_reclassify(world, [(ST, 21)], heads, FakeEncoder())
    world.conn.commit()
    other = ii.inference_spec({"heads/x": "2" * 64}, encoder=ENC)
    with pytest.raises(RuntimeError, match="explicit decision"):
        resolve.ensure_config(world.conn, world.s, other)
    world.conn.rollback()


def test_keys_to_refresh_returns_changed_articles_and_new_watermarks_with_dict_and_tuple_rows(world, heads):
    import psycopg
    world.reconcile()
    make_changed(world, [30, 31])
    for factory in (None, psycopg.rows.dict_row):
        with psycopg.connect(world.dsn, row_factory=factory) if factory else psycopg.connect(world.dsn) as c:
            keys, wms = resolve.keys_to_refresh(c, world.s)
            assert (ST, 30) in keys and (ST, 31) in keys and wms["events_refresh_obs_wm"] > 0
    with psycopg.connect(world.dsn) as c:
        resolve.save_refresh_wms(c, world.s, wms)
        c.commit()
        keys, _ = resolve.keys_to_refresh(c, world.s)
        assert (ST, 30) not in keys                                   # once refreshed, the same observations are not selected again
