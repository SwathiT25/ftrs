"""T36: trusted channel (T14) at article grain.

Background: the T14 trusted channel is a small dedicated BM25 subsearch that
today (chunk grain) targets a genuinely *separate*
OpenSearch index (``OpenSearchRetrievalConfig.trusted_bm25_index``) filtered
on the qualified ``source_table`` constant ``raw.scraped_articles_trusted``
(``TRUSTED_SOURCE_TABLE``). At article grain there is no separate trusted
index -- trusted docs live in the SAME ``full-articles-v1`` index as
everything else, distinguished only by an unqualified ``source_table`` value
("scraped_articles_trusted") on documents already in the main index. This is
exactly what ``IndexGrainProfile.trusted_channel_shape`` /
``trusted_source_table_value`` (built and validated in earlier tasks) encode:
``"separate_index"`` / ``None`` for ``CHUNK_GRAIN_PROFILE``,
``"same_index_filtered"`` / ``"scraped_articles_trusted"`` for
``ARTICLE_GRAIN_PROFILE``.

This file proves, at both real call sites inside ``OpenSearchHTTPBackend``
(``trusted_bm25_search`` and ``batch_hybrid_search``'s trusted ``_msearch``
line):

  - Chunk grain (``CHUNK_GRAIN_PROFILE``, the default): target index
    resolution is byte-identical to today -- ``trusted_bm25_index or
    self.config.index`` -- and the ``source_table`` filter is still the
    qualified ``TRUSTED_SOURCE_TABLE`` constant. This is proven primarily by
    ``tests/test_trusted_bm25.py`` continuing to pass unedited; this file
    adds a couple of targeted byte-identical assertions of its own as a
    second proof.
  - Article grain (``ARTICLE_GRAIN_PROFILE``): target index is ALWAYS the
    main index, even when ``trusted_bm25_index`` is left at its stale/default
    string value ``"scraped_articles_trusted"`` -- because
    ``profile.trusted_channel_shape == "same_index_filtered"`` structurally
    forces this, not merely because the config happens to be null. This is
    the single most important assertion in this file: the profile wins over
    a leftover config value, so the correctness does not depend on nobody
    ever setting ``trusted_bm25_index`` at article grain. The ``source_table``
    filter clause is the unqualified ``"scraped_articles_trusted"`` (not
    ``"raw.scraped_articles_trusted"``), and prefilter IDs from the main-index
    metadata prefilter are included in the trusted subsearch body (since
    target index now equals the main index).

Out of scope, deliberately not touched here: ``RetrievalConfig``'s
``__post_init__`` validation for the widened ``str | None`` type is covered
by ``TestRetrievalConfigTrustedBm25IndexNullable`` below, mirroring
``tests/test_trusted_bm25.py::TestTrustedConfigValidation``'s existing
``test_trusted_bm25_index_must_be_string``.
"""

from __future__ import annotations

import os
import sys
from types import ModuleType
from unittest.mock import MagicMock

import pytest

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

# ── Minimal FastAPI / Pydantic stubs -- same pattern as
# test_trusted_bm25.py / test_bm25_grain_aware_fields.py /
# test_index_grain_source_projection.py. ── #


class _FastAPIStub:
    def __init__(self, **kwargs):
        pass

    def _route_decorator(self, *args, **kwargs):
        def decorator(func):
            return func

        return decorator

    get = post = delete = put = _route_decorator

    def add_middleware(self, *args, **kwargs):
        pass


class _BaseModel:
    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)

    def __init__(self, **data):
        for k, v in data.items():
            object.__setattr__(self, k, v)

    @property
    def model_fields(self):
        return {}


sys.modules["fastapi"] = ModuleType("fastapi")
sys.modules["fastapi"].FastAPI = _FastAPIStub
sys.modules["fastapi.middleware.cors"] = MagicMock()
sys.modules["pydantic"] = MagicMock()
sys.modules["pydantic"].BaseModel = _BaseModel
sys.modules["pydantic.main"] = MagicMock()
sys.modules["pydantic.fields"] = MagicMock()

from rag_pipeline_updated.index_profile import ARTICLE_GRAIN_PROFILE, CHUNK_GRAIN_PROFILE
from rag_pipeline_updated.retrieval import RetrievalConfig, SubquerySearchRequest
from rag_pipeline_updated.retrieval_clients import (
    TRUSTED_SOURCE_TABLE,
    OpenSearchHTTPBackend,
    OpenSearchRetrievalConfig,
)


# ===================================================================== #
# Helpers
# ===================================================================== #


def _backend(profile, trusted_bm25_index=None, mock_post=None, mock_post_ndjson=None) -> OpenSearchHTTPBackend:
    config = OpenSearchRetrievalConfig(
        url="http://test:9200", index="gdelt-chunks", trusted_bm25_index=trusted_bm25_index,
    )
    backend = OpenSearchHTTPBackend(config, profile=profile)
    if mock_post is not None:
        backend._post = mock_post
    if mock_post_ndjson is not None:
        backend._post_ndjson = mock_post_ndjson
    return backend


def _capture_post():
    captured: dict = {}

    def _post(path, body, **kw):
        captured["path"] = path
        captured["body"] = body
        return {"hits": {"hits": []}}

    return captured, _post


def _capture_post_ndjson(n_responses: int):
    captured: dict = {}

    def _post_ndjson(path, lines):
        captured["lines"] = list(lines)
        return {"responses": [{"hits": {"hits": []}} for _ in range(n_responses)]}

    return captured, _post_ndjson


def _source_table_filter(query_body: dict) -> str | None:
    """Extract the source_table term filter value from a _bm25_query_body
    result -- always wrapped in bool.filter since trusted searches always
    add this filter."""
    for clause in query_body["bool"]["filter"]:
        if "term" in clause and "source_table" in clause["term"]:
            return clause["term"]["source_table"]
    return None


def _prefilter_ids(query_body: dict) -> list | None:
    for clause in query_body["bool"]["filter"]:
        if "terms" in clause and "article_id" in clause["terms"]:
            return clause["terms"]["article_id"]
    return None


def _batch_request(*, prefilter_article_ids=None) -> SubquerySearchRequest:
    return SubquerySearchRequest(
        subquery_id="sq1",
        keyword_query="keyword",
        metadata_filters={},
        bm25_size=10,
        vector=None,
        vector_size=10,
        trusted_size=15,
        prefilter_article_ids=prefilter_article_ids,
    )


# ===================================================================== #
# 1. trusted_bm25_search: target index resolution
# ===================================================================== #


class TestTrustedBm25SearchTargetIndex:
    def test_chunk_grain_no_trusted_index_configured_falls_back_to_main(self):
        """Byte-identical to today: trusted_bm25_index=None -> main index."""
        captured, mock_post = _capture_post()
        backend = _backend(CHUNK_GRAIN_PROFILE, trusted_bm25_index=None, mock_post=mock_post)
        backend.trusted_bm25_search("query", {})
        assert captured["path"] == "gdelt-chunks/_search"

    def test_chunk_grain_with_trusted_index_configured_uses_separate_index(self):
        """Byte-identical to today: an explicitly configured trusted index is
        used verbatim at chunk grain (this is the "separate_index" shape)."""
        captured, mock_post = _capture_post()
        backend = _backend(
            CHUNK_GRAIN_PROFILE, trusted_bm25_index="custom_trusted", mock_post=mock_post,
        )
        backend.trusted_bm25_search("query", {})
        assert captured["path"] == "custom_trusted/_search"

    def test_article_grain_no_trusted_index_configured_uses_main(self):
        captured, mock_post = _capture_post()
        backend = _backend(ARTICLE_GRAIN_PROFILE, trusted_bm25_index=None, mock_post=mock_post)
        backend.trusted_bm25_search("query", {})
        assert captured["path"] == "gdelt-chunks/_search"

    def test_article_grain_ignores_stale_trusted_index_config_value(self):
        """THE critical assertion: at article grain, a stale/default
        trusted_bm25_index string value (e.g. the shipped default
        "scraped_articles_trusted") must NOT be used as a separate index --
        the profile's trusted_channel_shape ("same_index_filtered") forces
        the main index regardless, because there structurally is no
        separate trusted index at article grain. This must hold even though
        "scraped_articles_trusted" is itself a valid-looking index name that
        the old `trusted_bm25_index or self.config.index` logic would have
        happily used."""
        captured, mock_post = _capture_post()
        backend = _backend(
            ARTICLE_GRAIN_PROFILE,
            trusted_bm25_index="scraped_articles_trusted",
            mock_post=mock_post,
        )
        backend.trusted_bm25_search("query", {})
        assert captured["path"] == "gdelt-chunks/_search"
        assert captured["path"] != "scraped_articles_trusted/_search"


# ===================================================================== #
# 2. trusted_bm25_search: source_table filter value
# ===================================================================== #


class TestTrustedBm25SearchSourceTable:
    def test_chunk_grain_uses_qualified_constant(self):
        captured, mock_post = _capture_post()
        backend = _backend(CHUNK_GRAIN_PROFILE, mock_post=mock_post)
        backend.trusted_bm25_search("query", {})
        assert _source_table_filter(captured["body"]["query"]) == TRUSTED_SOURCE_TABLE
        assert TRUSTED_SOURCE_TABLE == "raw.scraped_articles_trusted"

    def test_article_grain_uses_unqualified_profile_value(self):
        captured, mock_post = _capture_post()
        backend = _backend(
            ARTICLE_GRAIN_PROFILE, trusted_bm25_index="scraped_articles_trusted", mock_post=mock_post,
        )
        backend.trusted_bm25_search("query", {})
        assert _source_table_filter(captured["body"]["query"]) == "scraped_articles_trusted"


# ===================================================================== #
# 3. trusted_bm25_search: prefilter ID propagation
# ===================================================================== #


class TestTrustedBm25SearchPrefilterIds:
    def test_article_grain_includes_main_index_prefilter_ids(self):
        """target_index now equals self.config.index at article grain, so
        prefilter IDs from the main-index metadata prefilter must be carried
        into the trusted subsearch body."""
        captured, mock_post = _capture_post()
        backend = _backend(
            ARTICLE_GRAIN_PROFILE, trusted_bm25_index="scraped_articles_trusted", mock_post=mock_post,
        )
        backend.trusted_bm25_search("query", {}, prefilter_article_ids=[1, 2, 3])
        assert _prefilter_ids(captured["body"]["query"]) == [1, 2, 3]

    def test_chunk_grain_with_separate_index_drops_prefilter_ids(self):
        """Byte-identical to today: when a genuinely separate trusted index
        is configured at chunk grain, main-index prefilter IDs are not valid
        constraints there and must be dropped."""
        captured, mock_post = _capture_post()
        backend = _backend(
            CHUNK_GRAIN_PROFILE, trusted_bm25_index="custom_trusted", mock_post=mock_post,
        )
        backend.trusted_bm25_search("query", {}, prefilter_article_ids=[1, 2, 3])
        assert _prefilter_ids(captured["body"]["query"]) is None


# ===================================================================== #
# 4. batch_hybrid_search's trusted _msearch line: target index resolution
# ===================================================================== #


class TestBatchHybridSearchTrustedLineTargetIndex:
    def test_chunk_grain_no_trusted_index_configured_falls_back_to_main(self):
        captured, mock_post_ndjson = _capture_post_ndjson(2)
        backend = _backend(
            CHUNK_GRAIN_PROFILE, trusted_bm25_index=None, mock_post_ndjson=mock_post_ndjson,
        )
        backend.batch_hybrid_search([_batch_request()])
        # lines = [bm25 header, bm25 body, trusted header, trusted body]
        assert captured["lines"][2] == {"index": "gdelt-chunks"}

    def test_chunk_grain_with_trusted_index_configured_uses_separate_index(self):
        captured, mock_post_ndjson = _capture_post_ndjson(2)
        backend = _backend(
            CHUNK_GRAIN_PROFILE, trusted_bm25_index="custom_trusted", mock_post_ndjson=mock_post_ndjson,
        )
        backend.batch_hybrid_search([_batch_request()])
        assert captured["lines"][2] == {"index": "custom_trusted"}

    def test_article_grain_ignores_stale_trusted_index_config_value(self):
        """Same critical assertion as trusted_bm25_search, for the batched
        _msearch trusted line: the profile wins over a leftover config
        value, forcing the main index."""
        captured, mock_post_ndjson = _capture_post_ndjson(2)
        backend = _backend(
            ARTICLE_GRAIN_PROFILE,
            trusted_bm25_index="scraped_articles_trusted",
            mock_post_ndjson=mock_post_ndjson,
        )
        backend.batch_hybrid_search([_batch_request()])
        assert captured["lines"][2] == {"index": "gdelt-chunks"}
        assert captured["lines"][2] != {"index": "scraped_articles_trusted"}


# ===================================================================== #
# 5. batch_hybrid_search's trusted _msearch line: source_table filter value
# ===================================================================== #


class TestBatchHybridSearchTrustedLineSourceTable:
    def test_chunk_grain_uses_qualified_constant(self):
        captured, mock_post_ndjson = _capture_post_ndjson(2)
        backend = _backend(CHUNK_GRAIN_PROFILE, mock_post_ndjson=mock_post_ndjson)
        backend.batch_hybrid_search([_batch_request()])
        trusted_body = captured["lines"][3]
        assert _source_table_filter(trusted_body["query"]) == TRUSTED_SOURCE_TABLE

    def test_article_grain_uses_unqualified_profile_value(self):
        captured, mock_post_ndjson = _capture_post_ndjson(2)
        backend = _backend(
            ARTICLE_GRAIN_PROFILE,
            trusted_bm25_index="scraped_articles_trusted",
            mock_post_ndjson=mock_post_ndjson,
        )
        backend.batch_hybrid_search([_batch_request()])
        trusted_body = captured["lines"][3]
        assert _source_table_filter(trusted_body["query"]) == "scraped_articles_trusted"


# ===================================================================== #
# 6. batch_hybrid_search's trusted _msearch line: prefilter ID propagation
# ===================================================================== #


class TestBatchHybridSearchTrustedLinePrefilterIds:
    def test_article_grain_includes_main_index_prefilter_ids(self):
        captured, mock_post_ndjson = _capture_post_ndjson(2)
        backend = _backend(
            ARTICLE_GRAIN_PROFILE,
            trusted_bm25_index="scraped_articles_trusted",
            mock_post_ndjson=mock_post_ndjson,
        )
        backend.batch_hybrid_search([_batch_request(prefilter_article_ids=[7, 8])])
        trusted_body = captured["lines"][3]
        assert _prefilter_ids(trusted_body["query"]) == [7, 8]

    def test_chunk_grain_with_separate_index_drops_prefilter_ids(self):
        captured, mock_post_ndjson = _capture_post_ndjson(2)
        backend = _backend(
            CHUNK_GRAIN_PROFILE, trusted_bm25_index="custom_trusted", mock_post_ndjson=mock_post_ndjson,
        )
        backend.batch_hybrid_search([_batch_request(prefilter_article_ids=[7, 8])])
        trusted_body = captured["lines"][3]
        assert _prefilter_ids(trusted_body["query"]) is None


# ===================================================================== #
# 7. RetrievalConfig.__post_init__: trusted_bm25_index widened to str | None
# ===================================================================== #


class TestRetrievalConfigTrustedBm25IndexNullable:
    """Mirrors tests/test_trusted_bm25.py::TestTrustedConfigValidation's
    existing test_trusted_bm25_index_must_be_string, extended for the new
    None case (T36 widens the type to str | None without changing the
    default)."""

    def test_none_accepted(self):
        cfg = RetrievalConfig(trusted_bm25_index=None)
        assert cfg.trusted_bm25_index is None

    def test_valid_string_still_accepted(self):
        cfg = RetrievalConfig(trusted_bm25_index="my_trusted_index")
        assert cfg.trusted_bm25_index == "my_trusted_index"

    def test_default_unchanged(self):
        cfg = RetrievalConfig()
        assert cfg.trusted_bm25_index == "scraped_articles_trusted"

    def test_invalid_type_still_rejected(self):
        with pytest.raises(ValueError, match="string"):
            RetrievalConfig(trusted_bm25_index=123)
