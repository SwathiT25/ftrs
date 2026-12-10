"""T67 coverage: deterministic temporal intent and application-owned binding.

Entirely offline -- no Postgres, no OpenSearch, no LLM, no live service. Every
window is asserted against an injected :class:`FrozenClock` so "90 days ago"
is a fixed date rather than whatever the host clock says. Verifies:

- default recent, latest, relative, explicit year/range, historical, timeline
  and all-time modes, with exact inclusive bounds
- determinism: same text + same context always yields the same intent
- contradictory/invalid scopes degrade BROAD (unbounded), never narrow
- per-subquery and per-branch attachment, inheritance, and mixed plans
- model-authored ``time_scope``/``date_range`` never influence the result
- attachment is idempotent, and a caller with no TimeContext gets the
  pre-T67 plan untouched (feature-off equivalence)
- no LLM call and no clock read happen anywhere in the path
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from datetime import date, datetime, timezone

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)
if os.path.dirname(__file__) not in sys.path:
    sys.path.insert(0, os.path.dirname(__file__))

import pytest

from rag_pipeline_updated.contracts import QueryPlan
from rag_pipeline_updated.retrieval import EvidencePack
from rag_pipeline_updated.planner import QueryPlanner
from rag_pipeline_updated.planner_v3 import CompactQueryPlanner
from rag_pipeline_updated.temporal_intent import (
    DEFAULT_WINDOW_DAYS,
    MODE_ALL_TIME,
    MODE_AMBIGUOUS,
    MODE_DEFAULT_RECENT,
    MODE_EXPLICIT_RANGE,
    MODE_HISTORICAL,
    MODE_LATEST,
    MODE_MIXED,
    MODE_RELATIVE_WINDOW,
    MODE_TIMELINE,
    TEMPORAL_MODES,
    TemporalIntent,
    TemporalIntentError,
    TemporalPlanIntent,
    attach_temporal_intent,
    parse_temporal_intent,
    resolve_plan_temporal_intent,
)
from rag_pipeline_updated.time_context import (
    FrozenClock,
    SystemClock,
    TimeContext,
    capture_time_context,
)

from test_citation_doc_id import _make_plan, _make_subquery

UTC = timezone.utc
INSTANT = datetime(2026, 3, 4, 9, 15, 30, tzinfo=UTC)
TODAY = date(2026, 3, 4)
#: Inclusive 90-day default window ending at TODAY.
RECENT_START = date(2025, 12, 5)


def _frozen(instant: datetime = INSTANT) -> TimeContext:
    return capture_time_context(FrozenClock(instant))


def _intent(text: str, *, context: TimeContext | None = None) -> TemporalIntent:
    return parse_temporal_intent(text, time_context=context or _frozen())


def _subquery(subquery_id: str, question: str):
    return dataclasses.replace(_make_subquery(subquery_id), question=question)


def _EMPTY_PACK(plan: QueryPlan) -> EvidencePack:
    return EvidencePack(
        query_plan=plan, subquery_results=(), seeds=(), chunks=(), degradations=(),
    )


# ===================================================================== #
# 1. Default and latest
# ===================================================================== #


class TestDefaultAndLatest:
    def test_no_temporal_language_is_the_default_recent_window(self):
        intent = _intent("what is the status of the india china border talks")
        assert intent.mode == MODE_DEFAULT_RECENT
        assert (intent.start_date, intent.end_date) == (RECENT_START, TODAY)
        assert intent.window_days == DEFAULT_WINDOW_DAYS == 90
        assert intent.is_explicit is False
        assert intent.expressions == ()
        assert intent.degradations == ()
        assert intent.as_of == "2026-03-04"

    def test_default_window_is_inclusive_of_both_ends(self):
        intent = _intent("border talks")
        assert (intent.end_date - intent.start_date).days == 89
        assert intent.window_days == 90

    @pytest.mark.parametrize("phrase", [
        "latest developments in the red sea",
        "what is the current position",
        # "todays headlines" used to sit here; T73 makes calendar-day words a
        # one-day strict scope (see test_temporal_scope_enforcement.py).
        "breaking news on the strike",
        "most recent statement",
        "what is happening right now",
        "where do things stand so far",
    ])
    def test_latest_language_is_explicit_not_default(self, phrase):
        intent = _intent(phrase)
        assert intent.mode == MODE_LATEST
        assert (intent.start_date, intent.end_date) == (RECENT_START, TODAY)
        # Same window as the default, but the analyst asked for it -- T69
        # discloses these two differently.
        assert intent.is_explicit is True
        assert intent.expressions

    def test_default_window_size_is_configurable_without_touching_retrieval(self):
        intent = parse_temporal_intent(
            "border talks", time_context=_frozen(), default_window_days=30
        )
        assert intent.window_days == 30
        assert intent.start_date == date(2026, 2, 3)

    @pytest.mark.parametrize("bad", [0, -1, 1.5, True, "90"])
    def test_invalid_default_window_is_rejected(self, bad):
        with pytest.raises(TemporalIntentError):
            parse_temporal_intent("q", time_context=_frozen(), default_window_days=bad)


# ===================================================================== #
# 2. Frozen-date determinism
# ===================================================================== #


class TestDeterminism:
    def test_same_text_and_context_always_gives_the_same_intent(self):
        for text in ("latest news", "in 2021", "last 7 days", "timeline of the war"):
            assert _intent(text) == _intent(text)

    def test_the_window_moves_with_the_context_not_the_host_clock(self):
        earlier = _intent("last 7 days", context=_frozen(datetime(2026, 3, 4, tzinfo=UTC)))
        later = _intent("last 7 days", context=_frozen(datetime(2026, 3, 11, tzinfo=UTC)))
        assert earlier.start_date == date(2026, 2, 26) and earlier.end_date == TODAY
        assert later.start_date == date(2026, 3, 5) and later.end_date == date(2026, 3, 11)

    def test_no_clock_is_read_while_parsing(self, monkeypatch):
        reads: list[int] = []
        real_now = SystemClock.now
        monkeypatch.setattr(
            SystemClock, "now", lambda self: (reads.append(1), real_now(self))[1]
        )
        context = _frozen()
        for text in ("latest", "in 2021", "history of the dispute", "no dates here"):
            parse_temporal_intent(text, time_context=context)
        assert reads == []

    def test_a_time_context_is_required(self):
        with pytest.raises(Exception):
            parse_temporal_intent("latest news", time_context="2026-03-04")

    def test_non_string_text_is_rejected(self):
        with pytest.raises(TemporalIntentError):
            parse_temporal_intent(None, time_context=_frozen())

    def test_intent_is_immutable(self):
        intent = _intent("latest news")
        with pytest.raises(dataclasses.FrozenInstanceError):
            intent.mode = MODE_ALL_TIME

    def test_unknown_mode_is_rejected(self):
        with pytest.raises(TemporalIntentError):
            TemporalIntent(mode="whenever")
        with pytest.raises(TemporalIntentError):
            TemporalIntent(mode=MODE_EXPLICIT_RANGE, start_date=TODAY, end_date=date(2020, 1, 1))


# ===================================================================== #
# 3. Relative windows
# ===================================================================== #


class TestRelativeWindows:
    @pytest.mark.parametrize("phrase,start", [
        ("what happened in the last 7 days", date(2026, 2, 26)),
        ("news from the past three months", date(2025, 12, 5)),
        ("developments over the last two weeks", date(2026, 2, 19)),
        ("the previous 6 months of reporting", date(2025, 9, 6)),
        ("in the last year", date(2025, 3, 5)),
        ("last month's coverage", date(2026, 2, 3)),
        ("last week", date(2026, 2, 26)),
    ])
    def test_relative_phrases_resolve_against_the_context(self, phrase, start):
        intent = _intent(phrase)
        assert intent.mode == MODE_RELATIVE_WINDOW
        assert (intent.start_date, intent.end_date) == (start, TODAY)
        assert intent.is_explicit is True

    def test_yesterday_is_a_single_day(self):
        intent = _intent("yesterday's headlines")
        assert (intent.start_date, intent.end_date) == (date(2026, 3, 3), date(2026, 3, 3))
        assert intent.window_days == 1

    def test_this_year_is_year_to_date(self):
        intent = _intent("what has happened this year")
        assert (intent.start_date, intent.end_date) == (date(2026, 1, 1), TODAY)

    def test_since_a_bare_month_stays_within_the_last_twelve_months(self):
        # "since December" asked in March means the December just gone.
        assert _intent("since december").start_date == date(2025, 12, 1)
        assert _intent("since january").start_date == date(2026, 1, 1)

    def test_two_relative_phrases_widen_rather_than_narrow(self):
        intent = _intent("in the last 7 days and the past 6 months")
        assert intent.start_date == date(2025, 9, 6)

    def test_a_relative_phrase_beats_bare_latest_language(self):
        intent = _intent("latest news from the last 7 days")
        assert intent.mode == MODE_RELATIVE_WINDOW
        assert intent.start_date == date(2026, 2, 26)


# ===================================================================== #
# 4. Explicit years, months, dates and ranges
# ===================================================================== #


class TestExplicitRanges:
    def test_an_explicit_year_is_that_whole_calendar_year(self):
        intent = _intent("what happened in 2021")
        assert intent.mode == MODE_EXPLICIT_RANGE
        assert (intent.start_date, intent.end_date) == (date(2021, 1, 1), date(2021, 12, 31))
        assert intent.window_days == 365
        assert intent.is_explicit is True
        assert "2021" in intent.expressions

    @pytest.mark.parametrize("phrase,start,end", [
        ("events between 2019 and 2021", date(2019, 1, 1), date(2021, 12, 31)),
        ("the 2019-2021 escalation", date(2019, 1, 1), date(2021, 12, 31)),
        ("coverage of march 2022 protests", date(2022, 3, 1), date(2022, 3, 31)),
        ("what happened on 2021-03-04", date(2021, 3, 4), date(2021, 3, 4)),
        ("reporting on 4 march 2021", date(2021, 3, 4), date(2021, 3, 4)),
        ("since 2020 what has changed", date(2020, 1, 1), TODAY),
        ("since june 2025 what has changed", date(2025, 6, 1), TODAY),
        ("developments after 2018", date(2019, 1, 1), TODAY),
        ("february 2024 elections", date(2024, 2, 1), date(2024, 2, 29)),
    ])
    def test_explicit_forms_resolve_to_exact_inclusive_bounds(self, phrase, start, end):
        intent = _intent(phrase)
        assert intent.mode == MODE_EXPLICIT_RANGE
        assert (intent.start_date, intent.end_date) == (start, end)

    def test_before_a_year_is_open_on_the_left_not_a_fabricated_floor(self):
        intent = _intent("policy before 2015")
        assert intent.mode == MODE_EXPLICIT_RANGE
        assert intent.start_date is None
        assert intent.end_date == date(2014, 12, 31)
        assert intent.window_days is None
        assert intent.is_bounded is False

    def test_an_explicit_range_is_never_forced_into_the_recent_window(self):
        intent = _intent("what happened in 2021")
        assert intent.end_date < RECENT_START

    def test_the_current_year_is_clamped_to_the_request_date(self):
        intent = _intent("what happened in 2026")
        assert (intent.start_date, intent.end_date) == (date(2026, 1, 1), TODAY)
        assert "clamped_future_end" in intent.degradations

    def test_separate_dated_references_are_spanned_not_picked(self):
        intent = _intent("compare the 2019 crisis with the 2023 agreement")
        assert intent.start_date == date(2019, 1, 1)
        assert intent.end_date == date(2023, 12, 31)


# ===================================================================== #
# 5. Historical, timeline, all-time
# ===================================================================== #


class TestBroadModes:
    @pytest.mark.parametrize("phrase", [
        "history of the naxalite movement",
        "what are the origins of the dispute",
        "how has this been treated historically",
    ])
    def test_historical_language_is_open_on_the_left(self, phrase):
        intent = _intent(phrase)
        assert intent.mode == MODE_HISTORICAL
        assert intent.start_date is None and intent.end_date == TODAY
        assert intent.is_explicit is True

    @pytest.mark.parametrize("phrase", [
        "give me a timeline of the conflict",
        "chronology of the border standoff",
        "the evolution of the trade dispute",
        "trace the sequence of events",
    ])
    def test_timeline_language_is_its_own_mode(self, phrase):
        intent = _intent(phrase)
        assert intent.mode == MODE_TIMELINE
        assert intent.start_date is None and intent.end_date == TODAY

    def test_a_timeline_with_an_explicit_range_keeps_that_range(self):
        intent = _intent("chronology of the 2021 crisis")
        assert intent.mode == MODE_TIMELINE
        assert (intent.start_date, intent.end_date) == (date(2021, 1, 1), date(2021, 12, 31))

    @pytest.mark.parametrize("phrase", [
        "all time coverage of this treaty",
        "anything at any point about this",
        "search with no date restriction",
    ])
    def test_all_time_is_fully_unbounded(self, phrase):
        intent = _intent(phrase)
        assert intent.mode == MODE_ALL_TIME
        assert intent.start_date is None and intent.end_date is None
        assert intent.window_days is None

    def test_broad_modes_are_never_the_default_window(self):
        for phrase in ("history of x", "timeline of x", "all time x"):
            assert _intent(phrase).start_date != RECENT_START


# ===================================================================== #
# 6. Contradictory and invalid scopes -> broad, never narrow
# ===================================================================== #


class TestUnsafeScopesDegradeBroad:
    @pytest.mark.parametrize("phrase,reason", [
        ("what happened in the last 7 days in 2019", "relative_and_explicit_ranges_disjoint"),
        ("what will happen in 2031", "future_range_rejected"),
        ("what happened on 2021-02-30", "invalid_calendar_date:2021-02-30"),
        ("all time coverage and the last 7 days", "all_time_with_bounded_window"),
        ("events between 2021 and 2019", "reversed_range:between 2021 and 2019"),
    ])
    def test_contradictions_degrade_to_unbounded_with_a_reason(self, phrase, reason):
        intent = _intent(phrase)
        assert intent.mode == MODE_AMBIGUOUS
        # Broad: nothing can be excluded on the strength of a bad parse.
        assert intent.start_date is None and intent.end_date is None
        assert intent.window_days is None
        assert intent.degradations == (reason,)
        assert intent.is_degraded is True

    def test_an_ambiguous_intent_is_never_narrower_than_the_default(self):
        ambiguous = _intent("last 7 days in 2019")
        default = _intent("border talks")
        assert ambiguous.start_date is None and default.start_date is not None

    def test_a_valid_intersection_is_kept_rather_than_degraded(self):
        intent = _intent("the last 30 days of 2026")
        assert intent.mode == MODE_EXPLICIT_RANGE
        assert (intent.start_date, intent.end_date) == (date(2026, 2, 3), TODAY)
        assert "relative_intersected_with_explicit_range" in intent.degradations


# ===================================================================== #
# 7. Serialization
# ===================================================================== #


class TestSerialization:
    def test_to_dict_is_json_safe_with_stable_types(self):
        for text in ("border talks", "in 2021", "policy before 2015", "all time", "last 7 days in 2019"):
            payload = _intent(text).to_dict()
            assert set(payload) == {
                "mode", "start_date", "end_date", "window_days", "is_explicit",
                "expressions", "degradations", "as_of", "source",
                # T73: precision + exact instants + scope kind.
                "precision", "start_at", "end_at", "scope",
            }
            assert payload["mode"] in TEMPORAL_MODES
            assert payload["source"] == "application"
            assert isinstance(payload["is_explicit"], bool)
            assert isinstance(payload["expressions"], list)
            assert isinstance(payload["degradations"], list)
            assert payload["start_date"] is None or isinstance(payload["start_date"], str)
            assert payload["window_days"] is None or isinstance(payload["window_days"], int)
            assert payload["precision"] in {"date", "timestamp"}
            assert payload["scope"] in {"strict", "policy", "open"}
            assert payload["start_at"] is None or isinstance(payload["start_at"], str)
            assert json.loads(json.dumps(payload)) == payload

    def test_exact_serialized_values_for_an_explicit_range(self):
        assert _intent("what happened in 2021").to_dict() == {
            "mode": "explicit_range",
            "start_date": "2021-01-01",
            "end_date": "2021-12-31",
            "window_days": 365,
            "is_explicit": True,
            "expressions": ["2021"],
            "degradations": [],
            "as_of": "2026-03-04",
            "source": "application",
            "precision": "date",
            "start_at": None,
            "end_at": None,
            "scope": "strict",
        }


# ===================================================================== #
# 8. Plan attachment: per subquery, per branch, mixed
# ===================================================================== #


class TestPlanAttachment:
    def test_every_subquery_and_branch_gets_an_intent(self):
        plan = _make_plan(_subquery("sq1", "What happened in 2021?"), _subquery("sq2", "And after that?"))
        resolved = resolve_plan_temporal_intent(plan, query="the 2021 crisis", time_context=_frozen())

        assert isinstance(resolved, TemporalPlanIntent)
        assert set(resolved.subquery_intents) == {"sq1", "sq2"}
        assert resolved.for_subquery("sq1").start_date == date(2021, 1, 1)
        assert resolved.for_branch("test").start_date == date(2021, 1, 1)

    def test_a_subquery_without_temporal_language_inherits_the_query_intent(self):
        plan = _make_plan(_subquery("sq1", "What are the drivers?"))
        resolved = resolve_plan_temporal_intent(plan, query="what happened in 2021", time_context=_frozen())
        # Not silently defaulted to the recent window.
        assert resolved.for_subquery("sq1") == resolved.query_intent
        assert resolved.for_subquery("sq1").mode == MODE_EXPLICIT_RANGE
        assert resolved.is_mixed is False

    def test_an_unknown_subquery_id_falls_back_to_the_query_intent(self):
        plan = _make_plan(_subquery("sq1", "What are the drivers?"))
        resolved = resolve_plan_temporal_intent(plan, query="latest news", time_context=_frozen())
        assert resolved.for_subquery("nope") == resolved.query_intent
        assert resolved.for_branch("nope") == resolved.query_intent

    def test_mixed_subqueries_are_detected_and_unioned_not_narrowed(self):
        plan = _make_plan(
            _subquery("sq1", "What happened in 2019?"),
            _subquery("sq2", "What is the latest position?"),
        )
        resolved = resolve_plan_temporal_intent(
            plan,
            query="compare what happened in 2019 with the latest position",
            time_context=_frozen(),
        )

        assert resolved.is_mixed is True
        assert resolved.for_subquery("sq1").mode == MODE_EXPLICIT_RANGE
        assert resolved.for_subquery("sq2").mode == MODE_LATEST
        effective = resolved.effective_intent
        assert effective.mode == MODE_MIXED
        # The union spans both, so neither branch loses evidence.
        assert effective.start_date == date(2019, 1, 1)
        assert effective.end_date == TODAY
        # A mixed branch is unioned the same way.
        assert resolved.for_branch("test").mode == MODE_MIXED

    def test_a_uniform_plan_reports_the_query_intent_as_effective(self):
        plan = _make_plan(_subquery("sq1", "What happened in 2021?"))
        resolved = resolve_plan_temporal_intent(plan, query="what happened in 2021", time_context=_frozen())
        assert resolved.is_mixed is False
        assert resolved.effective_intent == resolved.query_intent

    def test_plan_intent_serializes(self):
        plan = _make_plan(_subquery("sq1", "What happened in 2019?"), _subquery("sq2", "Latest?"))
        payload = resolve_plan_temporal_intent(
            plan,
            query="compare what happened in 2019 with the latest position",
            time_context=_frozen(),
        ).to_dict()
        assert payload["is_mixed"] is True
        assert set(payload["subquery_intents"]) == {"sq1", "sq2"}
        assert json.loads(json.dumps(payload)) == payload


# ===================================================================== #
# 9. Model output is never authoritative
# ===================================================================== #


class TestModelOverride:
    def test_model_time_scope_and_date_range_do_not_move_the_window(self):
        # _make_plan/_make_subquery already carry model-authored dates:
        # time_scope={"as_of": "2026-01-01"} and date_range="2024-01-01".
        plan = _make_plan(_subquery("sq1", "What are the drivers?"))
        assert plan.time_scope == {"as_of": "2026-01-01"}
        assert plan.analysis_branches[0].subqueries[0].date_range == "2024-01-01"

        resolved = resolve_plan_temporal_intent(plan, query="what is the position", time_context=_frozen())
        intent = resolved.for_subquery("sq1")
        # Neither model date appears anywhere in the resolved scope.
        assert intent.mode == MODE_DEFAULT_RECENT
        assert (intent.start_date, intent.end_date) == (RECENT_START, TODAY)
        assert intent.start_date != date(2024, 1, 1)
        assert intent.as_of == "2026-03-04" != plan.time_scope["as_of"]

    def test_a_hostile_date_range_cannot_widen_or_narrow_the_scope(self):
        hostile = dataclasses.replace(
            _subquery("sq1", "What are the drivers?"),
            date_range="1900-01-01 to 2099-12-31",
            metadata_filters={"published_at": "2099-01-01"},
        )
        resolved = resolve_plan_temporal_intent(
            _make_plan(hostile), query="latest position", time_context=_frozen()
        )
        assert resolved.for_subquery("sq1").end_date == TODAY

    def test_model_injected_temporal_expression_is_ignored(self):
        plan = _make_plan(_subquery("sq1", "What happened in 1999?"))
        resolved = resolve_plan_temporal_intent(
            plan, query="what is the current position", time_context=_frozen()
        )

        intent = resolved.for_subquery("sq1")
        assert intent.mode == MODE_LATEST
        assert (intent.start_date, intent.end_date) == (RECENT_START, TODAY)
        assert "1999" not in intent.expressions

    def test_mixed_assignment_uses_each_user_expression_once(self):
        plan = _make_plan(
            _subquery("sq1", "What happened in 2019 and 2099?"),
            _subquery("sq2", "What is the latest position?"),
        )
        resolved = resolve_plan_temporal_intent(
            plan,
            query="compare the 2019 position with the latest position",
            time_context=_frozen(),
        )

        assert resolved.for_subquery("sq1").start_date == date(2019, 1, 1)
        assert resolved.for_subquery("sq1").end_date == date(2019, 12, 31)
        assert resolved.for_subquery("sq2").mode == MODE_LATEST

    def test_intent_source_is_always_the_application(self):
        for text in ("latest", "in 2021", "all time", "bad 2021-02-30"):
            assert _intent(text).source == "application"


# ===================================================================== #
# 10. attach_temporal_intent: idempotent, non-fatal, feature-off safe
# ===================================================================== #


class TestAttach:
    def test_attach_populates_the_plan_field(self):
        plan = attach_temporal_intent(
            _make_plan(_subquery("sq1", "What happened in 2021?")),
            query="the 2021 crisis", time_context=_frozen(),
        )
        assert isinstance(plan.temporal_intent, TemporalPlanIntent)
        assert plan.temporal_intent.query_intent.start_date == date(2021, 1, 1)

    def test_attach_is_idempotent(self):
        once = attach_temporal_intent(_make_plan(_subquery("sq1", "In 2021?")), query="q", time_context=_frozen())
        twice = attach_temporal_intent(once, query="completely different 1999 query", time_context=_frozen())
        assert twice is once
        assert twice.temporal_intent is once.temporal_intent

    def test_no_time_context_leaves_the_plan_exactly_as_it_was(self):
        original = _make_plan(_subquery("sq1", "In 2021?"))
        assert attach_temporal_intent(original, query="q", time_context=None) is original
        assert original.temporal_intent is None

    def test_a_parse_failure_degrades_instead_of_failing_the_turn(self):
        broken = dataclasses.replace(_subquery("sq1", "q"), question=None)
        plan = attach_temporal_intent(_make_plan(broken), query="q", time_context=_frozen())
        assert plan.temporal_intent is None
        assert any(d.startswith("temporal_intent:unavailable:") for d in plan.planner_degradations)

    def test_the_query_argument_wins_over_the_plans_model_written_text(self):
        plan = _make_plan(_subquery("sq1", "What are the drivers?"))
        resolved = attach_temporal_intent(plan, query="what happened in 2021", time_context=_frozen())
        assert resolved.temporal_intent.query_intent.start_date == date(2021, 1, 1)

    def test_falls_back_to_the_bound_original_query_when_none_is_passed(self):
        plan = dataclasses.replace(
            _make_plan(_subquery("sq1", "What are the drivers?")),
            original_query="what happened in 2019",
        )
        resolved = attach_temporal_intent(plan, time_context=_frozen())
        assert resolved.temporal_intent.query_intent.start_date == date(2019, 1, 1)


# ===================================================================== #
# 11. Planner integration -- both planners, no extra LLM call
# ===================================================================== #


_V2_PLAN = json.dumps({
    "original_query": "placeholder", "normalized_query": "n", "as_of": "1999-01-01",
    "query_type": ["analysis"], "interpreted_objective": {"goal": "g"}, "ambiguities": [],
    "time_scope": {"as_of": "1999-01-01"}, "principal_actors": ["a"], "secondary_actors": [],
    "lens_allocation": [{"lens": "India", "relevance_level": 3, "approximate_weight": "20-40%", "reason": "r"}],
    "india_relevance": {"level": 3, "reason": "r", "treatment": "t"},
    "central_scenario": {
        "core_event_or_relationship": "c", "direct_effects": ["d"], "reciprocal_effects": ["r"],
        "key_mechanisms": ["m"], "uncertainties": ["u"],
    },
    "analysis_branches": [{
        "branch": "b1", "importance": "HIGH", "subqueries": [{
            "id": "sq1", "question": "What happened in 2021?", "semantic_query": "s",
            "keyword_query": "k", "entities_and_aliases": [], "date_range": "1999-01-01",
            "metadata_filters": {}, "priority": "HIGH", "dependencies": [], "purpose": "p",
            "expected_evidence": ["e"], "relevance_to_original_query": "r",
        }],
    }],
    "scenario_matrix": [], "critical_facts_to_establish": ["f"],
    "competing_interpretations_to_test": ["c"], "future_indicators": ["i"],
    "suggested_retrieval_order": ["sq1"],
})


class TestPlannerIntegration:
    def test_v2_attaches_intent_without_an_extra_model_call(self):
        calls: list[tuple[str, str]] = []

        def planner_callable(query, as_of):
            calls.append((query, as_of))
            return _V2_PLAN

        plan = QueryPlanner(planner_callable=planner_callable).plan(
            "what happened in 2021", time_context=_frozen()
        )
        assert len(calls) == 1  # no second/temporal LLM call
        assert plan.temporal_intent is not None
        assert plan.temporal_intent.query_intent.mode == MODE_EXPLICIT_RANGE
        assert plan.temporal_intent.query_intent.start_date == date(2021, 1, 1)
        # The model's own as_of/time_scope were overwritten/ignored.
        assert plan.as_of == "2026-03-04"
        assert plan.temporal_intent.query_intent.as_of == "2026-03-04"

    def test_v2_without_a_context_is_unchanged_from_pre_t67(self):
        plan = QueryPlanner(planner_callable=lambda q, a: _V2_PLAN).plan("what happened in 2021")
        assert plan.temporal_intent is None

    def test_v3_fallback_plan_still_carries_intent(self):
        planner = CompactQueryPlanner(planner_callable=lambda q, a: "not json at all")
        plan = planner.plan("what happened in 2021", time_context=_frozen())
        assert plan.temporal_intent is not None
        assert plan.temporal_intent.query_intent.start_date == date(2021, 1, 1)
        assert any("fallback_deterministic_plan" in d for d in plan.planner_degradations)

    def test_a_planner_double_is_passed_through_untouched(self):
        """Feature-off equivalence: the ingress does not rebuild the plan.

        Attachment happens inside the real planners only. A duck-typed double
        that returns a bare plan must reach retrieval as the *same object*,
        which is what pre-T67 tests assert.
        """
        from rag_pipeline_updated.app_support import run_rag_timed

        plan = _make_plan(_subquery("sq1", "What happened in 2021?"))
        seen: list[QueryPlan] = []

        class _Pipeline:
            query_resolver = None
            india_router = type("R", (), {"assess": lambda self, q, **kw: None})()
            planner = type("P", (), {"plan": lambda self, q, **kw: plan})()
            retrieval = type("Rt", (), {
                "retrieve": lambda self, p: (seen.append(p), _EMPTY_PACK(p))[1],
            })()
            reasoner = type("Rs", (), {"answer": lambda self, e: "a"})()
            memory_embedder = None
            memory_selector_embedding_enabled = False
            planner_v3_enabled = False

        result = run_rag_timed(_Pipeline(), "q", time_context=_frozen())
        assert result.ok is True
        assert seen[0] is plan
        assert plan.temporal_intent is None

    def test_the_planner_reads_no_clock_when_attaching(self, monkeypatch):
        reads: list[int] = []
        real_now = SystemClock.now
        monkeypatch.setattr(
            SystemClock, "now", lambda self: (reads.append(1), real_now(self))[1]
        )
        QueryPlanner(planner_callable=lambda q, a: _V2_PLAN).plan("in 2021", time_context=_frozen())
        assert reads == []
