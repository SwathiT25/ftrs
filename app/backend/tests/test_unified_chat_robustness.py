"""Offline tests: model concurrency, cancellation, memory, clarifications, progress, quality."""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

from unified_chat import progress as progress_module
from unified_chat import router as router_module
from unified_chat.authorization import Entitlements
from unified_chat.budgets import BudgetExceeded, RequestBudget, RequestCancelled
from unified_chat.config import UnifiedConfig
from unified_chat.contracts import (
    BranchResult, BranchStatus, ChatMode, EvidenceItem, RequestContext, RetrievalQuery,
    SourcePlan, TimeScope, TimestampPrecision, TurnRequest, UnifiedPlan,
)
from unified_chat.intake import IntakeDecision
from unified_chat.llm import UnifiedYuktaLLM, _BoundedModelExecutor, _get_default_executor
from unified_chat.memory import select_memory
from unified_chat.progress import ProgressRegistry, TurnTracker
from unified_chat.service import RuntimeStages, UnifiedChatService
from unified_chat.synthesis import FinalSynthesizer, grounding_metrics
from unified_chat.citations import build_registry

AS_OF = datetime(2026, 10, 6, 10, 0, tzinfo=timezone.utc)
ALL_MODES = {"news", "social", "hybrid"}


def _context(mode=ChatMode.NEWS, query="harbor update", standalone=None) -> RequestContext:
    return RequestContext(
        owner_id="17", submitted_query=query, mode=mode, request_id=uuid4(), session_id=uuid4(),
        as_of=AS_OF, scope=TimeScope(as_of=AS_OF, strict=False, mode="not_specified"),
        deadline=10**12, standalone_query=standalone,
    )


def _plan(source="news", entities=("J-16",), standalone="PLAAF J-16 visits") -> UnifiedPlan:
    sp = SourcePlan(source=source, subqueries=(RetrievalQuery(
        id="q1", semantic_query="visits", keyword_query="visits", entities=entities),))
    return UnifiedPlan(standalone_query=standalone, india_relevance="n/a", route="analysis",
                       **{source: sp})


def _item(source="news", title="Harbor item") -> EvidenceItem:
    return EvidenceItem(
        id="N-001" if source == "news" else "S-001", source=source, native_id="n1", title=title,
        text="A short source excerpt.", published_at=AS_OF - timedelta(hours=1),
        timestamp_precision=TimestampPrecision.VERIFIED, subquery_id="q1",
    )


# ---------------------------------------------------------------- G1 concurrency

def test_model_concurrency_env_defaults_and_bounds():
    config = UnifiedConfig.from_env({})
    assert (config.active_model_calls, config.max_queued_model_calls) == (3, 8)
    config = UnifiedConfig.from_env({
        "UNIFIED_CHAT_ACTIVE_MODEL_CALLS": "8", "UNIFIED_CHAT_MAX_QUEUED_MODEL_CALLS": "0",
    })
    assert (config.active_model_calls, config.max_queued_model_calls) == (8, 0)
    for name, value in (
        ("UNIFIED_CHAT_ACTIVE_MODEL_CALLS", "0"), ("UNIFIED_CHAT_ACTIVE_MODEL_CALLS", "9"),
        ("UNIFIED_CHAT_ACTIVE_MODEL_CALLS", "two"), ("UNIFIED_CHAT_MAX_QUEUED_MODEL_CALLS", "-1"),
        ("UNIFIED_CHAT_MAX_QUEUED_MODEL_CALLS", "x"),
    ):
        with pytest.raises(ValueError, match=name):
            UnifiedConfig.from_env({name: value})


def test_default_executor_uses_configured_slots_and_workers_overlap(monkeypatch):
    from unified_chat import llm as llm_module

    monkeypatch.setattr(llm_module, "_default_executor", None)
    executor = _get_default_executor(UnifiedConfig(active_model_calls=3, max_queued_model_calls=2))
    assert executor._executor._max_workers == 3

    barrier = threading.Barrier(3, timeout=2)

    def work():
        barrier.wait()  # only passes when three calls run at the same time
        return 1

    futures = [executor.submit(work)[0] for _ in range(3)]
    assert [f.result(timeout=3) for f in futures] == [1, 1, 1]


# ---------------------------------------------------------------- G2 cancellation

def test_budget_cancel_stops_reservations_and_time_checks():
    budget = RequestBudget()
    budget.reserve_model_call(100)
    budget.reserve_retrieval_attempt("news")
    assert not budget.cancelled
    budget.cancel()
    budget.cancel()  # idempotent
    assert budget.cancelled
    for call in (
        lambda: budget.ensure_time(), lambda: budget.ensure_time(finalization=True),
        lambda: budget.reserve_model_call(100, finalization=True),
        lambda: budget.reserve_retrieval_attempt("social"),
    ):
        with pytest.raises(RequestCancelled):
            call()
    assert issubclass(RequestCancelled, BudgetExceeded)
    assert budget.model_attempts == 1


class _FakeTask:
    def __init__(self):
        self.cancelled_calls = 0

    def done(self):
        return False

    def cancel(self):
        self.cancelled_calls += 1


def test_registry_cancel_is_owner_scoped_and_cancels_task_and_budget():
    registry = ProgressRegistry()
    rid = str(uuid4())
    tracker = registry.begin("1", rid)
    tracker.task, budget = _FakeTask(), RequestBudget()
    tracker.attach_budget(budget)

    assert registry.running("2", rid) is None  # other owner cannot see/cancel it
    assert registry.running("1", rid) is tracker
    assert tracker.cancel() is True
    assert tracker.cancel() is True
    assert tracker.task.cancelled_calls == 1  # task cancelled once
    assert budget.cancelled

    late = registry.begin("1", str(uuid4()))
    late.cancel()
    late_budget = RequestBudget()
    late.attach_budget(late_budget)  # budget attached after cancel is cancelled
    assert late_budget.cancelled


def test_live_duplicate_request_does_not_clobber_registered_tracker():
    registry = ProgressRegistry()
    rid = str(uuid4())
    live = registry.begin("1", rid)
    duplicate = registry.begin("1", rid)
    assert duplicate is not live and not duplicate.registered
    duplicate.finish("failed")
    assert registry.get("1", rid) is live and not live.finished


def _client(monkeypatch, user_id):
    from fastapi.testclient import TestClient
    from auth.deps import require_user

    monkeypatch.setattr(progress_module, "registry", ProgressRegistry())
    monkeypatch.setattr(router_module._progress, "registry", progress_module.registry)
    router_module.app.dependency_overrides[require_user] = lambda: {"id": user_id, "role": "user"}
    return TestClient(router_module.app)


def test_cancel_and_progress_endpoints_are_owner_scoped(monkeypatch):
    rid = str(uuid4())
    try:
        client = _client(monkeypatch, 7)
        tracker = progress_module.registry.begin("7", rid)
        tracker.task, budget = _FakeTask(), RequestBudget()
        tracker.attach_budget(budget)
        tracker.set_stage("searching", mode="hybrid")

        body = client.get(f"/api/unified-chat/turns/{rid}/progress").json()
        assert set(body) == {"request_id", "stage", "label", "elapsed_ms", "updated_at"}
        assert body["stage"] == "searching" and body["label"] == "Searching news and social media"

        assert client.get("/api/unified-chat/turns/not-a-uuid/progress").status_code == 422
        assert client.post("/api/unified-chat/turns/not-a-uuid/cancel").status_code == 422
        assert client.post(f"/api/unified-chat/turns/{uuid4()}/cancel").status_code == 404

        other = _client(monkeypatch, 8)  # same registry, different owner
        progress_module.registry._entries[("7", rid)] = tracker
        assert other.get(f"/api/unified-chat/turns/{rid}/progress").status_code == 404
        assert other.post(f"/api/unified-chat/turns/{rid}/cancel").status_code == 404
        assert not budget.cancelled

        owner = _client(monkeypatch, 7)
        progress_module.registry._entries[("7", rid)] = tracker
        assert owner.post(f"/api/unified-chat/turns/{rid}/cancel").json() == {
            "cancelled": True, "request_id": rid}
        assert budget.cancelled and tracker.task.cancelled_calls == 1
        tracker.finish("cancelled")
        assert owner.post(f"/api/unified-chat/turns/{rid}/cancel").status_code == 404  # no longer running
        assert owner.get(f"/api/unified-chat/turns/{rid}/progress").json()["stage"] == "cancelled"
    finally:
        router_module.app.dependency_overrides.clear()


def test_create_turn_cancels_running_turn_on_client_disconnect(monkeypatch):
    monkeypatch.setattr(router_module, "_DISCONNECT_POLL_SECONDS", 0.01)
    monkeypatch.setattr(progress_module, "registry", ProgressRegistry())
    monkeypatch.setattr(router_module._progress, "registry", progress_module.registry)
    state = {}

    class FakeService:
        def _config(self):
            return UnifiedConfig(enabled=True)

        def _monotonic(self):
            return time.monotonic()

        async def turn(self, user, request, entitlements, *, tracker, **_kw):
            state["tracker"] = tracker
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                state["cancelled"] = True
                raise

    async def entitlements(_user, timeout_seconds=None):
        return Entitlements(news=True, social=True)

    class FakeRequest:
        class state:  # noqa: N801
            pass

        async def is_disconnected(self):
            await asyncio.sleep(0.03)
            return True

    monkeypatch.setattr(router_module, "current_entitlements", entitlements)
    router_module.install_service(FakeService())
    request = TurnRequest(message="hello")
    with pytest.raises(HTTPException) as error:
        asyncio.run(router_module.create_turn(request, FakeRequest(), {"id": 3}))
    assert error.value.status_code == 499
    assert state["cancelled"] is True
    assert state["tracker"].cancel_requested


# ---------------------------------------------------------------- fake repository

class _Repo:
    def __init__(self):
        self.completed = []
        self.failed = []
        self.stored = []

    async def is_available(self):
        return True

    async def claim_turn(self, **kw):
        from unified_chat.persistence import Claim
        return Claim(kw["session_id"], str(uuid4()), 1, "tok", 1, mode=kw["mode"])

    async def get_memory(self, **kw):
        return list(self.stored)

    async def complete_turn(self, claim, **kw):
        self.completed.append(kw)

    async def fail_turn(self, claim, **kw):
        self.failed.append(kw)


def _service(repo, intake, **kw):
    return UnifiedChatService(
        repository=repo, intake=intake, config=UnifiedConfig(enabled=True, hybrid_enabled=True), **kw)


class _Clarify:
    async def assess(self, context, memory, budget):
        budget.reserve_model_call(400)
        return IntakeDecision(action="clarify", answer_markdown="Which week do you mean?")


# ---------------------------------------------------------------- G4 clarifications

def test_clarification_is_persisted_complete_and_enters_memory_and_history():
    repo = _Repo()
    service = _service(repo, _Clarify())
    result = asyncio.run(service.turn(
        {"id": 5}, TurnRequest(message="PLAAF visits to Karachi"), Entitlements(news=True, social=True),
    ))
    assert result["status"] == "clarification_required"
    saved = repo.completed[0]
    assert saved["status"] == "complete"
    assert saved["response"]["status"] == "clarification_required"
    assert saved["answer_markdown"] == "Which week do you mean?"
    assert repo.failed == []

    # exactly what PostgresUnifiedChatRepository.get_memory returns for such a row
    rows = [{"turn_id": "t1", "user_message": "PLAAF visits to Karachi", "mode": "news",
             "status": "complete",
             "response_json": {"status": "clarification_required",
                               "assistant_clarification": "Which week do you mean?"}}]
    memory = select_memory(rows, "news", allowed_modes={"news"})
    assert memory == [{"turn_id": "t1", "submitted_query": "PLAAF visits to Karachi",
                       "assistant_clarification": "Which week do you mean?"}]
    # bounded to 500 chars
    rows[0]["response_json"]["assistant_clarification"] = "x" * 900
    assert len(select_memory(rows, "news")[0]["assistant_clarification"]) == 500
    # a genuinely failed turn is still excluded
    assert select_memory([{**rows[0], "status": "failed"}], "news") == []

    # replay of the stored clarification returns it, not previous_turn_failed
    from unified_chat.persistence import Claim

    async def replay(**kw):
        return Claim("s", "t", 1, "", 1, replay=saved["response"], mode="news")

    repo.claim_turn = replay
    again = asyncio.run(service.turn(
        {"id": 5}, TurnRequest(message="PLAAF visits to Karachi"), Entitlements(news=True, social=True)))
    assert again["status"] == "clarification_required"


def test_planner_and_intake_prompts_expose_clarification_and_topics():
    from unified_chat.orchestrator import _memory_capsules

    capsules = _memory_capsules([{
        "turn_id": "t", "submitted_query": "q", "assistant_clarification": "which week?",
        "dialogue_topics": ["J-16", "Karachi", 5],
    }])
    assert capsules[0]["assistant_clarification"] == "which week?"
    assert capsules[0]["previous_answer_topics_reference_only_not_evidence"] == ["J-16", "Karachi"]

    from unified_chat.intake import IntakeAgent
    prompts = []

    def model(prompt, tokens):
        prompts.append(prompt)
        return '{"action":"answer","answer_markdown":"ok"}'

    llm = UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=model)
    memory = [{"submitted_query": "q", "assistant_clarification": "which week?", "dialogue_topics": ["J-16"]}]
    asyncio.run(IntakeAgent(llm).assess(_context(), memory, RequestBudget()))
    assert "assistant_clarification" in prompts[0] and "which week?" in prompts[0]
    assert "dialogue_topics" in prompts[0] and "not evidence" in prompts[0]


# ---------------------------------------------------------------- G2d / cancelled turn

def test_cancelled_turn_is_failed_cancelled_so_next_turn_is_admitted():
    repo = _Repo()
    started = asyncio.Event()

    class Slow:
        async def assess(self, context, memory, budget):
            started.set()
            await asyncio.sleep(30)

    service = _service(repo, Slow())

    async def run():
        tracker = progress_module.registry.begin("5", "00000000-0000-0000-0000-000000000001")
        task = asyncio.ensure_future(service.turn(
            {"id": 5}, TurnRequest(message="slow", request_id=UUID(int=1)),
            Entitlements(news=True, social=True), tracker=tracker))
        tracker.task = task
        await started.wait()
        tracker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return tracker

    tracker = asyncio.run(run())
    assert repo.failed and repo.failed[0]["status"] == "cancelled"
    assert repo.completed == []
    assert tracker.stage == "cancelled" and tracker.budget.cancelled


def test_postgres_fail_turn_releases_session_claim_for_cancelled_status():
    """_finish clears active_* in the same transaction for any terminal status."""
    import inspect
    from unified_chat.persistence import PostgresUnifiedChatRepository

    source = inspect.getsource(PostgresUnifiedChatRepository._finish)
    for column in ("active_request_id=NULL", "active_claim_token=NULL", "active_lease_until=NULL"):
        assert column in source
    assert 'kwargs.get("status", "failed")' in inspect.getsource(PostgresUnifiedChatRepository.fail_turn)


# ---------------------------------------------------------------- G3 memory

def test_memory_admits_turns_from_every_entitled_mode_only():
    turns = [
        {"turn_id": "a", "mode": "news", "status": "complete", "submitted_query": "news q",
         "response_json": {"resolved_question": {"kind": "resolved_question", "query": "news standalone",
                                                 "source_admissible": True, "authorized_sources": ["news"],
                                                 "mode": "news"}}},
        {"turn_id": "b", "mode": "hybrid", "status": "partial", "submitted_query": "hybrid q",
         "response_json": {}},
        {"turn_id": "c", "mode": "social", "status": "complete", "submitted_query": "social q",
         "response_json": {}},
    ]
    both = select_memory(turns, "social", allowed_modes={"news", "social"})
    assert [t["turn_id"] for t in both] == ["a", "c"]  # hybrid not entitled
    assert both[0]["resolved_question"] == "news standalone"
    all_modes = select_memory(turns, "news", allowed_modes=ALL_MODES)
    assert [t["turn_id"] for t in all_modes] == ["a", "b", "c"]
    assert [t["turn_id"] for t in select_memory(turns, "news", allowed_modes={"social"})] == ["c"]


def test_service_threads_entitled_modes_into_memory():
    repo = _Repo()
    repo.stored = [{"turn_id": "a", "mode": "news", "status": "complete",
                    "user_message": "earlier news question", "response_json": {}}]
    seen = {}

    class Direct:
        async def assess(self, context, memory, budget):
            seen["memory"] = memory
            budget.reserve_model_call(400)
            return IntakeDecision(action="answer", answer_markdown="ok")

    asyncio.run(_service(repo, Direct()).turn(
        {"id": 5}, TurnRequest(message="what about on social media?", mode="social"),
        Entitlements(news=True, social=True)))
    assert [m["submitted_query"] for m in seen["memory"]] == ["earlier news question"]


# ---------------------------------------------------------------- M2 dialogue topics

def test_dialogue_topics_bounded_from_entities_and_news_titles_only():
    plan = _plan(entities=("J-16", "PLAAF"))
    citations = [{"source": "news", "title": "T" * 300}, {"source": "social", "title": ""},
                 {"source": "news", "title": "Second headline"}]
    topics = UnifiedChatService._dialogue_topics(plan, citations)
    assert topics[:2] == ["J-16", "PLAAF"] and len(topics[2]) == 120 and topics[3] == "Second headline"
    many = [{"source": "news", "title": f"title {i}"} for i in range(20)]
    assert len(UnifiedChatService._dialogue_topics(plan, many)) == 8
    assert UnifiedChatService._dialogue_topics(plan, []) == []  # only answers with citations


def test_memory_carries_dialogue_topics_within_char_cap():
    capsule = {"kind": "resolved_question", "query": "PLAAF J-16 visits", "source_admissible": True,
               "authorized_sources": ["news"], "mode": "news"}
    turn = {"turn_id": "a", "mode": "news", "status": "complete", "submitted_query": "q",
            "response_json": {"resolved_question": capsule, "dialogue_topics": ["J-16", "Karachi", "J-16", 9]}}
    item = select_memory([turn], "news")[0]
    assert item["dialogue_topics"] == ["J-16", "Karachi"]
    capped = select_memory([turn], "news", maxchars=len("q") + len("PLAAF J-16 visits") + 5)
    assert capped[0]["dialogue_topics"] == ["J-16"]


def test_execute_stores_dialogue_topics_and_resolved_question():
    class Planner:
        async def plan(self, **_kw):
            return _plan()

    class Adapter:
        async def retrieve(self, *, plan, **_kw):
            return BranchResult(source="news", status=BranchStatus.COMPLETE, evidence=(_item(),))

    class Synth:
        async def single_source(self, *, context, **_kw):
            return {"answer_markdown": "Answer [N-001].", "status": "complete",
                    "citations": [{"id": "N-001", "source": "news", "title": "Harbor item"}]}

    class Intake:
        async def assess(self, context, memory, budget):
            return IntakeDecision(action="retrieve")

    service = UnifiedChatService(
        repository=_Repo(), config=UnifiedConfig(enabled=True), intake=Intake(),
        stages=RuntimeStages(planner=Planner(), adapters={"news": Adapter()}, reasoners={}, synthesizer=Synth()))
    result = asyncio.run(service._execute(_context(), [], RequestBudget(), {}))
    assert result["dialogue_topics"] == ["J-16", "Harbor item"]
    assert result["resolved_question"]["query"] == "PLAAF J-16 visits"


# ---------------------------------------------------------------- M3 progress

def test_execute_reports_stages_in_order_with_mode_aware_labels():
    seen = []
    tracker = TurnTracker("5", str(uuid4()))
    original = tracker.set_stage
    tracker.set_stage = lambda stage, **kw: (seen.append(stage), original(stage, **kw))[1]

    class Planner:
        async def plan(self, **_kw):
            return _plan()

    class Adapter:
        async def retrieve(self, *, plan, **_kw):
            return BranchResult(source="news", status=BranchStatus.COMPLETE, evidence=(_item(),))

    class Synth:
        async def single_source(self, **_kw):
            return {"answer_markdown": "A [N-001].", "status": "complete", "citations": []}

    class Intake:
        async def assess(self, context, memory, budget):
            return IntakeDecision(action="retrieve")

    service = UnifiedChatService(
        repository=_Repo(), config=UnifiedConfig(enabled=True), intake=Intake(),
        stages=RuntimeStages(planner=Planner(), adapters={"news": Adapter()}, reasoners={}, synthesizer=Synth()))
    asyncio.run(service._execute(_context(), [], RequestBudget(), {}, tracker=tracker))
    assert seen == ["understanding", "planning", "searching", "writing"]
    assert tracker.snapshot()["label"] == "Writing the answer"
    assert progress_module.label_for("searching", "news") == "Searching news"
    assert progress_module.label_for("searching", "social") == "Searching social media"
    assert progress_module.label_for("understanding", None) == "Understanding your question"


def test_turn_walks_queued_to_done_and_terminal_stage_is_sticky(monkeypatch):
    registry = ProgressRegistry()
    monkeypatch.setattr(progress_module, "registry", registry)
    from unified_chat import service as service_module
    monkeypatch.setattr(service_module._progress, "registry", registry)
    repo = _Repo()
    rid = UUID(int=42)

    class Direct:
        async def assess(self, context, memory, budget):
            budget.reserve_model_call(400)
            return IntakeDecision(action="answer", answer_markdown="hi")

    asyncio.run(_service(repo, Direct()).turn(
        {"id": 5}, TurnRequest(message="hello", request_id=rid), Entitlements(news=True, social=True)))
    tracker = registry.get("5", str(rid))
    assert tracker.stage == "done" and tracker.finished
    tracker.set_stage("searching")
    assert tracker.stage == "done"
    snap = tracker.snapshot()
    assert snap["elapsed_ms"] >= 0 and snap["updated_at"].endswith("+00:00")


def test_finished_progress_expires_after_ttl(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(progress_module, "_clock", lambda: now[0])
    registry = ProgressRegistry()
    rid = str(uuid4())
    registry.begin("1", rid).finish("done")
    now[0] += 899
    assert registry.get("1", rid) is not None
    now[0] += 2
    assert registry.get("1", rid) is None


# ---------------------------------------------------------------- G5 standalone query

def test_single_source_prompt_uses_standalone_question_and_keeps_raw_text():
    prompts = []

    def completion(prompt, _tokens):
        prompts.append(prompt)
        return "Answer [N-001]."

    context = _context(ChatMode.NEWS, query="what about last week?", standalone="PLAAF J-16 visits last week")
    branch = BranchResult(source="news", status=BranchStatus.COMPLETE, evidence=(_item(),))
    synth = FinalSynthesizer(UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=completion),
                             UnifiedConfig(enabled=True))
    asyncio.run(synth.single_source(context, _plan().news, branch, RequestBudget()))
    assert '"user_request":"what about last week?"' in prompts[0]
    assert '"standalone_query":"PLAAF J-16 visits last week"' in prompts[0]
    # without a resolved question the raw text is the fallback
    prompts.clear()
    asyncio.run(synth.single_source(_context(ChatMode.NEWS, query="raw only"), _plan().news, branch, RequestBudget()))
    assert '"standalone_query":"raw only"' in prompts[0]


def test_execute_gives_downstream_stages_the_planner_standalone_query():
    seen = {}

    class Planner:
        async def plan(self, **_kw):
            return _plan(standalone="resolved standalone question")

    class Adapter:
        async def retrieve(self, *, context, plan, **_kw):
            seen["adapter"] = context.question
            return BranchResult(source="news", status=BranchStatus.COMPLETE, evidence=(_item(),))

    class Synth:
        async def single_source(self, *, context, **_kw):
            seen["synth"] = (context.submitted_query, context.question)
            return {"answer_markdown": "A", "status": "complete", "citations": []}

    class Intake:
        async def assess(self, context, memory, budget):
            return IntakeDecision(action="retrieve")

    service = UnifiedChatService(
        repository=_Repo(), config=UnifiedConfig(enabled=True), intake=Intake(),
        stages=RuntimeStages(planner=Planner(), adapters={"news": Adapter()}, reasoners={}, synthesizer=Synth()))
    asyncio.run(service._execute(_context(query="and then?"), [], RequestBudget(), {}))
    assert seen["adapter"] == "resolved standalone question"
    assert seen["synth"] == ("and then?", "resolved standalone question")


def test_news_native_plan_uses_resolved_question():
    pytest.importorskip("rag_pipeline_updated")
    from unified_chat.adapters.news import _native_query_plan

    context = _context(ChatMode.NEWS, query="what about last week?", standalone="PLAAF J-16 visits last week")
    plan = _native_query_plan(_plan().news, context)
    assert plan.original_query == "PLAAF J-16 visits last week"
    assert plan.central_scenario.core_event_or_relationship == "PLAAF J-16 visits last week"


# ---------------------------------------------------------------- M1 quality

def test_grounding_metrics_count_markers_and_sentences_without_touching_answer():
    registry = build_registry([_item()], ChatMode.NEWS)
    answer = (
        "# Heading\n"
        "The aircraft visited the harbor twice this month [N-001]. "
        "Another sentence with enough words but no marker at all.\n"
        "Unsupported claim with a bogus marker here [N-009, S-004]. Short."
    )
    metrics = grounding_metrics(answer, registry)
    assert metrics["citation_markers_known"] == 1
    assert metrics["citation_markers_unknown"] == 2
    assert metrics["sentences_total"] == 3
    assert metrics["sentences_with_marker"] == 2
    assert metrics["grounded_sentence_ratio"] == pytest.approx(0.667, abs=0.001)


def test_final_response_carries_quality_and_unchanged_answer():
    text = "The aircraft visited the harbor twice this month [N-001]."
    synth = FinalSynthesizer(
        UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=lambda p, t: text),
        UnifiedConfig(enabled=True))
    branch = BranchResult(source="news", status=BranchStatus.COMPLETE, evidence=(_item(),))
    result = asyncio.run(synth.single_source(_context(), _plan().news, branch, RequestBudget()))
    assert result["answer_markdown"] == text
    assert result["quality"]["citation_markers_known"] == 1
    assert result["quality"]["grounded_sentence_ratio"] == 1.0
    assert all(isinstance(v, (int, float)) for v in result["quality"].values())
