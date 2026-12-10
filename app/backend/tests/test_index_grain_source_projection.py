"""T39.6: offline tests proving every live OpenSearch query body's ``_source``
field-projection list is grain-correct, not just hit-parsing (T39.5's scope).

Background: review 025 found that T39.5 wired ``IndexGrainProfile`` into
hit-PARSING only (``SearchHit.from_opensearch(..., profile=...)``). Every live
search body built by ``OpenSearchHTTPBackend`` still hardcoded
``"_source": list(SOURCE_FIELDS)`` (the module-level chunk-grain field list) at
6 call sites, so ``RAG_INDEX_GRAIN=article`` still failed every query -- not on
the chunk_id parsing bug T39.5 fixed, but because OpenSearch would never
return article grain's required fields (url/content/title/...) in the
response ``_source`` in the first place.

This file proves each of the 6 call sites now requests
``self.profile.source_fields`` instead:
  - ``bm25_search``
  - ``trusted_bm25_search``
  - ``vector_search``
  - the 3 line-builders inside ``batch_hybrid_search``'s ``_msearch`` NDJSON
    (bm25 / vector / trusted subsearch bodies)

Each is checked at both grains:
  - chunk grain (``CHUNK_GRAIN_PROFILE``, the default): the ``_source`` list
    must be byte-identical to the pre-existing module-level ``SOURCE_FIELDS``
    constant -- proving this change did not alter today's live behaviour.
  - article grain (``ARTICLE_GRAIN_PROFILE``): the ``_source`` list must equal
    ``ARTICLE_GRAIN_PROFILE.source_fields`` (includes url/content/title/gkg/
    gdelt/mentions per index_profile.py's ``_ARTICLE_SOURCE_FIELDS``).

Out of scope, deliberately not touched/asserted here (T39.6's own scope,
plan.md): ``mget_chunks`` (still hardcodes ``SOURCE_FIELDS`` -- T34 already
guarantees it is never invoked at article grain) and the prefilter's dynamic
``source_fields`` construction (``sorted({"article_id", *metadata_filters})``,
a different, already-dynamic, grain-neutral mechanism left for T37).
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

# ── Minimal FastAPI / Pydantic stubs -- same pattern as test_trusted_bm25.py
# / test_index_grain_pipeline_wiring.py. ── #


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
from rag_pipeline_updated.retrieval import SubquerySearchRequest
from rag_pipeline_updated.retrieval_clients import (
    SOURCE_FIELDS,
    OpenSearchHTTPBackend,
    OpenSearchRetrievalConfig,
)


# ===================================================================== #
# Helpers
# ===================================================================== #


def _backend(profile, mock_post=None, mock_post_ndjson=None) -> OpenSearchHTTPBackend:
    config = OpenSearchRetrievalConfig(url="http://test:9200", index="gdelt-chunks")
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


PROFILES = pytest.mark.parametrize(
    "profile,expected_fields",
    [
        pytest.param(CHUNK_GRAIN_PROFILE, tuple(SOURCE_FIELDS), id="chunk"),
        pytest.param(ARTICLE_GRAIN_PROFILE, ARTICLE_GRAIN_PROFILE.source_fields, id="article"),
    ],
)


# ===================================================================== #
# 1. bm25_search
# ===================================================================== #


class TestBm25SearchSourceProjection:
    @PROFILES
    def test_source_fields_match_profile(self, profile, expected_fields):
        captured, mock_post = _capture_post()
        backend = _backend(profile, mock_post=mock_post)
        backend.bm25_search("query", {}, 10)
        assert captured["body"]["_source"] == list(expected_fields)

    def test_chunk_grain_byte_identical_to_source_fields_constant(self):
        captured, mock_post = _capture_post()
        backend = _backend(CHUNK_GRAIN_PROFILE, mock_post=mock_post)
        backend.bm25_search("query", {}, 10)
        assert captured["body"]["_source"] == list(SOURCE_FIELDS)


# ===================================================================== #
# 2. trusted_bm25_search
# ===================================================================== #


class TestTrustedBm25SearchSourceProjection:
    @PROFILES
    def test_source_fields_match_profile(self, profile, expected_fields):
        captured, mock_post = _capture_post()
        backend = _backend(profile, mock_post=mock_post)
        backend.trusted_bm25_search("query", {})
        assert captured["body"]["_source"] == list(expected_fields)

    def test_chunk_grain_byte_identical_to_source_fields_constant(self):
        captured, mock_post = _capture_post()
        backend = _backend(CHUNK_GRAIN_PROFILE, mock_post=mock_post)
        backend.trusted_bm25_search("query", {})
        assert captured["body"]["_source"] == list(SOURCE_FIELDS)


# ===================================================================== #
# 3. vector_search
# ===================================================================== #


class TestVectorSearchSourceProjection:
    @PROFILES
    def test_source_fields_match_profile(self, profile, expected_fields):
        captured, mock_post = _capture_post()
        backend = _backend(profile, mock_post=mock_post)
        backend.vector_search([0.1, 0.2, 0.3, 0.4], {}, 10)
        assert captured["body"]["_source"] == list(expected_fields)

    def test_chunk_grain_byte_identical_to_source_fields_constant(self):
        captured, mock_post = _capture_post()
        backend = _backend(CHUNK_GRAIN_PROFILE, mock_post=mock_post)
        backend.vector_search([0.1, 0.2, 0.3, 0.4], {}, 10)
        assert captured["body"]["_source"] == list(SOURCE_FIELDS)


# ===================================================================== #
# 4-6. batch_hybrid_search's _msearch line-builders: bm25 / vector / trusted
# ===================================================================== #


def _batch_request(*, with_vector: bool, with_trusted: bool) -> SubquerySearchRequest:
    return SubquerySearchRequest(
        subquery_id="sq1",
        keyword_query="keyword",
        metadata_filters={},
        bm25_size=10,
        vector=(0.1, 0.2, 0.3, 0.4) if with_vector else None,
        vector_size=10,
        trusted_size=15 if with_trusted else None,
    )


class TestBatchHybridSearchBm25LineSourceProjection:
    @PROFILES
    def test_source_fields_match_profile(self, profile, expected_fields):
        captured, mock_post_ndjson = _capture_post_ndjson(1)
        backend = _backend(profile, mock_post_ndjson=mock_post_ndjson)
        backend.batch_hybrid_search([_batch_request(with_vector=False, with_trusted=False)])
        # lines = [bm25 header, bm25 body]
        bm25_body = captured["lines"][1]
        assert bm25_body["_source"] == list(expected_fields)

    def test_chunk_grain_byte_identical_to_source_fields_constant(self):
        captured, mock_post_ndjson = _capture_post_ndjson(1)
        backend = _backend(CHUNK_GRAIN_PROFILE, mock_post_ndjson=mock_post_ndjson)
        backend.batch_hybrid_search([_batch_request(with_vector=False, with_trusted=False)])
        assert captured["lines"][1]["_source"] == list(SOURCE_FIELDS)


class TestBatchHybridSearchVectorLineSourceProjection:
    @PROFILES
    def test_source_fields_match_profile(self, profile, expected_fields):
        captured, mock_post_ndjson = _capture_post_ndjson(2)
        backend = _backend(profile, mock_post_ndjson=mock_post_ndjson)
        backend.batch_hybrid_search([_batch_request(with_vector=True, with_trusted=False)])
        # lines = [bm25 header, bm25 body, vector header, vector body]
        vector_body = captured["lines"][3]
        assert vector_body["_source"] == list(expected_fields)

    def test_chunk_grain_byte_identical_to_source_fields_constant(self):
        captured, mock_post_ndjson = _capture_post_ndjson(2)
        backend = _backend(CHUNK_GRAIN_PROFILE, mock_post_ndjson=mock_post_ndjson)
        backend.batch_hybrid_search([_batch_request(with_vector=True, with_trusted=False)])
        assert captured["lines"][3]["_source"] == list(SOURCE_FIELDS)


class TestBatchHybridSearchTrustedLineSourceProjection:
    @PROFILES
    def test_source_fields_match_profile(self, profile, expected_fields):
        captured, mock_post_ndjson = _capture_post_ndjson(2)
        backend = _backend(profile, mock_post_ndjson=mock_post_ndjson)
        backend.batch_hybrid_search([_batch_request(with_vector=False, with_trusted=True)])
        # lines = [bm25 header, bm25 body, trusted header, trusted body]
        trusted_body = captured["lines"][3]
        assert trusted_body["_source"] == list(expected_fields)

    def test_chunk_grain_byte_identical_to_source_fields_constant(self):
        captured, mock_post_ndjson = _capture_post_ndjson(2)
        backend = _backend(CHUNK_GRAIN_PROFILE, mock_post_ndjson=mock_post_ndjson)
        backend.batch_hybrid_search([_batch_request(with_vector=False, with_trusted=True)])
        assert captured["lines"][3]["_source"] == list(SOURCE_FIELDS)

    @PROFILES
    def test_source_fields_match_profile_with_vector_and_trusted_together(self, profile, expected_fields):
        captured, mock_post_ndjson = _capture_post_ndjson(3)
        backend = _backend(profile, mock_post_ndjson=mock_post_ndjson)
        backend.batch_hybrid_search([_batch_request(with_vector=True, with_trusted=True)])
        # lines = [bm25 header, bm25 body, vector header, vector body,
        #          trusted header, trusted body]
        bm25_body, vector_body, trusted_body = (
            captured["lines"][1],
            captured["lines"][3],
            captured["lines"][5],
        )
        assert bm25_body["_source"] == list(expected_fields)
        assert vector_body["_source"] == list(expected_fields)
        assert trusted_body["_source"] == list(expected_fields)


# ===================================================================== #
# 7. mget_chunks / prefilter are explicitly out of scope (T39.6) -- assert
# they remain hardcoded to SOURCE_FIELDS / dynamic respectively, i.e. this
# task did not touch them, matching plan.md's explicit "do not touch".
# ===================================================================== #


class TestOutOfScopeCallSitesUntouched:
    def test_mget_chunks_still_hardcodes_module_source_fields(self):
        """mget_chunks (T34: unreachable at article grain) must still request
        the module-level SOURCE_FIELDS list regardless of the backend's
        configured profile -- proving T39.6 did not touch it."""
        captured: dict = {}

        def _post(path, body, **kw):
            captured["body"] = body
            return {"docs": []}

        backend = _backend(ARTICLE_GRAIN_PROFILE, mock_post=_post)
        backend.mget_chunks(["scraped_articles-1-0000"])
        assert captured["body"]["docs"][0]["_source"] == list(SOURCE_FIELDS)
