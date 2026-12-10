"""Offline regression tests for bounded, strict unified-chat model calls."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from functools import wraps
import json
import threading
import time
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from pydantic import BaseModel, ConfigDict

from unified_chat.budgets import RequestBudget
from unified_chat.config import UnifiedConfig
from unified_chat.contracts import (
    BranchResult,
    BranchStatus,
    ChatMode,
    EvidenceItem,
    RequestContext,
    RetrievalQuery,
    TimeScope,
    TimestampPrecision,
)
from unified_chat.llm import (
    UnifiedLLMDisabled,
    UnifiedLLMError,
    UnifiedLLMOutputError,
    UnifiedYuktaLLM,
    _BoundedModelExecutor,
    _without_auto_continuation,
)
from unified_chat.orchestrator import UnifiedOrchestrator, UnifiedPlanError


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: int


def _request_context(mode: ChatMode) -> RequestContext:
    as_of = datetime(2026, 10, 6, 12, tzinfo=timezone.utc)
    return RequestContext(
        owner_id="offline-test",
        submitted_query="Compare recent Acme coverage",
        mode=mode,
        request_id=uuid4(),
        session_id=uuid4(),
        as_of=as_of,
        scope=TimeScope(as_of=as_of, strict=False, mode="rolling"),
        deadline=time.monotonic() + 60,
    )


def _hybrid_plan_payload() -> dict:
    def query(query_id: str, semantic: str, *, entities=(), platforms=(), author=None):
        return {
            "id": query_id,
            "semantic_query": semantic,
            "keyword_query": semantic,
            "entities": list(entities),
            "platforms": list(platforms),
            "author": author,
        }

    return {
        "standalone_query": "Compare recent Acme coverage",
        "news": {
            "source": "news",
            "subqueries": [
                query("news-1", "Acme announcement"),
                query("news-2", "Acme response", entities=("Acme",), platforms=("web",), author="@acme"),
            ],
            "coverage_goals": ["announcement", "response"],
        },
        "social": {
            "source": "social",
            "subqueries": [query("social-1", "Acme public discussion")],
            "coverage_goals": ["public discussion"],
        },
        "india_relevance": "Consider India only where relevant to the request.",
        "route": "analysis",
        "ambiguities": [],
    }


def test_offline_structured_call_validates_and_debits_one_attempt():
    seen: list[tuple[str, int]] = []

    def offline_call(prompt: str, max_tokens: int) -> str:
        seen.append((prompt, max_tokens))
        return '{"value":7}'

    llm = UnifiedYuktaLLM(
        config=UnifiedConfig(enabled=True),
        offline_call=offline_call,
    )
    budget = RequestBudget(max_model_attempts=1, max_output_tokens=300)

    result = asyncio.run(
        llm.complete_json("return a payload", _Payload, budget=budget, max_tokens=300)
    )

    assert result.value == 7
    assert seen == [("return a payload", 300)]
    assert budget.model_attempts == 1
    assert budget.reserved_output_tokens == 300


def test_offline_structured_call_rejects_prose_and_schema_coercion():
    llm = UnifiedYuktaLLM(
        config=UnifiedConfig(enabled=True),
        offline_call=lambda _prompt, _max_tokens: '{"value":"7"}',
    )
    budget = RequestBudget()

    with pytest.raises(UnifiedLLMOutputError):
        asyncio.run(llm.complete_json("q", _Payload, budget=budget, max_tokens=100))
    assert budget.model_attempts == 1


def test_disabled_feature_flag_fails_before_model_budget_or_injection():
    called = False

    def offline_call(_prompt: str, _max_tokens: int) -> str:
        nonlocal called
        called = True
        return json.dumps({"value": 1})

    llm = UnifiedYuktaLLM(config=UnifiedConfig(enabled=False), offline_call=offline_call)
    budget = RequestBudget()

    with pytest.raises(UnifiedLLMDisabled):
        asyncio.run(llm.complete_json("q", _Payload, budget=budget))
    assert called is False
    assert budget.model_attempts == 0


def test_parallel_branch_calls_share_one_model_slot_and_request_budget():
    lock = threading.Lock()
    active = 0
    max_active = 0

    def offline_call(_prompt: str, _max_tokens: int) -> str:
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return '{"value":1}'

    config = UnifiedConfig(
        enabled=True,
        active_model_calls=1,
        max_queued_requests=1,
        # This limit is for ingress, not calls from an admitted request.
        max_queue_wait_seconds=0.01,
    )
    executor = _BoundedModelExecutor(workers=1, queued=1)
    llm = UnifiedYuktaLLM(
        config=config,
        executor=executor,
        offline_call=offline_call,
    )
    budget = RequestBudget(
        timeout_seconds=2,
        reserve_seconds=0,
        max_model_attempts=2,
        max_output_tokens=200,
    )

    async def run_both():
        return await asyncio.gather(
            llm.complete_json("news memo", _Payload, budget=budget, max_tokens=100),
            llm.complete_json("social memo", _Payload, budget=budget, max_tokens=100),
        )

    try:
        results = asyncio.run(run_both())
    finally:
        executor._executor.shutdown(wait=True)

    assert [item.value for item in results] == [1, 1]
    assert max_active == 1
    assert budget.model_attempts == 2
    assert budget.reserved_output_tokens == 200


def test_executor_propagates_current_metadata_span_context():
    marker = ContextVar("unified-chat-test-span", default="missing")
    marker.set("safe-metadata-context")
    executor = _BoundedModelExecutor(workers=1, queued=0)
    try:
        future, _started = executor.submit(marker.get)
        assert future.result(timeout=1) == "safe-metadata-context"
    finally:
        executor._executor.shutdown(wait=True)


def test_unified_generation_unwraps_yukta_wrapper_once_traces_llm_span_and_fails_closed():
    traced: list[bool] = []
    raw_calls: list[str] = []

    class _Response:
        finish_reason = "length"
        incomplete = True
        content = "partial output"
        usage = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}

        def is_incomplete(self):
            return self.incomplete

    def trace_wrapper(method):
        @wraps(method)
        def wrapped(self, *args, **kwargs):
            traced.append(True)
            return method(self, *args, **kwargs)
        return wrapped

    class _FakeYuktaClient:
        model_name = "fake-model"
        base_url = "http://fake"

        def __init__(self):
            self.unified_output_truncated = False

        @trace_wrapper
        def generate(self, *, messages, tools=None, **kwargs):
            raw_calls.append(messages[-1]["content"])
            return _Response()

    safe_client = _without_auto_continuation(_FakeYuktaClient)()
    response = safe_client.generate(messages=[{"role": "user", "content": "offline"}], max_tokens=50)

    # One raw call, Yukta's wrapper is skipped (we emit the LLM span ourselves).
    assert raw_calls == ["offline"]
    assert traced == []
    assert safe_client.unified_output_truncated is True
    assert response.finish_reason == "stop"
    assert response.incomplete is False

    class _UnwrappedClient:
        def generate(self):
            return _Response()

    with pytest.raises(UnifiedLLMError, match="safe unwrapped"):
        _without_auto_continuation(_UnwrappedClient)


def _exporter(monkeypatch):
    trace_sdk = pytest.importorskip("opentelemetry.sdk.trace")
    exporter_module = pytest.importorskip("opentelemetry.sdk.trace.export.in_memory_span_exporter")
    from opentelemetry import trace
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    provider = trace_sdk.TracerProvider()
    exporter = exporter_module.InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer", provider.get_tracer)
    return exporter


def test_llm_generate_emits_yukta_style_llm_span(monkeypatch):
    pytest.importorskip("yukta.instrumentation.extractors")
    exporter = _exporter(monkeypatch)

    class _Response:
        finish_reason = "length"
        incomplete = True
        content = "partial output"
        usage = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}

        def is_incomplete(self):
            return self.incomplete

    class _Client:
        model_name = "fake-model"
        base_url = "http://fake"

        def __init__(self):
            self.unified_output_truncated = False

        def generate(self, *, messages, tools=None, **kwargs):
            return _Response()

    # Give generate a __wrapped__ chain like trace_yukta produces.
    inner = _Client.generate
    _Client.generate = wraps(inner)(lambda self, **kw: inner(self, **kw))
    client = _without_auto_continuation(_Client)()
    client.generate(messages=[{"role": "user", "content": "hello prompt"}], max_tokens=50)

    (recorded,) = exporter.get_finished_spans()
    attrs = recorded.attributes
    assert recorded.name == "VLLMClient.generate"
    assert attrs["openinference.span.kind"] == "LLM"
    assert attrs["llm.model_name"] == "fake-model"
    assert "hello prompt" in attrs["llm.input_messages"]
    assert "hello prompt" in attrs["input.value"]
    assert attrs["output.value"] == "partial output"
    assert attrs["llm.token_count.prompt"] == 7
    assert attrs["llm.token_count.completion"] == 3
    assert attrs["llm.token_count.total"] == 10
    # The span reports the model's real finish reason, not the normalised one.
    assert attrs["yukta.llm.finish_reason"] == "length"
    assert attrs["yukta.llm.is_incomplete"] is True
    assert attrs["yukta.llm.max_tokens"] == 50


def test_complete_json_chain_span_has_prompt_and_parsed_output(monkeypatch):
    exporter = _exporter(monkeypatch)
    from unified_chat.tracing import bind_session, span

    llm = UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=lambda _p, _m: '{"value":7}')
    bind_session("11111111-1111-1111-1111-111111111111")

    async def run():
        with span("unified_chat.intake", kind="AGENT"):
            return await llm.complete_json("the prompt", _Payload, budget=RequestBudget(), max_tokens=100)

    try:
        assert asyncio.run(run()).value == 7
    finally:
        bind_session(None)
    spans = {item.name: item for item in exporter.get_finished_spans()}
    chain = spans["unified_chat.llm.complete_json"]
    assert chain.attributes["openinference.span.kind"] == "CHAIN"
    assert chain.attributes["input.value"] == "the prompt"
    assert chain.attributes["output.value"] == '{"value": 7}'
    assert chain.attributes["llm.schema"] == "_Payload"
    assert chain.attributes["llm.max_tokens"] == 100
    assert chain.attributes["session.id"] == "11111111-1111-1111-1111-111111111111"
    assert chain.parent.span_id == spans["unified_chat.intake"].context.span_id


def test_complete_json_failure_marks_error_span(monkeypatch):
    exporter = _exporter(monkeypatch)
    from opentelemetry.trace import StatusCode

    llm = UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=lambda _p, _m: "not json")
    with pytest.raises(UnifiedLLMError):
        asyncio.run(llm.complete_json("p", _Payload, budget=RequestBudget(), max_tokens=100))
    (recorded,) = exporter.get_finished_spans()
    assert recorded.status.status_code == StatusCode.ERROR
    assert recorded.attributes["status"] == "error"


def test_planner_strictly_parses_hybrid_plan_and_rejects_wrong_mode():
    payload = json.dumps(_hybrid_plan_payload())
    calls: list[int] = []

    def offline_call(_prompt: str, max_tokens: int) -> str:
        calls.append(max_tokens)
        return payload

    planner = UnifiedOrchestrator(UnifiedYuktaLLM(
        config=UnifiedConfig(enabled=True), offline_call=offline_call
    ))
    budget = RequestBudget(max_model_attempts=4, max_output_tokens=5000)

    async def run():
        plan = await planner.plan(_request_context(ChatMode.HYBRID), [], budget)
        assert isinstance(plan.news.subqueries, tuple)
        assert all(isinstance(query, RetrievalQuery) for query in plan.news.subqueries)
        with pytest.raises(UnifiedPlanError):
            await planner.plan(_request_context(ChatMode.NEWS), [], budget)

    asyncio.run(run())
    # The wrong-mode plan gets exactly one bounded repair, then fails closed.
    assert calls == [1600, 1600, 700]
    assert budget.model_attempts == 3


def test_relevance_assessor_repairs_unknown_identifiers_once():
    from unified_chat.contracts import UnifiedPlan
    plan = UnifiedPlan.model_validate(_hybrid_plan_payload())
    replies = iter((json.dumps({"news": {"relevant_evidence_ids": ["N-999"]},
                                "social": {"relevant_evidence_ids": []}}),
                    json.dumps({"news": {"relevant_evidence_ids": []},
                                "social": {"relevant_evidence_ids": []}})))
    calls = []
    def completion(_prompt, cap):
        calls.append(cap)
        return next(replies)
    planner = UnifiedOrchestrator(UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=completion))
    branches = {s: BranchResult(source=s, status=BranchStatus.NO_HITS) for s in ("news", "social")}
    result = asyncio.run(planner.assess_retrieval(context=_request_context(ChatMode.HYBRID),
        plan=plan, branches=branches, budget=RequestBudget()))
    assert result.news.relevant_evidence_ids == ()
    assert calls == [1600, 800]


def test_relevance_replan_subset_preserves_omitted_query_constraints():
    from unified_chat.contracts import UnifiedPlan
    plan = UnifiedPlan.model_validate(_hybrid_plan_payload())
    changed = plan.news.subqueries[0].model_copy(update={"keyword_query": "Acme focused report"})
    response = json.dumps({
        "news": {"relevant_evidence_ids": [], "missing_aspects": ["announcement"],
                 "retry_plan": {"source": "news", "subqueries": [changed.model_dump(mode="json")]}},
        "social": {"relevant_evidence_ids": []},
    })
    planner = UnifiedOrchestrator(UnifiedYuktaLLM(config=UnifiedConfig(enabled=True),
        offline_call=lambda *_: response))
    branches = {s: BranchResult(source=s, status=BranchStatus.NO_HITS) for s in ("news", "social")}
    assessment = asyncio.run(planner.assess_retrieval(context=_request_context(ChatMode.HYBRID),
        plan=plan, branches=branches, budget=RequestBudget()))
    assert assessment.news.retry_plan.subqueries[0] == changed
    assert assessment.news.retry_plan.subqueries[1] == plan.news.subqueries[1]
    assert assessment.news.retry_plan.subqueries[1].author == "@acme"


def test_planner_repairs_invalid_json_once_then_patches_evidence_gap_in_scope():
    payload = _hybrid_plan_payload()
    replacement = {
        "id": "news-2",
        "semantic_query": "Acme official response statement",
        "keyword_query": "Acme official response",
        "entities": ["Acme"],
        "platforms": ["web"],
        "author": "@acme",
    }
    responses = iter(("not json", json.dumps(payload), json.dumps(replacement)))
    calls: list[int] = []

    def offline_call(_prompt: str, max_tokens: int) -> str:
        calls.append(max_tokens)
        return next(responses)

    planner = UnifiedOrchestrator(UnifiedYuktaLLM(
        config=UnifiedConfig(enabled=True), offline_call=offline_call
    ))
    budget = RequestBudget(max_model_attempts=5, max_output_tokens=3100)

    async def run():
        context = _request_context(ChatMode.HYBRID)
        plan = await planner.plan(context, [], budget)
        original = plan.news.subqueries[1]
        branch = BranchResult(
            source="news",
            status=BranchStatus.COMPLETE,
            evidence=(EvidenceItem(
                id="N-1",
                source="news",
                native_id="article-1",
                title="Acme announcement",
                text="Acme made an announcement.",
                timestamp_precision=TimestampPrecision.UNKNOWN,
                subquery_id="news-1",
            ),),
            # Adapter-reported coverage cannot close a gap without evidence.
            covered_subqueries=("news-2",),
        )
        gaps = planner.find_gaps(plan=plan, branches={"news": branch})
        assert [row["id"] for row in gaps[0]["missing_subqueries"]] == ["news-2"]

        repaired = await planner.repair(
            context=context,
            plan=plan,
            gaps=gaps,
            branches={"news": branch},
            budget=budget,
        )
        assert repaired is not None
        updated = repaired.news.subqueries[1]
        assert updated.semantic_query == replacement["semantic_query"]
        assert (updated.id, updated.entities, updated.platforms, updated.author) == (
            original.id, original.entities, original.platforms, original.author
        )
        assert repaired.social == plan.social

    asyncio.run(run())
    assert calls == [1600, 700, 300]
    assert budget.model_attempts == 3
