"""T39.5: offline tests proving RAG_INDEX_GRAIN actually reaches the live
wiring path.

Background: T31 added ``AppConfig.index_grain`` -> ``AppConfig.index_profile()``
(a seam resolving to an ``IndexGrainProfile``). T32-T34 built profile-aware
consumers (``SearchHit.from_opensearch(hit, profile=...)``,
``HybridRetrievalPipeline.__init__(..., profile=...)``). But until this task,
nothing in the real production wiring path (``build_pipeline_from_config``)
ever called ``config.index_profile()`` and threaded the result through --
``HybridRetrievalPipeline`` was always constructed without ``profile=`` (silent
``CHUNK_GRAIN_PROFILE`` default) and ``OpenSearchHTTPBackend._parse_search_hits``
always called ``SearchHit.from_opensearch`` with no profile arg either. Setting
``RAG_INDEX_GRAIN=article`` had zero effect.

Covers:
- ``build_pipeline_from_config`` resolves ``config.index_profile()`` once and
  passes it into both ``HybridRetrievalPipeline`` (``.profile``) and
  ``OpenSearchHTTPBackend`` (``.profile``), for both grains.
- The constructed backend's hit-parsing path (``_parse_search_hits``, now an
  instance method instead of a ``@staticmethod`` so it can read
  ``self.profile``) actually uses the resolved profile -- proven by feeding it
  a real article-grain-shaped hit (no ``chunk_id``) through a backend built
  for each grain, with no live network (no fake session's ``post``/``get`` is
  ever called; ``_parse_search_hits`` only touches an in-memory payload dict).
- ``index_grain="chunk"`` (the default) is byte-identical to before: profile
  identity is ``CHUNK_GRAIN_PROFILE``, and a chunk-grain hit still parses
  exactly as it always has, while the article-grain-shaped hit is rejected
  (missing ``chunk_id``) -- confirming the backend is truly grain-switched,
  not just tolerant of anything.
- ``build_pipeline_from_config`` itself does not require live network access
  to construct (every adapter lazily creates its ``requests.Session`` without
  making a request at ``__init__`` time -- confirmed by reading
  ``OpenSearchHTTPBackend.__init__`` / ``OpenAIQueryEmbeddingClient.__init__``
  / ``BGERerankerHTTPClient.__init__`` in ``retrieval_clients.py``).

Out of scope, deliberately not touched/asserted here (see plan.md T39.5):
``retrieval_clients.py``'s ``mget_chunks`` (~line 895) still calls
``SearchHit.from_opensearch(hit)`` with no profile arg -- T34 already
guarantees it is never invoked at article grain, so it is untested here on
purpose, matching the task's explicit "do not touch" scope.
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

# ── Minimal FastAPI / Pydantic stubs -- app_support.py pulls in pipeline.py,
# which needs these to import cleanly offline. Same pattern as
# test_trusted_bm25.py / test_index_profile.py. ── #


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

from rag_pipeline_updated.app_support import AppConfig, build_pipeline_from_config
from rag_pipeline_updated.index_profile import ARTICLE_GRAIN_PROFILE, CHUNK_GRAIN_PROFILE
from rag_pipeline_updated.retrieval import HybridRetrievalPipeline, RetrievalValidationError
from rag_pipeline_updated.retrieval_clients import OpenSearchHTTPBackend


# ===================================================================== #
# Helpers
# ===================================================================== #


class _FakeSession:
    """No-op stand-in for requests.Session. Any real HTTP call fails the test
    loudly (AssertionError) instead of silently reaching the network -- these
    tests only exercise _parse_search_hits, which never touches self.session.
    """

    def post(self, *args, **kwargs):  # pragma: no cover - must not be called
        raise AssertionError("no live network call expected in this test")

    def get(self, *args, **kwargs):  # pragma: no cover - must not be called
        raise AssertionError("no live network call expected in this test")


def _chunk_shaped_hit() -> dict:
    """A real chunk-grain OpenSearch hit shape (has chunk_id)."""
    return {
        "_id": "scraped_articles-1-0000",
        "_score": 1.0,
        "_source": {
            "chunk_id": "scraped_articles-1-0000",
            "article_id": 1,
            "source_table": "scraped_articles",
            "sourceurl": "http://example.com/1",
            "content_hash": "hash-1",
            "source_domain": "example.com",
            "chunk_number": 0,
            "chunk_count": 1,
            "heading": "Headline",
            "chunk_text": "Content",
        },
    }


def _article_shaped_hit() -> dict:
    """A real article-grain full-articles-v1 hit shape -- no chunk_id,
    chunk_number, or chunk_count, matching what the live ingester
    (opensearch_article_ingest.py) actually writes."""
    return {
        "_id": "scraped_articles-1",
        "_score": 1.0,
        "_source": {
            "article_id": 1,
            "source_table": "scraped_articles",
            "url": "http://example.com/1",
            "content": "Article body text.",
            "title": "Headline",
            "content_hash": "hash-1",
        },
    }


def _search_response(hit: dict) -> dict:
    return {"hits": {"hits": [hit]}}


def _config_for_grain(grain: str) -> AppConfig:
    # AppConfig() defaults (llm_endpoint, embedding_endpoint, opensearch_url,
    # etc.) already validate cleanly -- test_index_profile.py's
    # TestAppConfigIndexProfileAccessor exercises the same
    # AppConfig(index_grain=...) construction pattern. reranker_endpoint is
    # left at its default (non-None) so build_pipeline_from_config's
    # reranker branch is exercised too, matching the real wiring path.
    return AppConfig(index_grain=grain)


# ===================================================================== #
# build_pipeline_from_config threads config.index_profile() through, for
# both grains, with no live network access required to construct.
# ===================================================================== #


class TestBuildPipelineFromConfigThreadsProfile:
    def test_article_grain_pipeline_profile_is_article(self):
        pipeline = build_pipeline_from_config(_config_for_grain("article"))
        assert isinstance(pipeline.retrieval, HybridRetrievalPipeline)
        assert pipeline.retrieval.profile is ARTICLE_GRAIN_PROFILE

    def test_article_grain_backend_profile_is_article(self):
        pipeline = build_pipeline_from_config(_config_for_grain("article"))
        assert isinstance(pipeline.retrieval.backend, OpenSearchHTTPBackend)
        assert pipeline.retrieval.backend.profile is ARTICLE_GRAIN_PROFILE

    def test_chunk_grain_pipeline_profile_is_chunk_default(self):
        # index_grain="chunk" is AppConfig's own default -- this is the
        # "byte-identical to today" case.
        pipeline = build_pipeline_from_config(_config_for_grain("chunk"))
        assert pipeline.retrieval.profile is CHUNK_GRAIN_PROFILE

    def test_chunk_grain_backend_profile_is_chunk_default(self):
        pipeline = build_pipeline_from_config(_config_for_grain("chunk"))
        assert pipeline.retrieval.backend.profile is CHUNK_GRAIN_PROFILE

    def test_default_appconfig_index_grain_is_chunk(self):
        # Sanity: AppConfig()'s own default (no index_grain passed at all)
        # still resolves to chunk grain end to end, matching every existing
        # deployment's behaviour prior to this task.
        pipeline = build_pipeline_from_config(AppConfig())
        assert pipeline.retrieval.profile is CHUNK_GRAIN_PROFILE
        assert pipeline.retrieval.backend.profile is CHUNK_GRAIN_PROFILE

    def test_construction_requires_no_live_network_call(self):
        # If build_pipeline_from_config (or anything it calls) tried to reach
        # the network at construction time, it would need a running
        # OpenSearch/LLM/embedder/reranker endpoint; none exist in this test
        # environment, so a successful, fast return is itself the proof.
        build_pipeline_from_config(_config_for_grain("article"))
        build_pipeline_from_config(_config_for_grain("chunk"))


# ===================================================================== #
# The constructed backend's hit-parsing path genuinely uses the resolved
# profile (not just that HybridRetrievalPipeline happens to hold one) --
# proven via _parse_search_hits on an in-memory payload, no live network.
# ===================================================================== #


class TestConstructedBackendHitParsingHonorsProfile:
    def test_article_grain_backend_parses_article_shaped_hit_missing_chunk_id(self):
        pipeline = build_pipeline_from_config(_config_for_grain("article"))
        backend = pipeline.retrieval.backend
        backend.session = _FakeSession()  # belt-and-suspenders: no network use
        raw = _article_shaped_hit()
        assert "chunk_id" not in raw["_source"]
        hits = backend._parse_search_hits(_search_response(raw))
        assert len(hits) == 1
        assert hits[0].doc_id == "scraped_articles-1" == raw["_id"]
        assert hits[0].chunk_id is None
        assert hits[0].sourceurl == raw["_source"]["url"]
        assert hits[0].chunk_text == raw["_source"]["content"]
        assert hits[0].heading == raw["_source"]["title"]

    def test_article_grain_backend_rejects_chunk_shaped_hit(self):
        # Positive control's mirror: feeding a real chunk-grain hit through an
        # article-grain-configured backend must fail (chunk-grain fields like
        # chunk_number are article grain's None-only fields; more directly,
        # chunk grain's required id_builder/lineage checks don't apply, and
        # article grain's own required fields -- url/content/title -- are
        # absent from a pure chunk-shaped _source), proving the backend
        # really branches on the profile rather than accepting anything.
        pipeline = build_pipeline_from_config(_config_for_grain("article"))
        backend = pipeline.retrieval.backend
        backend.session = _FakeSession()
        raw = _chunk_shaped_hit()
        with pytest.raises(RetrievalValidationError):
            backend._parse_search_hits(_search_response(raw))

    def test_chunk_grain_backend_parses_chunk_shaped_hit_unchanged(self):
        pipeline = build_pipeline_from_config(_config_for_grain("chunk"))
        backend = pipeline.retrieval.backend
        backend.session = _FakeSession()
        raw = _chunk_shaped_hit()
        hits = backend._parse_search_hits(_search_response(raw))
        assert len(hits) == 1
        assert hits[0].doc_id == "scraped_articles-1-0000" == raw["_id"]
        assert hits[0].chunk_id == "scraped_articles-1-0000"
        assert hits[0].chunk_number == 0
        assert hits[0].chunk_count == 1

    def test_chunk_grain_backend_rejects_article_shaped_hit_missing_chunk_id(self):
        # This is the exact failure mode T39.5 exists to prevent in
        # production: an article-grain hit parsed by a chunk-grain-configured
        # backend raises because chunk_id is required and absent. Before this
        # task, this was the ONLY behaviour possible regardless of
        # RAG_INDEX_GRAIN -- this test's companion
        # (test_article_grain_backend_parses_article_shaped_hit_missing_chunk_id)
        # is the proof that setting the grain now actually changes it.
        pipeline = build_pipeline_from_config(_config_for_grain("chunk"))
        backend = pipeline.retrieval.backend
        backend.session = _FakeSession()
        raw = _article_shaped_hit()
        with pytest.raises(RetrievalValidationError):
            backend._parse_search_hits(_search_response(raw))

    def test_default_backend_construction_still_defaults_to_chunk_profile(self):
        # Constructing OpenSearchHTTPBackend directly (as every existing test
        # fixture and any other future caller does) with no profile= kwarg
        # must remain byte-identical: CHUNK_GRAIN_PROFILE, chunk-shaped hits
        # parse, article-shaped hits are rejected.
        from rag_pipeline_updated.retrieval_clients import OpenSearchRetrievalConfig

        backend = OpenSearchHTTPBackend(OpenSearchRetrievalConfig(), session=_FakeSession())
        assert backend.profile is CHUNK_GRAIN_PROFILE
        hits = backend._parse_search_hits(_search_response(_chunk_shaped_hit()))
        assert len(hits) == 1
        with pytest.raises(RetrievalValidationError):
            backend._parse_search_hits(_search_response(_article_shaped_hit()))
