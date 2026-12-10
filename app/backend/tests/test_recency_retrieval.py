from __future__ import annotations

from types import SimpleNamespace

from rag_pipeline_updated.coverage import CoverageAwareSelector, SelectionPolicy
from rag_pipeline_updated.retrieval import (
    RetrievalCandidate,
    RetrievalConfig,
    SearchHit,
    SubquerySearchRequest,
    _recency_degradation_reason,
)
from rag_pipeline_updated.retrieval_clients import OpenSearchHTTPBackend, OpenSearchRetrievalConfig


def _hit(doc_id: str, *, published_at=None, confidence=None, source_name=None, score=1.0):
    chunk_id = f"scraped_articles-{doc_id}-0000"
    source = {
        "chunk_id": chunk_id,
        "article_id": int(doc_id),
        "sourceurl": f"https://example.test/{doc_id}",
        "source_domain": "example.test",
        "chunk_number": 0,
        "chunk_count": 1,
        "content_hash": f"hash-{doc_id}",
        "heading": "Heading",
        "chunk_text": "Article text",
    }
    if published_at is not None:
        source["published_at"] = published_at
    if confidence is not None:
        source["published_at_confidence"] = confidence
    if source_name is not None:
        source["published_at_source"] = source_name
    return SearchHit.from_opensearch({"_id": chunk_id, "_score": score, "_source": source})


def test_recency_policy_defaults_off_and_has_bounded_defaults():
    config = RetrievalConfig()
    assert config.recency_policy_enabled is False
    assert config.recency_default_days == 90


def test_only_verified_normalized_publication_time_is_consumed():
    verified = _hit(
        "1", published_at="2026-08-01T00:00:00Z", confidence="verified", source_name="rss"
    )
    assert verified.verified_published_at is not None
    assert _hit("2", published_at="2026-08-01T00:00:00Z", confidence="low", source_name="rss").verified_published_at is None
    assert _hit("3", published_at="2026-08-01T00:00:00", confidence="verified", source_name="rss").verified_published_at is None
    # A scrape timestamp alone must never become publication time.
    scraped_only = _hit("4")
    object.__setattr__(scraped_only, "source", {"scraped_at": "2099-01-01T00:00:00Z"})
    assert scraped_only.verified_published_at is None


def test_recent_and_broad_lanes_share_one_msearch_and_broad_is_unbounded():
    backend = OpenSearchHTTPBackend(OpenSearchRetrievalConfig(index="gdelt-chunks"))
    captured = {}

    def post_ndjson(path, lines):
        captured["path"] = path
        captured["lines"] = lines
        return {"responses": [{"hits": {"hits": []}}, {"hits": {"hits": []}}]}

    backend._post_ndjson = post_ndjson
    request = SubquerySearchRequest(
        subquery_id="sq1",
        keyword_query="Myanmar",
        metadata_filters={},
        bm25_size=5,
        vector=None,
        vector_size=5,
        publication_range=("2026-06-03", "2026-09-01"),
        recent_lane=True,
    )
    result = backend.batch_hybrid_search([request])
    assert len(result) == 1
    assert captured["path"] == "gdelt-chunks/_msearch"
    assert len(captured["lines"]) == 4  # header/body for broad and recent
    broad_query = captured["lines"][1]["query"]
    recent_query = captured["lines"][3]["query"]
    assert "published_at" not in str(broad_query)
    assert "published_at" in str(recent_query)


def test_publication_ranges_include_the_entire_end_date_for_bm25_and_vector():
    backend = OpenSearchHTTPBackend(OpenSearchRetrievalConfig(index="gdelt-chunks"))
    publication_range = ("2026-06-03", "2026-09-01")

    bm25 = backend._bm25_query_body("Myanmar", {}, publication_range=publication_range)
    vector = backend._vector_query_body([0.1, 0.2], {}, 5, publication_range=publication_range)

    expected = {"gte": "2026-06-03", "lt": "2026-09-02"}
    assert {"range": {"published_at": expected}} in bm25["bool"]["filter"]
    assert {"range": {"published_at": expected}} in vector["bool"]["filter"]


def test_recent_readiness_degrades_for_unusable_publication_metadata():
    request = SubquerySearchRequest(
        subquery_id="sq1",
        keyword_query="Myanmar",
        metadata_filters={},
        bm25_size=5,
        vector=None,
        vector_size=5,
        recent_lane=True,
    )
    unusable = (
        _hit("1", published_at="not-a-date", confidence="verified", source_name="rss"),
        _hit("2", published_at="2026-08-01T00:00:00Z", confidence="low", source_name="rss"),
        _hit("3", published_at="2026-08-01T00:00:00Z", confidence="verified"),
        _hit("4"),
    )
    assert _recency_degradation_reason(
        policy_enabled=True, requests=(request,), hits=unusable
    ) == "publication_timestamp_unusable"
    assert _recency_degradation_reason(
        policy_enabled=True, requests=(request,), hits=()
    ) == "publication_timestamp_unusable"


def test_recent_readiness_does_not_degrade_when_a_verified_timestamp_is_usable():
    request = SubquerySearchRequest(
        subquery_id="sq1",
        keyword_query="Myanmar",
        metadata_filters={},
        bm25_size=5,
        vector=None,
        vector_size=5,
        recent_lane=True,
    )
    hits = (
        _hit("1", published_at="2026-08-01T00:00:00Z", confidence="verified", source_name="rss"),
        _hit("2", published_at="not-a-date", confidence="verified", source_name="rss"),
    )
    assert _recency_degradation_reason(
        policy_enabled=True, requests=(request,), hits=hits
    ) == ""


def test_selection_recency_is_bounded_by_relevance_floor():
    recent = RetrievalCandidate(hit=_hit("1", score=1.0), bm25_rank=1, vector_rank=None, rrf_score=1.0, rerank_score=1.0, subquery_ids=("sq",), recent_lane=True)
    strong_old = RetrievalCandidate(hit=_hit("2", score=2.0), bm25_rank=1, vector_rank=None, rrf_score=2.0, rerank_score=2.0, subquery_ids=("sq",))
    branch = SimpleNamespace(branch="b", importance="NORMAL", subqueries=(SimpleNamespace(id="sq"),))
    plan = SimpleNamespace(analysis_branches=(branch,))
    selected = CoverageAwareSelector(SelectionPolicy(recency_weight=0.5, recency_min_relevance_ratio=0.85)).select_global_evidence(
        (SimpleNamespace(subquery_id="sq", candidates=(recent, strong_old)),), plan, limit=1, max_per_source_domain=3
    )
    assert selected[0].hit.article_id == 2
