"""Offline contract tests for final answers, scope, and citation ownership."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from unified_chat.budgets import RequestBudget
from unified_chat.citations import build_registry, safe_source_url, validate_and_render
from unified_chat.config import UnifiedConfig
from unified_chat.contracts import (
    BranchResult, BranchStatus, ChatMode, EvidenceItem, RequestContext,
    RetrievalQuery, SourcePlan, TimeScope, TimestampPrecision, UnifiedPlan,
)
from unified_chat.llm import UnifiedLLMOutputError, UnifiedYuktaLLM
from unified_chat.synthesis import FinalSynthesizer


@pytest.fixture(autouse=True)
def _no_support_grading(monkeypatch):
    """These tests count the answer's own LLM calls; the support grading call (support.py) is tested on its own."""
    monkeypatch.setenv("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", "colour")


AS_OF = datetime(2026, 10, 6, 10, 0, tzinfo=timezone.utc)


def _context(mode: ChatMode = ChatMode.HYBRID, *, strict: bool = False) -> RequestContext:
    scope = TimeScope(
        as_of=AS_OF,
        start_utc=AS_OF - timedelta(hours=24),
        end_utc=AS_OF,
        strict=strict,
        mode="relative_window",
    )
    return RequestContext(
        owner_id="42", submitted_query="Summarize the flood reports and reactions",
        mode=mode, request_id=uuid4(), as_of=AS_OF, scope=scope, deadline=AS_OF.timestamp() + 90,
    )


def _evidence(source: str, evidence_id: str, *, precision=TimestampPrecision.VERIFIED, native_id=None) -> EvidenceItem:
    return EvidenceItem(
        id=evidence_id, source=source, native_id=native_id or evidence_id,
        title=f"{source.title()} item", url="https://example.org/story",
        text=f"ORIGINAL {source.upper()} EXCERPT: flood response details.",
        published_at=AS_OF - timedelta(hours=2), timestamp_precision=precision,
        subquery_id=f"{source}-q1", metadata={},
    )


def _plan() -> UnifiedPlan:
    return UnifiedPlan(
        standalone_query="Flood reports and public reactions",
        news=SourcePlan(source="news", subqueries=(RetrievalQuery(id="news-q1", semantic_query="reports", keyword_query="flood"),)),
        social=SourcePlan(source="social", subqueries=(RetrievalQuery(id="social-q1", semantic_query="reactions", keyword_query="flood"),)),
        india_relevance="No geographic restriction", route="analysis",
    )


def test_registry_enforces_current_mode_and_conflicting_duplicate_identity():
    item = _evidence("news", "N-1")
    with pytest.raises(ValueError, match="outside the current request mode"):
        build_registry([item], ChatMode.SOCIAL)
    with pytest.raises(ValueError, match="conflicting identity"):
        build_registry([item, _evidence("news", "N-1", native_id="another-article")], ChatMode.NEWS)
    with pytest.raises(ValueError, match="conflicting identity or content"):
        build_registry([item, item.model_copy(update={"text": "changed excerpt"})], ChatMode.NEWS)


def test_citation_validation_rejects_unknown_ids_links_and_unsafe_destinations():
    registry = build_registry([_evidence("news", "N-001")], ChatMode.NEWS)
    assert validate_and_render("Supported [N-001]", ["N-001"], registry) is not None
    assert validate_and_render("Uncited factual prose", [], registry) is None
    assert validate_and_render("Unsupported [N-999]", ["N-999"], registry) is None
    assert validate_and_render("Claim [N-001](https://attacker.example)", ["N-001"], registry) is None
    assert validate_and_render("Image ![x][target] [N-001]", ["N-001"], registry) is None
    assert validate_and_render("Go to www.attacker.example [N-001]", ["N-001"], registry) is None
    assert safe_source_url("javascript:alert(1)") is None
    assert safe_source_url("https://user:pass@example.org/path") is None
    assert safe_source_url("https://example.org/a_(b)") is None


def test_hybrid_synthesis_receives_original_evidence_and_returns_registry_citations():
    seen: list[str] = []

    def completion(prompt: str, _max_tokens: int) -> str:
        seen.append(prompt)
        return '{"answer_markdown":"News reports flooding [N-001], while some users posted reactions [S-001].","citation_ids":["N-001","S-001"]}'

    llm = UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=completion)
    branches = {
        "news": BranchResult(source="news", status=BranchStatus.COMPLETE, evidence=(_evidence("news", "N-001"),)),
        "social": BranchResult(source="social", status=BranchStatus.PARTIAL, evidence=(_evidence("social", "S-001"),), limitations=("Small sample",)),
    }
    result = asyncio.run(FinalSynthesizer(llm, UnifiedConfig(enabled=True)).synthesize(
        _context(), _plan(), branches, {}, RequestBudget(),
    ))

    assert len(seen) == 1
    assert "ORIGINAL NEWS EXCERPT" in seen[0]
    assert "ORIGINAL SOCIAL EXCERPT" in seen[0]
    assert "not a representative poll" in seen[0]
    assert result["status"] == "partial"
    assert [item["id"] for item in result["citations"]] == ["N-001", "S-001"]
    assert result["coverage"]["time"]["as_of_ist"].endswith("+05:30")
    assert result["coverage"]["social"]["queries"] == 1
    assert "Small sample" in result["coverage"]["social"]["limitations"]
    assert "Small sample" not in result["answer_markdown"]
    assert "ORIGINAL NEWS EXCERPT" not in str(result["coverage"])


def test_hybrid_evidence_budget_preserves_original_excerpts_from_both_sources():
    seen: list[str] = []

    def completion(prompt: str, _max_tokens: int) -> str:
        seen.append(prompt)
        return '{"answer_markdown":"News [N-001] and Social [S-001].","citation_ids":["N-001","S-001"]}'

    news_items = tuple(
        _evidence("news", f"N-{index:03d}").model_copy(update={"text": "N" * 12000})
        for index in range(1, 13)
    )
    social_item = _evidence("social", "S-001").model_copy(update={"text": "SOCIAL ORIGINAL EXCERPT " + "S" * 12000})
    config = UnifiedConfig(enabled=True, max_evidence_tokens=4000)
    branches = {
        "news": BranchResult(source="news", status=BranchStatus.COMPLETE, evidence=news_items),
        "social": BranchResult(source="social", status=BranchStatus.COMPLETE, evidence=(social_item,)),
    }

    result = asyncio.run(FinalSynthesizer(
        UnifiedYuktaLLM(config=config, offline_call=completion), config,
    ).synthesize(_context(), _plan(), branches, {}, RequestBudget()))

    assert len(seen) == 1
    assert "SOCIAL ORIGINAL EXCERPT" in seen[0]
    assert "\"source\":\"social\",\"title\":\"Social item\",\"original_excerpt\":\"SOCIAL ORIGINAL EXCERPT" in seen[0]
    assert "SOCIAL ORIGINAL EXCERPT" not in str(result["coverage"])


def test_answer_format_does_not_fail_turn_and_only_known_sources_are_attached():
    calls = 0

    def completion(_prompt: str, _max_tokens: int) -> str:
        nonlocal calls
        calls += 1
        return 'A report [N-001], with an unresolved marker [N-999].'

    branch = BranchResult(source="news", status=BranchStatus.COMPLETE, evidence=(_evidence("news", "N-001"),))
    result = asyncio.run(FinalSynthesizer(
        UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=completion),
        UnifiedConfig(enabled=True),
    ).synthesize(_context(ChatMode.NEWS), UnifiedPlan(
        standalone_query="floods", news=_plan().news, india_relevance="not restricted", route="analysis",
    ), {"news": branch}, {}, RequestBudget()))

    assert calls == 1
    assert result["answer_markdown"].startswith('A report [N-001], with an unresolved marker [N-999].')
    assert [item["id"] for item in result["citations"]] == ["N-001"]


def test_single_source_model_failure_returns_error_not_canned_answer():
    def completion(_prompt: str, _max_tokens: int) -> str:
        raise TimeoutError("model deadline")

    context = _context(ChatMode.SOCIAL)
    plan = _plan().social
    assert plan is not None
    branch = BranchResult(source="social", status=BranchStatus.COMPLETE, evidence=(_evidence("social", "S-001"),))
    with pytest.raises(TimeoutError):
        asyncio.run(FinalSynthesizer(
            UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=completion),
            UnifiedConfig(enabled=True),
        ).single_source(context, plan, branch, RequestBudget()))


def test_single_source_answers_directly_with_one_call_not_a_claim_memo():
    prompts: list[str] = []

    def completion(prompt: str, _max_tokens: int) -> str:
        prompts.append(prompt)
        return '{"answer_markdown":"Users posted reactions [S-001].","citation_ids":["S-001"]}'

    context = _context(ChatMode.SOCIAL)
    plan = _plan().social
    assert plan is not None
    branch = BranchResult(source="social", status=BranchStatus.COMPLETE, evidence=(_evidence("social", "S-001"),))
    result = asyncio.run(FinalSynthesizer(
        UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=completion),
        UnifiedConfig(enabled=True),
    ).single_source(context, plan, branch, RequestBudget()))

    assert len(prompts) == 1
    assert "do not return a claim memo" in prompts[0]
    assert "representative polling" in prompts[0]
    assert result["answer_markdown"].startswith("Users posted reactions [S-001].")
    assert [citation["id"] for citation in result["citations"]] == ["S-001"]


def test_no_usable_evidence_uses_agent_to_explain_dependency_failure():
    called = False

    def completion(_prompt: str, _max_tokens: int) -> str:
        nonlocal called
        called = True
        return '{"answer_markdown":"News retrieval is unavailable; please try again later.","citation_ids":[]}'

    branch = BranchResult(source="news", status=BranchStatus.DEPENDENCY_ERROR, limitations=("news unavailable",))
    result = asyncio.run(FinalSynthesizer(
        UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=completion),
        UnifiedConfig(enabled=True),
    ).synthesize(_context(ChatMode.NEWS), UnifiedPlan(
        standalone_query="floods", news=_plan().news, india_relevance="not restricted", route="analysis",
    ), {"news": branch}, {}, RequestBudget()))

    assert called is True
    assert "News retrieval is unavailable" in result["answer_markdown"]
    assert result["coverage"]["news"]["status"] == "dependency_error"


def test_coverage_is_evidence_derived_and_diagnostics_stay_in_metadata():
    scope = TimeScope(
        as_of=AS_OF,
        start_utc=AS_OF - timedelta(days=90),
        end_utc=AS_OF,
        strict=False,
        mode="default_recent",
        limitations=("vague_recent_window_days=90", "recent-window policy is not exhaustive"),
    )
    context = _context(ChatMode.NEWS).model_copy(update={"scope": scope})
    plan = UnifiedPlan(
        standalone_query="floods", news=_plan().news,
        india_relevance="not restricted", route="analysis",
    )
    branch = BranchResult(
        source="news", status=BranchStatus.NO_HITS,
        covered_subqueries=("news-q1",),  # adapter declaration alone is not coverage
    )
    llm = UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=lambda *_: '{"answer_markdown":"No admissible evidence was returned.","citation_ids":[]}')
    result = asyncio.run(FinalSynthesizer(llm=llm).synthesize(
        context, plan, {"news": branch}, {}, RequestBudget(),
    ))

    report = result["coverage"]["news"]
    assert report["covered_query_ids"] == []
    assert report["missing_query_ids"] == ["news-q1"]
    assert report["exhaustive"] is False
    assert result["answer_markdown"] == "No admissible evidence was returned."
    assert result["coverage"]["time"]["as_of_utc"] == AS_OF.isoformat()
    assert result["coverage"]["time"]["timezone"] == "Asia/Kolkata"


def test_strict_window_excludes_estimated_timestamps_before_model_call():
    called = False

    def completion(_prompt: str, _max_tokens: int) -> str:
        nonlocal called
        called = True
        assert "ORIGINAL" not in _prompt
        return '{"answer_markdown":"No evidence meets the requested timestamp requirements.","citation_ids":[]}'

    estimated = _evidence("news", "N-001", precision=TimestampPrecision.ESTIMATED)
    branch = BranchResult(source="news", status=BranchStatus.PARTIAL, evidence=(estimated,))
    result = asyncio.run(FinalSynthesizer(
        UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=completion),
        UnifiedConfig(enabled=True),
    ).synthesize(_context(ChatMode.NEWS, strict=True), UnifiedPlan(
        standalone_query="floods", news=_plan().news, india_relevance="not restricted", route="analysis",
    ), {"news": branch}, {}, RequestBudget()))

    assert called is True
    assert result["citations"] == []
    assert result["coverage"]["news"]["usable_hits"] == 0


def test_pseudo_citation_labels_are_stripped_and_platform_is_public():
    from unified_chat.synthesis import _strip_pseudo_citations
    text = "Limited to speculation [News Limitations]. Other posts were unrelated [Social Media Limitations]. Real [N-004]."
    out = _strip_pseudo_citations(text)
    assert "Limitations]" not in out and "[N-004]" in out and out.startswith("Limited to speculation.")
