"""Focused offline tests for trusted-article BM25 retrieval (T14).

The trusted BM25 subsearch is folded into the *existing batched* retrieval
path: for a production backend it is one additional subsearch line inside the
same single ``_msearch`` request already used for BM25/vector (so
``opensearch_requests`` stays 1), and for an offline/injected backend without
``batch_hybrid_search`` it is a separate, precisely-timed call to
``trusted_bm25_search``.

Covers:
- Query construction: batched ``_msearch`` trusted subsearch shape + the
  standalone ``trusted_bm25_search`` query body
- Trusted merge: membership is preserved without changing relevance scores
- No-hit behavior: absent trusted hits / disabled config leave results
  unchanged
- Failure fallback: per-item batch errors and sequential-fallback errors both
  degrade gracefully (fail-open) or raise (fail-close, fallback path only)
- Request accounting: trusted_requests, trusted_hits, trusted_degraded,
  opensearch_requests staying at 1 for the batched path
- Config/metrics validation and AppConfig wiring
"""

from __future__ import annotations

import os
import sys
from dataclasses import replace
from types import ModuleType
from unittest.mock import MagicMock

import pytest

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

# ── Minimal FastAPI / Pydantic stubs ── #

class _FastAPIStub:
    def __init__(self, **kwargs): pass
    def _route_decorator(self, *args, **kwargs):
        def decorator(func): return func
        return decorator
    get = post = delete = put = _route_decorator
    def add_middleware(self, *args, **kwargs): pass

class _BaseModel:
    def __init_subclass__(cls, **kwargs): super().__init_subclass__(**kwargs)
    def __init__(self, **data):
        for k, v in data.items(): object.__setattr__(self, k, v)
    @property
    def model_fields(self): return {}

sys.modules["fastapi"] = ModuleType("fastapi")
sys.modules["fastapi"].FastAPI = _FastAPIStub
sys.modules["fastapi.middleware.cors"] = MagicMock()
sys.modules["pydantic"] = MagicMock()
sys.modules["pydantic"].BaseModel = _BaseModel
sys.modules["pydantic.main"] = MagicMock()
sys.modules["pydantic.fields"] = MagicMock()

# ── Re-import everything we need ── #
from rag_pipeline_updated.contracts import (
    AnalysisBranch,
    QueryPlan,
    Subquery,
)
from rag_pipeline_updated.retrieval import (
    ExternalServiceError,
    HybridRetrievalPipeline,
    RetrievalCandidate,
    RetrievalConfig,
    RetrievalMetrics,
    RetrievalValidationError,
    SearchHit,
    SubquerySearchRequest,
    SubquerySearchResult,
    _cap_per_subquery,
    _merge_trusted_ranking,
    diversify_candidates,
)
from rag_pipeline_updated.retrieval_clients import (
    OpenSearchHTTPBackend,
    OpenSearchRetrievalConfig,
    DEFAULT_TRUSTED_OPENSEARCH_TIMEOUT_S,
    MAX_TRUSTED_OPENSEARCH_TIMEOUT_S,
)


# ===================================================================== #
# Helpers
# ===================================================================== #

def _make_subquery(subquery_id: str = "sq1", metadata_filters: dict | None = None) -> Subquery:
    return Subquery(
        id=subquery_id,
        question=f"What about {subquery_id}?",
        semantic_query=f"semantic {subquery_id}",
        keyword_query=f"keyword {subquery_id}",
        entities_and_aliases=(),
        date_range="2024-01-01",
        metadata_filters=metadata_filters or {},
        priority="MEDIUM",
        dependencies=(),
        purpose="test",
        expected_evidence=(),
        relevance_to_original_query="relevant",
    )


def _make_hit(
    article_id: int,
    chunk_id: str = "fake-chunk",
    source_table: str = "scraped_articles",
) -> SearchHit:
    return SearchHit(
        doc_id=chunk_id,  # chunk grain: doc_id == chunk_id (T32)
        chunk_id=chunk_id,
        article_id=article_id,
        sourceurl=f"http://example.com/{article_id}",
        content_hash=f"hash-{article_id}",
        source_domain="example.com",
        chunk_number=0,
        chunk_count=1,
        heading=f"Article {article_id}",
        chunk_text=f"Content for article {article_id}",
        score=1.0,
        source={},
        source_table=source_table,
    )


def _raw_hit(
    article_id: int,
    source_table: str = "scraped_articles",
    chunk_number: int = 0,
) -> dict:
    """A raw OpenSearch ``hits.hits`` item as ``_parse_search_hits`` expects."""
    chunk_id = f"{source_table}-{article_id}-{chunk_number:04d}"
    return {
        "_id": chunk_id,
        "_score": 1.0,
        "_source": {
            "chunk_id": chunk_id,
            "article_id": article_id,
            "chunk_number": chunk_number,
            "chunk_count": 1,
            "sourceurl": f"http://example.com/{article_id}",
            "content_hash": f"hash-{article_id}",
            "source_domain": "example.com",
            "heading": f"Article {article_id}",
            "chunk_text": f"Content for article {article_id}",
            "source_table": source_table,
        },
    }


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


def _fake_batch(requests):
    return [SubquerySearchResult(subquery_id=r.subquery_id) for r in requests]


def _mock_batch_backend(batch_method=None):
    backend = MagicMock(spec=["batch_hybrid_search", "maybe_clear_knn_cache", "is_production_backend"])
    backend.batch_hybrid_search = batch_method if batch_method is not None else _fake_batch
    backend.maybe_clear_knn_cache = lambda **kw: (0, False, False, False, False, "disabled")
    backend.is_production_backend = True
    return backend


def _mock_sequential_backend(trusted_bm25_search=None):
    """A backend *without* batch_hybrid_search, forcing the sequential fallback."""
    spec = ["bm25_search", "vector_search", "mget_chunks", "maybe_clear_knn_cache", "is_production_backend"]
    if trusted_bm25_search is not None:
        spec.append("trusted_bm25_search")
    backend = MagicMock(spec=spec)
    backend.bm25_search.return_value = []
    backend.vector_search.return_value = []
    backend.maybe_clear_knn_cache = lambda **kw: (0, False, False, False, False, "disabled")
    backend.is_production_backend = False
    if trusted_bm25_search is not None:
        backend.trusted_bm25_search = trusted_bm25_search
    return backend


def _make_pipeline(backend, config=None):
    config = config or RetrievalConfig()
    mock_embedder = MagicMock()
    mock_embedder.embed.side_effect = lambda texts: [
        [0.1] * config.vector_dimension for _ in texts
    ]
    return HybridRetrievalPipeline(embedder=mock_embedder, backend=backend, config=config)


# ===================================================================== #
# 1. Query construction — batched _msearch trusted subsearch
# ===================================================================== #

class TestBatchTrustedQueryConstruction:
    def _make_backend(self, mock_post_ndjson=None):
        config = OpenSearchRetrievalConfig(url="http://test:9200", index="gdelt-chunks")
        backend = OpenSearchHTTPBackend(config)
        if mock_post_ndjson is not None:
            backend._post_ndjson = mock_post_ndjson
        return backend

    def test_trusted_line_added_when_trusted_size_set(self):
        captured = {}
        def _capture(path, lines):
            captured["lines"] = list(lines)
            return {"responses": [{"hits": {"hits": []}}, {"hits": {"hits": []}}]}
        backend = self._make_backend(_capture)
        req = SubquerySearchRequest(
            subquery_id="sq1", keyword_query="test", metadata_filters={},
            bm25_size=10, vector=None, vector_size=10,
            trusted_size=15, trusted_timeout_s=10.0,
        )
        backend.batch_hybrid_search([req])
        # lines[0]=bm25 header, lines[1]=bm25 body, lines[2]=trusted header, lines[3]=trusted body
        assert len(captured["lines"]) == 4
        assert captured["lines"][2] == {"index": "gdelt-chunks"}
        trusted_body = captured["lines"][3]
        assert trusted_body["size"] == 15
        # OpenSearch 3.x rejects fractional second DSL values such as 10.0s.
        assert trusted_body["timeout"] == "10s"
        assert trusted_body["track_total_hits"] is False
        assert {"term": {"source_table": "raw.scraped_articles_trusted"}} in trusted_body["query"]["bool"]["filter"]

    def test_trusted_timeout_rounds_fractional_seconds_up(self):
        captured = {}

        def _capture(path, lines):
            captured["lines"] = list(lines)
            return {"responses": [{"hits": {"hits": []}}, {"hits": {"hits": []}}]}

        backend = self._make_backend(_capture)
        req = SubquerySearchRequest(
            subquery_id="sq1", keyword_query="test", metadata_filters={},
            bm25_size=10, vector=None, vector_size=10,
            trusted_size=15, trusted_timeout_s=7.5,
        )
        backend.batch_hybrid_search([req])
        assert captured["lines"][3]["timeout"] == "8s"

    def test_trusted_line_uses_configured_trusted_index(self):
        captured = {}
        def _capture(path, lines):
            captured["lines"] = list(lines)
            return {"responses": [{"hits": {"hits": []}}, {"hits": {"hits": []}}]}
        config = OpenSearchRetrievalConfig(
            url="http://test:9200", index="gdelt-chunks", trusted_bm25_index="custom_trusted"
        )
        backend = OpenSearchHTTPBackend(config)
        backend._post_ndjson = _capture
        req = SubquerySearchRequest(
            subquery_id="sq1", keyword_query="test", metadata_filters={},
            bm25_size=10, vector=None, vector_size=10, trusted_size=15,
        )
        backend.batch_hybrid_search([req])
        assert captured["lines"][2] == {"index": "custom_trusted"}

    def test_separate_trusted_index_does_not_receive_normal_prefilter_ids(self):
        captured = {}
        def _capture(path, lines):
            captured["lines"] = list(lines)
            return {"responses": [{"hits": {"hits": []}}, {"hits": {"hits": []}}]}
        config = OpenSearchRetrievalConfig(
            url="http://test:9200", index="gdelt-chunks", trusted_bm25_index="custom_trusted"
        )
        backend = OpenSearchHTTPBackend(config)
        backend._post_ndjson = _capture
        req = SubquerySearchRequest(
            subquery_id="sq1", keyword_query="test", metadata_filters={"source_domain": "reuters.com"},
            bm25_size=10, vector=None, vector_size=10,
            trusted_size=15, prefilter_article_ids=[10, 20],
        )
        backend.batch_hybrid_search([req])
        trusted_filters = captured["lines"][3]["query"]["bool"]["filter"]
        assert {"terms": {"article_id": [10, 20]}} not in trusted_filters
        assert {"term": {"source_domain": "reuters.com"}} in trusted_filters

    def test_no_trusted_line_when_trusted_size_none(self):
        captured = {}
        def _capture(path, lines):
            captured["lines"] = list(lines)
            return {"responses": [{"hits": {"hits": []}}]}
        backend = self._make_backend(_capture)
        req = SubquerySearchRequest(
            subquery_id="sq1", keyword_query="test", metadata_filters={},
            bm25_size=10, vector=None, vector_size=10, trusted_size=None,
        )
        backend.batch_hybrid_search([req])
        assert len(captured["lines"]) == 2

    def test_single_msearch_round_trip_for_bm25_vector_and_trusted(self):
        """The whole point of T14: trusted shares the existing batched call."""
        calls = {"count": 0}
        def _capture(path, lines):
            calls["count"] += 1
            return {"responses": [{"hits": {"hits": []}} for _ in range(3)]}
        backend = self._make_backend(_capture)
        req = SubquerySearchRequest(
            subquery_id="sq1", keyword_query="test", metadata_filters={},
            bm25_size=10, vector=tuple([0.1] * 4), vector_size=10,
            trusted_size=15, trusted_timeout_s=10.0,
        )
        backend.batch_hybrid_search([req])
        assert calls["count"] == 1

    def test_trusted_prefilter_ids_and_metadata_filters_preserved(self):
        captured = {}
        def _capture(path, lines):
            captured["lines"] = list(lines)
            return {"responses": [{"hits": {"hits": []}}, {"hits": {"hits": []}}]}
        backend = self._make_backend(_capture)
        req = SubquerySearchRequest(
            subquery_id="sq1", keyword_query="test", metadata_filters={"source_domain": "reuters.com"},
            bm25_size=10, vector=None, vector_size=10,
            trusted_size=15, prefilter_article_ids=[10, 20],
        )
        backend.batch_hybrid_search([req])
        clauses = captured["lines"][3]["query"]["bool"]["filter"]
        assert {"term": {"source_domain": "reuters.com"}} in clauses
        assert {"terms": {"article_id": [10, 20]}} in clauses
        assert {"term": {"source_table": "raw.scraped_articles_trusted"}} in clauses

    def test_trusted_size_zero_raises(self):
        backend = self._make_backend()
        req = SubquerySearchRequest(
            subquery_id="sq1", keyword_query="test", metadata_filters={},
            bm25_size=10, vector=None, vector_size=10, trusted_size=0,
        )
        with pytest.raises(RetrievalValidationError, match="positive"):
            backend.batch_hybrid_search([req])


# ===================================================================== #
# 2. Standalone trusted_bm25_search (sequential-fallback backend method)
# ===================================================================== #

class TestOpenSearchTrustedBM25:
    def _make_backend(self, mock_post=None):
        config = OpenSearchRetrievalConfig(url="http://test:9200", index="gdelt-chunks")
        backend = OpenSearchHTTPBackend(config)
        if mock_post is not None:
            backend._post = mock_post
        return backend

    def test_trusted_search_uses_source_table_filter(self):
        captured = {}
        def _capture(path, body, **kw):
            captured["path"] = path
            captured["body"] = body
            return {"hits": {"hits": []}}
        backend = self._make_backend(_capture)
        backend.trusted_bm25_search("test query", {})
        clauses = captured["body"]["query"]["bool"]["filter"]
        assert {"term": {"source_table": "raw.scraped_articles_trusted"}} in clauses

    def test_trusted_search_uses_trusted_index(self):
        captured = {}
        def _capture(path, body, **kw):
            captured["path"] = path
            return {"hits": {"hits": []}}
        config = OpenSearchRetrievalConfig(
            url="http://test:9200", index="gdelt-chunks", trusted_bm25_index="custom_trusted_index"
        )
        backend = OpenSearchHTTPBackend(config)
        backend._post = _capture
        backend.trusted_bm25_search("test query", {})
        assert "custom_trusted_index" in captured["path"]

    def test_malformed_trusted_response_is_external_service_error(self):
        def _capture(path, body, **kw):
            return {"hits": {"hits": [{"_source": {"article_id": "bad"}}]}}
        backend = self._make_backend(_capture)
        with pytest.raises(ExternalServiceError, match="trusted BM25 response is invalid"):
            backend.trusted_bm25_search("test query", {})

    def test_trusted_search_uses_default_index_when_not_configured(self):
        captured = {}
        def _capture(path, body, **kw):
            captured["path"] = path
            return {"hits": {"hits": []}}
        backend = self._make_backend(_capture)
        backend.trusted_bm25_search("test query", {})
        assert "gdelt-chunks" in captured["path"]

    def test_trusted_search_uses_custom_timeout(self):
        captured = {}
        def _capture(path, body, **kw):
            captured["kw"] = kw
            return {"hits": {"hits": []}}
        backend = self._make_backend(_capture)
        backend.trusted_bm25_search("test query", {}, timeout_s=7.5)
        assert captured["kw"]["_timeout"] == 7.5

    def test_trusted_search_respects_size(self):
        captured = {}
        def _capture(path, body, **kw):
            captured["body"] = body
            return {"hits": {"hits": []}}
        backend = self._make_backend(_capture)
        backend.trusted_bm25_search("test query", {}, size=25)
        assert captured["body"]["size"] == 25

    def test_trusted_search_disables_total_hit_counting(self):
        captured = {}
        def _capture(path, body, **kw):
            captured["body"] = body
            return {"hits": {"hits": []}}
        backend = self._make_backend(_capture)
        backend.trusted_bm25_search("test query", {})
        assert captured["body"]["track_total_hits"] is False

    def test_trusted_search_validation_empty_query(self):
        backend = self._make_backend()
        with pytest.raises(RetrievalValidationError, match="non-blank"):
            backend.trusted_bm25_search("", {})

    def test_trusted_search_validation_zero_size(self):
        backend = self._make_backend()
        with pytest.raises(RetrievalValidationError, match="positive"):
            backend.trusted_bm25_search("test", {}, size=0)


# ===================================================================== #
# 3. Weighted merge
# ===================================================================== #

class TestTrustedMembershipMerge:
    """Trusted membership is metadata, never a relevance-score multiplier."""

    def test_trusted_hit_keeps_its_normal_channel_score(self):
        hit = _make_hit(42, "scraped_articles_trusted-42-0000", "scraped_articles_trusted")
        candidates = [RetrievalCandidate(hit=hit, bm25_rank=5, vector_rank=None, rrf_score=0.02)]
        merged = _merge_trusted_ranking(candidates, (hit,))
        assert merged[0].rrf_score == 0.02
        assert merged[0].from_trusted_channel is True

    def test_non_trusted_hits_unaffected(self):
        hit = _make_hit(42, "scraped_articles-42-0000", "scraped_articles")
        candidates = [RetrievalCandidate(hit=hit, bm25_rank=5, vector_rank=None, rrf_score=0.05)]
        merged = _merge_trusted_ranking(candidates, ())
        assert merged[0].rrf_score == 0.05
        assert merged[0].from_trusted_channel is False

    def test_trusted_only_hit_gets_zero_score_placeholder_not_a_boost(self):
        trusted_only = _make_hit(10, "scraped_articles_trusted-10-0000", "scraped_articles_trusted")
        normal = _make_hit(20, "scraped_articles-20-0000", "scraped_articles")
        candidates = [RetrievalCandidate(hit=normal, bm25_rank=1, vector_rank=1, rrf_score=0.033)]
        merged = _merge_trusted_ranking(candidates, (trusted_only,))
        assert merged[0].hit.article_id == 20
        assert merged[0].rrf_score == 0.033
        assert merged[1].hit.article_id == 10
        assert merged[1].rrf_score == 0.0
        assert merged[1].from_trusted_channel is True

    def test_source_table_alone_does_not_mark_a_hit_trusted(self):
        hit = _make_hit(42, "scraped_articles_trusted-42-0000", "scraped_articles_trusted")
        candidates = [RetrievalCandidate(hit=hit, bm25_rank=None, vector_rank=1, rrf_score=0.02)]
        merged = _merge_trusted_ranking(candidates, ())
        assert merged[0].rrf_score == 0.02
        assert merged[0].from_trusted_channel is False

    def test_pipeline_merges_trusted_hits_from_batch_result(self):
        """End-to-end: a batch result carrying trusted_hits gets tagged and merged."""
        trusted_hit = _make_hit(99, "scraped_articles_trusted-99-0000", "scraped_articles_trusted")

        def _batch(requests):
            return [
                SubquerySearchResult(
                    subquery_id=r.subquery_id,
                    trusted_hits=(trusted_hit,) if r.trusted_size else (),
                )
                for r in requests
            ]

        backend = _mock_batch_backend(_batch)
        pipeline = _make_pipeline(backend)
        sq = _make_subquery("sq1", {})
        plan = _make_minimal_plan(sq)
        pack = pipeline.retrieve(plan)
        assert pack.metrics.trusted_hits == 1
        seed_ids = [c.hit.chunk_id for c in pack.seeds]
        assert "scraped_articles_trusted-99-0000" in seed_ids


class TestTrustedFusionSafety:
    def _prepare(self, result):
        pipeline = _make_pipeline(_mock_batch_backend())
        prepared = pipeline._prepare_subqueries(
            [_make_subquery("sq1", {})], {"sq1": result}, {}
        )
        return prepared[0]

    def test_mixed_index_only_channel_hits_are_boosted(self):
        # T50 review #045 finding 1: trusted merging must never touch
        # rrf_score/relevance at all -- only from_trusted_channel membership,
        # which feeds coverage.py's additive utility instead. A trusted-only
        # candidate (no normal-channel representation) gets a placeholder
        # rrf_score of 0.0 rather than any rank-based contribution, so it can
        # never outrank an organically-scored candidate on relevance alone.
        normal_trusted_document = _make_hit(
            10, "scraped_articles_trusted-10-0000", "scraped_articles_trusted"
        )
        trusted_channel_hit = _make_hit(
            20, "scraped_articles_trusted-20-0000", "scraped_articles_trusted"
        )
        prepared = self._prepare(
            SubquerySearchResult(
                subquery_id="sq1",
                vector_hits=(normal_trusted_document,),
                trusted_hits=(trusted_channel_hit,),
            )
        )
        candidates = {candidate.hit.chunk_id: candidate for candidate in prepared.candidates}
        assert candidates[normal_trusted_document.chunk_id].rrf_score == pytest.approx(1 / 61)
        # Trusted-only hit: rrf_score is an untouched placeholder, not a
        # rank-based RRF contribution.
        assert candidates[trusted_channel_hit.chunk_id].rrf_score == pytest.approx(0.0)
        assert candidates[trusted_channel_hit.chunk_id].from_trusted_channel is True

    def test_duplicate_vector_and_trusted_chunk_is_deduped_before_fusion(self):
        duplicate = _make_hit(
            10, "scraped_articles_trusted-10-0000", "scraped_articles_trusted"
        )
        trusted_only = _make_hit(
            20, "scraped_articles_trusted-20-0000", "scraped_articles_trusted"
        )
        prepared = self._prepare(
            SubquerySearchResult(
                subquery_id="sq1",
                vector_hits=(duplicate,),
                trusted_hits=(duplicate, trusted_only),
            )
        )
        assert prepared.fused_count == 2
        assert [candidate.hit.chunk_id for candidate in prepared.candidates] == [
            duplicate.chunk_id,
            trusted_only.chunk_id,
        ]


class TestReview045MergeTrustedRankingRegressions:
    """T50 review #045 finding 1: trusted merging must never move rrf_score."""

    def test_overlapping_trusted_hit_leaves_rrf_score_untouched(self):
        hit = _make_hit(1, "chunk-1")
        candidates = [
            RetrievalCandidate(hit=hit, bm25_rank=1, vector_rank=1, rrf_score=0.5),
        ]
        merged = _merge_trusted_ranking(candidates, (hit,))
        assert len(merged) == 1
        assert merged[0].rrf_score == pytest.approx(0.5)
        assert merged[0].from_trusted_channel is True

    def test_trusted_only_hit_gets_zero_placeholder_score(self):
        trusted_only = _make_hit(2, "chunk-2", "scraped_articles_trusted")
        merged = _merge_trusted_ranking([], (trusted_only,))
        assert len(merged) == 1
        assert merged[0].rrf_score == 0.0
        assert merged[0].from_trusted_channel is True

    def test_multiple_trusted_ranks_do_not_change_relative_rrf_score(self):
        # Previously later trusted ranks contributed smaller but still
        # nonzero RRF terms; now every trusted-only candidate is a flat 0.0
        # placeholder regardless of trusted rank.
        first = _make_hit(1, "chunk-1", "scraped_articles_trusted")
        second = _make_hit(2, "chunk-2", "scraped_articles_trusted")
        merged = _merge_trusted_ranking([], (first, second))
        assert {c.hit.chunk_id: c.rrf_score for c in merged} == {
            "chunk-1": 0.0,
            "chunk-2": 0.0,
        }


class TestReview045DiversifyByDocumentIdentity:
    """T50 review #045 finding 2: dedupe on document identity, not article_key."""

    def test_cross_source_table_duplicate_urls_both_survive(self):
        normal_hit = _make_hit(1, "normal-1", "scraped_articles")
        trusted_hit = _make_hit(1, "trusted-1", "scraped_articles_trusted")
        # Same sourceurl/content_hash (both derive from article_id=1 in
        # _make_hit), different source_table -- two distinct documents.
        candidates = [
            RetrievalCandidate(hit=normal_hit, bm25_rank=1, vector_rank=None, rrf_score=0.5),
            RetrievalCandidate(hit=trusted_hit, bm25_rank=None, vector_rank=None, rrf_score=0.4, from_trusted_channel=True),
        ]
        diverse = diversify_candidates(candidates, limit=20, max_per_source_domain=25)
        assert {c.hit.doc_id for c in diverse} == {"normal-1", "trusted-1"}

    def test_same_document_identity_still_deduped(self):
        chunk_a = _make_hit(1, "chunk-a", "scraped_articles")
        chunk_b = _make_hit(1, "chunk-b", "scraped_articles")
        candidates = [
            RetrievalCandidate(hit=chunk_a, bm25_rank=1, vector_rank=None, rrf_score=0.5),
            RetrievalCandidate(hit=chunk_b, bm25_rank=2, vector_rank=None, rrf_score=0.4),
        ]
        diverse = diversify_candidates(candidates, limit=20, max_per_source_domain=25)
        assert [c.hit.doc_id for c in diverse] == ["chunk-a"]


class TestReview046CapPerSubqueryPreservesTrustedOnly:
    """T50 review #046 finding 1: a fallback-path (reranker disabled/failed
    open) trusted-only candidate must not be dropped by the per-subquery cap
    just because ordinary candidates sort ahead of its 0.0 placeholder.
    """

    def test_trusted_only_survives_cap_even_when_ordinary_candidates_fill_it(self):
        ordinary = [
            RetrievalCandidate(hit=_make_hit(i, f"chunk-{i}"), bm25_rank=i, vector_rank=None, rrf_score=1.0 / i)
            for i in range(1, 4)
        ]
        trusted_only = RetrievalCandidate(
            hit=_make_hit(99, "chunk-trusted", "scraped_articles_trusted"),
            bm25_rank=None,
            vector_rank=None,
            rrf_score=0.0,
            from_trusted_channel=True,
        )
        capped = _cap_per_subquery(ordinary + [trusted_only], per_subquery_k=2)
        assert capped == ordinary[:2] + [trusted_only]

    def test_overlapping_trusted_hit_is_not_exempt_from_the_ordinary_cap(self):
        # A trusted hit with real bm25/vector representation is not
        # "trusted-only" -- it's an ordinary candidate that happens to be
        # trusted, and stays subject to the plain cap.
        overlap = RetrievalCandidate(
            hit=_make_hit(1, "chunk-1"), bm25_rank=1, vector_rank=1, rrf_score=0.5, from_trusted_channel=True
        )
        assert _cap_per_subquery([overlap], per_subquery_k=0) == []

    def test_pipeline_retains_trusted_only_hit_under_reranker_fallback_cap(self):
        # End-to-end: no reranker is configured in _make_pipeline, so every
        # subquery here takes the "reranker:not_configured" fallback path
        # this fix targets.
        ordinary_hits = tuple(
            replace(_make_hit(i, f"scraped_articles-{i}-0000"), source_domain=f"dom{i}.com")
            for i in range(1, 4)
        )
        trusted_only_hit = _make_hit(50, "scraped_articles_trusted-50-0000", "scraped_articles_trusted")

        def _batch(requests):
            return [
                SubquerySearchResult(
                    subquery_id=r.subquery_id,
                    vector_hits=ordinary_hits,
                    trusted_hits=(trusted_only_hit,),
                )
                for r in requests
            ]

        config = RetrievalConfig(per_subquery_k=2, rerank_pool_k=20)
        backend = _mock_batch_backend(_batch)
        pipeline = _make_pipeline(backend, config=config)
        sq = _make_subquery("sq1", {})
        plan = _make_minimal_plan(sq)
        pack = pipeline.retrieve(plan)
        seed_ids = {c.hit.chunk_id for c in pack.seeds}
        assert trusted_only_hit.chunk_id in seed_ids


class TestReview047DiversifyReservesTrustedOnlyThroughPoolCap:
    """T50 review #047 finding 1: a trusted-only candidate must survive
    ``diversify_candidates``'s ``rerank_pool_k`` cap too, not just the later
    ``_cap_per_subquery`` (per-subquery) cap -- otherwise >= ``limit``
    ordinary candidates ranked ahead of it in the fused list discard it
    before ``_cap_per_subquery`` (or ``CoverageAwareSelector``) ever sees it.
    """

    def test_trusted_only_survives_pool_cap_behind_20_ordinary_candidates(self):
        ordinary = [
            RetrievalCandidate(
                hit=replace(_make_hit(i, f"chunk-{i}"), source_domain=f"dom{i}.com"),
                bm25_rank=i,
                vector_rank=None,
                rrf_score=1.0 / i,
            )
            for i in range(1, 21)
        ]
        trusted_only = RetrievalCandidate(
            hit=_make_hit(99, "chunk-trusted", "scraped_articles_trusted"),
            bm25_rank=None,
            vector_rank=None,
            rrf_score=0.0,
            from_trusted_channel=True,
        )
        diverse = diversify_candidates(ordinary + [trusted_only], limit=20, max_per_source_domain=25)
        assert diverse == ordinary + [trusted_only]

    def test_ordinary_pool_and_domain_cap_semantics_unchanged(self):
        # No trusted-only candidates present: behavior must match the
        # pre-fix ordinary-only cap/domain-diversity semantics exactly.
        candidates = [
            RetrievalCandidate(
                hit=replace(_make_hit(i, f"chunk-{i}"), source_domain="dom.com"),
                bm25_rank=i,
                vector_rank=None,
                rrf_score=1.0 / i,
            )
            for i in range(1, 6)
        ]
        diverse = diversify_candidates(candidates, limit=3, max_per_source_domain=2)
        assert [c.hit.chunk_id for c in diverse] == ["chunk-1", "chunk-2"]

    def test_pipeline_retains_trusted_only_hit_behind_20_ordinary_hits_at_pool_cap(self):
        # End-to-end at the real rerank_pool_k=20 default: 20 ordinary hits
        # (distinct domains) rank ahead of the trusted-only hit in the fused
        # list, so pre-fix this hit was dropped by diversify_candidates
        # before _cap_per_subquery/CoverageAwareSelector ever saw it.
        ordinary_hits = tuple(
            replace(_make_hit(i, f"scraped_articles-{i}-0000"), source_domain=f"dom{i}.com")
            for i in range(1, 21)
        )
        trusted_only_hit = _make_hit(50, "scraped_articles_trusted-50-0000", "scraped_articles_trusted")

        def _batch(requests):
            return [
                SubquerySearchResult(
                    subquery_id=r.subquery_id,
                    vector_hits=ordinary_hits,
                    trusted_hits=(trusted_only_hit,),
                )
                for r in requests
            ]

        config = RetrievalConfig(per_subquery_k=20, rerank_pool_k=20)
        backend = _mock_batch_backend(_batch)
        pipeline = _make_pipeline(backend, config=config)
        sq = _make_subquery("sq1", {})
        plan = _make_minimal_plan(sq)
        pack = pipeline.retrieve(plan)
        seed_ids = {c.hit.chunk_id for c in pack.seeds}
        assert trusted_only_hit.chunk_id in seed_ids


# ===================================================================== #
# 4. No-hit behavior
# ===================================================================== #

class TestTrustedNoHits:
    def test_empty_trusted_hits_leaves_rrf_score_unchanged(self):
        candidates = [
            RetrievalCandidate(hit=_make_hit(1, "scraped_articles-1-0000"), bm25_rank=1, vector_rank=None, rrf_score=0.033),
        ]
        merged = _merge_trusted_ranking(candidates, ())
        assert merged[0].rrf_score == 0.033

    def test_trusted_enabled_false_skips_trusted_entirely(self):
        config = RetrievalConfig(trusted_enabled=False)
        backend = _mock_batch_backend()
        pipeline = _make_pipeline(backend, config=config)
        sq = _make_subquery("sq1", {})
        plan = _make_minimal_plan(sq)
        pack = pipeline.retrieve(plan)
        assert pack.metrics.trusted_hits == 0
        assert pack.metrics.trusted_requests == 0
        assert pack.metrics.trusted_degraded is False

    def test_no_trusted_hits_leaves_normal_results_unchanged(self):
        normal_hit = _make_hit(1, "scraped_articles-1-0000")

        def _batch(requests):
            return [
                SubquerySearchResult(subquery_id=r.subquery_id, bm25_hits=(normal_hit,))
                for r in requests
            ]

        backend = _mock_batch_backend(_batch)
        pipeline = _make_pipeline(backend)
        sq = _make_subquery("sq1", {})
        plan = _make_minimal_plan(sq)
        pack = pipeline.retrieve(plan)
        assert pack.metrics.trusted_hits == 0
        assert [c.hit.article_id for c in pack.seeds] == [1]


class TestSequentialPrefilterPropagation:
    def _request(self, *, vector=None):
        return SubquerySearchRequest(
            subquery_id="sq1",
            keyword_query="keyword",
            metadata_filters={"source_domain": "reuters.com"},
            bm25_size=10,
            vector=vector,
            vector_size=10,
            prefilter_article_ids=[10, 20],
            trusted_size=None,
        )

    def test_prefilter_ids_forward_to_normal_fallback_channels(self):
        backend = _mock_sequential_backend()
        pipeline = _make_pipeline(backend)
        pipeline._execute_searches([self._request(vector=(0.1, 0.2))])
        assert backend.bm25_search.call_args.kwargs == {"prefilter_article_ids": [10, 20]}
        assert backend.vector_search.call_args.kwargs == {"prefilter_article_ids": [10, 20]}

    def test_legacy_fallback_channels_without_keyword_still_work(self):
        backend = _mock_sequential_backend()
        backend.bm25_search.side_effect = lambda query, filters, size: []
        backend.vector_search.side_effect = lambda vector, filters, size: []
        pipeline = _make_pipeline(backend)
        results, requests, used_fallback, _ = pipeline._execute_searches(
            [self._request(vector=(0.1, 0.2))]
        )
        assert results["sq1"].bm25_error is None
        assert results["sq1"].vector_error is None
        assert requests == 2
        assert used_fallback is True
        assert backend.bm25_search.call_args.kwargs == {}
        assert backend.vector_search.call_args.kwargs == {}


# ===================================================================== #
# 5. Failure fallback
# ===================================================================== #

class TestTrustedFailureFallbackBatch:
    """Per-item trusted-channel errors inside a successful _msearch batch."""

    def test_trusted_channel_error_degrades_only_trusted(self):
        def _batch(requests):
            return [
                SubquerySearchResult(
                    subquery_id=r.subquery_id,
                    bm25_hits=(_make_hit(1, "scraped_articles-1-0000"),),
                    trusted_error="ExternalServiceError",
                )
                for r in requests
            ]

        backend = _mock_batch_backend(_batch)
        pipeline = _make_pipeline(backend)
        sq = _make_subquery("sq1", {})
        plan = _make_minimal_plan(sq)
        pack = pipeline.retrieve(plan)
        assert pack.metrics.trusted_degraded is True
        assert any("sq1:trusted:ExternalServiceError" == d for d in pack.degradations)
        # bm25 result is untouched by the trusted-channel failure.
        assert [c.hit.article_id for c in pack.seeds] == [1]

    def test_whole_batch_failure_degrades_trusted_too(self):
        def _batch(requests):
            raise ExternalServiceError("msearch down")

        backend = _mock_batch_backend(_batch)
        pipeline = _make_pipeline(backend)
        sq = _make_subquery("sq1", {})
        plan = _make_minimal_plan(sq)
        pack = pipeline.retrieve(plan)
        assert pack.metrics.trusted_degraded is True
        assert pack is not None  # pipeline completes, does not raise


class TestTrustedTimeoutDegradation:
    """A trusted _msearch item with ``timed_out: true`` returned partial/empty
    hits rather than an ``error`` object. It must be isolated as a trusted-channel
    degradation, without discarding BM25/vector, and normal successful responses
    (``timed_out: false`` or absent) must not be misclassified. (T14 review 014 P2)"""

    def _backend(self, responses):
        config = OpenSearchRetrievalConfig(url="http://test:9200", index="gdelt-chunks")
        backend = OpenSearchHTTPBackend(config)
        backend._post_ndjson = lambda path, lines: {"responses": responses}
        return backend

    def _req(self, *, vector=None):
        return SubquerySearchRequest(
            subquery_id="sq1", keyword_query="test", metadata_filters={},
            bm25_size=10, vector=vector, vector_size=10,
            trusted_size=15, trusted_timeout_s=10.0,
        )

    def test_trusted_timed_out_sets_error_and_empty_hits(self):
        # order for a request without a vector: [bm25, trusted]
        responses = [
            {"hits": {"hits": [_raw_hit(1)]}},
            {"timed_out": True, "hits": {"hits": [_raw_hit(2, "scraped_articles_trusted")]}},
        ]
        result = self._backend(responses).batch_hybrid_search([self._req()])[0]
        assert result.trusted_error == "ExternalServiceError"
        assert result.trusted_hits == ()
        # BM25 for the same subquery is preserved.
        assert len(result.bm25_hits) == 1
        assert result.bm25_error is None

    def test_normal_trusted_response_not_misclassified(self):
        responses = [
            {"hits": {"hits": []}},
            {"timed_out": False, "hits": {"hits": [_raw_hit(2, "scraped_articles_trusted")]}},
        ]
        result = self._backend(responses).batch_hybrid_search([self._req()])[0]
        assert result.trusted_error is None
        assert len(result.trusted_hits) == 1

    def test_missing_timed_out_field_is_success(self):
        responses = [
            {"hits": {"hits": []}},
            {"hits": {"hits": [_raw_hit(2, "scraped_articles_trusted")]}},
        ]
        result = self._backend(responses).batch_hybrid_search([self._req()])[0]
        assert result.trusted_error is None
        assert len(result.trusted_hits) == 1

    def test_malformed_trusted_hit_degrades_only_trusted(self):
        responses = [
            {"hits": {"hits": [_raw_hit(1)]}},
            {"hits": {"hits": [{"_source": {"article_id": "bad"}}]}},
        ]
        result = self._backend(responses).batch_hybrid_search([self._req()])[0]
        assert result.trusted_error == "ExternalServiceError"
        assert result.trusted_hits == ()
        assert len(result.bm25_hits) == 1

    def test_non_object_trusted_response_degrades_only_trusted(self):
        responses = [
            {"hits": {"hits": [_raw_hit(1)]}},
            "not an object",
        ]
        result = self._backend(responses).batch_hybrid_search([self._req()])[0]
        assert result.trusted_error == "ExternalServiceError"
        assert result.trusted_hits == ()
        assert len(result.bm25_hits) == 1

    def test_timed_out_on_bm25_channel_is_not_trusted_degradation(self):
        # order with a vector present: [bm25, vector, trusted]
        responses = [
            {"timed_out": True, "hits": {"hits": [_raw_hit(1)]}},   # bm25 slow, still parsed
            {"hits": {"hits": []}},                                  # vector
            {"hits": {"hits": [_raw_hit(3, "scraped_articles_trusted")]}},  # trusted ok
        ]
        result = self._backend(responses).batch_hybrid_search([self._req(vector=(0.1, 0.2, 0.3, 0.4))])[0]
        assert result.trusted_error is None
        assert len(result.trusted_hits) == 1

    def test_pipeline_surfaces_trusted_timeout_as_degradation(self):
        # Drive the real parse through the pipeline: bm25 hit survives, the
        # timed-out trusted subsearch degrades only the trusted channel and
        # surfaces in metrics + degradations.
        os_config = OpenSearchRetrievalConfig(url="http://test:9200", index="gdelt-chunks")
        real = OpenSearchHTTPBackend(os_config)
        real._post_ndjson = lambda path, lines: {"responses": [
            {"hits": {"hits": [_raw_hit(1)]}},              # bm25
            {"hits": {"hits": []}},                          # vector (embedder mock -> vector present)
            {"timed_out": True, "hits": {"hits": []}},       # trusted timed out
        ]}
        backend = _mock_batch_backend(real.batch_hybrid_search)
        pipeline = _make_pipeline(backend)
        plan = _make_minimal_plan(_make_subquery("sq1", {}))
        pack = pipeline.retrieve(plan)
        assert pack.metrics.trusted_degraded is True
        assert pack.metrics.trusted_hits == 0
        assert any("sq1:trusted:ExternalServiceError" == d for d in pack.degradations)
        assert [c.hit.article_id for c in pack.seeds] == [1]


class TestTrustedTimedOutBatch:
    """A trusted _msearch response with ``timed_out: true`` is a trusted-channel
    degradation, not a success (T14 review 014 P2). BM25/vector are preserved,
    and a normal successful response is never misclassified."""

    def _make_backend(self, mock_post_ndjson):
        config = OpenSearchRetrievalConfig(url="http://test:9200", index="gdelt-chunks")
        backend = OpenSearchHTTPBackend(config)
        backend._post_ndjson = mock_post_ndjson
        return backend

    def _req(self):
        return SubquerySearchRequest(
            subquery_id="sq1", keyword_query="test", metadata_filters={},
            bm25_size=10, vector=None, vector_size=10, trusted_size=15,
        )

    def test_trusted_timed_out_degrades_only_trusted(self):
        # Slots: [bm25, trusted]. bm25 succeeds with a hit; trusted times out.
        def _post(path, lines):
            return {"responses": [
                {"hits": {"hits": [_raw_hit(1, "scraped_articles")]}},
                {"timed_out": True, "hits": {"hits": []}},
            ]}
        backend = self._make_backend(_post)
        [result] = backend.batch_hybrid_search([self._req()])
        assert result.trusted_error == "ExternalServiceError"
        assert result.trusted_hits == ()
        # BM25 for the same subquery is preserved.
        assert result.bm25_error is None
        assert len(result.bm25_hits) == 1

    def test_trusted_timed_out_with_partial_hits_still_dropped(self):
        # timed_out=True with partial hits must NOT be fused.
        def _post(path, lines):
            return {"responses": [
                {"hits": {"hits": []}},
                {"timed_out": True, "hits": {"hits": [_raw_hit(9, "scraped_articles_trusted")]}},
            ]}
        backend = self._make_backend(_post)
        [result] = backend.batch_hybrid_search([self._req()])
        assert result.trusted_error == "ExternalServiceError"
        assert result.trusted_hits == ()

    def test_normal_successful_response_not_misclassified(self):
        # timed_out=False (and absent) is a normal success: trusted hits parse.
        def _post(path, lines):
            return {"responses": [
                {"hits": {"hits": []}},
                {"timed_out": False, "hits": {"hits": [_raw_hit(7, "scraped_articles_trusted")]}},
            ]}
        backend = self._make_backend(_post)
        [result] = backend.batch_hybrid_search([self._req()])
        assert result.trusted_error is None
        assert len(result.trusted_hits) == 1

    def test_bm25_timed_out_not_treated_as_degradation(self):
        # Only the trusted channel checks timed_out; bm25 timed_out is ignored
        # (bm25 has no partial-fusion concern here and must not be dropped).
        def _post(path, lines):
            return {"responses": [
                {"timed_out": True, "hits": {"hits": [_raw_hit(3, "scraped_articles")]}},
                {"hits": {"hits": []}},
            ]}
        backend = self._make_backend(_post)
        [result] = backend.batch_hybrid_search([self._req()])
        assert result.bm25_error is None
        assert len(result.bm25_hits) == 1

    def test_pipeline_surfaces_trusted_timeout_as_degradation(self):
        # End-to-end through the pipeline: timed_out trusted -> metrics/degradations.
        def _batch(requests):
            def _mk(r):
                return SubquerySearchResult(
                    subquery_id=r.subquery_id,
                    bm25_hits=(_make_hit(1, "scraped_articles-1-0000"),),
                    trusted_error="ExternalServiceError",
                )
            return [_mk(r) for r in requests]
        backend = _mock_batch_backend(_batch)
        pipeline = _make_pipeline(backend)
        plan = _make_minimal_plan(_make_subquery("sq1", {}))
        pack = pipeline.retrieve(plan)
        assert pack.metrics.trusted_degraded is True
        assert "sq1:trusted:ExternalServiceError" in pack.degradations
        assert [c.hit.article_id for c in pack.seeds] == [1]


class TestTrustedTimedOutSequential:
    """The standalone ``trusted_bm25_search`` fallback also surfaces timed_out."""

    def _make_backend(self, mock_post):
        config = OpenSearchRetrievalConfig(url="http://test:9200", index="gdelt-chunks")
        backend = OpenSearchHTTPBackend(config)
        backend._post = mock_post
        return backend

    def test_timed_out_raises_external_service_error(self):
        def _post(path, body, **kw):
            return {"timed_out": True, "hits": {"hits": []}}
        backend = self._make_backend(_post)
        with pytest.raises(ExternalServiceError, match="timed out"):
            backend.trusted_bm25_search("test", {})

    def test_normal_response_not_misclassified(self):
        def _post(path, body, **kw):
            return {"timed_out": False, "hits": {"hits": [_raw_hit(5, "scraped_articles_trusted")]}}
        backend = self._make_backend(_post)
        hits = backend.trusted_bm25_search("test", {})
        assert len(hits) == 1

    def test_timed_out_becomes_pipeline_degradation(self):
        def _raise_timeout(*a, **kw):
            raise ExternalServiceError("trusted BM25 search timed out")
        backend = _mock_sequential_backend(trusted_bm25_search=_raise_timeout)
        pipeline = _make_pipeline(backend)
        plan = _make_minimal_plan(_make_subquery("sq1", {}))
        pack = pipeline.retrieve(plan)
        assert pack.metrics.trusted_degraded is True
        assert "sq1:trusted:ExternalServiceError" in pack.degradations


class TestTrustedFailureFallbackSequential:
    """The sequential fallback path (backend without batch_hybrid_search)."""

    def test_fail_open_trusted_error_becomes_degradation(self):
        def _raise(*a, **kw):
            raise ExternalServiceError("connection refused")

        backend = _mock_sequential_backend(trusted_bm25_search=_raise)
        pipeline = _make_pipeline(backend)
        sq = _make_subquery("sq1", {})
        plan = _make_minimal_plan(sq)
        pack = pipeline.retrieve(plan)
        assert pack.metrics.trusted_degraded is True
        assert pack.metrics.trusted_requests == 1
        assert pack.metrics.trusted_hits == 0
        assert "sq1:trusted:ExternalServiceError" in pack.degradations

    def test_fail_close_trusted_error_raises(self):
        def _raise(*a, **kw):
            raise ExternalServiceError("connection refused")

        backend = _mock_sequential_backend(trusted_bm25_search=_raise)
        config = RetrievalConfig(trusted_fail_open=False)
        pipeline = _make_pipeline(backend, config=config)
        sq = _make_subquery("sq1", {})
        plan = _make_minimal_plan(sq)
        with pytest.raises(ExternalServiceError, match="connection refused"):
            pipeline.retrieve(plan)

    def test_trusted_degradation_does_not_block_pipeline(self):
        def _raise(*a, **kw):
            raise ExternalServiceError("timeout")

        backend = _mock_sequential_backend(trusted_bm25_search=_raise)
        pipeline = _make_pipeline(backend)
        sq = _make_subquery("sq1", {})
        plan = _make_minimal_plan(sq)
        pack = pipeline.retrieve(plan)
        assert pack is not None
        assert pack.metrics.trusted_degraded is True

    def test_no_trusted_method_on_backend_means_degraded(self):
        backend = _mock_sequential_backend(trusted_bm25_search=None)
        pipeline = _make_pipeline(backend)
        sq = _make_subquery("sq1", {})
        plan = _make_minimal_plan(sq)
        pack = pipeline.retrieve(plan)
        assert pack.metrics.trusted_degraded is True
        assert pack.metrics.trusted_requests == 0
        assert pack.metrics.trusted_hits == 0
        assert "sq1:trusted:not_supported" in pack.degradations


# ===================================================================== #
# 6. Request accounting
# ===================================================================== #

class TestTrustedRequestAccounting:
    def test_batch_path_keeps_single_opensearch_request(self):
        """The whole point of T14: trusted shares the batched _msearch."""
        backend = _mock_batch_backend()
        pipeline = _make_pipeline(backend)
        sq = _make_subquery("sq1", {})
        plan = _make_minimal_plan(sq)
        pack = pipeline.retrieve(plan)
        assert pack.metrics.opensearch_requests == 1
        assert pack.metrics.trusted_requests == 1

    def test_two_subqueries_count_two_trusted_requests(self):
        sq1 = _make_subquery("sq1", {})
        sq2 = _make_subquery("sq2", {})
        plan = _make_minimal_plan(sq1, sq2)
        backend = _mock_batch_backend()
        pipeline = _make_pipeline(backend)
        pack = pipeline.retrieve(plan)
        assert pack.metrics.trusted_requests == 2
        assert pack.metrics.opensearch_requests == 1  # still one _msearch

    def test_trusted_hits_counted_across_subqueries(self):
        hit_a = _make_hit(100, "scraped_articles_trusted-100-0000", "scraped_articles_trusted")
        hit_b = _make_hit(200, "scraped_articles_trusted-200-0000", "scraped_articles_trusted")

        def _batch(requests):
            return [
                SubquerySearchResult(subquery_id=r.subquery_id, trusted_hits=(hit_a, hit_b))
                for r in requests
            ]

        backend = _mock_batch_backend(_batch)
        pipeline = _make_pipeline(backend)
        sq = _make_subquery("sq1", {})
        plan = _make_minimal_plan(sq)
        pack = pipeline.retrieve(plan)
        assert pack.metrics.trusted_hits == 2

    def test_sequential_fallback_counts_precise_requests_and_hits(self):
        trusted_hit = _make_hit(5, "scraped_articles_trusted-5-0000", "scraped_articles_trusted")
        calls = {"n": 0}

        def _trusted(*a, **kw):
            calls["n"] += 1
            return [trusted_hit]

        backend = _mock_sequential_backend(trusted_bm25_search=_trusted)
        pipeline = _make_pipeline(backend)
        sq = _make_subquery("sq1", {})
        plan = _make_minimal_plan(sq)
        pack = pipeline.retrieve(plan)
        assert calls["n"] == 1
        assert pack.metrics.trusted_requests == 1
        assert pack.metrics.trusted_hits == 1
        assert pack.metrics.trusted_s >= 0.0


# ===================================================================== #
# 7. Config validation
# ===================================================================== #

class TestTrustedConfigValidation:
    def test_defaults(self):
        cfg = RetrievalConfig()
        assert cfg.trusted_enabled is True
        assert cfg.trusted_max_hits == 15
        assert cfg.trusted_timeout_s == 10.0
        assert cfg.trusted_fail_open is True

    def test_custom_values(self):
        cfg = RetrievalConfig(
            trusted_enabled=False, trusted_max_hits=30,
            trusted_timeout_s=5.0, trusted_fail_open=False, trusted_bm25_index="my_trusted_index",
        )
        assert cfg.trusted_enabled is False
        assert cfg.trusted_max_hits == 30
        assert cfg.trusted_timeout_s == 5.0
        assert cfg.trusted_fail_open is False
        assert cfg.trusted_bm25_index == "my_trusted_index"

    def test_trusted_enabled_must_be_bool(self):
        with pytest.raises(ValueError, match="bool"):
            RetrievalConfig(trusted_enabled="true")

    def test_trusted_max_hits_must_be_positive_int(self):
        with pytest.raises(ValueError, match="positive integer"):
            RetrievalConfig(trusted_max_hits=0)
        with pytest.raises(ValueError, match="positive integer"):
            RetrievalConfig(trusted_max_hits=True)

    def test_trusted_timeout_s_must_be_positive(self):
        with pytest.raises(ValueError, match=r"> 0"):
            RetrievalConfig(trusted_timeout_s=0)
        with pytest.raises(ValueError, match=r"> 0"):
            RetrievalConfig(trusted_timeout_s=-1.0)

    def test_trusted_timeout_s_must_be_finite(self):
        with pytest.raises(ValueError, match="finite"):
            RetrievalConfig(trusted_timeout_s=float("inf"))
        with pytest.raises(ValueError, match="finite"):
            RetrievalConfig(trusted_timeout_s=float("nan"))

    def test_trusted_timeout_s_bounded_by_max(self):
        # Just above the ceiling is rejected; exactly the ceiling is accepted.
        with pytest.raises(ValueError, match=str(MAX_TRUSTED_OPENSEARCH_TIMEOUT_S)):
            RetrievalConfig(trusted_timeout_s=MAX_TRUSTED_OPENSEARCH_TIMEOUT_S + 0.1)
        with pytest.raises(ValueError, match=str(MAX_TRUSTED_OPENSEARCH_TIMEOUT_S)):
            RetrievalConfig(trusted_timeout_s=9999)
        cfg = RetrievalConfig(trusted_timeout_s=MAX_TRUSTED_OPENSEARCH_TIMEOUT_S)
        assert cfg.trusted_timeout_s == MAX_TRUSTED_OPENSEARCH_TIMEOUT_S

    def test_trusted_fail_open_must_be_bool(self):
        with pytest.raises(ValueError, match="bool"):
            RetrievalConfig(trusted_fail_open="true")

    def test_trusted_bm25_index_must_be_string(self):
        with pytest.raises(ValueError, match="string"):
            RetrievalConfig(trusted_bm25_index=123)


# ===================================================================== #
# 8. Metrics serialization
# ===================================================================== #

class TestTrustedMetricsSerialization:
    def test_to_dict_includes_trusted_fields(self):
        m = RetrievalMetrics(trusted_s=0.5, trusted_requests=3, trusted_degraded=True, trusted_hits=12)
        d = m.to_dict()
        assert d["trusted_s"] == 0.5
        assert d["trusted_requests"] == 3
        assert d["trusted_degraded"] is True
        assert d["trusted_hits"] == 12

    def test_default_metrics_to_dict(self):
        d = RetrievalMetrics().to_dict()
        assert d["trusted_s"] == 0.0
        assert d["trusted_requests"] == 0
        assert d["trusted_degraded"] is False
        assert d["trusted_hits"] == 0

    def test_metrics_validation_trusted_s(self):
        with pytest.raises(ValueError, match="must be a non-negative finite number"):
            RetrievalMetrics(trusted_s=-1.0)

    def test_metrics_validation_trusted_requests(self):
        with pytest.raises(ValueError, match="must be a non-negative integer"):
            RetrievalMetrics(trusted_requests=-1)

    def test_metrics_validation_trusted_hits(self):
        with pytest.raises(ValueError, match="must be a non-negative integer"):
            RetrievalMetrics(trusted_hits=True)


# ===================================================================== #
# 9. AppConfig integration
# ===================================================================== #

class TestAppConfigTrusted:
    def test_appconfig_defaults(self):
        from rag_pipeline_updated.app_support import AppConfig
        cfg = AppConfig()
        assert cfg.trusted_enabled is True
        assert cfg.trusted_max_hits == 15
        assert cfg.trusted_timeout_s == 10.0
        assert cfg.trusted_fail_open is True

    def test_retrieval_config_includes_trusted_knobs(self):
        from rag_pipeline_updated.app_support import AppConfig
        rc = AppConfig().retrieval_config()
        assert rc.trusted_enabled is True
        assert rc.trusted_max_hits == 15

    def test_custom_values_passed_through(self):
        from rag_pipeline_updated.app_support import AppConfig
        cfg = AppConfig(trusted_enabled=False, trusted_max_hits=50)
        rc = cfg.retrieval_config()
        assert rc.trusted_enabled is False
        assert rc.trusted_max_hits == 50

    def test_appconfig_trusted_index_in_opensearch_config(self):
        cfg = OpenSearchRetrievalConfig(
            url="http://test:9200", index="gdelt-chunks", trusted_bm25_index="scraped_articles_trusted",
        )
        assert cfg.trusted_bm25_index == "scraped_articles_trusted"

    def test_appconfig_validate_rejects_bad_trusted_index(self):
        from rag_pipeline_updated.app_support import AppConfig
        with pytest.raises(ValueError, match="trusted_bm25_index"):
            AppConfig(trusted_bm25_index="Bad/Index").validate()

    def test_appconfig_validate_accepts_default_trusted_index(self):
        from rag_pipeline_updated.app_support import AppConfig
        AppConfig().validate()  # does not raise


class TestOpenSearchTrustedIndexValidation:
    """The configured trusted index must satisfy the same index-name regex as
    the main index so a bad ``RAG_TRUSTED_INDEX`` fails fast rather than building
    a malformed request URL. (T14 review 014 P2)"""

    def test_valid_trusted_index_accepted(self):
        cfg = OpenSearchRetrievalConfig(
            url="http://test:9200", index="gdelt-chunks", trusted_bm25_index="scraped_articles_trusted",
        )
        assert cfg.trusted_bm25_index == "scraped_articles_trusted"

    def test_none_trusted_index_accepted(self):
        cfg = OpenSearchRetrievalConfig(url="http://test:9200", index="gdelt-chunks")
        assert cfg.trusted_bm25_index is None

    def test_invalid_trusted_index_rejected(self):
        for bad in ("Bad/Index", "UPPER", "has space", "/leading", "bad*glob"):
            with pytest.raises(ValueError, match="trusted_bm25_index"):
                OpenSearchRetrievalConfig(
                    url="http://test:9200", index="gdelt-chunks", trusted_bm25_index=bad,
                )


# ===================================================================== #
# 10. Timeout constants
# ===================================================================== #

class TestTimeoutConstants:
    def test_default_trusted_timeout_is_reasonable(self):
        assert DEFAULT_TRUSTED_OPENSEARCH_TIMEOUT_S == 10.0

    def test_max_trusted_timeout_is_reasonable(self):
        assert MAX_TRUSTED_OPENSEARCH_TIMEOUT_S == 60.0

    def test_default_timeout_less_than_general(self):
        from rag_pipeline_updated.retrieval_clients import DEFAULT_OPENSEARCH_TIMEOUT_S
        assert DEFAULT_TRUSTED_OPENSEARCH_TIMEOUT_S < DEFAULT_OPENSEARCH_TIMEOUT_S


# ===================================================================== #
# 11. SearchHit source_table propagation
# ===================================================================== #

class TestSearchHitSourceTable:
    def test_trusted_source_table_preserved(self):
        hit = SearchHit.from_opensearch({
            "_id": "scraped_articles_trusted-42-0000",
            "_source": {
                "chunk_id": "scraped_articles_trusted-42-0000",
                "article_id": 42,
                "source_table": "scraped_articles_trusted",
                "sourceurl": "http://trusted.com/42",
                "content_hash": "trusted-hash",
                "source_domain": "trusted.com",
                "chunk_number": 0,
                "chunk_count": 1,
                "heading": "Trusted Headline",
                "chunk_text": "Trusted content",
            },
            "_score": 1.0,
        })
        assert hit.source_table == "scraped_articles_trusted"

    def test_default_source_table_when_missing(self):
        hit = SearchHit.from_opensearch({
            "_id": "scraped_articles-1-0000",
            "_source": {
                "chunk_id": "scraped_articles-1-0000",
                "article_id": 1,
                "sourceurl": "http://example.com/1",
                "content_hash": "hash-1",
                "chunk_number": 0,
                "chunk_count": 1,
                "heading": "Headline",
                "chunk_text": "Content",
            },
            "_score": 1.0,
        })
        assert hit.source_table == "scraped_articles"
