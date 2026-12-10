"""Focused offline tests for the unified-chat service boundary."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException

from unified_chat.authorization import Entitlements
from unified_chat.budgets import RequestBudget
from unified_chat.config import UnifiedConfig
from unified_chat.contracts import (
    BranchMemo,
    BranchResult,
    BranchStatus,
    ChatMode,
    EvidenceItem,
    RequestContext,
    RetrievalQuery,
    SourcePlan,
    TimeScope,
    TimestampPrecision,
    TurnRequest,
    UnifiedPlan,
)
from unified_chat.service import RuntimeStages, UnifiedChatService
from unified_chat.intake import IntakeDecision
from unified_chat.tracing import set_span_attributes

AS_OF = datetime(2026, 10, 6, 10, 0, tzinfo=timezone.utc)


class _ResearchIntake:
    async def assess(self, context, memory, budget, state_summary=None):
        budget.reserve_model_call(400)
        return IntakeDecision(action="retrieve", start_utc=context.scope.start_utc,
                              end_utc=context.scope.end_utc, strict=context.scope.strict,
                              time_mode=context.scope.mode)


def test_trace_attributes_content_mode_allows_arbitrary_and_metadata_only_restores_allowlist(monkeypatch):
    class RecordingSpan:
        def __init__(self):
            self.attributes = {}

        def set_attribute(self, key, value):
            self.attributes[key] = value

    attrs = {
        "mode": "hybrid", "status": "partial", "model_attempts": 3,
        "submitted_query": "private query", "evidence": {"text": "private"}, "skip": None,
    }
    on = RecordingSpan()
    monkeypatch.delenv("UNIFIED_CHAT_TRACE_CONTENT", raising=False)
    set_span_attributes(on, attrs)
    assert on.attributes == {
        "mode": "hybrid", "status": "partial", "model_attempts": 3,
        "submitted_query": "private query", "evidence": '{"text": "private"}',
    }

    off = RecordingSpan()
    monkeypatch.setenv("UNIFIED_CHAT_TRACE_CONTENT", "false")
    set_span_attributes(off, attrs)
    assert off.attributes == {"mode": "hybrid", "status": "partial", "model_attempts": 3}


def test_unified_span_records_exception_and_error_status(monkeypatch):
    exporter = _install_exporter(monkeypatch)
    from opentelemetry.trace import StatusCode
    from unified_chat.tracing import span

    with pytest.raises(RuntimeError, match="boom"):
        with span("unified_chat.test", {"status": "error"}, kind="TOOL"):
            raise RuntimeError("boom")

    recorded = exporter.get_finished_spans()[0]
    assert recorded.attributes["openinference.span.kind"] == "TOOL"
    assert recorded.attributes["status"] == "error"
    assert recorded.status.status_code == StatusCode.ERROR
    assert recorded.attributes["exception.type"] == "RuntimeError"
    assert [event.name for event in recorded.events] == ["exception"]


def test_unified_span_metadata_only_hides_exception_text(monkeypatch):
    exporter = _install_exporter(monkeypatch)
    monkeypatch.setenv("UNIFIED_CHAT_TRACE_CONTENT", "false")
    from opentelemetry.trace import StatusCode
    from unified_chat.tracing import set_io, span

    with pytest.raises(RuntimeError):
        with span("unified_chat.test", {"status": "error", "input.value": "q"}) as sp:
            set_io(sp, input="private question", output="private answer")
            raise RuntimeError("private database parameter: secret-value")

    recorded = exporter.get_finished_spans()[0]
    assert recorded.status.status_code == StatusCode.ERROR
    assert recorded.events == ()
    assert "input.value" not in recorded.attributes and "output.value" not in recorded.attributes
    assert "exception.message" not in recorded.attributes


def test_span_ok_status_io_truncation_and_documents(monkeypatch):
    exporter = _install_exporter(monkeypatch)
    monkeypatch.setenv("UNIFIED_CHAT_TRACE_MAX_CHARS", "20")
    from opentelemetry.trace import StatusCode
    from unified_chat.tracing import set_documents, set_io, span

    with span("retrieval.news", kind="RETRIEVER") as sp:
        set_io(sp, input={"q": "x"}, output="y" * 50)
        set_documents(sp, [{"id": "N-001", "content": "z" * 50, "score": 0.5, "metadata": {"url": "u"}}])
    recorded = exporter.get_finished_spans()[0]
    assert recorded.status.status_code == StatusCode.OK
    assert recorded.attributes["openinference.span.kind"] == "RETRIEVER"
    assert recorded.attributes["input.value"] == '{"q": "x"}'
    assert recorded.attributes["input.mime_type"] == "application/json"
    assert recorded.attributes["output.value"].startswith("y" * 20 + "...[truncated 30 chars]")
    assert "output.mime_type" not in recorded.attributes
    assert recorded.attributes["retrieval.documents.0.document.id"] == "N-001"
    assert recorded.attributes["retrieval.documents.0.document.score"] == 0.5
    assert recorded.attributes["retrieval.documents.0.document.content"].startswith("z" * 20)
    assert recorded.attributes["retrieval.documents.0.document.metadata"] == '{"url": "u"}'


def test_tracing_failures_never_fail_work(monkeypatch):
    from opentelemetry import trace
    from unified_chat.tracing import set_documents, set_io, span

    def broken(*_a, **_k):
        raise RuntimeError("tracer down")

    monkeypatch.setattr(trace, "get_tracer", broken)

    class BadSpan:
        def set_attribute(self, *_a):
            raise RuntimeError("exporter down")

    set_io(BadSpan(), input="a", output="b")
    set_documents(BadSpan(), [{"id": "N-1", "content": "c"}])
    with span("unified_chat.test", kind="LLM") as sp:
        assert sp is None
        value = 41 + 1
    assert value == 42


def _install_exporter(monkeypatch):
    trace_sdk = pytest.importorskip("opentelemetry.sdk.trace")
    exporter_module = pytest.importorskip("opentelemetry.sdk.trace.export.in_memory_span_exporter")
    from opentelemetry import trace
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    provider = trace_sdk.TracerProvider()
    exporter = exporter_module.InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer", provider.get_tracer)
    return exporter


def test_production_stage_cache_rebuilds_news_only_wiring_for_hybrid(monkeypatch):
    service = UnifiedChatService(
        repository=_UnavailableRepository(),
        config=UnifiedConfig(enabled=True, hybrid_enabled=True),
    )
    built_modes = []

    def build_stages(_config, mode):
        built_modes.append(mode)
        sources = {"news"} if mode == ChatMode.NEWS else {"social"} if mode == ChatMode.SOCIAL else {"news", "social"}
        return RuntimeStages(
            planner=object(), adapters={source: object() for source in sources},
            reasoners={source: object() for source in sources}, synthesizer=object(),
        )

    monkeypatch.setattr(service, "_production_stages", build_stages)
    service._ensure_production_stages(service._config(), ChatMode.NEWS)
    service._ensure_production_stages(service._config(), ChatMode.HYBRID)

    assert built_modes == [ChatMode.NEWS, ChatMode.HYBRID]
    assert {"news", "social"} <= service.stages.adapters.keys()
    assert {"news", "social"} <= service.stages.reasoners.keys()


def _context(mode: ChatMode, query: str = "harbor update") -> RequestContext:
    scope = TimeScope(as_of=AS_OF, strict=False, mode="not_specified")
    return RequestContext(
        owner_id="17", submitted_query=query, mode=mode, request_id=uuid4(),
        session_id=uuid4(), as_of=AS_OF, scope=scope, deadline=10**12,
    )


def _source_plan(source: str, *query_ids: str) -> SourcePlan:
    return SourcePlan(
        source=source,
        subqueries=tuple(
            RetrievalQuery(id=query_id, semantic_query=query_id, keyword_query=query_id)
            for query_id in query_ids
        ),
    )


def _item(source: str, query_id: str, native_id: str) -> EvidenceItem:
    prefix = "N" if source == "news" else "S"
    return EvidenceItem(
        id=f"{prefix}-001", source=source, native_id=native_id,
        title="A source result", text="A short source excerpt.",
        timestamp_precision=TimestampPrecision.UNKNOWN, subquery_id=query_id,
    )


class _UnavailableRepository:
    async def is_available(self):
        raise AssertionError("mode authorization must precede repository access")


def test_explicit_hybrid_denial_precedes_repository_readiness():
    service = UnifiedChatService(
        repository=_UnavailableRepository(),
        config=UnifiedConfig(enabled=True, hybrid_enabled=True),
    )
    request = TurnRequest(message="harbor update", mode="hybrid")

    with pytest.raises(HTTPException) as error:
        asyncio.run(service.turn(
            {"id": 17}, request, Entitlements(news=True, social=False),
        ))

    assert error.value.status_code == 403


def test_hybrid_retrieval_overlaps_and_one_failed_source_returns_partial():
    social_started = asyncio.Event()
    calls = {"news": 0, "social": 0}
    captured: dict[str, BranchResult] = {}
    timeline: list[tuple[str, tuple[str, ...] | str]] = []

    class Planner:
        async def plan(self, **_kwargs):
            return UnifiedPlan(
                standalone_query="harbor update", india_relevance="not applicable",
                route="analysis", news=_source_plan("news", "nq", "nq2"),
                social=_source_plan("social", "sq"),
            )

    class Adapter:
        def __init__(self, source: str):
            self.source = source

        async def retrieve(self, *, context, plan, budget):
            calls[self.source] += 1
            query_ids = tuple(query.id for query in plan.subqueries)
            timeline.append((self.source, query_ids))
            if self.source == "social":
                social_started.set()
                raise RuntimeError("offline social backend")
            await asyncio.wait_for(social_started.wait(), timeout=1)
            return BranchResult(
                source="news", status=BranchStatus.COMPLETE,
                evidence=(_item("news", query_ids[0], f"news-native-{calls['news']}"),),
            )

    class Reasoner:
        async def reason(self, *, plan, **_kwargs):
            timeline.append(("reason", plan.source))
            return BranchMemo(source="news", claims=(), status="complete")

    class Synthesizer:
        async def synthesize(self, *, branches, **_kwargs):
            captured.update(branches)
            return {"answer_markdown": "Partial answer.", "citations": [], "status": "complete"}

    service = UnifiedChatService(
        repository=_UnavailableRepository(),
        stages=RuntimeStages(
            planner=Planner(),
            adapters={"news": Adapter("news"), "social": Adapter("social")},
            reasoners={"news": Reasoner(), "social": Reasoner()},
            synthesizer=Synthesizer(),
        ),
        intake=_ResearchIntake(),
        config=UnifiedConfig(enabled=True, hybrid_enabled=True),
    )
    result = asyncio.run(service._execute(
        _context(ChatMode.HYBRID), [], RequestBudget(max_model_attempts=6, max_output_tokens=3500), {"selected": "hybrid"},
    ))

    assert calls == {"news": 2, "social": 2}
    assert ("news", ("nq2",)) in timeline
    assert timeline.index(("news", ("nq2",))) < timeline.index(("reason", "news"))
    assert captured["news"].status == BranchStatus.COMPLETE
    assert captured["social"].status == BranchStatus.DEPENDENCY_ERROR
    assert result["status"] == "partial"
    assert result["coverage"]["social"]["status"] == "dependency_error"


def test_one_shared_semantic_repair_uses_reserved_third_targeted_attempt():
    repair_calls = 0
    adapter_plans: list[tuple[str, tuple[str, ...]]] = []
    timeline: list[str] = []

    class Planner:
        async def plan(self, *, budget, **_kwargs):
            budget.reserve_model_call(600)
            return UnifiedPlan(
                standalone_query="harbor update", india_relevance="not applicable",
                route="analysis", news=_source_plan("news", "nq1", "nq2"),
                social=_source_plan("social", "sq"),
            )

        def find_gaps(self, *, plan, branches):
            if "nq2" in branches["news"].covered_subqueries:
                return []
            return [{"source": "news", "kind": "missing_planned_subquery_coverage", "missing_subqueries": [{"id": "nq2"}]}]

        async def repair(self, *, plan, budget, **_kwargs):
            nonlocal repair_calls
            repair_calls += 1
            timeline.append("repair")
            budget.reserve_model_call(300)
            old = plan.news.subqueries[1]
            replacement = old.model_copy(update={
                "semantic_query": "alternative focused harbor search",
                "keyword_query": "harbor alternate",
            })
            return plan.model_copy(update={
                "news": plan.news.model_copy(update={
                    "subqueries": (plan.news.subqueries[0], replacement),
                }),
            })

    class Adapter:
        def __init__(self, source: str):
            self.source = source
            self.calls = 0

        async def retrieve(self, *, plan, **_kwargs):
            self.calls += 1
            ids = tuple(query.id for query in plan.subqueries)
            adapter_plans.append((self.source, ids))
            timeline.append(f"retrieve:{self.source}:{self.calls}")
            query_id = ids[0]
            if self.source == "news" and self.calls == 2:
                return BranchResult(source="news", status=BranchStatus.NO_HITS)
            return BranchResult(
                source=self.source, status=BranchStatus.COMPLETE,
                evidence=(_item(self.source, query_id, f"{self.source}-{self.calls}-{query_id}"),),
            )

    class Reasoner:
        async def reason(self, *, plan, budget, **_kwargs):
            timeline.append(f"reason:{plan.source}")
            budget.reserve_model_call(600)
            return BranchMemo(source=plan.source, claims=(), status="complete")

    class Synthesizer:
        async def synthesize(self, *, budget, **_kwargs):
            budget.reserve_model_call(1000, finalization=True)
            return {"answer_markdown": "Covered answer.", "citations": [], "status": "complete"}

    news, social = Adapter("news"), Adapter("social")
    service = UnifiedChatService(
        repository=_UnavailableRepository(),
        stages=RuntimeStages(
            planner=Planner(), adapters={"news": news, "social": social},
            reasoners={"news": Reasoner(), "social": Reasoner()},
            synthesizer=Synthesizer(), repairer=Planner(),
        ),
        intake=_ResearchIntake(),
        config=UnifiedConfig(enabled=True, hybrid_enabled=True),
    )
    budget = RequestBudget(max_model_attempts=6, max_output_tokens=3500)
    result = asyncio.run(service._execute(
        _context(ChatMode.HYBRID), [], budget, {"selected": "hybrid"},
    ))

    assert repair_calls == 1
    assert sorted(adapter_plans) == sorted([
        ("news", ("nq1", "nq2")), ("social", ("sq",)),
        ("news", ("nq2",)), ("news", ("nq2",)),
    ])
    assert budget.retrieval_attempts == {"news": 3, "social": 1}
    assert budget.model_attempts == 6
    assert budget.reserved_output_tokens == 3500
    assert result["status"] == "complete"
    assert timeline.index("retrieve:news:3") < timeline.index("reason:news")
    assert timeline.index("retrieve:news:3") < timeline.index("reason:social")


def test_nonempty_irrelevant_hits_trigger_semantic_replanning_before_answer():
    from unified_chat.orchestrator import RetrievalAssessment, SourceAssessment

    context = _context(ChatMode.SOCIAL)
    source_plan = _source_plan("social", "sq")
    plan = UnifiedPlan(standalone_query="PLAAF Karachi visits", india_relevance="indirect",
                       route="analysis", social=source_plan)
    initial = BranchResult(source="social", status=BranchStatus.COMPLETE,
                           evidence=(_item("social", "sq", "unrelated-post"),))

    class Assessor:
        calls = 0

        async def assess_retrieval(self, *, plan, branches, budget, **_kwargs):
            self.calls += 1
            budget.reserve_model_call(1600)
            if self.calls == 1:
                query = plan.social.subqueries[0].model_copy(update={"keyword_query": "PLAAF Karachi Y20"})
                return RetrievalAssessment(social=SourceAssessment(
                    relevant_evidence_ids=(), missing_aspects=("aircraft sightings",),
                    retry_plan=plan.social.model_copy(update={"subqueries": (query,)})))
            return RetrievalAssessment(social=SourceAssessment(
                relevant_evidence_ids=tuple(e.id for e in branches["social"].evidence)))

    class Adapter:
        async def retrieve(self, *, plan, **_kwargs):
            assert plan.subqueries[0].keyword_query == "PLAAF Karachi Y20"
            return BranchResult(source="social", status=BranchStatus.COMPLETE,
                evidence=(_item("social", "sq", "karachi-sighting"),))

    assessor = Assessor()
    config = UnifiedConfig(enabled=True)
    service = UnifiedChatService(repository=_UnavailableRepository(), config=config,
        stages=RuntimeStages(planner=assessor, adapters={"social": Adapter()},
            reasoners={}, synthesizer=None, repairer=assessor))
    budget = RequestBudget()
    budget.reserve_retrieval_attempt("social")
    revised, branches, reports = asyncio.run(service._refine_relevance(
        context, plan, {"social": initial}, {}, budget, config))
    assert assessor.calls == 2
    assert budget.retrieval_attempts["social"] == 2
    assert [e.native_id for e in branches["social"].evidence] == ["karachi-sighting"]
    assert branches["social"].status == BranchStatus.COMPLETE
    assert reports["social"]["covered_subquery_ids"] == ["sq"]
    assert revised.social.subqueries[0].keyword_query == "PLAAF Karachi Y20"


def test_agent_generated_direct_answer_bypasses_research_and_retains_safe_coverage():
    class DirectIntake:
        async def assess(self, context, memory, budget):
            budget.reserve_model_call(400)
            return IntakeDecision(action="answer", answer_markdown="Agent-written greeting")

    service = UnifiedChatService(
        repository=_UnavailableRepository(), config=UnifiedConfig(enabled=True),
        intake=DirectIntake(),
    )
    result = asyncio.run(service._execute(
        _context(ChatMode.NEWS, "  HELLO  "), [], RequestBudget(), {"selected": "news"},
    ))
    coverage = service._safe_coverage({
        "news": {
            "status": "partial", "queries": 3, "covered_queries": 2,
            "missing_queries": 1, "hits": 4, "usable_hits": 3,
            "unknown_time": 1, "estimated_time": 1,
            "day_precision_time": 2, "verified_time": 1,
            "exhaustive": False, "limitations": [],
        },
        "time": {
            "as_of_utc": AS_OF.isoformat(), "as_of_ist": "2026-10-06T15:30:00+05:30",
            "timezone": "Asia/Kolkata",
        },
    })

    assert result["status"] == "complete"
    assert result["answer_markdown"] == "Agent-written greeting"
    assert service.stages is None
    assert "news" in result["coverage"]
    assert coverage["news"]["covered_queries"] == 2
    assert coverage["news"]["missing_queries"] == 1
    assert coverage["news"]["estimated_time"] == 1
    assert coverage["news"]["day_precision_time"] == 2
    assert coverage["news"]["exhaustive"] is False
    assert coverage["time"]["as_of_utc"] == AS_OF.isoformat()
    assert coverage["time"]["as_of_ist"].endswith("+05:30")


def test_hybrid_turn_emits_openinference_span_tree(monkeypatch):
    exporter = _install_exporter(monkeypatch)
    from unified_chat.tracing import bind_session, span

    class Planner:
        async def plan(self, **_kwargs):
            return UnifiedPlan(
                standalone_query="harbor update", india_relevance="not applicable",
                route="analysis", news=_source_plan("news", "nq"), social=_source_plan("social", "sq"),
            )

    class Adapter:
        def __init__(self, source):
            self.source = source

        async def retrieve(self, *, plan, **_kwargs):
            return BranchResult(source=self.source, status=BranchStatus.COMPLETE,
                                evidence=(_item(self.source, plan.subqueries[0].id, f"{self.source}-1"),))

    class Reasoner:
        async def reason(self, *, plan, **_kwargs):
            return BranchMemo(source=plan.source, claims=(), status="complete")

    class Synthesizer:
        async def synthesize(self, *, branches, **_kwargs):
            return {"answer_markdown": "Answer [N-001].", "citations": [], "status": "complete"}

    service = UnifiedChatService(
        repository=_UnavailableRepository(),
        stages=RuntimeStages(
            planner=Planner(), adapters={"news": Adapter("news"), "social": Adapter("social")},
            reasoners={"news": Reasoner(), "social": Reasoner()}, synthesizer=Synthesizer(),
        ),
        intake=_ResearchIntake(),
        config=UnifiedConfig(enabled=True, hybrid_enabled=True),
    )
    context = _context(ChatMode.HYBRID)
    bind_session(str(context.session_id))

    async def run():
        with span("unified_chat.request", kind="CHAIN"):
            return await service._execute(
                context, [], RequestBudget(max_model_attempts=6, max_output_tokens=3500), {"selected": "hybrid"},
            )

    try:
        asyncio.run(run())
    finally:
        bind_session(None)

    spans = {item.name: item for item in exporter.get_finished_spans()}
    root = spans["unified_chat.request"]
    kinds = {name: item.attributes.get("openinference.span.kind") for name, item in spans.items()}
    assert kinds["unified_chat.planning"] == "AGENT"
    assert kinds["retrieval.news"] == kinds["retrieval.social"] == "RETRIEVER"
    assert kinds["unified_chat.reasoning"] == "AGENT"
    news = spans["retrieval.news"]
    assert news.parent.span_id == root.context.span_id
    assert news.attributes["retrieval.documents.0.document.id"] == "N-001"
    assert "A short source excerpt." in news.attributes["retrieval.documents.0.document.content"]
    assert '"nq"' in news.attributes["input.value"]
    assert news.attributes["session.id"] == str(context.session_id)
    assert news.attributes["status"] == "complete"
    plan_out = spans["unified_chat.planning"].attributes["output.value"]
    assert "harbor update" in plan_out
    assert spans["unified_chat.planning"].attributes["input.value"]
