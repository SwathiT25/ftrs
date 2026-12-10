"""T45 coverage: skip unused retrieval/memory-selector embeddings.

Two independent claims, verified separately (they are genuinely different
code paths, not one knob):

1. Retrieval-side: ``HybridRetrievalPipeline._embed_subqueries`` (retrieval.py)
   already short-circuits to zero embedding HTTP calls when
   ``RetrievalConfig.vector_search_enabled`` is False -- this was already true
   before T45 (the source doc's stated premise, "embeddings computed and
   discarded," is false for this tree); this file adds the verification test
   that was missing, proving it with a spy embedder through the real
   ``retrieve()`` call rather than trusting the source read alone.

2. Memory-selector-side: ``build_pipeline_from_config`` (app_support.py)
   previously always wired the same live embedder into
   ``AgenticRAGPipeline.memory_embedder`` regardless of
   ``vector_search_enabled`` -- memory_selector.py's capsule-selection
   embedding call is a genuinely different code path (conversation-history
   embedding, not subquery embedding) with no independent on/off knob before
   this ticket. ``AppConfig.memory_selector_embedding_enabled`` (env:
   ``RAG_MEMORY_SELECTOR_EMBEDDING_ENABLED``, default True) is the new,
   independent gate this file proves.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from rag_pipeline_updated.app_support import AppConfig, build_pipeline_from_config
from rag_pipeline_updated.contracts import AnalysisBranch, QueryPlan, Subquery
from rag_pipeline_updated.retrieval import (
    HybridRetrievalPipeline,
    RetrievalConfig,
    SearchHit,
    SubquerySearchResult,
)


def _mock_backend(batch_method):
    spec = ["batch_hybrid_search", "maybe_clear_knn_cache", "is_production_backend"]
    backend = MagicMock(spec=spec)
    backend.batch_hybrid_search = batch_method
    backend.maybe_clear_knn_cache = lambda **kw: (0, False, False, False, False, "disabled")
    backend.is_production_backend = True
    return backend


def _hit(article_id: int) -> SearchHit:
    chunk_id = f"scraped_articles-{article_id}-0000"
    return SearchHit(
        doc_id=chunk_id, chunk_id=chunk_id, article_id=article_id,
        sourceurl=f"http://example.com/{article_id}", content_hash=f"hash-{article_id}",
        source_domain="example.com", chunk_number=0, chunk_count=1,
        heading=f"Article {article_id}", chunk_text="text", score=1.0,
        source={}, source_table="scraped_articles",
    )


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


# ===================================================================== #
# 1. Retrieval-side: zero embedding calls when vector search is disabled
# ===================================================================== #


class TestRetrievalEmbeddingSkip:
    def test_zero_embedding_calls_when_vector_search_disabled(self):
        embedder = MagicMock()
        hits = (_hit(1),)

        def _batch(requests):
            return [
                SubquerySearchResult(subquery_id=r.subquery_id, bm25_hits=hits)
                for r in requests
            ]

        backend = _mock_backend(_batch)
        config = RetrievalConfig(vector_search_enabled=False)
        pipeline = HybridRetrievalPipeline(embedder=embedder, backend=backend, config=config)
        plan = _make_plan(_make_subquery("sq1"))

        pack = pipeline.retrieve(plan)

        embedder.embed.assert_not_called()
        assert pack.metrics.embedding_requests == 0

    def test_control_embedding_is_called_when_vector_search_enabled(self):
        """Control case: proves the test above isn't vacuously true because
        the embedder is never reachable at all through this harness."""
        embedder = MagicMock()
        embedder.embed.side_effect = lambda texts: [[0.1] * 1024 for _ in texts]
        hits = (_hit(1),)

        def _batch(requests):
            return [
                SubquerySearchResult(subquery_id=r.subquery_id, bm25_hits=hits)
                for r in requests
            ]

        backend = _mock_backend(_batch)
        config = RetrievalConfig(vector_search_enabled=True, vector_dimension=1024)
        pipeline = HybridRetrievalPipeline(embedder=embedder, backend=backend, config=config)
        plan = _make_plan(_make_subquery("sq1"))

        pack = pipeline.retrieve(plan)

        embedder.embed.assert_called_once()
        assert pack.metrics.embedding_requests == 1


# ===================================================================== #
# 2. Memory-selector-side: independent gate
# ===================================================================== #


def _config(**overrides) -> AppConfig:
    return AppConfig(**overrides)


class TestMemorySelectorEmbeddingWiring:
    """Wiring-level checks: what build_pipeline_from_config sets on the
    pipeline object. NOT sufficient on their own to prove the flag actually
    stops an embedding call -- see TestMemorySelectorEmbeddingBehavior below
    for that (review #033 finding 2: a wired-but-unused flag would pass every
    test in this class)."""

    def test_default_unchanged_memory_embedder_present(self):
        """Sanity: no config passed at all -- today's default behavior, byte
        for byte, must be unaffected by this ticket."""
        pipeline = build_pipeline_from_config(_config())
        assert pipeline.memory_embedder is not None
        assert pipeline.memory_selector_embedding_enabled is True

    def test_disabling_memory_selector_flag_is_reflected_on_the_pipeline(self):
        """memory_embedder itself stays set (review #033 finding 1: nulling
        it alone doesn't work, since run_rag_timed's resolution falls back to
        retrieval.embedder) -- memory_selector_embedding_enabled is the flag
        that must flip."""
        pipeline = build_pipeline_from_config(
            _config(memory_selector_embedding_enabled=False)
        )
        assert pipeline.memory_embedder is not None
        assert pipeline.memory_selector_embedding_enabled is False

    def test_vector_search_disabled_alone_does_not_touch_the_flag(self):
        """The one real gap T45 identifies: RAG_VECTOR_SEARCH_ENABLED=false
        alone must NOT disable memory-selector embedding -- that requires the
        new, independent RAG_MEMORY_SELECTOR_EMBEDDING_ENABLED flag."""
        pipeline = build_pipeline_from_config(_config(vector_search_enabled=False))
        assert pipeline.memory_selector_embedding_enabled is True

    def test_both_flags_disabled_together(self):
        pipeline = build_pipeline_from_config(
            _config(vector_search_enabled=False, memory_selector_embedding_enabled=False)
        )
        assert pipeline.memory_selector_embedding_enabled is False
        assert pipeline.retrieval.config.vector_search_enabled is False


# ===================================================================== #
# 3. Memory-selector-side: behavior, through the actual live call path
# ===================================================================== #


class _FakeRetrieval:
    def __init__(self, embedder):
        self.embedder = embedder


class _FakePipeline:
    """Minimal ``_PipelineLike``-conforming double for run_rag_timed
    (app_support.py) -- deliberately has no query_resolver/india_router/
    planner/reasoner, so the run fails at the india_relevance stage (each
    stage there is independently try/except-wrapped) right after the
    memory-selector step this test actually cares about."""

    def __init__(self, *, memory_embedder, memory_selector_embedding_enabled, retrieval_embedder=None):
        self.query_resolver = None
        self.memory_embedder = memory_embedder
        self.memory_selector_embedding_enabled = memory_selector_embedding_enabled
        self.retrieval = _FakeRetrieval(retrieval_embedder)


def _one_turn_memory():
    from rag_pipeline_updated.memory_capsule import TurnCapsule

    return [TurnCapsule(turn_id="T1", submitted_query="earlier question", resolved_query="earlier question")]


class TestMemorySelectorEmbeddingBehavior:
    def test_flag_disabled_means_embedder_never_called(self):
        from rag_pipeline_updated.app_support import run_rag_timed

        spy = MagicMock()
        pipeline = _FakePipeline(memory_embedder=spy, memory_selector_embedding_enabled=False)

        run_rag_timed(pipeline, "what about the earlier question", memory=_one_turn_memory())

        spy.embed.assert_not_called()

    def test_flag_enabled_means_embedder_is_called(self):
        """Control: proves the test above isn't vacuous -- with the flag on,
        the same harness genuinely reaches and calls the embedder."""
        from rag_pipeline_updated.app_support import run_rag_timed

        spy = MagicMock()
        spy.embed.side_effect = lambda texts: [[0.1] * 8 for _ in texts]
        pipeline = _FakePipeline(memory_embedder=spy, memory_selector_embedding_enabled=True)

        run_rag_timed(pipeline, "what about the earlier question", memory=_one_turn_memory())

        spy.embed.assert_called_once()

    def test_flag_true_falls_back_to_retrieval_embedder_when_memory_embedder_unset(self):
        """Preserves pre-T45 behavior: a pipeline that never set
        memory_embedder explicitly still gets memory-selector embedding via
        retrieval.embedder, as long as the flag itself isn't False."""
        from rag_pipeline_updated.app_support import run_rag_timed

        spy = MagicMock()
        spy.embed.side_effect = lambda texts: [[0.1] * 8 for _ in texts]
        pipeline = _FakePipeline(
            memory_embedder=None, memory_selector_embedding_enabled=True, retrieval_embedder=spy,
        )

        run_rag_timed(pipeline, "what about the earlier question", memory=_one_turn_memory())

        spy.embed.assert_called_once()
