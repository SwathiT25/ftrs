"""Offline tests: conversation-state flag, storage/load boundaries and redaction (no DB, no LLM)."""

from __future__ import annotations

import asyncio
import json
from uuid import uuid4

import pytest

from unified_chat.authorization import Entitlements
from unified_chat.budgets import RequestBudget
from unified_chat.config import UnifiedConfig
from unified_chat.contracts import (
    BranchResult, BranchStatus, ChatMode, EvidenceItem, RetrievalQuery, SourcePlan, TimestampPrecision, TurnRequest,
    UnifiedPlan,
)
from unified_chat.conversation_state import STATE_KEY, TurnStateHints, load_state, update_state
from unified_chat.intake import IntakeDecision
from unified_chat.memory import select_memory
from unified_chat.persistence import Claim
from unified_chat.service import RuntimeStages, UnifiedChatService
from tests.test_unified_chat_repository import FakeConn, OTHER, OWNER, SID, make_repo
from tests.test_unified_chat_service import _ResearchIntake, _context

ENT = Entitlements(news=True, social=True)


class _Repo:
    def __init__(self, state=None, with_state_method=True):
        self.completed, self.state_calls, self.state = [], [], state
        if with_state_method:
            self.get_conversation_state = self._get_state

    async def _get_state(self, **kw):
        self.state_calls.append(kw)
        return self.state

    async def is_available(self):
        return True

    async def claim_turn(self, **kw):
        return Claim(kw["session_id"], str(uuid4()), 1, "tok", 1, mode=kw["mode"])

    async def get_memory(self, **kw):
        return []

    async def complete_turn(self, claim, **kw):
        self.completed.append(kw)

    async def fail_turn(self, claim, **kw):
        raise AssertionError("turn failed")


class _Clarify:
    async def assess(self, context, memory, budget, state_summary=None):
        budget.reserve_model_call(400)
        return IntakeDecision(action="clarify", answer_markdown="Which account?")


def _service(repo, intake, flag, **kw):
    return UnifiedChatService(
        repository=repo, intake=intake,
        config=UnifiedConfig(enabled=True, hybrid_enabled=True, conversation_state_enabled=flag), **kw)


def _social_stages(items=3, has_more=False):
    class Planner:
        async def plan(self, *, budget, **_kw):
            budget.reserve_model_call(100)
            return UnifiedPlan(
                standalone_query="posts by handle_a", india_relevance="n/a", route="listing",
                social=SourcePlan(source="social", subqueries=(
                    RetrievalQuery(id="s1", semantic_query="posts", keyword_query="posts",
                                   entities=("handle_a",), platforms=("twitter",), author="handle_a"),)),
            )

    class Adapter:
        async def retrieve(self, *, context, plan, budget):
            ev = tuple(
                EvidenceItem(id=f"S-{i + 1:03d}", source="social", native_id=f"post-{i}", title="SECRET TITLE",
                             text="SECRET TEXT", timestamp_precision=TimestampPrecision.UNKNOWN, subquery_id="s1",
                             metadata={"platform": "twitter", "author": "handle_a"})
                for i in range(items))
            return BranchResult(source="social", status=BranchStatus.COMPLETE, evidence=ev,
                                covered_subqueries=("s1",))

    class Reasoner:
        async def reason(self, *, plan, **_kw):
            from unified_chat.contracts import BranchMemo
            return BranchMemo(source="social", claims=(), status="complete")

    class Synth:
        async def single_source(self, **_kw):
            return {"answer_markdown": "ok", "citations": [], "status": "complete"}

    return RuntimeStages(planner=Planner(), adapters={"social": Adapter()},
                         reasoners={"social": Reasoner()}, synthesizer=Synth())


# ------------------------------------------------------------------ config

def test_flag_default_off_lazy_and_parsed(monkeypatch):
    assert UnifiedConfig().conversation_state_enabled is False
    assert UnifiedConfig.from_env({}).conversation_state_enabled is False
    assert UnifiedConfig.from_env({"UNIFIED_CHAT_CONVERSATION_STATE_ENABLED": "true"}).conversation_state_enabled
    with pytest.raises(ValueError):
        UnifiedConfig.from_env({"UNIFIED_CHAT_CONVERSATION_STATE_ENABLED": "maybe"})


# ------------------------------------------------------------------ service: flag off / on

def test_flag_off_writes_no_state_and_never_queries_it():
    repo = _Repo(with_state_method=False)  # any call would raise AttributeError
    result = asyncio.run(_service(repo, _Clarify(), False).turn({"id": 5}, TurnRequest(message="x"), ENT))
    assert STATE_KEY not in result and STATE_KEY not in repo.completed[0]["response"]


def test_flag_on_clarify_persists_pending_state_but_hides_it():
    repo = _Repo()
    result = asyncio.run(_service(repo, _Clarify(), True).turn({"id": 5}, TurnRequest(message="get posts"), ENT))
    assert STATE_KEY not in result
    saved = repo.completed[0]["response"][STATE_KEY]
    state = load_state(saved)
    assert state.goals[0].status == "pending" and state.goals[0].standalone_query == "get posts"
    call = repo.state_calls[0]
    assert call["owner_id"] == "5" and call["allowed_modes"] == {"news", "social", "hybrid"}


def test_flag_on_retrieve_stores_ids_only_and_loads_previous_state():
    prev = update_state(None, turn_index=1, standalone_query="old goal", mode="social")
    repo = _Repo(state=json.loads(json.dumps(prev.model_dump(mode="json"))))
    service = _service(repo, _ResearchIntake(), True, stages=_social_stages())
    result = asyncio.run(service.turn({"id": 5}, TurnRequest(message="posts by handle_a", mode="social"), ENT))
    assert STATE_KEY not in result
    raw = repo.completed[0]["response"][STATE_KEY]
    blob = json.dumps(raw)
    assert "SECRET" not in blob
    state = load_state(raw)
    assert [g.goal_id for g in state.goals] == ["g1", "g2"]  # previous goal carried, new one added
    goal = state.goals[1]
    assert goal.status == "complete" and goal.sources == ("social",) and goal.entities == ("handle_a",)
    assert goal.platforms == ("twitter",) and "social" in goal.plan
    assert [i.item_id for i in state.ledger] == ["post-0", "post-1", "post-2"]
    assert state.ledger[0].author == "handle_a"


def test_state_failure_never_fails_the_turn(monkeypatch):
    import unified_chat.service as svc
    monkeypatch.setattr(svc, "next_state", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    repo = _Repo()
    result = asyncio.run(_service(repo, _Clarify(), True).turn({"id": 5}, TurnRequest(message="x"), ENT))
    assert result["status"] == "clarification_required" and STATE_KEY not in repo.completed[0]["response"]


def test_unavailable_state_load_degrades_without_failing():
    from unified_chat.persistence import RepositoryUnavailable
    repo = _Repo()

    async def boom(**_kw):
        raise RepositoryUnavailable("down")

    repo.get_conversation_state = boom
    result = asyncio.run(_service(repo, _Clarify(), True).turn({"id": 5}, TurnRequest(message="x"), ENT))
    assert result["status"] == "clarification_required"


def test_state_hints_hook_sets_action_goal_and_branch_info():
    prev = update_state(None, turn_index=1, standalone_query="posts by handle_a", mode="social", sources=("social",))
    repo = _Repo(state=prev.model_dump(mode="json"))
    service = _service(repo, _ResearchIntake(), True, stages=_social_stages())
    hints = TurnStateHints(action="continue", goal_id="g1",
                           branch_info={"social": {"cursor": "opaque", "parameters": {"k": 1}}})
    ctx = _context(ChatMode.SOCIAL)
    response = asyncio.run(service._execute(
        ctx, [], RequestBudget(max_model_attempts=6, max_output_tokens=3500), {"selected": "social"},
        conversation_state=prev, state_hints=hints,
    ))
    state = load_state(response[STATE_KEY])
    assert [g.goal_id for g in state.goals] == ["g1"] and state.goals[0].updated_turn == 2
    assert state.branches[0].parameters == {"k": 1}


# ------------------------------------------------------------------ redaction

def test_replay_and_history_and_memory_strip_internal_state():
    stored = {"status": "complete", "answer_markdown": "a", "citations": [], "mode": "social", STATE_KEY: {"version": 1}}
    repo = _Repo()

    async def replay(**kw):
        return Claim("s", "t", 1, "", 1, replay=stored, mode="social")

    repo.claim_turn = replay
    out = asyncio.run(_service(repo, _Clarify(), True).turn({"id": 5}, TurnRequest(message="x"), ENT))
    assert STATE_KEY not in out and STATE_KEY in stored  # stored copy untouched

    async def history(owner_id, session_id, modes):
        return [{"turn_id": "t", "submitted_query": "q", "answer_markdown": "a", "mode": "social",
                 "coverage_json": {}, "citations_json": [], "created_at": "now", STATE_KEY: {"v": 1}}]

    repo.get_history = history
    rows = asyncio.run(_service(repo, _Clarify(), True).history("5", SID, {"social"}))
    assert STATE_KEY not in json.dumps(rows, default=str)

    rows = [{"turn_id": "t1", "user_message": "q", "mode": "social", "status": "complete",
             "response_json": {"dialogue_topics": ["x"], STATE_KEY: {"goals": "SECRET-CURSOR"}}}]
    assert "SECRET-CURSOR" not in json.dumps(select_memory(rows, "social"))


# ------------------------------------------------------------------ repository

def test_repository_loads_latest_authorized_state_with_owner_and_modes():
    state = {"version": 1, "goals": []}
    conn = FakeConn([("_conversation_state", [{"state": json.dumps(state)}], 1)])
    got = asyncio.run(make_repo(conn).get_conversation_state(owner_id=str(OWNER), session_id=SID, allowed_modes={"news"}))
    assert got == state
    sql, params = conn.find("_conversation_state' AS state")[0]
    assert "t.owner_id=%s" in sql and "t.mode = ANY(%s)" in sql and "ORDER BY t.sequence_no DESC LIMIT 1" in sql
    assert "status IN ('complete','partial')" in sql
    assert params[0] == OWNER and params[2] == ["news"]
    assert conn.find("INSERT") == [] and conn.find("UPDATE") == []


def test_repository_returns_none_for_other_owner_or_missing_state():
    conn = FakeConn([("_conversation_state", [], 0)])
    assert asyncio.run(make_repo(conn).get_conversation_state(owner_id=str(OTHER), session_id=SID, allowed_modes={"news"})) is None
    assert conn.find("_conversation_state' AS state")[0][1][0] == OTHER
    conn = FakeConn([("_conversation_state", [{"state": "not json"}], 1)])
    assert asyncio.run(make_repo(conn).get_conversation_state(owner_id=str(OWNER), session_id=SID, allowed_modes={"news"})) is None
