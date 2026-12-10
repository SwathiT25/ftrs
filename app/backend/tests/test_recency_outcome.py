from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from datetime import date, datetime, timezone

_BACKEND = os.path.join(os.path.dirname(__file__), "..")
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)
if os.path.dirname(__file__) not in sys.path:
    sys.path.insert(0, os.path.dirname(__file__))

from rag_pipeline_updated.recency import RecencyOutcome, compute_recency_outcome, merge_recency_outcomes
from rag_pipeline_updated.reasoning import AnswerDraft, EvidenceRenderConfig, _enforce_recency_disclosure, render_evidence_payload
from rag_pipeline_updated.retrieval import EvidenceChunk, EvidencePack, SearchHit
from rag_pipeline_updated.session_evidence import InMemorySessionEvidenceStore, SessionEvidenceCoordinator
from rag_pipeline_updated.temporal_intent import TemporalIntent, TemporalPlanIntent
from test_citation_doc_id import _make_plan, _make_subquery


def _hit(doc_id: str, published_at: str | None) -> SearchHit:
    source = {
        "chunk_id": f"scraped_articles-{doc_id}-0000", "article_id": int(doc_id),
        "sourceurl": f"https://example.test/{doc_id}", "source_domain": "example.test",
        "chunk_number": 0, "chunk_count": 1, "content_hash": f"hash-{doc_id}",
        "heading": "Heading", "chunk_text": "text",
        "published_at_confidence": "verified", "published_at_source": "rss",
    }
    if published_at is not None:
        source["published_at"] = published_at
    return SearchHit.from_opensearch({"_id": source["chunk_id"], "_score": 1.0, "_source": source})


def _temporal(mode: str = "default_recent") -> TemporalPlanIntent:
    intent = TemporalIntent(
        mode=mode, start_date=date(2026, 6, 4), end_date=date(2026, 9, 1),
        as_of="2026-09-01", source="application",
    )
    return TemporalPlanIntent(query_intent=intent, subquery_intents={}, branch_intents={})


def test_outcome_is_json_safe_and_counts_recent_older_unknown_and_anomaly():
    hits = (
        _hit("1", "2026-08-20T00:00:00Z"),
        _hit("2", "2026-01-01T00:00:00Z"),
        _hit("3", None),
        _hit("4", "2026-09-02T00:00:00Z"),
    )
    outcome = compute_recency_outcome(
        temporal_plan=_temporal(), candidate_hits=hits, selected_hits=(hits[0], hits[1], hits[3]),
        recent_candidate_ids={hits[0].doc_id, hits[4 - 1].doc_id}, enabled=True,
    )
    json.dumps(outcome.to_dict())
    assert outcome.code == "date_anomaly"
    assert outcome.recent_candidate_count == 2
    assert outcome.older_candidate_count == 1
    assert outcome.recent_selected_count == 2
    assert outcome.older_selected_count == 1
    assert outcome.unknown_publication_date_count == 1
    assert outcome.anomaly_count == 1
    assert outcome.provenance == "application"


def test_explicit_historical_scope_carries_historical_mode_not_default_recent_wording():
    hit = _hit("5", "2020-01-01T00:00:00Z")
    outcome = compute_recency_outcome(
        temporal_plan=_temporal("historical"), candidate_hits=(hit,), selected_hits=(hit,), enabled=True,
    )
    assert outcome.temporal_mode == "historical"
    assert outcome.code == "explicit_scope_evidence"
    assert "recent" not in outcome.fallback_reason


def test_mixed_scope_with_recent_branch_discloses_older_fallback():
    recent = _temporal("default_recent").query_intent
    historical = TemporalIntent(
        mode="historical", start_date=date(2000, 1, 1), end_date=date(2020, 12, 31),
        as_of="2026-09-01", source="application",
    )
    mixed = TemporalPlanIntent(
        query_intent=TemporalIntent(mode="mixed", as_of="2026-09-01", source="application"),
        subquery_intents={"recent": recent, "history": historical},
        branch_intents={},
    )
    old = _hit("6", "2019-01-01T00:00:00Z")
    outcome = compute_recency_outcome(
        temporal_plan=mixed, candidate_hits=(old,), selected_hits=(old,),
        recent_candidate_ids=set(), enabled=True,
    )
    assert outcome.code == "older_evidence_fallback"
    assert outcome.fallback_reason == "no_recent_selected_evidence"


def test_merged_recency_counts_union_overlapping_cached_and_delta_documents():
    cached = RecencyOutcome(
        code="recent_evidence", temporal_mode="default_recent", as_of="2026-09-01",
        recent_candidate_count=2, recent_selected_count=1,
        candidate_ids=("a", "b"), recent_candidate_ids=("a", "b"), selected_ids=("a",),
    )
    delta = RecencyOutcome(
        code="recent_evidence", temporal_mode="default_recent", as_of="2026-09-01",
        recent_candidate_count=2, recent_selected_count=2,
        candidate_ids=("b", "c"), recent_candidate_ids=("b", "c"), selected_ids=("b", "c"),
    )
    merged = merge_recency_outcomes(cached, delta)
    assert merged.recent_candidate_count == 3
    assert merged.recent_selected_count == 3


def test_required_recency_disclosure_is_added_after_model_validation():
    outcome = RecencyOutcome(
        code="older_evidence_fallback", temporal_mode="default_recent",
        fallback_reason="no_recent_selected_evidence",
    )
    sq = _make_subquery("sq1")
    plan = replace(_make_plan(sq), temporal_intent=_temporal())
    evidence = EvidencePack(query_plan=plan, subquery_results=(), seeds=(), chunks=(), degradations=(), recency_outcome=outcome)
    draft = AnswerDraft("answer", (), (), ("sq1",), ())
    enforced = _enforce_recency_disclosure(draft, evidence)
    assert len(enforced.limitations) == 1
    assert enforced.limitations[0].startswith("Application recency state:")


def test_full_session_reuse_recomputes_recency_outcome():
    sq = _make_subquery("sq1")
    plan = replace(_make_plan(sq), temporal_intent=_temporal())
    hit = _hit("10", "2026-08-20T00:00:00Z")
    chunk = EvidenceChunk(hit=hit, context_role="primary", seed_chunk_ids=(), subquery_ids=("sq1",), seed_rank=1)
    original_outcome = compute_recency_outcome(
        temporal_plan=plan.temporal_intent, candidate_hits=(hit,), selected_hits=(hit,),
        recent_candidate_ids={hit.doc_id}, enabled=True,
    )
    evidence = EvidencePack(
        query_plan=plan, subquery_results=(), seeds=(), chunks=(chunk,), degradations=(),
        recency_outcome=original_outcome,
    )
    coordinator = SessionEvidenceCoordinator(
        store=InMemorySessionEvidenceStore(), enabled=True, recency_policy_enabled=True,
    )
    coordinator.record(session_id="sid", query="topic", plan=plan, evidence=evidence)
    prep = coordinator.prepare(session_id="sid", query="topic", plan=plan)
    reused = coordinator.merge(prep, None)
    assert reused.recency_outcome is not None
    assert reused.recency_outcome.provenance == "application"
    assert reused.recency_outcome.recent_selected_count == 1


def test_rendered_synthesis_state_is_structured_and_application_owned():
    sq = _make_subquery("sq1")
    plan = replace(_make_plan(sq), temporal_intent=_temporal("historical"))
    hit = _hit("20", "2020-01-01T00:00:00Z")
    outcome = compute_recency_outcome(
        temporal_plan=plan.temporal_intent, candidate_hits=(hit,), selected_hits=(hit,),
        recent_candidate_ids=set(), enabled=True,
    )
    pack = EvidencePack(
        query_plan=plan,
        subquery_results=(),
        seeds=(),
        chunks=(EvidenceChunk(hit=hit, context_role="primary", seed_chunk_ids=(), subquery_ids=("sq1",), seed_rank=1),),
        degradations=(),
        recency_outcome=outcome,
    )
    rendered = render_evidence_payload(pack, EvidenceRenderConfig(extraction_enabled=False))
    payload = json.loads(rendered.payload)
    assert payload["recency_state"]["provenance"] == "application"
    assert payload["recency_state"]["temporal_mode"] == "historical"
    assert "explanation" not in payload["recency_state"]


def test_chat_span_attributes_are_available_for_evidence_without_answer():
    from rag_pipeline_updated.app_support import StageTimings, TimedRunResult
    from rag_pipeline_updated.time_context import FrozenClock, capture_time_context
    from test_turn_tracing import _load_chat_functions

    sq = _make_subquery("sq1")
    plan = replace(_make_plan(sq), temporal_intent=_temporal())
    hit = _hit("30", "2026-08-20T00:00:00Z")
    outcome = compute_recency_outcome(
        temporal_plan=plan.temporal_intent, candidate_hits=(hit,), selected_hits=(hit,),
        recent_candidate_ids={hit.doc_id}, enabled=True,
    )
    pack = EvidencePack(
        query_plan=plan, subquery_results=(), seeds=(),
        chunks=(EvidenceChunk(hit=hit, context_role="primary", seed_chunk_ids=(), subquery_ids=("sq1",), seed_rank=1),),
        degradations=(), recency_outcome=outcome,
    )
    result = TimedRunResult(
        ok=False, plan=plan, evidence=pack, answer=None, timings=StageTimings(),
        time_context=capture_time_context(FrozenClock(datetime(2026, 9, 1, tzinfo=timezone.utc))),
    )
    attrs = _load_chat_functions()(result)
    assert attrs["rag.request_now_utc"].startswith("2026-09-01T00:00:00")
    assert attrs["rag.recency_recent_candidates"] == 1
    assert attrs["rag.recency_recent_selected"] == 1
    assert attrs["rag.recency_anomaly_count"] == 0
