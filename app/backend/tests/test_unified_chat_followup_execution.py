"""Offline integration tests for follow-up execution (T6): fake intake/planner/adapters/synthesizer, in-memory repo."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from unified_chat.authorization import Entitlements
from unified_chat.config import UnifiedConfig
from unified_chat.contracts import (
    BranchMemo, BranchResult, BranchStatus, ChatMode, EvidenceItem, RetrievalQuery, SourcePlan, TimestampPrecision, TurnRequest,
    UnifiedPlan,
)
from unified_chat.conversation_state import STATE_KEY, load_state, model_summary
from unified_chat.coverage import pagination_notes
from unified_chat.intake import FollowupIntakeDecision, validate_followup
from unified_chat.pagination import PageCursor, decode_cursor, encode_cursor, exclude_cursor, trim_cursor
from unified_chat.persistence import Claim
from unified_chat.service import RuntimeStages, UnifiedChatService

ENT = Entitlements(news=True, social=True)
USER = {"id": 5}
NOW = datetime(2026, 10, 21, 10, 0, tzinfo=timezone.utc)


def _item(source, i, prefix, text="TEXT"):
    return EvidenceItem(
        id=f"{prefix}-{i + 1:03d}", source=source, native_id=f"{'tweets' if source == 'social' else 'news'}:{source}{i}",
        title="", text=f"{text} {i}", published_at=NOW, timestamp_precision=TimestampPrecision.VERIFIED,
        subquery_id="q1", metadata={"platform": "twitter" if source == "social" else None, "author": "handle_a"})


class Repo:
    """Persists completed responses; the conversation state is the newest stored one (as the real repo does)."""

    def __init__(self):
        self.completed = []

    async def is_available(self):
        return True

    async def claim_turn(self, **kw):
        return Claim(kw["session_id"], str(uuid4()), len(self.completed) + 1, "tok", 1, mode=kw["mode"])

    async def get_memory(self, **kw):
        return []

    async def get_conversation_state(self, **kw):
        for done in reversed(self.completed):
            if STATE_KEY in done["response"]:
                return json.loads(json.dumps(done["response"][STATE_KEY]))
        return None

    async def complete_turn(self, claim, **kw):
        self.completed.append(kw)

    async def fail_turn(self, claim, **kw):
        raise AssertionError("turn failed")


class Intake:
    """Scripted intake. Applies the real validation, as IntakeAgent.assess does."""

    def __init__(self):
        self.script = []
        self.summaries = []

    def next(self, **fields):
        self.script.append(fields)

    async def assess(self, context, memory, budget, state_summary=None):
        budget.reserve_model_call(400)
        self.summaries.append(state_summary)
        fields = self.script.pop(0)
        if "answer_markdown" in fields:
            fields.setdefault("action", "clarify")
        fields.setdefault("action", "retrieve")
        decision = FollowupIntakeDecision(**fields)
        if state_summary:
            authorized = ("news", "social") if context.mode.value == "hybrid" else (context.mode.value,)
            decision = validate_followup(decision, state_summary, authorized)
        return decision


class Pages:
    """A paged source with ``total`` items; keeps every retrieve/fetch call for assertions."""

    def __init__(self, source, total=25, page=10, fail_first=0, accepts_cursor=True):
        self.source, self.total, self.page = source, total, page
        self.retrieves, self.fetches = [], []
        self.fail_first = fail_first
        if not accepts_cursor:
            self.retrieve = self._retrieve_plain

    async def retrieve(self, plan, context, budget, cursor=None):
        self.retrieves.append(cursor)
        prefix = "S" if self.source == "social" else "N"
        if self.fail_first:
            self.fail_first -= 1
            return BranchResult(
                source=self.source, status=BranchStatus.BUDGET_EXHAUSTED, limitations=("deadline",),
                incomplete_reason="timeout", continuation=exclude_cursor(self.source, (), 0))
        page = decode_cursor(cursor, source=self.source, kind="exclude")
        start = page.offset if page else 0
        end = min(start + self.page, self.total)
        items = tuple(_item(self.source, i, prefix) for i in range(start, end))
        more = end < self.total
        return BranchResult(
            source=self.source, status=BranchStatus.COMPLETE, evidence=items, covered_subqueries=("q1",),
            has_more=more, estimated_total=self.total,
            continuation=exclude_cursor(self.source, [i.native_id for i in items] + list(page.ids if page else ()), end) if more else None)

    async def _retrieve_plain(self, plan, context, budget):
        self.retrieves.append("plain")
        prefix = "S" if self.source == "social" else "N"
        return BranchResult(source=self.source, status=BranchStatus.COMPLETE, covered_subqueries=("q1",),
                            evidence=tuple(_item(self.source, i, prefix) for i in range(3)))

    async def fetch_items(self, ids, context, budget=None, *, allowed_tables=None, subquery_id="refetch"):
        self.fetches.append((tuple(ids), subquery_id))
        prefix = "S" if self.source == "social" else "N"
        by_native = {f"{'tweets' if self.source == 'social' else 'news'}:{self.source}{i}": i for i in range(self.total)}
        return [_item(self.source, by_native[n], prefix, "REFETCHED").model_copy(update={"id": f"{prefix}-{k + 1:03d}", "subquery_id": subquery_id})
                for k, n in enumerate(ids) if n in by_native]


class Planner:
    def __init__(self, sources):
        self.sources, self.calls = sources, []

    async def plan(self, *, context, memory, budget, followup=None):
        budget.reserve_model_call(100)
        self.calls.append({"followup": followup, "mode": context.mode.value, "query": context.submitted_query})
        topic = followup["previous_request"] if followup else context.submitted_query
        parts = {}
        for source in self.sources:
            if context.mode.value in (source, "hybrid"):
                parts[source] = SourcePlan(source=source, subqueries=(RetrievalQuery(
                    id="q1", semantic_query=topic, keyword_query=topic, entities=("handle_a",),
                    author="handle_a" if source == "social" else None),))
        return UnifiedPlan(standalone_query=topic, india_relevance="indirect", route="analysis", **parts)


class Reasoner:
    async def reason(self, *, plan, branch, **_kw):
        return BranchMemo(source=branch.source, claims=(), status="complete")


class Synth:
    def __init__(self):
        self.seen = []

    async def single_source(self, *, context, plan, branch, **_kw):
        self.seen.append({"question": context.question, "ids": [i.id for i in branch.evidence],
                          "dump": json.dumps(branch.model_dump(mode="json")), "texts": [i.text for i in branch.evidence]})
        return {"answer_markdown": "answer", "citations": [], "status": "complete"}

    async def synthesize(self, *, context, branches, **_kw):
        self.seen.append({"question": context.question, "ids": {s: [i.id for i in b.evidence] for s, b in branches.items()},
                          "dump": json.dumps({s: b.model_dump(mode="json") for s, b in branches.items()}), "texts": []})
        return {"answer_markdown": "answer", "citations": [], "status": "complete"}


class Harness:
    def __init__(self, flag=True, sources=("social",), **page_kw):
        self.repo, self.intake = Repo(), Intake()
        self.adapters = {s: Pages(s, **page_kw) for s in sources}
        self.planner, self.synth = Planner(sources), Synth()
        self.service = UnifiedChatService(
            repository=self.repo, intake=self.intake,
            config=UnifiedConfig(enabled=True, hybrid_enabled=True, conversation_state_enabled=flag),
            stages=RuntimeStages(planner=self.planner, adapters=self.adapters,
                                 reasoners={s: Reasoner() for s in sources}, synthesizer=self.synth))

    def turn(self, message, mode="social", **intake):
        self.intake.next(**intake)
        return asyncio.run(self.service.turn(USER, TurnRequest(message=message, mode=mode), ENT))

    @property
    def state(self):
        return load_state(self.repo.completed[-1]["response"][STATE_KEY])

    def cursor_strings(self):
        return [b.cursor for b in self.state.branches if b.cursor]


def _first_page(h, mode="social"):
    return h.turn("latest posts by @handle_a", mode=mode)


# ------------------------------------------------------------------ continue

def test_continue_skips_planner_uses_stored_cursor_and_never_repeats_items():
    h = Harness()
    first = _first_page(h)
    assert "Showing 10 of ~25 posts; ask for more to continue." in first["answer_markdown"]
    assert len(h.planner.calls) == 1
    cursor = h.cursor_strings()[0]
    second = h.turn("get the next 10 posts", followup_action="continue", goal_id="g1")
    third = h.turn("and the rest", followup_action="continue", goal_id="g1")
    assert len(h.planner.calls) == 1  # continue never plans
    assert h.adapters["social"].retrieves == [None, cursor, h.adapters["social"].retrieves[2]]
    seen = [i for s in h.synth.seen for i in s["texts"]]
    assert len(seen) == len(set(seen)) == 25  # no duplicate item across the three pages
    # (a) ids continue across pages, so citations stay unique
    assert h.synth.seen[1]["ids"][0] == "S-011" and h.synth.seen[1]["ids"][-1] == "S-020"
    assert h.synth.seen[2]["ids"][0] == "S-021" and h.synth.seen[2]["ids"][-1] == "S-025"
    assert "Showing 20 of ~25 posts" in second["answer_markdown"]
    assert "ask for more" not in third["answer_markdown"]
    state = h.state
    assert [g.goal_id for g in state.goals] == ["g1"] and len(state.ledger) == 25
    assert state.goals[0].status == "complete" and state.branches[0].cursor is None
    assert state.branches[0].returned == 25


def test_continue_with_nothing_left_answers_deterministically_without_search():
    h = Harness(total=7)
    _first_page(h)
    calls = len(h.adapters["social"].retrieves)
    result = h.turn("more", followup_action="continue", goal_id="g1")
    assert "no further results" in result["answer_markdown"] and result["status"] == "complete"
    assert len(h.adapters["social"].retrieves) == calls and len(h.planner.calls) == 1
    assert STATE_KEY not in h.repo.completed[-1]["response"]  # state untouched: the previous one still loads


def test_partial_goal_resumes_without_duplicates_and_says_so():
    h = Harness(fail_first=3)  # the first attempt and both targeted retries fail
    first = _first_page(h)
    assert "search was incomplete (it ran out of time)" in first["answer_markdown"]
    assert "continue" in first["answer_markdown"]
    state = h.state
    assert state.goals[0].status == "partial" and state.branches[0].incomplete_reason == "timeout"
    assert state.branches[0].cursor  # the adapter's resume cursor was persisted explicitly
    h.turn("continue", followup_action="continue", goal_id="g1")
    h.turn("next 10", followup_action="continue", goal_id="g1")
    seen = [i for s in h.synth.seen for i in s["texts"]]
    assert len(seen) == len(set(seen)) and len(seen) >= 10
    assert len(h.planner.calls) == 1


def test_failed_continuation_keeps_the_stored_cursor():
    h = Harness()
    _first_page(h)
    cursor = h.cursor_strings()[0]
    h.adapters["social"].fail_first = 3
    h.turn("next 10", followup_action="continue", goal_id="g1")
    state = h.state
    assert state.goals[0].status == "partial" and state.branches[0].incomplete_reason == "timeout"
    assert h.adapters["social"].retrieves[-1] == cursor
    assert state.branches[0].cursor  # still resumable


# ------------------------------------------------------------------ refine

def test_refine_hands_the_planner_the_stored_request_and_diff_and_replaces_the_branch():
    h = Harness()
    _first_page(h)
    h.turn("only the last 5", followup_action="refine", goal_id="g1", diff={"limit": 5, "junk": "x"})
    call = h.planner.calls[1]["followup"]
    assert call["previous_request"] == "latest posts by @handle_a" and call["change"] == {"limit": 5}
    assert call["previous_subqueries"]["social"][0]["author"] == "handle_a"
    assert "cursor" not in json.dumps(call).lower()
    state = h.state
    assert [g.goal_id for g in state.goals] == ["g1"] and len(state.branches) == 1
    assert h.adapters["social"].retrieves[1] is None  # a refine searches afresh, no old cursor


def test_clarification_answer_is_a_refine_of_the_pending_goal():
    h = Harness()
    h.turn("posts about it", action="clarify", answer_markdown="Which account?")
    assert h.state.goals[0].status == "pending"
    h.turn("Karachi", followup_action="refine", goal_id="g1")
    assert h.planner.calls[0]["followup"]["change"] == {"clarification_answer": "Karachi"}
    state = h.state
    assert [g.goal_id for g in state.goals] == ["g1"] and state.goals[0].status in ("complete", "partial")


def test_unknown_goal_on_refine_runs_as_new_and_on_continue_clarifies_with_no_search():
    h = Harness()
    _first_page(h)
    h.turn("something else", followup_action="refine", goal_id="g9")
    assert h.planner.calls[1]["followup"] is None and len(h.state.goals) == 2
    searches = len(h.adapters["social"].retrieves)
    result = h.turn("more", followup_action="continue", goal_id="g9")
    assert result["status"] == "clarification_required" and "which earlier request" in result["answer_markdown"]
    assert len(h.adapters["social"].retrieves) == searches and len(h.planner.calls) == 2


# ------------------------------------------------------------------ expand

def test_expand_plans_the_extra_source_only_and_keeps_both_plans():
    h = Harness(sources=("news", "social"))
    h.turn("airshow news", mode="news")
    # the thread moves to hybrid mode, then asks about social media
    result = h.turn("what about social media?", mode="hybrid", followup_action="expand", goal_id="g1", expand_source="social")
    call = h.planner.calls[-1]
    assert call["mode"] == "social" and call["followup"]["add_source"] == "social"
    assert len(h.adapters["news"].retrieves) == 1 and len(h.adapters["social"].retrieves) == 1
    state = h.state
    assert state.goals[0].sources == ("news", "social") and {"news", "social"} <= set(state.goals[0].plan)
    assert state.goals[0].standalone_query == "airshow news"
    assert result["status"] == "complete"


def test_expand_to_a_source_the_mode_does_not_authorize_is_refused_without_work():
    h = Harness(sources=("news", "social"))
    h.turn("airshow news", mode="news")
    result = h.turn("what about social media?", mode="news", followup_action="expand", goal_id="g1", expand_source="social")
    assert result["status"] == "clarification_required" and "isn't available" in result["answer_markdown"]
    assert len(h.planner.calls) == 1 and h.adapters["social"].retrieves == []


# ------------------------------------------------------------------ answer from ledger

def test_ledger_answer_refetches_by_id_with_zero_searches_and_zero_planning():
    h = Harness()
    _first_page(h)
    searches = len(h.adapters["social"].retrieves)
    result = h.turn("in short, with times in IST", followup_action="answer_from_ledger", goal_id="g1")
    assert len(h.adapters["social"].retrieves) == searches and len(h.planner.calls) == 1
    ids, subquery = h.adapters["social"].fetches[0]
    assert ids == tuple(f"tweets:social{i}" for i in range(10)) and subquery == "q1"
    last = h.synth.seen[-1]
    assert all("REFETCHED" in t for t in last["texts"]) and len(last["texts"]) == 10
    assert last["question"].startswith("in short, with times in IST") and "latest posts by @handle_a" in last["question"]
    assert "ask for more" not in result["answer_markdown"]
    state = h.state
    assert state.goals[0].standalone_query == "latest posts by @handle_a" and state.branches[0].returned == 10


def test_ledger_answer_drops_items_no_longer_available():
    h = Harness()
    _first_page(h)
    h.adapters["social"].total = 4  # only 4 of the 10 earlier posts can still be read
    h.turn("which accounts?", followup_action="answer_from_ledger", goal_id="g1")
    assert len(h.synth.seen[-1]["texts"]) == 4


# ------------------------------------------------------------------ flag off, cursor hygiene, gaps

def test_flag_off_is_unchanged_adapters_never_get_a_cursor_and_no_state():
    h = Harness(flag=False, accepts_cursor=False)
    result = _first_page(h)
    assert h.adapters["social"].retrieves == ["plain"] and STATE_KEY not in h.repo.completed[0]["response"]
    assert "Showing" not in result["answer_markdown"]
    assert h.intake.summaries == [None]


def test_cursors_never_reach_model_inputs_responses_or_history():
    h = Harness()
    first = _first_page(h)
    cursor = h.cursor_strings()[0]
    second = h.turn("next 10", followup_action="continue", goal_id="g1")
    h.turn("in short", followup_action="answer_from_ledger", goal_id="g1")
    h.turn("only 3", followup_action="refine", goal_id="g1", diff={"limit": 3})
    cursors = {cursor, *h.cursor_strings()}
    surfaces = [
        json.dumps(h.intake.summaries, default=str), json.dumps(h.planner.calls, default=str),
        json.dumps([s["dump"] for s in h.synth.seen]), json.dumps(first), json.dumps(second),
        json.dumps(model_summary(h.state)),
    ]
    for cur in cursors:
        assert not any(cur in surface for surface in surfaces)
    # the stored copy is the only place a cursor lives
    assert cursor in json.dumps(h.repo.completed[0]["response"][STATE_KEY])
    assert all(STATE_KEY not in r for r in (first, second))


def test_page_over_the_evidence_cap_gets_its_cursor_rebuilt_from_the_kept_items():
    class Big(Pages):
        async def retrieve(self, plan, context, budget, cursor=None):
            self.retrieves.append(cursor)
            items = tuple(_item("social", i, "S") for i in range(12))
            return BranchResult(source="social", status=BranchStatus.COMPLETE, evidence=items, covered_subqueries=("q1",),
                                has_more=True, estimated_total=40,
                                continuation=exclude_cursor("social", [i.native_id for i in items], 12))

    h = Harness()
    h.adapters["social"] = Big("social")
    h.service.stages.adapters["social"] = h.adapters["social"]
    h.service.config = UnifiedConfig(enabled=True, hybrid_enabled=True, conversation_state_enabled=True, max_evidence_per_source=10)
    _first_page(h)
    state = h.state
    assert state.branches[0].returned == 10
    page = decode_cursor(state.branches[0].cursor, source="social", kind="exclude")
    assert page.offset == 10 and set(page.ids) == {f"tweets:social{i}" for i in range(10)}


def test_trim_cursor_keyset_restarts_from_the_previous_position_advanced_past_kept_rows():
    stamp = datetime(2026, 10, 20, tzinfo=timezone.utc)
    earlier = datetime(2026, 10, 19, tzinfo=timezone.utc)
    prev = encode_cursor(PageCursor(kind="keyset", source="social", positions={"q1|tweets": (stamp, "100")}))
    new = encode_cursor(PageCursor(kind="keyset", source="social", positions={"q1|tweets": (earlier, "90")}, total=40))
    kept = [_item("social", 1, "S").model_copy(update={"native_id": "tweets:95", "published_at": stamp})]
    out = decode_cursor(trim_cursor(new, source="social", previous=prev, kept=kept, dropped=[]), source="social")
    assert out.positions["q1|tweets"] == (stamp, "95") and out.total == 40


def test_repair_merge_keeps_pagination_fields():
    h = Harness()
    original = BranchResult(source="social", status=BranchStatus.COMPLETE, evidence=(_item("social", 0, "S"),),
                            has_more=True, estimated_total=30, continuation="CUR", incomplete_reason="cap")
    retry = BranchResult(source="social", status=BranchStatus.COMPLETE, evidence=(_item("social", 1, "S"),))
    plan = SourcePlan(source="social", subqueries=(RetrievalQuery(id="q1", semantic_query="a", keyword_query="a"),))
    ctx = SimpleNamespace(scope=SimpleNamespace(start_utc=None, end_utc=None), mode=ChatMode.SOCIAL)
    merged = h.service._merge_retry_branch(original, retry, "social", plan, ctx, h.service.config)
    assert (merged.has_more, merged.estimated_total, merged.continuation, merged.incomplete_reason) == (True, 30, "CUR", "cap")
    assert len(merged.evidence) == 2


def test_pagination_notes_are_deterministic_and_cursor_free():
    b = BranchResult(source="social", status=BranchStatus.COMPLETE, evidence=(_item("social", 0, "S"),),
                     has_more=True, estimated_total=47, continuation="SECRETCURSOR")
    assert pagination_notes({"social": b}) == ["Showing 1 of ~47 posts; ask for more to continue."]
    assert pagination_notes({"social": b}, {"social": 10}) == ["Showing 11 of ~47 posts; ask for more to continue."]
    unknown = b.model_copy(update={"estimated_total": None})
    assert "so far" in pagination_notes({"social": unknown})[0]
    partial = BranchResult(source="news", status=BranchStatus.PARTIAL, incomplete_reason="budget", continuation="X")
    note = pagination_notes({"news": partial, "social": b}, hybrid=True)
    assert note[0].startswith("News search was incomplete") and "resume" in note[0] and note[1].startswith("Social: Showing")
    assert "SECRETCURSOR" not in json.dumps(note)


def test_no_more_available_note_when_nothing_was_shown():
    # Live 21/10/2026: "Showing 0 articles so far; more are available" on an empty page.
    from types import SimpleNamespace
    from unified_chat.coverage import pagination_notes
    empty = SimpleNamespace(evidence=(), has_more=True, estimated_total=None, incomplete_reason=None, continuation="c")
    assert pagination_notes({"news": empty}) == []
