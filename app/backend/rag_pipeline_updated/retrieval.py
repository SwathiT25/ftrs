"""Deterministic hybrid retrieval and evidence preparation for the RAG pipeline."""

from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Protocol, Sequence

from opentelemetry import trace as otel_trace

from .contracts import QueryPlan, Subquery
from .index_profile import CHUNK_GRAIN_PROFILE, IndexGrainProfile
from .recency import RecencyOutcome, compute_recency_outcome

# T43: retrieval substep spans. get_tracer() is always safe to call -- with no
# TracerProvider registered (the offline-test default, and any deployment with
# tracing disabled) it returns a no-op tracer whose start_as_current_span()
# and set_attribute() calls do nothing, so this import/call is never a reason
# retrieval behavior or offline tests change.
_tracer = otel_trace.get_tracer("rag-retrieval")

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
    """A single parsed OpenSearch hit at either index grain (T32).

    ``doc_id`` is the grain-independent citation identity (T33's future
    citation key): the OpenSearch ``_id`` itself, which equals ``chunk_id``
    at chunk grain and ``f"{source_table}-{article_id}"`` at article grain
    (see ``index_profile.py``'s ``id_builder`` per profile). ``chunk_id``
    survives as a chunk-grain-only detail -- populated at chunk grain,
    ``None`` at article grain, per requirements.md's "chunk_id/chunk_number/
    chunk_count are absent [at article grain] and must not be required".

    ``sourceurl``/``chunk_text``/``heading`` remain the canonical slots both
    grains populate (chunk grain writes them directly; article grain writes
    them via the profile's ``field_map`` redirection from ``url``/``content``/
    ``title``) so every existing caller in this module and in
    ``reasoning.py`` that reads ``hit.sourceurl`` / ``hit.chunk_text`` /
    ``hit.heading`` keeps working unchanged for chunk grain, and will work
    for article grain once a later task wires article-grain retrieval through
    ``retrieve()`` (not this task -- see ``from_opensearch``'s docstring).
    """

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
    # Chunk-grain-only details (T32). ``None`` for article-grain hits: an
    # article-grain document has no chunk position and no separate chunk_id
    # distinct from doc_id, per requirements.md.
    chunk_id: str | None = None
    chunk_number: int | None = None
    chunk_count: int | None = None

    @property
    def verified_published_at(self) -> datetime | None:
        """Return only a normalized, verified publication timestamp."""
        value = self.source.get("published_at")
        confidence = self.source.get("published_at_confidence")
        source = self.source.get("published_at_source")
        if not isinstance(value, str) or not value.strip():
            return None
        if confidence not in {"verified", "high"} or not isinstance(source, str) or not source.strip():
            return None
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None or parsed.tzinfo.utcoffset(parsed) is None:
            return None
        return parsed.astimezone(timezone.utc)

    @classmethod
    def from_opensearch(cls, hit: Mapping[str, Any], profile: "IndexGrainProfile" = CHUNK_GRAIN_PROFILE) -> "SearchHit":
        """Parse one raw OpenSearch hit into a :class:`SearchHit`.

        ``profile`` (T32) makes this grain-aware: it decides which
        ``_source`` fields are required, how the url/document-text/heading
        canonical slots are populated (``profile.field_map``), how
        ``article_id`` is typed, and how the hit's ``_id`` lineage is
        validated (``profile.id_builder``). The default is
        ``CHUNK_GRAIN_PROFILE`` so every caller that doesn't pass ``profile=``
        parses exactly as before with zero call-site changes. As of T39.5,
        ``retrieval_clients.py``'s live search path threads
        ``config.index_profile()`` through; ``news_service.py`` (the separate
        ``/api/news/recent`` endpoint) still does not -- see plan.md T39.5's
        explicit out-of-scope note. Query-body field projection is still
        chunk-grain-hardcoded regardless (T39.6, pending), so
        ``RAG_INDEX_GRAIN=article`` still fails every live query today even
        though hit-parsing itself is correct for both grains.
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
            """Field is not in the profile's required set: type-checked only,
            blank allowed (mirrors this method's historical ``heading``
            leniency) -- but the KEY must still exist in ``_source``; this
            does not tolerate an absent field (review finding #6: the old
            name "optional" implied absence-tolerance it never had). Not
            exercised by either concrete profile today (both require their
            url/text fields), kept for a future profile that chooses not to
            require one."""
            value = source.get(name)
            if not isinstance(value, str):
                raise RetrievalValidationError(f"OpenSearch hit._source.{name} must be a string ({label})")
            return value

        # article_id and content_hash are required at BOTH concrete profiles
        # today, unconditionally -- unlike url/text below, they are not
        # gated on `name in required`. This is intentional, not an
        # oversight (review finding #5): article_id backs `identity`/
        # `article_key`-style dedupe keys and content_hash backs duplicate
        # detection, both structural to how ANY grain's hits get deduped
        # downstream, so a profile that omitted either from its
        # required_hit_fields would still need this method to demand it.
        # article_id: profile-driven, not hardcoded to chunk grain's type.
        # [RESOLVED post-T32, Claude, 2026-08-06: T32 originally found
        # ARTICLE_GRAIN_PROFILE.article_id_type == "str" (T31's value, read
        # from the OpenSearch "keyword" mapping name) contradicted live
        # recon showing article_id as a JSON int in every real sampled
        # document, and worked around it here with a permissive int-or-str
        # parse. The real bug was upstream: index_profile.py's
        # article_id_type conflated the field's OpenSearch mapping type with
        # its actual _source JSON type -- those are different things, and
        # _source is stored verbatim regardless of mapping. Corrected
        # ARTICLE_GRAIN_PROFILE.article_id_type to "int" at the source, so
        # both concrete grains take the same strict required_int() path
        # today. The "str" branch is kept, not deleted, as legitimate
        # profile-driven behavior for a hypothetical future grain whose
        # article_id genuinely is a string in _source -- it is simply
        # unreached by either of today's two profiles.]
        if profile.article_id_type == "int":
            article_id: int | str = required_int("article_id")
        elif profile.article_id_type == "str":
            article_id = required_string("article_id")
        else:  # pragma: no cover - IndexGrainProfile.__post_init__ already rejects this
            raise RetrievalValidationError(
                f"unknown profile.article_id_type {profile.article_id_type!r} ({label})"
            )

        # Historical ``scraped_articles`` chunk-grain documents omit
        # ``source_table``; the cross-source ingester (T17) only writes it for
        # non-default tables, so chunk grain keeps its historical-default
        # fallback. Article grain's ingester always writes source_table
        # (T32's required set), so a missing value is a real error there.
        if "source_table" in required:
            source_table = required_string("source_table")
        else:
            raw_source_table = source.get("source_table", "scraped_articles")
            if not isinstance(raw_source_table, str) or not raw_source_table.strip():
                raise RetrievalValidationError(f"OpenSearch hit._source.source_table must be a non-blank string ({label})")
            source_table = raw_source_table

        hit_id = hit.get("_id")

        if profile.grain == "chunk":
            # Unchanged chunk-grain lineage check, just generalized to read
            # the deterministic id through profile.id_builder instead of a
            # hardcoded f-string (T32: "generalizes today's hit._id ==
            # chunk_id check to hit._id == profile.id_builder(source)").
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
            # Article grain has no chunk_id/chunk_number/chunk_count concept
            # (requirements.md: "absent and must not be required"). doc_id
            # IS the OpenSearch _id, validated against the profile's
            # id_builder rather than a separate stored field.
            chunk_id = None
            chunk_number = None
            chunk_count = None
            expected_doc_id = profile.id_builder(source)
            if hit_id is not None and hit_id != expected_doc_id:
                raise RetrievalValidationError(
                    f"OpenSearch _id {hit_id!r} does not match expected document id {expected_doc_id!r} ({label})"
                )
            doc_id = expected_doc_id

        # doc_id is bound above in both grain branches -- interpolated into
        # every remaining validation message so a malformed-hit error in
        # production identifies WHICH document failed (review finding #3;
        # the refactor had dropped this from five messages).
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
        # profile's field_map (T32) instead of hardcoded chunk field names --
        # chunk grain maps identically to today's field names (url->sourceurl,
        # text->chunk_text, heading->heading); article grain redirects from
        # url/content/title. ``heading`` keeps its historical chunk-grain
        # semantics exactly: type-checked only, blank allowed (NOT required
        # non-blank even though the underlying field is in required_hit_fields
        # for presence purposes) -- changing that would be an observable
        # chunk-grain behaviour change this task must not make.
        url_field = profile.field_map["url"]
        text_field = profile.field_map["text"]
        heading_field = profile.field_map["heading"]

        sourceurl = required_string(url_field) if url_field in required else present_but_possibly_blank_string(url_field)
        chunk_text = required_string(text_field) if text_field in required else present_but_possibly_blank_string(text_field)
        raw_heading = source.get(heading_field)
        if not isinstance(raw_heading, str):
            raise RetrievalValidationError(
                f"OpenSearch hit._source.{heading_field} for {doc_id!r} must be a string ({label})"
            )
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
        # article_id is int|str (grain-dependent) and chunk_number is
        # int|None (None at article grain) since T32 -- annotation corrected
        # so T38's identity re-keying doesn't inherit a stale signature
        # (review finding #4). Runtime-safe today: only used for tuple
        # equality at :701/:813, never arithmetic on these fields.
        return self.article_id, self.sourceurl, self.content_hash, self.chunk_number


@dataclass(frozen=True)
class RetrievalCandidate:
    hit: SearchHit
    bm25_rank: int | None
    vector_rank: int | None
    rrf_score: float
    rerank_score: float | None = None
    subquery_ids: tuple[str, ...] = ()
    # T50: explicit trusted-channel membership, set only by
    # ``_merge_trusted_ranking``. Carried forward through rerank/diversify so
    # the coverage-aware global selector (coverage.py) can treat trusted
    # status as one utility component instead of inferring it from a
    # score that may already have been shaped by unrelated boosts.
    from_trusted_channel: bool = False
    recent_lane: bool = False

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


def build_doc_id_chunk_loader(
    backend: SearchBackend,
) -> Callable[[Sequence[str]], tuple[EvidenceChunk, ...]]:
    """T57 remediation: a real, validated document-reload seam for durable
    session-evidence reuse (``session_evidence.PostgresSessionEvidenceStore``).

    Reuses the existing ``SearchBackend.mget_chunks`` ``_id``-lookup path --
    ``doc_id`` IS the OpenSearch ``_id`` at both index grains (see
    ``SearchHit``'s own docstring) -- so no new retrieval code path is
    introduced. Only doc_ids OpenSearch actually reports ``found=True`` for
    come back; nothing is fabricated for a missing document. Returned chunks
    carry ``subquery_ids=()`` because a bare doc-id reload has no branch
    association of its own -- the caller (``PostgresSessionEvidenceStore.
    get_chunks``) reattaches each document's original subquery mapping from
    the persisted record before handing chunks back to the coordinator, so
    T57 finding 3's coverage accounting stays honest.

    Deliberately does not catch exceptions (e.g. ``mget_chunks`` raising
    because the live index profile doesn't match ``CHUNK_GRAIN_PROFILE`` --
    a pre-existing, out-of-scope limitation of ``mget_chunks`` itself, T39.6)
    -- the caller is required to treat any failure here as a durable-reuse
    miss and fail open to full retrieval, never to let it break a turn.
    """

    def _load(doc_ids: Sequence[str]) -> tuple[EvidenceChunk, ...]:
        unique_ids = list(dict.fromkeys(doc_ids))
        if not unique_ids:
            return ()
        hits = backend.mget_chunks(unique_ids)
        return tuple(
            EvidenceChunk(
                hit=hit, context_role="primary", seed_chunk_ids=(),
                subquery_ids=(), seed_rank=1,
            )
            for hit in hits
        )

    return _load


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
    recency_policy_enabled: bool = False
    recency_recent_candidates: int = 0
    recency_older_candidates: int = 0
    recency_unknown_date_count: int = 0
    recency_anomaly_count: int = 0
    recency_degraded: bool = False
    recency_degradation_reason: str = ""
    # T73: temporal-scope enforcement observability. ``temporal_scope`` is the
    # query intent's scope kind (strict/policy/open, "" when no intent),
    # ``temporal_precision`` is "date"/"timestamp" ("" when no intent),
    # ``temporal_strict_subqueries`` counts subqueries whose search carried a
    # hard publication bound, and ``temporal_scope_excluded_hits`` counts hits
    # the application dropped because their verified publication instant was
    # missing or outside that bound.
    temporal_scope: str = ""
    temporal_precision: str = ""
    temporal_strict_subqueries: int = 0
    temporal_scope_excluded_hits: int = 0
    # Vector retrieval can be disabled when the native OpenSearch k-NN cache
    # cannot safely hold the configured graph. BM25 remains available.
    vector_search_enabled: bool = True
    vector_search_skipped: bool = False
    # T57: session-evidence reuse observability, set by run_rag_timed after
    # retrieval (session_evidence.build_reuse_metrics_kwargs) -- never set by
    # HybridRetrievalPipeline.retrieve() itself, which knows nothing about
    # session state. Defaults are all "reuse never attempted" so every
    # historical/offline EvidencePack construction stays valid.
    session_evidence_reuse_attempted: bool = False
    session_evidence_reuse_used: bool = False
    session_evidence_reuse_reason: str = ""
    session_evidence_reuse_missing_dimensions: int = 0
    session_evidence_fingerprint: str = ""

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
        # T57 session-evidence reuse metrics validation
        for name in ("session_evidence_reuse_attempted", "session_evidence_reuse_used"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"RetrievalMetrics.{name} must be a boolean")
        if not isinstance(self.session_evidence_reuse_reason, str):
            raise ValueError("RetrievalMetrics.session_evidence_reuse_reason must be a string")
        if not isinstance(self.session_evidence_fingerprint, str):
            raise ValueError("RetrievalMetrics.session_evidence_fingerprint must be a string")
        if (
            isinstance(self.session_evidence_reuse_missing_dimensions, bool)
            or not isinstance(self.session_evidence_reuse_missing_dimensions, int)
            or self.session_evidence_reuse_missing_dimensions < 0
        ):
            raise ValueError(
                "RetrievalMetrics.session_evidence_reuse_missing_dimensions must be a non-negative integer"
            )
        for name in ("recency_recent_candidates", "recency_older_candidates", "recency_unknown_date_count", "recency_anomaly_count"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"RetrievalMetrics.{name} must be a non-negative integer")
        if not isinstance(self.recency_policy_enabled, bool) or not isinstance(self.recency_degraded, bool):
            raise ValueError("RetrievalMetrics recency flags must be booleans")
        if not isinstance(self.recency_degradation_reason, str):
            raise ValueError("RetrievalMetrics.recency_degradation_reason must be a string")
        if not isinstance(self.temporal_scope, str) or not isinstance(self.temporal_precision, str):
            raise ValueError("RetrievalMetrics temporal scope/precision must be strings")
        for name in ("temporal_strict_subqueries", "temporal_scope_excluded_hits"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"RetrievalMetrics.{name} must be a non-negative integer")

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
            "recency_policy_enabled": self.recency_policy_enabled,
            "recency_recent_candidates": self.recency_recent_candidates,
            "recency_older_candidates": self.recency_older_candidates,
            "recency_unknown_date_count": self.recency_unknown_date_count,
            "recency_anomaly_count": self.recency_anomaly_count,
            "recency_degraded": self.recency_degraded,
            "recency_degradation_reason": self.recency_degradation_reason,
            # T73
            "temporal_scope": self.temporal_scope,
            "temporal_precision": self.temporal_precision,
            "temporal_strict_subqueries": self.temporal_strict_subqueries,
            "temporal_scope_excluded_hits": self.temporal_scope_excluded_hits,
            "vector_search_enabled": self.vector_search_enabled,
            "vector_search_skipped": self.vector_search_skipped,
            # T57
            "session_evidence_reuse_attempted": self.session_evidence_reuse_attempted,
            "session_evidence_reuse_used": self.session_evidence_reuse_used,
            "session_evidence_reuse_reason": self.session_evidence_reuse_reason,
            "session_evidence_reuse_missing_dimensions": self.session_evidence_reuse_missing_dimensions,
            "session_evidence_fingerprint": self.session_evidence_fingerprint,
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
    # Publication-time bound. With ``publication_precision == "date"`` the two
    # strings are inclusive ``YYYY-MM-DD`` calendar days; with
    # ``"timestamp"`` they are inclusive ISO-8601 UTC instants that the backend
    # must apply exactly (never widened to a whole day).
    publication_range: tuple[str, str] | None = None
    publication_precision: str = "date"
    # ``recent_lane``: a *policy* window (default/latest). The backend issues an
    # unbounded broad lane plus a bounded recent lane so strong older evidence
    # stays reachable and is disclosed as a fallback.
    recent_lane: bool = False
    # ``strict_scope`` (T73): the analyst bounded the span themselves. The
    # backend issues only bounded lanes -- no unbounded fallback -- and
    # ``HybridRetrievalPipeline`` additionally drops any returned hit whose
    # verified publication instant is missing or outside the bound.
    strict_scope: bool = False

    def __post_init__(self) -> None:
        if self.publication_precision not in {"date", "timestamp"}:
            raise ValueError("publication_precision must be 'date' or 'timestamp'")
        if self.recent_lane and self.strict_scope:
            raise ValueError("a search request cannot be both a policy recent lane and a strict scope")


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
    recent_bm25_hits: tuple[SearchHit, ...] = ()
    recent_vector_hits: tuple[SearchHit, ...] = ()
    recent_trusted_hits: tuple[SearchHit, ...] = ()
    recent_bm25_error: str | None = None
    recent_vector_error: str | None = None
    recent_trusted_error: str | None = None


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
    # T69: application-owned, immutable freshness classification. ``None`` is
    # the backward-compatible value when the policy is disabled or no temporal
    # plan was attached.
    recency_outcome: RecencyOutcome | None = None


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
    trusted_bm25_index: str | None = "scraped_articles_trusted"
    trusted_enabled: bool = True
    trusted_max_hits: int = 15
    trusted_timeout_s: float = 10.0
    trusted_fail_open: bool = True
    # Metadata prefilter (T5).
    prefilter_enabled: bool = True
    prefilter_max_article_ids: int = 20000
    # T68: publication-time policy. Disabled by default for byte-compatible
    # rollback. Dates are applied only when the hit carries verified
    # normalized publication metadata.
    recency_policy_enabled: bool = False
    recency_default_days: int = 90
    recency_weight: float = 0.05
    recency_min_relevance_ratio: float = 0.85
    # T35: reranker input cap, chars. Article-grain document_text can carry a
    # full unbounded article body; this caps what the reranker HTTP call
    # actually sends, independent of EvidenceRenderConfig.max_chars_per_chunk
    # (reasoning.py's render-for-synthesis cap, a different call path with
    # different length tolerances).
    # [CORRECTED, Claude, 2026-08-06: T35's original 4000 was picked assuming
    # BGE-M3's 8192-token EMBEDDING-model window applied to the reranker too.
    # Live verification against the actual production reranker endpoint
    # (http://192.168.200.22:11451/v1/rerank) found it enforces its OWN,
    # much smaller 512-token context length ("This model's maximum context
    # length is 512 tokens") -- a different, smaller model than the embedder,
    # not a shared budget. At 4000 chars every real article-length candidate
    # 400s with a BadRequestError, silently degrading every subquery's
    # reranking (fail-open) and producing zero citations end-to-end -- this
    # was a real, live-verified production bug, not a hypothetical.
    # Empirically bisected against real article content (T30's sample doc)
    # and a realistic long query (271 chars) together: 2000 chars is
    # confirmed safe (well under 512 tokens), 2200 chars already exceeds it
    # (520 tokens). 1800 is the new default -- comfortably under the
    # confirmed-safe 2000-char boundary, leaving margin for denser-tokenizing
    # real-world content (numbers, named entities, punctuation) than the one
    # sample article this was bisected against.]
    rerank_max_chars: int = 1800
    # T50: coverage-aware global evidence selection utility weights (source
    # doc §8.3). Trusted-source value is now an additive utility component
    # here, not a fixed RRF multiplier that can override a strong relevance
    # difference. Internal deterministic defaults only (T50 review #048
    # finding 4) -- not environment-configurable, per plan.md's "no env
    # wiring for selection weights" record. A freshness term was scaffolded
    # and removed (review #048 finding 3): ``published_at`` is currently
    # null on every live document (T51.5, unbackfilled), so any weight on it
    # would have been silently ignored rather than reward missing data.
    selection_trusted_weight: float = 0.15
    selection_coverage_weight: float = 0.2
    selection_corroboration_weight: float = 0.1
    selection_duplication_penalty: float = 0.5

    def __post_init__(self) -> None:
        if not isinstance(self.auto_clear_knn_cache, bool):
            raise ValueError("auto_clear_knn_cache must be a boolean")
        if not isinstance(self.vector_search_enabled, bool):
            raise ValueError("vector_search_enabled must be a boolean")
        if self.trusted_bm25_index is not None and not isinstance(self.trusted_bm25_index, str):
            raise ValueError("trusted_bm25_index must be a string or None")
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
            "rerank_max_chars": self.rerank_max_chars,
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
        if not isinstance(self.recency_policy_enabled, bool):
            raise ValueError("recency_policy_enabled must be a boolean")
        if isinstance(self.recency_default_days, bool) or not isinstance(self.recency_default_days, int):
            raise ValueError("recency_default_days must be an integer")
        if not 1 <= self.recency_default_days <= 3650:
            raise ValueError("recency_default_days must be between 1 and 3650")
        for name, value in {
            "recency_weight": self.recency_weight,
            "recency_min_relevance_ratio": self.recency_min_relevance_ratio,
        }.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                raise ValueError(f"{name} must be a finite number")
        if self.recency_weight < 0:
            raise ValueError("recency_weight must be non-negative")
        if not 0 < self.recency_min_relevance_ratio <= 1:
            raise ValueError("recency_min_relevance_ratio must be in (0, 1]")
        selection_weights = {
            "selection_trusted_weight": self.selection_trusted_weight,
            "selection_coverage_weight": self.selection_coverage_weight,
            "selection_corroboration_weight": self.selection_corroboration_weight,
            "selection_duplication_penalty": self.selection_duplication_penalty,
        }
        for name, value in selection_weights.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{name} must be a number")
            if not math.isfinite(float(value)):
                raise ValueError(f"{name} must be finite")
            if value < 0:
                raise ValueError(f"{name} must be non-negative")


def _validate_unique_ranking(name: str, hits: Sequence[SearchHit]) -> None:
    # T33: identity key is doc_id (grain-agnostic), not chunk_id (chunk-grain-
    # only, None at article grain). At chunk grain doc_id == chunk_id (T32), so
    # this is byte-identical to the pre-T33 chunk_id-keyed check.
    seen: set[str] = set()
    for hit in hits:
        if hit.doc_id in seen:
            raise RetrievalValidationError(f"{name} ranking contains duplicate doc_id {hit.doc_id!r}")
        seen.add(hit.doc_id)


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
    """Fuse two ordered rankings with deterministic reciprocal-rank fusion.

    Identity key is ``doc_id`` (T33): grain-agnostic (the OpenSearch ``_id``),
    unlike ``chunk_id`` which is ``None`` at article grain. At chunk grain
    ``doc_id == chunk_id`` (T32), so fusion is byte-identical to pre-T33.
    """
    if rrf_k < 1:
        raise ValueError("rrf_k must be positive")
    _validate_unique_ranking("BM25", bm25_hits)
    _validate_unique_ranking("vector", vector_hits)
    state: dict[str, dict[str, Any]] = {}
    for channel, hits in (("bm25", bm25_hits), ("vector", vector_hits)):
        for rank, hit in enumerate(hits, start=1):
            item = state.setdefault(
                hit.doc_id,
                {"hit": hit, "bm25_rank": None, "vector_rank": None, "rrf_score": 0.0},
            )
            if item["hit"].identity != hit.identity:
                raise RetrievalValidationError(
                    f"rankings disagree on lineage for doc_id {hit.doc_id!r}"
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
            item.hit.doc_id,
        )
    )
    return candidates


def _dedupe_hits_for_fusion(hits: Sequence[SearchHit]) -> list[SearchHit]:
    """Keep the first hit for each doc ID in a combined ranking (T33: doc_id,
    not chunk_id -- see ``fuse_rankings``).

    The caller supplies hits in deterministic channel order (normal vector
    first, trusted BM25 second), so a duplicate keeps its normal vector
    representation while trusted membership is tracked separately.
    """
    seen: set[str] = set()
    unique: list[SearchHit] = []
    for hit in hits:
        if hit.doc_id in seen:
            continue
        seen.add(hit.doc_id)
        unique.append(hit)
    return unique


def _merge_trusted_ranking(
    candidates: Sequence[RetrievalCandidate],
    trusted_hits: Sequence[SearchHit],
) -> list[RetrievalCandidate]:
    """Mark trusted-source membership. Never alters ``rrf_score``.

    This is membership tagging, not a ranking channel: trusted hits carry no
    rank-derived contribution to ``rrf_score`` at all. Any RRF-shaped
    contribution -- even unweighted -- still lets trusted membership move
    ``effective_score`` whenever
    reranking is disabled or fails open (``effective_score`` falls back to
    ``rrf_score``). Trusted membership must only ever contribute via
    ``coverage.SelectionPolicy.trusted_weight``'s additive utility term,
    never via relevance/RRF. So overlapping doc IDs keep their
    normal-channel ``rrf_score`` unchanged (only ``from_trusted_channel`` is
    set), and trusted-only docs are added as new candidates with a ``0.0``
    ``rrf_score`` placeholder -- enough to stay eligible for
    ``diversify_candidates``/rerank without ever outranking an
    organically-scored candidate.

    Identity key is ``doc_id`` (T33), not ``chunk_id`` -- see ``fuse_rankings``.
    """
    if not trusted_hits:
        return list(candidates)
    _validate_unique_ranking("trusted", trusted_hits)
    by_doc = {candidate.hit.doc_id: candidate for candidate in candidates}
    merged = list(candidates)
    for hit in trusted_hits:
        existing = by_doc.get(hit.doc_id)
        if existing is None:
            candidate = RetrievalCandidate(
                hit=hit,
                bm25_rank=None,
                vector_rank=None,
                rrf_score=0.0,
                from_trusted_channel=True,
            )
            merged.append(candidate)
            by_doc[hit.doc_id] = candidate
            continue
        if existing.hit.identity != hit.identity:
            raise RetrievalValidationError(
                f"rankings disagree on lineage for doc_id {hit.doc_id!r}"
            )
        updated = replace(existing, from_trusted_channel=True)
        merged[merged.index(existing)] = updated
        by_doc[hit.doc_id] = updated
    merged.sort(
        key=lambda item: (
            -item.rrf_score,
            min(item.bm25_rank or 10**9, item.vector_rank or 10**9),
            item.hit.doc_id,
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


def _prefilter_hits_to_doc_ids(hits: Sequence[Any], *, cap: int) -> list[str]:
    """Collapse metadata-prefilter hits to unique, capped ``doc_id`` values.

    T38: sibling of :func:`_prefilter_hits_to_article_ids` for grains where a
    bare ``article_id`` is not a safe identity key -- at article grain
    (``IndexGrainProfile.trusted_channel_shape == "same_index_filtered"``),
    ``scraped_articles`` and ``scraped_articles_trusted`` share one OpenSearch
    index and can carry the SAME numeric ``article_id`` for two completely
    different real documents. ``doc_id`` is already source_table-qualified by
    construction (``f"{source_table}-{article_id}"``, T32's ``id_builder``),
    so collapsing on it is collision-safe with zero new concepts.

    Accepts anything exposing a ``.doc_id`` attribute (a full
    :class:`SearchHit` or a lightweight prefilter-only stand-in), preserving
    first-occurrence order so the map/reduce prefilter stays deterministic --
    identical dedup/cap/ordering logic to ``_prefilter_hits_to_article_ids``,
    just keyed on ``doc_id`` instead of ``article_id``.
    """
    if cap < 1:
        raise ValueError("cap must be >= 1")
    seen: set[str] = set()
    ordered: list[str] = []
    for hit in hits:
        doc_id = hit.doc_id
        if doc_id in seen:
            continue
        seen.add(doc_id)
        ordered.append(doc_id)
        if len(ordered) >= cap:
            break
    return ordered


def diversify_candidates(
    candidates: Sequence[RetrievalCandidate],
    *,
    limit: int,
    max_per_source_domain: int,
) -> list[RetrievalCandidate]:
    """Keep one seed per document identity and cap each source domain.

    T50 (review #045 finding 2): this runs upstream of the coverage-aware
    selector (``coverage.py``), so deduping on ``sourceurl``/``content_hash``
    (``SearchHit.article_key``-style) silently dropped distinct cross-source
    article-grain documents that happen to share a URL or content
    fingerprint -- e.g. a trusted-index row and a normal-index row scraped
    from the same page -- before ``coverage._doc_identity`` and its
    trusted-provenance merging ever saw both. The dedup key here matches
    ``coverage._doc_identity``'s document-identity semantics,
    ``(source_table, article_id)``, which is stable across an article's
    chunks yet distinguishes cross-table duplicates that ``article_key``
    conflated.

    T50 (review #047 finding 1): a trusted-only hit (see ``_is_trusted_only``)
    is reserved through this pool cap unconditionally, at its unchanged
    relevance/effective score, so it is not silently discarded here whenever
    at least ``limit`` ordinary candidates rank ahead of it -- mirroring
    ``_cap_per_subquery``'s later, narrower fix for the same failure mode.
    Ordinary candidates keep their existing cap/domain-diversity semantics
    unchanged; trusted-only reservation never consumes ordinary pool or
    domain-cap budget.
    """
    if limit < 1 or max_per_source_domain < 1:
        raise ValueError("diversity limits must be positive")
    seen_docs: set[tuple[str, object]] = set()
    domain_counts: dict[str, int] = {}
    output: list[RetrievalCandidate] = []
    trusted_only_reserved: list[RetrievalCandidate] = []
    for candidate in candidates:
        hit = candidate.hit
        doc_key = (hit.source_table, hit.article_id)
        if doc_key in seen_docs:
            continue
        if _is_trusted_only(candidate):
            seen_docs.add(doc_key)
            trusted_only_reserved.append(candidate)
            continue
        if len(output) >= limit:
            continue
        domain = (hit.source_domain or "").casefold()
        if domain and domain_counts.get(domain, 0) >= max_per_source_domain:
            continue
        output.append(candidate)
        seen_docs.add(doc_key)
        if domain:
            domain_counts[domain] = domain_counts.get(domain, 0) + 1
    return output + trusted_only_reserved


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


def _dedupe_by_doc_id(
    candidates: Sequence[RetrievalCandidate],
) -> list[RetrievalCandidate]:
    """Drop duplicate doc IDs, keeping first-occurrence order (T33: doc_id,
    not chunk_id -- see ``fuse_rankings``).

    Fusion already yields unique doc IDs, so this is defensive: it guarantees
    the reranker never receives the same document twice (which would corrupt
    the per-index score mapping) regardless of upstream behaviour, without
    disturbing the diversified ranking order of the surviving candidates.
    """
    seen: set[str] = set()
    unique: list[RetrievalCandidate] = []
    for candidate in candidates:
        doc_id = candidate.hit.doc_id
        if doc_id in seen:
            continue
        seen.add(doc_id)
        unique.append(candidate)
    return unique


def _rerank_candidates(
    subquery: Subquery,
    candidates: Sequence[RetrievalCandidate],
    reranker: Reranker | None,
    *,
    fail_open: bool,
    rerank_max_chars: int,
) -> tuple[list[RetrievalCandidate], str | None, bool]:
    """Return (ranked candidates, degradation, request_issued).

    ``request_issued`` reflects whether a reranker call was actually made, so the
    caller can count real reranker requests for the execution metrics.

    T35: the text sent to the reranker is truncated to ``rerank_max_chars``
    here, call-scoped only. ``candidate.hit.chunk_text``/``document_text``
    are never mutated -- downstream evidence rendering/citation/synthesis
    needs the full untruncated text, which is a separate concern with its
    own cap (``EvidenceRenderConfig.max_chars_per_chunk``, a different call
    path).
    """
    unique = _dedupe_by_doc_id(candidates)
    if not unique:
        return unique, None, False
    if reranker is None:
        return unique, f"{subquery.id}:reranker:not_configured", False
    try:
        scores = reranker.rerank(
            subquery.semantic_query,
            [candidate.hit.document_text[:rerank_max_chars] for candidate in unique],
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
        reranked.sort(key=lambda item: (-float(item.rerank_score), -item.rrf_score, item.hit.doc_id))
        return reranked, None, True
    except ExternalServiceError as exc:
        if not fail_open:
            raise
        return unique, f"{subquery.id}:reranker:{type(exc).__name__}", True


def _is_trusted_only(candidate: RetrievalCandidate) -> bool:
    """A trusted-BM25 hit with no normal-channel (bm25/vector) representation.

    Identity, not score: ``_merge_trusted_ranking`` gives these a ``0.0``
    ``rrf_score`` placeholder (T50 review #045) and never sets ``bm25_rank``/
    ``vector_rank`` for them, unlike an overlapping trusted hit that keeps
    its normal-channel ranks and organic score.
    """
    return candidate.from_trusted_channel and candidate.bm25_rank is None and candidate.vector_rank is None


def _cap_per_subquery(
    candidates: Sequence[RetrievalCandidate], per_subquery_k: int
) -> list[RetrievalCandidate]:
    """Cap ordinary candidates to ``per_subquery_k`` without dropping
    trusted-only hits (T50 review #046 finding 1).

    Used only when reranking was disabled or failed open, so the fallback
    order is plain ``rrf_score`` -- a trusted-only candidate's ``0.0``
    placeholder then sorts it last, and an undifferentiated ``[:k]`` slice
    silently drops its ``from_trusted_channel`` signal before
    ``CoverageAwareSelector`` (coverage.py) ever sees it, whenever at least
    ``per_subquery_k`` ordinary candidates rank ahead of it. Trusted-only
    candidates are kept unconditionally, at their unchanged relevance/
    effective score, alongside (not instead of) the top ``per_subquery_k``
    ordinary candidates.
    """
    kept: list[RetrievalCandidate] = []
    ordinary_kept = 0
    for candidate in candidates:
        if _is_trusted_only(candidate):
            kept.append(candidate)
            continue
        if ordinary_kept < per_subquery_k:
            kept.append(candidate)
            ordinary_kept += 1
    return kept


def _all_subqueries(plan: QueryPlan) -> dict[str, Subquery]:
    return {
        subquery.id: subquery
        for branch in plan.analysis_branches
        for subquery in branch.subqueries
    }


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


def _primary_only_chunks(seeds: Sequence[RetrievalCandidate]) -> list[EvidenceChunk]:
    """Evidence chunks with adjacent-chunk expansion skipped entirely (T34).

    Each seed becomes its own ``context_role="primary"`` EvidenceChunk,
    unchanged, with zero backend calls -- used when
    ``IndexGrainProfile.adjacent_expansion_enabled`` is False (article grain).

    This is deliberately a separate code path from ``expand_adjacent_chunks``
    rather than that function called with ``radius=0``: article-grain hits
    have ``chunk_number=None`` (T32), and ``_expected_adjacent_ids`` computes
    ``seed.chunk_number - radius`` unconditionally, so even a radius-0 call
    would raise ``TypeError`` at article grain. ``seed_chunk_ids`` is left
    empty rather than set to ``(seed.hit.chunk_id,)`` for the same reason --
    chunk_id is None at article grain and downstream code
    (app_support.py's ``", ".join(chunk.seed_chunk_ids)``) requires str
    elements.
    """
    return [
        EvidenceChunk(
            hit=seed.hit,
            context_role="primary",
            seed_chunk_ids=(),
            subquery_ids=seed.subquery_ids,
            seed_rank=seed_rank,
        )
        for seed_rank, seed in enumerate(seeds, start=1)
    ]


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


def _recency_degradation_reason(
    *,
    policy_enabled: bool,
    requests: Sequence[SubquerySearchRequest],
    hits: Sequence[SearchHit],
) -> str:
    """Return a stable readiness reason while keeping retrieval fail-open.

    A strict scope (T73) is a publication-time request too: if it yields no
    verified timestamp at all, the same honest signal applies.
    """
    if not policy_enabled or not any(request.recent_lane or request.strict_scope for request in requests):
        return ""
    if not any(hit.verified_published_at is not None for hit in hits):
        return "publication_timestamp_unusable"
    return ""


def _filter_hits_in_scope(hits: Sequence[SearchHit], intent: Any) -> tuple[tuple[SearchHit, ...], set[str]]:
    """Keep only hits whose *verified* publication instant ``intent`` contains.

    Returns ``(kept, dropped_doc_ids)``. A hit with no verified timestamp can
    never satisfy a strict bound, so it is dropped rather than passed through
    as if it were in scope.
    """
    kept = tuple(hit for hit in hits if intent.contains(hit.verified_published_at))
    dropped = {hit.doc_id for hit in hits if not intent.contains(hit.verified_published_at)}
    return kept, dropped


def _enforce_strict_scopes(
    requests: Sequence[SubquerySearchRequest],
    result_by_id: Mapping[str, SubquerySearchResult],
    temporal_plan: Any | None,
) -> tuple[dict[str, SubquerySearchResult], dict[str, set[str]], int]:
    """Apply each strict request's publication bound to its returned hits (T73).

    The batch backend already bounds every lane of a strict request, but this
    is the guarantee that survives (a) the sequential per-subquery fallback,
    whose ``bm25_search``/``vector_search`` calls carry no publication bound,
    (b) an injected backend that ignores the bound, and (c) date-vs-timestamp
    precision, which only the application can compare exactly. Returns the
    filtered results, the in-scope doc ids per strict subquery (these become
    the "recent"/in-window candidate set for that subquery), and the number of
    distinct documents dropped.
    """
    if temporal_plan is None:
        return dict(result_by_id), {}, 0
    filtered = dict(result_by_id)
    in_scope_ids: dict[str, set[str]] = {}
    dropped_ids: set[str] = set()
    for request in requests:
        if not request.strict_scope or request.publication_range is None:
            continue
        result = result_by_id.get(request.subquery_id)
        if result is None:
            continue
        intent = temporal_plan.for_subquery(request.subquery_id)
        if intent is None or not intent.is_strict:
            continue
        updates: dict[str, tuple[SearchHit, ...]] = {}
        for channel in (
            "bm25_hits", "vector_hits", "trusted_hits",
            "recent_bm25_hits", "recent_vector_hits", "recent_trusted_hits",
        ):
            kept, dropped = _filter_hits_in_scope(getattr(result, channel), intent)
            updates[channel] = kept
            dropped_ids |= dropped
        filtered[request.subquery_id] = replace(result, **updates)
        in_scope_ids[request.subquery_id] = {
            hit.doc_id for hits in updates.values() for hit in hits
        }
    return filtered, in_scope_ids, len(dropped_ids)


class HybridRetrievalPipeline:
    """Query-plan to deterministic, provenance-preserving evidence pack."""

    def __init__(
        self,
        *,
        embedder: QueryEmbedder,
        backend: SearchBackend,
        reranker: Reranker | None = None,
        config: RetrievalConfig | None = None,
        profile: IndexGrainProfile = CHUNK_GRAIN_PROFILE,
    ):
        self.embedder = embedder
        self.backend = backend
        self.reranker = reranker
        self.config = config or RetrievalConfig()
        # T34: which IndexGrainProfile this pipeline instance retrieves at.
        # Same threading convention as SearchHit.from_opensearch's own
        # ``profile`` kwarg (T32) -- an explicit, defaulted parameter rather
        # than a scattered ``if grain == "article"`` check. Defaulting to
        # CHUNK_GRAIN_PROFILE means every existing call site that does not
        # pass ``profile=`` keeps today's chunk-grain behaviour byte-identical.
        # build_pipeline_from_config passes it since T39.5; query-body field
        # projection is still chunk-grain-hardcoded regardless (T39.6, pending).
        self.profile = profile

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
        temporal_plan: Any | None = None,
    ) -> list[SubquerySearchRequest]:
        prefilter_by_id = prefilter_by_id or {}
        trusted_size = self.config.trusted_max_hits if self.config.trusted_enabled else None
        trusted_timeout_s = self.config.trusted_timeout_s if self.config.trusted_enabled else None
        def scope(sq: Subquery) -> tuple[tuple[str, str] | None, str, bool, bool]:
            """``(publication_range, precision, recent_lane, strict_scope)``.

            Policy modes (default/latest) get the configured recent window as a
            *recent lane* -- the backend pairs it with an unbounded broad lane.
            A strict scope (T73: today, yesterday, "past 24 hours", explicit
            dates/ranges, a bounded timeline) gets its exact bound as a hard
            filter and no broad lane. Open scopes carry no bound at all.
            """
            if not self.config.recency_policy_enabled or temporal_plan is None:
                return None, "date", False, False
            intent = temporal_plan.for_subquery(sq.id)
            if intent is None or intent.start_date is None or intent.end_date is None:
                return None, "date", False, False
            scope_kind = intent.scope
            if scope_kind == "open":
                return None, "date", False, False
            if intent.precision == "timestamp":
                publication_range = (intent.start_at.isoformat(), intent.end_at.isoformat())
                return publication_range, "timestamp", False, True
            start_date = intent.start_date
            if intent.mode == "default_recent":
                end_date = intent.end_date
                start_date = end_date - timedelta(days=self.config.recency_default_days - 1)
            publication_range = (start_date.isoformat(), intent.end_date.isoformat())
            if scope_kind == "policy":
                return publication_range, "date", True, False
            return publication_range, "date", False, True

        requests: list[SubquerySearchRequest] = []
        for sq in subqueries:
            publication_range, precision, recent, strict = scope(sq)
            requests.append(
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
                    publication_range=publication_range,
                    publication_precision=precision,
                    recent_lane=recent,
                    strict_scope=strict,
                )
            )
        return requests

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
            result = prefilter_fn(
                eligible,
                max_article_ids=self.config.prefilter_max_article_ids,
                profile=self.profile,
            )
        except ExternalServiceError as exc:
            return {}, f"prefilter:{type(exc).__name__}", 1
        zero_hit_ids = sorted(
            subquery_id
            for subquery_id, article_ids in result.items()
            if not article_ids
        )
        degradation = (
            ";".join(f"{subquery_id}:zero_hits:metadata_bypassed" for subquery_id in zero_hit_ids)
            if zero_hit_ids
            else None
        )
        return result, degradation, 1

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
        strict_scope_ids: Mapping[str, set[str]] | None = None,
    ) -> list["_PreparedSubquery"]:
        """Deterministic per-subquery fuse + diversify, in planner order.

        Trusted hits (T14, from the same batched search as BM25/vector) are
        merged into the BM25/vector fused results before diversification,
        marking ``from_trusted_channel`` without altering ``rrf_score``/
        relevance (T50, membership-only -- see ``_merge_trusted_ranking``).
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
            for channel, error in (
                ("bm25", result.recent_bm25_error),
                ("vector", result.recent_vector_error),
                ("trusted", result.recent_trusted_error),
            ):
                if error:
                    degradations.append(f"{sq.id}:recent_{channel}:{error}")
            recent_ids = {
                hit.doc_id
                for hits in (
                    result.recent_bm25_hits,
                    result.recent_vector_hits,
                    result.recent_trusted_hits,
                )
                for hit in hits
            }
            # T73: every surviving hit of a strict scope is, by construction,
            # inside the analyst's window -- it is "recent" for selection and
            # outcome purposes even though it arrived on a bounded broad lane.
            if strict_scope_ids and sq.id in strict_scope_ids:
                recent_ids |= strict_scope_ids[sq.id]
            bm25_hits = _dedupe_hits_for_fusion(
                (*result.recent_bm25_hits, *result.bm25_hits)
            )
            vector_hits = _dedupe_hits_for_fusion(
                (*result.recent_vector_hits, *result.vector_hits)
            )
            trusted_hits = _dedupe_hits_for_fusion(
                (*result.recent_trusted_hits, *result.trusted_hits)
            )
            fused = fuse_rankings(
                list(bm25_hits), list(vector_hits), rrf_k=self.config.rrf_k
            )
            fused = [replace(candidate, recent_lane=candidate.hit.doc_id in recent_ids) for candidate in fused]
            # T14: tag trusted BM25 membership. Membership-only (T50) -- see
            # ``_merge_trusted_ranking``'s docstring; it never touches
            # ``rrf_score``.
            if trusted_hits:
                fused = fuse_rankings(
                    list(bm25_hits),
                    list(vector_hits),
                    rrf_k=self.config.rrf_k,
                )
                fused = [replace(candidate, recent_lane=candidate.hit.doc_id in recent_ids) for candidate in fused]
                fused = _merge_trusted_ranking(fused, trusted_hits)
                fused = [replace(candidate, recent_lane=candidate.hit.doc_id in recent_ids) for candidate in fused]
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
                rerank_max_chars=self.config.rerank_max_chars,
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
        # Local import: retrieval_clients imports several names from this
        # module at its own top level, so a module-level import here would
        # be circular. sanitize_metadata_filters is a plain, side-effect-free
        # utility function -- safe to import lazily on every call.
        from .retrieval_clients import sanitize_metadata_filters

        started = time.perf_counter()
        subqueries_by_id = _all_subqueries(plan)
        ordered = [subqueries_by_id[sid] for sid in plan.suggested_retrieval_order]
        filter_degradations: list[str] = []
        sanitized_ordered: list[Subquery] = []
        with _tracer.start_as_current_span("retrieval.filter_sanitization"):
            for sq in ordered:
                clean_filters, dropped = sanitize_metadata_filters(
                    sq.metadata_filters, profile=self.profile
                )
                if dropped:
                    filter_degradations.append(
                        f"{sq.id}:metadata_filter:dropped_unknown_fields:{','.join(dropped)}"
                    )
                    sq = replace(sq, metadata_filters=clean_filters)
                sanitized_ordered.append(sq)
            ordered = sanitized_ordered

        t0 = time.perf_counter()
        with _tracer.start_as_current_span("retrieval.embedding") as _span:
            vector_by_id, embed_error_by_id, embedding_requests = self._embed_subqueries(ordered)
            _span.set_attribute("rag.embedding_requests", embedding_requests)
        embedding_s = _elapsed(t0)

        # T5: bounded metadata-only prefilter, after embedding and before the
        # hybrid search whose requests it feeds article-ID filters into.
        t0 = time.perf_counter()
        with _tracer.start_as_current_span("retrieval.metadata_prefilter") as _span:
            prefilter_by_id, prefilter_degradation, prefilter_requests = self._run_prefilter(ordered)
            _span.set_attribute("rag.prefilter_requests", prefilter_requests)
        prefilter_s = _elapsed(t0)

        # A successful metadata prefilter can legitimately return no articles
        # for one subquery (stale/absent metadata).  That is a fail-open
        # condition: do not turn the empty result into the low-level explicit
        # ``terms: {article_id: []}`` match-none request.  Clear both
        # restrictions for this generated fallback, while preserving the
        # existing meaning of an explicitly supplied empty ID list to the
        # low-level query builders.
        zero_hit_subqueries = {
            subquery_id
            for subquery_id, article_ids in prefilter_by_id.items()
            if not article_ids
        }
        if zero_hit_subqueries:
            ordered = [
                replace(subquery, metadata_filters={})
                if subquery.id in zero_hit_subqueries
                else subquery
                for subquery in ordered
            ]
        request_prefilter_by_id = {
            subquery_id: article_ids
            for subquery_id, article_ids in prefilter_by_id.items()
            if article_ids
        }
        requests = self._build_search_requests(
            ordered,
            vector_by_id,
            prefilter_by_id=request_prefilter_by_id,
            temporal_plan=getattr(plan, "temporal_intent", None),
        )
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
        with _tracer.start_as_current_span("retrieval.opensearch_msearch") as _span:
            result_by_id, opensearch_requests, used_fallback, trusted_fallback_elapsed_s = (
                self._execute_searches(requests)
            )
            _span.set_attribute("rag.opensearch_requests", opensearch_requests)
            _span.set_attribute("rag.used_batch_fallback", used_fallback)
        opensearch_s = _elapsed(t0)

        # T73: hard publication-time scopes are enforced here, after the
        # search and before anything counts, fuses or selects a hit. See
        # _enforce_strict_scopes for why the backend's own bound is not enough.
        temporal_plan = getattr(plan, "temporal_intent", None)
        result_by_id, strict_scope_ids, scope_excluded_count = _enforce_strict_scopes(
            requests, result_by_id, temporal_plan
        )
        strict_request_count = sum(1 for request in requests if request.strict_scope)

        # T68: bounded readiness signal. A missing/unmapped publication field
        # must not turn the broad lane into a match-none query; it is visible
        # as a degradation while ordinary retrieval remains usable.
        all_hits = [
            hit
            for result in result_by_id.values()
            for hits in (
                result.bm25_hits, result.vector_hits, result.trusted_hits,
                result.recent_bm25_hits, result.recent_vector_hits,
                result.recent_trusted_hits,
            )
            for hit in hits
        ]
        recent_candidate_ids = {
            hit.doc_id
            for result in result_by_id.values()
            for hits in (
                result.recent_bm25_hits, result.recent_vector_hits,
                result.recent_trusted_hits,
            )
            for hit in hits
        }
        for ids in strict_scope_ids.values():
            recent_candidate_ids |= ids
        verified_ids = {hit.doc_id for hit in all_hits if hit.verified_published_at is not None}
        unknown_date_count = len({hit.doc_id for hit in all_hits if hit.verified_published_at is None})
        as_of_date = None
        if temporal_plan is not None:
            try:
                as_of_date = datetime.fromisoformat(temporal_plan.query_intent.as_of).date()
            except (AttributeError, TypeError, ValueError):
                as_of_date = None
        anomaly_count = sum(
            1 for hit in {hit.doc_id: hit for hit in all_hits}.values()
            if as_of_date is not None
            and hit.verified_published_at is not None
            and hit.verified_published_at.date() > as_of_date
        )
        recency_degradation_reason = _recency_degradation_reason(
            policy_enabled=self.config.recency_policy_enabled,
            requests=requests,
            hits=all_hits,
        )
        recency_degraded = bool(recency_degradation_reason)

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
        with _tracer.start_as_current_span("retrieval.fusion"):
            prepared = self._prepare_subqueries(
                ordered, result_by_id, embed_error_by_id, strict_scope_ids=strict_scope_ids
            )
        fusion_prep_s = _elapsed(t0)

        t0 = time.perf_counter()
        with _tracer.start_as_current_span("retrieval.reranking") as _span:
            rerank_outcomes = self._rerank_all(prepared)
            # Setting the request-count attribute requires the span still be
            # open, so this sum (O(subquery count), immaterial next to the
            # actual rerank HTTP calls it's counting) stays inside the timed
            # region rather than after rerank_s below -- a span attribute
            # cannot be set after the span that would receive it has closed.
            reranker_requests = sum(1 for outcome in rerank_outcomes if outcome.requested)
            _span.set_attribute("rag.reranker_requests", reranker_requests)
        rerank_s = _elapsed(t0)

        results: list[SubqueryRetrieval] = []
        for prep, outcome in zip(prepared, rerank_outcomes):
            degradations = list(prep.degradations)
            if outcome.degradation:
                degradations.append(outcome.degradation)
            # T50 review #046 finding 1: only the fallback path (reranking
            # disabled or failed open, signalled by outcome.degradation) can
            # rank a trusted-only candidate below the ordinary top-k on its
            # unscored 0.0 placeholder; a real rerank score is a genuine
            # relevance judgment, so a plain slice is correct there.
            if outcome.degradation:
                capped = _cap_per_subquery(outcome.candidates, self.config.per_subquery_k)
            else:
                capped = outcome.candidates[: self.config.per_subquery_k]
            final = tuple(
                replace(candidate, subquery_ids=(prep.subquery.id,))
                for candidate in capped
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

        with _tracer.start_as_current_span("retrieval.global_selection") as _span:
            # T50: coverage-aware three-pass selection (coverage.py) replaces
            # the previous pure round-robin/RRF global merge. Local import:
            # coverage.py imports RetrievalCandidate/SubqueryRetrieval from
            # this module, so a module-level import here would be circular.
            from .coverage import CoverageAwareSelector, SelectionPolicy

            selector = CoverageAwareSelector(
                SelectionPolicy(
                    trusted_weight=self.config.selection_trusted_weight,
                    coverage_weight=self.config.selection_coverage_weight,
                    corroboration_weight=self.config.selection_corroboration_weight,
                    duplication_penalty=self.config.selection_duplication_penalty,
                    recency_weight=self.config.recency_weight,
                    recency_min_relevance_ratio=self.config.recency_min_relevance_ratio,
                )
            )
            seeds = tuple(
                selector.select_global_evidence(
                    results_tuple,
                    plan,
                    limit=self.config.max_articles_total,
                    max_per_source_domain=self.config.max_per_source_domain,
                )
            )
            _span.set_attribute("rag.evidence_seed_count", len(seeds))

        # T34: adjacent-chunk expansion is gated on the active profile, not a
        # local grain check -- requirements.md fixes this per grain already
        # (disabled at article grain: no _mget round trip, no degradation
        # string, radius forced to 0). When disabled, expand_adjacent_chunks
        # itself must not be called at all (see _primary_only_chunks's
        # docstring for why: it would raise on article grain's
        # chunk_number=None), so mget_requests is forced to 0 and no
        # degradation is ever produced here. This is its own span (not folded
        # into retrieval.global_selection above) because adjacency_s is its
        # own RetrievalMetrics field and its own _mget network round trip --
        # folding it in would misattribute adjacency latency to selection.
        with _tracer.start_as_current_span("retrieval.adjacency") as _span:
            if self.profile.adjacent_expansion_enabled:
                mget_requests = 1 if _adjacent_request_ids(seeds, self.config.adjacent_radius) else 0
                t0 = time.perf_counter()
                chunks, adjacent_degradation = expand_adjacent_chunks(
                    seeds,
                    self.backend,
                    radius=self.config.adjacent_radius,
                    fail_open=self.config.adjacent_fail_open,
                )
                adjacency_s = _elapsed(t0)
            else:
                mget_requests = 0
                t0 = time.perf_counter()
                chunks = _primary_only_chunks(seeds)
                adjacent_degradation = None
                adjacency_s = _elapsed(t0)
            _span.set_attribute("rag.mget_requests", mget_requests)

        degradations = [
            degradation for result in results_tuple for degradation in result.degradations
        ]
        # Surface planner-stage degradations (e.g. a deterministic fallback
        # plan after a planner failure, or a depth-repair shortfall) through
        # the same channel evidence-render and synthesis already treat as
        # authoritative -- otherwise a degraded plan reaches the LLM with no
        # visible sign anything went wrong.
        degradations.extend(plan.planner_degradations)
        degradations.extend(filter_degradations)
        if adjacent_degradation:
            degradations.append(adjacent_degradation)
        if maintenance.failed:
            degradations.append(
                f"knn_cache_auto_clear:fail_open:{maintenance.detail or 'unknown'}"
            )
        if prefilter_degradation:
            degradations.append(prefilter_degradation)
        if recency_degraded:
            degradations.append(f"recency:{recency_degradation_reason}")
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
            recency_policy_enabled=self.config.recency_policy_enabled,
            recency_recent_candidates=len(recent_candidate_ids),
            recency_older_candidates=len(verified_ids - recent_candidate_ids),
            recency_unknown_date_count=unknown_date_count,
            recency_anomaly_count=anomaly_count,
            recency_degraded=recency_degraded,
            recency_degradation_reason=recency_degradation_reason,
            # T73
            temporal_scope=str(getattr(getattr(temporal_plan, "query_intent", None), "scope", "") or ""),
            temporal_precision=str(getattr(getattr(temporal_plan, "query_intent", None), "precision", "") or ""),
            temporal_strict_subqueries=strict_request_count,
            temporal_scope_excluded_hits=scope_excluded_count,
            vector_search_enabled=self.config.vector_search_enabled,
            vector_search_skipped=vector_search_skipped,
        )
        recency_outcome = compute_recency_outcome(
            temporal_plan=temporal_plan,
            candidate_hits=all_hits,
            selected_hits=(chunk.hit for chunk in chunks),
            recent_candidate_ids=recent_candidate_ids,
            enabled=self.config.recency_policy_enabled,
            scope_excluded_count=scope_excluded_count,
        )
        return EvidencePack(
            query_plan=plan,
            subquery_results=results_tuple,
            seeds=seeds,
            chunks=tuple(chunks),
            degradations=tuple(degradations),
            metrics=metrics,
            recency_outcome=recency_outcome,
        )
