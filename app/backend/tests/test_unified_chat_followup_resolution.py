"""Offline tests for structured follow-up resolution (T5): intake schema/prompt/validation + server-side resolve."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from unified_chat.budgets import RequestBudget
from unified_chat.config import UnifiedConfig
from unified_chat.contracts import RequestContext, TimeScope
from unified_chat.conversation_state import BranchUpdate, ItemRef, model_summary, update_state
from unified_chat.followups import (
    NO_LEDGER, NO_MORE_RESULTS, SOURCE_NOT_AVAILABLE, UNRESOLVED_REFERENCE, Direct, FollowupPlan, plan_from_goal,
    resolve_followup,
)
from unified_chat.intake import FollowupIntakeDecision, IntakeAgent, clean_diff
from unified_chat.llm import UnifiedLLMOutputError, UnifiedYuktaLLM

NOW = datetime(2026, 10, 21, 10, 0, tzinfo=timezone.utc)
CURSOR = "OPAQUE-CURSOR-VALUE-123"
PLAN = {"social": {"subqueries": [{"id": "q1", "semantic_query": "posts", "keyword_query": "posts",
                                   "entities": ["handle_a"], "platforms": ["twitter"], "author": "handle_a"}],
                   "coverage_goals": []}, "route": "listing", "india_relevance": "n/a"}


def _state():
    s = update_state(
        None, turn_index=1, standalone_query="latest posts by @handle_a", mode="social", sources=("social",),
        plan=PLAN, branches=[BranchUpdate(
            source="social", parameters={"secret": "PARAM"}, matched=3, has_more=True, estimated_total=25, cursor=CURSOR,
            items=tuple(ItemRef(item_id=f"tweets:{i}") for i in range(3)))])
    return update_state(s, turn_index=2, standalone_query="airshow reports", mode="news", sources=("news",),
                        branches=[BranchUpdate(source="news", matched=1, items=(ItemRef(item_id="news:77"),))])


def _ctx(mode="hybrid"):
    return RequestContext(owner_id="1", submitted_query="x", mode=mode, request_id=uuid4(), as_of=NOW,
                          scope=TimeScope(as_of=NOW, strict=False, mode="intake_pending"), deadline=10**12)


def _assess(output, state=None, mode="hybrid"):
    prompts = []

    def model(prompt, tokens):
        prompts.append(prompt)
        return json.dumps(output)

    budget = RequestBudget()
    agent = IntakeAgent(UnifiedYuktaLLM(config=UnifiedConfig(enabled=True), offline_call=model))
    summary = model_summary(state) if state is not None else None
    decision = asyncio.run(agent.assess(_ctx(mode), [], budget, state_summary=summary))
    return decision, prompts, budget


def _retrieve(**fields):
    return {"action": "retrieve", "time_mode": "open", **fields}


@pytest.mark.parametrize("fields,expected", [
    ({"followup_action": "continue", "goal_id": "g1"}, ("continue", "g1", {}, None)),
    ({"followup_action": "refine", "goal_id": "g1", "diff": {"limit": 5, "bogus": 1}}, ("refine", "g1", {"limit": 5}, None)),
    ({"followup_action": "expand", "goal_id": "g2", "expand_source": "social"}, ("expand", "g2", {}, "social")),
    ({"followup_action": "answer_from_ledger", "goal_id": "g1"}, ("answer_from_ledger", "g1", {}, None)),
    ({"followup_action": "new"}, ("new", None, {}, None)),
])
def test_each_action_is_accepted_in_one_model_call(fields, expected):
    decision, prompts, budget = _assess(_retrieve(**fields), _state())
    assert (decision.followup_action, decision.goal_id, decision.diff, decision.expand_source) == expected
    assert decision.action == "retrieve"
    assert len(prompts) == 1 and budget.model_attempts == 1  # still the single intake call


def test_clarify_is_kept_when_the_model_chose_it():
    decision, _, _ = _assess({"action": "clarify", "answer_markdown": "Which account?", "followup_action": "clarify"}, _state())
    assert decision.action == "clarify" and decision.followup_action == "clarify" and decision.answer_markdown == "Which account?"


def test_unknown_goal_refine_becomes_new_and_other_actions_clarify():
    decision, _, _ = _assess(_retrieve(followup_action="refine", goal_id="g42", diff={"limit": 2}), _state())
    assert decision.followup_action == "new" and decision.goal_id is None and decision.diff == {}
    for action in ("continue", "answer_from_ledger", "expand"):
        decision, _, _ = _assess(_retrieve(followup_action=action, goal_id="g42", expand_source="social"), _state())
        assert decision.action == "clarify" and decision.answer_markdown == UNRESOLVED_REFERENCE
        assert decision.start_utc is None and decision.followup_action == "clarify"


def test_expand_to_an_unauthorized_source_is_a_fixed_clarification():
    decision, _, _ = _assess(_retrieve(followup_action="expand", goal_id="g2", expand_source="social"), _state(), mode="news")
    assert decision.action == "clarify" and decision.answer_markdown == SOURCE_NOT_AVAILABLE
    decision, _, _ = _assess(_retrieve(followup_action="expand", goal_id="g2"), _state())  # no source named
    assert decision.answer_markdown == UNRESOLVED_REFERENCE


def test_expand_to_a_source_the_goal_already_has_answers_from_the_ledger():
    decision, _, _ = _assess(_retrieve(followup_action="expand", goal_id="g1", expand_source="social"), _state())
    assert decision.followup_action == "answer_from_ledger" and decision.expand_source is None


def test_goal_actions_need_retrieve_otherwise_the_direct_reply_stands():
    decision, _, _ = _assess({"action": "answer", "answer_markdown": "Hi!", "followup_action": "continue", "goal_id": "g1"}, _state())
    assert decision.action == "answer" and decision.followup_action is None and decision.goal_id is None


def test_diff_is_bounded_and_typed():
    raw = {"entity": "  Indian   Air Force ", "limit": 500, "format": "x" * 500, "time_window": 3, "bogus": "x", "aspect": ""}
    assert clean_diff(raw) == {"entity": "Indian Air Force", "format": "x" * 100}
    assert clean_diff({"limit": True}) == {} and clean_diff("nope") == {}
    with pytest.raises(ValueError):
        FollowupIntakeDecision(action="retrieve", diff={"entity": "x" * 2000})


def test_prompt_carries_the_summary_only_never_cursors_params_or_native_ids():
    _, prompts, _ = _assess(_retrieve(followup_action="continue", goal_id="g1"), _state())
    prompt = prompts[0]
    assert "CONVERSATION STATE" in prompt and "latest posts by @handle_a" in prompt and '"id":"g1"' in prompt
    for secret in (CURSOR, "PARAM", "tweets:0", "news:77"):
        assert secret not in prompt
    assert "'next 10'" in prompt and "NOT clarifications" in prompt


def test_without_state_intake_is_unchanged_same_prompt_same_schema_same_token_reservation():
    d1, p1, b1 = _assess(_retrieve())
    d2, p2, _ = _assess(_retrieve(), state=update_state(None, turn_index=1, standalone_query="x", mode="news").model_copy(update={"goals": ()}))
    assert p1 == p2 and "CONVERSATION STATE" not in p1[0] and "conversation_state" not in p1[0]
    assert b1.reserved_output_tokens == 400 and not hasattr(d1, "followup_action")
    # the old schema does not know the follow-up fields: a model that emits them is rejected exactly as before
    with pytest.raises(UnifiedLLMOutputError):
        _assess(_retrieve(followup_action="continue", goal_id="g1"))


# ------------------------------------------------------------------ server-side resolve_followup

def _decision(**fields):
    return FollowupIntakeDecision(action="retrieve", **fields)


AUTH_BOTH = ("news", "social")


def test_resolve_continue_collects_cursor_branch_and_prior_count_server_side():
    plan = resolve_followup(_decision(followup_action="continue", goal_id="g1"), _state(), AUTH_BOTH, "next 10")
    assert isinstance(plan, FollowupPlan) and plan.sources == ("social",) and plan.cursors == {"social": CURSOR}
    assert plan.prior_returned == {"social": 3} and plan.is_static and not plan.runs_planner
    assert CURSOR not in repr(plan) and plan.branch_refs["social"].startswith("b")
    assert plan_from_goal(plan.goal, plan.sources).social.subqueries[0].author == "handle_a"


def test_resolve_continue_without_a_resumable_branch_is_a_fixed_no_more_reply():
    out = resolve_followup(_decision(followup_action="continue", goal_id="g2"), _state(), AUTH_BOTH, "more")
    assert out == Direct(NO_MORE_RESULTS, status="complete", keep_state=True)


def test_resolve_ledger_uses_ids_from_state_and_requires_authorized_sources():
    plan = resolve_followup(_decision(followup_action="answer_from_ledger", goal_id="g1"), _state(), AUTH_BOTH, "in short")
    assert plan.ledger_ids == {"social": ("tweets:0", "tweets:1", "tweets:2")}
    assert resolve_followup(_decision(followup_action="answer_from_ledger", goal_id="g1"), _state(), ("news",), "x") == Direct(SOURCE_NOT_AVAILABLE)
    # g2 has no stored plan snapshot: nothing to replay -> the reference cannot be resolved
    assert resolve_followup(_decision(followup_action="answer_from_ledger", goal_id="g2"), _state(), AUTH_BOTH, "x") == Direct(UNRESOLVED_REFERENCE)
    empty = update_state(None, turn_index=1, standalone_query="q", mode="news", sources=("news",), plan={"news": {"subqueries": [
        {"id": "q1", "semantic_query": "a", "keyword_query": "a"}]}})
    assert resolve_followup(_decision(followup_action="answer_from_ledger", goal_id="g1"), empty, AUTH_BOTH, "x").text == NO_LEDGER


def test_resolve_expand_checks_authorization_again_and_refine_marks_clarification_answers():
    expand = _decision(followup_action="expand", goal_id="g2", expand_source="social")
    assert resolve_followup(expand, _state(), ("news",), "x") == Direct(SOURCE_NOT_AVAILABLE)
    assert resolve_followup(expand, _state(), AUTH_BOTH, "x").runs_planner
    pending = update_state(None, turn_index=1, standalone_query="posts about it", mode="social", outcome="clarify")
    refine = resolve_followup(_decision(followup_action="refine", goal_id="g1"), pending, AUTH_BOTH, "Karachi")
    assert refine.diff == {"clarification_answer": "Karachi"}


def test_resolve_compact_goals_cannot_continue_but_refine_falls_back_to_new():
    state = _state()
    state = state.model_copy(update={"goals": tuple(g.model_copy(update={"compact": True, "plan": {}, "ledger_refs": (), "branch_refs": ()}) for g in state.goals)})
    assert resolve_followup(_decision(followup_action="continue", goal_id="g1"), state, AUTH_BOTH, "x").status == "clarification_required"
    assert resolve_followup(_decision(followup_action="refine", goal_id="g1"), state, AUTH_BOTH, "x") is None
    assert resolve_followup(_decision(followup_action="new"), state, AUTH_BOTH, "x") is None


def test_followup_action_written_into_action_is_read_as_retrieve():
    # Live 21/10/2026: gemma returned {"action": "refine", ...}; the turn failed schema validation.
    from unified_chat.intake import FollowupIntakeDecision
    for act in ("refine", "expand", "answer_from_ledger", "continue"):
        d = FollowupIntakeDecision.model_validate({"action": act, "goal_id": "g1", "time_mode": "open"})
        assert d.action == "retrieve" and d.followup_action == act
    kept = FollowupIntakeDecision.model_validate({"action": "expand", "followup_action": "expand", "expand_source": "social"})
    assert kept.followup_action == "expand" and kept.expand_source == "social"


def test_followup_action_in_action_keeps_the_time_window_from_json():
    # Live 21/10/2026: after the remap, "2026-09-01T00:00:00Z" was rejected in strict mode (11 failed turns).
    from unified_chat.intake import FollowupIntakeDecision
    raw = json.dumps({"action": "refine", "goal_id": "g1", "time_mode": "explicit", "strict": True,
                      "start_utc": "2026-09-01T00:00:00Z", "end_utc": "2026-09-30T23:59:59.5Z"})
    d = FollowupIntakeDecision.model_validate_json(raw, strict=True)
    assert d.action == "retrieve" and d.followup_action == "refine"
    assert d.start_utc.isoformat() == "2026-09-01T00:00:00+00:00" and d.end_utc.tzinfo is not None


def test_plain_retrieve_followup_decision_keeps_the_time_window_from_json():
    # The remap is not the trigger: any FollowupIntakeDecision with a window failed in strict JSON validation.
    from unified_chat.intake import FollowupIntakeDecision
    raw = json.dumps({"action": "retrieve", "followup_action": "refine", "goal_id": "g1", "time_mode": "explicit",
                      "strict": True, "start_utc": "2026-09-01T00:00:00Z", "end_utc": "2026-09-30T23:59:59Z"})
    d = FollowupIntakeDecision.model_validate_json(raw, strict=True)
    assert d.start_utc.year == 2026 and d.end_utc.day == 30
    assert FollowupIntakeDecision.model_validate_json(raw.replace('"refine"', '"continue"'), strict=True).followup_action == "continue"
