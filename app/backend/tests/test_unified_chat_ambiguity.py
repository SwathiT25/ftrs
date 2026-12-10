"""Ambiguous-term handling, tolerant retrieval assessment and reading_note."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from unified_chat.budgets import RequestBudget
from unified_chat.config import UnifiedConfig
from unified_chat.contracts import (
    BranchResult, BranchStatus, ChatMode, RequestContext, TimeScope, UnifiedPlan,
)
from unified_chat.intake import IntakeAgent
from unified_chat.llm import UnifiedYuktaLLM
from unified_chat.orchestrator import (
    RetrievalAssessment, SourceAssessment, UnifiedOrchestrator,
)
from unified_chat.service import RuntimeStages, UnifiedChatService

from .test_unified_chat_llm import _hybrid_plan_payload, _request_context
from .test_unified_chat_service import (
    _context, _item, _ResearchIntake, _source_plan, _UnavailableRepository,
)
from .test_unified_chat_synthesis import _context as _syn_context
from .test_unified_chat_synthesis import _evidence, _plan as _syn_plan
from unified_chat.synthesis import FinalSynthesizer


@pytest.fixture(autouse=True)
def _no_support_grading(monkeypatch):
    """These tests count the answer's own LLM calls; the support grading call (support.py) is tested on its own."""
    monkeypatch.setenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", "colour")


def _plan() -> UnifiedPlan:
    return UnifiedPlan.model_validate(_hybrid_plan_payload())


def _branches(news_items=(), social_items=()):
    return {
        "news": BranchResult(source="news", status=BranchStatus.COMPLETE if news_items else BranchStatus.NO_HITS,
                             evidence=tuple(news_items)),
        "social": BranchResult(source="social", status=BranchStatus.COMPLETE if social_items else BranchStatus.NO_HITS,
                               evidence=tuple(social_items)),
    }


def test_assessment_missing_empty_source_succeeds():
    branches = _branches(news_items=(_item("news", "news-1", "n1"),))
    raw = RetrievalAssessment(news=SourceAssessment(relevant_evidence_ids=("N-001",)))
    out = UnifiedOrchestrator._validate_assessment(raw, _plan(), branches)
    assert out.news.relevant_evidence_ids == ("N-001",)
    assert out.social == SourceAssessment()
    assert out.social.retry_plan is None and not out.social.unassessed


def test_assessment_missing_non_empty_source_keeps_evidence_and_marks_unassessed():
    branches = _branches(news_items=(_item("news", "news-1", "n1"),),
                         social_items=(_item("social", "social-1", "s1"),))
    raw = RetrievalAssessment(news=SourceAssessment(relevant_evidence_ids=("N-001",)))
    out = UnifiedOrchestrator._validate_assessment(raw, _plan(), branches)
    assert out.social.unassessed is True
    assert out.social.relevant_evidence_ids == ()


def test_assessment_unauthorized_extra_key_is_dropped(caplog):
    plan = _plan().model_copy(update={"social": None})
    branches = {"news": _branches(news_items=(_item("news", "news-1", "n1"),))["news"]}
    raw = RetrievalAssessment(news=SourceAssessment(relevant_evidence_ids=("N-001",)),
                              social=SourceAssessment())
    with caplog.at_level("INFO"):
        out = UnifiedOrchestrator._validate_assessment(raw, plan, branches)
    assert out.social is None
    assert "unauthorized source key" in caplog.text


def test_assessment_unknown_ids_still_raise():
    import pytest
    from unified_chat.orchestrator import UnifiedPlanError
    raw = RetrievalAssessment(news=SourceAssessment(relevant_evidence_ids=("N-999",)))
    with pytest.raises(UnifiedPlanError):
        UnifiedOrchestrator._validate_assessment(raw, _plan(), _branches())


def test_assess_retrieval_missing_social_needs_no_repair_call():
    calls = []

    def completion(_prompt, cap):
        calls.append(cap)
        return json.dumps({"news": {"relevant_evidence_ids": ["N-001"]}})

    planner = UnifiedOrchestrator(UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=completion))
    result = asyncio.run(planner.assess_retrieval(
        context=_request_context(ChatMode.HYBRID), plan=_plan(),
        branches=_branches(news_items=(_item("news", "news-1", "n1"),)), budget=RequestBudget()))
    assert calls == [1600]
    assert result.news.relevant_evidence_ids == ("N-001",)
    assert result.social == SourceAssessment()


def test_refine_relevance_keeps_unassessed_branch_evidence():
    class Repairer:
        async def assess_retrieval(self, *, plan, branches, **_):
            return UnifiedOrchestrator._validate_assessment(
                RetrievalAssessment(news=SourceAssessment(relevant_evidence_ids=("N-001",))),
                plan, branches)

    service = UnifiedChatService(
        repository=_UnavailableRepository(),
        stages=RuntimeStages(planner=None, adapters={}, reasoners={}, synthesizer=None, repairer=Repairer()),
        intake=_ResearchIntake(), config=UnifiedConfig(enabled=True, hybrid_enabled=True))
    plan = UnifiedPlan(standalone_query="q", india_relevance="n/a", route="analysis",
                       news=_source_plan("news", "nq"), social=_source_plan("social", "sq"))
    branches = _branches(news_items=(_item("news", "nq", "n1"),), social_items=(_item("social", "sq", "s1"),))
    _, out, _ = asyncio.run(service._refine_relevance(
        _context(ChatMode.HYBRID), plan, branches, {}, RequestBudget(max_model_attempts=9),
        UnifiedConfig(enabled=True, hybrid_enabled=True)))
    assert len(out["social"].evidence) == 1
    assert any("unassessed" in v for v in out["social"].limitations)


def test_reading_note_optional_and_round_trips():
    assert _plan().reading_note is None
    payload = {**_hybrid_plan_payload(), "reading_note": "Searched 'Dipke' as a name and as 'deepfake'."}
    plan = UnifiedPlan.model_validate(payload)
    again = UnifiedPlan.model_validate(json.loads(plan.model_dump_json()))
    assert again.reading_note == payload["reading_note"]
    assert UnifiedPlan.model_validate({**_hybrid_plan_payload(), "reading_note": "  "}).reading_note is None


def test_service_prefixes_answer_with_reading_note():
    class Planner:
        async def plan(self, **_):
            return UnifiedPlan(standalone_query="Dipke statement on Modi", india_relevance="n/a",
                               route="analysis", news=_source_plan("news", "nq"),
                               reading_note="Searched 'Dipke' as a name and as 'deepfake_x'.")

    class Adapter:
        async def retrieve(self, *, plan, **_):
            return BranchResult(source="news", status=BranchStatus.COMPLETE,
                                evidence=(_item("news", plan.subqueries[0].id, "n1"),))

    class Synth:
        async def single_source(self, **_):
            return {"answer_markdown": "Found it [N-001].", "citations": [], "status": "complete"}

        synthesize = single_source

    service = UnifiedChatService(
        repository=_UnavailableRepository(),
        stages=RuntimeStages(planner=Planner(), adapters={"news": Adapter()}, reasoners={}, synthesizer=Synth()),
        intake=_ResearchIntake(), config=UnifiedConfig(enabled=True))
    result = asyncio.run(service._execute(_context(ChatMode.NEWS), [], RequestBudget(max_model_attempts=6, max_output_tokens=9000),
                                          {"selected": "news"}))
    assert result["answer_markdown"] == (
        "_Read as: Searched 'Dipke' as a name and as 'deepfake\\_x'._\n\nFound it [N-001].")
    assert result["resolved_question"]["reading_note"].startswith("Searched 'Dipke'")
    assert not any("Read as" in str(c) for c in result["citations"])


def test_planner_prompt_has_keep_literal_term_rule():
    seen = []

    def completion(prompt, _cap):
        seen.append(prompt)
        return json.dumps(_hybrid_plan_payload())

    planner = UnifiedOrchestrator(UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=completion))
    asyncio.run(planner.plan(_request_context(ChatMode.HYBRID), [], RequestBudget()))
    assert "NEVER replace the user's term" in seen[0]
    assert "Modi deepfake statement" in seen[0] and "reading_note" in seen[0]


def test_synthesis_prompts_have_ambiguity_rule():
    seen = []

    def completion(prompt, _cap):
        seen.append(prompt)
        return "Answer [N-001]."

    cfg = UnifiedConfig(enabled=True)
    synth = FinalSynthesizer(UnifiedYuktaLLM(config=cfg, offline_call=completion), cfg)
    news = BranchResult(source="news", status=BranchStatus.COMPLETE, evidence=(_evidence("news", "N-001"),))
    social = BranchResult(source="social", status=BranchStatus.COMPLETE, evidence=(_evidence("social", "S-001"),))
    asyncio.run(synth.synthesize(_syn_context(), _syn_plan(), {"news": news, "social": social}, {}, RequestBudget()))
    asyncio.run(synth.synthesize(_syn_context(ChatMode.NEWS),
        UnifiedPlan(standalone_query="q", news=_syn_plan().news, india_relevance="n/a", route="analysis"),
        {"news": news}, {}, RequestBudget()))
    assert len(seen) == 2
    for prompt in seen:
        assert "only one reading of an ambiguous" in prompt
        assert "there are no reports of X" in prompt


def test_intake_prompt_has_clarify_rule():
    now = datetime(2026, 10, 6, 15, tzinfo=timezone.utc)
    context = RequestContext(owner_id="1", submitted_query="asdf qwer", mode="hybrid", request_id=uuid4(),
                             as_of=now, scope=TimeScope(as_of=now, strict=False, mode="intake_pending"),
                             deadline=10**12)
    seen = []

    def model(prompt, _tokens):
        seen.append(prompt)
        return json.dumps({"action": "clarify", "answer_markdown": "What do you mean by 'asdf qwer'?"})

    llm = UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=model)
    decision = asyncio.run(IntakeAgent(llm).assess(context, [], RequestBudget()))
    assert decision.action == "clarify"
    assert "unintelligible even after considering typos and proper names" in seen[0]
    assert "Do NOT clarify for a term that has plausible readings" in seen[0]
