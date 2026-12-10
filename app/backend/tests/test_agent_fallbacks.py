"""Offline tests for the T20 planner deterministic fallback.

Covers the fix for the measured production bug: 11/27 real turns failed at
the planner stage with `PlannerValidationError: planner_output: invalid
JSON at line 1, column 1: Expecting value` (empty/non-JSON model output),
which propagated to an HTTP 502 with no fallback. QueryPlanner.plan() must
now degrade to a deterministic, LLM-free single-subquery plan instead of
raising, and disclose the degradation via `planner_degradations`.

Do not touch social pipeline, apply live services, or commit.
"""

from __future__ import annotations

import os
import sys

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

from rag_pipeline_updated.planner import QueryPlanner
from rag_pipeline_updated.contracts import QueryPlan


def _load_degradations_function():
    """Extract news_backend/routers/chat.py's _degradations() via AST and
    exec it in an isolated namespace, rather than importing the module.

    Several OTHER test modules in this suite (test_trusted_bm25.py,
    test_reload_index.py, test_metadata_prefilter.py, test_guardrails.py)
    install a minimal fastapi stub into sys.modules['fastapi'] so retrieval
    can be imported without the real dependency. That stub persists for the
    rest of the pytest process once installed, and it lacks APIRouter --
    `from news_backend.routers.chat import _degradations` then fails with
    `ImportError: cannot import name 'APIRouter' from 'fastapi'` whenever
    this test file runs after one of those (order-dependent, confirmed:
    passes in isolation, fails in the full suite). _degradations() has no
    real dependency on FastAPI/pydantic/guardrails/session_store -- it only
    reads result.evidence/.plan/.answer -- so extracting just its source and
    exec'ing it avoids the whole import chain and is immune to import order.
    """
    import ast

    chat_py = os.path.join(_backend_dir, "news_backend", "routers", "chat.py")
    with open(chat_py) as fh:
        source = fh.read()
    tree = ast.parse(source, filename=chat_py)
    func_node = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_degradations"
    )
    module = ast.Module(body=[func_node], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace: dict = {}
    exec(compile(module, chat_py, "exec"), namespace)
    return namespace["_degradations"]


def _assert_usable_fallback_plan(plan: QueryPlan, *, submitted_query: str) -> None:
    """Shared shape assertions: the plan must be directly consumable by
    HybridRetrievalPipeline.retrieve() (single subquery, present in
    suggested_retrieval_order, no metadata filters to accidentally narrow
    an already-degraded search)."""
    assert isinstance(plan, QueryPlan)
    assert plan.original_query == submitted_query
    assert len(plan.analysis_branches) == 1
    subqueries = plan.analysis_branches[0].subqueries
    assert len(subqueries) == 1
    sq = subqueries[0]
    assert sq.semantic_query == submitted_query
    assert sq.keyword_query == submitted_query
    assert sq.metadata_filters == {}
    assert plan.suggested_retrieval_order == (sq.id,)
    assert any(d.startswith("planner:fallback_deterministic_plan:") for d in plan.planner_degradations)


class TestPlannerFallbackOnInvalidJSON:
    def test_empty_string_response_falls_back(self):
        """The exact production failure mode: the model returns ''."""
        planner = QueryPlanner(planner_callable=lambda query, as_of: "")
        plan = planner.plan("latest protest in POK", as_of="2026-08-05")
        _assert_usable_fallback_plan(plan, submitted_query="latest protest in POK")
        assert "PlannerValidationError" in plan.planner_degradations[0]

    def test_non_json_prose_response_falls_back(self):
        planner = QueryPlanner(
            planner_callable=lambda query, as_of: "I cannot produce a plan for this query."
        )
        plan = planner.plan("developments between china and myanmar", as_of="2026-08-05")
        _assert_usable_fallback_plan(
            plan, submitted_query="developments between china and myanmar"
        )

    def test_malformed_json_falls_back(self):
        planner = QueryPlanner(planner_callable=lambda query, as_of: "{not: valid json,,,")
        plan = planner.plan("what is the repurcressions of china mynmar agreement?", as_of="2026-08-05")
        _assert_usable_fallback_plan(
            plan, submitted_query="what is the repurcressions of china mynmar agreement?"
        )


class TestPlannerFallbackOnRuntimeError:
    def test_truncation_runtime_error_falls_back(self):
        """Simulates _live_callable's truncation guard raising RuntimeError
        before any JSON parsing is attempted."""

        def _raises_truncation(query: str, as_of: str | None) -> str:
            raise RuntimeError("Yukta Query Planner response reached the 8192-token output limit")

        planner = QueryPlanner(planner_callable=_raises_truncation)
        plan = planner.plan("latest development on china mayanmar relationships", as_of="2026-08-05")
        _assert_usable_fallback_plan(
            plan, submitted_query="latest development on china mayanmar relationships"
        )
        assert "RuntimeError" in plan.planner_degradations[0]

    def test_non_string_response_runtime_error_falls_back(self):
        def _raises_non_string(query: str, as_of: str | None) -> str:
            raise RuntimeError("Yukta Query Planner returned a non-string response")

        planner = QueryPlanner(planner_callable=_raises_non_string)
        plan = planner.plan("test query", as_of="2026-08-05")
        _assert_usable_fallback_plan(plan, submitted_query="test query")


class TestPlannerFallbackOnTransportFailure:
    def test_generic_transport_exception_falls_back(self):
        """A network/timeout failure from the underlying agent call must
        degrade exactly like an invalid-JSON response, not propagate as an
        uncaught exception the caller has to separately handle."""

        def _raises_connection_error(query: str, as_of: str | None) -> str:
            raise ConnectionError("connection refused")

        planner = QueryPlanner(planner_callable=_raises_connection_error)
        plan = planner.plan("test query", as_of="2026-08-05")
        _assert_usable_fallback_plan(plan, submitted_query="test query")
        assert "ConnectionError" in plan.planner_degradations[0]

    def test_exception_message_never_exposed_in_degradation(self):
        """Only the exception TYPE NAME is recorded, never str(exc) --
        matches the existing depth-repair failure path's security
        discipline (transports/model wrappers can attach request metadata
        or credentials to their errors)."""

        def _raises_with_secret(query: str, as_of: str | None) -> str:
            raise RuntimeError("auth failed: Bearer sk-super-secret-token-12345")

        planner = QueryPlanner(planner_callable=_raises_with_secret)
        plan = planner.plan("test query", as_of="2026-08-05")
        assert "sk-super-secret-token-12345" not in plan.planner_degradations[0]
        assert "RuntimeError" in plan.planner_degradations[0]


class TestPlannerFallbackDoesNotHappenOnSuccess:
    def test_successful_parse_is_returned_unchanged_not_the_fallback(self, monkeypatch):
        """Regression guard: the try/except must not swallow a plan that
        parsed successfully. Patches `_bind_and_parse` directly rather than
        hand-crafting a full closed-schema JSON payload -- satisfying every
        unrelated business rule in contracts.py (lens allocation cardinality,
        exactly-one-India-lens, etc.) is a different test's job; this test's
        job is only to prove the try/except doesn't fire on the success path."""
        from rag_pipeline_updated.contracts import (
            AnalysisBranch as _AB,
            CentralScenario as _CS,
            IndiaRelevance as _IR,
            Subquery as _SQ,
        )

        sentinel_plan = QueryPlan(
            original_query="test query",
            normalized_query="test query",
            as_of="2026-08-05",
            query_type=("explanatory",),
            interpreted_objective={},
            ambiguities=(),
            time_scope={},
            principal_actors=(),
            secondary_actors=(),
            lens_allocation=(),
            india_relevance=_IR(level=0, reason="n/a", treatment="none"),
            central_scenario=_CS(
                core_event_or_relationship="test",
                direct_effects=(), reciprocal_effects=(), key_mechanisms=(), uncertainties=(),
            ),
            analysis_branches=(
                _AB(branch="b1", importance="CRITICAL", subqueries=(
                    _SQ(id="sq1", question="q", semantic_query="q", keyword_query="q",
                        entities_and_aliases=(), date_range="", metadata_filters={},
                        priority="CRITICAL", dependencies=(), purpose="p",
                        expected_evidence=(), relevance_to_original_query="r"),
                )),
            ),
            scenario_matrix=(),
            critical_facts_to_establish=(),
            competing_interpretations_to_test=(),
            future_indicators=(),
            suggested_retrieval_order=("sq1",),
        )
        monkeypatch.setattr(
            QueryPlanner,
            "_bind_and_parse",
            staticmethod(lambda raw_plan, **kwargs: (sentinel_plan, raw_plan)),
        )
        planner = QueryPlanner(planner_callable=lambda query, as_of: "irrelevant, patched out")
        plan = planner.plan("test query", as_of="2026-08-05")
        assert plan.planner_degradations == ()
        assert plan.analysis_branches[0].branch == "b1"
        assert plan is sentinel_plan or (
            plan.original_query == sentinel_plan.original_query
            and plan.analysis_branches == sentinel_plan.analysis_branches
        )


class TestPlannerFallbackRetrievalDegradationSurfacing:
    """planner_degradations must reach EvidencePack.degradations, otherwise
    the fallback fires silently and nothing discloses the answer was built
    from a degraded plan (reasoning.py forces a stated limitation whenever
    evidence.degradations is non-empty -- this is what makes that trigger)."""

    def test_planner_degradations_are_merged_into_evidence_degradations(self):
        import inspect

        from rag_pipeline_updated import retrieval as retrieval_mod

        source = inspect.getsource(retrieval_mod.HybridRetrievalPipeline.retrieve)
        assert "plan.planner_degradations" in source, (
            "HybridRetrievalPipeline.retrieve() must fold plan.planner_degradations "
            "into the EvidencePack degradations list"
        )


class TestChatDegradationsDedup:
    """Regression test for a real duplicate found in a live smoke test: once
    retrieval.py folds plan.planner_degradations into
    EvidencePack.degradations, news_backend/routers/chat.py's _degradations()
    -- which ALSO independently reads result.plan.planner_degradations --
    reports the same string twice in the API response. _degradations() must
    dedupe while preserving first-seen order, keeping BOTH reads (the
    evidence-level one is required for reasoning.py's forced-limitation
    check; the plan-level one is required for a planner degradation that
    occurs with no evidence at all)."""

    def test_degradation_present_in_both_evidence_and_plan_is_reported_once(self):
        from types import SimpleNamespace

        _degradations = _load_degradations_function()

        shared = "planner:fallback_deterministic_plan:PlannerValidationError"
        result = SimpleNamespace(
            evidence=SimpleNamespace(degradations=(shared, "fallback-1:trusted:ExternalServiceError")),
            plan=SimpleNamespace(planner_degradations=(shared,)),
            answer=SimpleNamespace(specialist_degradations=()),
        )
        out = _degradations(result)
        assert out.count(shared) == 1, f"expected exactly one occurrence of {shared!r}, got {out}"
        assert "fallback-1:trusted:ExternalServiceError" in out

    def test_plan_only_degradation_still_surfaces_when_evidence_is_none(self):
        from types import SimpleNamespace

        _degradations = _load_degradations_function()

        result = SimpleNamespace(
            evidence=None,
            plan=SimpleNamespace(planner_degradations=("planner:fallback_deterministic_plan:RuntimeError",)),
            answer=None,
        )
        out = _degradations(result)
        assert out == ["planner:fallback_deterministic_plan:RuntimeError"]

    def test_no_degradations_yields_empty_list(self):
        from types import SimpleNamespace

        _degradations = _load_degradations_function()

        result = SimpleNamespace(
            evidence=SimpleNamespace(degradations=()),
            plan=SimpleNamespace(planner_degradations=()),
            answer=SimpleNamespace(specialist_degradations=()),
        )
        assert _degradations(result) == []
