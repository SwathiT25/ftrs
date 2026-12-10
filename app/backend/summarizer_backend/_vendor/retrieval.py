"""Deterministic hybrid retrieval and evidence preparation for the RAG pipeline."""

from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Any, Mapping, Protocol, Sequence

from .contracts import QueryPlan, Subquery
from .index_profile import CHUNK_GRAIN_PROFILE, IndexGrainProfile


# Reranker concurrency bounds. The default mirrors the specialist pool (4); the
# hard ceiling is kept modest so a UI/CLI typo cannot flood the shared reranker
# endpoint with concurrent requests on this multi-user machine.
DEFAULT_RERANKER_WORKERS = 4
MIN_RERANKER_WORKERS = 1
MAX_RERANKER_WORKERS = 8

# Trusted article BM25 search timeout ceiling (T14). The trusted lookup rides
# the shared batched ``_msearch`` and is meant to be a small, bounded add-on, so
# a UI/CLI/env typo must not turn it into an unbounded query/transport timeout.
MAX_TRUSTED_OPENSEARCH_TIMEOUT_S = 60.0


class RetrievalValidationError(ValueError):
    """A local contract or data-shape error that must not be silently degraded."""


class ExternalServiceError(RuntimeError):
    """A bounded external embedding/search/reranking service failure."""


class QueryEmbedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class SearchBackend(Protocol):
    def bm25_search(
        self,
        query: str,
        metadata_filters: Mapping[str, Any],
        size: int,
        *,
        prefilter_article_ids: Sequence[int] | None = ...,
    ) -> list["SearchHit"]: ...

    def vector_search(
        self,
        vector: list[float],
        metadata_filters: Mapping[str, Any],
        size: int,
        *,
        prefilter_article_ids: Sequence[int] | None = ...,
    ) -> list["SearchHit"]: ...

    def trusted_bm25_search(
        self,
        query: str,
        metadata_filters: Mapping[str, Any],
        *,
        size: int = ...,
        timeout_s: float = ...,
        prefilter_article_ids: Sequence[int] | None = ...,
        source_table: str | None = ...,
    ) -> list["SearchHit"]: ...

    def mget_chunks(self, chunk_ids: list[str]) -> list["SearchHit"]: ...


class Reranker(Protocol):
    def rerank(self, query: str, documents: list[str]) -> list[float]: ...


@dataclass(frozen=True)
class SearchHit:
    # Grain-agnostic id: the chunk_id at chunk grain, the OpenSearch _id
    # (source_table-article_id) at article grain. Use this, not chunk_id, for
    # any dict key or identity check that must stay unique/populated across
    # both grains -- chunk_id is None at article grain.
    doc_id: str
    article_id: int | str
    sourceurl: str
    content_hash: str
    source_domain: str | None
    heading: str
    chunk_text: str
    score: float
    source: Mapping[str, Any] = field(repr=False)
    source_table: str = "scraped_articles"
    # Chunk-grain-only; None for article-grain hits, which have no chunk
    # position and no chunk_id distinct from doc_id.
    chunk_id: str | None = None
    chunk_number: int | None = None
    chunk_count: int | None = None

    @classmethod
    def from_opensearch(cls, hit: Mapping[str, Any], profile: "IndexGrainProfile" = CHUNK_GRAIN_PROFILE) -> "SearchHit":
        """Parse one raw OpenSearch hit into a :class:`SearchHit`.

        ``profile`` decides which ``_source`` fields are required, how the
        url/document-text/heading canonical slots are populated
        (``profile.field_map``), and how the hit's ``_id`` lineage is
        validated (``profile.id_builder``). Defaults to ``CHUNK_GRAIN_PROFILE``
        so any caller that doesn't pass ``profile=`` parses exactly as before.
        """
        if not isinstance(hit, Mapping):
            raise RetrievalValidationError("OpenSearch hit must be an object")
        source = hit.get("_source")
        if not isinstance(source, Mapping):
            raise RetrievalValidationError("OpenSearch hit._source must be an object")

        required = profile.required_hit_fields
        label = f"{profile.grain} grain"

        def required_string(name: str) -> str:
            value = source.get(name)
            if not isinstance(value, str) or not value.strip():
                raise RetrievalValidationError(f"OpenSearch hit._source.{name} must be a non-blank string ({label})")
            return value

        def required_int(name: str) -> int:
            value = source.get(name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise RetrievalValidationError(f"OpenSearch hit._source.{name} must be an integer ({label})")
            return value

        def present_but_possibly_blank_string(name: str) -> str:
            value = source.get(name)
            if not isinstance(value, str):
                raise RetrievalValidationError(f"OpenSearch hit._source.{name} must be a string ({label})")
            return value

        if profile.article_id_type == "int":
            article_id: int | str = required_int("article_id")
        elif profile.article_id_type == "str":
            article_id = required_string("article_id")
        else:  # pragma: no cover - IndexGrainProfile.__post_init__ already rejects this
            raise RetrievalValidationError(f"unknown profile.article_id_type {profile.article_id_type!r} ({label})")

        # Historical ``scraped_articles`` chunk-grain documents omit
        # ``source_table``; article grain's ingester always writes it.
        if "source_table" in required:
            source_table = required_string("source_table")
        else:
            raw_source_table = source.get("source_table", "scraped_articles")
            if not isinstance(raw_source_table, str) or not raw_source_table.strip():
                raise RetrievalValidationError(f"OpenSearch hit._source.source_table must be a non-blank string ({label})")
            source_table = raw_source_table

        hit_id = hit.get("_id")

        if profile.grain == "chunk":
            chunk_id = required_string("chunk_id")
            if hit_id is not None and hit_id != chunk_id:
                raise RetrievalValidationError(
                    f"OpenSearch _id {hit_id!r} does not match _source.chunk_id {chunk_id!r}"
                )
            chunk_number = required_int("chunk_number")
            chunk_count = required_int("chunk_count")
            if chunk_count < 1 or chunk_number < 0 or chunk_number >= chunk_count:
                raise RetrievalValidationError(
                    f"invalid chunk position for {chunk_id!r}: number={chunk_number}, count={chunk_count}"
                )
            expected_chunk_id = profile.id_builder(source)
            if chunk_id != expected_chunk_id:
                raise RetrievalValidationError(
                    f"chunk_id {chunk_id!r} does not match deterministic lineage {expected_chunk_id!r}"
                )
            doc_id = chunk_id
        else:
            chunk_id = None
            chunk_number = None
            chunk_count = None
            expected_doc_id = profile.id_builder(source)
            if hit_id is not None and hit_id != expected_doc_id:
                raise RetrievalValidationError(
                    f"OpenSearch _id {hit_id!r} does not match expected document id {expected_doc_id!r} ({label})"
                )
            doc_id = expected_doc_id

        raw_score = hit.get("_score", 0.0)
        if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
            raise RetrievalValidationError(f"OpenSearch hit._score for {doc_id!r} must be numeric ({label})")
        score = float(raw_score)
        if not math.isfinite(score):
            raise RetrievalValidationError(f"OpenSearch hit._score for {doc_id!r} must be finite ({label})")

        domain = source.get("source_domain")
        if domain is not None and not isinstance(domain, str):
            raise RetrievalValidationError(f"OpenSearch hit._source.source_domain for {doc_id!r} must be a string or null ({label})")

        # Canonical url/document-text/heading slots, populated via the
        # profile's field_map instead of hardcoded chunk field names.
        url_field = profile.field_map["url"]
        text_field = profile.field_map["text"]
        heading_field = profile.field_map["heading"]

        sourceurl = required_string(url_field) if url_field in required else present_but_possibly_blank_string(url_field)
        chunk_text = required_string(text_field) if text_field in required else present_but_possibly_blank_string(text_field)
        raw_heading = source.get(heading_field)
        if not isinstance(raw_heading, str):
            raise RetrievalValidationError(f"OpenSearch hit._source.{heading_field} for {doc_id!r} must be a string ({label})")
        heading = raw_heading

        return cls(
            doc_id=doc_id,
            article_id=article_id,
            sourceurl=sourceurl,
            content_hash=required_string("content_hash"),
            source_domain=domain,
            heading=heading,
            chunk_text=chunk_text,
            score=score,
            source=dict(source),
            source_table=source_table,
            chunk_id=chunk_id,
            chunk_number=chunk_number,
            chunk_count=chunk_count,
        )

    @property
    def document_text(self) -> str:
        return f"{self.heading}\n\n{self.chunk_text}" if self.heading.strip() else self.chunk_text

    @property
    def article_key(self) -> tuple[str, str]:
        return self.sourceurl, self.content_hash

    @property
    def identity(self) -> tuple[int | str, str, str, int | None]:
        return self.article_id, self.sourceurl, self.content_hash, self.chunk_number


@dataclass(frozen=True)
class RetrievalCandidate:
    hit: SearchHit
    bm25_rank: int | None
    vector_rank: int | None
    rrf_score: float
    rerank_score: float | None = None
    subquery_ids: tuple[str, ...] = ()

    @property
    def effective_score(self) -> float:
        return self.rerank_score if self.rerank_score is not None else self.rrf_score


@dataclass(frozen=True)
class SubqueryRetrieval:
    subquery_id: str
    candidates: tuple[RetrievalCandidate, ...]
    bm25_count: int
    vector_count: int
    fused_count: int
    degradations: tuple[str, ...]


@dataclass(frozen=True)
class EvidenceChunk:
    hit: SearchHit
    context_role: str
    seed_chunk_ids: tuple[str, ...]
    subquery_ids: tuple[str, ...]
    seed_rank: int


@dataclass(frozen=True)
class RetrievalMetrics:
    """Immutable, secret-free execution metrics for one ``retrieve`` call.

    Wall seconds are per-stage and non-negative; counters are the actual number
    of external requests the pipeline issued (each maps 1:1 to an HTTP call for
    the live adapters). ``used_batch_fallback`` is ``True`` only when the backend
    lacked ``batch_hybrid_search`` and the sequential per-subquery search path was
    taken (injected/offline backends); production ``_msearch`` leaves it ``False``.
    Defaults are all zero/False so historical ``EvidencePack`` constructions stay
    valid.
    """

    embedding_s: float = 0.0
    opensearch_s: float = 0.0
    fusion_prep_s: float = 0.0
    rerank_s: float = 0.0
    adjacency_s: float = 0.0
    total_s: float = 0.0
    embedding_requests: int = 0
    opensearch_requests: int = 0
    reranker_requests: int = 0
    mget_requests: int = 0
    used_batch_fallback: bool = False
    # T35 (temporary): observability for the dynamic native k-NN graph-cache
    # clear that runs before a vector-bearing ``_msearch``. ``*_requests`` counts
    # the extra maintenance HTTP calls (stats GET(s) + at most one clear POST) and
    # is kept separate from ``opensearch_requests`` so the "1 _msearch" invariant
    # holds. All default to safe values so historical constructions stay valid.
    knn_cache_maintenance_requests: int = 0
    knn_cache_checked: bool = False
    knn_cache_full: bool = False
    knn_cache_cleared: bool = False
    knn_cache_clear_failed: bool = False
    knn_cache_detail: str | None = None
    # T14: trusted-article BM25 search observability.
    trusted_s: float = 0.0
    trusted_requests: int = 0
    trusted_degraded: bool = False
    trusted_hits: int = 0
    # T5: metadata prefilter stage observability.
    prefilter_s: float = 0.0
    prefilter_requests: int = 0
    prefilter_degraded: bool = False
    # Vector retrieval can be disabled when the native OpenSearch k-NN cache
    # cannot safely hold the configured graph. BM25 remains available.
    vector_search_enabled: bool = True
    vector_search_skipped: bool = False

    def __post_init__(self) -> None:
        for name in (
            "embedding_s",
            "opensearch_s",
            "fusion_prep_s",
            "rerank_s",
            "adjacency_s",
            "total_s",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"RetrievalMetrics.{name} must be a number")
            if not math.isfinite(float(value)) or value < 0:
                raise ValueError(f"RetrievalMetrics.{name} must be a non-negative finite number")
        for name in (
            "embedding_requests",
            "opensearch_requests",
            "reranker_requests",
            "mget_requests",
            "knn_cache_maintenance_requests",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"RetrievalMetrics.{name} must be a non-negative integer")
        if self.knn_cache_detail is not None and not isinstance(self.knn_cache_detail, str):
            raise ValueError("RetrievalMetrics.knn_cache_detail must be a string or None")
        for name in ("vector_search_enabled", "vector_search_skipped"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"RetrievalMetrics.{name} must be a boolean")
        # T14 trusted metrics validation
        for name in (
            "trusted_s",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"RetrievalMetrics.{name} must be a number")
            if not math.isfinite(float(value)) or value < 0:
                raise ValueError(f"RetrievalMetrics.{name} must be a non-negative finite number")
        for name in (
            "trusted_requests",
            "trusted_hits",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"RetrievalMetrics.{name} must be a non-negative integer")
        # T5 prefilter metrics validation
        value = self.prefilter_s
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("RetrievalMetrics.prefilter_s must be a number")
        if not math.isfinite(float(value)) or value < 0:
            raise ValueError("RetrievalMetrics.prefilter_s must be a non-negative finite number")
        if (
            isinstance(self.prefilter_requests, bool)
            or not isinstance(self.prefilter_requests, int)
            or self.prefilter_requests < 0
        ):
            raise ValueError("RetrievalMetrics.prefilter_requests must be a non-negative integer")

    def to_dict(self) -> dict[str, Any]:
        return {
            "embedding_s": self.embedding_s,
            "opensearch_s": self.opensearch_s,
            "fusion_prep_s": self.fusion_prep_s,
            "rerank_s": self.rerank_s,
            "adjacency_s": self.adjacency_s,
            "total_s": self.total_s,
            "embedding_requests": self.embedding_requests,
            "opensearch_requests": self.opensearch_requests,
            "reranker_requests": self.reranker_requests,
            "mget_requests": self.mget_requests,
            "used_batch_fallback": self.used_batch_fallback,
            "knn_cache_maintenance_requests": self.knn_cache_maintenance_requests,
            "knn_cache_checked": self.knn_cache_checked,
            "knn_cache_full": self.knn_cache_full,
            "knn_cache_cleared": self.knn_cache_cleared,
            "knn_cache_clear_failed": self.knn_cache_clear_failed,
            "knn_cache_detail": self.knn_cache_detail,
            # T14
            "trusted_s": self.trusted_s,
            "trusted_requests": self.trusted_requests,
            "trusted_degraded": self.trusted_degraded,
            "trusted_hits": self.trusted_hits,
            # T5
            "prefilter_s": self.prefilter_s,
            "prefilter_requests": self.prefilter_requests,
            "prefilter_degraded": self.prefilter_degraded,
            "vector_search_enabled": self.vector_search_enabled,
            "vector_search_skipped": self.vector_search_skipped,
        }


@dataclass(frozen=True)
class CacheMaintenanceOutcome:
    """Immutable, secret-free record of one retrieval's native k-NN cache check.

    ``requests`` is the number of extra OpenSearch maintenance HTTP calls issued
    (``_plugins/_knn/stats`` GET(s) plus at most one index-scoped
    ``clear_cache`` POST). Everything is fail-open: on any error the flags/detail
    describe what happened and retrieval proceeds on its existing behaviour. The
    empty default (``checked=False``) is what non-production/injected backends and
    the no-vector path yield, so no maintenance is recorded for them.
    """

    checked: bool = False
    full: bool = False
    cleared: bool = False
    failed: bool = False
    requests: int = 0
    detail: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.requests, bool) or not isinstance(self.requests, int) or self.requests < 0:
            raise ValueError("CacheMaintenanceOutcome.requests must be a non-negative integer")
        if self.detail is not None and not isinstance(self.detail, str):
            raise ValueError("CacheMaintenanceOutcome.detail must be a string or None")


@dataclass(frozen=True)
class SubquerySearchRequest:
    """One subquery's BM25 + (optional) vector search parameters for a batch call.

    ``vector`` is ``None`` when the shared batch embedding failed for this
    subquery; the batch backend then issues only the BM25 subsearch and BM25
    survives independently.
    """

    subquery_id: str
    keyword_query: str
    metadata_filters: Mapping[str, Any]
    bm25_size: int
    vector: tuple[float, ...] | None
    vector_size: int
    # Metadata prefilter (T5): bounded candidate article IDs from the
    # map/reduce prefilter stage, or ``None`` when prefiltering did not run
    # (disabled, no eligible filters, or a fail-open prefilter failure).
    prefilter_article_ids: Sequence[int] | None = None
    # Trusted-article BM25 search (T14). ``trusted_size`` is ``None`` when
    # trusted search is disabled for this subquery; when set, the batch
    # backend issues one additional BM25-only subsearch against the trusted
    # index inside the *same* ``_msearch`` request used for BM25/vector.
    trusted_size: int | None = None
    trusted_timeout_s: float | None = None


@dataclass(frozen=True)
class SubquerySearchResult:
    """One subquery's search outcome. ``*_error`` carries the failure type name
    (for degradation strings) or ``None`` on success; a failed channel yields an
    empty hit tuple so the other channel and other subqueries continue."""

    subquery_id: str
    bm25_hits: tuple[SearchHit, ...] = ()
    vector_hits: tuple[SearchHit, ...] = ()
    bm25_error: str | None = None
    vector_error: str | None = None
    # T14: BM25 hits from the trusted-article index, and its error type name.
    trusted_hits: tuple[SearchHit, ...] = ()
    trusted_error: str | None = None


class BatchSearchBackend(Protocol):
    def batch_hybrid_search(
        self, requests: Sequence[SubquerySearchRequest]
    ) -> list["SubquerySearchResult"]: ...


@dataclass(frozen=True)
class EvidencePack:
    query_plan: QueryPlan
    subquery_results: tuple[SubqueryRetrieval, ...]
    seeds: tuple[RetrievalCandidate, ...]
    chunks: tuple[EvidenceChunk, ...]
    degradations: tuple[str, ...]
    metrics: RetrievalMetrics = RetrievalMetrics()


@dataclass(frozen=True)
class RetrievalConfig:
    bm25_k: int = 30
    vector_k: int = 30
    rrf_k: int = 60
    rerank_pool_k: int = 20
    per_subquery_k: int = 5
    max_articles_total: int = 20
    max_per_source_domain: int = 3
    adjacent_radius: int = 1
    vector_dimension: int = 1024
    # Opt out of native k-NN retrieval when the OpenSearch graph is too large
    # for the node cache. The live deployment can switch this via env config;
    # the code default remains enabled for existing/offline callers.
    vector_search_enabled: bool = True
    reranker_workers: int = DEFAULT_RERANKER_WORKERS
    reranker_fail_open: bool = True
    adjacent_fail_open: bool = True
    auto_clear_knn_cache: bool = True
    # Trusted article BM25 search (T14).
    trusted_bm25_index: str = "scraped_articles_trusted"
    trusted_enabled: bool = True
    trusted_max_hits: int = 15
    trusted_rrf_boost: float = 1.5
    trusted_timeout_s: float = 10.0
    trusted_fail_open: bool = True
    # Metadata prefilter (T5).
    prefilter_enabled: bool = True
    prefilter_max_article_ids: int = 20000

    def __post_init__(self) -> None:
        if not isinstance(self.auto_clear_knn_cache, bool):
            raise ValueError("auto_clear_knn_cache must be a boolean")
        if not isinstance(self.vector_search_enabled, bool):
            raise ValueError("vector_search_enabled must be a boolean")
        if not isinstance(self.trusted_bm25_index, str):
            raise ValueError("trusted_bm25_index must be a string")
        positive = {
            "bm25_k": self.bm25_k,
            "vector_k": self.vector_k,
            "rrf_k": self.rrf_k,
            "rerank_pool_k": self.rerank_pool_k,
            "per_subquery_k": self.per_subquery_k,
            "max_articles_total": self.max_articles_total,
            "max_per_source_domain": self.max_per_source_domain,
            "vector_dimension": self.vector_dimension,
            "trusted_max_hits": self.trusted_max_hits,
        }
        for name, value in positive.items():
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if isinstance(self.adjacent_radius, bool) or not isinstance(self.adjacent_radius, int):
            raise ValueError("adjacent_radius must be an integer")
        if self.adjacent_radius < 0 or self.adjacent_radius > 2:
            raise ValueError("adjacent_radius must be between 0 and 2")
        if self.per_subquery_k > self.rerank_pool_k:
            raise ValueError("per_subquery_k must be <= rerank_pool_k")
        if (
            isinstance(self.reranker_workers, bool)
            or not isinstance(self.reranker_workers, int)
            or not MIN_RERANKER_WORKERS <= self.reranker_workers <= MAX_RERANKER_WORKERS
        ):
            raise ValueError(
                f"reranker_workers must be an integer between {MIN_RERANKER_WORKERS} "
                f"and {MAX_RERANKER_WORKERS}"
            )
        if not isinstance(self.trusted_enabled, bool):
            raise ValueError("trusted_enabled must be a boolean")
        if not isinstance(self.trusted_max_hits, int) or isinstance(self.trusted_max_hits, bool) or self.trusted_max_hits < 1:
            raise ValueError("trusted_max_hits must be a positive integer")
        if isinstance(self.trusted_rrf_boost, bool) or not isinstance(self.trusted_rrf_boost, (int, float)):
            raise ValueError("trusted_rrf_boost must be a number")
        if not math.isfinite(float(self.trusted_rrf_boost)):
            raise ValueError("trusted_rrf_boost must be finite")
        if self.trusted_rrf_boost < 0:
            raise ValueError("trusted_rrf_boost must be non-negative")
        if isinstance(self.trusted_timeout_s, bool) or not isinstance(self.trusted_timeout_s, (int, float)):
            raise ValueError("trusted_timeout_s must be a number")
        if not math.isfinite(float(self.trusted_timeout_s)):
            raise ValueError("trusted_timeout_s must be finite")
        if not 0 < self.trusted_timeout_s <= MAX_TRUSTED_OPENSEARCH_TIMEOUT_S:
            raise ValueError(
                "trusted_timeout_s must be > 0 and <= "
                f"{MAX_TRUSTED_OPENSEARCH_TIMEOUT_S}"
            )
        if not isinstance(self.trusted_fail_open, bool):
            raise ValueError("trusted_fail_open must be a boolean")
        if not isinstance(self.prefilter_enabled, bool):
            raise ValueError("prefilter_enabled must be a boolean")
        if isinstance(self.prefilter_max_article_ids, bool) or not isinstance(
            self.prefilter_max_article_ids, int
        ):
            raise ValueError("prefilter_max_article_ids must be an integer")
        if self.prefilter_max_article_ids < 1:
            raise ValueError("prefilter_max_article_ids must be >= 1")


def _validate_unique_ranking(name: str, hits: Sequence[SearchHit]) -> None:
    seen: set[str] = set()
    for hit in hits:
        if hit.chunk_id in seen:
            raise RetrievalValidationError(f"{name} ranking contains duplicate chunk_id {hit.chunk_id!r}")
        seen.add(hit.chunk_id)


def _search_with_prefilter(
    search_fn: Any,
    *args: Any,
    prefilter_article_ids: Sequence[int] | None,
) -> Any:
    """Call a fallback search while tolerating legacy injected backends.

    The current search contract accepts ``prefilter_article_ids``. Older test
    doubles and injected backends may still expose the three-positional-argument
    signature, so retry once without the keyword when Python rejects it.
    """
    try:
        return search_fn(*args, prefilter_article_ids=prefilter_article_ids)
    except TypeError:
        return search_fn(*args)


def fuse_rankings(
    bm25_hits: Sequence[SearchHit],
    vector_hits: Sequence[SearchHit],
    *,
    rrf_k: int = 60,
) -> list[RetrievalCandidate]:
    """Fuse two ordered rankings with deterministic reciprocal-rank fusion."""
    if rrf_k < 1:
        raise ValueError("rrf_k must be positive")
    _validate_unique_ranking("BM25", bm25_hits)
    _validate_unique_ranking("vector", vector_hits)
    state: dict[str, dict[str, Any]] = {}
    for channel, hits in (("bm25", bm25_hits), ("vector", vector_hits)):
        for rank, hit in enumerate(hits, start=1):
            item = state.setdefault(
                hit.chunk_id,
                {"hit": hit, "bm25_rank": None, "vector_rank": None, "rrf_score": 0.0},
            )
            if item["hit"].identity != hit.identity:
                raise RetrievalValidationError(
                    f"rankings disagree on lineage for chunk_id {hit.chunk_id!r}"
                )
            item[f"{channel}_rank"] = rank
            item["rrf_score"] += 1.0 / (rrf_k + rank)
    candidates = [
        RetrievalCandidate(
            hit=item["hit"],
            bm25_rank=item["bm25_rank"],
            vector_rank=item["vector_rank"],
            rrf_score=item["rrf_score"],
        )
        for item in state.values()
    ]
    candidates.sort(
        key=lambda item: (
            -item.rrf_score,
            min(item.bm25_rank or 10**9, item.vector_rank or 10**9),
            item.hit.chunk_id,
        )
    )
    return candidates


def _boost_trusted_rrf(
    candidates: list[RetrievalCandidate],
    boost: float,
    *,
    trusted_chunk_ids: set[str] | frozenset[str] = frozenset(),
) -> list[RetrievalCandidate]:
    """Multiply the RRF score of trusted-channel hits by ``boost``.

    Trusted-channel membership is passed explicitly from the search result,
    rather than inferred from ``source_table``. This matters when the trusted
    and normal searches share an index or an alias containing mixed documents.
    If ``boost`` is zero or negative the candidates are returned unchanged (the
    caller should prefer ``trusted_enabled=False``).
    """
    if isinstance(boost, bool) or not isinstance(boost, (int, float)) or not math.isfinite(float(boost)):
        raise ValueError("trusted boost must be a finite number")
    if boost <= 0:
        return candidates
    boosted: list[RetrievalCandidate] = []
    for candidate in candidates:
        if candidate.hit.chunk_id in trusted_chunk_ids:
            boosted.append(replace(candidate, rrf_score=candidate.rrf_score * boost))
        else:
            boosted.append(candidate)
    # Re-sort by the boosted rrf_score
    boosted.sort(
        key=lambda item: (
            -item.rrf_score,
            min(item.bm25_rank or 10**9, item.vector_rank or 10**9),
            item.hit.chunk_id,
        ),
    )
    return boosted


def _dedupe_hits_for_fusion(hits: Sequence[SearchHit]) -> list[SearchHit]:
    """Keep the first hit for each chunk ID in a combined ranking.

    The caller supplies hits in deterministic channel order (normal vector
    first, trusted BM25 second), so a duplicate keeps its normal vector
    representation while trusted membership is tracked separately.
    """
    seen: set[str] = set()
    unique: list[SearchHit] = []
    for hit in hits:
        if hit.chunk_id in seen:
            continue
        seen.add(hit.chunk_id)
        unique.append(hit)
    return unique


def _merge_trusted_ranking(
    candidates: Sequence[RetrievalCandidate],
    trusted_hits: Sequence[SearchHit],
    *,
    boost: float,
    rrf_k: int,
) -> list[RetrievalCandidate]:
    """Add trusted BM25 as an independent RRF channel.

    Trusted ranks must start at one even when the normal vector channel has a
    long result list.  Appending trusted hits to that list would make the
    trusted boost depend on the normal vector result count and could bury a
    trusted match.  Overlapping chunk IDs receive both channel contributions;
    trusted-only chunks are added as new candidates.
    """
    if isinstance(boost, bool) or not isinstance(boost, (int, float)) or not math.isfinite(float(boost)):
        raise ValueError("trusted boost must be a finite number")
    if not trusted_hits or boost <= 0:
        return list(candidates)
    _validate_unique_ranking("trusted", trusted_hits)
    by_chunk = {candidate.hit.chunk_id: candidate for candidate in candidates}
    merged = list(candidates)
    for rank, hit in enumerate(trusted_hits, start=1):
        contribution = boost / (rrf_k + rank)
        existing = by_chunk.get(hit.chunk_id)
        if existing is None:
            candidate = RetrievalCandidate(
                hit=hit,
                bm25_rank=None,
                vector_rank=None,
                rrf_score=contribution,
            )
            merged.append(candidate)
            by_chunk[hit.chunk_id] = candidate
            continue
        if existing.hit.identity != hit.identity:
            raise RetrievalValidationError(
                f"rankings disagree on lineage for chunk_id {hit.chunk_id!r}"
            )
        updated = replace(existing, rrf_score=existing.rrf_score + contribution)
        merged[merged.index(existing)] = updated
        by_chunk[hit.chunk_id] = updated
    merged.sort(
        key=lambda item: (
            -item.rrf_score,
            min(item.bm25_rank or 10**9, item.vector_rank or 10**9),
            item.hit.chunk_id,
        )
    )
    return merged


def _prefilter_hits_to_article_ids(hits: Sequence[Any], *, cap: int) -> list[int]:
    """Collapse metadata-prefilter hits to unique, capped ``article_id`` values.

    Accepts anything exposing an ``.article_id`` attribute (a full
    :class:`SearchHit` or a lightweight prefilter-only stand-in), preserving
    first-occurrence order so the map/reduce prefilter stays deterministic.
    """
    if cap < 1:
        raise ValueError("cap must be >= 1")
    seen: set[int] = set()
    ordered: list[int] = []
    for hit in hits:
        article_id = hit.article_id
        if article_id in seen:
            continue
        seen.add(article_id)
        ordered.append(article_id)
        if len(ordered) >= cap:
            break
    return ordered


def diversify_candidates(
    candidates: Sequence[RetrievalCandidate],
    *,
    limit: int,
    max_per_source_domain: int,
) -> list[RetrievalCandidate]:
    """Keep one seed per exact URL/content hash and cap each source domain."""
    if limit < 1 or max_per_source_domain < 1:
        raise ValueError("diversity limits must be positive")
    seen_urls: set[str] = set()
    seen_hashes: set[str] = set()
    domain_counts: dict[str, int] = {}
    output: list[RetrievalCandidate] = []
    for candidate in candidates:
        hit = candidate.hit
        if hit.sourceurl in seen_urls or hit.content_hash in seen_hashes:
            continue
        domain = (hit.source_domain or "").casefold()
        if domain and domain_counts.get(domain, 0) >= max_per_source_domain:
            continue
        output.append(candidate)
        seen_urls.add(hit.sourceurl)
        seen_hashes.add(hit.content_hash)
        if domain:
            domain_counts[domain] = domain_counts.get(domain, 0) + 1
        if len(output) >= limit:
            break
    return output


def _validate_vector(vector: Any, dimension: int) -> list[float]:
    if not isinstance(vector, list) or len(vector) != dimension:
        actual = len(vector) if isinstance(vector, list) else type(vector).__name__
        raise RetrievalValidationError(f"query embedding dimension {actual} != configured {dimension}")
    result: list[float] = []
    for index, value in enumerate(vector):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise RetrievalValidationError(f"query embedding[{index}] must be numeric")
        numeric = float(value)
        if not math.isfinite(numeric):
            raise RetrievalValidationError(f"query embedding[{index}] must be finite")
        result.append(numeric)
    return result


def _dedupe_by_chunk_id(
    candidates: Sequence[RetrievalCandidate],
) -> list[RetrievalCandidate]:
    """Drop duplicate chunk IDs, keeping first-occurrence order.

    Fusion already yields unique chunk IDs, so this is defensive: it guarantees
    the reranker never receives the same chunk twice (which would corrupt the
    per-index score mapping) regardless of upstream behaviour, without disturbing
    the diversified ranking order of the surviving candidates.
    """
    seen: set[str] = set()
    unique: list[RetrievalCandidate] = []
    for candidate in candidates:
        chunk_id = candidate.hit.chunk_id
        if chunk_id in seen:
            continue
        seen.add(chunk_id)
        unique.append(candidate)
    return unique


def _rerank_candidates(
    subquery: Subquery,
    candidates: Sequence[RetrievalCandidate],
    reranker: Reranker | None,
    *,
    fail_open: bool,
) -> tuple[list[RetrievalCandidate], str | None, bool]:
    """Return (ranked candidates, degradation, request_issued).

    ``request_issued`` reflects whether a reranker call was actually made, so the
    caller can count real reranker requests for the execution metrics.
    """
    unique = _dedupe_by_chunk_id(candidates)
    if not unique:
        return unique, None, False
    if reranker is None:
        return unique, f"{subquery.id}:reranker:not_configured", False
    try:
        scores = reranker.rerank(
            subquery.semantic_query,
            [candidate.hit.document_text for candidate in unique],
        )
        if not isinstance(scores, list) or len(scores) != len(unique):
            raise RetrievalValidationError(
                f"reranker returned {len(scores) if isinstance(scores, list) else type(scores).__name__} "
                f"scores for {len(unique)} candidates"
            )
        reranked: list[RetrievalCandidate] = []
        for index, (candidate, score) in enumerate(zip(unique, scores)):
            if isinstance(score, bool) or not isinstance(score, (int, float)):
                raise RetrievalValidationError(f"reranker score[{index}] must be numeric")
            numeric = float(score)
            if not math.isfinite(numeric):
                raise RetrievalValidationError(f"reranker score[{index}] must be finite")
            reranked.append(replace(candidate, rerank_score=numeric))
        reranked.sort(key=lambda item: (-float(item.rerank_score), -item.rrf_score, item.hit.chunk_id))
        return reranked, None, True
    except ExternalServiceError as exc:
        if not fail_open:
            raise
        return unique, f"{subquery.id}:reranker:{type(exc).__name__}", True


def _all_subqueries(plan: QueryPlan) -> dict[str, Subquery]:
    return {
        subquery.id: subquery
        for branch in plan.analysis_branches
        for subquery in branch.subqueries
    }


def _merge_global_seeds(
    results: Sequence[SubqueryRetrieval],
    *,
    max_articles_total: int,
    max_per_source_domain: int,
) -> list[RetrievalCandidate]:
    """Round-robin subqueries, preserving one article while merging its provenance."""
    selected: list[RetrievalCandidate] = []
    article_to_index: dict[tuple[str, str], int] = {}
    domain_counts: dict[str, int] = {}
    max_depth = max((len(result.candidates) for result in results), default=0)
    for depth in range(max_depth):
        for result in results:
            if depth >= len(result.candidates):
                continue
            candidate = result.candidates[depth]
            key = candidate.hit.article_key
            existing_index = article_to_index.get(key)
            if existing_index is not None:
                existing = selected[existing_index]
                combined_ids = tuple(dict.fromkeys((*existing.subquery_ids, *candidate.subquery_ids)))
                selected[existing_index] = replace(existing, subquery_ids=combined_ids)
                continue
            if len(selected) >= max_articles_total:
                continue
            domain = (candidate.hit.source_domain or "").casefold()
            if domain and domain_counts.get(domain, 0) >= max_per_source_domain:
                continue
            article_to_index[key] = len(selected)
            selected.append(candidate)
            if domain:
                domain_counts[domain] = domain_counts.get(domain, 0) + 1
    return selected


def _expected_adjacent_ids(seed: SearchHit, radius: int) -> list[str]:
    start = max(0, seed.chunk_number - radius)
    end = min(seed.chunk_count - 1, seed.chunk_number + radius)
    # Preserve the seed's source-qualified prefix so cross-source hits
    # (e.g. china_myanmar_scraped_articles) request their own neighbours rather
    # than colliding with the scraped_articles namespace.
    return [
        f"{seed.source_table}-{seed.article_id}-{number:04d}"
        for number in range(start, end + 1)
    ]


def _adjacent_request_ids(seeds: Sequence[RetrievalCandidate], radius: int) -> list[str]:
    """Deduplicated neighbour chunk IDs (excluding seeds) an mget would fetch."""
    return list(
        dict.fromkeys(
            chunk_id
            for seed in seeds
            for chunk_id in _expected_adjacent_ids(seed.hit, radius)
            if chunk_id != seed.hit.chunk_id
        )
    )


def expand_adjacent_chunks(
    seeds: Sequence[RetrievalCandidate],
    backend: SearchBackend,
    *,
    radius: int,
    fail_open: bool,
) -> tuple[list[EvidenceChunk], str | None]:
    """Fetch each seed's bounded neighbors and emit every chunk once with provenance."""
    if not seeds:
        return [], None
    requested_ids = _adjacent_request_ids(seeds, radius)
    fetched: dict[str, SearchHit] = {}
    degradation: str | None = None
    if requested_ids:
        try:
            fetched_hits = backend.mget_chunks(requested_ids)
            for hit in fetched_hits:
                if hit.chunk_id not in requested_ids:
                    raise RetrievalValidationError(
                        f"adjacent mget returned unrequested chunk_id {hit.chunk_id!r}"
                    )
                if hit.chunk_id in fetched:
                    raise RetrievalValidationError(
                        f"adjacent mget returned duplicate chunk_id {hit.chunk_id!r}"
                    )
                fetched[hit.chunk_id] = hit
            missing_count = len(set(requested_ids) - set(fetched))
            if missing_count:
                degradation = f"adjacent_expansion:missing:{missing_count}"
        except ExternalServiceError as exc:
            if not fail_open:
                raise
            degradation = f"adjacent_expansion:{type(exc).__name__}"
            fetched = {}

    state: dict[str, dict[str, Any]] = {}
    for seed_rank, seed in enumerate(seeds, start=1):
        expected_ids = _expected_adjacent_ids(seed.hit, radius)
        for chunk_id in expected_ids:
            hit = seed.hit if chunk_id == seed.hit.chunk_id else fetched.get(chunk_id)
            if hit is None:
                continue
            if hit.article_id != seed.hit.article_id:
                raise RetrievalValidationError(
                    f"adjacent chunk {chunk_id!r} article_id {hit.article_id} "
                    f"does not match seed article_id {seed.hit.article_id}"
                )
            item = state.setdefault(
                chunk_id,
                {
                    "hit": hit,
                    "primary": False,
                    "seed_chunk_ids": [],
                    "subquery_ids": [],
                    "seed_rank": seed_rank,
                },
            )
            item["primary"] = item["primary"] or chunk_id == seed.hit.chunk_id
            item["seed_rank"] = min(item["seed_rank"], seed_rank)
            if seed.hit.chunk_id not in item["seed_chunk_ids"]:
                item["seed_chunk_ids"].append(seed.hit.chunk_id)
            for subquery_id in seed.subquery_ids:
                if subquery_id not in item["subquery_ids"]:
                    item["subquery_ids"].append(subquery_id)
    evidence = [
        EvidenceChunk(
            hit=item["hit"],
            context_role="primary" if item["primary"] else "adjacent",
            seed_chunk_ids=tuple(item["seed_chunk_ids"]),
            subquery_ids=tuple(item["subquery_ids"]),
            seed_rank=item["seed_rank"],
        )
        for item in state.values()
    ]
    evidence.sort(key=lambda item: (item.seed_rank, item.hit.article_id, item.hit.chunk_number))
    return evidence, degradation


def _elapsed(start: float) -> float:
    """Non-negative wall seconds since ``start`` (perf_counter is monotonic)."""
    return max(0.0, time.perf_counter() - start)


@dataclass(frozen=True)
class _PreparedSubquery:
    subquery: Subquery
    candidates: list[RetrievalCandidate]
    degradations: list[str]
    bm25_count: int
    vector_count: int
    fused_count: int


@dataclass(frozen=True)
class _RerankOutcome:
    candidates: list[RetrievalCandidate]
    degradation: str | None
    requested: bool


class HybridRetrievalPipeline:
    """Query-plan to deterministic, provenance-preserving evidence pack."""

    def __init__(
        self,
        *,
        embedder: QueryEmbedder,
        backend: SearchBackend,
        reranker: Reranker | None = None,
        config: RetrievalConfig | None = None,
    ):
        self.embedder = embedder
        self.backend = backend
        self.reranker = reranker
        self.config = config or RetrievalConfig()

    def _embed_subqueries(
        self, subqueries: Sequence[Subquery]
    ) -> tuple[dict[str, tuple[float, ...] | None], dict[str, str], int]:
        """Embed every planner-order semantic query in one batch call.

        Returns ``(vector_by_id, embed_error_by_id, embedding_requests)``. A batch
        embedding *service* failure (``ExternalServiceError``) is fail-open: every
        subquery's vector channel is degraded and BM25 continues. A contract
        violation (wrong count or dimension) stays a hard ``RetrievalValidationError``.
        """
        vector_by_id: dict[str, tuple[float, ...] | None] = {sq.id: None for sq in subqueries}
        embed_error_by_id: dict[str, str] = {}
        if not subqueries or not self.config.vector_search_enabled:
            return vector_by_id, embed_error_by_id, 0
        semantic_queries = [sq.semantic_query for sq in subqueries]
        try:
            vectors = self.embedder.embed(semantic_queries)
        except ExternalServiceError as exc:
            error = type(exc).__name__
            for sq in subqueries:
                embed_error_by_id[sq.id] = error
            return vector_by_id, embed_error_by_id, 1
        if not isinstance(vectors, list) or len(vectors) != len(semantic_queries):
            got = len(vectors) if isinstance(vectors, list) else type(vectors).__name__
            raise RetrievalValidationError(
                f"query embedder returned {got} vectors for {len(semantic_queries)} semantic queries"
            )
        for sq, vector in zip(subqueries, vectors):
            vector_by_id[sq.id] = tuple(_validate_vector(vector, self.config.vector_dimension))
        return vector_by_id, embed_error_by_id, 1

    def _build_search_requests(
        self,
        subqueries: Sequence[Subquery],
        vector_by_id: Mapping[str, tuple[float, ...] | None],
        prefilter_by_id: Mapping[str, list[int]] | None = None,
    ) -> list[SubquerySearchRequest]:
        prefilter_by_id = prefilter_by_id or {}
        trusted_size = self.config.trusted_max_hits if self.config.trusted_enabled else None
        trusted_timeout_s = self.config.trusted_timeout_s if self.config.trusted_enabled else None
        return [
            SubquerySearchRequest(
                subquery_id=sq.id,
                keyword_query=sq.keyword_query,
                metadata_filters=sq.metadata_filters,
                bm25_size=self.config.bm25_k,
                vector=vector_by_id.get(sq.id),
                vector_size=self.config.vector_k,
                prefilter_article_ids=prefilter_by_id.get(sq.id),
                trusted_size=trusted_size,
                trusted_timeout_s=trusted_timeout_s,
            )
            for sq in subqueries
        ]

    def _run_prefilter(
        self, subqueries: Sequence[Subquery]
    ) -> tuple[dict[str, list[int]], str | None, int]:
        """Bounded metadata-only prefilter stage (T5).

        Maps each subquery with whitelisted, non-empty ``metadata_filters`` to
        collapsed unique ``article_id`` values via the backend's
        ``prefilter_metadata`` (one batched ``_msearch``), then feeds those IDs
        into the BM25/vector/trusted searches as an additional filter. Runs
        after embedding and before the hybrid search. Fail-open: disabled
        config, no eligible subqueries, a backend lacking the optional method,
        or an ``ExternalServiceError`` all degrade to an unfiltered search
        rather than blocking retrieval.
        """
        if not self.config.prefilter_enabled:
            return {}, None, 0
        eligible = [sq for sq in subqueries if sq.metadata_filters]
        if not eligible:
            return {}, None, 0
        prefilter_fn = getattr(self.backend, "prefilter_metadata", None)
        if not callable(prefilter_fn):
            return {}, "prefilter:not_supported", 0
        try:
            result = prefilter_fn(eligible, max_article_ids=self.config.prefilter_max_article_ids)
        except ExternalServiceError as exc:
            return {}, f"prefilter:{type(exc).__name__}", 1
        return result, None, 1

    @staticmethod
    def _validate_batch_results(
        requests: Sequence[SubquerySearchRequest], results: Any
    ) -> dict[str, SubquerySearchResult]:
        if not isinstance(results, list) or len(results) != len(requests):
            got = len(results) if isinstance(results, list) else type(results).__name__
            raise RetrievalValidationError(
                f"batch search returned {got} results for {len(requests)} subqueries"
            )
        result_by_id: dict[str, SubquerySearchResult] = {}
        for request, result in zip(requests, results):
            if not isinstance(result, SubquerySearchResult) or result.subquery_id != request.subquery_id:
                raise RetrievalValidationError(
                    f"batch search result out of order for subquery {request.subquery_id!r}"
                )
            result_by_id[result.subquery_id] = result
        return result_by_id

    def _execute_searches(
        self, requests: Sequence[SubquerySearchRequest]
    ) -> tuple[dict[str, SubquerySearchResult], int, bool, float]:
        """Run all BM25 + vector (+ trusted) searches.

        Returns ``(by_id, requests, fallback, trusted_elapsed_s)``.

        Production backends expose ``batch_hybrid_search`` and are driven with one
        ``_msearch`` (``opensearch_requests == 1``) that also carries each
        eligible subquery's trusted-index BM25 subsearch (T14) when
        ``request.trusted_size`` is set, so trusted search shares the same
        batched round trip and ``trusted_elapsed_s`` is left ``0.0`` (its cost is
        already inside the returned wall time of this call). Injected/offline
        backends without ``batch_hybrid_search`` use the sequential per-subquery
        fallback, where trusted search is a separate, precisely timed call to
        ``trusted_bm25_search``. A whole-batch service failure is fail-open:
        every channel (including trusted) is degraded so BM25/vector both fall
        back to empty rather than raising.
        """
        if not requests:
            return {}, 0, False, 0.0
        batch = getattr(self.backend, "batch_hybrid_search", None)
        if callable(batch):
            try:
                results = batch(list(requests))
            except ExternalServiceError as exc:
                error = type(exc).__name__
                degraded = {
                    request.subquery_id: SubquerySearchResult(
                        subquery_id=request.subquery_id,
                        bm25_error=error,
                        vector_error=error if request.vector is not None else None,
                        trusted_error=error if request.trusted_size is not None else None,
                    )
                    for request in requests
                }
                return degraded, 1, False, 0.0
            return self._validate_batch_results(requests, results), 1, False, 0.0
        result_by_id: dict[str, SubquerySearchResult] = {}
        opensearch_requests = 0
        trusted_elapsed_s = 0.0
        trusted_fn = getattr(self.backend, "trusted_bm25_search", None)
        for request in requests:
            bm25_hits: tuple[SearchHit, ...] = ()
            vector_hits: tuple[SearchHit, ...] = ()
            trusted_hits: tuple[SearchHit, ...] = ()
            bm25_error: str | None = None
            vector_error: str | None = None
            trusted_error: str | None = None
            try:
                bm25_hits = tuple(
                    _search_with_prefilter(
                        self.backend.bm25_search,
                        request.keyword_query,
                        request.metadata_filters,
                        request.bm25_size,
                        prefilter_article_ids=request.prefilter_article_ids,
                    )
                )
            except ExternalServiceError as exc:
                bm25_error = type(exc).__name__
            opensearch_requests += 1
            if request.vector is not None:
                try:
                    vector_hits = tuple(
                        _search_with_prefilter(
                            self.backend.vector_search,
                            list(request.vector),
                            request.metadata_filters,
                            request.vector_size,
                            prefilter_article_ids=request.prefilter_article_ids,
                        )
                    )
                except ExternalServiceError as exc:
                    vector_error = type(exc).__name__
                opensearch_requests += 1
            if request.trusted_size is not None:
                if callable(trusted_fn):
                    t0_trusted = time.perf_counter()
                    try:
                        trusted_hits = tuple(
                            trusted_fn(
                                request.keyword_query,
                                request.metadata_filters,
                                size=request.trusted_size,
                                timeout_s=request.trusted_timeout_s,
                                prefilter_article_ids=request.prefilter_article_ids,
                            )
                        )
                    except ExternalServiceError as exc:
                        if not self.config.trusted_fail_open:
                            raise
                        trusted_error = type(exc).__name__
                    trusted_elapsed_s += _elapsed(t0_trusted)
                    opensearch_requests += 1
                else:
                    trusted_error = "not_supported"
            result_by_id[request.subquery_id] = SubquerySearchResult(
                subquery_id=request.subquery_id,
                bm25_hits=bm25_hits,
                vector_hits=vector_hits,
                bm25_error=bm25_error,
                vector_error=vector_error,
                trusted_hits=trusted_hits,
                trusted_error=trusted_error,
            )
        return result_by_id, opensearch_requests, True, trusted_elapsed_s

    def _prepare_subqueries(
        self,
        subqueries: Sequence[Subquery],
        result_by_id: Mapping[str, SubquerySearchResult],
        embed_error_by_id: Mapping[str, str],
    ) -> list["_PreparedSubquery"]:
        """Deterministic per-subquery fuse + diversify, in planner order.

        Trusted hits (T14, from the same batched search as BM25/vector) are
        merged with the BM25/vector fused results and their RRF scores are
        boosted by the configured ``trusted_rrf_boost`` value before
        diversification.
        """
        prepared: list[_PreparedSubquery] = []
        for sq in subqueries:
            result = result_by_id.get(sq.id, SubquerySearchResult(subquery_id=sq.id))
            degradations: list[str] = []
            if result.bm25_error:
                degradations.append(f"{sq.id}:bm25:{result.bm25_error}")
            embed_error = embed_error_by_id.get(sq.id)
            if embed_error:
                degradations.append(f"{sq.id}:vector:{embed_error}")
            elif result.vector_error:
                degradations.append(f"{sq.id}:vector:{result.vector_error}")
            if result.trusted_error:
                degradations.append(f"{sq.id}:trusted:{result.trusted_error}")
            fused = fuse_rankings(
                list(result.bm25_hits), list(result.vector_hits), rrf_k=self.config.rrf_k
            )
            # T14: merge trusted BM25 as an independent ranking channel. Its
            # rank starts at one regardless of the normal vector result count.
            if result.trusted_hits:
                fused = fuse_rankings(
                    list(result.bm25_hits),
                    list(result.vector_hits),
                    rrf_k=self.config.rrf_k,
                )
                fused = _merge_trusted_ranking(
                    fused,
                    result.trusted_hits,
                    boost=self.config.trusted_rrf_boost,
                    rrf_k=self.config.rrf_k,
                )
            diverse = diversify_candidates(
                fused,
                limit=self.config.rerank_pool_k,
                max_per_source_domain=self.config.max_per_source_domain,
            )
            prepared.append(
                _PreparedSubquery(
                    subquery=sq,
                    candidates=diverse,
                    degradations=degradations,
                    bm25_count=len(result.bm25_hits),
                    vector_count=len(result.vector_hits),
                    fused_count=len(fused),
                )
            )
        return prepared

    def _rerank_all(self, prepared: Sequence["_PreparedSubquery"]) -> list["_RerankOutcome"]:
        """Rerank each subquery concurrently; consume results in planner order.

        Each subquery fails open independently (``_rerank_candidates`` swallows an
        ``ExternalServiceError`` when configured). Consuming futures in submission
        order keeps the output identical to the sequential path.
        """
        if not prepared:
            return []

        def run(prep: "_PreparedSubquery") -> "_RerankOutcome":
            candidates, degradation, requested = _rerank_candidates(
                prep.subquery,
                prep.candidates,
                self.reranker,
                fail_open=self.config.reranker_fail_open,
            )
            return _RerankOutcome(candidates=candidates, degradation=degradation, requested=requested)

        workers = max(
            MIN_RERANKER_WORKERS, min(self.config.reranker_workers, len(prepared))
        )
        if workers <= 1:
            return [run(prep) for prep in prepared]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(run, prep) for prep in prepared]
            return [future.result() for future in futures]

    def retrieve(self, plan: QueryPlan) -> EvidencePack:
        started = time.perf_counter()
        subqueries_by_id = _all_subqueries(plan)
        ordered = [subqueries_by_id[sid] for sid in plan.suggested_retrieval_order]

        t0 = time.perf_counter()
        vector_by_id, embed_error_by_id, embedding_requests = self._embed_subqueries(ordered)
        embedding_s = _elapsed(t0)

        # T5: bounded metadata-only prefilter, after embedding and before the
        # hybrid search whose requests it feeds article-ID filters into.
        t0 = time.perf_counter()
        prefilter_by_id, prefilter_degradation, prefilter_requests = self._run_prefilter(ordered)
        prefilter_s = _elapsed(t0)

        requests = self._build_search_requests(ordered, vector_by_id, prefilter_by_id=prefilter_by_id)
        maintenance = CacheMaintenanceOutcome()
        if any(request.vector is not None for request in requests):
            maintain = getattr(self.backend, "maybe_clear_knn_cache", None)
            if getattr(self.backend, "is_production_backend", False) and callable(maintain):
                (
                    maintenance_requests,
                    checked,
                    full,
                    cleared,
                    failed,
                    detail,
                ) = maintain(enabled=self.config.auto_clear_knn_cache)
                maintenance = CacheMaintenanceOutcome(
                    checked=checked,
                    full=full,
                    cleared=cleared,
                    failed=failed,
                    requests=maintenance_requests,
                    detail=detail,
                )
        # A full/failed cache check is a safety signal, not a reason to issue a
        # vector request anyway. In particular, a successful clear evicts the
        # graph but does not make the 5.4M-vector index safe to reload into a
        # node with a 2GB native cache. Keep the BM25/trusted channels alive.
        vector_search_skipped = not self.config.vector_search_enabled
        vector_skip_reason: str | None = None
        if vector_search_skipped:
            vector_skip_reason = "disabled"
        elif maintenance.full or maintenance.failed or maintenance.cleared:
            vector_search_skipped = True
            vector_skip_reason = maintenance.detail or "knn_cache_unsafe"
        if vector_search_skipped:
            requests = [replace(request, vector=None) for request in requests]
        t0 = time.perf_counter()
        result_by_id, opensearch_requests, used_fallback, trusted_fallback_elapsed_s = (
            self._execute_searches(requests)
        )
        opensearch_s = _elapsed(t0)

        # T14: trusted-search metrics, harvested from the same search results
        # rather than a separate sequential loop. In batch mode the trusted
        # subsearch shares the single ``_msearch`` round trip, so its latency
        # is approximated by the shared ``opensearch_s``; in fallback mode it
        # was timed precisely inside ``_execute_searches``.
        if used_fallback:
            trusted_supported = callable(getattr(self.backend, "trusted_bm25_search", None))
            trusted_requests = sum(
                1 for request in requests
                if trusted_supported and request.trusted_size is not None
            )
        else:
            trusted_requests = sum(1 for request in requests if request.trusted_size is not None)
        trusted_hits_total = sum(len(result.trusted_hits) for result in result_by_id.values())
        trusted_degraded = any(result.trusted_error for result in result_by_id.values())
        if used_fallback:
            trusted_s = trusted_fallback_elapsed_s
        else:
            trusted_s = opensearch_s if trusted_requests > 0 else 0.0

        t0 = time.perf_counter()
        prepared = self._prepare_subqueries(ordered, result_by_id, embed_error_by_id)
        fusion_prep_s = _elapsed(t0)

        t0 = time.perf_counter()
        rerank_outcomes = self._rerank_all(prepared)
        rerank_s = _elapsed(t0)
        reranker_requests = sum(1 for outcome in rerank_outcomes if outcome.requested)

        results: list[SubqueryRetrieval] = []
        for prep, outcome in zip(prepared, rerank_outcomes):
            degradations = list(prep.degradations)
            if outcome.degradation:
                degradations.append(outcome.degradation)
            final = tuple(
                replace(candidate, subquery_ids=(prep.subquery.id,))
                for candidate in outcome.candidates[: self.config.per_subquery_k]
            )
            results.append(
                SubqueryRetrieval(
                    subquery_id=prep.subquery.id,
                    candidates=final,
                    bm25_count=prep.bm25_count,
                    vector_count=prep.vector_count,
                    fused_count=prep.fused_count,
                    degradations=tuple(degradations),
                )
            )
        results_tuple = tuple(results)

        seeds = tuple(
            _merge_global_seeds(
                results_tuple,
                max_articles_total=self.config.max_articles_total,
                max_per_source_domain=self.config.max_per_source_domain,
            )
        )
        mget_requests = 1 if _adjacent_request_ids(seeds, self.config.adjacent_radius) else 0
        t0 = time.perf_counter()
        chunks, adjacent_degradation = expand_adjacent_chunks(
            seeds,
            self.backend,
            radius=self.config.adjacent_radius,
            fail_open=self.config.adjacent_fail_open,
        )
        adjacency_s = _elapsed(t0)

        degradations = [
            degradation for result in results_tuple for degradation in result.degradations
        ]
        if adjacent_degradation:
            degradations.append(adjacent_degradation)
        if maintenance.failed:
            degradations.append(
                f"knn_cache_auto_clear:fail_open:{maintenance.detail or 'unknown'}"
            )
        if prefilter_degradation:
            degradations.append(prefilter_degradation)
        if vector_search_skipped:
            degradations.append(f"vector_search:skipped:{vector_skip_reason or 'unknown'}")
        metrics = RetrievalMetrics(
            embedding_s=embedding_s,
            opensearch_s=opensearch_s,
            fusion_prep_s=fusion_prep_s,
            rerank_s=rerank_s,
            adjacency_s=adjacency_s,
            total_s=_elapsed(started),
            embedding_requests=embedding_requests,
            opensearch_requests=opensearch_requests,
            reranker_requests=reranker_requests,
            mget_requests=mget_requests,
            used_batch_fallback=used_fallback,
            knn_cache_maintenance_requests=maintenance.requests,
            knn_cache_checked=maintenance.checked,
            knn_cache_full=maintenance.full,
            knn_cache_cleared=maintenance.cleared,
            knn_cache_clear_failed=maintenance.failed,
            knn_cache_detail=maintenance.detail,
            # T14
            trusted_s=trusted_s,
            trusted_requests=trusted_requests,
            trusted_degraded=trusted_degraded,
            trusted_hits=trusted_hits_total,
            # T5
            prefilter_s=prefilter_s,
            prefilter_requests=prefilter_requests,
            prefilter_degraded=prefilter_degradation is not None,
            vector_search_enabled=self.config.vector_search_enabled,
            vector_search_skipped=vector_search_skipped,
        )
        return EvidencePack(
            query_plan=plan,
            subquery_results=results_tuple,
            seeds=seeds,
            chunks=tuple(chunks),
            degradations=tuple(degradations),
            metrics=metrics,
        )
