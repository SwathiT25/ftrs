"""T35.5: offline tests proving _bm25_query_body's multi_match ``fields`` list
is grain-correct, not just hit-parsing (T39.5) or _source projection (T39.6).

Background: review found a third instance of the same hardcoded-chunk-grain-
field bug pattern. ``_bm25_query_body`` (a ``@staticmethod``) hardcoded
``"fields": ["heading^3", "chunk_text"]`` in its ``multi_match`` clause --
``full-articles-v1`` has no ``heading``/``chunk_text`` fields (real fields are
``title``/``content``) and the index has ``dynamic=false`` (strict mapping),
so every live BM25 search at article grain -- ``bm25_search``,
``trusted_bm25_search``, and both ``batch_hybrid_search`` bm25/trusted
``_msearch`` line-builders -- would very likely 400 on a
no-mapping-found-for-field error.

Design (superseding an earlier, reverted instance-method-conversion attempt):
``_bm25_query_body`` stays a ``@staticmethod``. A new keyword-only
``profile: IndexGrainProfile = CHUNK_GRAIN_PROFILE`` parameter drives the
``fields`` list via ``profile.field_map``'s "heading"/"text" canonical slots
instead of the hardcoded literal. This is fully backward-compatible with
``tests/test_metadata_prefilter.py``'s 5 unbound static calls (no ``self``,
no ``profile=``) -- they keep working exactly as before, silently defaulting
to ``CHUNK_GRAIN_PROFILE``.

This file proves, at all 4 real call sites inside ``OpenSearchHTTPBackend``:
  - ``bm25_search``
  - ``trusted_bm25_search``
  - the bm25 and trusted line-builders inside ``batch_hybrid_search``'s
    ``_msearch`` NDJSON

that the actual ``multi_match.fields`` sent in the query body is:
  - chunk grain (``CHUNK_GRAIN_PROFILE``, the default): byte-identical
    ``["heading^3", "chunk_text"]`` -- proving this change did not alter
    today's live chunk-grain behaviour.
  - article grain (``ARTICLE_GRAIN_PROFILE``, passed via the backend's
    ``profile=`` constructor kwarg from T39.5): ``["title^3", "content"]``.

Out of scope for T35.5 itself: ``_vector_query_body`` (its "embedding" k-NN
field name is confirmed identical at both grains, per T30's live recon --
this file originally asserted it took no new parameter at all). [UPDATED,
T37, 2026-08-06: ``_vector_query_body`` now DOES gain a keyword-only
``profile: IndexGrainProfile = CHUNK_GRAIN_PROFILE`` parameter -- a separate
concern from T35.5's field-naming fix here, needed so its own
``build_filter_clauses(...)`` call is grain-aware for metadata-filter
validation (T37's whitelist/type-dispatch threading). Still a
``@staticmethod``, still hardcodes ``"embedding"`` (field name genuinely is
grain-invariant), still fully backward-compatible with unbound static calls
that pass no ``profile=``. ``TestVectorQueryBodyUntouched`` below is updated
accordingly, not left asserting the pre-T37 no-parameter shape.]
``tests/test_metadata_prefilter.py`` (separate, off-limits T15-T19 track;
verified passing unchanged by the full-suite run, not re-asserted here).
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
# test_index_grain_source_projection.py / test_trusted_bm25.py. ── #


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


def _multi_match_fields(query_body: dict) -> list:
    """Extract multi_match.fields whether or not filters wrapped the query
    in a bool.must[0] (e.g. trusted searches always add a source_table
    filter, which wraps the text_query)."""
    if "multi_match" in query_body:
        return query_body["multi_match"]["fields"]
    return query_body["bool"]["must"][0]["multi_match"]["fields"]


PROFILES = pytest.mark.parametrize(
    "profile,expected_fields",
    [
        pytest.param(CHUNK_GRAIN_PROFILE, ["heading^3", "chunk_text"], id="chunk"),
        pytest.param(ARTICLE_GRAIN_PROFILE, ["title^3", "content"], id="article"),
    ],
)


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


# ===================================================================== #
# 1. bm25_search
# ===================================================================== #


class TestBm25SearchFields:
    @PROFILES
    def test_multi_match_fields_match_profile(self, profile, expected_fields):
        captured, mock_post = _capture_post()
        backend = _backend(profile, mock_post=mock_post)
        backend.bm25_search("query", {}, 10)
        assert _multi_match_fields(captured["body"]["query"]) == expected_fields

    def test_chunk_grain_byte_identical_to_old_hardcoded_literal(self):
        captured, mock_post = _capture_post()
        backend = _backend(CHUNK_GRAIN_PROFILE, mock_post=mock_post)
        backend.bm25_search("query", {}, 10)
        assert _multi_match_fields(captured["body"]["query"]) == ["heading^3", "chunk_text"]


# ===================================================================== #
# 2. trusted_bm25_search
# ===================================================================== #


class TestTrustedBm25SearchFields:
    @PROFILES
    def test_multi_match_fields_match_profile(self, profile, expected_fields):
        captured, mock_post = _capture_post()
        backend = _backend(profile, mock_post=mock_post)
        backend.trusted_bm25_search("query", {})
        assert _multi_match_fields(captured["body"]["query"]) == expected_fields

    def test_chunk_grain_byte_identical_to_old_hardcoded_literal(self):
        captured, mock_post = _capture_post()
        backend = _backend(CHUNK_GRAIN_PROFILE, mock_post=mock_post)
        backend.trusted_bm25_search("query", {})
        assert _multi_match_fields(captured["body"]["query"]) == ["heading^3", "chunk_text"]


# ===================================================================== #
# 3-4. batch_hybrid_search's _msearch line-builders: bm25 / trusted
# ===================================================================== #


class TestBatchHybridSearchBm25LineFields:
    @PROFILES
    def test_multi_match_fields_match_profile(self, profile, expected_fields):
        captured, mock_post_ndjson = _capture_post_ndjson(1)
        backend = _backend(profile, mock_post_ndjson=mock_post_ndjson)
        backend.batch_hybrid_search([_batch_request(with_vector=False, with_trusted=False)])
        # lines = [bm25 header, bm25 body]
        bm25_body = captured["lines"][1]
        assert bm25_body["query"]["multi_match"]["fields"] == expected_fields

    def test_chunk_grain_byte_identical_to_old_hardcoded_literal(self):
        captured, mock_post_ndjson = _capture_post_ndjson(1)
        backend = _backend(CHUNK_GRAIN_PROFILE, mock_post_ndjson=mock_post_ndjson)
        backend.batch_hybrid_search([_batch_request(with_vector=False, with_trusted=False)])
        assert captured["lines"][1]["query"]["multi_match"]["fields"] == ["heading^3", "chunk_text"]


class TestBatchHybridSearchTrustedLineFields:
    @PROFILES
    def test_multi_match_fields_match_profile(self, profile, expected_fields):
        captured, mock_post_ndjson = _capture_post_ndjson(2)
        backend = _backend(profile, mock_post_ndjson=mock_post_ndjson)
        backend.batch_hybrid_search([_batch_request(with_vector=False, with_trusted=True)])
        # lines = [bm25 header, bm25 body, trusted header, trusted body]
        trusted_body = captured["lines"][3]
        assert _multi_match_fields(trusted_body["query"]) == expected_fields

    def test_chunk_grain_byte_identical_to_old_hardcoded_literal(self):
        captured, mock_post_ndjson = _capture_post_ndjson(2)
        backend = _backend(CHUNK_GRAIN_PROFILE, mock_post_ndjson=mock_post_ndjson)
        backend.batch_hybrid_search([_batch_request(with_vector=False, with_trusted=True)])
        assert _multi_match_fields(captured["lines"][3]["query"]) == ["heading^3", "chunk_text"]

    @PROFILES
    def test_multi_match_fields_match_profile_with_vector_and_trusted_together(
        self, profile, expected_fields
    ):
        captured, mock_post_ndjson = _capture_post_ndjson(3)
        backend = _backend(profile, mock_post_ndjson=mock_post_ndjson)
        backend.batch_hybrid_search([_batch_request(with_vector=True, with_trusted=True)])
        # lines = [bm25 header, bm25 body, vector header, vector body,
        #          trusted header, trusted body]
        bm25_body, trusted_body = captured["lines"][1], captured["lines"][5]
        assert _multi_match_fields(bm25_body["query"]) == expected_fields
        assert _multi_match_fields(trusted_body["query"]) == expected_fields


# ===================================================================== #
# 5. _vector_query_body is out of scope -- assert it remains untouched
#    (no profile parameter, still hardcodes "embedding"), matching plan.md's
#    explicit "do not touch" for this method.
# ===================================================================== #


class TestVectorQueryBodyUntouched:
    """[UPDATED, T37] _vector_query_body's "embedding" field name stays
    hardcoded (grain-invariant, per T30's live recon) and it stays a
    @staticmethod -- but it now accepts profile= (T37, for its own
    build_filter_clauses() call), superseding this class's original
    T35.5-era "no profile parameter at all" assertion."""

    def test_profile_parameter_accepted(self):
        import inspect

        sig = inspect.signature(OpenSearchHTTPBackend._vector_query_body)
        assert "profile" in sig.parameters
        assert sig.parameters["profile"].default is CHUNK_GRAIN_PROFILE

    def test_still_hardcodes_embedding_field(self):
        body = OpenSearchHTTPBackend._vector_query_body([0.1, 0.2], {}, 10)
        assert body == {"knn": {"embedding": {"vector": [0.1, 0.2], "k": 10}}}

    def test_no_profile_defaults_to_chunk_grain_byte_identical(self):
        # Unbound static call, no profile= -- byte-identical to before T37.
        body = OpenSearchHTTPBackend._vector_query_body(
            [0.1, 0.2], {"chunk_id": "abc"}, 10
        )
        assert body == {
            "bool": {
                "must": [{"knn": {"embedding": {"vector": [0.1, 0.2], "k": 10}}}],
                "filter": [{"term": {"chunk_id": "abc"}}],
            }
        }

    def test_article_profile_validates_article_only_filter_field(self):
        # A field that only exists at article grain must be accepted when
        # profile=ARTICLE_GRAIN_PROFILE is passed explicitly -- proving the
        # new parameter actually reaches build_filter_clauses, not just that
        # it exists on the signature.
        body = OpenSearchHTTPBackend._vector_query_body(
            [0.1, 0.2], {"gdelt.globaleventid": "1311918680"}, 10,
            profile=ARTICLE_GRAIN_PROFILE,
        )
        assert body == {
            "bool": {
                "must": [{"knn": {"embedding": {"vector": [0.1, 0.2], "k": 10}}}],
                "filter": [{"term": {"gdelt.globaleventid": "1311918680"}}],
            }
        }


# ===================================================================== #
# 6. Unbound static call (test_metadata_prefilter.py's calling convention)
#    stays backward-compatible: no profile= passed, defaults silently to
#    CHUNK_GRAIN_PROFILE.
# ===================================================================== #


class TestUnboundStaticCallBackwardCompatible:
    def test_unbound_call_defaults_to_chunk_grain(self):
        body = OpenSearchHTTPBackend._bm25_query_body("test query", {})
        assert body == {
            "multi_match": {
                "query": "test query",
                "fields": ["heading^3", "chunk_text"],
                "type": "best_fields",
            }
        }

    def test_unbound_call_with_explicit_article_profile(self):
        body = OpenSearchHTTPBackend._bm25_query_body(
            "test query", {}, profile=ARTICLE_GRAIN_PROFILE
        )
        assert body["multi_match"]["fields"] == ["title^3", "content"]
