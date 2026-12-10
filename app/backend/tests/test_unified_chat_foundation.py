from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from unified_chat.budgets import BudgetExceeded, RequestBudget
from unified_chat.contracts import (
    BranchResult,
    BranchStatus,
    EvidenceItem,
    RetrievalQuery,
    SourcePlan,
    TimestampPrecision,
)
from unified_chat.coverage import evaluate_coverage
from unified_chat.memory import select_memory
from unified_chat.time_scope import ClarificationRequired, resolve

UTC = timezone.utc
AS_OF = datetime(2026, 10, 6, 10, 0, tzinfo=UTC)


def test_frozen_relative_and_ist_calendar_scopes_are_half_open():
    rolling = resolve("news in the past 24 hours", AS_OF)
    assert rolling.start_utc == datetime(2026, 10, 5, 10, tzinfo=UTC)
    assert rolling.end_utc == AS_OF
    assert rolling.strict

    today_ist = resolve("news today", AS_OF)
    assert today_ist.start_utc == datetime(2026, 10, 5, 18, 30, tzinfo=UTC)
    assert today_ist.end_utc == AS_OF
    assert today_ist.strict


def test_timezone_qualified_and_one_sided_explicit_bounds_stay_strict():
    today_utc = resolve("news today UTC", AS_OF)
    assert today_utc.start_utc == datetime(2026, 10, 6, 0, 0, tzinfo=UTC)
    assert today_utc.end_utc == AS_OF
    assert today_utc.strict

    before_2015 = resolve("news before 2015", AS_OF)
    assert before_2015.start_utc is None
    assert before_2015.end_utc == datetime(2014, 12, 31, 18, 30, tzinfo=UTC)
    assert before_2015.strict
    with pytest.raises(ClarificationRequired, match="ambiguous"):
        resolve("news today EST", AS_OF)
    with pytest.raises(ClarificationRequired, match="Clock-of-day"):
        resolve("news between 09:00 and 11:00 UTC", AS_OF)


def test_temporal_contradictions_require_clarification():
    with pytest.raises(ClarificationRequired):
        resolve("news from the past 24 hours in 2021", AS_OF)


def test_budget_preserves_finalization_reserve_and_counts_http_attempts():
    now = [0.0]
    budget = RequestBudget(
        deadline=90.0,
        reserve_seconds=25.0,
        max_model_attempts=2,
        max_output_tokens=100,
        monotonic=lambda: now[0],
    )
    first = budget.reserve_model_call(40)
    assert first.attempt_number == 1
    now[0] = 66.0
    with pytest.raises(BudgetExceeded, match="reserve"):
        budget.reserve_model_call(20)
    final = budget.reserve_model_call(60, finalization=True)
    assert final.attempt_number == 2
    assert budget.model_attempts == 2
    with pytest.raises(BudgetExceeded, match="attempt"):
        budget.reserve_model_call(1, finalization=True)


def test_default_budget_allows_long_reasoning_without_cumulative_limits():
    now = [0.0]
    budget = RequestBudget(monotonic=lambda: now[0])
    assert budget.deadline == 500.0
    assert budget.reserve_seconds == 0.0
    for _ in range(20):
        budget.reserve_model_call(8192)
    now[0] = 499.0
    budget.reserve_model_call(8192)
    assert budget.model_attempts == 21
    assert budget.reserved_output_tokens == 21 * 8192
    now[0] = 500.0
    with pytest.raises(BudgetExceeded, match="deadline"):
        budget.reserve_model_call(8192, finalization=True)


def test_memory_uses_stored_query_and_only_source_admissible_capsules():
    turns = [
        {
            "id": "t1",
            "mode": "news",
            "submitted_query": "Tell me about the port",
            "response_json": {
                "status": "partial",
                "answer_markdown": "assistant prose is excluded",
                "resolved_question": {
                    "kind": "resolved_question",
                    "query": "Sierra Leone port activity",
                    "source_admissible": True,
                    "authorized_sources": ["news"],
                    "mode": "news",
                },
            },
        },
        {"mode": "news", "submitted_query": "failed", "response_json": {"status": "failed"}},
        {"mode": "social", "submitted_query": "other mode", "response_json": {"status": "complete"}},
    ]
    # Only news is entitled: the social turn and the failed turn are dropped.
    selected = select_memory(turns, "news")
    assert len(selected) == 1
    assert selected[0]["submitted_query"] == "Tell me about the port"
    assert selected[0]["resolved_question"] == "Sierra Leone port activity"
    assert "assistant prose" not in str(selected)
    # A capsule whose sources are outside the allowed modes is not admitted.
    turns[0]["response_json"]["resolved_question"]["authorized_sources"] = ["news", "social"]
    only_news = select_memory(turns, "news", allowed_modes={"news"})
    assert "resolved_question" not in only_news[0]
    both = select_memory(turns, "news", allowed_modes={"news", "social", "hybrid"})
    assert [t["submitted_query"] for t in both] == ["Tell me about the port", "other mode"]
    assert both[0]["resolved_question"] == "Sierra Leone port activity"


def test_coverage_only_credits_usable_planned_evidence():
    plan = SourcePlan(
        source="news",
        subqueries=(RetrievalQuery(id="q1", semantic_query="harbor", keyword_query="harbor"),),
    )
    item = EvidenceItem(
        id="N-001",
        source="news",
        native_id="native-1",
        title="Harbor update",
        text="Verified report",
        published_at=AS_OF - timedelta(minutes=2),
        timestamp_precision=TimestampPrecision.VERIFIED,
        subquery_id="q1",
    )
    result = BranchResult(
        source="news",
        status=BranchStatus.COMPLETE,
        evidence=(item,),
        covered_subqueries=("q1", "forged-q"),
    )
    strict_scope = resolve("news in the past 24 hours", AS_OF)
    report = evaluate_coverage(plan, result, strict_scope)
    assert report.covered_subquery_ids == ("q1",)
    assert report.exhaustive is False
    assert "forged-q" not in report.covered_subquery_ids

    unknown = EvidenceItem(
        id="N-002",
        source="news",
        native_id="native-2",
        title="Undated context",
        text="Context with unknown time",
        timestamp_precision=TimestampPrecision.UNKNOWN,
        subquery_id="q1",
    )
    older = EvidenceItem(
        id="N-003",
        source="news",
        native_id="native-3",
        title="Older context",
        text="Older but useful context",
        published_at=datetime(2020, 1, 1, tzinfo=UTC),
        timestamp_precision=TimestampPrecision.VERIFIED,
        subquery_id="q1",
    )
    policy_result = result.model_copy(update={"evidence": (unknown, older)})
    policy_scope = resolve("latest news about the harbor", AS_OF)
    policy_report = evaluate_coverage(plan, policy_result, policy_scope)
    assert policy_report.usable_evidence_ids == ("N-002", "N-003")
    assert any("estimated or unknown" in note for note in policy_report.limitations)
    assert any("older evidence retained" in note for note in policy_report.limitations)
