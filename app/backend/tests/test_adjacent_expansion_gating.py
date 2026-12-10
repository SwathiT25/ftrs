"""T34 coverage: adjacent-chunk expansion gated on IndexGrainProfile.adjacent_expansion_enabled.

Requirements.md fixes the behaviour per grain already ("Adjacent-chunk
expansion is disabled at article grain: no _mget round trip, no degradation
string, radius forced to 0"). This file proves HybridRetrievalPipeline.retrieve()
honours that at the call site:

1. TestArticleGrainSkipsAdjacentExpansion -- at article grain (profile=
   ARTICLE_GRAIN_PROFILE), expand_adjacent_chunks/backend.mget_chunks is never
   called (zero calls), no "adjacent_expansion..." degradation string ever
   appears, and this holds even when RetrievalConfig.adjacent_radius is
   explicitly set > 0 (the profile, not the config value, is authoritative).
   Also proves seeds still surface as "primary" EvidenceChunks (not silently
   dropped) with grain-appropriate bookkeeping (empty seed_chunk_ids, since
   chunk_id is None at article grain).
2. TestChunkGrainAdjacentExpansionUnaffected -- at chunk grain (both the
   HybridRetrievalPipeline default, i.e. no profile= passed at all, and an
   explicit profile=CHUNK_GRAIN_PROFILE) the real mget round trip still fires
   exactly as before: same requested ids, same "adjacent" context_role for a
   genuinely fetched neighbor, same missing-neighbor degradation string. This
   is the byte-identical-at-chunk-grain half of T34's DONE WHEN.

Do not touch social pipeline, apply live services, or commit.
"""

from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

from rag_pipeline_updated.contracts import AnalysisBranch, QueryPlan, Subquery
from rag_pipeline_updated.index_profile import ARTICLE_GRAIN_PROFILE, CHUNK_GRAIN_PROFILE
from rag_pipeline_updated.retrieval import (
    HybridRetrievalPipeline,
    RetrievalConfig,
    SearchHit,
    SubquerySearchResult,
)


# ===================================================================== #
# Helpers (mirrors tests/test_trusted_bm25.py's fixture style)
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


def _make_minimal_plan(*subqueries: Subquery) -> QueryPlan:
    branch = AnalysisBranch(branch="test", importance="MEDIUM", subqueries=tuple(subqueries))
    return QueryPlan(
        original_query="Test",
        normalized_query="test",
        as_of="2026-01-01",
        query_type=("analysis",),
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


def _chunk_hit(
    article_id: int,
    chunk_number: int = 0,
    chunk_count: int = 1,
    source_table: str = "scraped_articles",
) -> SearchHit:
    chunk_id = f"{source_table}-{article_id}-{chunk_number:04d}"
    return SearchHit(
        doc_id=chunk_id,  # chunk grain: doc_id == chunk_id (T32)
        chunk_id=chunk_id,
        article_id=article_id,
        sourceurl=f"http://example.com/{article_id}",
        content_hash=f"hash-{article_id}-{chunk_number}",
        source_domain="example.com",
        chunk_number=chunk_number,
        chunk_count=chunk_count,
        heading=f"Article {article_id}",
        chunk_text=f"Content for article {article_id} chunk {chunk_number}",
        score=1.0,
        source={},
        source_table=source_table,
    )


def _article_hit(article_id: int, source_table: str = "scraped_articles") -> SearchHit:
    """An article-grain hit: chunk_id/chunk_number/chunk_count all None (T32)."""
    doc_id = f"{source_table}-{article_id}"
    return SearchHit(
        doc_id=doc_id,
        chunk_id=None,
        article_id=article_id,
        sourceurl=f"http://example.com/{article_id}",
        content_hash=f"hash-{article_id}",
        source_domain="example.com",
        chunk_number=None,
        chunk_count=None,
        heading=f"Article {article_id}",
        chunk_text=f"Full article content for {article_id}",
        score=1.0,
        source={},
        source_table=source_table,
    )


def _mock_backend(batch_method):
    """A batch-capable backend whose mget_chunks call count is observable.

    mget_chunks is included in the mock's spec (unlike test_trusted_bm25.py's
    _mock_batch_backend, which omits it entirely -- omitting it there works
    only because every fixture there uses chunk_count=1, so the neighbor
    range always collapses to the seed itself and mget_chunks is never
    reached). Here we need to *assert* on the call count, including the
    positive case where chunk_count > 1 genuinely calls it, so it must be a
    real observable mock attribute in both the article- and chunk-grain
    scenarios.
    """
    spec = ["batch_hybrid_search", "maybe_clear_knn_cache", "is_production_backend", "mget_chunks"]
    backend = MagicMock(spec=spec)
    backend.batch_hybrid_search = batch_method
    backend.maybe_clear_knn_cache = lambda **kw: (0, False, False, False, False, "disabled")
    backend.is_production_backend = True
    return backend


def _make_pipeline(backend, *, profile=None, config=None):
    config = config or RetrievalConfig()
    embedder = MagicMock()
    embedder.embed.side_effect = lambda texts: [
        [0.1] * config.vector_dimension for _ in texts
    ]
    kwargs = dict(embedder=embedder, backend=backend, config=config)
    if profile is not None:
        kwargs["profile"] = profile
    return HybridRetrievalPipeline(**kwargs)


# ===================================================================== #
# 1. Article grain: adjacent expansion skipped entirely
# ===================================================================== #


class TestArticleGrainSkipsAdjacentExpansion:
    def test_zero_mget_calls_and_no_degradation_string(self):
        hits = (_article_hit(1), _article_hit(2))

        def _batch(requests):
            return [
                SubquerySearchResult(subquery_id=r.subquery_id, bm25_hits=hits)
                for r in requests
            ]

        backend = _mock_backend(_batch)
        pipeline = _make_pipeline(backend, profile=ARTICLE_GRAIN_PROFILE)
        plan = _make_minimal_plan(_make_subquery("sq1"))

        pack = pipeline.retrieve(plan)

        backend.mget_chunks.assert_not_called()
        assert pack.metrics.mget_requests == 0
        assert not any(d.startswith("adjacent_expansion") for d in pack.degradations)

    def test_ignores_configured_radius(self):
        """The profile, not RetrievalConfig.adjacent_radius, is authoritative.

        Even with a nonzero configured radius, article grain must still issue
        zero mget calls -- proving the gate is not simply "radius happens to
        be 0 today" but an actual profile-driven skip.
        """
        hits = (_article_hit(1),)

        def _batch(requests):
            return [
                SubquerySearchResult(subquery_id=r.subquery_id, bm25_hits=hits)
                for r in requests
            ]

        backend = _mock_backend(_batch)
        config = RetrievalConfig(adjacent_radius=2)
        pipeline = _make_pipeline(backend, profile=ARTICLE_GRAIN_PROFILE, config=config)
        plan = _make_minimal_plan(_make_subquery("sq1"))

        # Article-grain hits have chunk_number=None; calling the real
        # expand_adjacent_chunks path at all (even with radius forced to 0)
        # would raise TypeError inside _expected_adjacent_ids's
        # `seed.chunk_number - radius`. A clean, non-raising retrieve() here
        # is itself proof the gate short-circuits before that call.
        pack = pipeline.retrieve(plan)

        backend.mget_chunks.assert_not_called()
        assert pack.metrics.mget_requests == 0
        assert not any(d.startswith("adjacent_expansion") for d in pack.degradations)

    def test_seeds_become_primary_chunks_unexpanded(self):
        hits = (_article_hit(1), _article_hit(2))

        def _batch(requests):
            return [
                SubquerySearchResult(subquery_id=r.subquery_id, bm25_hits=hits)
                for r in requests
            ]

        backend = _mock_backend(_batch)
        pipeline = _make_pipeline(backend, profile=ARTICLE_GRAIN_PROFILE)
        plan = _make_minimal_plan(_make_subquery("sq1"))

        pack = pipeline.retrieve(plan)

        assert len(pack.chunks) == 2
        assert all(chunk.context_role == "primary" for chunk in pack.chunks)
        # chunk_id is None at article grain -- seed_chunk_ids must stay empty,
        # not (None,) (app_support.py's ", ".join(chunk.seed_chunk_ids)
        # requires str elements).
        assert all(chunk.seed_chunk_ids == () for chunk in pack.chunks)
        assert {chunk.hit.doc_id for chunk in pack.chunks} == {
            "scraped_articles-1", "scraped_articles-2",
        }
        assert [chunk.seed_rank for chunk in pack.chunks] == [1, 2]


# ===================================================================== #
# 2. Chunk grain: adjacent expansion unaffected by the new gate
# ===================================================================== #


class TestChunkGrainAdjacentExpansionUnaffected:
    def test_default_profile_still_performs_mget_when_neighbor_exists(self):
        """No profile= passed at all -- the default must still be chunk grain."""
        seed = _chunk_hit(1, chunk_number=0, chunk_count=3)
        neighbor = _chunk_hit(1, chunk_number=1, chunk_count=3)

        def _batch(requests):
            return [
                SubquerySearchResult(subquery_id=r.subquery_id, bm25_hits=(seed,))
                for r in requests
            ]

        backend = _mock_backend(_batch)
        backend.mget_chunks.return_value = [neighbor]
        pipeline = _make_pipeline(backend)  # profile omitted entirely
        plan = _make_minimal_plan(_make_subquery("sq1"))

        pack = pipeline.retrieve(plan)

        backend.mget_chunks.assert_called_once()
        requested_ids = backend.mget_chunks.call_args.args[0]
        assert requested_ids == ["scraped_articles-1-0001"]
        assert pack.metrics.mget_requests == 1
        assert not any(d.startswith("adjacent_expansion") for d in pack.degradations)
        roles = {chunk.hit.chunk_id: chunk.context_role for chunk in pack.chunks}
        assert roles == {
            "scraped_articles-1-0000": "primary",
            "scraped_articles-1-0001": "adjacent",
        }

    def test_explicit_chunk_grain_profile_matches_default(self):
        """profile=CHUNK_GRAIN_PROFILE explicitly must match the omitted-profile case."""
        seed = _chunk_hit(1, chunk_number=0, chunk_count=3)
        neighbor = _chunk_hit(1, chunk_number=1, chunk_count=3)

        def _batch(requests):
            return [
                SubquerySearchResult(subquery_id=r.subquery_id, bm25_hits=(seed,))
                for r in requests
            ]

        backend = _mock_backend(_batch)
        backend.mget_chunks.return_value = [neighbor]
        pipeline = _make_pipeline(backend, profile=CHUNK_GRAIN_PROFILE)
        plan = _make_minimal_plan(_make_subquery("sq1"))

        pack = pipeline.retrieve(plan)

        backend.mget_chunks.assert_called_once()
        assert pack.metrics.mget_requests == 1
        roles = {chunk.hit.chunk_id: chunk.context_role for chunk in pack.chunks}
        assert roles == {
            "scraped_articles-1-0000": "primary",
            "scraped_articles-1-0001": "adjacent",
        }

    def test_missing_neighbor_degradation_string_unaffected(self):
        """chunk grain's real "adjacent_expansion:missing:N" degradation still fires."""
        seed = _chunk_hit(1, chunk_number=0, chunk_count=3)

        def _batch(requests):
            return [
                SubquerySearchResult(subquery_id=r.subquery_id, bm25_hits=(seed,))
                for r in requests
            ]

        backend = _mock_backend(_batch)
        backend.mget_chunks.return_value = []  # neighbor not found
        pipeline = _make_pipeline(backend, profile=CHUNK_GRAIN_PROFILE)
        plan = _make_minimal_plan(_make_subquery("sq1"))

        pack = pipeline.retrieve(plan)

        backend.mget_chunks.assert_called_once()
        assert "adjacent_expansion:missing:1" in pack.degradations
