"""T52 offline specialist-routing and direct-synthesis safety tests."""

from __future__ import annotations

import os
import json
import sys
from dataclasses import replace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from rag_pipeline_updated.contracts import AnalysisBranch, QueryPlan, Subquery
from rag_pipeline_updated.retrieval import EvidenceChunk, EvidencePack, SearchHit
from rag_pipeline_updated.reasoning import EvidenceRenderConfig, render_evidence_payload
from rag_pipeline_updated.reasoning import EvidenceReasoner
from rag_pipeline_updated.specialist_reasoning import (
    SPECIALIST_ORDER,
    SpecialistCoordinator,
    SpecialistReasoningConfig,
    choose_specialist_route,
)


def _sq(identifier: str, *, dependencies: tuple[str, ...] = ()) -> Subquery:
    return Subquery(
        id=identifier, question="What happened?", semantic_query="what happened",
        keyword_query="what happened", entities_and_aliases=(), date_range="",
        metadata_filters={}, priority="MEDIUM", dependencies=dependencies,
        purpose="facts", expected_evidence=("date",), relevance_to_original_query="yes",
    )


def _plan(branches, *, profile: str | None = "focused", query_type=("factual",), ambiguities=()):
    return QueryPlan(
        original_query="What happened?", normalized_query="what happened", as_of="2026-01-01",
        query_type=query_type, interpreted_objective={} if profile is None else {"plan_profile": profile},
        ambiguities=ambiguities, time_scope={}, principal_actors=(), secondary_actors=(),
        lens_allocation=(), india_relevance=type("IR", (), {"level": 0, "reason": "n/a", "treatment": "none"})(),
        central_scenario=type("CS", (), {"core_event_or_relationship": "x", "direct_effects": (), "reciprocal_effects": (), "key_mechanisms": (), "uncertainties": ()})(),
        analysis_branches=tuple(branches), scenario_matrix=(), critical_facts_to_establish=(),
        competing_interpretations_to_test=(), future_indicators=(), suggested_retrieval_order=(),
    )


def _pack(
    plan: QueryPlan,
    *ids: str,
    degradations=(),
    chunk_text="The event happened on 2026-01-01.",
    doc_ids: tuple[str, ...] | None = None,
) -> EvidencePack:
    chunks = tuple(
        EvidenceChunk(
            hit=SearchHit(
                doc_id=(doc_ids[index] if doc_ids is not None else f"doc-{identifier}"),
                chunk_id=None, article_id=1, sourceurl="https://example.test/a",
                content_hash="h", source_domain="example.test", heading="h", chunk_text=chunk_text,
                score=1.0, source={}, source_table="scraped_articles",
            ), context_role="primary", seed_chunk_ids=(f"doc-{identifier}",),
            subquery_ids=(identifier,), seed_rank=1,
        )
        for index, identifier in enumerate(ids)
    )
    return EvidencePack(query_plan=plan, subquery_results=(), seeds=(), chunks=chunks, degradations=tuple(degradations))


def _memo(specialist: str, subquery_id: str, doc_id: str) -> str:
    import json
    return json.dumps({
        "specialist": specialist, "analysis": "supported facts", "covered_subqueries": [subquery_id],
        "evidence_doc_ids": [doc_id], "uncertainties": [], "cross_branch_implications": [],
    })


def test_profile_and_mandatory_branches_route_without_keyword_text():
    branches = (
        AnalysisBranch("causal_drivers", "HIGH", (_sq("cause"),)),
        AnalysisBranch("impacts", "HIGH", (_sq("impact"),)),
        AnalysisBranch("future_indicators", "HIGH", (_sq("future"),)),
    )
    decision = choose_specialist_route(
        _pack(_plan(branches, profile="strategic", query_type=("causal",)), "cause", "impact", "future")
    )
    assert decision.mode == "specialists"
    assert decision.selected_specialists == SPECIALIST_ORDER
    assert decision.subquery_lenses == {
        "cause": SPECIALIST_ORDER, "impact": SPECIALIST_ORDER, "future": SPECIALIST_ORDER,
    }
    assert "keyword_fallback:cause" not in decision.signals


def test_unknown_branch_uses_deterministic_keyword_fallback_and_keeps_specialists():
    branch = AnalysisBranch("unclassified branch", "HIGH", (_sq("sq1"),))
    decision = choose_specialist_route(_pack(_plan((branch,), profile=None, query_type=()), "sq1"))
    assert decision.mode == "specialists"
    assert "keyword_fallback:sq1" in decision.signals
    assert "ambiguous_branch_boundary:specialists_preserved" in decision.signals


def test_direct_synthesis_requires_narrow_safe_factual_evidence():
    branch = AnalysisBranch("factual_baseline", "HIGH", (_sq("sq1"),))
    decision = choose_specialist_route(_pack(_plan((branch,), profile="focused"), "sq1"))
    assert decision.mode == "direct_synthesis"
    assert decision.selected_specialists == ()
    assert decision.reason == "focused_factual_single_branch_with_direct_evidence"

    boundary = AnalysisBranch("factual_baseline", "HIGH", (_sq("sq1"), _sq("sq2")))
    boundary_decision = choose_specialist_route(_pack(_plan((boundary,), profile="focused"), "sq1", "sq2"))
    assert boundary_decision.mode == "specialists"


def test_empty_query_type_cannot_enter_direct_synthesis():
    branch = AnalysisBranch("factual_baseline", "HIGH", (_sq("sq1"),))
    decision = choose_specialist_route(_pack(_plan((branch,), profile="focused", query_type=()), "sq1"))
    assert decision.mode == "specialists"


def test_unrecognized_query_type_cannot_select_a_focused_profile():
    branch = AnalysisBranch("factual_baseline", "HIGH", (_sq("sq1"),))
    decision = choose_specialist_route(
        _pack(_plan((branch,), profile="focused", query_type=("model-injected",)), "sq1")
    )
    assert decision.profile is None
    assert decision.profile_source == "ambiguous_query_type"
    assert decision.mode == "specialists"


def test_legacy_query_type_aliases_cannot_derive_a_validated_profile():
    branch = AnalysisBranch("factual_baseline", "HIGH", (_sq("sq1"),))
    for alias in ("scenario-based", "policy-oriented", "risk-oriented"):
        decision = choose_specialist_route(
            _pack(_plan((branch,), profile="focused", query_type=(alias,)), "sq1")
        )
        assert decision.profile is None
        assert decision.profile_source == "ambiguous_query_type"


def test_adaptive_routing_rollback_keeps_keyword_only_specialists():
    branch = AnalysisBranch("factual_baseline", "HIGH", (_sq("sq1"),))
    evidence = _pack(_plan((branch,), profile="focused", query_type=("factual",)), "sq1")
    decision = choose_specialist_route(evidence, adaptive_routing_enabled=False)
    assert decision.mode == "specialists"
    assert decision.reason == "legacy_keyword_only_routing"
    assert decision.profile is None
    assert decision.subquery_lenses["sq1"] == ("facts_timeline",)


def test_adaptive_routing_rollback_config_keeps_specialist_call_enabled():
    branch = AnalysisBranch("factual_baseline", "HIGH", (_sq("sq1"),))
    calls: list[str] = []
    result = SpecialistCoordinator(
        SpecialistReasoningConfig(
            endpoint="http://offline", model="offline", adaptive_routing_enabled=False
        ),
        specialist_callable=lambda specialist, payload: calls.append(specialist)
        or _memo(specialist, "sq1", "doc-sq1"),
    ).run(_pack(_plan((branch,), profile="focused", query_type=("factual",)), "sq1"))
    assert result.routing["mode"] == "specialists"
    assert result.routing["reason"] == "legacy_keyword_only_routing"
    assert calls == ["facts_timeline"]


def test_adaptive_routing_env_flag_defaults_on_and_can_roll_back(monkeypatch):
    from news_backend.services.env_config import app_config_from_env

    monkeypatch.delenv("RAG_ADAPTIVE_SPECIALISTS_ENABLED", raising=False)
    assert app_config_from_env().adaptive_specialists_enabled is True
    monkeypatch.setenv("RAG_ADAPTIVE_SPECIALISTS_ENABLED", "false")
    assert app_config_from_env().adaptive_specialists_enabled is False


def test_non_factual_canonical_branch_cannot_enter_direct_synthesis():
    branch = AnalysisBranch("causal_drivers", "HIGH", (_sq("sq1"),))
    decision = choose_specialist_route(_pack(_plan((branch,), profile="focused"), "sq1"))
    assert decision.mode == "specialists"


def test_unusable_t51_rendered_evidence_cannot_enter_direct_synthesis():
    branch = AnalysisBranch("factual_baseline", "HIGH", (_sq("sq1"),))
    decision = choose_specialist_route(_pack(_plan((branch,), profile="focused"), "sq1", chunk_text=""))
    assert decision.mode == "specialists"


def test_low_confidence_t51_fallback_cannot_enter_direct_synthesis():
    branch = AnalysisBranch("factual_baseline", "HIGH", (_sq("sq1"),))
    decision = choose_specialist_route(
        _pack(_plan((branch,), profile="focused"), "sq1", chunk_text="Evidence.")
    )
    assert decision.mode == "specialists"


def test_direct_gate_uses_effective_render_config():
    branch = AnalysisBranch("factual_baseline", "HIGH", (_sq("sq1"),))
    evidence = _pack(_plan((branch,), profile="focused"), "sq1")
    limited = EvidenceRenderConfig(max_total_chars=1)
    decision = choose_specialist_route(evidence, limited)
    assert decision.mode == "specialists"


def test_direct_gate_rejects_omitted_same_subquery_raw_chunk():
    branch = AnalysisBranch("factual_baseline", "HIGH", (_sq("sq1"),))
    evidence = _pack(
        _plan((branch,), profile="focused"),
        "sq1", "sq1",
        doc_ids=("doc-usable", "doc-omitted"),
    )
    first_chunk_chars = len("The event happened on 2026-01-01.")
    rendered = render_evidence_payload(
        evidence,
        EvidenceRenderConfig(max_total_chars=first_chunk_chars),
    )
    assert rendered.included_doc_ids == ("doc-usable",)
    assert "doc-omitted:omitted_total_char_limit" in rendered.truncation_notes
    decision = choose_specialist_route(
        evidence,
        EvidenceRenderConfig(max_total_chars=first_chunk_chars),
    )
    assert decision.mode == "specialists"
    assert decision.selected_specialists


def test_direct_gate_rejects_omitted_colon_doc_id_same_subquery():
    branch = AnalysisBranch("factual_baseline", "HIGH", (_sq("sq1"),))
    evidence = _pack(
        _plan((branch,), profile="focused"),
        "sq1", "sq1",
        doc_ids=("doc-usable", "doc:42"),
    )
    first_chunk_chars = len("The event happened on 2026-01-01.")
    rendered = render_evidence_payload(
        evidence,
        EvidenceRenderConfig(max_total_chars=first_chunk_chars),
    )
    assert rendered.included_doc_ids == ("doc-usable",)
    assert "doc:42:omitted_total_char_limit" in rendered.truncation_notes
    decision = choose_specialist_route(
        evidence,
        EvidenceRenderConfig(max_total_chars=first_chunk_chars),
    )
    assert decision.mode == "specialists"


def test_profileless_canonical_branch_keeps_facts_lens():
    branch = AnalysisBranch("policy_options", "HIGH", (_sq("sq1"),))
    decision = choose_specialist_route(_pack(_plan((branch,), profile=None, query_type=()), "sq1"))
    assert "facts_timeline" in decision.subquery_lenses["sq1"]
    assert "scenarios_policy" in decision.subquery_lenses["sq1"]


def test_unknown_branch_unions_profile_and_keyword_fallback():
    branch = AnalysisBranch("unclassified branch", "HIGH", (
        replace(_sq("sq1"), question="What is the policy response?"),
    ))
    decision = choose_specialist_route(_pack(_plan((branch,), profile="focused"), "sq1"))
    assert "facts_timeline" in decision.subquery_lenses["sq1"]
    assert "scenarios_policy" in decision.subquery_lenses["sq1"]
    assert "keyword_fallback:sq1" in decision.signals


def test_model_injected_profile_cannot_override_causal_query_type():
    branch = AnalysisBranch("causal_drivers", "HIGH", (_sq("sq1"),))
    decision = choose_specialist_route(
        _pack(_plan((branch,), profile="focused", query_type=("causal",)), "sq1")
    )
    assert decision.profile == "strategic"
    assert decision.profile_source == "validated_query_type"
    assert "actors_causality" in decision.subquery_lenses["sq1"]


def test_direct_path_skips_calls_and_reports_measurable_metadata():
    branch = AnalysisBranch("factual_baseline", "HIGH", (_sq("sq1"),))
    calls: list[str] = []
    coordinator = SpecialistCoordinator(
        SpecialistReasoningConfig(endpoint="http://offline", model="offline"),
        specialist_callable=lambda specialist, payload: calls.append(specialist) or "{}",
    )
    result = coordinator.run(_pack(_plan((branch,), profile="focused"), "sq1"))
    assert calls == []
    assert result.routing["mode"] == "direct_synthesis"
    assert result.routing["skipped_specialist_calls"] == 1
    assert "specialists:skipped:direct_synthesis_safe" in result.degradations


def test_boundary_case_runs_specialist_and_preserves_subquery_coverage_proxy():
    branches = (
        AnalysisBranch("factual_baseline", "HIGH", (_sq("sq1"),)),
        AnalysisBranch("causal_drivers", "HIGH", (_sq("sq2"),)),
    )
    calls: list[str] = []
    coordinator = SpecialistCoordinator(
        SpecialistReasoningConfig(endpoint="http://offline", model="offline", workers=1),
        specialist_callable=lambda specialist, payload: (
            calls.append(specialist), _memo(specialist, "sq1" if specialist == "facts_timeline" else "sq2", "doc-sq1" if specialist == "facts_timeline" else "doc-sq2")
        )[1],
    )
    result = coordinator.run(_pack(_plan(branches, profile="focused"), "sq1", "sq2"))
    assert result.routing["mode"] == "specialists"
    assert len(calls) == len(result.packets) == 2
    assert {item for memo in result.memos for item in memo.covered_subqueries} == {"factual_baseline", "causal_drivers"}
    assert set(result.routing["subquery_lenses"]) == {"sq1", "sq2"}


def test_direct_vs_specialist_offline_quality_proxy_is_non_inferior():
    """Final-answer citation support/coverage stay intact while calls drop."""
    branch = AnalysisBranch("factual_baseline", "HIGH", (_sq("sq1"),))
    plan = _plan((branch,), profile="focused")
    evidence = _pack(plan, "sq1")

    answer_json = json.dumps({
        "answer_markdown": "The event happened on 2026-01-01. [C1]",
        "citations": [{"marker": "C1", "doc_ids": ["doc-sq1"]}],
        "limitations": [], "covered_subqueries": ["sq1"], "unsupported_subqueries": [],
    })

    def answer_quality(answer):
        cited_doc_ids = {doc_id for citation in answer.draft.citations for doc_id in citation.doc_ids}
        supported_subqueries = {
            subquery_id
            for chunk in evidence.chunks
            if chunk.hit.doc_id in cited_doc_ids
            for subquery_id in chunk.subquery_ids
        }
        assert answer.text
        assert "https://example.test/a" in answer.text
        return len(answer.draft.citations), supported_subqueries

    synthesizer = lambda payload: answer_json
    direct_calls: list[str] = []
    direct_answer = EvidenceReasoner(
        synthesizer=synthesizer, specialist_coordinator=SpecialistCoordinator(
            SpecialistReasoningConfig(endpoint="http://offline", model="offline"),
            specialist_callable=lambda specialist, payload: direct_calls.append(specialist) or "{}",
        ),
    ).answer(evidence)
    specialist_evidence = _pack(_plan((branch,), profile="focused", ambiguities=("boundary",)), "sq1")
    specialist_calls: list[str] = []
    specialist_answer = EvidenceReasoner(
        synthesizer=synthesizer, specialist_coordinator=SpecialistCoordinator(
            SpecialistReasoningConfig(endpoint="http://offline", model="offline", workers=1),
            specialist_callable=lambda specialist, payload: specialist_calls.append(specialist)
            or _memo(specialist, "sq1", "doc-sq1"),
        ),
    ).answer(specialist_evidence)
    direct_quality = answer_quality(direct_answer)
    specialist_quality = answer_quality(specialist_answer)
    assert direct_quality[0] >= specialist_quality[0]
    assert direct_quality[1] >= specialist_quality[1]
    assert direct_answer.specialist_routing["skipped_specialist_calls"] == 1
    assert direct_calls == []
    assert len(specialist_calls) == 1
