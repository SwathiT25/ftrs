"""Offline tests for the bounded conversation state (no DB, no LLM)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from unified_chat import conversation_state as cs
from unified_chat.conversation_state import (
    BranchUpdate, ItemRef, check_integrity, dump_state, load_state, model_summary, strip_internal_state, update_state,
)

T0 = datetime(2026, 10, 1, tzinfo=timezone.utc)


def _items(prefix: str, start: int, n: int, platform: str = "twitter") -> tuple[ItemRef, ...]:
    return tuple(
        ItemRef(item_id=f"{prefix}{i}", platform=platform, author="handle_a", published_at=T0)
        for i in range(start, start + n)
    )


def _social(items, *, has_more=False, cursor=None, total=None, reason=None, ref=None):
    return BranchUpdate(
        source="social", platform="twitter", branch_ref=ref, parameters={"author": "handle_a", "limit": 10},
        matched=len(items), items=items, has_more=has_more, estimated_total=total, cursor=cursor,
        incomplete_reason=reason,
    )


def _first(**kw):
    return update_state(
        None, turn_index=1, standalone_query="posts by @handle_a last month", mode="social",
        sources=("social",), platforms=("twitter",), entities=("@handle_a",),
        branches=[_social(_items("p", 0, 10), has_more=True, cursor="opaque-1", total=47)], **kw,
    )


def test_partial_when_resumable_and_complete_when_exhausted():
    state = _first()
    goal = state.goals[0]
    assert goal.goal_id == "g1" and goal.status == "partial"
    assert state.branches[0].returned == 10 and state.branches[0].resumable
    assert len(state.ledger) == 10 and goal.ledger_refs == tuple(i.ref for i in state.ledger)
    assert [i.rank for i in state.ledger] == list(range(10))

    done = update_state(
        state, turn_index=2, standalone_query="next 10", mode="social", action="continue", goal_id="g1",
        branches=[_social(_items("p", 10, 10), total=20, ref=state.branches[0].branch_ref)],
    )
    assert len(done.goals) == 1 and done.goals[0].goal_id == "g1"
    assert done.goals[0].status == "complete"
    assert done.goals[0].standalone_query == "posts by @handle_a last month"  # continue keeps the goal's query
    assert done.branches[0].returned == 20 and done.branches[0].cursor is None
    assert [i.rank for i in done.ledger] == list(range(20))
    assert done.goals[0].updated_turn == 2 and done.goals[0].turn_index == 1
    assert check_integrity(done) == []


def test_continue_advances_cursor_and_dedupes_ledger():
    state = _first()
    ref = state.branches[0].branch_ref
    nxt = update_state(
        state, turn_index=2, standalone_query="more", mode="social", action="continue", goal_id="g1",
        branches=[_social(_items("p", 8, 4), has_more=True, cursor="opaque-2", total=47, ref=ref)],
    )
    assert len(nxt.ledger) == 12  # p8, p9 already known
    assert nxt.branches[0].cursor == "opaque-2" and nxt.goals[0].status == "partial"


@pytest.mark.parametrize("reason", ["cap", "timeout", "budget"])
def test_incomplete_reason_makes_goal_partial(reason):
    state = update_state(
        None, turn_index=1, standalone_query="q", mode="social", sources=("social",),
        branches=[_social(_items("p", 0, 3), reason=reason)],
    )
    assert state.goals[0].status == "partial" and state.branches[0].incomplete_reason == reason


def test_has_more_without_cursor_is_not_resumable():
    state = update_state(
        None, turn_index=1, standalone_query="q", mode="social",
        branches=[_social(_items("p", 0, 3), has_more=True, cursor=None)],
    )
    assert state.goals[0].status == "complete"


def test_pending_for_clarification_and_blocked():
    pending = update_state(None, turn_index=1, standalone_query="which account?", mode="social", outcome="clarify")
    assert pending.goals[0].status == "pending" and not pending.branches and not pending.ledger
    blocked = update_state(None, turn_index=1, standalone_query="q", mode="news", outcome="blocked")
    assert blocked.goals[0].status == "blocked"
    failed = update_state(
        None, turn_index=1, standalone_query="q", mode="social",
        branches=[BranchUpdate(source="social", incomplete_reason="error")],
    )
    assert failed.goals[0].status == "blocked"


def test_hybrid_one_failed_branch_is_partial():
    state = update_state(
        None, turn_index=1, standalone_query="q", mode="hybrid", sources=("news", "social"),
        branches=[
            BranchUpdate(source="news", items=(ItemRef(item_id="n1"),), matched=1),
            BranchUpdate(source="social", incomplete_reason="error"),
        ],
    )
    assert state.goals[0].status == "partial"


def test_refine_replaces_rerun_branches_on_same_goal_and_expand_adds_source():
    state = _first()
    refined = update_state(
        state, turn_index=2, standalone_query="posts by @handle_a last week", mode="social", action="refine",
        goal_id="g1", sources=("social",), time_window={"start": T0, "end": None, "strict": True},
        branches=[_social(_items("p", 0, 5))],
    )
    assert len(refined.goals) == 1 and len(refined.branches) == 1
    assert refined.goals[0].status == "complete" and refined.goals[0].time_window.strict
    expanded = update_state(
        refined, turn_index=3, standalone_query="and news", mode="hybrid", action="expand", goal_id="g1",
        sources=("news",), branches=[BranchUpdate(source="news", items=(ItemRef(item_id="n1"),), matched=1)],
    )
    assert expanded.goals[0].sources == ("social", "news") and len(expanded.branches) == 2
    assert check_integrity(expanded) == []


def test_answer_from_ledger_keeps_goal_state():
    state = _first()
    same = update_state(
        state, turn_index=2, standalone_query="which was the oldest?", mode="social",
        action="answer_from_ledger", goal_id="g1",
    )
    assert same.goals[0].status == "partial" and same.ledger == state.ledger and len(same.goals) == 1


def test_unknown_goal_or_new_opens_new_goal():
    state = _first()
    other = update_state(state, turn_index=2, standalone_query="x", mode="news", action="continue", goal_id="g99")
    assert [g.goal_id for g in other.goals] == ["g1", "g2"]
    new = update_state(state, turn_index=2, standalone_query="y", mode="news", action="new", goal_id="g1")
    assert [g.goal_id for g in new.goals] == ["g1", "g2"]


def test_full_goal_cap_and_old_complete_goals_compact():
    state = None
    for turn in range(1, 15):
        state = update_state(
            state, turn_index=turn, standalone_query=f"topic {turn} " + "x" * 300, mode="news", sources=("news",),
            entities=("E",), plan={"news": {"subqueries": [f"q{turn}"]}},
            branches=[BranchUpdate(source="news", items=(ItemRef(item_id=f"n{turn}"),), matched=1)],
        )
    full = [g for g in state.goals if not g.compact]
    compact = [g for g in state.goals if g.compact]
    assert len(full) == cs.KEEP_RECENT_COMPLETE and compact
    for g in compact:
        assert len(g.standalone_query) <= cs.COMPACT_QUERY_CHARS
        assert not g.ledger_refs and not g.branch_refs and not g.plan and g.status == "complete"
    assert len(state.ledger) == len(full) and check_integrity(state) == []

    # partial goals stay full up to MAX_FULL_GOALS, then the oldest shrinks (integrity kept)
    state = None
    for turn in range(1, 13):
        state = update_state(
            state, turn_index=turn, standalone_query=f"p{turn}", mode="social",
            branches=[_social(_items(f"t{turn}_", 0, 2), has_more=True, cursor="c", total=9)],
        )
    assert sum(1 for g in state.goals if not g.compact) == cs.MAX_FULL_GOALS
    assert check_integrity(state) == []
    assert all(g.status == "partial" for g in state.goals)


def test_ledger_and_branch_caps_keep_integrity():
    state = None
    for turn in range(1, 6):
        state = update_state(
            state, turn_index=turn, standalone_query=f"q{turn}", mode="social",
            branches=[_social(_items(f"t{turn}_", 0, 60), has_more=True, cursor="c")],
        )
    assert len(state.ledger) <= cs.MAX_LEDGER_ITEMS
    assert check_integrity(state) == []
    many = update_state(
        None, turn_index=1, standalone_query="q", mode="social",
        branches=[BranchUpdate(source="social", platform=f"p{i}", items=(ItemRef(item_id=f"i{i}"),)) for i in range(40)],
    )
    assert len(many.branches) <= cs.MAX_BRANCHES and check_integrity(many) == []


def test_total_size_cap(monkeypatch):
    monkeypatch.setattr(cs, "MAX_STATE_BYTES", 6000)
    state = None
    for turn in range(1, 9):
        state = update_state(
            state, turn_index=turn, standalone_query=f"q{turn}", mode="social",
            branches=[_social(_items(f"t{turn}_", 0, 40), has_more=True, cursor="c" * 500)],
        )
    assert len(json.dumps(dump_state(state))) <= 6000 + 200
    assert check_integrity(state) == []


def test_oversized_plan_and_parameters_are_bounded():
    state = update_state(None, turn_index=1, standalone_query="q", mode="news", plan={"x": "y" * 20000})
    assert state.goals[0].plan == {}
    with pytest.raises(ValidationError):
        cs.BranchContinuation(branch_ref="b1", source="news", parameters={"x": "y" * 9000})


def test_no_content_fields_in_serialization():
    forbidden = {"title", "text", "url", "snippet", "content", "body", "answer", "answer_markdown"}
    for model in (cs.LedgerItem, cs.BranchContinuation, cs.Goal, cs.ConversationState, cs.ItemRef):
        assert not forbidden & set(model.model_fields)
    with pytest.raises(ValidationError):
        cs.LedgerItem(ref="l1", source="news", item_id="1", rank=0, branch_ref="b1", text="leak")
    state = _first()

    def keys(node):
        if isinstance(node, dict):
            for k, v in node.items():
                yield k
                yield from keys(v)
        elif isinstance(node, list):
            for v in node:
                yield from keys(v)

    assert not forbidden & set(keys(dump_state(state)))


def test_model_summary_has_no_cursor_parameters_or_ids():
    state = _first()
    summary = model_summary(state)
    blob = json.dumps(summary)
    for secret in ("opaque-1", "p0", "p9", "limit", "parameters", "cursor", "item_id", "branch_ref", "l1", "b1"):
        assert secret not in blob
    goal = summary["goals"][0]
    assert goal["id"] == "g1" and goal["status"] == "partial" and goal["has_more"] is True
    assert goal["returned"] == 10 and goal["estimated_total"] == 47
    assert goal["entities"] == ["@handle_a"] and goal["sources"] == ["social"]
    assert model_summary(None) == {"goals": []}


def test_model_summary_compact_goal_is_one_line():
    state = None
    for turn in range(1, 6):
        state = update_state(state, turn_index=turn, standalone_query=f"t{turn}", mode="news")
    compact = [g for g in model_summary(state)["goals"] if "returned" not in g]
    assert compact and set(compact[0]) == {"id", "query", "status", "mode", "sources"}


def test_json_round_trip_and_tolerant_load():
    state = _first()
    raw = json.loads(json.dumps(dump_state(state)))
    assert load_state(raw) == state
    assert load_state(json.dumps(raw)) == state
    assert load_state(None) is None and load_state({"version": 99}) is None
    assert load_state({"version": 1, "goals": "bad"}) is None


def test_strip_internal_state():
    resp = {"answer_markdown": "a", cs.STATE_KEY: {"x": 1}}
    assert cs.STATE_KEY not in strip_internal_state(resp) and cs.STATE_KEY in resp
    plain = {"a": 1}
    assert strip_internal_state(plain) is plain


def test_branch_update_from_result_is_defensive_about_new_fields():
    evidence = SimpleNamespace(native_id="123", published_at=T0, metadata={"platform": "twitter", "author": "handle_a"})
    old = SimpleNamespace(evidence=(evidence,), status=SimpleNamespace(value="partial"))
    update = cs.branch_update_from_result("social", old, parameters={"limit": 10})
    assert update.items[0].item_id == "123" and update.incomplete_reason == "cap" and not update.has_more
    new = SimpleNamespace(evidence=(evidence,), status="complete", has_more=True, estimated_total=47, cursor="c")
    update = cs.branch_update_from_result("social", new)
    assert update.has_more and update.estimated_total == 47 and update.cursor == "c" and update.incomplete_reason is None


def test_a_full_exclude_cursor_fits_the_state():
    # Live 21/10/2026: a 100+-id exclude cursor overflowed a 2000-char field and the state was not saved.
    from types import SimpleNamespace
    from unified_chat.conversation_state import branch_update_from_result
    from unified_chat.pagination import MAX_EXCLUDED_IDS, exclude_cursor
    cur = exclude_cursor("social", [f"x_twitter_posts:{1000000 + i}" for i in range(MAX_EXCLUDED_IDS)], 20)
    branch = SimpleNamespace(evidence=(), status="complete", has_more=True, estimated_total=None,
                             continuation=cur, incomplete_reason=None)
    assert branch_update_from_result("social", branch).cursor == cur
