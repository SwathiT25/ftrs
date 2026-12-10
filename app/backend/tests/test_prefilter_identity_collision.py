"""T38: identity fix for the metadata prefilter's article_id-collision bug.

Background (see .pair/plan.md's T38 entry and .pair/log.md's "T38 scoping"
for the full trace): at article grain (``full-articles-v1``, T36's
``same_index_filtered`` trusted-channel shape), ``scraped_articles`` and
``scraped_articles_trusted`` share ONE OpenSearch index, and a bare integer
``article_id`` is NOT a safe identity/dedupe/collapse key across them --
``scraped_articles-1`` and ``scraped_articles_trusted-1`` are two different
real documents that can share ``article_id == 1``. Before this fix, both the
server-side ``collapse: {"field": "article_id"}`` clause and the client-side
``_prefilter_hits_to_article_ids`` collector conflated the two into one
result, and the resulting bare ``article_id`` list fed into
``_bm25_query_body``/``_vector_query_body``'s ``{"terms": {"article_id":
[...]}}`` filter with no source_table qualifier -- so even a correctly-scoped
prefilter would over-broadly match the WRONG table's document sharing that
numeric id downstream.

The fix (three parts, composing):
  1. ``prefilter_metadata``'s OpenSearch ``collapse`` clause is now gated on
     ``profile.trusted_channel_shape`` -- omitted entirely at article grain
     (``same_index_filtered``), kept exactly as before at chunk grain
     (``separate_index``).
  2. A new sibling collector, ``_prefilter_hits_to_doc_ids``, collapses on
     the source_table-qualified ``doc_id`` (the real OpenSearch ``_id``,
     ``f"{source_table}-{article_id}"`` by construction, T32) instead of bare
     ``article_id``. ``prefilter_metadata`` picks whichever collector matches
     the grain.
  3. ``_bm25_query_body``/``_vector_query_body``'s ``prefilter_article_ids``
     parameter widens to accept ``Sequence[int] | Sequence[str] | None``: an
     int sequence still produces ``{"terms": {"article_id": [...]}}``
     (byte-identical to pre-T38); a string sequence produces
     ``{"terms": {"_id": [...]}}`` instead.

Chunk grain is architecturally immune to this specific bug (trusted docs
live in a wholly separate OpenSearch index there, T14's ``separate_index``
shape) and must stay completely byte-identical -- proven here by (a) the
full existing ``tests/test_metadata_prefilter.py`` suite (zero edits, run
separately as the primary byte-identical proof) and (b) this file's own
chunk-grain-path assertions.

Do not touch social pipeline, apply live services, or commit.
"""

from __future__ import annotations

import sys
import os

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

import pytest

from rag_pipeline_updated.contracts import Subquery
from rag_pipeline_updated.index_profile import ARTICLE_GRAIN_PROFILE, CHUNK_GRAIN_PROFILE
from rag_pipeline_updated.retrieval import (
    RetrievalValidationError,
    SearchHit,
    _prefilter_hits_to_article_ids,
    _prefilter_hits_to_doc_ids,
)
from rag_pipeline_updated.retrieval_clients import (
    OpenSearchHTTPBackend,
    OpenSearchRetrievalConfig,
)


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


def _backend(profile, mock_post_ndjson=None) -> OpenSearchHTTPBackend:
    config = OpenSearchRetrievalConfig(url="http://test:9200", index="full-articles-v1")
    backend = OpenSearchHTTPBackend(config, profile=profile)
    if mock_post_ndjson is not None:
        backend._post_ndjson = mock_post_ndjson
    return backend


def _capture_post_ndjson(responses):
    captured: dict = {}

    def _post_ndjson(path, lines):
        captured["lines"] = list(lines)
        return {"responses": responses}

    return captured, _post_ndjson


# =========================================================================== #
# 1. _prefilter_hits_to_doc_ids: collision-safe collector, direct unit test
# =========================================================================== #


class TestPrefilterHitsToDocIds:
    def test_same_article_id_different_source_table_both_survive(self):
        """The exact collision scenario: article_id=1 exists in both tables
        as two different real documents (T30/T37 already confirmed this
        against the live index) -- both must survive as distinct doc_ids."""
        hit_a = type("H", (), {"article_id": 1, "doc_id": "scraped_articles-1"})()
        hit_b = type("H", (), {"article_id": 1, "doc_id": "scraped_articles_trusted-1"})()
        result = _prefilter_hits_to_doc_ids([hit_a, hit_b], cap=20)
        assert result == ["scraped_articles-1", "scraped_articles_trusted-1"]
        assert len(result) == 2  # not collapsed to one

    def test_true_duplicate_doc_id_still_collapses(self):
        hit_a = type("H", (), {"article_id": 1, "doc_id": "scraped_articles-1"})()
        hit_b = type("H", (), {"article_id": 1, "doc_id": "scraped_articles-1"})()
        assert _prefilter_hits_to_doc_ids([hit_a, hit_b], cap=20) == ["scraped_articles-1"]

    def test_empty_hits(self):
        assert _prefilter_hits_to_doc_ids([], cap=50) == []

    def test_cap_validation(self):
        hit = type("H", (), {"article_id": 1, "doc_id": "scraped_articles-1"})()
        with pytest.raises(ValueError, match="cap must be >= 1"):
            _prefilter_hits_to_doc_ids([hit], cap=0)

    def test_cap_enforced_preserves_first_occurrence_order(self):
        hits = [
            type("H", (), {"article_id": i, "doc_id": f"scraped_articles-{i}"})()
            for i in range(100)
        ]
        result = _prefilter_hits_to_doc_ids(hits, cap=10)
        assert result == [f"scraped_articles-{i}" for i in range(10)]

    def test_sibling_article_id_collector_unaffected(self):
        """_prefilter_hits_to_article_ids (chunk grain's collector) is
        untouched -- still bare-article_id, still collapses cross-table
        collisions (that IS its documented limitation; it's simply never
        invoked at article grain anymore)."""
        hit_a = type("H", (), {"article_id": 1, "doc_id": "scraped_articles-1"})()
        hit_b = type("H", (), {"article_id": 1, "doc_id": "scraped_articles_trusted-1"})()
        assert _prefilter_hits_to_article_ids([hit_a, hit_b], cap=20) == [1]


# =========================================================================== #
# 2. End-to-end through prefilter_metadata: both hits survive distinctly
# =========================================================================== #


class TestPrefilterMetadataArticleGrainCollision:
    def test_both_source_tables_survive_as_distinct_doc_ids(self):
        """The DONE WHEN scenario: one hit from scraped_articles and one from
        scraped_articles_trusted, sharing article_id=1, run through the real
        prefilter_metadata path at article grain."""
        responses = [
            {
                "hits": {
                    "hits": [
                        {"_id": "scraped_articles-1", "_source": {"article_id": 1}},
                        {"_id": "scraped_articles_trusted-1", "_source": {"article_id": 1}},
                    ]
                }
            }
        ]
        captured, mock_post_ndjson = _capture_post_ndjson(responses)
        backend = _backend(ARTICLE_GRAIN_PROFILE, mock_post_ndjson=mock_post_ndjson)

        result = backend.prefilter_metadata(
            [_make_subquery("sq1", {"source_domain": "reuters.com"})],
            max_article_ids=20000,
            profile=ARTICLE_GRAIN_PROFILE,
        )

        assert result == {"sq1": ["scraped_articles-1", "scraped_articles_trusted-1"]}
        assert len(result["sq1"]) == 2  # not collapsed to one

    def test_missing_id_raises_external_service_error(self):
        from rag_pipeline_updated.retrieval import ExternalServiceError

        responses = [{"hits": {"hits": [{"_source": {"article_id": 1}}]}}]  # no "_id"
        captured, mock_post_ndjson = _capture_post_ndjson(responses)
        backend = _backend(ARTICLE_GRAIN_PROFILE, mock_post_ndjson=mock_post_ndjson)
        with pytest.raises(ExternalServiceError, match="_id"):
            backend.prefilter_metadata(
                [_make_subquery("sq1", {"source_domain": "reuters.com"})],
                max_article_ids=20000,
                profile=ARTICLE_GRAIN_PROFILE,
            )


# =========================================================================== #
# 3. Downstream filter clause: doc_id strings -> {"terms": {"_id": [...]}}
# =========================================================================== #


class TestDownstreamFilterClauseTargetsDocIds:
    def test_bm25_query_body_with_doc_id_strings_uses_id_terms(self):
        body = OpenSearchHTTPBackend._bm25_query_body(
            "test query",
            {},
            prefilter_article_ids=["scraped_articles-1", "scraped_articles_trusted-1"],
            profile=ARTICLE_GRAIN_PROFILE,
        )
        assert body["bool"]["filter"] == [
            {"terms": {"_id": ["scraped_articles-1", "scraped_articles_trusted-1"]}}
        ]
        # Must NOT be the bare article_id clause, which would also match
        # either table's document sharing that numeric id.
        assert "article_id" not in str(body["bool"]["filter"])

    def test_vector_query_body_with_doc_id_strings_uses_id_terms(self):
        body = OpenSearchHTTPBackend._vector_query_body(
            [0.1] * 10,
            {},
            20,
            prefilter_article_ids=["scraped_articles-1", "scraped_articles_trusted-1"],
            profile=ARTICLE_GRAIN_PROFILE,
        )
        assert body["bool"]["filter"] == [
            {"terms": {"_id": ["scraped_articles-1", "scraped_articles_trusted-1"]}}
        ]
        assert "article_id" not in str(body["bool"]["filter"])

    def test_bm25_query_body_with_int_article_ids_unchanged(self):
        """New test (plan.md-required): a list[int] through the WIDENED
        parameter still produces the article_id clause, not _id -- proving
        the type-branch distinguishes int-vs-str rather than accidentally
        changing chunk grain's clause shape."""
        body = OpenSearchHTTPBackend._bm25_query_body(
            "test query", {}, prefilter_article_ids=[10, 20]
        )
        assert body["bool"]["filter"] == [{"terms": {"article_id": [10, 20]}}]
        assert "_id" not in body["bool"]["filter"][0]["terms"]

    def test_vector_query_body_with_int_article_ids_unchanged(self):
        body = OpenSearchHTTPBackend._vector_query_body(
            [0.1] * 10, {}, 20, prefilter_article_ids=[10, 20]
        )
        assert body["bool"]["filter"] == [{"terms": {"article_id": [10, 20]}}]
        assert "_id" not in body["bool"]["filter"][0]["terms"]

    def test_empty_prefilter_article_ids_falls_back_to_article_id_clause(self):
        """Judgment call (T38, logged in .pair/log.md): an empty sequence
        carries no type information, so it falls into the article_id-keyed
        branch -- byte-identical to pre-T38's only behavior for an empty
        list. Functionally equivalent either way since an empty `terms`
        filter matches zero documents regardless of field name."""
        body = OpenSearchHTTPBackend._bm25_query_body(
            "test query", {}, prefilter_article_ids=[]
        )
        assert body["bool"]["filter"] == [{"terms": {"article_id": []}}]


# =========================================================================== #
# 4. Collapse-clause gating: article grain omits it, chunk grain keeps it
# =========================================================================== #


class TestCollapseClauseGating:
    def test_article_grain_omits_collapse(self):
        captured, mock_post_ndjson = _capture_post_ndjson(
            [{"hits": {"hits": []}}]
        )
        backend = _backend(ARTICLE_GRAIN_PROFILE, mock_post_ndjson=mock_post_ndjson)
        backend.prefilter_metadata(
            [_make_subquery("sq1", {"source_domain": "reuters.com"})],
            max_article_ids=20000,
            profile=ARTICLE_GRAIN_PROFILE,
        )
        query_body = captured["lines"][1]
        assert "collapse" not in query_body

    def test_chunk_grain_keeps_collapse_exactly_as_today(self):
        captured, mock_post_ndjson = _capture_post_ndjson(
            [{"hits": {"hits": []}}]
        )
        backend = _backend(CHUNK_GRAIN_PROFILE, mock_post_ndjson=mock_post_ndjson)
        backend.prefilter_metadata(
            [_make_subquery("sq1", {"risk.region": "SouthAsia"})],
            max_article_ids=20000,
            profile=CHUNK_GRAIN_PROFILE,
        )
        query_body = captured["lines"][1]
        assert "collapse" in query_body
        assert query_body["collapse"] == {"field": "article_id"}

    def test_default_profile_arg_is_chunk_grain_keeps_collapse(self):
        """prefilter_metadata's profile= default (CHUNK_GRAIN_PROFILE) must
        keep pre-T38 behavior for any caller that omits profile= entirely
        (mirrors tests/test_metadata_prefilter.py's own unbound-call
        convention -- not re-testing that off-limits file, just confirming
        the default itself is chunk-shaped)."""
        captured, mock_post_ndjson = _capture_post_ndjson(
            [{"hits": {"hits": []}}]
        )
        backend = _backend(CHUNK_GRAIN_PROFILE, mock_post_ndjson=mock_post_ndjson)
        backend.prefilter_metadata(
            [_make_subquery("sq1", {"risk.region": "SouthAsia"})],
            max_article_ids=20000,
        )
        query_body = captured["lines"][1]
        assert "collapse" in query_body
