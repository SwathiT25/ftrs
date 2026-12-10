"""T43 coverage: turn-level tracing (offline half only).

Two things this file proves, matching T43's plan.md DONE WHEN (offline half):

1. `news_backend/routers/chat.py`'s `_turn_span_attributes()` -- the pure,
   AST-extracted helper that decides what rag.*/app.* attributes a chat.turn
   root span gets -- returns the right shape for every TimedRunResult outcome
   (guardrail short-circuit / no result at all, a stage failure before the
   planner ran, and a full success), extracted the same way
   test_agent_fallbacks.py already extracts _degradations() (see that file's
   docstring for exactly why: a fastapi stub other test modules install into
   sys.modules persists for the rest of the pytest process and lacks
   APIRouter, so importing chat.py directly is order-dependent and fails).

2. `rag_pipeline_updated/retrieval.py`'s `HybridRetrievalPipeline.retrieve()`
   emits the 8 documented substep spans (filter_sanitization, embedding,
   metadata_prefilter, opensearch_msearch, fusion, reranking,
   global_selection, adjacency) with their few observability attributes,
   verified with a real OpenTelemetry SDK TracerProvider/InMemorySpanExporter
   monkeypatched onto retrieval.py's module-level `_tracer` -- never the
   global process-wide `trace.set_tracer_provider()` (that can only be set
   once per process and pytest runs every test file in one process;
   monkeypatching the module attribute is fully test-isolated and
   auto-restored).

"Tracing disabled is byte-identical" is directly proven by
`test_output_identical_with_and_without_tracing_active` below (same plan
through the same pipeline construction, compared with `_tracer` at its real
no-op default vs. a real SDK tracer). It is *also* implicitly reinforced by
every one of this suite's other ~700 tests, which already call `retrieve()`
with `_tracer` at that same no-op default and already assert exact
`EvidencePack`/`SearchHit`/degradation-string values -- that pre-existing,
unchanged pass rate (713 passed / 1 known unrelated failure, now with T43's
edits) is corroborating evidence, not the sole proof.

Do not touch social pipeline, apply live services, or commit.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from dataclasses import replace
from unittest.mock import MagicMock

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

import pytest

from rag_pipeline_updated.app_support import StageTimings, TimedRunResult
from rag_pipeline_updated.contracts import AnalysisBranch, QueryPlan, Subquery
from rag_pipeline_updated.reasoning import AnswerDraft, CitedAnswer, SpecialistMemo
from rag_pipeline_updated.retrieval import (
    EvidenceChunk,
    EvidencePack,
    HybridRetrievalPipeline,
    RetrievalConfig,
    SearchHit,
    SubquerySearchResult,
)


def _chat_function_body_lines() -> list[str]:
    """Return chat.py's chat() function body as a list of source lines.

    Source-text analysis (never imports chat.py -- see this module's own
    docstring), mirroring tests/test_api_shapes.py's read_source() precedent.
    Sliced from the "async def chat(" line to the next top-level (column-0)
    "@router" decorator, so it covers exactly one function.
    """
    chat_py = os.path.join(_backend_dir, "news_backend", "routers", "chat.py")
    with open(chat_py) as fh:
        lines = fh.readlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("async def chat("))
    end = next(
        i for i, line in enumerate(lines)
        if i > start and line.startswith("@router")
    )
    return lines[start:end]


def _load_chat_functions():
    """Extract chat.py's _degradations() and _turn_span_attributes() via AST.

    _turn_span_attributes() calls _degradations() internally, so both must be
    exec'd into the same namespace. Neither has a real dependency on FastAPI/
    pydantic/guardrails/session_store/OpenTelemetry -- see this module's own
    docstring, and test_agent_fallbacks.py's _load_degradations_function()
    docstring, for exactly why this avoids importing chat.py directly.
    """
    import ast

    chat_py = os.path.join(_backend_dir, "news_backend", "routers", "chat.py")
    with open(chat_py) as fh:
        source = fh.read()
    tree = ast.parse(source, filename=chat_py)
    wanted = {"_degradations", "_turn_span_attributes"}
    nodes = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in wanted
    ]
    assert {node.name for node in nodes} == wanted
    module = ast.Module(body=nodes, type_ignores=[])
    ast.fix_missing_locations(module)
    namespace: dict = {}
    exec(compile(module, chat_py, "exec"), namespace)
    return namespace["_turn_span_attributes"]


# ===================================================================== #
# Shared fixtures (mirrors test_adjacent_expansion_gating.py's style)
# ===================================================================== #


def _make_subquery(subquery_id: str = "sq1") -> Subquery:
    return Subquery(
        id=subquery_id,
        question=f"What about {subquery_id}?",
        semantic_query=f"semantic {subquery_id}",
        keyword_query=f"keyword {subquery_id}",
        entities_and_aliases=(),
        date_range="2024-01-01",
        metadata_filters={},
        priority="MEDIUM",
        dependencies=(),
        purpose="test",
        expected_evidence=(),
        relevance_to_original_query="relevant",
    )


def _make_plan(*subqueries: Subquery, query_type=("analysis",)) -> QueryPlan:
    branch = AnalysisBranch(branch="test", importance="MEDIUM", subqueries=tuple(subqueries))
    return QueryPlan(
        original_query="Test",
        normalized_query="test",
        as_of="2026-01-01",
        query_type=query_type,
        interpreted_objective={},
        ambiguities=(),
        time_scope={"as_of": "2026-01-01"},
        principal_actors=(),
        secondary_actors=(),
        lens_allocation=(
            type("L", (), {
                "lens": "India", "relevance_level": 3,
                "approximate_weight": "20-40%", "reason": "test",
            })(),
        ),
        india_relevance=type("IR", (), {
            "level": 3, "reason": "test", "treatment": "test",
        })(),
        central_scenario=type("CS", (), {
            "core_event_or_relationship": "test",
            "direct_effects": (), "reciprocal_effects": (),
            "key_mechanisms": (), "uncertainties": (),
        })(),
        analysis_branches=(branch,),
        scenario_matrix=(),
        critical_facts_to_establish=(),
        competing_interpretations_to_test=(),
        future_indicators=(),
        suggested_retrieval_order=tuple(sq.id for sq in subqueries),
    )


def _chunk_hit(article_id: int, chunk_number: int = 0) -> SearchHit:
    chunk_id = f"scraped_articles-{article_id}-{chunk_number:04d}"
    return SearchHit(
        doc_id=chunk_id,
        chunk_id=chunk_id,
        article_id=article_id,
        sourceurl=f"http://example.com/{article_id}",
        content_hash=f"hash-{article_id}-{chunk_number}",
        source_domain="example.com",
        chunk_number=chunk_number,
        chunk_count=1,
        heading=f"Article {article_id}",
        chunk_text=f"Content for article {article_id}",
        score=1.0,
        source={},
        source_table="scraped_articles",
    )


def _empty_pack(plan: QueryPlan) -> EvidencePack:
    return EvidencePack(query_plan=plan, subquery_results=(), seeds=(), chunks=(), degradations=())


# ===================================================================== #
# 1. _turn_span_attributes()
# ===================================================================== #


class TestTurnSpanAttributes:
    def test_none_result_returns_empty_dict(self):
        _turn_span_attributes = _load_chat_functions()
        assert _turn_span_attributes(None) == {}

    def test_result_with_no_plan_returns_empty_dict(self):
        """A stage failure before the planner ran (query_resolution/
        india_relevance) leaves result.plan as None -- a chat.turn span with
        no rag.* attributes there is correct, not a bug."""
        _turn_span_attributes = _load_chat_functions()
        result = TimedRunResult(ok=False, plan=None, evidence=None, answer=None, timings=StageTimings())
        assert _turn_span_attributes(result) == {}

    def test_full_success_result_has_all_documented_attributes(self):
        _turn_span_attributes = _load_chat_functions()
        sq = _make_subquery("sq1")
        plan = _make_plan(sq, query_type=("analysis", "explanatory"))
        hit = _chunk_hit(186)
        pack = EvidencePack(
            query_plan=plan,
            subquery_results=(),
            seeds=(),
            chunks=(EvidenceChunk(hit=hit, context_role="primary", seed_chunk_ids=(hit.chunk_id,), subquery_ids=("sq1",), seed_rank=1),),
            degradations=("some:degradation",),
        )
        draft = AnswerDraft(answer_markdown="x", citations=(), limitations=(), covered_subqueries=("sq1",), unsupported_subqueries=())
        memo = SpecialistMemo(specialist="facts_timeline", analysis="x", covered_subqueries=("sq1",), evidence_doc_ids=(hit.doc_id,), uncertainties=(), cross_branch_implications=())
        answer = CitedAnswer(
            text="x", draft=draft, evidence_doc_ids=(hit.doc_id,), specialist_memos=(memo,),
            specialist_routing={
                "profile": "strategic", "profile_source": "validated_query_type",
                "mode": "specialists", "reason": "mandatory_branch_routing",
                "subquery_lenses": {"sq1": ["facts_timeline"]},
                "skipped_specialist_calls": 0,
            },
        )
        result = TimedRunResult(
            ok=True, plan=plan, evidence=pack, answer=answer, timings=StageTimings(),
            is_follow_up=True,
        )

        attrs = _turn_span_attributes(result)

        assert attrs["rag.query_type"] == "analysis,explanatory"
        assert attrs["rag.india_level"] == 3
        assert attrs["rag.branch_count"] == 1
        assert attrs["rag.subquery_count"] == 1
        assert attrs["rag.is_follow_up"] is True
        assert attrs["rag.degradation_count"] == 1
        assert attrs["rag.evidence_seed_count"] == 0
        assert attrs["rag.vector_search_enabled"] is True  # RetrievalMetrics default
        assert attrs["rag.specialist_count"] == 1
        assert attrs["rag.specialist_routing_profile"] == "strategic"
        assert attrs["rag.specialist_routing_profile_source"] == "validated_query_type"
        assert attrs["rag.specialist_routing_mode"] == "specialists"
        assert attrs["rag.specialist_routing_reason"] == "mandatory_branch_routing"
        assert attrs["rag.specialist_routing_selected_lenses"] == "{'sq1': ['facts_timeline']}"
        assert attrs["rag.specialist_routing_skipped_calls"] == 0

    def test_evidence_without_answer_omits_specialist_count(self):
        """A reasoning-stage failure: evidence exists (retrieval succeeded)
        but answer is None -- rag.specialist_count must not be fabricated."""
        _turn_span_attributes = _load_chat_functions()
        sq = _make_subquery("sq1")
        plan = _make_plan(sq)
        pack = _empty_pack(plan)
        result = TimedRunResult(ok=False, plan=plan, evidence=pack, answer=None, timings=StageTimings())

        attrs = _turn_span_attributes(result)

        assert "rag.specialist_count" not in attrs
        assert attrs["rag.evidence_seed_count"] == 0
        assert attrs["rag.branch_count"] == 1

    def test_plan_profile_absent_on_v2_turn(self):
        """T49: TimedRunResult.plan_profile defaults to None on every v2
        turn (determine_plan_profile is never called for the legacy
        path) -- a v2 chat.turn span stays exactly as attribute-free on
        this point as before T49 landed."""
        _turn_span_attributes = _load_chat_functions()
        sq = _make_subquery("sq1")
        plan = _make_plan(sq)
        pack = _empty_pack(plan)
        result = TimedRunResult(ok=True, plan=plan, evidence=pack, answer=None, timings=StageTimings())

        attrs = _turn_span_attributes(result)

        assert "rag.plan_profile" not in attrs

    def test_plan_profile_present_on_v3_turn(self):
        """T49: rag.plan_profile is emitted only when TimedRunResult.
        plan_profile was actually set (the v3 path, via run_rag_timed's
        own determine_plan_profile(plan.query_type) recomputation)."""
        _turn_span_attributes = _load_chat_functions()
        sq = _make_subquery("sq1")
        plan = _make_plan(sq)
        pack = _empty_pack(plan)
        result = TimedRunResult(
            ok=True, plan=plan, evidence=pack, answer=None, timings=StageTimings(),
            plan_profile="strategic",
        )

        attrs = _turn_span_attributes(result)

        assert attrs["rag.plan_profile"] == "strategic"


class TestChatTurnSpanWiring:
    """Source-level verification that chat() actually opens the span and sets
    app.session_id/app.turn_id on it at every exit path -- not just that
    _turn_span_attributes() computes the right dict in isolation (that's
    TestTurnSpanAttributes above). Never imports chat.py (see module
    docstring); this mirrors tests/test_api_shapes.py's read_source()
    approach but verifies ORDER via line numbers, not just substring
    presence, because "app.turn_id set before this particular return" is
    exactly the kind of thing a large re-indent could silently drop."""

    def test_session_id_set_once_immediately_inside_the_span(self):
        lines = _chat_function_body_lines()
        with_idx = next(i for i, line in enumerate(lines) if "start_as_current_span(\"chat.turn\")" in line)
        session_id_idxs = [i for i, line in enumerate(lines) if 'set_attribute("app.session_id"' in line]
        assert len(session_id_idxs) == 1
        # Set on the line immediately after the `with` opens (allow the `as
        # turn_span:` line itself to be the same statement -- i.e. the very
        # next line), not buried somewhere later.
        assert session_id_idxs[0] == with_idx + 1

    def test_active_response_exposes_additive_routing_diagnostics(self):
        source = Path(__file__).resolve().parents[1] / "news_backend" / "routers" / "chat.py"
        schema = Path(__file__).resolve().parents[1] / "news_backend" / "schemas" / "chat.py"
        assert "routing_diagnostics=dict(result.answer.specialist_routing)" in source.read_text()
        assert "routing_diagnostics: dict[str, Any]" in schema.read_text()

    def test_every_exit_path_sets_turn_id_before_returning_or_raising(self):
        lines = _chat_function_body_lines()

        turn_id_assignment_idxs = [
            i for i, line in enumerate(lines)
            if "turn_id = await asyncio.to_thread(" in line
        ]
        turn_id_span_set_idxs = [
            i for i, line in enumerate(lines)
            if 'set_attribute("app.turn_id", turn_id)' in line
        ]
        exit_idxs = [
            i for i, line in enumerate(lines)
            if line.strip().startswith("return ChatResponse(")
            or line.strip().startswith("raise HTTPException(")
        ]
        # 4 known exit paths that persist a turn: guardrail-general,
        # guardrail-refusal, the 502 pipeline-failure raise, and the final
        # success return. The 500 pipeline-init-failure raise is NOT one of
        # these -- no turn_id exists yet at that point (record_failure there
        # is called with turn_id unavailable at the call site), so it must
        # be excluded or this test would demand something impossible.
        pipeline_init_failure_idx = next(
            i for i, line in enumerate(lines)
            if "pipeline_initialization_failed" in line
        )
        exit_idxs = [
            i for i in exit_idxs
            if not any(abs(i - j) <= 3 for j in [pipeline_init_failure_idx])
        ]

        assert len(turn_id_assignment_idxs) == 4, turn_id_assignment_idxs
        assert len(turn_id_span_set_idxs) == 4, turn_id_span_set_idxs
        assert len(exit_idxs) == 4, exit_idxs

        for assign_idx, set_idx, exit_idx in zip(
            turn_id_assignment_idxs, turn_id_span_set_idxs, exit_idxs
        ):
            assert assign_idx < set_idx < exit_idx, (
                f"expected turn_id assignment (line {assign_idx}) < "
                f"app.turn_id set (line {set_idx}) < exit (line {exit_idx})"
            )


# ===================================================================== #
# 2. Retrieval substep spans
# ===================================================================== #


def _mock_backend(batch_method):
    spec = ["batch_hybrid_search", "maybe_clear_knn_cache", "is_production_backend"]
    backend = MagicMock(spec=spec)
    backend.batch_hybrid_search = batch_method
    backend.maybe_clear_knn_cache = lambda **kw: (0, False, False, False, False, "disabled")
    backend.is_production_backend = True
    return backend


def _make_pipeline(backend, *, config=None):
    config = config or RetrievalConfig(vector_search_enabled=False)
    embedder = MagicMock()
    embedder.embed.side_effect = lambda texts: [[0.1] * config.vector_dimension for _ in texts]
    return HybridRetrievalPipeline(embedder=embedder, backend=backend, config=config)


class TestRetrievalSubstepSpans:
    def test_all_eight_substep_spans_emitted_with_expected_names(self, monkeypatch):
        otel_sdk_trace = pytest.importorskip("opentelemetry.sdk.trace")
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        import rag_pipeline_updated.retrieval as retrieval_mod

        exporter = InMemorySpanExporter()
        provider = otel_sdk_trace.TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        monkeypatch.setattr(retrieval_mod, "_tracer", provider.get_tracer("test"))

        hits = (_chunk_hit(1), _chunk_hit(2))

        def _batch(requests):
            return [
                SubquerySearchResult(subquery_id=r.subquery_id, bm25_hits=hits)
                for r in requests
            ]

        backend = _mock_backend(_batch)
        pipeline = _make_pipeline(backend)
        plan = _make_plan(_make_subquery("sq1"))

        pack = pipeline.retrieve(plan)

        assert len(pack.seeds) == 2  # sanity: retrieval still behaves normally

        span_names = [span.name for span in exporter.get_finished_spans()]
        expected = {
            "retrieval.filter_sanitization",
            "retrieval.embedding",
            "retrieval.metadata_prefilter",
            "retrieval.opensearch_msearch",
            "retrieval.fusion",
            "retrieval.reranking",
            "retrieval.global_selection",
            # A separate span from global_selection (review finding 026/028
            # #1): adjacency_s is its own RetrievalMetrics field and its own
            # network round trip on chunk grain, so folding it into selection
            # would misattribute its latency.
            "retrieval.adjacency",
        }
        assert expected.issubset(set(span_names)), span_names

    def test_substep_spans_nest_under_the_caller_s_active_span(self, monkeypatch):
        """Regression guard for exactly the failure mode 071ee85 had to fix
        for the specialist threads: retrieve() is called through
        asyncio.to_thread in production, which copies contextvars, so a span
        active in the caller must remain the parent of every substep span.
        Proven here directly (not inferred) by opening an outer span from the
        same provider/tracer before calling retrieve()."""
        otel_sdk_trace = pytest.importorskip("opentelemetry.sdk.trace")
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        import rag_pipeline_updated.retrieval as retrieval_mod

        exporter = InMemorySpanExporter()
        provider = otel_sdk_trace.TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        tracer = provider.get_tracer("test")
        monkeypatch.setattr(retrieval_mod, "_tracer", tracer)

        hits = (_chunk_hit(1),)

        def _batch(requests):
            return [
                SubquerySearchResult(subquery_id=r.subquery_id, bm25_hits=hits)
                for r in requests
            ]

        backend = _mock_backend(_batch)
        pipeline = _make_pipeline(backend)
        plan = _make_plan(_make_subquery("sq1"))

        with tracer.start_as_current_span("outer.turn") as outer_span:
            outer_span_id = outer_span.get_span_context().span_id
            pipeline.retrieve(plan)

        substep_spans = [
            span for span in exporter.get_finished_spans()
            if span.name.startswith("retrieval.")
        ]
        assert len(substep_spans) == 8
        for span in substep_spans:
            assert span.parent is not None, span.name
            assert span.parent.span_id == outer_span_id, (
                f"{span.name} did not nest under the caller's active span"
            )

    def test_opensearch_span_has_request_count_attribute(self, monkeypatch):
        otel_sdk_trace = pytest.importorskip("opentelemetry.sdk.trace")
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        import rag_pipeline_updated.retrieval as retrieval_mod

        exporter = InMemorySpanExporter()
        provider = otel_sdk_trace.TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        monkeypatch.setattr(retrieval_mod, "_tracer", provider.get_tracer("test"))

        hits = (_chunk_hit(1),)

        def _batch(requests):
            return [
                SubquerySearchResult(subquery_id=r.subquery_id, bm25_hits=hits)
                for r in requests
            ]

        backend = _mock_backend(_batch)
        pipeline = _make_pipeline(backend)
        plan = _make_plan(_make_subquery("sq1"))

        pipeline.retrieve(plan)

        opensearch_span = next(
            span for span in exporter.get_finished_spans()
            if span.name == "retrieval.opensearch_msearch"
        )
        assert opensearch_span.attributes["rag.opensearch_requests"] == 1
        assert opensearch_span.attributes["rag.used_batch_fallback"] is False

    def test_adjacency_span_has_mget_request_count_attribute(self, monkeypatch):
        """Review #029 finding 2 / #030 finding 2: the enabled branch (self.
        profile.adjacent_expansion_enabled, the default CHUNK_GRAIN_PROFILE)
        must actually be exercised, and the round trip itself (not just the
        precondition) must be proven -- mirrors test_adjacent_expansion_
        gating.py's test_default_profile_still_performs_mget_when_neighbor_
        exists precedent: chunk_count=1 (this module's other fixtures) never
        has a neighbour to fetch, so a plain assert on rag.mget_requests could
        pass vacuously if mget_chunks silently returned nothing. Returning the
        real neighbour hit and asserting assert_called_once() proves
        backend.mget_chunks was genuinely invoked, not just that the
        precondition (_adjacent_request_ids non-empty) held."""
        otel_sdk_trace = pytest.importorskip("opentelemetry.sdk.trace")
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        import rag_pipeline_updated.retrieval as retrieval_mod

        exporter = InMemorySpanExporter()
        provider = otel_sdk_trace.TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        monkeypatch.setattr(retrieval_mod, "_tracer", provider.get_tracer("test"))

        seed = replace(_chunk_hit(1, chunk_number=0), chunk_count=3)
        neighbor = replace(_chunk_hit(1, chunk_number=1), chunk_count=3)

        def _batch(requests):
            return [
                SubquerySearchResult(subquery_id=r.subquery_id, bm25_hits=(seed,))
                for r in requests
            ]

        spec = ["batch_hybrid_search", "maybe_clear_knn_cache", "is_production_backend", "mget_chunks"]
        backend = MagicMock(spec=spec)
        backend.batch_hybrid_search = _batch
        backend.maybe_clear_knn_cache = lambda **kw: (0, False, False, False, False, "disabled")
        backend.is_production_backend = True
        backend.mget_chunks.return_value = [neighbor]
        pipeline = _make_pipeline(backend)
        plan = _make_plan(_make_subquery("sq1"))

        pipeline.retrieve(plan)

        backend.mget_chunks.assert_called_once()
        adjacency_span = next(
            span for span in exporter.get_finished_spans()
            if span.name == "retrieval.adjacency"
        )
        assert adjacency_span.attributes["rag.mget_requests"] == 1

    def test_output_identical_with_and_without_tracing_active(self, monkeypatch):
        """Direct proof of T43's DONE WHEN wording ("tracing-disabled
        behaviour byte-identical"), not just inference from the rest of the
        suite still passing: the exact same plan through the exact same
        pipeline construction must produce an identical EvidencePack whether
        _tracer is the real module default (no SDK registered -- OpenTelemetry's
        own no-op tracer) or a real SDK tracer recording spans."""
        otel_sdk_trace = pytest.importorskip("opentelemetry.sdk.trace")
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        import rag_pipeline_updated.retrieval as retrieval_mod

        def _run():
            hits = (_chunk_hit(1), _chunk_hit(2))

            def _batch(requests):
                return [
                    SubquerySearchResult(subquery_id=r.subquery_id, bm25_hits=hits)
                    for r in requests
                ]

            backend = _mock_backend(_batch)
            pipeline = _make_pipeline(backend)
            plan = _make_plan(_make_subquery("sq1"))
            return pipeline.retrieve(plan)

        pack_untraced = _run()  # _tracer at its real module default (no-op)

        exporter = InMemorySpanExporter()
        provider = otel_sdk_trace.TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        monkeypatch.setattr(retrieval_mod, "_tracer", provider.get_tracer("test"))
        pack_traced = _run()
        assert exporter.get_finished_spans(), "sanity: tracing was actually active for the second run"

        assert pack_untraced.seeds == pack_traced.seeds
        assert pack_untraced.chunks == pack_traced.chunks
        assert pack_untraced.degradations == pack_traced.degradations
        assert pack_untraced.subquery_results == pack_traced.subquery_results
        # Compare everything except wall-clock timing fields, which
        # legitimately differ between two separate calls regardless of tracing.
        _timing_fields = {"embedding_s", "opensearch_s", "fusion_prep_s", "rerank_s", "adjacency_s", "total_s", "trusted_s", "prefilter_s"}
        untraced_metrics = {k: v for k, v in pack_untraced.metrics.to_dict().items() if k not in _timing_fields}
        traced_metrics = {k: v for k, v in pack_traced.metrics.to_dict().items() if k not in _timing_fields}
        assert untraced_metrics == traced_metrics
