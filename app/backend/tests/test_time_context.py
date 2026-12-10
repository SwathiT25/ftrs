"""T66 coverage: the authoritative UTC request time context.

Entirely offline -- no Postgres, no OpenSearch, no LLM, no live service. Every
value that used to come from a per-stage ``date.today()`` is asserted against
an injected :class:`FrozenClock` instead. Verifies:

- TimeContext: UTC normalization, naive rejection, immutability, derived
  ``as_of``/``now_iso``/``unix_seconds``, source validation, and the exact
  ``to_dict()`` field set (``now_utc``, ``as_of_date``, ``timezone``,
  ``unix_seconds``, ``source`` plus the two documented aliases) with stable
  JSON types
- Clocks: SystemClock as the single real-clock reader, FrozenClock determinism
- Ingress resolution precedence and the context-vs-``as_of`` conflict rule
- Propagation by object identity through ``run_rag_timed`` and
  ``AgenticRAGPipeline.run``: resolver, India router and both planners receive
  the same object, and exactly one clock read happens per request
- Backward compatibility: pre-T66 doubles whose signatures have no
  ``time_context`` parameter still run and still receive the trusted ``as_of``
- Application-owned binding: a model that emits its own ``as_of`` is
  overwritten by the request context, on both the v2 and v3 planner paths
- The query resolver's untrusted LLM payload is NOT given the request date
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from datetime import datetime, timedelta, timezone

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)
if os.path.dirname(__file__) not in sys.path:
    sys.path.insert(0, os.path.dirname(__file__))

import pytest

from rag_pipeline_updated.app_support import run_rag_timed
from rag_pipeline_updated.contracts import bind_query_plan_identity
from rag_pipeline_updated.india_router import IndiaRelevanceAssessment, IndiaRelevanceRouter
from rag_pipeline_updated.pipeline import AgenticRAGPipeline
from rag_pipeline_updated.planner import QueryPlanner
from rag_pipeline_updated.planner_v3 import CompactQueryPlanner
from rag_pipeline_updated.query_resolver import QueryContextResolver, QueryResolution, QueryResolutionError
from rag_pipeline_updated.retrieval import EvidencePack
from rag_pipeline_updated.time_context import (
    FrozenClock,
    SystemClock,
    TimeContext,
    TimeContextError,
    accepts_time_context,
    call_with_time_context,
    capture_time_context,
    normalize_as_of,
    require_time_context,
    resolve_request_time_context,
    validate_as_of,
)

from test_citation_doc_id import _make_plan, _make_subquery

UTC = timezone.utc
INSTANT = datetime(2026, 3, 4, 9, 15, 30, tzinfo=UTC)


def _frozen(instant: datetime = INSTANT) -> TimeContext:
    return capture_time_context(FrozenClock(instant))


# ===================================================================== #
# 1. TimeContext value semantics
# ===================================================================== #


class TestTimeContext:
    def test_frozen_clock_context_is_fully_deterministic(self):
        first, second = _frozen(), _frozen()
        assert first == second
        assert first.as_of == "2026-03-04"
        assert first.as_of_date == INSTANT.date()
        assert first.now_iso == "2026-03-04T09:15:30+00:00"
        assert first.source == "frozen"
        assert first.unix_seconds == INSTANT.timestamp()

    def test_to_dict_has_the_required_field_set_and_values(self):
        payload = _frozen().to_dict()

        # The five required fields, exact values.
        assert payload["now_utc"] == "2026-03-04T09:15:30+00:00"
        assert payload["as_of_date"] == "2026-03-04"
        assert payload["timezone"] == "UTC"
        assert payload["unix_seconds"] == INSTANT.timestamp()
        assert payload["source"] == "frozen"

        # Exact field set: the five required keys plus the two documented
        # aliases, and nothing else.
        assert set(payload) == {
            "now_utc", "as_of_date", "timezone", "unix_seconds", "source",
            "as_of", "request_time_utc",
        }
        # Aliases duplicate the required fields; they never replace them.
        assert payload["as_of"] == payload["as_of_date"]
        assert payload["request_time_utc"] == payload["now_utc"]

    def test_to_dict_types_are_stable_json_and_round_trip(self):
        for context in (_frozen(), _frozen(datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC)),
                        TimeContext.from_as_of("2026-03-04"), capture_time_context()):
            payload = context.to_dict()
            assert isinstance(payload["now_utc"], str)
            assert isinstance(payload["as_of_date"], str)
            assert isinstance(payload["timezone"], str)
            assert isinstance(payload["unix_seconds"], float)
            assert isinstance(payload["source"], str)
            assert payload["timezone"] == "UTC"
            # JSON-safe as-is, and the instant survives the round trip.
            restored = json.loads(json.dumps(payload))
            assert restored == payload
            assert datetime.fromisoformat(restored["now_utc"]) == context.now
            assert restored["unix_seconds"] == context.now.timestamp()

    def test_context_is_immutable(self):
        context = _frozen()
        with pytest.raises(dataclasses.FrozenInstanceError):
            context.now = datetime(2020, 1, 1, tzinfo=UTC)
        with pytest.raises(dataclasses.FrozenInstanceError):
            context.source = "system"

    def test_naive_datetime_is_rejected_not_assumed(self):
        with pytest.raises(TimeContextError):
            TimeContext(datetime(2026, 3, 4, 9, 15))
        with pytest.raises(TimeContextError):
            FrozenClock(datetime(2026, 3, 4, 9, 15))

    def test_non_utc_instant_is_normalized_to_utc(self):
        # 2026-03-04T02:30+05:30 is still 2026-03-03 in UTC: the date the
        # pipeline binds must be the UTC one, not the local one.
        local = datetime(2026, 3, 4, 2, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        context = TimeContext(local, "injected")
        assert context.now.tzinfo is UTC
        assert context.as_of == "2026-03-03"
        assert context.now == local

    def test_non_datetime_and_unknown_source_are_rejected(self):
        with pytest.raises(TimeContextError):
            TimeContext("2026-03-04")
        with pytest.raises(TimeContextError):
            TimeContext(INSTANT, "wall-clock")

    def test_from_as_of_is_midnight_utc_and_labelled(self):
        context = TimeContext.from_as_of("2026-03-04")
        assert context.now == datetime(2026, 3, 4, 0, 0, tzinfo=UTC)
        assert context.as_of == "2026-03-04"
        assert context.source == "supplied_as_of"

    def test_from_as_of_rejects_malformed_dates(self):
        for value in ("2026-3-4", "04-03-2026", "2026-02-30", "", None, 20260304):
            with pytest.raises(ValueError):
                TimeContext.from_as_of(value)

    def test_require_time_context_type_guard(self):
        context = _frozen()
        assert require_time_context(context) is context
        with pytest.raises(TimeContextError):
            require_time_context("2026-03-04")


class TestClocks:
    def test_frozen_clock_returns_the_same_instant_every_call(self):
        clock = FrozenClock(INSTANT)
        assert clock.now() == clock.now() == INSTANT

    def test_frozen_clock_normalizes_its_instant_to_utc(self):
        clock = FrozenClock(datetime(2026, 3, 4, 2, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))))
        assert clock.now().tzinfo is UTC
        assert clock.now().date().isoformat() == "2026-03-03"

    def test_system_clock_reports_utc(self):
        now = SystemClock().now()
        assert now.tzinfo is not None and now.utcoffset() == timedelta(0)

    def test_capture_labels_the_clock_source(self):
        assert capture_time_context().source == "system"
        assert capture_time_context(FrozenClock(INSTANT)).source == "frozen"

        class _OtherClock:
            def now(self):
                return INSTANT

        assert capture_time_context(_OtherClock()).source == "injected"

    def test_capture_rejects_a_non_clock(self):
        with pytest.raises(TimeContextError):
            capture_time_context(object())


# ===================================================================== #
# 2. Ingress resolution + as_of normalization
# ===================================================================== #


class TestResolveRequestTimeContext:
    def test_supplied_context_is_returned_by_identity_never_recaptured(self):
        context = _frozen()
        assert resolve_request_time_context(time_context=context) is context
        assert resolve_request_time_context(time_context=context, as_of="2026-03-04") is context

    def test_conflicting_as_of_is_rejected_not_silently_preferred(self):
        with pytest.raises(TimeContextError):
            resolve_request_time_context(time_context=_frozen(), as_of="2026-01-01")

    def test_legacy_as_of_only_caller_is_lifted_into_a_context(self):
        context = resolve_request_time_context(as_of="2026-03-04")
        assert context.as_of == "2026-03-04" and context.source == "supplied_as_of"

    def test_no_input_reads_the_injected_clock(self):
        assert resolve_request_time_context(clock=FrozenClock(INSTANT)).as_of == "2026-03-04"


class TestNormalizeAsOf:
    def test_context_supplies_the_date_without_reading_a_clock(self):
        assert normalize_as_of(None, time_context=_frozen()) == "2026-03-04"

    def test_explicit_as_of_is_validated_and_passed_through(self):
        assert normalize_as_of("2026-08-07") == "2026-08-07"

    def test_bare_none_falls_back_to_utc_today(self):
        assert normalize_as_of(None) == datetime.now(UTC).date().isoformat()

    def test_invalid_as_of_keeps_the_pre_t66_valueerror_contract(self):
        for value in ("2026-3-4", "not-a-date", "2026-02-30", 20260304, ""):
            with pytest.raises(ValueError) as excinfo:
                validate_as_of(value)
            assert "YYYY-MM-DD" in str(excinfo.value)


class TestCallWithTimeContext:
    def test_detects_declared_parameters_and_kwargs(self):
        def keyword_only(query, *, time_context=None): ...
        def positional(query, time_context=None): ...
        def var_kwargs(query, **kwargs): ...
        def absent(query, *, as_of=None): ...

        assert accepts_time_context(keyword_only) is True
        assert accepts_time_context(positional) is True
        assert accepts_time_context(var_kwargs) is True
        assert accepts_time_context(absent) is False
        assert accepts_time_context(len) is False  # unintrospectable builtin

    def test_passes_the_context_only_where_accepted(self):
        context = _frozen()
        seen: dict = {}

        def aware(query, *, time_context=None):
            seen["aware"] = time_context
            return "aware"

        def legacy(query, *, as_of=None):
            seen["legacy"] = as_of
            return "legacy"

        assert call_with_time_context(aware, "q", time_context=context) == "aware"
        assert call_with_time_context(legacy, "q", time_context=context, as_of=context.as_of) == "legacy"
        assert seen["aware"] is context
        assert seen["legacy"] == "2026-03-04"


# ===================================================================== #
# 3. Stage adapters: India router, planner v2, planner v3, resolver
# ===================================================================== #


def _assessment(level: int = 1) -> IndiaRelevanceAssessment:
    return IndiaRelevanceAssessment(
        level=level, confidence=0.8, explanation="explanation", treatment="central",
        primary_subject="subject", india_dimensions=("security",), must_cover=("x",), avoid=(),
    )


_ASSESSMENT_JSON = json.dumps({
    "level": 1, "confidence": 0.8, "explanation": "explanation", "treatment": "central",
    "primary_subject": "subject", "india_dimensions": ["security"], "must_cover": ["x"], "avoid": [],
})


def _v3_payload() -> str:
    return json.dumps({
        "query_type": ["factual"],
        "profile": "focused",
        "subqueries": [
            {
                "subquery_id": "sq-0", "branch_id": branch_id, "keyword_query": "kw",
                "semantic_query": "sem", "metadata_filters": {}, "priority": 1,
                "expected_evidence": "evidence",
            }
            for branch_id in ("factual_baseline", "source_verification")
        ],
    })


class TestIndiaRouterTimeContext:
    def test_prompt_date_comes_from_the_request_context(self):
        seen: list[str | None] = []

        def router_callable(query, as_of):
            seen.append(as_of)
            return _ASSESSMENT_JSON

        IndiaRelevanceRouter(router_callable=router_callable).assess("q", time_context=_frozen())
        assert seen == ["2026-03-04"]

    def test_context_and_conflicting_as_of_is_rejected(self):
        router = IndiaRelevanceRouter(router_callable=lambda q, a: _ASSESSMENT_JSON)
        with pytest.raises(ValueError):
            router.assess("q", as_of="2026-01-01", time_context=_frozen())

    def test_legacy_as_of_only_call_is_unchanged(self):
        seen: list[str | None] = []

        def router_callable(query, as_of):
            seen.append(as_of)
            return _ASSESSMENT_JSON

        IndiaRelevanceRouter(router_callable=router_callable).assess("q", as_of="2026-08-07")
        assert seen == ["2026-08-07"]

    def test_no_time_input_uses_utc_today(self):
        seen: list[str | None] = []

        def router_callable(query, as_of):
            seen.append(as_of)
            return _ASSESSMENT_JSON

        IndiaRelevanceRouter(router_callable=router_callable).assess("q")
        assert seen == [datetime.now(UTC).date().isoformat()]


class TestPlannerTimeContext:
    def test_v2_binds_the_context_date_onto_the_plan(self):
        # The planner-callable failure path is used deliberately: it exercises
        # the deterministic fallback, which must still carry the application's
        # as_of rather than any clock read of its own.
        planner = QueryPlanner(planner_callable=lambda query, as_of: "")
        plan = planner.plan("q", time_context=_frozen())
        assert plan.as_of == "2026-03-04"

    def test_v2_prompt_payload_carries_the_context_date(self):
        seen: list[str | None] = []

        def planner_callable(query, as_of):
            seen.append(as_of)
            return ""

        QueryPlanner(planner_callable=planner_callable).plan("q", time_context=_frozen())
        assert seen == ["2026-03-04"]

    def test_v2_rejects_a_conflicting_as_of(self):
        planner = QueryPlanner(planner_callable=lambda query, as_of: "")
        with pytest.raises(ValueError):
            planner.plan("q", as_of="2026-01-01", time_context=_frozen())

    def test_model_supplied_as_of_is_overwritten_by_the_application(self):
        raw = json.dumps({
            "original_query": "hallucinated query",
            "normalized_query": "q",
            "as_of": "1999-01-01",
            "query_type": ["factual"],
            "interpreted_objective": {},
            "ambiguities": [],
            "time_scope": {},
            "principal_actors": [],
            "secondary_actors": [],
            "lens_allocation": [],
            "india_relevance": {"level": 0, "reason": "r", "treatment": "none"},
            "central_scenario": {},
            "analysis_branches": [],
            "scenario_matrix": [],
            "critical_facts_to_establish": [],
            "competing_interpretations_to_test": [],
            "future_indicators": [],
            "suggested_retrieval_order": [],
        })
        bound = json.loads(bind_query_plan_identity(raw, original_query="q", as_of=_frozen().as_of))
        assert bound["as_of"] == "2026-03-04"
        assert bound["original_query"] == "q"

    def test_v3_binds_the_context_date_and_prompts_with_it(self):
        seen: list[str | None] = []

        def planner_callable(query, as_of):
            seen.append(as_of)
            return _v3_payload()

        plan = CompactQueryPlanner(planner_callable=planner_callable).plan("q", time_context=_frozen())
        assert seen == ["2026-03-04"]
        assert plan.as_of == "2026-03-04"

    def test_v3_fallback_plan_also_carries_the_context_date(self):
        planner = CompactQueryPlanner(planner_callable=lambda query, as_of: "not json")
        plan = planner.plan("q", time_context=_frozen())
        assert plan.as_of == "2026-03-04"
        assert plan.planner_degradations

    def test_v3_rejects_a_conflicting_as_of(self):
        planner = CompactQueryPlanner(planner_callable=lambda query, as_of: _v3_payload())
        with pytest.raises(ValueError):
            planner.plan("q", as_of="2026-01-01", time_context=_frozen())


class TestQueryResolverTimeContext:
    def test_passthrough_carries_the_context(self):
        context = _frozen()
        resolution = QueryResolution.passthrough("q", time_context=context)
        assert resolution.time_context is context

    def test_resolver_with_no_capsules_carries_the_context(self):
        context = _frozen()
        resolver = QueryContextResolver(resolver_callable=lambda query, history: "{}")
        assert resolver.resolve("q", time_context=context).time_context is context

    def test_resolver_output_carries_the_context_and_its_payload_omits_the_date(self):
        context = _frozen()
        seen: list[tuple] = []

        def resolver_callable(query, history):
            seen.append((query, tuple(history)))
            return json.dumps({
                "is_follow_up": False, "standalone_query": "q",
                "referenced_turn_ids": [], "explanation": "no dependency",
            })

        resolver = QueryContextResolver(resolver_callable=resolver_callable)
        resolution = resolver.resolve("q", capsules=(_capsule(),), time_context=context)
        assert resolution.time_context is context
        # The untrusted resolver prompt contract (never invent a date) is
        # unchanged: the request date is not smuggled into its payload.
        assert "2026-03-04" not in json.dumps(seen[0], default=str)

    def test_resolver_rejects_a_non_context_value(self):
        resolver = QueryContextResolver(resolver_callable=lambda query, history: "{}")
        with pytest.raises(TimeContextError):
            resolver.resolve("q", time_context="2026-03-04")

    def test_resolution_rejects_a_non_context_value(self):
        with pytest.raises(QueryResolutionError):
            QueryResolution("q", "q", False, (), "explanation", "2026-03-04")

    def test_default_resolution_has_no_context(self):
        assert QueryResolution.passthrough("q").time_context is None


def _capsule():
    from rag_pipeline_updated.memory_capsule import TurnCapsule

    return TurnCapsule(
        turn_id="T1", submitted_query="earlier", resolved_query="earlier",
        as_of="2026-01-01", topic="topic",
    )


# ===================================================================== #
# 4. End-to-end propagation: one capture, one object, every stage
# ===================================================================== #


class _RecordingResolver:
    def __init__(self):
        self.contexts: list = []

    def resolve(self, query, *, capsules=(), time_context=None):
        self.contexts.append(time_context)
        return QueryResolution.passthrough(query, time_context=time_context)


class _RecordingRouter:
    def __init__(self):
        self.contexts: list = []
        self.as_ofs: list = []

    def assess(self, query, *, as_of=None, time_context=None):
        self.contexts.append(time_context)
        self.as_ofs.append(as_of)
        return _assessment()


class _RecordingPlanner:
    def __init__(self, plan):
        self.plan_obj = plan
        self.contexts: list = []
        self.as_ofs: list = []

    def plan(self, query, *, as_of=None, india_assessment=None, time_context=None):
        self.contexts.append(time_context)
        self.as_ofs.append(as_of)
        return self.plan_obj


class _LegacyRouter:
    """Pre-T66 signature: no ``time_context`` parameter at all."""

    def __init__(self):
        self.as_ofs: list = []

    def assess(self, query, *, as_of=None):
        self.as_ofs.append(as_of)
        return _assessment()


class _LegacyPlanner:
    def __init__(self, plan):
        self.plan_obj = plan
        self.as_ofs: list = []

    def plan(self, query, *, as_of=None, india_assessment=None):
        self.as_ofs.append(as_of)
        return self.plan_obj


class _FakeRetrieval:
    def __init__(self, plan):
        self.pack = EvidencePack(
            query_plan=plan, subquery_results=(), seeds=(), chunks=(), degradations=(),
        )

    def retrieve(self, plan):
        return self.pack


class _FakeReasoner:
    def answer(self, evidence):
        return "answer"


class _Pipeline:
    def __init__(self, *, resolver, router, planner, plan):
        self.query_resolver = resolver
        self.india_router = router
        self.planner = planner
        self.retrieval = _FakeRetrieval(plan)
        self.reasoner = _FakeReasoner()
        self.memory_embedder = None
        self.memory_selector_embedding_enabled = False
        self.planner_v3_enabled = False


def _recording_pipeline():
    plan = _make_plan(_make_subquery("sq1"))
    resolver, router, planner = _RecordingResolver(), _RecordingRouter(), _RecordingPlanner(plan)
    return _Pipeline(resolver=resolver, router=router, planner=planner, plan=plan), resolver, router, planner


class TestRunRagTimedPropagation:
    def test_every_stage_receives_the_identical_context_object(self):
        context = _frozen()
        pipeline, resolver, router, planner = _recording_pipeline()

        result = run_rag_timed(pipeline, "q", time_context=context)

        assert result.ok is True
        assert result.time_context is context
        assert resolver.contexts == [context] and resolver.contexts[0] is context
        assert router.contexts[0] is context
        assert planner.contexts[0] is context
        assert router.as_ofs == planner.as_ofs == ["2026-03-04"]

    def test_exactly_one_clock_read_per_request(self, monkeypatch):
        reads: list[int] = []
        real_now = SystemClock.now

        def counting_now(self):
            reads.append(1)
            return real_now(self)

        monkeypatch.setattr(SystemClock, "now", counting_now)
        pipeline, _resolver, router, planner = _recording_pipeline()

        result = run_rag_timed(pipeline, "q")

        assert len(reads) == 1
        assert result.time_context is not None and result.time_context.source == "system"
        # Same single reading reached both stages, so a midnight crossing
        # between them is now impossible.
        assert router.as_ofs == planner.as_ofs == [result.time_context.as_of]

    def test_midnight_boundary_context_is_shared_not_recomputed(self):
        context = _frozen(datetime(2026, 3, 4, 23, 59, 59, tzinfo=UTC))
        pipeline, resolver, router, planner = _recording_pipeline()

        run_rag_timed(pipeline, "q", time_context=context)

        assert {*router.as_ofs, *planner.as_ofs} == {"2026-03-04"}
        assert resolver.contexts[0].now_iso == "2026-03-04T23:59:59+00:00"

    def test_legacy_stage_doubles_still_run_and_get_the_trusted_date(self):
        plan = _make_plan(_make_subquery("sq1"))
        router, planner = _LegacyRouter(), _LegacyPlanner(plan)
        pipeline = _Pipeline(resolver=None, router=router, planner=planner, plan=plan)

        result = run_rag_timed(pipeline, "q", time_context=_frozen())

        assert result.ok is True
        assert router.as_ofs == planner.as_ofs == ["2026-03-04"]

    def test_legacy_as_of_argument_is_lifted_into_a_context(self):
        pipeline, resolver, router, planner = _recording_pipeline()

        result = run_rag_timed(pipeline, "q", as_of="2026-08-07")

        assert result.time_context.as_of == "2026-08-07"
        assert result.time_context.source == "supplied_as_of"
        assert router.contexts[0] is result.time_context
        assert planner.as_ofs == ["2026-08-07"]

    def test_conflicting_as_of_and_context_is_rejected_at_ingress(self):
        pipeline, *_ = _recording_pipeline()
        with pytest.raises(TimeContextError):
            run_rag_timed(pipeline, "q", as_of="2026-01-01", time_context=_frozen())

    def test_context_is_reported_on_a_failed_stage_too(self):
        context = _frozen()
        plan = _make_plan(_make_subquery("sq1"))

        class _BoomRouter:
            def assess(self, query, *, as_of=None, time_context=None):
                raise RuntimeError("router down")

        pipeline = _Pipeline(
            resolver=_RecordingResolver(), router=_BoomRouter(), planner=_RecordingPlanner(plan), plan=plan,
        )
        result = run_rag_timed(pipeline, "q", time_context=context)

        assert result.ok is False and result.failed_stage == "india_relevance"
        assert result.time_context is context

    def test_context_is_reported_when_query_resolution_raises(self):
        """The earliest stage boundary must still return the captured context.

        Query resolution fails *after* ingress has already read the clock, so a
        failure there has to report that same object -- otherwise the one stage
        most likely to fail is the one that loses the request time.
        """
        context = _frozen()
        plan = _make_plan(_make_subquery("sq1"))

        class _BoomResolver:
            def resolve(self, query, *, capsules=(), time_context=None):
                raise RuntimeError("resolver down")

        pipeline = _Pipeline(
            resolver=_BoomResolver(), router=_RecordingRouter(), planner=_RecordingPlanner(plan), plan=plan,
        )
        result = run_rag_timed(pipeline, "q", time_context=context)

        assert result.ok is False and result.failed_stage == "query_resolution"
        assert result.time_context is context
        assert result.time_context.as_of == "2026-03-04"

    def test_every_failed_stage_reports_the_identical_context(self, monkeypatch):
        """No stage boundary may drop the context on the way out."""
        context = _frozen()
        plan = _make_plan(_make_subquery("sq1"))

        def _boom(*args, **kwargs):
            raise RuntimeError("stage down")

        class _BoomRetrieval(_FakeRetrieval):
            retrieve = _boom

        class _BoomReasoner:
            answer = _boom

        cases = {
            "query_resolution": dict(resolver=type("R", (), {"resolve": _boom})()),
            "india_relevance": dict(router=type("R", (), {"assess": _boom})()),
            "planner": dict(planner=type("P", (), {"plan": _boom})()),
        }
        for stage, override in cases.items():
            kwargs = dict(
                resolver=_RecordingResolver(), router=_RecordingRouter(),
                planner=_RecordingPlanner(plan), plan=plan,
            )
            kwargs.update(override)
            result = run_rag_timed(_Pipeline(**kwargs), "q", time_context=context)
            assert result.ok is False and result.failed_stage == stage
            assert result.time_context is context, f"{stage} dropped the context"

        for stage, cls in (("retrieval", _BoomRetrieval), ("reasoning", _BoomReasoner)):
            pipeline, *_ = _recording_pipeline()
            if stage == "retrieval":
                pipeline.retrieval = cls(plan)
            else:
                pipeline.reasoner = cls()
            result = run_rag_timed(pipeline, "q", time_context=context)
            assert result.ok is False and result.failed_stage == stage
            assert result.time_context is context, f"{stage} dropped the context"


class TestStagesNeverReadTheClock:
    """The real adapters -- not doubles -- must not capture a second reading
    once a request context exists. Any surviving ``date.today()``/
    ``SystemClock`` call inside a stage would trip these counters."""

    @staticmethod
    def _counting_clock(monkeypatch) -> list[int]:
        reads: list[int] = []
        real_now = SystemClock.now

        def counting_now(self):
            reads.append(1)
            return real_now(self)

        monkeypatch.setattr(SystemClock, "now", counting_now)
        return reads

    def test_india_router_reads_no_clock_with_a_context(self, monkeypatch):
        reads = self._counting_clock(monkeypatch)
        IndiaRelevanceRouter(router_callable=lambda q, a: _ASSESSMENT_JSON).assess("q", time_context=_frozen())
        assert reads == []

    def test_planner_v2_reads_no_clock_with_a_context(self, monkeypatch):
        reads = self._counting_clock(monkeypatch)
        QueryPlanner(planner_callable=lambda query, as_of: "").plan("q", time_context=_frozen())
        assert reads == []

    def test_planner_v3_reads_no_clock_with_a_context(self, monkeypatch):
        reads = self._counting_clock(monkeypatch)
        CompactQueryPlanner(planner_callable=lambda query, as_of: _v3_payload()).plan("q", time_context=_frozen())
        assert reads == []

    def test_a_whole_run_reads_no_clock_when_the_context_is_supplied(self, monkeypatch):
        reads = self._counting_clock(monkeypatch)
        pipeline, *_ = _recording_pipeline()
        run_rag_timed(pipeline, "q", time_context=_frozen())
        assert reads == []


class TestAgenticPipelineRunPropagation:
    def test_run_shares_one_context_across_every_stage(self):
        context = _frozen()
        plan = _make_plan(_make_subquery("sq1"))
        resolver, router, planner = _RecordingResolver(), _RecordingRouter(), _RecordingPlanner(plan)
        pipeline = AgenticRAGPipeline(
            query_resolver=resolver, india_router=router, planner=planner,
            retrieval=_FakeRetrieval(plan), reasoner=_FakeReasoner(),
        )

        run = pipeline.run("q", time_context=context)

        assert run.time_context is context
        assert run.query_resolution.time_context is context
        assert resolver.contexts[0] is router.contexts[0] is planner.contexts[0] is context
        assert router.as_ofs == planner.as_ofs == ["2026-03-04"]

    def test_run_without_a_context_captures_once_from_the_system_clock(self, monkeypatch):
        reads: list[int] = []
        real_now = SystemClock.now

        def counting_now(self):
            reads.append(1)
            return real_now(self)

        monkeypatch.setattr(SystemClock, "now", counting_now)
        plan = _make_plan(_make_subquery("sq1"))
        router, planner = _RecordingRouter(), _RecordingPlanner(plan)
        pipeline = AgenticRAGPipeline(
            query_resolver=None, india_router=router, planner=planner,
            retrieval=_FakeRetrieval(plan), reasoner=_FakeReasoner(),
        )

        run = pipeline.run("q")

        assert len(reads) == 1
        assert run.time_context.source == "system"
        assert router.as_ofs == planner.as_ofs == [run.time_context.as_of]
