"""Focused offline tests for the metadata prefilter (T38 / Review 008 correction).

Covers the T5 implementation and all 008 review findings:
- F1: article_ids propagated into BM25 and vector query bodies
- F2: article_id in _source + collapse on article_id
- F3: prefilter ordering: after embedding, before hybrid search
- F4: transport/malformed failures surface as degradations/metrics
- F5: max_article_ids validation

Do not touch social pipeline, apply live services, or commit.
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

# --------------------------------------------------------------------------- #
# Minimal FastAPI/pydantic stubs so retrieval can be imported
# --------------------------------------------------------------------------- #

class _FastAPIStub:
    def __init__(self, **kwargs): pass
    def _route_decorator(self, *args, **kwargs):
        def decorator(func): return func
        return decorator
    get = _route_decorator
    post = _route_decorator
    delete = _route_decorator
    put = _route_decorator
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


# --------------------------------------------------------------------------- #
# Re-import everything we need (after stubs are in place)
# --------------------------------------------------------------------------- #
from rag_pipeline_updated.contracts import (
    AnalysisBranch,
    QueryPlan,
    Subquery,
)
from rag_pipeline_updated.retrieval import (
    ExternalServiceError,
    HybridRetrievalPipeline,
    RetrievalConfig,
    RetrievalMetrics,
    RetrievalValidationError,
    SearchHit,
    SubquerySearchRequest,
    SubquerySearchResult,
)
from rag_pipeline_updated.retrieval_clients import (
    DATE_FILTER_FIELDS,
    FLOAT_FILTER_FIELDS,
    GEO_FILTER_FIELDS,
    INTEGER_FILTER_FIELDS,
    KEYWORD_FILTER_FIELDS,
    OpenSearchHTTPBackend,
    OpenSearchRetrievalConfig,
    sanitize_metadata_filters,
)


def _make_subquery(
    subquery_id: str = "sq1",
    metadata_filters: dict | None = None,
) -> Subquery:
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


def _make_hit(article_id: int, chunk_id: str = "fake-chunk") -> SearchHit:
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
    )


def _make_minimal_plan(sq: Subquery) -> QueryPlan:
    branch = AnalysisBranch(
        branch="test",
        importance="MEDIUM",
        subqueries=(sq,),
    )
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
        suggested_retrieval_order=("sq1",),
    )


def _fake_batch(requests):
    return [SubquerySearchResult(subquery_id=r.subquery_id) for r in requests]


def _mock_backend_with_batch(batch_method=None, knnn_cache=None):
    backend = MagicMock()
    if batch_method is not None:
        backend.batch_hybrid_search = batch_method
    else:
        backend.batch_hybrid_search = _fake_batch
    if knnn_cache is not None:
        backend.maybe_clear_knn_cache = lambda **kw: knnn_cache
    else:
        backend.maybe_clear_knn_cache = lambda **kw: (0, 0, False, 0, 0, "")
    backend.is_production_backend = True
    return backend


def _make_pipeline(backend, subqueries, config=None):
    config = config or RetrievalConfig()
    mock_embedder = MagicMock()
    mock_embedder.embed.side_effect = lambda texts: [
        [0.1] * config.vector_dimension for _ in texts
    ]
    return HybridRetrievalPipeline(
        embedder=mock_embedder, backend=backend, config=config
    )


# =========================================================================== #
# F1: article IDs propagated into BM25 and vector query bodies
# =========================================================================== #

class TestF1_ArticleIdsInQueryBodies:
    def test_bm25_no_prefilter_unchanged(self):
        body = OpenSearchHTTPBackend._bm25_query_body("test query", {})
        assert body == {
            "multi_match": {
                "query": "test query", "fields": ["heading^3", "chunk_text"],
                "type": "best_fields",
            }
        }

    def test_bm25_with_prefilter_article_ids(self):
        body = OpenSearchHTTPBackend._bm25_query_body(
            "test query", {}, prefilter_article_ids=[10, 20]
        )
        assert body == {
            "bool": {
                "must": [{"multi_match": {"query": "test query",
                    "fields": ["heading^3", "chunk_text"], "type": "best_fields"}}],
                "filter": [{"terms": {"article_id": [10, 20]}}],
            }
        }

    def test_bm25_empty_prefilter_is_match_none(self):
        body = OpenSearchHTTPBackend._bm25_query_body(
            "test query", {}, prefilter_article_ids=[]
        )
        assert body["bool"]["filter"] == [{"terms": {"article_id": []}}]

    def test_bm25_with_filters_and_prefilter(self):
        body = OpenSearchHTTPBackend._bm25_query_body(
            "test", {"risk.region": "SouthAsia"}, prefilter_article_ids=[10, 20]
        )
        assert body["bool"]["filter"] == [
            {"term": {"risk.region": "SouthAsia"}},
            {"terms": {"article_id": [10, 20]}},
        ]

    def test_vector_no_prefilter_unchanged(self):
        body = OpenSearchHTTPBackend._vector_query_body([0.1] * 10, {}, 20)
        assert body == {"knn": {"embedding": {"vector": [0.1]*10, "k": 20}}}

    def test_vector_with_prefilter_article_ids(self):
        body = OpenSearchHTTPBackend._vector_query_body(
            [0.1]*10, {}, 20, prefilter_article_ids=[10, 20]
        )
        assert body["bool"]["filter"] == [{"terms": {"article_id": [10, 20]}}]

    def test_vector_empty_prefilter_is_match_none(self):
        body = OpenSearchHTTPBackend._vector_query_body(
            [0.1]*10, {}, 20, prefilter_article_ids=[]
        )
        assert body["bool"]["filter"] == [{"terms": {"article_id": []}}]

    def test_vector_with_filters_and_prefilter(self):
        body = OpenSearchHTTPBackend._vector_query_body(
            [0.1]*10, {"risk.region": "SouthAsia"}, 20, prefilter_article_ids=[10, 20]
        )
        assert body["bool"]["filter"] == [
            {"term": {"risk.region": "SouthAsia"}},
            {"terms": {"article_id": [10, 20]}},
        ]

    def test_none_prefilter_omits_filter(self):
        body = OpenSearchHTTPBackend._bm25_query_body(
            "test", {}, prefilter_article_ids=None
        )
        assert body == {
            "multi_match": {"query": "test",
                "fields": ["heading^3", "chunk_text"], "type": "best_fields"}
        }


# =========================================================================== #
# F2: prefilter requests article_id in _source and uses collapse
# =========================================================================== #

class TestF2_PrefilterSourceAndCollapse:
    def _make_backend(self, mock_post_ndjson=None):
        config = OpenSearchRetrievalConfig(url="http://test:9200", index="gdelt-chunks")
        backend = OpenSearchHTTPBackend(config)
        if mock_post_ndjson is not None:
            backend._post_ndjson = mock_post_ndjson
        return backend

    def test_article_id_in_source_fields(self):
        captured = {"lines": None}
        def _capture(path, lines):
            captured["lines"] = list(lines)
            return {"responses": [{"hits": {"hits": []}}]}
        backend = self._make_backend(_capture)
        backend.prefilter_metadata([_make_subquery("sq1", {"risk.region": "SouthAsia"})], max_article_ids=20000)
        assert "article_id" in captured["lines"][1]["_source"]

    def test_cap_is_clamped_to_default_result_window(self):
        captured = {"lines": None}
        def _capture(path, lines):
            captured["lines"] = list(lines)
            return {"responses": [{"hits": {"hits": []}}]}
        backend = self._make_backend(_capture)
        backend.prefilter_metadata(
            [_make_subquery("sq1", {"risk.region": "SouthAsia"})],
            max_article_ids=20000,
        )
        assert captured["lines"][1]["size"] == 10000

    def test_collapse_field_on_article_id(self):
        captured = {"lines": None}
        def _capture(path, lines):
            captured["lines"] = list(lines)
            return {"responses": [{"hits": {"hits": []}}]}
        backend = self._make_backend(_capture)
        backend.prefilter_metadata([_make_subquery("sq1", {"risk.region": "SouthAsia"})], max_article_ids=20000)
        q = captured["lines"][1]
        assert "collapse" in q
        assert q["collapse"]["field"] == "article_id"

    def test_source_contains_article_id_and_filter_field(self):
        captured = {"lines": None}
        def _capture(path, lines):
            captured["lines"] = list(lines)
            return {"responses": [{"hits": {"hits": []}}]}
        backend = self._make_backend(_capture)
        backend.prefilter_metadata(
            [_make_subquery("sq1", {"source_domain": "reuters.com"})], max_article_ids=5000
        )
        src = captured["lines"][1]["_source"]
        assert "article_id" in src
        assert "source_domain" in src

    def test_collapse_applied_per_subquery(self):
        captured = {"lines": None}
        def _capture(path, lines):
            captured["lines"] = list(lines)
            return {
                "responses": [
                    {"hits": {"hits": []}},
                    {"hits": {"hits": []}},
                ]
            }
        backend = self._make_backend(_capture)
        subs = [
            _make_subquery("sq1", {"risk.region": "SouthAsia"}),
            _make_subquery("sq2", {"gdelt.actor1_country": "IND"}),
        ]
        backend.prefilter_metadata(subs, max_article_ids=20000)
        # lines[0] = {}, lines[1] = query1, lines[2] = {}, lines[3] = query2
        for i in [1, 3]:
            assert "collapse" in captured["lines"][i]
            assert captured["lines"][i]["collapse"]["field"] == "article_id"


# =========================================================================== #
# F5: max_article_ids validation in prefilter_metadata
# =========================================================================== #

class TestF5_MaxArticleIdsValidation:
    def _make_backend(self):
        config = OpenSearchRetrievalConfig(url="http://test:9200", index="gdelt-chunks")
        return OpenSearchHTTPBackend(config)

    def test_valid_max_article_ids(self):
        backend = self._make_backend()
        backend._post_ndjson = lambda path, lines: {"responses": [{"hits": {"hits": []}}]}
        result = backend.prefilter_metadata(
            [_make_subquery("sq1", {"risk.region": "SouthAsia"})], max_article_ids=5000
        )
        assert result == {"sq1": []}

    def test_zero_max_article_ids_raises(self):
        backend = self._make_backend()
        with pytest.raises(RetrievalValidationError, match=">= 1"):
            backend.prefilter_metadata(
                [_make_subquery("sq1", {"risk.region": "SouthAsia"})], max_article_ids=0
            )

    def test_negative_max_article_ids_raises(self):
        backend = self._make_backend()
        with pytest.raises(RetrievalValidationError, match=">= 1"):
            backend.prefilter_metadata(
                [_make_subquery("sq1", {"risk.region": "SouthAsia"})], max_article_ids=-1
            )

    def test_non_integer_max_article_ids_raises(self):
        backend = self._make_backend()
        with pytest.raises(RetrievalValidationError, match="integer"):
            backend.prefilter_metadata(
                [_make_subquery("sq1", {"risk.region": "SouthAsia"})], max_article_ids="100"
            )

    def test_bool_max_article_ids_raises(self):
        backend = self._make_backend()
        with pytest.raises(RetrievalValidationError, match="integer"):
            backend.prefilter_metadata(
                [_make_subquery("sq1", {"risk.region": "SouthAsia"})], max_article_ids=True
            )


# =========================================================================== #
# F4: Transport/malformed failures surface as degradations/metrics
# =========================================================================== #

class TestF4_FailureDegradation:
    def test_external_service_error_becomes_degradation(self):
        backend = MagicMock()
        backend.prefilter_metadata.side_effect = ExternalServiceError("network error")
        pipeline = _make_pipeline(backend, [_make_subquery("sq1", {"risk.region": "SouthAsia"})])
        result, degradation, requests = pipeline._run_prefilter(
            [_make_subquery("sq1", {"risk.region": "SouthAsia"})]
        )
        assert result == {}
        assert degradation == "prefilter:ExternalServiceError"
        assert requests == 1

    def test_malformed_response_raises_external_service_error(self):
        import rag_pipeline_updated.retrieval_clients as rc
        backend = MagicMock()
        backend._post_ndjson = lambda path, lines: {"responses": []}  # wrong count
        backend.prefilter_metadata = lambda sq, **kw: rc.OpenSearchHTTPBackend.prefilter_metadata(
            backend, sq, **kw
        )
        pipeline = _make_pipeline(backend, [_make_subquery("sq1", {"risk.region": "SouthAsia"})])
        result, degradation, requests = pipeline._run_prefilter(
            [_make_subquery("sq1", {"risk.region": "SouthAsia"})]
        )
        assert result == {}
        assert degradation is not None
        assert requests == 1

    def test_not_supported_no_request_counted(self):
        backend = MagicMock()
        del backend.prefilter_metadata
        pipeline = _make_pipeline(backend, [_make_subquery("sq1", {"risk.region": "SouthAsia"})])
        result, degradation, requests = pipeline._run_prefilter(
            [_make_subquery("sq1", {"risk.region": "SouthAsia"})]
        )
        assert result == {}
        assert degradation == "prefilter:not_supported"
        assert requests == 0

    def test_degradation_propagates_to_evidence_pack(self):
        backend = _mock_backend_with_batch()
        backend.prefilter_metadata.side_effect = ExternalServiceError("network error")
        mock_embedder = MagicMock()
        mock_embedder.embed.side_effect = lambda texts: [[0.1]*1024 for _ in texts]
        pipeline = HybridRetrievalPipeline(
            embedder=mock_embedder, backend=backend, config=RetrievalConfig()
        )
        sq = _make_subquery("sq1", {"risk.region": "SouthAsia"})
        plan = _make_minimal_plan(sq)
        pack = pipeline.retrieve(plan)
        assert "prefilter:ExternalServiceError" in pack.degradations
        assert pack.metrics.prefilter_degraded is True
        assert pack.metrics.prefilter_requests == 1


# =========================================================================== #
# F3: Ordering — prefilter after embedding, before hybrid search
# =========================================================================== #

class TestF3_PrefilterOrdering:
    def test_prefilter_after_embedding(self):
        import rag_pipeline_updated.retrieval as r
        call_order = []

        def _track_embed(self, subqueries):
            call_order.append("embed")
            return {sq.id: (0.1,) for sq in subqueries}, {}, 1
        def _track_prefilter(self, subqueries):
            call_order.append("prefilter")
            return {"sq1": [1, 2]}, None, 1

        orig_embed = r.HybridRetrievalPipeline._embed_subqueries
        orig_prefilter = r.HybridRetrievalPipeline._run_prefilter
        r.HybridRetrievalPipeline._embed_subqueries = _track_embed
        r.HybridRetrievalPipeline._run_prefilter = _track_prefilter

        backend = _mock_backend_with_batch()
        pipeline = HybridRetrievalPipeline(
            embedder=MagicMock(), backend=backend, config=RetrievalConfig()
        )
        sq = _make_subquery("sq1", {})
        plan = _make_minimal_plan(sq)
        try:
            pipeline.retrieve(plan)
        except Exception:
            pass

        embed_idx = call_order.index("embed")
        prefilter_idx = call_order.index("prefilter")
        assert embed_idx < prefilter_idx, f"Order was {call_order}"

        r.HybridRetrievalPipeline._embed_subqueries = orig_embed
        r.HybridRetrievalPipeline._run_prefilter = orig_prefilter

    def test_empty_prefilter_order(self):
        import rag_pipeline_updated.retrieval as r
        call_order = []
        def _track_embed(self, subqueries):
            call_order.append("embed")
            return {sq.id: (0.1,) for sq in subqueries}, {}, 1
        orig_embed = r.HybridRetrievalPipeline._embed_subqueries
        r.HybridRetrievalPipeline._embed_subqueries = _track_embed

        backend = _mock_backend_with_batch()
        pipeline = HybridRetrievalPipeline(
            embedder=MagicMock(), backend=backend, config=RetrievalConfig()
        )
        sq = _make_subquery("sq1", {})  # empty filters
        plan = _make_minimal_plan(sq)
        pipeline.retrieve(plan)
        assert call_order == ["embed"]
        r.HybridRetrievalPipeline._embed_subqueries = orig_embed


# =========================================================================== #
# Vector safety — keep BM25 alive when native k-NN is disabled/unsafe
# =========================================================================== #

class TestVectorSafety:
    def _capture_pipeline(self, *, config, maintenance):
        calls = []

        def _batch(requests):
            calls.append(list(requests))
            return [SubquerySearchResult(subquery_id=request.subquery_id) for request in requests]

        backend = _mock_backend_with_batch(_batch, knnn_cache=maintenance)
        embedder = MagicMock()
        embedder.embed.side_effect = lambda texts: [[0.1] * config.vector_dimension for _ in texts]
        pipeline = HybridRetrievalPipeline(embedder=embedder, backend=backend, config=config)
        return pipeline, embedder, calls

    def test_config_disabled_omits_vector_and_embedding_request(self):
        config = RetrievalConfig(vector_search_enabled=False)
        pipeline, embedder, calls = self._capture_pipeline(
            config=config,
            maintenance=(0, False, False, False, False, "disabled"),
        )
        pack = pipeline.retrieve(_make_minimal_plan(_make_subquery()))
        assert embedder.embed.call_count == 0
        assert calls[0][0].vector is None
        assert pack.metrics.vector_search_enabled is False
        assert pack.metrics.vector_search_skipped is True
        assert "vector_search:skipped:disabled" in pack.degradations

    def test_full_cache_omits_vector_after_clear(self):
        config = RetrievalConfig()
        pipeline, embedder, calls = self._capture_pipeline(
            config=config,
            maintenance=(3, True, True, True, False, "cleared"),
        )
        pack = pipeline.retrieve(_make_minimal_plan(_make_subquery()))
        assert embedder.embed.call_count == 1
        assert calls[0][0].vector is None
        assert pack.metrics.vector_search_enabled is True
        assert pack.metrics.vector_search_skipped is True
        assert "vector_search:skipped:cleared" in pack.degradations

    def test_failed_cache_check_omits_vector(self):
        config = RetrievalConfig()
        pipeline, _embedder, calls = self._capture_pipeline(
            config=config,
            maintenance=(1, True, False, False, True, "stats:ExternalServiceError"),
        )
        pack = pipeline.retrieve(_make_minimal_plan(_make_subquery()))
        assert calls[0][0].vector is None
        assert pack.metrics.vector_search_skipped is True
        assert "vector_search:skipped:stats:ExternalServiceError" in pack.degradations


# =========================================================================== #
# Collapse and deduplication
# =========================================================================== #

class TestCollapseAndDedup:
    def _collapser(self):
        from rag_pipeline_updated.retrieval import _prefilter_hits_to_article_ids
        return _prefilter_hits_to_article_ids

    def test_collapses_to_unique_ids(self):
        f = self._collapser()
        hits = [_make_hit(1,"c1"), _make_hit(2,"c2"), _make_hit(1,"c3"), _make_hit(3,"c4")]
        assert f(hits, cap=20) == [1, 2, 3]

    def test_empty_hits(self):
        assert self._collapser()([], cap=50) == []

    def test_cap_validation(self):
        with pytest.raises(ValueError, match="cap must be >= 1"):
            self._collapser()([_make_hit(1)], cap=0)

    def test_cap_enforced(self):
        f = self._collapser()
        hits = [_make_hit(i, f"c{i}") for i in range(100)]
        result = f(hits, cap=10)
        assert len(result) == 10
        assert result == list(range(0, 10))


# =========================================================================== #
# RetrievalConfig validation
# =========================================================================== #

class TestRetrievalConfigPrefilter:
    def test_defaults(self):
        cfg = RetrievalConfig()
        assert cfg.prefilter_enabled is True
        assert cfg.prefilter_max_article_ids == 20000
        assert cfg.vector_search_enabled is True

    def test_valid_custom_values(self):
        cfg = RetrievalConfig(
            prefilter_enabled=False,
            prefilter_max_article_ids=5000,
            vector_search_enabled=False,
        )
        assert cfg.prefilter_enabled is False
        assert cfg.vector_search_enabled is False
        assert cfg.prefilter_max_article_ids == 5000

    def test_prefilter_enabled_must_be_bool(self):
        with pytest.raises(ValueError, match="bool"):
            RetrievalConfig(prefilter_enabled="true")

    def test_prefilter_max_article_ids_must_be_positive_int(self):
        with pytest.raises(ValueError, match=">= 1"):
            RetrievalConfig(prefilter_max_article_ids=0)
        with pytest.raises(ValueError, match=">= 1"):
            RetrievalConfig(prefilter_max_article_ids=-5)
        with pytest.raises(ValueError, match="integer"):
            RetrievalConfig(prefilter_max_article_ids="100")


# =========================================================================== #
# SubquerySearchRequest propagation
# =========================================================================== #

class TestSubquerySearchRequestPropagation:
    def test_prefilter_ids_appear_in_request(self):
        subquery = Subquery(
            id="sq1", question="Q", semantic_query="SQ", keyword_query="KQ",
            entities_and_aliases=(), date_range="2024-01-01",
            metadata_filters={"risk.region": "SouthAsia"}, priority="MEDIUM",
            dependencies=(), purpose="test", expected_evidence=(),
            relevance_to_original_query="relevant",
        )
        requests = HybridRetrievalPipeline(
            embedder=MagicMock(), backend=MagicMock(), config=RetrievalConfig()
        )._build_search_requests([subquery], {}, prefilter_by_id={"sq1": [10, 20]})
        assert requests[0].prefilter_article_ids == [10, 20]

    def test_missing_prefilter_key_means_none(self):
        subquery = _make_subquery("sq1", {})
        requests = HybridRetrievalPipeline(
            embedder=MagicMock(), backend=MagicMock(), config=RetrievalConfig()
        )._build_search_requests([subquery], {}, prefilter_by_id={})
        assert requests[0].prefilter_article_ids is None


class TestZeroHitPrefilterFallback:
    def _capture_pipeline(self, prefilter_result, subqueries):
        captured = []
        backend = _mock_backend_with_batch(
            lambda requests: (
                captured.extend(requests),
                [SubquerySearchResult(subquery_id=request.subquery_id) for request in requests],
            )[1]
        )
        backend.prefilter_metadata.return_value = prefilter_result
        config = RetrievalConfig(vector_search_enabled=False)
        pipeline = _make_pipeline(backend, subqueries, config=config)
        return pipeline, captured

    def test_zero_hit_clears_filters_and_omits_empty_terms(self):
        subquery = _make_subquery("sq1", {"risk.region": "SouthAsia"})
        pipeline, captured = self._capture_pipeline({"sq1": []}, [subquery])

        pack = pipeline.retrieve(_make_minimal_plan(subquery))

        request = captured[0]
        assert request.metadata_filters == {}
        assert request.prefilter_article_ids is None
        body = OpenSearchHTTPBackend._bm25_query_body(
            request.keyword_query,
            request.metadata_filters,
            prefilter_article_ids=request.prefilter_article_ids,
        )
        assert body == {
            "multi_match": {
                "query": request.keyword_query,
                "fields": ["heading^3", "chunk_text"],
                "type": "best_fields",
            }
        }
        assert "sq1:zero_hits:metadata_bypassed" in pack.degradations

    def test_non_empty_prefilter_preserves_filters_and_ids(self):
        subquery = _make_subquery("sq1", {"risk.region": "SouthAsia"})
        pipeline, captured = self._capture_pipeline({"sq1": [10, 20]}, [subquery])

        pipeline.retrieve(_make_minimal_plan(subquery))

        request = captured[0]
        assert request.metadata_filters == {"risk.region": "SouthAsia"}
        assert request.prefilter_article_ids == [10, 20]

    def test_mixed_subqueries_isolate_zero_hit_fallback(self):
        first = _make_subquery("sq1", {"risk.region": "SouthAsia"})
        second = _make_subquery("sq2", {"risk.region": "Europe"})
        pipeline, captured = self._capture_pipeline(
            {"sq1": [], "sq2": [30]}, [first, second]
        )
        branch = AnalysisBranch(branch="test", importance="MEDIUM", subqueries=(first, second))
        plan = _make_minimal_plan(first)
        plan = replace(plan, analysis_branches=(branch,), suggested_retrieval_order=("sq1", "sq2"))

        pack = pipeline.retrieve(plan)

        requests = {request.subquery_id: request for request in captured}
        assert requests["sq1"].metadata_filters == {}
        assert requests["sq1"].prefilter_article_ids is None
        assert requests["sq2"].metadata_filters == {"risk.region": "Europe"}
        assert requests["sq2"].prefilter_article_ids == [30]
        assert "sq1:zero_hits:metadata_bypassed" in pack.degradations
        assert not any("sq2:zero_hits" in item for item in pack.degradations)


# =========================================================================== #
# Metrics
# =========================================================================== #

class TestMetricsTracking:
    def test_default_values(self):
        m = RetrievalMetrics()
        assert m.prefilter_s == 0.0
        assert m.prefilter_requests == 0
        assert m.prefilter_degraded is False
        assert m.vector_search_enabled is True
        assert m.vector_search_skipped is False

    def test_to_dict(self):
        m = RetrievalMetrics(prefilter_s=0.5, prefilter_requests=1, prefilter_degraded=True)
        d = m.to_dict()
        assert d["prefilter_s"] == 0.5
        assert d["prefilter_requests"] == 1
        assert d["prefilter_degraded"] is True
        assert d["vector_search_enabled"] is True
        assert d["vector_search_skipped"] is False


# =========================================================================== #
# AppConfig wiring
# =========================================================================== #

class TestAppConfigPrefilter:
    def test_appconfig_defaults(self):
        from rag_pipeline_updated.app_support import AppConfig
        cfg = AppConfig()
        assert cfg.prefilter_enabled is True
        assert cfg.prefilter_max_article_ids == 20000
        assert cfg.vector_search_enabled is True

    def test_retrieval_config_includes_knobs(self):
        from rag_pipeline_updated.app_support import AppConfig
        assert AppConfig().retrieval_config().prefilter_enabled is True

    def test_custom_values_passed_through(self):
        from rag_pipeline_updated.app_support import AppConfig
        cfg = AppConfig(
            prefilter_enabled=False,
            prefilter_max_article_ids=5000,
            vector_search_enabled=False,
        )
        assert cfg.retrieval_config().prefilter_enabled is False
        assert cfg.retrieval_config().prefilter_max_article_ids == 5000
        assert cfg.retrieval_config().vector_search_enabled is False


class TestVectorSearchEnvMapping:
    def test_vector_search_enabled_reads_environment(self, monkeypatch):
        from news_backend.services.env_config import app_config_from_env

        monkeypatch.setenv("RAG_VECTOR_SEARCH_ENABLED", "false")
        cfg = app_config_from_env()
        assert cfg.vector_search_enabled is False
        assert cfg.retrieval_config().vector_search_enabled is False


# =========================================================================== #
# Backend prefilter_metadata (OpenSearch)
# =========================================================================== #

class TestOpenSearchBackendPrefilter:
    def _make_backend(self, mock_post_ndjson=None):
        config = OpenSearchRetrievalConfig(url="http://test:9200", index="gdelt-chunks")
        backend = OpenSearchHTTPBackend(config)
        if mock_post_ndjson is not None:
            backend._post_ndjson = mock_post_ndjson
        return backend

    def test_empty_filters_skips_query(self):
        backend = self._make_backend()
        result = backend.prefilter_metadata([_make_subquery("sq1", {})], max_article_ids=20000)
        assert result == {}

    def test_query_shape_uses_filter_clauses(self):
        captured = {"lines": None}
        def _capture(path, lines):
            captured["lines"] = list(lines)
            return {"responses": [{"hits": {"hits": []}}]}
        backend = self._make_backend(_capture)
        backend.prefilter_metadata([_make_subquery("sq1", {"risk.region": "SouthAsia"})], max_article_ids=20000)
        q = captured["lines"][1]
        assert "_source" in q
        assert "query" in q
        assert "filter" in q["query"]["bool"]

    def test_collapse_to_unique_article_ids(self):
        def _resp(path, lines):
            return {"responses": [{
                "hits": {"hits": [
                    {"_source": {"article_id": 1}}, {"_source": {"article_id": 2}},
                    {"_source": {"article_id": 1}}, {"_source": {"article_id": 3}},
                ]}}]}
        backend = self._make_backend(_resp)
        result = backend.prefilter_metadata([_make_subquery("sq1", {"risk.region": "SouthAsia"})], max_article_ids=20000)
        assert result == {"sq1": [1, 2, 3]}

    def test_empty_match_is_retained_for_match_none_search(self):
        def _resp(path, lines):
            return {"responses": [{"hits": {"hits": []}}]}
        backend = self._make_backend(_resp)
        result = backend.prefilter_metadata(
            [_make_subquery("sq1", {"risk.region": "NoSuchRegion"})],
            max_article_ids=20000,
        )
        assert result == {"sq1": []}

    def test_cap_enforced(self):
        def _resp(path, lines):
            return {"responses": [{"hits": {"hits": [{"_source": {"article_id": i}} for i in range(100)]}}]}
        backend = self._make_backend(_resp)
        result = backend.prefilter_metadata([_make_subquery("sq1", {"risk.region": "SouthAsia"})], max_article_ids=10)
        assert result["sq1"] == list(range(0, 10))

    def test_failure_raises_external_service_error(self):
        def _fail(path, lines):
            raise ExternalServiceError("network error")
        backend = self._make_backend(_fail)
        with pytest.raises(ExternalServiceError, match="network error"):
            backend.prefilter_metadata([_make_subquery("sq1", {"risk.region": "SouthAsia"})], max_article_ids=20000)

    def test_mismatched_response_count_raises(self):
        def _resp(path, lines):
            return {"responses": []}
        backend = self._make_backend(_resp)
        with pytest.raises(Exception):
            backend.prefilter_metadata([_make_subquery("sq1", {"risk.region": "SouthAsia"})], max_article_ids=20000)

    def test_per_subquery_results(self):
        def _resp(path, lines):
            return {"responses": [
                {"hits": {"hits": [{"_source": {"article_id": 1}}]}},
                {"hits": {"hits": [{"_source": {"article_id": 2}}]}},
            ]}
        backend = self._make_backend(_resp)
        subs = [_make_subquery("sq1", {"risk.region": "SouthAsia"}),
                _make_subquery("sq2", {"gdelt.actor1_country": "IND"})]
        result = backend.prefilter_metadata(subs, max_article_ids=20000)
        assert result == {"sq1": [1], "sq2": [2]}

    def test_per_subquery_error_raises_external_service_error(self):
        def _resp(path, lines):
            return {"responses": [
                {"error": {"reason": "simulated error"}},
                {"hits": {"hits": [{"_source": {"article_id": 42}}]}},
            ]}
        backend = self._make_backend(_resp)
        subs = [_make_subquery("sq1", {"risk.region": "SouthAsia"}),
                _make_subquery("sq2", {"gdelt.actor1_country": "IND"})]
        with pytest.raises(ExternalServiceError, match="simulated error"):
            backend.prefilter_metadata(subs, max_article_ids=20000)

    def test_timed_out_response_raises_external_service_error(self):
        def _resp(path, lines):
            return {"responses": [{"timed_out": True, "hits": {"hits": []}}]}
        backend = self._make_backend(_resp)
        with pytest.raises(ExternalServiceError, match="timed out"):
            backend.prefilter_metadata(
                [_make_subquery("sq1", {"risk.region": "SouthAsia"})],
                max_article_ids=20000,
            )

    def test_non_object_response_raises_external_service_error(self):
        def _resp(path, lines):
            return {"responses": ["not a dict"]}
        backend = self._make_backend(_resp)
        subs = [_make_subquery("sq1", {"risk.region": "SouthAsia"})]
        with pytest.raises(ExternalServiceError, match="not an object"):
            backend.prefilter_metadata(subs, max_article_ids=20000)

    def test_missing_hits_hits_list_raises_external_service_error(self):
        def _resp(path, lines):
            return {"responses": [{"hits": "not_a_list"}]}
        backend = self._make_backend(_resp)
        subs = [_make_subquery("sq1", {"risk.region": "SouthAsia"})]
        with pytest.raises(ExternalServiceError, match="missing hits.hits list"):
            backend.prefilter_metadata(subs, max_article_ids=20000)


# =========================================================================== #
# Regression: batch_hybrid_search propagates prefilter_article_ids into both
# BM25 and vector query bodies in the single _msearch payload.
# =========================================================================== #

class TestBatchHybridSearchPrefilterPropagation:
    def test_prefilter_ids_in_both_query_bodies(self):
        config = OpenSearchRetrievalConfig(url="http://test:9200", index="gdelt-chunks")
        backend = OpenSearchHTTPBackend(config)
        captured = {"lines": None}

        def _capture(path, lines):
            captured["lines"] = list(lines)
            # Return valid empty hits for 2 slots: bm25 + vector
            return {
                "responses": [
                    {"hits": {"hits": []}},  # bm25 slot
                    {"hits": {"hits": []}},  # vector slot
                ]
            }

        backend._post_ndjson = _capture
        backend._post = lambda path, body: {"responses": [
            {"hits": {"hits": []}}, {"hits": {"hits": []}}
        ]}

        req = SubquerySearchRequest(
            subquery_id="sq1",
            keyword_query="test keyword",
            metadata_filters={"risk.region": "SouthAsia"},
            bm25_size=20,
            vector=tuple([0.1] * 1024),
            vector_size=20,
            prefilter_article_ids=[10, 20],
        )
        backend.batch_hybrid_search([req])

        assert captured["lines"] is not None
        bm25_body = captured["lines"][1]
        vector_body = captured["lines"][3]

        assert bm25_body["query"]["bool"]["filter"] == [
            {"term": {"risk.region": "SouthAsia"}},
            {"terms": {"article_id": [10, 20]}},
        ]
        assert vector_body["query"]["bool"]["filter"] == [
            {"term": {"risk.region": "SouthAsia"}},
            {"terms": {"article_id": [10, 20]}},
        ]


class TestSanitizeMetadataFilters:
    """Unit coverage for sanitize_metadata_filters (T15): unknown planner
    filter keys are dropped and reported instead of failing the whole
    batch. build_filter_clauses stays strict as defense-in-depth for other
    callers -- this is the boundary that makes the unknown-key case
    non-fatal for HybridRetrievalPipeline.retrieve()."""

    def test_all_known_fields_pass_through_unchanged(self):
        clean, dropped = sanitize_metadata_filters(
            {"risk.region": "SouthAsia", "article_id": 42}
        )
        assert clean == {"risk.region": "SouthAsia", "article_id": 42}
        assert dropped == ()

    def test_unknown_field_is_dropped_and_reported(self):
        clean, dropped = sanitize_metadata_filters({"totally_made_up_field": "x"})
        assert clean == {}
        assert dropped == ("totally_made_up_field",)

    def test_mixed_known_and_unknown(self):
        clean, dropped = sanitize_metadata_filters(
            {"risk.region": "SouthAsia", "made_up": "x", "also_made_up": "y"}
        )
        assert clean == {"risk.region": "SouthAsia"}
        assert dropped == ("also_made_up", "made_up")  # sorted

    def test_empty_input(self):
        clean, dropped = sanitize_metadata_filters({})
        assert clean == {}
        assert dropped == ()

    def test_non_mapping_input_still_raises(self):
        with pytest.raises(RetrievalValidationError):
            sanitize_metadata_filters(["not", "a", "mapping"])

    def test_gone_fields_language_and_duplicate_cluster_id_are_dropped(self):
        """language and duplicate_cluster_id are 100% NULL across the live
        index (5,437,191/5,437,191 docs, measured directly against
        gdelt-chunks); a hard filter on either is a guaranteed silent
        zero-result, strictly worse than an unknown field. Removed from
        KEYWORD_FILTER_FIELDS -- confirm they now route through the
        drop-with-warning path rather than being accepted."""
        clean, dropped = sanitize_metadata_filters(
            {"language": "en", "duplicate_cluster_id": "abc"}
        )
        assert clean == {}
        assert dropped == ("duplicate_cluster_id", "language")


class TestPlannerPromptFilterVocabularyInSync:
    """The planner prompt's 'Legal metadata_filters fields' table (T16) must
    match ALLOWED_FILTER_FIELDS byte-for-byte -- a mismatch either lets the
    model invent fields that get silently dropped (harmless but wasted) or
    omits real fields the model could have used (silent capability loss).
    This is a permanent regression guard against exactly the drift that
    caused metadata_filters to go unused in the first place: the prompt
    showed `{}` and never enumerated any legal field."""

    @staticmethod
    def _prompt_text():
        prompt_path = os.path.join(
            os.path.dirname(__file__), "..",
            "rag_pipeline_updated", "prompts", "query_planner_v2.md",
        )
        with open(prompt_path) as fh:
            return fh.read()

    def _extract_group(self, md, label, next_label, noise=frozenset()):
        import re

        block = md[md.index(label): md.index(next_label)]
        found = set(re.findall(r"`([a-zA-Z0-9_.]+)`", block))
        return found - noise

    def test_keyword_fields_match(self):
        md = self._prompt_text()
        found = self._extract_group(md, "**Keyword fields**", "**Integer fields**")
        assert found == KEYWORD_FILTER_FIELDS

    def test_integer_fields_match(self):
        md = self._prompt_text()
        found = self._extract_group(
            md, "**Integer fields**", "**Float fields**",
            noise={"gt", "gte", "lt", "lte"},
        )
        assert found == INTEGER_FILTER_FIELDS

    def test_float_fields_match(self):
        md = self._prompt_text()
        found = self._extract_group(
            md, "**Float fields**", "**Date fields**",
            noise={"gt", "gte", "lt", "lte"},
        )
        assert found == FLOAT_FILTER_FIELDS

    def test_date_fields_match(self):
        md = self._prompt_text()
        found = self._extract_group(
            md, "**Date fields**", "**Geo field**",
            noise={"gt", "gte", "lt", "lte"},
        )
        assert found == DATE_FILTER_FIELDS

    def test_geo_field_matches(self):
        md = self._prompt_text()
        found = self._extract_group(
            md, "**Geo field**", "### Worked examples",
            noise={"lat", "lon", "distance"},
        )
        assert found == GEO_FILTER_FIELDS

    def test_metadata_filters_excluded_from_open_object_allowance(self):
        """metadata_filters must NOT be listed alongside the genuinely-open
        objects (interpreted_objective, time_scope, scenario_matrix) -- that
        sentence is exactly what caused the model to never learn any legal
        field name in the first place."""
        md = self._prompt_text()
        open_object_sentence_start = md.index("object-valued `interpreted_objective`")
        open_object_sentence = md[open_object_sentence_start: open_object_sentence_start + 300]
        assert "metadata_filters" not in open_object_sentence.split(".")[0] + "."
