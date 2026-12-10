"""Tier-0 gate: defers without failing, never resumes because time passed, explicit signal blocks, completeness/anomalies only alert."""

from datetime import datetime, timedelta, timezone

import pytest

from tests.staging_support import throwaway_schema
from tmc.ingest import rewrite_watch as rw

pytestmark = pytest.mark.staging_db


class FakeClient:
    def __init__(self, buckets, count=187582, sample=None, ended_ago=0):
        self.buckets, self._count, self.sample, self.ended_ago = buckets, count, sample or [], ended_ago

    def search(self, index, body, request_timeout):
        if body.get("size"):                                                         # the content-change sample of re-stamped documents
            return {"hits": {"hits": [{"_source": d} for d in self.sample]}}
        idx = {}
        for (i, st), counts in self.buckets.items():
            idx.setdefault(i, {})[st] = counts
        base = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        base = base - timedelta(minutes=base.minute % 5) - timedelta(minutes=self.ended_ago)          # the LAST bucket starts `ended_ago` min before now
        return {"aggregations": {"idx": {"buckets": [
            {"key": i, "st": {"buckets": [
                {"key": st, "h": {"buckets": [{"key_as_string": (base - timedelta(minutes=5 * (len(cs) - 1 - k))).isoformat(), "doc_count": c} for k, c in enumerate(cs)]},
                 "mx": {"value_as_string": "2026-10-26T06:59:00Z"}} for st, cs in sts.items()]}} for i, sts in idx.items()]}}}

    def count(self, index, body):
        return {"count": self._count}


@pytest.fixture
def db(dsn):
    with throwaway_schema(dsn) as s:
        import psycopg
        from psycopg.rows import dict_row
        c = psycopg.connect(dsn, row_factory=dict_row)
        try:
            yield c, s
        finally:
            c.close()


QUIET = {("full-articles-000002", "scraped_articles_trusted"): [210, 0, 65, 0, 0, 436, 120]}
WAVE = {("full-articles-000002", "scraped_articles_trusted"): [0, 0, 20455, 31520, 40936, 39904, 19592]}


def test_an_active_wave_defers_and_a_quiet_index_proceeds(db):
    c, s = db
    assert rw.decide(c, s, FakeClient(WAVE), "i")["proceed"] is False
    assert rw.decide(c, s, FakeClient(QUIET), "i")["proceed"] is True


def test_the_threshold_looks_only_at_the_last_buckets(db):
    h = rw.histogram(FakeClient({("a", "t"): [30000, 20000, 100, 50, 10]}), "i")
    assert rw.evaluate(h)["active"] is False                                        # the wave ended three buckets ago
    h = rw.histogram(FakeClient({("a", "t"): [10, 20, 100, 5001, 10]}), "i")
    assert rw.evaluate(h)["active"] is True


def test_a_long_deferral_alerts_but_never_resumes_and_a_quiet_clock_alone_is_not_a_reason_to_run(db):
    c, s = db
    c.execute(f"INSERT INTO {s}.rewrite_gate_event (at, kind, detail) VALUES (%s, 'defer', '{{}}'::jsonb)", (datetime.now(timezone.utc) - timedelta(hours=7),))
    c.commit()
    d = rw.decide(c, s, FakeClient(WAVE), "i", alert_after_hours=6.0)
    assert d["proceed"] is False and d["alert"] is True and d["deferred_since"] is not None
    kinds = [r["kind"] for r in c.execute(f"SELECT kind FROM {s}.rewrite_gate_event ORDER BY seq").fetchall()]
    assert "alert" in kinds and "proceed" not in kinds


def test_deferral_is_not_a_failure_there_is_no_override_path_in_the_module():
    import inspect
    src = inspect.getsource(rw)
    assert "force" not in src.lower().replace("explicit", "") and "override" not in src.lower().replace("no timeout override", "").replace("no timeout that", "")


def test_an_explicit_incomplete_signal_blocks_even_when_the_index_is_quiet(db):
    c, s = db
    assert rw.decide(c, s, FakeClient(QUIET), "i", signal=dict(status="running"))["proceed"] is False
    assert rw.decide(c, s, FakeClient(QUIET), "i", signal=dict(status="complete", finished_at="2026-10-26T07:00:00Z"))["proceed"] is True
    assert rw.decide(c, s, FakeClient(QUIET), "i", signal=None)["proceed"] is True


def test_completeness_mismatch_and_anomalies_only_alert_they_never_block_or_authorize(db):
    c, s = db
    comp = rw.population_completeness(FakeClient(WAVE, count=150000), "i", ("full-articles-000002", "scraped_articles_trusted"), "2026-10-26T05:00:00Z", 187582)
    assert comp["alert"] is True and comp["complete"] is False
    hist = rw.histogram(FakeClient({("full-articles-000001", "scraped_articles_trusted"): [0, 0, 9000, 9000, 9000]}), "i")
    msgs = rw.anomalies(hist, known_partitions={("full-articles-000002", "scraped_articles_trusted")}, known_versions={"1.2.0"}, versions_seen=["1.3.0"])
    assert len(msgs) == 2
    assert rw.decide(c, s, FakeClient(QUIET), "i")["proceed"] is True               # quiet index: completeness/anomaly findings do not block


# ---------------------------------------------------------------- option B: a wave that only RE-STAMPS does not defer; a content rewrite does
from tests.staging_support import ST, World
from tmc.ingest import source_plane as sp


def _sample(world, n, changed):
    """n re-stamped documents of labelled articles; the first `changed` carry content that differs from the label"""
    docs = []
    for k, (aid, (t, c)) in enumerate(list(world.state.items())[:n]):
        docs.append(dict(source_table=ST, article_id=str(aid), content_hash=("0" * 64) if k < changed else sp.body_hash(c)))
    return docs


@pytest.fixture
def w(dsn):
    with throwaway_schema(dsn) as s:
        world = World(dsn, s, n=300)
        world.reconcile()
        try:
            yield world
        finally:
            world.close()


def test_a_restamp_only_wave_proceeds_and_records_the_measured_share(w):
    d = rw.decide(w.conn, w.s, FakeClient(WAVE, sample=_sample(w, 200, 2)), "i")
    assert d["proceed"] is True and d["content"]["labelled"] == 200 and d["content"]["changed"] == 2 and "re-stamp only" in d["reason"]
    ev = w.conn.execute(f"SELECT kind, detail FROM {w.s}.rewrite_gate_event ORDER BY seq").fetchall()
    assert [e["kind"] for e in ev] == ["proceed"] and ev[0]["detail"]["content"]["changed"] == 2


def test_a_content_rewrite_wave_defers(w):
    d = rw.decide(w.conn, w.s, FakeClient(WAVE, sample=_sample(w, 200, 120)), "i")
    assert d["proceed"] is False and "CONTENT rewrite" in d["reason"] and d["content"]["share"] == 0.6


def test_the_defer_boundary_is_half_of_the_sampled_documents(w):
    assert rw.decide(w.conn, w.s, FakeClient(WAVE, sample=_sample(w, 200, 99)), "i")["proceed"] is True
    assert rw.decide(w.conn, w.s, FakeClient(WAVE, sample=_sample(w, 200, 100)), "i")["proceed"] is False


def test_more_changed_content_than_run_1499_alerts_but_still_proceeds(w):
    d = rw.decide(w.conn, w.s, FakeClient(WAVE, sample=_sample(w, 200, 40)), "i")             # 20%
    assert d["proceed"] is True
    kinds = [r["kind"] for r in w.conn.execute(f"SELECT kind FROM {w.s}.rewrite_gate_event ORDER BY seq").fetchall()]
    assert kinds == ["proceed", "alert"]


def test_a_wave_of_new_documents_with_almost_no_labels_proceeds(w):
    new_docs = [dict(source_table=ST, article_id=str(10_000_000 + i), content_hash="a" * 64) for i in range(300)] + _sample(w, 10, 0)
    d = rw.decide(w.conn, w.s, FakeClient(WAVE, sample=new_docs), "i")
    assert d["proceed"] is True and d["content"]["labelled"] == 10 and "mostly new documents" in d["reason"]


def test_an_unsampleable_wave_stays_deferred_and_a_signal_still_blocks_a_restamp_wave(w):
    assert rw.decide(w.conn, w.s, FakeClient(WAVE, sample=[]), "i")["proceed"] is False
    assert rw.decide(w.conn, w.s, FakeClient(WAVE, sample=_sample(w, 200, 0)), "i", signal=dict(status="running"))["proceed"] is False


def test_content_check_can_be_turned_off_and_then_the_old_strict_behaviour_applies(w):
    assert rw.decide(w.conn, w.s, FakeClient(WAVE, sample=_sample(w, 200, 0)), "i", content_check=False)["proceed"] is False


# ---------------------------------------------------------------- the activity window is judged by the CLOCK, not by the last buckets of the response
def test_a_wave_that_ended_long_ago_is_quiet_even_though_its_buckets_are_the_last_ones_returned(db):
    """regression: date_histogram returns no bucket for an empty period, so 'the last 3 buckets' of the response were the old wave's own and the
    gate stayed active for up to the whole 60-minute lookback"""
    c, s = db
    old_wave = FakeClient(WAVE, ended_ago=40)
    assert rw.evaluate(rw.histogram(old_wave, "i"))["active"] is True                         # legacy, no clock: the artifact
    assert rw.evaluate(rw.histogram(old_wave, "i"), now=datetime.now(timezone.utc))["active"] is False
    assert rw.decide(c, s, old_wave, "i")["proceed"] is True


def test_a_wave_whose_last_burst_bucket_started_within_15_minutes_is_active(db):
    c, s = db
    assert rw.evaluate(rw.histogram(FakeClient(WAVE, ended_ago=10), "i"), now=datetime.now(timezone.utc))["active"] is True
    assert rw.evaluate(rw.histogram(FakeClient(WAVE, ended_ago=20), "i"), now=datetime.now(timezone.utc))["active"] is False
