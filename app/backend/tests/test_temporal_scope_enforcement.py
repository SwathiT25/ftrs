"""T73 -- complete temporal-scope enforcement for News Media retrieval.

Three layers, each pinned independently so a regression is localised:

1. **Parsing** (``temporal_intent``): minute/hour rolling durations resolve to
   exact UTC instants counted back from the immutable request ``now``; word
   numbers and unambiguous abbreviations are accepted; ``today``/``yesterday``
   are one-day strict scopes; an explicit window overrides a co-occurring bare
   ``latest``; every pre-existing mode keeps its shape; model-injected dates
   remain non-authoritative.
2. **Request/query construction** (``retrieval`` + ``retrieval_clients``): a
   strict scope becomes ONE bounded lane (no unbounded broad lane), timestamp
   bounds are applied with exact ``gte``/``lte`` (never widened to a day),
   policy language keeps the broad + recent two-lane shape.
3. **Enforcement and disclosure** (``HybridRetrievalPipeline.retrieve``,
   ``recency``, ``session_evidence``): a hit whose verified publication instant
   is missing or outside a strict scope is dropped before fusion/selection --
   on the batch path, on the sequential fallback path, and when the metadata
   prefilter fell back -- and the outcome/limitations say how many were
   dropped instead of presenting old evidence as current.

Offline only: no OpenSearch, no embedding service, no LLM, no clock read.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)
if os.path.dirname(__file__) not in sys.path:
    sys.path.insert(0, os.path.dirname(__file__))

# Installs the fastapi/pydantic stubs retrieval needs, same as the sibling
# temporal suite.
from test_citation_doc_id import _make_plan, _make_subquery  # noqa: E402

from rag_pipeline_updated.recency import (  # noqa: E402
    RecencyOutcome,
    compute_recency_outcome,
    merge_recency_outcomes,
    required_recency_limitations,
)
from rag_pipeline_updated.retrieval import (  # noqa: E402
    HybridRetrievalPipeline,
    RetrievalConfig,
    RetrievalMetrics,
    SearchHit,
    SubquerySearchRequest,
    SubquerySearchResult,
    _enforce_strict_scopes,
    _recency_degradation_reason,
)
from rag_pipeline_updated.retrieval_clients import (  # noqa: E402
    OpenSearchHTTPBackend,
    OpenSearchRetrievalConfig,
    _inclusive_publication_range,
)
from rag_pipeline_updated.session_evidence import _recency_outcome_for_reused  # noqa: E402
from rag_pipeline_updated.temporal_intent import (  # noqa: E402
    MODE_ALL_TIME,
    MODE_AMBIGUOUS,
    MODE_DEFAULT_RECENT,
    MODE_EXPLICIT_RANGE,
    MODE_HISTORICAL,
    MODE_LATEST,
    MODE_MIXED,
    MODE_RELATIVE_WINDOW,
    MODE_TIMELINE,
    TemporalIntent,
    TemporalIntentError,
    TemporalPlanIntent,
    attach_temporal_intent,
    parse_temporal_intent,
    resolve_plan_temporal_intent,
)
from rag_pipeline_updated.time_context import FrozenClock, TimeContext, capture_time_context  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 9, 16, 10, 30, 0, tzinfo=UTC)
TODAY = date(2026, 9, 16)
YESTERDAY = date(2026, 9, 15)
RECENT_START = TODAY - timedelta(days=89)


def _ctx(instant: datetime = NOW) -> TimeContext:
    return capture_time_context(FrozenClock(instant))


def _intent(text: str, *, context: TimeContext | None = None) -> TemporalIntent:
    return parse_temporal_intent(text, time_context=context or _ctx())


def _subquery(subquery_id: str, question: str):
    return dataclasses.replace(_make_subquery(subquery_id), question=question)


def _hit(doc_id: str, *, published_at: datetime | str | None = None, confidence: str | None = "verified", score: float = 1.0) -> SearchHit:
    chunk_id = f"scraped_articles-{doc_id}-0000"
    source = {
        "chunk_id": chunk_id, "article_id": int(doc_id),
        "sourceurl": f"https://example.test/{doc_id}", "source_domain": f"d{doc_id}.example.test",
        "chunk_number": 0, "chunk_count": 1, "content_hash": f"hash-{doc_id}",
        "heading": "Heading", "chunk_text": f"Article text {doc_id}",
    }
    if published_at is not None:
        source["published_at"] = published_at.isoformat() if isinstance(published_at, datetime) else published_at
        source["published_at_source"] = "rss"
        if confidence is not None:
            source["published_at_confidence"] = confidence
    return SearchHit.from_opensearch({"_id": chunk_id, "_score": score, "_source": source})


def _plan_with_intent(query: str, *subqueries):
    """A real plan whose original_query is ``query``, with intent attached."""
    plan = _make_plan(*(subqueries or (_subquery("sq1", query),)))
    plan = dataclasses.replace(plan, original_query=query, as_of=TODAY.isoformat())
    return attach_temporal_intent(plan, query=query, time_context=_ctx())


# ===================================================================== #
# 1. Parsing: minute/hour durations are exact UTC instants
# ===================================================================== #


class TestRollingDurationParsing:
    @pytest.mark.parametrize("phrase, hours", [
        ("past 24 hours", 24),
        ("last 48 hours", 48),
        ("in the last 24 hours", 24),
        ("within the past 48 hours", 48),
        ("previous 12 hours", 12),
        ("past 24-hour period", 24),
        ("past 24h", 24),
        ("last 48hrs", 48),
        ("past 2 hr", 2),
        ("last 6 hrs", 6),
        ("last hour", 1),
        ("past hour", 1),
        ("last twenty-four hours", 24),
        ("previous forty eight hours", 48),
        ("past three hours", 3),
        ("last seventy-two hrs", 72),
    ])
    def test_hour_durations_resolve_to_exact_utc_instants(self, phrase, hours):
        intent = _intent(f"what happened in the {phrase}")
        assert intent.mode == MODE_RELATIVE_WINDOW
        assert intent.precision == "timestamp"
        assert intent.scope == "strict"
        assert intent.end_at == NOW
        assert intent.start_at == NOW - timedelta(hours=hours)
        assert intent.window_seconds == hours * 3600
        # Calendar fields describe the instants for date-only callers.
        assert (intent.start_date, intent.end_date) == (intent.start_at.date(), TODAY)

    @pytest.mark.parametrize("phrase, minutes", [
        ("past 30 minutes", 30),
        ("last 15 mins", 15),
        ("last 90 min", 90),
        ("past ten minutes", 10),
        ("last 5min", 5),
    ])
    def test_minute_durations_resolve_to_exact_utc_instants(self, phrase, minutes):
        intent = _intent(f"anything in the {phrase}?")
        assert intent.mode == MODE_RELATIVE_WINDOW
        assert intent.precision == "timestamp"
        assert intent.start_at == NOW - timedelta(minutes=minutes)
        assert intent.end_at == NOW

    def test_timestamp_bounds_are_not_widened_to_a_whole_day(self):
        intent = _intent("past 24 hours")
        # One second before the window opens is the same calendar day as the
        # start_date, yet it is outside the scope.
        assert intent.contains(NOW - timedelta(hours=24)) is True
        assert intent.contains(NOW - timedelta(hours=24, seconds=1)) is False
        assert intent.contains(NOW - timedelta(hours=23)) is True
        assert intent.contains(NOW) is True
        assert intent.contains(NOW + timedelta(seconds=1)) is False
        # A date-precision scope of the same two calendar days would accept it.
        wide = TemporalIntent(mode=MODE_RELATIVE_WINDOW, start_date=YESTERDAY, end_date=TODAY, as_of=TODAY.isoformat())
        assert wide.contains(NOW - timedelta(hours=24, seconds=1)) is True

    def test_durations_count_back_from_the_request_instant_not_midnight(self):
        late = datetime(2026, 9, 16, 23, 59, 0, tzinfo=UTC)
        early = datetime(2026, 9, 16, 0, 1, 0, tzinfo=UTC)
        assert _intent("past 24 hours", context=_ctx(late)).start_at == late - timedelta(hours=24)
        assert _intent("past 24 hours", context=_ctx(early)).start_at == early - timedelta(hours=24)
        assert _intent("past 24 hours", context=_ctx(early)).start_date == YESTERDAY

    def test_same_text_same_context_is_deterministic(self):
        assert _intent("last 48 hours") == _intent("last 48 hours")

    def test_ambiguous_single_letter_units_are_not_accepted(self):
        # "m" could be minutes or months; "past 5 m" must not become a window.
        assert _intent("past 5 m of talks").mode == MODE_DEFAULT_RECENT
        # "last minute" is an idiom, never a 60-second scope.
        assert _intent("agreed at the last minute").mode == MODE_DEFAULT_RECENT

    def test_day_unit_abbreviations_stay_date_precision(self):
        for phrase, days in (("past 7d", 7), ("last 2wks", 14), ("last 6 mo", 180), ("past 2 yrs", 730)):
            intent = _intent(phrase)
            assert intent.mode == MODE_RELATIVE_WINDOW
            assert intent.precision == "date"
            assert intent.start_at is None and intent.end_at is None
            assert (intent.end_date - intent.start_date).days + 1 == days

    def test_longest_window_wins_across_hour_and_day_units(self):
        # "last 2 days" (48h of calendar days) beats "past 24 hours".
        intent = _intent("past 24 hours or the last 2 days")
        assert intent.precision == "date"
        assert (intent.start_date, intent.end_date) == (YESTERDAY, TODAY)
        # And a longer hour phrase beats a shorter day phrase.
        intent = _intent("last 1 day or the past 48 hours")
        assert intent.precision == "timestamp"
        assert intent.start_at == NOW - timedelta(hours=48)


# ===================================================================== #
# 2. Parsing: calendar-day expressions
# ===================================================================== #


class TestCalendarDayParsing:
    @pytest.mark.parametrize("phrase", [
        "today", "today's news", "todays headlines", "what happened today",
        "tonight", "this morning", "this afternoon", "this evening", "so far today",
    ])
    def test_today_is_a_one_day_strict_scope_not_the_latest_policy_window(self, phrase):
        intent = _intent(phrase)
        assert intent.mode == MODE_RELATIVE_WINDOW
        assert (intent.start_date, intent.end_date) == (TODAY, TODAY)
        assert intent.precision == "date"
        assert intent.scope == "strict"
        assert intent.window_days == 1

    def test_yesterday_and_since_yesterday(self):
        assert (_intent("yesterday's developments").start_date, _intent("yesterday").end_date) == (YESTERDAY, YESTERDAY)
        since = _intent("what has changed since yesterday")
        assert (since.start_date, since.end_date) == (YESTERDAY, TODAY)
        assert since.scope == "strict"

    def test_date_scope_is_inclusive_of_the_whole_calendar_day(self):
        intent = _intent("today")
        assert intent.contains(datetime(2026, 9, 16, 0, 0, 0, tzinfo=UTC))
        assert intent.contains(datetime(2026, 9, 16, 23, 59, 59, tzinfo=UTC))
        assert not intent.contains(datetime(2026, 9, 15, 23, 59, 59, tzinfo=UTC))
        assert not intent.contains(datetime(2026, 9, 17, 0, 0, 0, tzinfo=UTC))
        # A naive or missing instant is never inside any scope.
        assert not intent.contains(None)
        assert not intent.contains(datetime(2026, 9, 16, 12, 0, 0))

    def test_this_week_remains_a_calendar_relative_window(self):
        intent = _intent("this week")
        assert intent.mode == MODE_RELATIVE_WINDOW
        assert intent.start_date == TODAY - timedelta(days=TODAY.weekday())
        assert intent.end_date == TODAY


# ===================================================================== #
# 3. Parsing: precedence and every existing mode preserved
# ===================================================================== #


class TestPrecedenceAndExistingModes:
    @pytest.mark.parametrize("phrase", [
        "latest news in the past 24 hours",
        "what is the current situation over the last 48 hours",
        "most recent developments today",
        "breaking news from yesterday",
    ])
    def test_explicit_window_overrides_a_co_occurring_bare_latest_keyword(self, phrase):
        intent = _intent(phrase)
        assert intent.mode == MODE_RELATIVE_WINDOW
        assert intent.scope == "strict"
        assert intent.window_days is not None and intent.window_days <= 3
        # The bare keyword is still recorded as an expression -- it just does
        # not decide the window.
        assert any(word in " ".join(intent.expressions) for word in ("latest", "current", "recent", "breaking"))

    def test_bare_latest_keeps_the_policy_window(self):
        intent = _intent("latest developments")
        assert intent.mode == MODE_LATEST
        assert intent.scope == "policy"
        assert (intent.start_date, intent.end_date) == (RECENT_START, TODAY)

    def test_default_recent_is_policy_with_no_expressions(self):
        intent = _intent("border talks")
        assert intent.mode == MODE_DEFAULT_RECENT
        assert intent.scope == "policy"
        assert intent.expressions == ()

    def test_explicit_dates_and_ranges_are_strict_date_scopes(self):
        for phrase, start, end in (
            ("in 2021", date(2021, 1, 1), date(2021, 12, 31)),
            ("march 2022", date(2022, 3, 1), date(2022, 3, 31)),
            ("2021-03-04", date(2021, 3, 4), date(2021, 3, 4)),
            ("between 2019 and 2021", date(2019, 1, 1), date(2021, 12, 31)),
            ("since 2020", date(2020, 1, 1), TODAY),
        ):
            intent = _intent(phrase)
            assert intent.mode == MODE_EXPLICIT_RANGE, phrase
            assert (intent.start_date, intent.end_date) == (start, end), phrase
            assert intent.precision == "date"
            assert intent.scope == "strict"

    def test_open_ended_scopes_are_never_forced_into_the_recent_window(self):
        before = _intent("policy before 2015")
        assert before.mode == MODE_EXPLICIT_RANGE and before.start_date is None and before.scope == "open"
        historical = _intent("history of the dispute")
        assert historical.mode == MODE_HISTORICAL and historical.start_date is None and historical.scope == "open"
        timeline = _intent("timeline of the dispute")
        assert timeline.mode == MODE_TIMELINE and timeline.start_date is None and timeline.scope == "open"
        all_time = _intent("all time")
        assert all_time.mode == MODE_ALL_TIME and not all_time.is_bounded and all_time.scope == "open"

    def test_bounded_timeline_keeps_its_bounds_and_precision(self):
        intent = _intent("timeline of the past 24 hours")
        assert intent.mode == MODE_TIMELINE
        assert intent.precision == "timestamp"
        assert intent.start_at == NOW - timedelta(hours=24)
        assert intent.scope == "strict"

    def test_contradictions_and_invalid_dates_degrade_broad_never_narrow(self):
        for phrase, reason in (
            ("past 24 hours in 2021", "relative_and_explicit_ranges_disjoint"),
            ("last 48 hours of all time", "all_time_with_bounded_window"),
            ("what happened on 2021-02-30", "invalid_calendar_date:2021-02-30"),
        ):
            intent = _intent(phrase)
            assert intent.mode == MODE_AMBIGUOUS, phrase
            assert not intent.is_bounded
            assert intent.scope == "open"
            assert intent.precision == "date"
            assert intent.degradations == (reason,)

    def test_relative_hours_intersected_with_a_containing_explicit_range_keeps_instants(self):
        # "past 24 hours" inside a "2026" year window is the same window.
        intent = _intent("past 24 hours in 2026")
        assert intent.mode == MODE_EXPLICIT_RANGE
        assert intent.precision == "timestamp"
        assert intent.start_at == NOW - timedelta(hours=24)
        assert "relative_intersected_with_explicit_range" in intent.degradations

    def test_mixed_plan_unions_and_reports_each_subquery_precisely(self):
        plan = _make_plan(
            _subquery("sq1", "What happened in 2021?"),
            _subquery("sq2", "And in the past 24 hours?"),
        )
        plan = dataclasses.replace(plan, original_query="Compare 2021 with the past 24 hours")
        resolved = resolve_plan_temporal_intent(plan, time_context=_ctx())
        assert resolved.is_mixed
        assert resolved.for_subquery("sq1").mode == MODE_EXPLICIT_RANGE
        sq2 = resolved.for_subquery("sq2")
        assert sq2.mode == MODE_RELATIVE_WINDOW and sq2.precision == "timestamp"
        effective = resolved.effective_intent
        assert effective.mode == MODE_MIXED
        # Mixing a timestamp scope with a calendar one widens to whole days.
        assert effective.precision == "date"
        assert (effective.start_date, effective.end_date) == (date(2021, 1, 1), TODAY)

    def test_model_injected_hours_in_a_subquery_are_not_authoritative(self):
        # The analyst asked about 2021; the planner rewrote a subquery to say
        # "past 24 hours". That injected window must not narrow anything.
        plan = _make_plan(_subquery("sq1", "What happened in the past 24 hours?"))
        plan = dataclasses.replace(plan, original_query="What happened in 2021?")
        resolved = resolve_plan_temporal_intent(plan, time_context=_ctx())
        assert resolved.for_subquery("sq1").mode == MODE_EXPLICIT_RANGE
        assert resolved.for_subquery("sq1").precision == "date"
        assert not resolved.is_mixed
        # QueryPlan.time_scope / Subquery.date_range are never consulted.
        assert plan.time_scope == {"as_of": "2026-01-01"}


# ===================================================================== #
# 4. Contract: TemporalIntent validation and serialization
# ===================================================================== #


class TestIntentContract:
    def test_timestamp_precision_requires_matching_aware_instants(self):
        with pytest.raises(TemporalIntentError):
            TemporalIntent(mode=MODE_RELATIVE_WINDOW, start_date=TODAY, end_date=TODAY, precision="timestamp")
        with pytest.raises(TemporalIntentError):
            TemporalIntent(
                mode=MODE_RELATIVE_WINDOW, start_date=TODAY, end_date=TODAY, precision="timestamp",
                start_at=datetime(2026, 9, 16, 1), end_at=datetime(2026, 9, 16, 2),  # naive
            )
        with pytest.raises(TemporalIntentError):
            TemporalIntent(
                mode=MODE_RELATIVE_WINDOW, start_date=YESTERDAY, end_date=TODAY, precision="timestamp",
                start_at=NOW - timedelta(hours=1), end_at=NOW,  # start_date disagrees
            )
        with pytest.raises(TemporalIntentError):
            TemporalIntent(mode=MODE_RELATIVE_WINDOW, start_date=TODAY, end_date=TODAY, start_at=NOW, end_at=NOW)
        with pytest.raises(TemporalIntentError):
            TemporalIntent(mode=MODE_RELATIVE_WINDOW, precision="hourly")

    def test_non_utc_instants_are_normalised_to_utc(self):
        ist = timezone(timedelta(hours=5, minutes=30))
        intent = TemporalIntent(
            mode=MODE_RELATIVE_WINDOW, start_date=TODAY, end_date=TODAY, precision="timestamp",
            start_at=datetime(2026, 9, 16, 15, 0, tzinfo=ist), end_at=datetime(2026, 9, 16, 16, 0, tzinfo=ist),
        )
        assert intent.start_at == datetime(2026, 9, 16, 9, 30, tzinfo=UTC)
        assert intent.start_at.tzinfo == UTC

    def test_serialization_distinguishes_date_from_timestamp_scope(self):
        hours = _intent("past 24 hours").to_dict()
        assert hours["precision"] == "timestamp"
        assert hours["scope"] == "strict"
        assert hours["start_at"] == (NOW - timedelta(hours=24)).isoformat()
        assert hours["end_at"] == NOW.isoformat()
        assert (hours["start_date"], hours["end_date"]) == (YESTERDAY.isoformat(), TODAY.isoformat())
        day = _intent("today").to_dict()
        assert day["precision"] == "date" and day["scope"] == "strict"
        assert day["start_at"] is None and day["end_at"] is None
        policy = _intent("latest").to_dict()
        assert policy["scope"] == "policy"
        for payload in (hours, day, policy):
            assert json.loads(json.dumps(payload)) == payload
            assert payload["source"] == "application"

    def test_plan_intent_to_dict_carries_precision_per_subquery(self):
        plan = _plan_with_intent("latest news in the past 24 hours")
        payload = plan.temporal_intent.to_dict()
        assert payload["query_intent"]["precision"] == "timestamp"
        assert payload["subquery_intents"]["sq1"]["scope"] == "strict"


# ===================================================================== #
# 5. Search-request construction
# ===================================================================== #


def _requests_for(query: str, *, enabled: bool = True, recency_default_days: int = 90):
    plan = _plan_with_intent(query)
    pipeline = HybridRetrievalPipeline(
        embedder=MagicMock(), backend=MagicMock(),
        config=RetrievalConfig(recency_policy_enabled=enabled, recency_default_days=recency_default_days),
    )
    subqueries = [sq for branch in plan.analysis_branches for sq in branch.subqueries]
    return pipeline._build_search_requests(subqueries, {sq.id: None for sq in subqueries}, temporal_plan=plan.temporal_intent)


class TestSearchRequestConstruction:
    def test_hour_scope_is_a_strict_timestamp_bound(self):
        (request,) = _requests_for("past 24 hours")
        assert request.strict_scope is True
        assert request.recent_lane is False
        assert request.publication_precision == "timestamp"
        assert request.publication_range == ((NOW - timedelta(hours=24)).isoformat(), NOW.isoformat())

    def test_today_and_yesterday_are_strict_date_bounds(self):
        (today,) = _requests_for("today's news")
        assert (today.strict_scope, today.recent_lane, today.publication_precision) == (True, False, "date")
        assert today.publication_range == (TODAY.isoformat(), TODAY.isoformat())
        (yesterday,) = _requests_for("yesterday")
        assert yesterday.publication_range == (YESTERDAY.isoformat(), YESTERDAY.isoformat())
        assert yesterday.strict_scope

    def test_explicit_range_is_strict(self):
        (request,) = _requests_for("what happened in 2021")
        assert request.strict_scope and not request.recent_lane
        assert request.publication_range == ("2021-01-01", "2021-12-31")

    def test_bare_latest_and_default_keep_the_policy_recent_lane(self):
        (latest,) = _requests_for("latest developments")
        assert (latest.recent_lane, latest.strict_scope) == (True, False)
        assert latest.publication_range == (RECENT_START.isoformat(), TODAY.isoformat())
        (default,) = _requests_for("border talks", recency_default_days=30)
        assert (default.recent_lane, default.strict_scope) == (True, False)
        assert default.publication_range == ((TODAY - timedelta(days=29)).isoformat(), TODAY.isoformat())

    def test_open_scopes_carry_no_bound(self):
        for query in ("history of the dispute", "timeline of the dispute", "all time", "policy before 2015", "past 24 hours in 2021"):
            (request,) = _requests_for(query)
            assert request.publication_range is None, query
            assert not request.strict_scope and not request.recent_lane

    def test_feature_off_builds_no_bound_at_all(self):
        (request,) = _requests_for("past 24 hours", enabled=False)
        assert request.publication_range is None
        assert not request.strict_scope and not request.recent_lane

    def test_request_cannot_be_both_policy_lane_and_strict(self):
        with pytest.raises(ValueError):
            SubquerySearchRequest(
                subquery_id="sq", keyword_query="x", metadata_filters={}, bm25_size=1, vector=None,
                vector_size=1, publication_range=("2026-09-16", "2026-09-16"), recent_lane=True, strict_scope=True,
            )
        with pytest.raises(ValueError):
            SubquerySearchRequest(
                subquery_id="sq", keyword_query="x", metadata_filters={}, bm25_size=1, vector=None,
                vector_size=1, publication_precision="hourly",
            )


# ===================================================================== #
# 6. OpenSearch query construction
# ===================================================================== #


class TestOpenSearchQueryConstruction:
    START = (NOW - timedelta(hours=24)).isoformat()
    END = NOW.isoformat()

    def test_timestamp_bounds_are_exact_gte_lte_never_widened(self):
        clause = _inclusive_publication_range((self.START, self.END), "timestamp")
        assert clause == {"published_at": {"gte": self.START, "lte": self.END}}
        # Date precision keeps its inclusive-whole-day contract.
        assert _inclusive_publication_range(("2026-09-15", "2026-09-16")) == {
            "published_at": {"gte": "2026-09-15", "lt": "2026-09-17"}
        }

    def test_timestamp_bounds_must_be_timezone_aware(self):
        from rag_pipeline_updated.retrieval import RetrievalValidationError
        with pytest.raises(RetrievalValidationError):
            _inclusive_publication_range(("2026-09-15T10:30:00", self.END), "timestamp")
        with pytest.raises(RetrievalValidationError):
            _inclusive_publication_range(("2026-09-15", "2026-09-16"), "hourly")

    def test_bm25_and_vector_bodies_apply_exact_timestamp_filters(self):
        backend = OpenSearchHTTPBackend(OpenSearchRetrievalConfig(index="gdelt-chunks"))
        expected = {"range": {"published_at": {"gte": self.START, "lte": self.END}}}
        bm25 = backend._bm25_query_body("Myanmar", {}, publication_range=(self.START, self.END), publication_precision="timestamp")
        vector = backend._vector_query_body([0.1, 0.2], {}, 5, publication_range=(self.START, self.END), publication_precision="timestamp")
        for body in (bm25, vector):
            assert expected in body["bool"]["filter"]
            # Only verifiable publication metadata can satisfy the bound.
            assert {"terms": {"published_at_confidence": ["verified", "high"]}} in body["bool"]["filter"]
            assert {"exists": {"field": "published_at_source"}} in body["bool"]["filter"]

    def _capture(self, request: SubquerySearchRequest):
        backend = OpenSearchHTTPBackend(OpenSearchRetrievalConfig(index="gdelt-chunks", trusted_bm25_index="gdelt-chunks"))
        captured = {}

        def post_ndjson(path, lines):
            captured["lines"] = lines
            return {"responses": [{"hits": {"hits": []}} for _ in range(len(lines) // 2)]}

        backend._post_ndjson = post_ndjson
        backend.batch_hybrid_search([request])
        return captured["lines"]

    def test_strict_scope_issues_one_bounded_lane_and_no_broad_lane(self):
        lines = self._capture(SubquerySearchRequest(
            subquery_id="sq1", keyword_query="Myanmar", metadata_filters={}, bm25_size=5,
            vector=(0.1, 0.2), vector_size=5, trusted_size=3, trusted_timeout_s=5.0,
            publication_range=(self.START, self.END), publication_precision="timestamp", strict_scope=True,
        ))
        # bm25 + vector + trusted, each header+body: exactly one lane.
        assert len(lines) == 6
        bodies = [line for line in lines if "query" in line]
        assert len(bodies) == 3
        for body in bodies:
            text = json.dumps(body["query"])
            assert self.START in text and self.END in text
            assert '"lt"' not in text  # no date widening

    def test_policy_lane_keeps_unbounded_broad_plus_bounded_recent(self):
        lines = self._capture(SubquerySearchRequest(
            subquery_id="sq1", keyword_query="Myanmar", metadata_filters={}, bm25_size=5,
            vector=None, vector_size=5, publication_range=("2026-06-19", "2026-09-16"), recent_lane=True,
        ))
        assert len(lines) == 4
        assert "published_at" not in json.dumps(lines[1]["query"])
        assert "published_at" in json.dumps(lines[3]["query"])

    def test_strict_date_scope_uses_the_inclusive_day_contract(self):
        lines = self._capture(SubquerySearchRequest(
            subquery_id="sq1", keyword_query="Myanmar", metadata_filters={}, bm25_size=5,
            vector=None, vector_size=5, publication_range=("2026-09-16", "2026-09-16"), strict_scope=True,
        ))
        assert len(lines) == 2
        assert {"range": {"published_at": {"gte": "2026-09-16", "lt": "2026-09-17"}}} in lines[1]["query"]["bool"]["filter"]


# ===================================================================== #
# 7. Enforcement through HybridRetrievalPipeline.retrieve()
# ===================================================================== #


IN_SCOPE = NOW - timedelta(hours=2)
OUT_OF_SCOPE_OLD = NOW - timedelta(hours=30)
IN_RANGE_UNVERIFIED = NOW - timedelta(hours=1)
ANCIENT = datetime(2019, 5, 1, 12, 0, tzinfo=UTC)


def _leaky_hits() -> tuple[SearchHit, ...]:
    """What a backend that ignores the bound might return for "past 24 hours"."""
    return (
        _hit("1", published_at=IN_SCOPE),                              # keep
        _hit("2", published_at=OUT_OF_SCOPE_OLD),                      # verified but outside
        _hit("3", published_at=IN_RANGE_UNVERIFIED, confidence="medium"),  # inside but unverifiable
        _hit("4"),                                                     # no publication date
        _hit("5", published_at=ANCIENT),                               # ancient broad-lane leak
    )


class _BatchBackend:
    """Batch backend double that returns whatever it is given, on every lane."""

    is_production_backend = False

    def __init__(self, hits, *, leak_on_broad: bool = True):
        self.hits = tuple(hits)
        self.leak_on_broad = leak_on_broad
        self.requests = []

    def batch_hybrid_search(self, requests):
        self.requests.extend(requests)
        results = []
        for request in requests:
            broad = self.hits if (self.leak_on_broad or request.publication_range is None) else ()
            recent = self.hits if request.recent_lane and request.publication_range is not None else ()
            results.append(SubquerySearchResult(
                subquery_id=request.subquery_id, bm25_hits=broad, vector_hits=broad,
                recent_bm25_hits=recent, recent_vector_hits=recent,
            ))
        return results


class _SequentialBackend:
    """Legacy per-subquery backend: no batch method, no bound support at all."""

    def __init__(self, hits):
        self.hits = list(hits)
        self.calls = []

    def bm25_search(self, query, metadata_filters, size, *, prefilter_article_ids=None):
        self.calls.append(("bm25", prefilter_article_ids))
        return list(self.hits)

    def vector_search(self, vector, metadata_filters, size, *, prefilter_article_ids=None):
        self.calls.append(("vector", prefilter_article_ids))
        return list(self.hits)


def _pipeline(backend, *, enabled: bool = True, **config):
    cfg = RetrievalConfig(
        recency_policy_enabled=enabled, vector_search_enabled=True, trusted_enabled=False,
        **config,
    )
    embedder = MagicMock()
    embedder.embed.side_effect = lambda texts: [[0.1] * cfg.vector_dimension for _ in texts]
    return HybridRetrievalPipeline(embedder=embedder, backend=backend, config=cfg)


def _doc_ids(pack) -> set[str]:
    return {chunk.hit.doc_id for chunk in pack.chunks}


class TestStrictScopeEnforcement:
    def test_hour_scope_excludes_out_of_scope_and_unverified_hits_on_the_batch_path(self):
        backend = _BatchBackend(_leaky_hits())
        pack = _pipeline(backend).retrieve(_plan_with_intent("latest news in the past 24 hours"))

        (request,) = backend.requests
        assert request.strict_scope and request.publication_precision == "timestamp"
        assert _doc_ids(pack) == {_hit("1").doc_id}
        assert all(candidate.hit.doc_id == _hit("1").doc_id for result in pack.subquery_results for candidate in result.candidates)
        metrics = pack.metrics
        assert metrics.temporal_scope == "strict"
        assert metrics.temporal_precision == "timestamp"
        assert metrics.temporal_strict_subqueries == 1
        assert metrics.temporal_scope_excluded_hits == 4
        outcome = pack.recency_outcome
        assert outcome.code == "recent_evidence"
        assert outcome.scope_excluded_count == 4
        assert outcome.window_precision == "timestamp"
        assert outcome.temporal_scope == "strict"
        assert outcome.window_start_at == (NOW - timedelta(hours=24)).isoformat()
        assert outcome.recent_selected_count == 1 and outcome.older_selected_count == 0
        # The surviving hit is tagged as in-window for selection weighting.
        assert all(c.recent_lane for r in pack.subquery_results for c in r.candidates)

    def test_calendar_day_scope_excludes_yesterday_on_the_batch_path(self):
        backend = _BatchBackend((
            _hit("1", published_at=datetime(2026, 9, 16, 0, 5, tzinfo=UTC)),
            _hit("2", published_at=datetime(2026, 9, 15, 23, 55, tzinfo=UTC)),
        ))
        pack = _pipeline(backend).retrieve(_plan_with_intent("today's news"))
        assert _doc_ids(pack) == {_hit("1").doc_id}
        assert pack.metrics.temporal_precision == "date"
        assert pack.metrics.temporal_scope_excluded_hits == 1

    def test_nothing_in_scope_degrades_honestly_instead_of_serving_old_evidence(self):
        backend = _BatchBackend((_hit("2", published_at=OUT_OF_SCOPE_OLD), _hit("5", published_at=ANCIENT), _hit("4")))
        pack = _pipeline(backend).retrieve(_plan_with_intent("past 24 hours"))
        assert pack.chunks == () and pack.seeds == ()
        outcome = pack.recency_outcome
        assert outcome.code == "no_evidence"
        assert outcome.fallback_reason == "no_verified_evidence_in_scope"
        assert outcome.scope_excluded_count == 3
        assert "recency:publication_timestamp_unusable" in pack.degradations
        limitations = required_recency_limitations(outcome)
        assert any("no verified evidence" in line for line in limitations)
        assert any("3 candidate document(s) were excluded from the requested time scope" in line for line in limitations)

    def test_sequential_fallback_backend_is_enforced_by_the_application(self):
        backend = _SequentialBackend(_leaky_hits())
        pack = _pipeline(backend).retrieve(_plan_with_intent("past 48 hours"))
        assert pack.metrics.used_batch_fallback is True
        # 48h: hit 1 (2h) and hit 2 (30h) are inside; 3 unverified, 4 undated, 5 ancient.
        assert _doc_ids(pack) == {_hit("1").doc_id, _hit("2").doc_id}
        assert pack.metrics.temporal_scope_excluded_hits == 3
        assert pack.recency_outcome.code == "recent_evidence"

    def test_metadata_prefilter_fallback_keeps_the_strict_bound(self):
        backend = _BatchBackend(_leaky_hits())
        backend.prefilter_metadata = lambda *args, **kwargs: {"sq1": []}  # zero-hit prefilter
        subquery = dataclasses.replace(_subquery("sq1", "past 24 hours"), metadata_filters={"source_domain": "example.test"})
        plan = _plan_with_intent("past 24 hours", subquery)
        pack = _pipeline(backend, prefilter_enabled=True).retrieve(plan)
        (request,) = backend.requests
        # The generated fallback dropped the metadata filter but not the scope.
        assert request.metadata_filters == {}
        assert request.prefilter_article_ids is None
        assert request.strict_scope and request.publication_range is not None
        assert _doc_ids(pack) == {_hit("1").doc_id}
        assert pack.metrics.temporal_scope_excluded_hits == 4

    def test_policy_latest_still_allows_a_disclosed_older_evidence_fallback(self):
        # Only the broad lane returns anything: a strong older article.
        backend = _BatchBackend((_hit("5", published_at=ANCIENT),), leak_on_broad=True)

        def batch(requests):
            return [SubquerySearchResult(subquery_id=r.subquery_id, bm25_hits=backend.hits) for r in requests]

        backend.batch_hybrid_search = batch
        pack = _pipeline(backend).retrieve(_plan_with_intent("latest developments"))
        assert _doc_ids(pack) == {_hit("5").doc_id}
        assert pack.metrics.temporal_scope == "policy"
        assert pack.metrics.temporal_scope_excluded_hits == 0
        assert pack.recency_outcome.code == "older_evidence_fallback"

    def test_explicit_year_scope_drops_hits_outside_the_year(self):
        backend = _BatchBackend((
            _hit("1", published_at=datetime(2021, 6, 1, tzinfo=UTC)),
            _hit("2", published_at=datetime(2022, 1, 1, tzinfo=UTC)),
            _hit("3", published_at=datetime(2021, 6, 1, tzinfo=UTC), confidence="low"),
        ))
        pack = _pipeline(backend).retrieve(_plan_with_intent("what happened in 2021"))
        assert _doc_ids(pack) == {_hit("1").doc_id}
        assert pack.recency_outcome.code == "explicit_scope_evidence"
        assert pack.recency_outcome.scope_excluded_count == 2

    def test_feature_off_is_byte_identical_no_enforcement(self):
        backend = _BatchBackend(_leaky_hits())
        pack = _pipeline(backend, enabled=False).retrieve(_plan_with_intent("past 24 hours"))
        (request,) = backend.requests
        assert request.publication_range is None and not request.strict_scope
        assert len(_doc_ids(pack)) == 5
        assert pack.metrics.temporal_scope_excluded_hits == 0
        assert pack.recency_outcome is None

    def test_enforce_helper_counts_distinct_documents_and_ignores_non_strict(self):
        plan = _plan_with_intent("past 24 hours")
        hits = _leaky_hits()
        strict = SubquerySearchRequest(
            subquery_id="sq1", keyword_query="x", metadata_filters={}, bm25_size=5, vector=None, vector_size=5,
            publication_range=("a", "b"), publication_precision="timestamp", strict_scope=True,
        )
        results = {"sq1": SubquerySearchResult(subquery_id="sq1", bm25_hits=hits, vector_hits=hits)}
        filtered, in_scope, dropped = _enforce_strict_scopes([strict], results, plan.temporal_intent)
        assert dropped == 4  # same four docs on both channels, counted once
        assert in_scope == {"sq1": {_hit("1").doc_id}}
        assert filtered["sq1"].bm25_hits == filtered["sq1"].vector_hits == (hits[0],)
        loose = dataclasses.replace(strict, strict_scope=False, publication_range=None)
        assert _enforce_strict_scopes([loose], results, plan.temporal_intent) == (results, {}, 0)
        assert _enforce_strict_scopes([strict], results, None) == (results, {}, 0)

    def test_readiness_signal_covers_strict_requests(self):
        strict = SubquerySearchRequest(
            subquery_id="sq1", keyword_query="x", metadata_filters={}, bm25_size=5, vector=None, vector_size=5,
            publication_range=("2026-09-16", "2026-09-16"), strict_scope=True,
        )
        assert _recency_degradation_reason(policy_enabled=True, requests=(strict,), hits=()) == "publication_timestamp_unusable"
        assert _recency_degradation_reason(policy_enabled=True, requests=(strict,), hits=(_hit("1", published_at=IN_SCOPE),)) == ""
        assert _recency_degradation_reason(policy_enabled=False, requests=(strict,), hits=()) == ""


# ===================================================================== #
# 8. Outcome, merge, disclosure and session reuse
# ===================================================================== #


class TestOutcomeAndReuse:
    def test_outcome_serialises_precision_scope_and_exclusions(self):
        plan = _plan_with_intent("past 24 hours")
        outcome = compute_recency_outcome(
            temporal_plan=plan.temporal_intent, candidate_hits=(_hit("1", published_at=IN_SCOPE),),
            selected_hits=(_hit("1", published_at=IN_SCOPE),), recent_candidate_ids={_hit("1").doc_id},
            scope_excluded_count=2,
        )
        payload = outcome.to_dict()
        assert payload["window_precision"] == "timestamp"
        assert payload["temporal_scope"] == "strict"
        assert payload["window_start_at"] == (NOW - timedelta(hours=24)).isoformat()
        assert payload["window_end_at"] == NOW.isoformat()
        assert payload["scope_excluded_count"] == 2
        assert (payload["window_start"], payload["window_end"]) == (YESTERDAY.isoformat(), TODAY.isoformat())
        json.dumps(payload)

    def test_outcome_rejects_bad_precision_and_negative_exclusions(self):
        with pytest.raises(ValueError):
            RecencyOutcome(window_precision="hourly")
        with pytest.raises(ValueError):
            RecencyOutcome(scope_excluded_count=-1)

    def test_merge_sums_exclusions_and_keeps_first_precision(self):
        a = RecencyOutcome(code="recent_evidence", temporal_mode="relative_window", window_precision="timestamp",
                           window_start_at="s", window_end_at="e", temporal_scope="strict", scope_excluded_count=2)
        b = RecencyOutcome(code="no_evidence", temporal_mode="relative_window", scope_excluded_count=3)
        merged = merge_recency_outcomes(a, b)
        assert merged.scope_excluded_count == 5
        assert merged.window_precision == "timestamp" and merged.temporal_scope == "strict"
        assert merged.window_start_at == "s"

    def test_disclosure_lines_are_canonical_and_evidence_free(self):
        outcome = RecencyOutcome(code="no_evidence", fallback_reason="no_verified_evidence_in_scope", scope_excluded_count=7)
        lines = required_recency_limitations(outcome)
        assert lines == (
            "Application recency state: no verified evidence was available for this request.",
            "Application recency state: 7 candidate document(s) were excluded from the requested time scope "
            "because their publication timestamp was unverified or outside it.",
        )
        assert required_recency_limitations(RecencyOutcome(code="recent_evidence")) == ()

    def test_session_reuse_honours_timestamp_precision(self):
        plan = _plan_with_intent("past 24 hours")
        prep = SimpleNamespace(
            full_plan=plan,
            reused_chunks=(
                SimpleNamespace(hit=_hit("1", published_at=IN_SCOPE)),
                SimpleNamespace(hit=_hit("2", published_at=OUT_OF_SCOPE_OLD)),  # same window in whole days
            ),
        )
        outcome = _recency_outcome_for_reused(prep, enabled=True)
        assert outcome.recent_candidate_count == 1
        assert outcome.older_candidate_count == 1


# ===================================================================== #
# 9. Observability: chat.turn attributes
# ===================================================================== #


class TestTurnAttributes:
    def test_turn_span_exposes_precision_scope_and_exclusions(self):
        from test_turn_tracing import _load_chat_functions
        from rag_pipeline_updated.app_support import StageTimings, TimedRunResult
        from rag_pipeline_updated.retrieval import EvidencePack

        _turn_span_attributes = _load_chat_functions()
        plan = _plan_with_intent("past 24 hours")
        outcome = compute_recency_outcome(
            temporal_plan=plan.temporal_intent, candidate_hits=(), selected_hits=(), scope_excluded_count=3,
        )
        pack = EvidencePack(
            query_plan=plan, subquery_results=(), seeds=(), chunks=(), degradations=(),
            metrics=RetrievalMetrics(temporal_scope="strict", temporal_precision="timestamp",
                                     temporal_strict_subqueries=1, temporal_scope_excluded_hits=3),
            recency_outcome=outcome,
        )
        result = TimedRunResult(ok=True, plan=plan, evidence=pack, answer=None, timings=StageTimings())
        attrs = _turn_span_attributes(result)
        assert attrs["rag.temporal_mode"] == "relative_window"
        assert attrs["rag.temporal_precision"] == "timestamp"
        assert attrs["rag.temporal_scope"] == "strict"
        assert attrs["rag.temporal_window_start_at"] == (NOW - timedelta(hours=24)).isoformat()
        assert attrs["rag.temporal_window_end_at"] == NOW.isoformat()
        assert attrs["rag.temporal_window_start"] == YESTERDAY.isoformat()
        assert attrs["rag.recency_scope_excluded"] == 3
        assert attrs["rag.temporal_strict_subqueries"] == 1
        assert attrs["rag.temporal_scope_excluded_hits"] == 3
        assert attrs["rag.recency_code"] == "no_evidence"
        for value in attrs.values():
            assert isinstance(value, (str, int, float, bool))
