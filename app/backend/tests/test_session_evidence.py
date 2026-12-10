"""T57 coverage: session evidence reuse (source doc §14.1-14.3).

Entirely offline -- no real Postgres, no live migration touched, no OpenSearch
call. Verifies:
- policy: same topic/dimension hit, topic mismatch, incompatible dimension
  (partial reuse + narrowed plan), expired TTL, freshness-sensitive bypass,
  uncertain prior evidence, missing/invalid evidence documents
- deterministic merge + duplicate doc_id elimination
- fingerprint/metrics visibility through the T44 stage-metrics seam
  (RetrievalMetrics.to_dict())
- coordinator flag-off rollback (byte-identical to a pipeline with no
  coordinator at all)
- run_rag_timed integration: reuse attempted/used/bypassed, narrowed-plan
  targeted retrieval, fail-open on a coordinator exception
- news_session_evidence.sql: unapplied-migration safety (idempotent, no
  destructive SQL, not part of the automatic startup path)
"""

from __future__ import annotations

import os
import sys
import time
from unittest.mock import MagicMock

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)
if os.path.dirname(__file__) not in sys.path:
    sys.path.insert(0, os.path.dirname(__file__))

import pytest

from rag_pipeline_updated.app_support import (
    AppConfig,
    StageTimings,
    TimedRunResult,
    _build_session_evidence_store,
    build_pipeline_from_config,
    run_rag_timed,
)
from rag_pipeline_updated.contracts import AnalysisBranch, QueryPlan
from rag_pipeline_updated.retrieval import (
    EvidenceChunk,
    EvidencePack,
    RetrievalMetrics,
    SearchHit,
    build_doc_id_chunk_loader,
)
from rag_pipeline_updated.session_evidence import (
    InMemorySessionEvidenceStore,
    NullSessionEvidenceStore,
    PostgresSessionEvidenceStore,
    ReuseDecision,
    SessionEvidenceCoordinator,
    SessionEvidenceRecord,
    build_reuse_metrics_kwargs,
    compute_evidence_fingerprint,
    covered_dimensions_from_chunks,
    evaluate_reuse,
    is_freshness_sensitive,
    merge_evidence_chunks,
    normalize_topic_key,
    plan_dimensions,
)
from test_citation_doc_id import _chunk_hit, _evidence_chunk, _make_plan, _make_subquery, _pack


# ===================================================================== #
# Fixtures
# ===================================================================== #


def _two_branch_plan():
    from dataclasses import replace

    base = _make_plan(_make_subquery("sq1"))
    branches = (
        AnalysisBranch("branch_a", "CRITICAL", (_make_subquery("sq1"),)),
        AnalysisBranch("branch_b", "HIGH", (_make_subquery("sq2"),)),
    )
    return replace(
        base, analysis_branches=branches, suggested_retrieval_order=("sq1", "sq2"),
        normalized_query="the topic",
    )


def _record(
    *, session_id="sid", topic_key="the topic", doc_ids=("scraped_articles-1-0000",),
    covered_dimensions=("branch_a",), retrieved_at=None, expires_at=None, uncertain=False,
):
    now = time.time()
    return SessionEvidenceRecord(
        session_id=session_id, topic_key=topic_key, evidence_version=1,
        resolved_topic="the topic", doc_ids=tuple(doc_ids),
        covered_dimensions=tuple(covered_dimensions),
        evidence_summary={"uncertain": uncertain},
        retrieved_at=retrieved_at if retrieved_at is not None else now,
        expires_at=expires_at if expires_at is not None else now + 1800,
        fingerprint=compute_evidence_fingerprint(doc_ids),
    )


class _FakeRetrieval:
    """Injected in place of HybridRetrievalPipeline -- records every plan it
    was asked to retrieve and returns one synthetic chunk per subquery id."""

    def __init__(self):
        self.calls: list[QueryPlan] = []

    def retrieve(self, plan: QueryPlan) -> EvidencePack:
        self.calls.append(plan)
        chunks = tuple(
            _evidence_chunk(_chunk_hit(900 + i), subquery_ids=(sq.id,))
            for i, branch in enumerate(plan.analysis_branches)
            for sq in branch.subqueries
        )
        return EvidencePack(query_plan=plan, subquery_results=(), seeds=(), chunks=chunks, degradations=())


class _FakePipeline:
    """Minimal duck-typed pipeline matching _PipelineLike, for run_rag_timed."""

    def __init__(self, *, plan, coordinator=None):
        self.query_resolver = None
        self.india_router = _Stub(assess=lambda q, as_of=None: _Stub(level=1))
        self.planner = _Stub(plan=lambda *a, **k: plan)
        self.retrieval = _FakeRetrieval()
        self.reasoner = _Stub(answer=lambda evidence: _Stub(text="ok"))
        self.memory_embedder = None
        self.memory_selector_embedding_enabled = False
        self.planner_v3_enabled = False
        if coordinator is not None:
            self.session_evidence_coordinator = coordinator


class _Stub:
    def __init__(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)


# ===================================================================== #
# 1. Pure policy: evaluate_reuse
# ===================================================================== #


class TestEvaluateReuse:
    def test_no_prior_evidence(self):
        decision = evaluate_reuse(
            None, requested_topic_key="t", requested_dimensions=("a",), now=0, freshness_sensitive=False,
        )
        assert decision == ReuseDecision(False, "no_prior_evidence")

    def test_same_topic_and_dimension_is_a_full_reuse_hit(self):
        record = _record(covered_dimensions=("branch_a", "branch_b"))
        decision = evaluate_reuse(
            record, requested_topic_key="the topic", requested_dimensions=("branch_a", "branch_b"),
            now=time.time(), freshness_sensitive=False,
        )
        assert decision.eligible is True
        assert decision.reason == "full_reuse"
        assert decision.missing_dimensions == ()

    def test_topic_mismatch(self):
        record = _record(topic_key="other topic")
        decision = evaluate_reuse(
            record, requested_topic_key="the topic", requested_dimensions=("branch_a",),
            now=time.time(), freshness_sensitive=False,
        )
        assert decision == ReuseDecision(False, "topic_mismatch")

    def test_incompatible_dimension_is_a_partial_reuse_with_missing_dimensions(self):
        record = _record(covered_dimensions=("branch_a",))
        decision = evaluate_reuse(
            record, requested_topic_key="the topic", requested_dimensions=("branch_a", "branch_b"),
            now=time.time(), freshness_sensitive=False,
        )
        assert decision.eligible is True
        assert decision.reason == "partial_reuse_missing_dimensions"
        assert decision.missing_dimensions == ("branch_b",)

    def test_expired_ttl(self):
        record = _record(retrieved_at=1000.0, expires_at=1100.0)
        decision = evaluate_reuse(
            record, requested_topic_key="the topic", requested_dimensions=("branch_a",),
            now=1200.0, freshness_sensitive=False,
        )
        assert decision == ReuseDecision(False, "ttl_expired")

    def test_freshness_sensitive_bypass(self):
        record = _record()
        decision = evaluate_reuse(
            record, requested_topic_key="the topic", requested_dimensions=("branch_a",),
            now=time.time(), freshness_sensitive=True,
        )
        assert decision == ReuseDecision(False, "freshness_sensitive_bypass")

    def test_uncertain_prior_evidence(self):
        record = _record(uncertain=True)
        decision = evaluate_reuse(
            record, requested_topic_key="the topic", requested_dimensions=("branch_a",),
            now=time.time(), freshness_sensitive=False,
        )
        assert decision == ReuseDecision(False, "uncertain_prior_evidence")

    def test_no_valid_documents(self):
        record = _record(doc_ids=())
        decision = evaluate_reuse(
            record, requested_topic_key="the topic", requested_dimensions=("branch_a",),
            now=time.time(), freshness_sensitive=False,
        )
        assert decision == ReuseDecision(False, "no_valid_documents")


class TestFreshnessDetection:
    @pytest.mark.parametrize("query", [
        "What's the latest on the border talks?",
        "Give me today's headlines",
        "Any breaking news on this?",
        "What is happening right now in the conflict?",
    ])
    def test_freshness_terms_detected(self, query):
        assert is_freshness_sensitive(query) is True

    @pytest.mark.parametrize("query", [
        "Is there a crisis unfolding at the border right now?",
        "What's the emergency response to the flooding?",
        "Any urgent updates on the evacuation?",
        "How is the fast-moving crisis in the region developing?",
        "Latest casualties reported in the escalating conflict?",
    ])
    def test_crisis_terms_detected(self, query):
        """Review 081 finding 4 / source doc §14.2: fast-moving crisis
        wording must bypass reuse, same as the other freshness terms --
        never asserted as a freshness validator, only a bypass trigger."""
        assert is_freshness_sensitive(query) is True

    def test_non_freshness_query_not_flagged(self):
        assert is_freshness_sensitive("What caused the 2019 trade dispute?") is False

    def test_blank_query_not_flagged(self):
        assert is_freshness_sensitive("") is False
        assert is_freshness_sensitive("   ") is False


class TestTopicKeyNormalization:
    def test_case_and_punctuation_and_whitespace_insensitive(self):
        assert normalize_topic_key("  The Border Talks!! ") == normalize_topic_key("the border talks")

    def test_distinct_topics_produce_distinct_keys(self):
        assert normalize_topic_key("border talks") != normalize_topic_key("trade dispute")


# ===================================================================== #
# 2. Deterministic merge / duplicate elimination
# ===================================================================== #


class TestMergeEvidenceChunks:
    def test_dedupes_by_doc_id_reused_first(self):
        reused = (_evidence_chunk(_chunk_hit(1)), _evidence_chunk(_chunk_hit(2)))
        fresh = (_evidence_chunk(_chunk_hit(2)), _evidence_chunk(_chunk_hit(3)))
        merged = merge_evidence_chunks(reused, fresh)
        assert [c.hit.doc_id for c in merged] == [
            _chunk_hit(1).doc_id, _chunk_hit(2).doc_id, _chunk_hit(3).doc_id,
        ]

    def test_no_duplicates_even_with_full_overlap(self):
        reused = (_evidence_chunk(_chunk_hit(1)),)
        fresh = (_evidence_chunk(_chunk_hit(1)),)
        merged = merge_evidence_chunks(reused, fresh)
        assert len(merged) == 1

    def test_deterministic_repeat_calls(self):
        reused = (_evidence_chunk(_chunk_hit(1)), _evidence_chunk(_chunk_hit(2)))
        fresh = (_evidence_chunk(_chunk_hit(3)),)
        first = merge_evidence_chunks(reused, fresh)
        second = merge_evidence_chunks(reused, fresh)
        assert first == second


class TestFingerprint:
    def test_order_independent(self):
        assert compute_evidence_fingerprint(["a", "b"]) == compute_evidence_fingerprint(["b", "a"])

    def test_dedups_before_hashing(self):
        assert compute_evidence_fingerprint(["a", "a", "b"]) == compute_evidence_fingerprint(["a", "b"])

    def test_distinct_sets_produce_distinct_fingerprints(self):
        assert compute_evidence_fingerprint(["a"]) != compute_evidence_fingerprint(["b"])


# ===================================================================== #
# 3. SessionEvidenceRecord validation
# ===================================================================== #


class TestSessionEvidenceRecordValidation:
    def test_valid_record_constructs(self):
        _record()  # must not raise

    def test_blank_session_id_rejected(self):
        with pytest.raises(ValueError):
            _record(session_id="")

    def test_expires_before_retrieved_rejected(self):
        with pytest.raises(ValueError):
            _record(retrieved_at=2000.0, expires_at=1000.0)

    def test_empty_doc_id_string_rejected(self):
        with pytest.raises(ValueError):
            SessionEvidenceRecord(
                session_id="sid", topic_key="t", evidence_version=1, resolved_topic="t",
                doc_ids=("",), covered_dimensions=("a",), evidence_summary={},
                retrieved_at=1.0, expires_at=2.0, fingerprint="",
            )


# ===================================================================== #
# 4. Coordinator: prepare/merge/record end to end (in-memory store)
# ===================================================================== #


class TestSessionEvidenceCoordinator:
    def test_flag_off_never_calls_the_store(self):
        store = InMemorySessionEvidenceStore()
        coordinator = SessionEvidenceCoordinator(store=store, enabled=False)
        plan = _two_branch_plan()

        prep = coordinator.prepare(session_id="sid", query="anything", plan=plan)
        assert prep.decision == ReuseDecision(False, "reuse_disabled")
        assert store.get("sid", normalize_topic_key(plan.normalized_query)) is None

        coordinator.record(session_id="sid", query="anything", plan=plan, evidence=_pack(plan, ()))
        assert store.get("sid", normalize_topic_key(plan.normalized_query)) is None

    def test_first_turn_records_then_second_turn_fully_reuses(self):
        store = InMemorySessionEvidenceStore()
        coordinator = SessionEvidenceCoordinator(store=store, enabled=True, ttl_seconds=1800)
        plan = _two_branch_plan()
        chunks = (
            _evidence_chunk(_chunk_hit(1), subquery_ids=("sq1",)),
            _evidence_chunk(_chunk_hit(2), subquery_ids=("sq2",)),
        )
        evidence = _pack(plan, chunks)

        first = coordinator.prepare(session_id="sid", query="the topic", plan=plan)
        assert first.decision.reason == "no_prior_evidence"
        coordinator.record(session_id="sid", query="the topic", plan=plan, evidence=evidence)

        second = coordinator.prepare(session_id="sid", query="the topic", plan=plan)
        assert second.decision.eligible is True
        assert second.decision.reason == "full_reuse"
        assert second.narrowed_plan is None
        assert {c.hit.doc_id for c in second.reused_chunks} == {c.hit.doc_id for c in chunks}

        merged = coordinator.merge(second, None)
        assert merged.query_plan is plan
        assert {c.hit.doc_id for c in merged.chunks} == {c.hit.doc_id for c in chunks}

    def test_partial_reuse_produces_a_narrowed_plan_for_missing_dimensions_only(self):
        store = InMemorySessionEvidenceStore()
        coordinator = SessionEvidenceCoordinator(store=store, enabled=True, ttl_seconds=1800)
        plan = _two_branch_plan()
        # First turn only covered branch_a (e.g. a narrower earlier plan).
        from dataclasses import replace as _r
        narrow_first_plan = _r(
            plan, analysis_branches=(plan.analysis_branches[0],),
            suggested_retrieval_order=("sq1",),
        )
        evidence = _pack(narrow_first_plan, (_evidence_chunk(_chunk_hit(1), subquery_ids=("sq1",)),))
        coordinator.record(session_id="sid", query="the topic", plan=narrow_first_plan, evidence=evidence)

        prep = coordinator.prepare(session_id="sid", query="the topic", plan=plan)
        assert prep.decision.eligible is True
        assert prep.decision.missing_dimensions == ("branch_b",)
        assert prep.narrowed_plan is not None
        assert [b.branch for b in prep.narrowed_plan.analysis_branches] == ["branch_b"]
        assert prep.narrowed_plan.suggested_retrieval_order == ("sq2",)

        delta = EvidencePack(
            query_plan=prep.narrowed_plan, subquery_results=(), seeds=(),
            chunks=(_evidence_chunk(_chunk_hit(2), subquery_ids=("sq2",)),), degradations=(),
        )
        merged = coordinator.merge(prep, delta)
        assert merged.query_plan is plan
        assert {c.hit.doc_id for c in merged.chunks} == {
            _chunk_hit(1).doc_id, _chunk_hit(2).doc_id,
        }

    def test_missing_cached_chunks_degrades_to_ineligible(self):
        store = InMemorySessionEvidenceStore()
        coordinator = SessionEvidenceCoordinator(store=store, enabled=True)
        plan = _two_branch_plan()
        topic_key = normalize_topic_key(plan.normalized_query)
        # Put a record with doc_ids but never cache chunks for it (simulates
        # a Postgres-only store, whose get_chunks() always returns None).
        record = _record(topic_key=topic_key, covered_dimensions=("branch_a", "branch_b"))
        store._records[("sid", topic_key)] = record

        prep = coordinator.prepare(session_id="sid", query="the topic", plan=plan)
        assert prep.decision.eligible is False
        assert prep.decision.reason == "no_cached_chunks"

    def test_invalid_cached_doc_ids_degrade_to_ineligible(self):
        store = InMemorySessionEvidenceStore()
        coordinator = SessionEvidenceCoordinator(store=store, enabled=True)
        plan = _two_branch_plan()
        topic_key = normalize_topic_key(plan.normalized_query)
        record = _record(topic_key=topic_key, doc_ids=("scraped_articles-999-0000",), covered_dimensions=("branch_a", "branch_b"))
        store._records[("sid", topic_key)] = record
        # Cached chunks exist but don't match any of the record's doc_ids.
        store._chunks[("sid", topic_key)] = (_evidence_chunk(_chunk_hit(1)),)

        prep = coordinator.prepare(session_id="sid", query="the topic", plan=plan)
        assert prep.decision.eligible is False
        assert prep.decision.reason == "no_valid_documents"

    def test_degraded_evidence_is_recorded_as_uncertain_and_bypassed_next_time(self):
        store = InMemorySessionEvidenceStore()
        coordinator = SessionEvidenceCoordinator(store=store, enabled=True)
        plan = _two_branch_plan()
        chunks = (_evidence_chunk(_chunk_hit(1), subquery_ids=("sq1",)),)
        degraded_evidence = _pack(plan, chunks, degradations=("opensearch:timeout",))
        coordinator.record(session_id="sid", query="the topic", plan=plan, evidence=degraded_evidence)

        prep = coordinator.prepare(session_id="sid", query="the topic", plan=plan)
        assert prep.decision == ReuseDecision(False, "uncertain_prior_evidence")

    def test_uncovered_branch_is_not_recorded_as_covered(self):
        """Review 081 finding 3: a branch whose subquery search came back
        empty must not be claimable as reused coverage just because the plan
        requested it -- record() must derive covered_dimensions from the
        chunks that actually exist, not plan_dimensions(plan)."""
        store = InMemorySessionEvidenceStore()
        coordinator = SessionEvidenceCoordinator(store=store, enabled=True, ttl_seconds=1800)
        plan = _two_branch_plan()
        # Only branch_a's subquery (sq1) produced evidence; branch_b's (sq2)
        # came back empty, but the FULL two-branch plan is still what gets
        # recorded (this is the real production shape: retrieve() is always
        # called with the full plan, some subqueries just yield nothing).
        chunks = (_evidence_chunk(_chunk_hit(1), subquery_ids=("sq1",)),)
        coordinator.record(session_id="sid", query="the topic", plan=plan, evidence=_pack(plan, chunks))

        topic_key = normalize_topic_key(plan.normalized_query)
        record = store.get("sid", topic_key)
        assert record.covered_dimensions == ("branch_a",)

        prep = coordinator.prepare(session_id="sid", query="the topic", plan=plan)
        assert prep.decision.eligible is True
        assert prep.decision.reason == "partial_reuse_missing_dimensions"
        assert prep.decision.missing_dimensions == ("branch_b",)
        assert [b.branch for b in prep.narrowed_plan.analysis_branches] == ["branch_b"]

    def test_partially_missing_cached_document_set_narrows_not_full_reuse(self):
        """Review 081 finding 3 (second half): even when the record CLAIMS
        full coverage, if the store's get_chunks() only returns a SUBSET of
        record.doc_ids (a partially missing cached document set), prepare()
        must recompute actual coverage from what was really reused and
        retrieve the gap -- never blindly honor the record's claim."""
        store = InMemorySessionEvidenceStore()
        coordinator = SessionEvidenceCoordinator(store=store, enabled=True, ttl_seconds=1800)
        plan = _two_branch_plan()
        topic_key = normalize_topic_key(plan.normalized_query)
        record = _record(
            topic_key=topic_key,
            doc_ids=("scraped_articles-1-0000", "scraped_articles-2-0000"),
            covered_dimensions=("branch_a", "branch_b"),
        )
        store._records[("sid", topic_key)] = record
        # Only doc 1 (branch_a's chunk) actually came back from the cache;
        # doc 2 (branch_b's chunk) is missing -- simulates a durable store
        # whose reload seam could only find one of the two documents.
        store._chunks[("sid", topic_key)] = (
            _evidence_chunk(_chunk_hit(1), subquery_ids=("sq1",)),
        )

        prep = coordinator.prepare(session_id="sid", query="the topic", plan=plan)
        assert prep.decision.eligible is True
        assert prep.decision.reason == "partial_reuse_missing_documents"
        assert prep.decision.missing_dimensions == ("branch_b",)
        assert {c.hit.doc_id for c in prep.reused_chunks} == {_chunk_hit(1).doc_id}
        assert [b.branch for b in prep.narrowed_plan.analysis_branches] == ["branch_b"]


# ===================================================================== #
# 4b. covered_dimensions_from_chunks (unit)
# ===================================================================== #


class TestCoveredDimensionsFromChunks:
    def test_only_branches_with_actual_chunks_are_covered(self):
        plan = _two_branch_plan()
        chunks = (_evidence_chunk(_chunk_hit(1), subquery_ids=("sq1",)),)
        assert covered_dimensions_from_chunks(chunks, plan) == ("branch_a",)

    def test_both_branches_covered_when_both_have_chunks(self):
        plan = _two_branch_plan()
        chunks = (
            _evidence_chunk(_chunk_hit(1), subquery_ids=("sq1",)),
            _evidence_chunk(_chunk_hit(2), subquery_ids=("sq2",)),
        )
        assert covered_dimensions_from_chunks(chunks, plan) == ("branch_a", "branch_b")

    def test_no_chunks_covers_nothing(self):
        plan = _two_branch_plan()
        assert covered_dimensions_from_chunks((), plan) == ()

    def test_unknown_subquery_id_does_not_falsely_cover_a_branch(self):
        plan = _two_branch_plan()
        chunks = (_evidence_chunk(_chunk_hit(1), subquery_ids=("sq_unknown",)),)
        assert covered_dimensions_from_chunks(chunks, plan) == ()


# ===================================================================== #
# 5. Metrics visibility (T44 seam)
# ===================================================================== #


class TestReuseMetricsSeam:
    def test_not_attempted(self):
        kwargs = build_reuse_metrics_kwargs(attempted=False, prep=None)
        metrics = RetrievalMetrics(**kwargs)
        assert metrics.to_dict()["session_evidence_reuse_attempted"] is False
        assert metrics.to_dict()["session_evidence_reuse_reason"] == "not_attempted"

    def test_attempted_and_used_includes_fingerprint(self):
        store = InMemorySessionEvidenceStore()
        coordinator = SessionEvidenceCoordinator(store=store, enabled=True)
        plan = _two_branch_plan()
        chunks = (
            _evidence_chunk(_chunk_hit(1), subquery_ids=("sq1",)),
            _evidence_chunk(_chunk_hit(2), subquery_ids=("sq2",)),
        )
        coordinator.record(session_id="sid", query="the topic", plan=plan, evidence=_pack(plan, chunks))
        prep = coordinator.prepare(session_id="sid", query="the topic", plan=plan)

        kwargs = build_reuse_metrics_kwargs(attempted=True, prep=prep)
        metrics = RetrievalMetrics(**kwargs)
        as_dict = metrics.to_dict()
        assert as_dict["session_evidence_reuse_attempted"] is True
        assert as_dict["session_evidence_reuse_used"] is True
        assert as_dict["session_evidence_reuse_reason"] == "full_reuse"
        assert as_dict["session_evidence_fingerprint"] == compute_evidence_fingerprint(
            [c.hit.doc_id for c in chunks]
        )

    def test_metrics_defaults_are_valid_for_every_historical_construction(self):
        # RetrievalMetrics() with no T57 kwargs at all must still validate --
        # the new fields must not become a required-field regression.
        metrics = RetrievalMetrics()
        assert metrics.to_dict()["session_evidence_reuse_attempted"] is False

    def test_attempted_with_no_prep_reports_coordinator_error(self):
        """Review 081 finding 5: attempted=True with prep=None (the
        coordinator.prepare() exception path) must set a deterministic
        non-empty reason, not blank -- so a coordinator failure is
        distinguishable in metrics from every other reuse outcome."""
        kwargs = build_reuse_metrics_kwargs(attempted=True, prep=None)
        metrics = RetrievalMetrics(**kwargs)
        as_dict = metrics.to_dict()
        assert as_dict["session_evidence_reuse_attempted"] is True
        assert as_dict["session_evidence_reuse_used"] is False
        assert as_dict["session_evidence_reuse_reason"] == "coordinator_error"


# ===================================================================== #
# 6. run_rag_timed integration
# ===================================================================== #


class TestRunRagTimedIntegration:
    def test_no_coordinator_attribute_preserves_pre_t57_behavior(self):
        plan = _two_branch_plan()
        pipeline = _FakePipeline(plan=plan)  # no session_evidence_coordinator at all
        result = run_rag_timed(pipeline, "the topic", session_id="sid")
        assert result.ok is True
        assert len(pipeline.retrieval.calls) == 1
        assert pipeline.retrieval.calls[0] is plan
        assert result.evidence.metrics.session_evidence_reuse_attempted is False

    def test_disabled_coordinator_preserves_pre_t57_behavior(self):
        plan = _two_branch_plan()
        coordinator = SessionEvidenceCoordinator(store=InMemorySessionEvidenceStore(), enabled=False)
        pipeline = _FakePipeline(plan=plan, coordinator=coordinator)
        result = run_rag_timed(pipeline, "the topic", session_id="sid")
        assert len(pipeline.retrieval.calls) == 1
        assert result.evidence.metrics.session_evidence_reuse_attempted is False

    def test_no_session_id_never_attempts_reuse(self):
        plan = _two_branch_plan()
        coordinator = SessionEvidenceCoordinator(store=InMemorySessionEvidenceStore(), enabled=True)
        pipeline = _FakePipeline(plan=plan, coordinator=coordinator)
        result = run_rag_timed(pipeline, "the topic")  # no session_id
        assert len(pipeline.retrieval.calls) == 1
        assert result.evidence.metrics.session_evidence_reuse_attempted is False

    def test_second_turn_reuses_and_issues_no_retrieval_call(self):
        plan = _two_branch_plan()
        store = InMemorySessionEvidenceStore()
        coordinator = SessionEvidenceCoordinator(store=store, enabled=True, ttl_seconds=1800)
        pipeline = _FakePipeline(plan=plan, coordinator=coordinator)

        first = run_rag_timed(pipeline, "the topic", session_id="sid")
        assert first.ok is True
        assert len(pipeline.retrieval.calls) == 1

        second = run_rag_timed(pipeline, "the topic", session_id="sid")
        assert second.ok is True
        # Full reuse: zero additional retrieval calls issued.
        assert len(pipeline.retrieval.calls) == 1
        assert second.evidence.metrics.session_evidence_reuse_attempted is True
        assert second.evidence.metrics.session_evidence_reuse_used is True
        assert second.evidence.metrics.session_evidence_reuse_reason == "full_reuse"
        assert {c.hit.doc_id for c in second.evidence.chunks} == {
            c.hit.doc_id for c in first.evidence.chunks
        }

    def test_freshness_sensitive_follow_up_bypasses_reuse_and_retrieves_fully(self):
        plan = _two_branch_plan()
        store = InMemorySessionEvidenceStore()
        coordinator = SessionEvidenceCoordinator(store=store, enabled=True, ttl_seconds=1800)
        pipeline = _FakePipeline(plan=plan, coordinator=coordinator)

        run_rag_timed(pipeline, "the topic", session_id="sid")
        second = run_rag_timed(pipeline, "what's the latest on the topic", session_id="sid")

        assert len(pipeline.retrieval.calls) == 2  # full retrieval both times
        assert second.evidence.metrics.session_evidence_reuse_attempted is True
        assert second.evidence.metrics.session_evidence_reuse_used is False
        assert second.evidence.metrics.session_evidence_reuse_reason == "freshness_sensitive_bypass"

    def test_coordinator_prepare_exception_fails_open_to_full_retrieval(self):
        plan = _two_branch_plan()

        class _ExplodingCoordinator:
            enabled = True

            def prepare(self, **kwargs):
                raise RuntimeError("boom")

            def record(self, **kwargs):
                raise RuntimeError("boom")

        pipeline = _FakePipeline(plan=plan, coordinator=_ExplodingCoordinator())
        result = run_rag_timed(pipeline, "the topic", session_id="sid")

        assert result.ok is True
        assert len(pipeline.retrieval.calls) == 1
        assert result.evidence.metrics.session_evidence_reuse_attempted is True
        assert result.evidence.metrics.session_evidence_reuse_used is False
        assert result.evidence.metrics.session_evidence_reuse_reason == "coordinator_error"


# ===================================================================== #
# 7. Store defaults / Null store
# ===================================================================== #


class TestNullSessionEvidenceStore:
    def test_get_and_get_chunks_are_none(self):
        store = NullSessionEvidenceStore()
        assert store.get("sid", "t") is None
        assert store.get_chunks("sid", "t") is None

    def test_put_is_a_no_op(self):
        store = NullSessionEvidenceStore()
        assert store.put(_record(), ()) is None

    def test_coordinator_defaults_to_null_store(self):
        coordinator = SessionEvidenceCoordinator(enabled=True)
        assert isinstance(coordinator.store, NullSessionEvidenceStore)
        plan = _two_branch_plan()
        prep = coordinator.prepare(session_id="sid", query="the topic", plan=plan)
        assert prep.decision.reason == "no_prior_evidence"


class TestInMemorySessionEvidenceStoreBounding:
    def test_bounded_eviction_drops_oldest_session(self):
        store = InMemorySessionEvidenceStore(max_sessions=2)
        for i in range(3):
            record = _record(session_id=f"sid{i}", topic_key="t")
            store.put(record, (_evidence_chunk(_chunk_hit(i)),))
        assert store.get("sid0", "t") is None  # evicted
        assert store.get("sid1", "t") is not None
        assert store.get("sid2", "t") is not None


# ===================================================================== #
# 7b. PostgresSessionEvidenceStore (Review 081 findings 1 & 2)
# ===================================================================== #


def _pg_mock_cursor(fetchone_return=None):
    cur = MagicMock()
    cur.__enter__ = MagicMock(return_value=cur)
    cur.__exit__ = MagicMock(return_value=False)
    cur.fetchone = MagicMock(return_value=fetchone_return)
    cur.execute = MagicMock()
    return cur


def _pg_mock_pool(cur):
    conn = MagicMock()
    conn.cursor = MagicMock(return_value=cur)
    conn.commit = MagicMock()
    pool = MagicMock()
    pool.getconn.return_value = conn
    pool.putconn = MagicMock()
    return pool, conn


def _pg_row_for_record(record, *, doc_subquery_map=None):
    summary = {"chunk_count": len(record.doc_ids), "uncertain": False}
    if doc_subquery_map is not None:
        summary["doc_subquery_map"] = doc_subquery_map
    return (
        record.session_id, record.topic_key, record.evidence_version, record.resolved_topic,
        list(record.doc_ids), list(record.covered_dimensions), summary, record.fingerprint,
        record.retrieved_at, record.expires_at,
    )


class TestPostgresSessionEvidenceStoreConstruction:
    def test_raises_when_table_missing(self):
        cur = _pg_mock_cursor(fetchone_return=None)
        pool, _conn = _pg_mock_pool(cur)
        with pytest.raises(RuntimeError, match="news_session_evidence.*does not exist"):
            PostgresSessionEvidenceStore(lambda: pool)

    def test_succeeds_when_table_exists(self):
        cur = _pg_mock_cursor(fetchone_return=(1,))
        pool, _conn = _pg_mock_pool(cur)
        store = PostgresSessionEvidenceStore(lambda: pool)
        assert store is not None

    def test_get_chunks_without_a_loader_returns_none(self):
        """Preserves the pre-remediation fail-open default: no injected
        loader (e.g. offline/CLI construction) means get_chunks() misses,
        exactly as it always did."""
        cur = _pg_mock_cursor(fetchone_return=(1,))
        pool, _conn = _pg_mock_pool(cur)
        store = PostgresSessionEvidenceStore(lambda: pool)
        assert store.get_chunks("sid", "t") is None


class TestPostgresSessionEvidenceStoreGetChunks:
    def _store_with_get_returning(self, row):
        check_cur = _pg_mock_cursor(fetchone_return=(1,))
        check_pool, _ = _pg_mock_pool(check_cur)
        store = PostgresSessionEvidenceStore(lambda: check_pool)

        get_cur = _pg_mock_cursor(fetchone_return=row)
        get_pool, _ = _pg_mock_pool(get_cur)
        store._pool_factory = lambda: get_pool
        return store

    def test_loader_reload_reattaches_subquery_ids_and_validates_ids(self):
        """Review 081 finding 2: the durable path can now actually reuse --
        real content comes back through the injected loader, and it's
        validated against (never invented beyond) the record's doc_ids."""
        record = _record(
            doc_ids=("scraped_articles-1-0000", "scraped_articles-2-0000"),
            covered_dimensions=("branch_a",),
        )
        row = _pg_row_for_record(record, doc_subquery_map={"scraped_articles-1-0000": ["sq1"]})

        def loader(doc_ids):
            # doc 2 is "not found" (never fabricated); a stray doc the
            # record never claimed must be filtered out by validation.
            return (_evidence_chunk(_chunk_hit(1)), _evidence_chunk(_chunk_hit(999)))

        store = self._store_with_get_returning(row)
        store._chunk_loader = loader

        chunks = store.get_chunks("sid", record.topic_key)
        assert chunks is not None
        assert {c.hit.doc_id for c in chunks} == {_chunk_hit(1).doc_id}
        assert chunks[0].subquery_ids == ("sq1",)

    def test_loader_exception_falls_open_to_none(self):
        record = _record(doc_ids=("scraped_articles-1-0000",), covered_dimensions=("branch_a",))
        row = _pg_row_for_record(record)

        def exploding_loader(doc_ids):
            raise RuntimeError("opensearch down")

        store = self._store_with_get_returning(row)
        store._chunk_loader = exploding_loader

        assert store.get_chunks("sid", record.topic_key) is None

    def test_loader_returns_nothing_usable_falls_open_to_none(self):
        record = _record(doc_ids=("scraped_articles-1-0000",), covered_dimensions=("branch_a",))
        row = _pg_row_for_record(record)

        store = self._store_with_get_returning(row)
        store._chunk_loader = lambda doc_ids: ()

        assert store.get_chunks("sid", record.topic_key) is None

    def test_no_record_returns_none_without_calling_loader(self):
        check_cur = _pg_mock_cursor(fetchone_return=(1,))
        check_pool, _ = _pg_mock_pool(check_cur)
        store = PostgresSessionEvidenceStore(lambda: check_pool)
        get_cur = _pg_mock_cursor(fetchone_return=None)  # no record row
        get_pool, _ = _pg_mock_pool(get_cur)
        store._pool_factory = lambda: get_pool
        calls = []
        store._chunk_loader = lambda doc_ids: calls.append(doc_ids) or ()

        assert store.get_chunks("sid", "t") is None
        assert calls == []


# ===================================================================== #
# 7c. build_doc_id_chunk_loader (Review 081 finding 2's live seam)
# ===================================================================== #


class _FakeMgetBackend:
    def __init__(self, hits):
        self._hits = hits
        self.calls: list[list[str]] = []

    def mget_chunks(self, chunk_ids):
        self.calls.append(list(chunk_ids))
        wanted = set(chunk_ids)
        return [h for h in self._hits if h.doc_id in wanted]


class TestBuildDocIdChunkLoader:
    def test_loads_and_wraps_found_hits_with_empty_subquery_ids(self):
        hit1 = _chunk_hit(1)
        backend = _FakeMgetBackend([hit1])
        loader = build_doc_id_chunk_loader(backend)

        chunks = loader([hit1.doc_id, "scraped_articles-999-0000"])
        assert len(chunks) == 1
        assert chunks[0].hit.doc_id == hit1.doc_id
        assert chunks[0].subquery_ids == ()

    def test_dedupes_requested_ids_before_calling_backend(self):
        hit1 = _chunk_hit(1)
        backend = _FakeMgetBackend([hit1])
        loader = build_doc_id_chunk_loader(backend)
        loader([hit1.doc_id, hit1.doc_id])
        assert backend.calls == [[hit1.doc_id]]

    def test_empty_input_short_circuits_without_calling_backend(self):
        backend = _FakeMgetBackend([])
        loader = build_doc_id_chunk_loader(backend)
        assert loader([]) == ()
        assert backend.calls == []


# ===================================================================== #
# 7d. app_support wiring: durable store selection (Review 081 finding 1)
# ===================================================================== #


class TestBuildSessionEvidenceStore:
    def test_disabled_flag_returns_in_memory_even_with_pool_factory(self):
        config = AppConfig(session_evidence_reuse_enabled=False)
        store = _build_session_evidence_store(config, object(), pool_factory=lambda: MagicMock())
        assert isinstance(store, InMemorySessionEvidenceStore)

    def test_enabled_without_pool_factory_returns_in_memory(self):
        config = AppConfig(session_evidence_reuse_enabled=True)
        store = _build_session_evidence_store(config, object(), pool_factory=None)
        assert isinstance(store, InMemorySessionEvidenceStore)

    def test_enabled_with_pool_factory_selects_durable_store(self):
        config = AppConfig(session_evidence_reuse_enabled=True)
        cur = _pg_mock_cursor(fetchone_return=(1,))
        pool, _conn = _pg_mock_pool(cur)
        store = _build_session_evidence_store(config, object(), pool_factory=lambda: pool)
        assert isinstance(store, PostgresSessionEvidenceStore)

    def test_enabled_with_pool_factory_but_missing_table_falls_open_to_null_store(self, caplog):
        """Review 082: a construction failure on an *explicitly enabled* durable
        store must disable reuse entirely (NullSessionEvidenceStore), not
        silently downgrade to the weaker process-local in-memory reuse path."""
        config = AppConfig(session_evidence_reuse_enabled=True)
        cur = _pg_mock_cursor(fetchone_return=None)  # table missing
        pool, _conn = _pg_mock_pool(cur)
        with caplog.at_level("ERROR"):
            store = _build_session_evidence_store(config, object(), pool_factory=lambda: pool)
        assert isinstance(store, NullSessionEvidenceStore)
        assert not isinstance(store, InMemorySessionEvidenceStore)
        assert any(
            "session-evidence store failed to initialize" in r.message for r in caplog.records
        )
        # No reuse is possible through this store: get/get_chunks always miss,
        # put is a no-op -- i.e. this forces full retrieval every turn.
        assert store.get("session-1", "topic-1") is None
        assert store.get_chunks("session-1", "topic-1") is None


class TestBuildPipelineFromConfigSessionEvidenceWiring:
    def test_default_flag_off_pipeline_has_coordinator_with_in_memory_store(self):
        pipeline = build_pipeline_from_config(AppConfig())
        coordinator = pipeline.session_evidence_coordinator
        assert coordinator is not None
        assert coordinator.enabled is False
        assert isinstance(coordinator.store, InMemorySessionEvidenceStore)

    def test_enabled_with_injected_pool_factory_selects_durable_store(self):
        cur = _pg_mock_cursor(fetchone_return=(1,))
        pool, _conn = _pg_mock_pool(cur)
        pipeline = build_pipeline_from_config(
            AppConfig(session_evidence_reuse_enabled=True),
            session_evidence_pool_factory=lambda: pool,
        )
        coordinator = pipeline.session_evidence_coordinator
        assert coordinator.enabled is True
        assert isinstance(coordinator.store, PostgresSessionEvidenceStore)

    def test_enabled_without_pool_factory_falls_back_to_in_memory(self):
        pipeline = build_pipeline_from_config(AppConfig(session_evidence_reuse_enabled=True))
        coordinator = pipeline.session_evidence_coordinator
        assert coordinator.enabled is True
        assert isinstance(coordinator.store, InMemorySessionEvidenceStore)

    def test_enabled_with_pool_factory_but_missing_table_disables_reuse(self):
        """Review 082: the coordinator stays enabled (metrics keep flowing)
        but its store must be a NullSessionEvidenceStore -- no in-memory
        reuse fallback -- so every turn falls open to full retrieval."""
        cur = _pg_mock_cursor(fetchone_return=None)  # table missing
        pool, _conn = _pg_mock_pool(cur)
        pipeline = build_pipeline_from_config(
            AppConfig(session_evidence_reuse_enabled=True),
            session_evidence_pool_factory=lambda: pool,
        )
        coordinator = pipeline.session_evidence_coordinator
        assert coordinator.enabled is True
        assert isinstance(coordinator.store, NullSessionEvidenceStore)
        assert not isinstance(coordinator.store, InMemorySessionEvidenceStore)


# ===================================================================== #
# 8. plan_dimensions helper
# ===================================================================== #


def test_plan_dimensions_reads_branch_names():
    plan = _two_branch_plan()
    assert plan_dimensions(plan) == ("branch_a", "branch_b")


# ===================================================================== #
# 9. Migration file: unapplied, idempotent, no destructive SQL
# ===================================================================== #


def _read_migration() -> str:
    path = os.path.join(_backend_dir, "news_backend", "migrations", "news_session_evidence.sql")
    with open(path) as fh:
        return fh.read()


def _sql_statements_only(sql: str) -> str:
    """Strip ``--`` comments so a mention of DROP/TRUNCATE in prose doesn't
    trip the destructive-statement check (mirrors test_migrations.py's own
    _strip_sql_comments helper)."""
    import re as _re

    return "\n".join(_re.sub(r"--.*$", "", line) for line in sql.splitlines())


class TestSessionEvidenceMigration:
    def test_not_referenced_by_session_store_startup_path(self):
        import news_backend.services.session_store as store_module

        assert "news_session_evidence" not in store_module._SCHEMA_PATH.name

    def test_idempotent_create_if_not_exists(self):
        sql = _read_migration()
        assert "CREATE TABLE IF NOT EXISTS news_session_evidence" in sql
        assert "CREATE INDEX IF NOT EXISTS" in sql

    def test_no_destructive_statements(self):
        sql = _sql_statements_only(_read_migration()).upper()
        assert "DROP TABLE" not in sql
        assert "DROP COLUMN" not in sql
        assert "TRUNCATE" not in sql

    def test_transaction_wrapped(self):
        sql = _read_migration()
        assert "BEGIN;" in sql
        assert "COMMIT;" in sql

    def test_has_expected_columns(self):
        sql = _read_migration()
        for column in (
            "session_id", "topic_key", "evidence_version", "resolved_topic",
            "doc_ids", "covered_dimensions", "evidence_summary", "fingerprint",
            "retrieved_at", "expires_at",
        ):
            assert column in sql

    def test_primary_key_matches_source_doc_schema(self):
        sql = _read_migration()
        assert "PRIMARY KEY (session_id, topic_key)" in sql

    def test_cascades_from_news_sessions(self):
        sql = _read_migration()
        assert "REFERENCES news_sessions(session_id)" in sql
        assert "ON DELETE CASCADE" in sql
