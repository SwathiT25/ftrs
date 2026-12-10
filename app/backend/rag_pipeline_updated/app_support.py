"""Shared, UI-agnostic wiring, timing, presenters, and health diagnostics.

Both the CLI (``rag_pipeline.cli``) and the Streamlit test app build their live
pipeline through :func:`build_pipeline_from_config` so there is a single place
that maps an immutable :class:`AppConfig` to live adapters. Every function here
is import-safe without Streamlit and pure enough to unit-test offline: the
presenters take domain objects and return plain ``dict``/``list`` structures,
and :func:`run_rag_timed` drives any object exposing ``planner``/``retrieval``/
``reasoner`` — a real pipeline or a fake.

Secrets (API keys, the OpenSearch password) are read only from the environment
inside :func:`build_pipeline_from_config`; they are never part of ``AppConfig``,
never rendered, and never logged.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field, replace as _dataclass_replace
from typing import Any, Callable, Mapping, MutableMapping, Protocol, Sequence

from .contracts import QueryPlan
from .india_router import IndiaRelevanceAssessment, IndiaRelevanceRouter, IndiaRouterConfig
from .pipeline import AgenticRAGPipeline
from .conversation import ConversationMemory
from .memory_capsule import TurnCapsule, derive_capsule
from .memory_selector import MemorySelection, select_from_memory
from .query_resolver import (
    DEFAULT_QUERY_RESOLVER_MAX_TOKENS,
    MAX_QUERY_RESOLVER_MAX_TOKENS,
    QueryContextResolver,
    QueryResolution,
    QueryResolverConfig,
)
from .session_evidence import (
    InMemorySessionEvidenceStore,
    NullSessionEvidenceStore,
    PostgresSessionEvidenceStore,
    SessionEvidenceCoordinator,
    SessionEvidenceStore,
    build_reuse_metrics_kwargs,
)
from .planner import (
    DEFAULT_PLANNER_MAX_TOKENS,
    MAX_PLANNER_MAX_TOKENS,
    QueryPlanner,
    QueryPlannerConfig,
)
from .planner_profile import determine_plan_profile
from .planner_v3 import CompactQueryPlanner
from .time_context import TimeContext, call_with_time_context, resolve_request_time_context
from .reasoning import (
    DEFAULT_REASONING_MAX_TOKENS,
    MAX_REASONING_MAX_TOKENS,
    CitedAnswer,
    EvidenceReasoner,
    EvidenceRenderConfig,
    ReasoningConfig,
)
from .specialist_reasoning import (
    DEFAULT_PACKET_MAX_CHARS,
    DEFAULT_PACKET_MAX_CHUNKS,
    DEFAULT_SPECIALIST_MAX_TOKENS,
    MAX_SPECIALIST_MAX_TOKENS,
    SpecialistReasoningConfig,
)
from .retrieval import (
    DEFAULT_RERANKER_WORKERS,
    EvidencePack,
    HybridRetrievalPipeline,
    RetrievalConfig,
    SearchBackend,
    build_doc_id_chunk_loader,
)
from .retrieval_clients import (
    BGERerankerHTTPClient,
    EmbeddingQueryConfig,
    OpenAIQueryEmbeddingClient,
    OpenSearchHTTPBackend,
    OpenSearchRetrievalConfig,
    DEFAULT_OPENSEARCH_TIMEOUT_S,
    MAX_OPENSEARCH_TIMEOUT_S,
    RerankerConfig,
)
from .index_profile import (
    DEFAULT_INDEX_GRAIN,
    VALID_INDEX_GRAINS,
    IndexGrainProfile,
    get_index_grain_profile,
)

logger = logging.getLogger("rag_pipeline.app_support")

# Confirmed live defaults (T18). These match the CLI defaults so the two entry
# points agree. Secrets are intentionally absent.
DEFAULT_LLM_ENDPOINT = "http://10.10.180.48:30004"
DEFAULT_LLM_MODEL = "gemma-4-26b-a4b-it"
DEFAULT_EMBEDDING_ENDPOINT = "http://192.168.200.22:11450/v1/embeddings"
DEFAULT_EMBEDDING_MODEL = "bge-m3"
DEFAULT_RERANKER_ENDPOINT = "http://192.168.200.22:11451/v1/rerank"
DEFAULT_RERANKER_MODEL = "bge-reranker"
DEFAULT_RERANKER_STYLE = "jina"
# The live Jina BGE reranker occasionally needs longer than the 60s
# ``RerankerConfig`` default for a subquery on this endpoint; 120s is the
# confirmed live default. Kept bounded so a UI typo cannot hang a run forever.
DEFAULT_RERANKER_TIMEOUT_S = 120.0
MAX_RERANKER_TIMEOUT_S = 600.0
DEFAULT_OPENSEARCH_URL = "http://10.10.180.48:9200"
DEFAULT_OPENSEARCH_INDEX = "gdelt-chunks"
# Informational default retained for diagnostics/documentation.  The current
# Gemma endpoint advertises a 262,144-token context window; generation remains
# independently capped by ``ReasoningConfig.max_tokens``.
DEFAULT_MAX_MODEL_LEN = 262144

# Environment variable names for secrets (never defaulted in the UI).
ENV_LLM_API_KEY = "RAG_LLM_API_KEY"
ENV_EMBEDDING_API_KEY = "RAG_EMBEDDING_API_KEY"
ENV_RERANKER_API_KEY = "RAG_RERANKER_API_KEY"
ENV_OPENSEARCH_PASSWORD = "RAG_OPENSEARCH_PASSWORD"
ENV_OPENSEARCH_USER = "RAG_OPENSEARCH_USER"


@dataclass(frozen=True)
class AppConfig:
    """Immutable, hashable configuration used as a resource-cache key.

    Contains only non-secret settings so it is safe to render and to use as a
    Streamlit cache key. Passwords/API keys are resolved from the environment at
    build time inside :func:`build_pipeline_from_config`.
    """

    llm_endpoint: str = DEFAULT_LLM_ENDPOINT
    llm_model: str = DEFAULT_LLM_MODEL
    planner_model: str | None = None
    india_router_model: str | None = None
    query_resolver_model: str | None = None
    embedding_endpoint: str = DEFAULT_EMBEDDING_ENDPOINT
    embedding_model: str = DEFAULT_EMBEDDING_MODEL
    opensearch_url: str = DEFAULT_OPENSEARCH_URL
    opensearch_index: str = DEFAULT_OPENSEARCH_INDEX
    opensearch_user: str | None = None
    # Per-request cap, including batched _msearch. Cold k-NN graph loads may
    # exceed the old 30 s transport default, but callers remain bounded.
    opensearch_timeout_s: float = DEFAULT_OPENSEARCH_TIMEOUT_S
    # T31: which IndexGrainProfile ("chunk" | "article") the pipeline uses.
    # Hit-parsing honors this as of T39.5 (build_pipeline_from_config threads
    # it into HybridRetrievalPipeline/OpenSearchHTTPBackend), but query-body
    # field projection does not yet (T39.6, pending) -- "article" still fails
    # every live query until T39.6 lands. Default stays "chunk" so behaviour
    # is unchanged for every existing deployment.
    index_grain: str = DEFAULT_INDEX_GRAIN
    reranker_endpoint: str | None = DEFAULT_RERANKER_ENDPOINT
    reranker_model: str = DEFAULT_RERANKER_MODEL
    reranker_style: str = DEFAULT_RERANKER_STYLE
    reranker_timeout_s: float = DEFAULT_RERANKER_TIMEOUT_S
    # Planner output budget is independent of the India router (2,048) and
    # final synthesis (16,384) budget.
    planner_max_tokens: int = DEFAULT_PLANNER_MAX_TOKENS
    query_resolver_max_tokens: int = DEFAULT_QUERY_RESOLVER_MAX_TOKENS
    # Final-synthesis output budget; separate from planner tokens.
    reasoning_max_tokens: int = DEFAULT_REASONING_MAX_TOKENS
    # Bounded parallel analytical assistance before synthesis. It is explicitly
    # untrusted and cannot create citations; one final synthesis call follows.
    specialist_reasoning: bool = True
    specialist_workers: int = 4
    specialist_max_tokens: int = DEFAULT_SPECIALIST_MAX_TOKENS
    specialist_packet_max_chunks: int = DEFAULT_PACKET_MAX_CHUNKS
    specialist_packet_max_chars: int = DEFAULT_PACKET_MAX_CHARS
    adaptive_specialists_enabled: bool = True
    structured_claims_enabled: bool = True
    # T56: structured paragraph doc_ids are opt-in until the deterministic
    # citation rollout is explicitly enabled. The legacy marker parser stays
    # independently available for rollback and offline compatibility.
    structured_doc_id_citations_enabled: bool = False
    legacy_marker_parser_enabled: bool = True
    # RetrievalConfig knobs
    bm25_k: int = 30
    vector_k: int = 30
    rerank_pool_k: int = 20
    per_subquery_k: int = 5
    max_articles: int = 20
    max_per_domain: int = 3
    adjacent_radius: int = 1
    vector_dimension: int = 1024
    # Native k-NN is optional because a large OpenSearch graph can exceed the
    # node's cache. Defaults to the historical behavior; deployments can turn
    # it off while retaining BM25 and metadata-filtered retrieval.
    vector_search_enabled: bool = True
    # Concurrent per-subquery reranker calls (1..8; default 4). Part of the
    # immutable cache key so a changed value evicts the cached pipeline.
    reranker_workers: int = DEFAULT_RERANKER_WORKERS
    # Temporary production-only native k-NN cache maintenance. Immutable so it
    # participates in Streamlit's cached pipeline key.
    auto_clear_knn_cache: bool = True
    # EvidenceRenderConfig knobs
    max_evidence_chunks: int = 60
    max_evidence_chars: int = 120_000
    max_chars_per_chunk: int = 5000
    # T51: deterministic evidence passage extraction -- how many passages per
    # hit survive into the synthesis payload. Extends the existing
    # max_chars_per_chunk/max_evidence_chars budget: evidence_extractor.py
    # fits each candidate passage against the FULL max_chars_per_chunk
    # budget (not a per-passage share of it) and enforces max_chars_per_chunk
    # only as an aggregate, separator-aware cap on the joined selection --
    # sum(len(passage.text) for passage in selection) plus the "\n\n" join
    # overhead between passages must stay within max_chars_per_chunk; no new
    # character budget.
    max_passages_per_chunk: int = 3
    # Review #052 finding 1: independently revertible -- False restores the
    # exact pre-T51 legacy whole-chunk_text rendering with no code change.
    # Default True is the current staged behavior (extraction active).
    evidence_extraction_enabled: bool = True
    # T14: trusted article BM25 search knobs
    trusted_bm25_index: str | None = "scraped_articles_trusted"
    trusted_enabled: bool = True
    trusted_max_hits: int = 15
    trusted_timeout_s: float = 10.0
    trusted_fail_open: bool = True
    # T5: metadata prefilter knobs
    prefilter_enabled: bool = True
    prefilter_max_article_ids: int = 20000
    # T68: opt-in publication-time retrieval policy; all defaults preserve
    # existing ranking and query behavior until publication backfill readiness.
    recency_policy_enabled: bool = False
    recency_default_days: int = 90
    recency_weight: float = 0.05
    recency_min_relevance_ratio: float = 0.85
    # T35: reranker input cap, chars (separate knob from max_chars_per_chunk,
    # which caps rendered evidence text for LLM synthesis -- a different call
    # path with different length tolerances).
    # [CORRECTED, Claude, 2026-08-06: live-verified against the real reranker
    # endpoint -- it enforces its own 512-token context length, not BGE-M3's
    # 8192-token embedding window T35 originally assumed. 4000 chars 400s on
    # every real article-length candidate. See retrieval.py's
    # RetrievalConfig.rerank_max_chars for the full bisection.]
    rerank_max_chars: int = 1800
    # T50: coverage-aware global evidence selection utility weights. Internal
    # deterministic defaults only (T50 review #048 finding 4) -- no env
    # wiring, per plan.md's own record. See RetrievalConfig's own comment
    # (retrieval.py) for why a freshness weight was removed rather than kept
    # as a silently-ignored setting.
    selection_trusted_weight: float = 0.15
    selection_coverage_weight: float = 0.2
    selection_corroboration_weight: float = 0.1
    selection_duplication_penalty: float = 0.5
    # tracing / transport
    trace: bool = False
    trace_endpoint: str | None = None
    verify_tls: bool = True
    # T44 (code half): persist RetrievalMetrics into news_turn_outcomes after
    # every turn. Defaults to False because the live migration adding
    # news_turn_outcomes.stage_metrics has NOT been applied -- flipping this
    # on before that migration lands raises loudly at first use (see
    # news_backend.services.stage_metrics.PostgresStageMetricsSink), not a
    # silent no-op. Deliberately separate from `trace`: this persists a
    # database row, tracing emits an OTel span.
    persist_stage_metrics: bool = False
    # T45: memory-selector capsule embedding (memory_selector.py's
    # _embed_batch, one BGE-M3 batch call per turn with prior session
    # history) is a different code path from retrieval's own
    # vector_search_enabled -- retrieval.py's _embed_subqueries already
    # short-circuits to zero embedding requests when vector_search_enabled is
    # False, but build_pipeline_from_config previously always wired the same
    # live embedder into memory_embedder regardless. Defaults True so
    # behavior is unchanged for every existing deployment; only
    # RAG_VECTOR_SEARCH_ENABLED=false alone does NOT stop memory-selector
    # embedding calls -- this is the independent knob for that.
    memory_selector_embedding_enabled: bool = True
    # T47: master gate for the new planner-v3 profile/skeleton path
    # (rag_pipeline_updated/planner_profile.py: determine_plan_profile,
    # determine_india_coverage, BRANCH_TEMPLATES, build_plan_skeleton).
    # Defaults False because nothing consumes this flag yet -- T47 only lands
    # the profile/skeleton scaffolding as unit-tested, unwired functions; the
    # legacy planner.py/prompts/query_planner_v2.md path stays live and
    # unaffected regardless of this flag's value. Correction (architect
    # ruling, T48 design phase): T48 (rag_pipeline_updated/planner_v3.py) adds
    # the compact schema and the pure field-binder, but does NOT switch the
    # live QueryPlanner.plan() path -- that switch, plus deterministic
    # missing-slot backfill, is T49's job. This flag stays a no-op through
    # both T47 and T48.
    planner_v3_enabled: bool = False
    # T48: use SGLang JSON-schema constrained decoding for the v3 planner's
    # own LLM call (rag_pipeline_updated.planner_v3.compact_query_plan_
    # response_format) instead of the {"type": "json_object"} shape all 5
    # existing agent factories use today. Scoped to the v3 planner call site
    # ONLY -- india_router.py, query_resolver.py, specialist_reasoning.py,
    # reasoning.py, and the legacy v2 planner factory are untouched and keep
    # json_object regardless of this flag (architect ruling: a blanket
    # SGLang-wide switch is a live behavior change at 5 call sites, none of
    # which have been validated against the deployed SGLang build's
    # constrained-decoding support). Defaults False; returned content is
    # validated with Pydantic in either mode either way. Actually exercising
    # json_schema mode against the real endpoint is a live SGLang action and
    # needs Keshav's separate go-ahead, same class as the deploy gates.
    sglang_json_schema_enabled: bool = False
    # T57: session-evidence reuse (source doc §14.1-14.3). Defaults False --
    # the news_session_evidence Postgres schema this mirrors is a separate,
    # unapplied migration (news_backend/migrations/news_session_evidence.sql),
    # and T51.5 (published_at backfill) is deferred, so freshness-aware reuse
    # ships without real freshness data (session_evidence.py never treats
    # ingested_at/scraped_at as publication freshness; it only bypasses reuse
    # for freshness-sensitive queries). Independent of persist_stage_metrics.
    session_evidence_reuse_enabled: bool = False
    session_evidence_ttl_seconds: float = 1800.0

    def retrieval_config(self) -> RetrievalConfig:
        return RetrievalConfig(
            bm25_k=self.bm25_k,
            vector_k=self.vector_k,
            rerank_pool_k=self.rerank_pool_k,
            per_subquery_k=self.per_subquery_k,
            max_articles_total=self.max_articles,
            max_per_source_domain=self.max_per_domain,
            adjacent_radius=self.adjacent_radius,
            vector_dimension=self.vector_dimension,
            vector_search_enabled=self.vector_search_enabled,
            reranker_workers=self.reranker_workers,
            auto_clear_knn_cache=self.auto_clear_knn_cache,
            # T14
            trusted_bm25_index=self.trusted_bm25_index,
            trusted_enabled=self.trusted_enabled,
            trusted_max_hits=self.trusted_max_hits,
            trusted_timeout_s=self.trusted_timeout_s,
            trusted_fail_open=self.trusted_fail_open,
            # T5
            prefilter_enabled=self.prefilter_enabled,
            prefilter_max_article_ids=self.prefilter_max_article_ids,
            recency_policy_enabled=self.recency_policy_enabled,
            recency_default_days=self.recency_default_days,
            recency_weight=self.recency_weight,
            recency_min_relevance_ratio=self.recency_min_relevance_ratio,
            # T35
            rerank_max_chars=self.rerank_max_chars,
            # T50
            selection_trusted_weight=self.selection_trusted_weight,
            selection_coverage_weight=self.selection_coverage_weight,
            selection_corroboration_weight=self.selection_corroboration_weight,
            selection_duplication_penalty=self.selection_duplication_penalty,
        )

    def evidence_render_config(self) -> EvidenceRenderConfig:
        return EvidenceRenderConfig(
            max_chunks=self.max_evidence_chunks,
            max_chars_per_chunk=self.max_chars_per_chunk,
            max_total_chars=self.max_evidence_chars,
            max_passages_per_chunk=self.max_passages_per_chunk,
            extraction_enabled=self.evidence_extraction_enabled,
        )

    def index_profile(self) -> IndexGrainProfile:
        """Resolve ``index_grain`` to its :class:`IndexGrainProfile` (T31 seam).

        Called by ``build_pipeline_from_config`` since T39.5, which threads
        the result into hit-parsing (``HybridRetrievalPipeline``,
        ``OpenSearchHTTPBackend``). Query-body field projection does not yet
        consume this (T39.6, pending).
        """
        return get_index_grain_profile(self.index_grain)

    def validate(self) -> None:
        """Fail fast on invalid combinations (delegates to the domain configs)."""
        self.retrieval_config()
        self.evidence_render_config()
        if not self.llm_endpoint.strip() or not self.llm_model.strip():
            raise ValueError("llm_endpoint and llm_model must not be blank")
        if self.index_grain not in VALID_INDEX_GRAINS:
            raise ValueError(
                f"index_grain must be one of {sorted(VALID_INDEX_GRAINS)}, got {self.index_grain!r}"
            )
        if isinstance(self.opensearch_timeout_s, bool) or not isinstance(
            self.opensearch_timeout_s, (int, float)
        ):
            raise ValueError("opensearch_timeout_s must be a number")
        if not 0 < self.opensearch_timeout_s <= MAX_OPENSEARCH_TIMEOUT_S:
            raise ValueError(
                "opensearch_timeout_s must be > 0 and <= "
                f"{MAX_OPENSEARCH_TIMEOUT_S}"
            )
        OpenSearchRetrievalConfig(
            url=self.opensearch_url,
            index=self.opensearch_index,
            timeout_s=self.opensearch_timeout_s,
            trusted_bm25_index=self.trusted_bm25_index,
        )
        if self.reranker_style not in {"jina", "tei"}:
            raise ValueError("reranker_style must be 'jina' or 'tei'")
        if isinstance(self.reranker_timeout_s, bool) or not isinstance(
            self.reranker_timeout_s, (int, float)
        ):
            raise ValueError("reranker_timeout_s must be a number")
        if not 0 < self.reranker_timeout_s <= MAX_RERANKER_TIMEOUT_S:
            raise ValueError(
                f"reranker_timeout_s must be > 0 and <= {MAX_RERANKER_TIMEOUT_S}"
            )
        if isinstance(self.planner_max_tokens, bool) or not isinstance(
            self.planner_max_tokens, int
        ):
            raise ValueError("planner_max_tokens must be an integer")
        if not 0 < self.planner_max_tokens <= MAX_PLANNER_MAX_TOKENS:
            raise ValueError(
                "planner_max_tokens must be between 1 and "
                f"{MAX_PLANNER_MAX_TOKENS}"
            )
        QueryResolverConfig(
            endpoint=self.llm_endpoint,
            model=self.query_resolver_model or self.llm_model,
            max_tokens=self.query_resolver_max_tokens,
        )
        if isinstance(self.reasoning_max_tokens, bool) or not isinstance(
            self.reasoning_max_tokens, int
        ):
            raise ValueError("reasoning_max_tokens must be an integer")
        if not 0 < self.reasoning_max_tokens <= MAX_REASONING_MAX_TOKENS:
            raise ValueError(
                "reasoning_max_tokens must be between 1 and "
                f"{MAX_REASONING_MAX_TOKENS}"
            )
        SpecialistReasoningConfig(
            endpoint=self.llm_endpoint,
            model=self.llm_model,
            enabled=self.specialist_reasoning,
            workers=self.specialist_workers,
            max_tokens=self.specialist_max_tokens,
            packet_max_chunks=self.specialist_packet_max_chunks,
            packet_max_chars=self.specialist_packet_max_chars,
            structured_claims_enabled=self.structured_claims_enabled,
        )
        if isinstance(self.session_evidence_ttl_seconds, bool) or not isinstance(
            self.session_evidence_ttl_seconds, (int, float)
        ):
            raise ValueError("session_evidence_ttl_seconds must be a number")
        if self.session_evidence_ttl_seconds <= 0:
            raise ValueError("session_evidence_ttl_seconds must be positive")


def _build_session_evidence_store(
    config: AppConfig,
    backend: SearchBackend,
    *,
    pool_factory: "Callable[[], Any] | None",
) -> SessionEvidenceStore:
    """Review 081 finding 1: the enabled reuse path must select a durable
    store (or a clearly injectable durable-store factory), not permanently
    an in-memory one. Cheap either way -- ``InMemorySessionEvidenceStore()``
    does no I/O, and this only attempts a Postgres connection when the flag
    is actually on AND a pool factory was actually injected. Construction
    failure (migration not applied yet, bad connection) is caught and logged
    once here, exactly mirroring ``SessionStore._get_stage_metrics_sink``'s
    own fail-open pattern for ``PostgresStageMetricsSink`` -- a missing
    durable table must fall back to normal full retrieval, never break a
    turn or retry-storm on every request.

    Review 082: falling back to ``InMemorySessionEvidenceStore`` here was
    wrong -- it still permits (weaker, process-local) reuse when the operator
    explicitly asked for durable reuse and it isn't available yet. A missing
    table must fail open to *no* reuse at all, so this returns
    ``NullSessionEvidenceStore`` instead: ``get``/``get_chunks`` always miss
    (forcing full retrieval every turn) while ``put`` is a no-op, and the
    coordinator stays attached (so reuse-attempt/miss metrics keep flowing)
    without ever actually reusing anything. The no-pool-factory-injected
    (flag off, or CLI/offline caller) path is unchanged.
    """
    if not config.session_evidence_reuse_enabled or pool_factory is None:
        return InMemorySessionEvidenceStore()
    try:
        chunk_loader = build_doc_id_chunk_loader(backend)
        return PostgresSessionEvidenceStore(pool_factory, chunk_loader=chunk_loader)
    except Exception:
        logger.exception(
            "RAG_SESSION_EVIDENCE_REUSE_ENABLED=true but the durable "
            "session-evidence store failed to initialize (likely: the T57 "
            "migration news_session_evidence.sql has not been applied yet) "
            "-- disabling session-evidence reuse for this process (falling "
            "open to full retrieval every turn); this will not retry"
        )
        return NullSessionEvidenceStore()


def build_pipeline_from_config(
    config: AppConfig,
    *,
    session_evidence_pool_factory: "Callable[[], Any] | None" = None,
) -> AgenticRAGPipeline:
    """Wire live adapters from an :class:`AppConfig`.

    Secrets come only from the environment. This is the single wiring path used
    by both the CLI and the Streamlit app.

    ``session_evidence_pool_factory`` (Review 081 finding 1): an optional
    zero-arg factory returning a psycopg2 connection pool for T57's durable
    session-evidence store, same shape as
    ``news_backend.services.stage_metrics.PostgresStageMetricsSink``'s own
    ``pool_factory`` (e.g. ``news_backend.services.session_store._get_pool``,
    the shared ``shaktidb_news`` pool the unapplied
    ``news_session_evidence.sql`` migration targets). ``rag_pipeline_updated``
    stays import-independent of ``news_backend`` -- production wiring
    (``news_backend.services.pipeline_service.PipelineHolder``) injects this;
    the CLI/Streamlit/offline callers that omit it, or any deployment where
    ``config.session_evidence_reuse_enabled`` is False, get exactly the
    process-local ``InMemorySessionEvidenceStore`` as before. Passing a
    factory does not apply the migration or open a connection unless reuse is
    actually enabled, and any construction failure (missing table, bad
    connection) falls open to ``NullSessionEvidenceStore`` (Review 082: no
    reuse at all, not the weaker in-memory reuse path) -- a genuine flag-off
    rollback and a missing durable table never break a turn.
    """
    config.validate()
    verify_tls = config.verify_tls
    # T39.5: resolve the index-grain profile once and thread it into both
    # the retrieval pipeline and the OpenSearch backend's hit-parsing path
    # (T31 built the config seam, T32-T34 built profile-aware consumers, but
    # nothing here resolved/threaded config.index_profile() until now).
    # Hit-parsing only -- query-body field projection still hardcodes the
    # chunk-grain source list (T39.6, pending), so RAG_INDEX_GRAIN=article
    # still fails every query until that lands too.
    profile = config.index_profile()
    llm_key = os.environ.get(ENV_LLM_API_KEY)
    planner_config = QueryPlannerConfig(
        endpoint=config.llm_endpoint,
        model=config.planner_model or config.llm_model,
        api_key=llm_key,
        max_tokens=config.planner_max_tokens,
    )
    # T49: exactly one of QueryPlanner/CompactQueryPlanner is constructed --
    # never both behind a runtime selector (architect ruling). QueryPlanner
    # (planner.py, legacy v2) stays completely untouched either way;
    # CompactQueryPlanner (planner_v3.py) reuses the SAME QueryPlannerConfig
    # (no new env vars) and additionally reads RAG_SGLANG_JSON_SCHEMA_ENABLED.
    if config.planner_v3_enabled:
        planner = CompactQueryPlanner(
            planner_config,
            profile=profile,
            json_schema_enabled=config.sglang_json_schema_enabled,
        )
    else:
        planner = QueryPlanner(planner_config, profile=profile)
    query_resolver = QueryContextResolver(
        QueryResolverConfig(
            endpoint=config.llm_endpoint,
            model=config.query_resolver_model or config.llm_model,
            api_key=llm_key,
            max_tokens=config.query_resolver_max_tokens,
        )
    )
    india_router = IndiaRelevanceRouter(
        IndiaRouterConfig(
            endpoint=config.llm_endpoint,
            model=config.india_router_model or config.llm_model,
            api_key=llm_key,
        )
    )
    backend = OpenSearchHTTPBackend(
        OpenSearchRetrievalConfig(
            url=config.opensearch_url,
            index=config.opensearch_index,
            user=config.opensearch_user or os.environ.get(ENV_OPENSEARCH_USER),
            password=os.environ.get(ENV_OPENSEARCH_PASSWORD),
            timeout_s=config.opensearch_timeout_s,
            verify_tls=verify_tls,
            trusted_bm25_index=config.trusted_bm25_index,
        ),
        profile=profile,
    )
    embedder = OpenAIQueryEmbeddingClient(
        EmbeddingQueryConfig(
            endpoint=config.embedding_endpoint,
            model=config.embedding_model,
            vector_dimension=config.vector_dimension,
            api_key=os.environ.get(ENV_EMBEDDING_API_KEY),
            verify_tls=verify_tls,
        )
    )
    reranker = None
    if config.reranker_endpoint:
        reranker = BGERerankerHTTPClient(
            RerankerConfig(
                endpoint=config.reranker_endpoint,
                model=config.reranker_model,
                request_style=config.reranker_style,
                timeout_s=config.reranker_timeout_s,
                api_key=os.environ.get(ENV_RERANKER_API_KEY),
                verify_tls=verify_tls,
            )
        )
    retrieval = HybridRetrievalPipeline(
        embedder=embedder,
        backend=backend,
        reranker=reranker,
        config=config.retrieval_config(),
        profile=profile,
    )
    reasoner = EvidenceReasoner(
        ReasoningConfig(
            endpoint=config.llm_endpoint,
            model=config.llm_model,
            api_key=llm_key,
            max_tokens=config.reasoning_max_tokens,
            specialist_reasoning=config.specialist_reasoning,
            specialist_workers=config.specialist_workers,
            specialist_max_tokens=config.specialist_max_tokens,
            specialist_packet_max_chunks=config.specialist_packet_max_chunks,
            specialist_packet_max_chars=config.specialist_packet_max_chars,
            adaptive_specialists_enabled=config.adaptive_specialists_enabled,
            structured_claims_enabled=config.structured_claims_enabled,
            structured_doc_id_citations_enabled=config.structured_doc_id_citations_enabled,
            legacy_marker_parser_enabled=config.legacy_marker_parser_enabled,
        ),
        render_config=config.evidence_render_config(),
    )
    session_evidence_store = _build_session_evidence_store(
        config, backend, pool_factory=session_evidence_pool_factory,
    )
    session_evidence_coordinator = SessionEvidenceCoordinator(
        store=session_evidence_store,
        ttl_seconds=config.session_evidence_ttl_seconds,
        enabled=config.session_evidence_reuse_enabled,
        recency_policy_enabled=config.recency_policy_enabled,
    )
    return AgenticRAGPipeline(
        query_resolver=query_resolver, india_router=india_router, planner=planner, retrieval=retrieval, reasoner=reasoner,
        # Reuses the same BGE-M3 client as retrieval; no separate config/secret.
        memory_embedder=embedder,
        # T45: independently disable-able via memory_selector_embedding_enabled
        # -- RAG_VECTOR_SEARCH_ENABLED=false alone does not touch this path.
        # review #033 finding 1: nulling memory_embedder itself doesn't work
        # because run_rag_timed's resolution falls back to retrieval.embedder
        # (the same live client) when memory_embedder is falsy -- this
        # explicit flag is what both call sites actually gate on.
        memory_selector_embedding_enabled=config.memory_selector_embedding_enabled,
        # T49: which planner was just constructed above -- lets run_rag_timed
        # recompute plan_profile (planner_profile.determine_plan_profile,
        # pure/cheap) without importing or isinstance-checking
        # CompactQueryPlanner directly.
        planner_v3_enabled=config.planner_v3_enabled,
        # Review 081 remediation: this was computed above but never actually
        # threaded into the constructed pipeline -- ``AgenticRAGPipeline``
        # defaults ``session_evidence_coordinator`` to ``None``, so every
        # real pipeline built by this function silently took the "no
        # coordinator at all" branch in
        # ``_retrieve_with_session_evidence_reuse`` regardless of
        # ``RAG_SESSION_EVIDENCE_REUSE_ENABLED`` or which store was chosen.
        session_evidence_coordinator=session_evidence_coordinator,
    )


# --------------------------------------------------------------------------- #
# Timed execution
# --------------------------------------------------------------------------- #


class _PipelineLike(Protocol):
    query_resolver: Any
    india_router: Any
    planner: Any
    retrieval: Any
    reasoner: Any
    # T45: both read via getattr(..., default) in _resolve_memory_selector_embedder
    # -- declared here so the protocol matches what run_rag_timed actually touches.
    memory_embedder: Any
    memory_selector_embedding_enabled: bool
    # T49: read via getattr(..., False) directly in run_rag_timed (not a
    # separate helper) -- optional by the same convention, real pipelines
    # always have it (AgenticRAGPipeline.__init__'s own default), test
    # doubles that predate T49 (e.g. test_embedding_skip.py's _FakePipeline)
    # do not and must not need updating.
    planner_v3_enabled: bool


@dataclass(frozen=True)
class StageTimings:
    query_resolution_s: float | None = None
    india_relevance_s: float | None = None
    planner_s: float | None = None
    retrieval_s: float | None = None
    reasoning_s: float | None = None
    total_s: float | None = None


@dataclass(frozen=True)
class TimedRunResult:
    ok: bool
    plan: QueryPlan | None
    evidence: EvidencePack | None
    answer: CitedAnswer | None
    timings: StageTimings
    failed_stage: str | None = None
    error: str | None = None
    submitted_query: str | None = None
    resolved_query: str | None = None
    is_follow_up: bool = False
    referenced_turn_ids: tuple[str, ...] = ()
    # Bounded in-memory capsule selector diagnostics (T30). Never a full
    # stored answer; safe to render as-is.
    memory_selected_turn_ids: tuple[str, ...] = ()
    memory_context_chars: int = 0
    memory_degraded: bool = False
    memory_degradation_reason: str | None = None
    # T49: recomputed via planner_profile.determine_plan_profile(plan.
    # query_type) when the v3 planner path produced ``plan`` -- ``None`` on
    # every v2 turn (query_type's tag vocabulary/precedence isn't v2's own,
    # so recomputing it there would be meaningless) and on any turn that
    # failed before the planner stage. NOT carried on contracts.QueryPlan
    # itself (review #041 finding 2 -- that field is fed verbatim into
    # reasoning.py's synthesis payload, and an internal routing knob has no
    # business there); this is the slot chat.py's _turn_span_attributes
    # reads it from.
    plan_profile: str | None = None
    # T66: the single request-time context this run executed under (the exact
    # object every stage received). Present on success and on every stage
    # failure, since capture happens before the first stage.
    time_context: TimeContext | None = None


def remember_validated_timed_run(
    state: MutableMapping[str, Any],
    *,
    memory: ConversationMemory,
    result: TimedRunResult,
) -> ConversationMemory:
    """Append one session turn only for a fully validated successful result.

    This is an explicit UI/orchestration boundary helper, intentionally outside
    cached pipeline objects. A malformed synthetic success is treated exactly
    like a failure and leaves ``state``/``memory`` unchanged. The stored turn is
    a bounded structured :class:`TurnCapsule`, never the full assistant answer.
    """
    if (
        not result.ok
        or result.answer is None
        or result.evidence is None
        or result.plan is None
        or not isinstance(result.resolved_query, str)
        or not result.resolved_query.strip()
        or not isinstance(result.submitted_query, str)
        or not result.submitted_query.strip()
        or not isinstance(getattr(result.answer, "text", None), str)
        or not result.answer.text.strip()
    ):
        return memory
    from .conversation import remember_capsule
    try:
        capsule = derive_capsule(
            turn_id=f"T{memory.next_turn_number}",
            submitted_query=result.submitted_query,
            resolved_query=result.resolved_query,
            plan=result.plan,
            evidence=result.evidence,
            answer=result.answer,
        )
    except Exception:  # noqa: BLE001 - a malformed derivation must not corrupt memory
        return memory
    return remember_capsule(state, memory=memory, capsule=capsule)


def _safe_error(exc: BaseException) -> str:
    """A message safe to render: type + top-level message only, no chained cause."""
    return f"{type(exc).__name__}: {exc}"


# Ordered pipeline stages emitted to an optional progress callback.
RUN_STAGES: tuple[str, ...] = ("query_resolution", "india_relevance", "planner", "retrieval", "reasoning")


class StageCallback(Protocol):
    """UI-agnostic progress sink: called with (stage, event).

    ``stage`` is one of :data:`RUN_STAGES`; ``event`` is ``"start"``, ``"done"``,
    or ``"error"``. A callback must never raise into the pipeline — exceptions
    from it are swallowed so a UI never breaks a run.
    """

    def __call__(self, stage: str, event: str) -> None: ...


def _emit(on_stage: StageCallback | None, stage: str, event: str) -> None:
    if on_stage is None:
        return
    try:
        on_stage(stage, event)
    except Exception:  # noqa: BLE001 - a progress sink must never break the run
        pass


def _resolve_memory_selector_embedder(pipeline: _PipelineLike) -> object | None:
    """The embedder ``run_rag_timed`` passes to ``select_from_memory`` (T45).

    ``pipeline`` is duck-typed (``_PipelineLike``), not necessarily a real
    ``AgenticRAGPipeline`` -- ``getattr(..., True)`` on the flag preserves
    today's behavior for any caller that doesn't set it explicitly.
    ``memory_selector_embedding_enabled=False`` must return ``None``
    unconditionally: falling through to ``pipeline.retrieval.embedder`` (the
    old behavior, still needed when the flag is True and ``memory_embedder``
    itself happens to be unset) is exactly the bug review #033 found --
    nulling only ``memory_embedder`` doesn't disable memory-selector
    embedding, because that fallback silently reuses the same live client.
    """
    if not getattr(pipeline, "memory_selector_embedding_enabled", True):
        return None
    return getattr(pipeline, "memory_embedder", None) or getattr(
        getattr(pipeline, "retrieval", None), "embedder", None
    )


def _retrieve_with_session_evidence_reuse(
    pipeline: _PipelineLike, plan: QueryPlan, *, query: str, session_id: str | None,
) -> EvidencePack:
    """T57 retrieval-stage entry point, wrapping session-evidence reuse.

    ``pipeline.session_evidence_coordinator`` is duck-typed via ``getattr``,
    same convention as ``_resolve_memory_selector_embedder`` above -- a
    pipeline/fake that predates T57 (no such attribute) gets exactly the
    pre-T57 single ``pipeline.retrieval.retrieve(plan)`` call. Every
    reuse-specific step (``prepare``/``record``) is independently fail-open:
    a coordinator bug never prevents the real retrieval call that stage
    would otherwise make, it only means reuse metrics report the failure and
    normal full retrieval runs. Only ``pipeline.retrieval.retrieve(...)``
    itself is allowed to propagate, exactly as before T57 -- run_rag_timed's
    own try/except still turns that into a normal retrieval-stage failure.
    """
    coordinator = getattr(pipeline, "session_evidence_coordinator", None)
    reuse_attempted = (
        coordinator is not None
        and getattr(coordinator, "enabled", False)
        and session_id is not None
    )
    prep = None
    if reuse_attempted:
        try:
            prep = coordinator.prepare(session_id=session_id, query=query, plan=plan)
        except Exception:
            logger.exception(
                "session evidence reuse prepare() failed; falling back to full retrieval"
            )
            prep = None
    if prep is not None and prep.decision.eligible:
        delta = (
            pipeline.retrieval.retrieve(prep.narrowed_plan)
            if prep.narrowed_plan is not None
            else None
        )
        evidence = coordinator.merge(prep, delta)
    else:
        evidence = pipeline.retrieval.retrieve(plan)
    evidence = _dataclass_replace(
        evidence,
        metrics=_dataclass_replace(
            evidence.metrics,
            **build_reuse_metrics_kwargs(attempted=reuse_attempted, prep=prep),
        ),
    )
    if reuse_attempted:
        try:
            coordinator.record(session_id=session_id, query=query, plan=plan, evidence=evidence)
        except Exception:
            logger.exception("session evidence reuse record() failed (non-fatal)")
    return evidence


def run_rag_timed(
    pipeline: _PipelineLike,
    query: str,
    *,
    as_of: str | None = None,
    memory: ConversationMemory | None = None,
    on_stage: StageCallback | None = None,
    # T57: purely additive -- every existing caller (offline tests, the CLI)
    # omits this and gets exactly the pre-T57 retrieval stage, because
    # ``pipeline.session_evidence_coordinator`` is only ever consulted when
    # BOTH this is set AND the pipeline actually has that attribute (duck
    # typing, same convention as _resolve_memory_selector_embedder above).
    session_id: str | None = None,
    # T66: the authoritative UTC request time. Left ``None`` by every current
    # caller (including news_backend's /api/chat), in which case this function
    # -- the production ingress -- captures it exactly once below. Supplying
    # one (a FrozenClock context in tests, or a caller that already captured
    # at HTTP ingress) suppresses the capture entirely; it is never re-read.
    time_context: TimeContext | None = None,
) -> TimedRunResult:
    """Run India routing -> planner -> retrieval -> reasoning, measuring each stage.

    Never returns an unvalidated partial answer: on any stage failure ``answer``
    stays ``None`` and ``failed_stage``/``error`` describe what happened. The
    timings captured up to the failure point are still returned.

    ``on_stage`` is an optional UI-agnostic progress sink invoked as
    ``on_stage(stage, event)`` with ``event`` in ``{"start", "done", "error"}``
    for each of :data:`RUN_STAGES`; it never affects control flow and any
    exception it raises is ignored.
    """
    started = time.perf_counter()
    # T66: one clock read per request, before any stage runs. Every stage
    # below receives this exact object; none of them derives its own date, so
    # ``plan.as_of``, the India-router prompt's "Current date" and (from T67)
    # the temporal window all describe the same instant even across midnight.
    context = resolve_request_time_context(time_context=time_context, as_of=as_of)
    plan: QueryPlan | None = None
    resolution: QueryResolution | None = None
    assessment: IndiaRelevanceAssessment | None = None
    evidence: EvidencePack | None = None
    query_resolution_s = india_relevance_s = planner_s = retrieval_s = reasoning_s = None
    submitted = query.strip() if isinstance(query, str) else query
    selection: MemorySelection = MemorySelection.empty(submitted if isinstance(submitted, str) else "")
    try:
        _emit(on_stage, "query_resolution", "start")
        t0 = time.perf_counter()
        resolver = getattr(pipeline, "query_resolver", None)
        if memory is not None:
            embedder = _resolve_memory_selector_embedder(pipeline)
            selection = select_from_memory(query, memory, embedder=embedder)
        resolution = (
            call_with_time_context(resolver.resolve, query, time_context=context, capsules=selection.capsules)
            if resolver is not None
            else QueryResolution.passthrough(query, time_context=context)
        )
        query_resolution_s = time.perf_counter() - t0
        _emit(on_stage, "query_resolution", "done")
    except Exception as exc:  # noqa: BLE001 - stage boundary
        _emit(on_stage, "query_resolution", "error")
        return TimedRunResult(ok=False, plan=None, evidence=None, answer=None, timings=StageTimings(total_s=time.perf_counter() - started), failed_stage="query_resolution", error=_safe_error(exc), submitted_query=submitted, time_context=context)
    memory_kwargs = dict(
        memory_selected_turn_ids=selection.selected_turn_ids,
        memory_context_chars=selection.context_chars,
        memory_degraded=selection.degraded,
        memory_degradation_reason=selection.degradation_reason,
    )
    try:
        _emit(on_stage, "india_relevance", "start")
        t0 = time.perf_counter()
        assessment = call_with_time_context(
            pipeline.india_router.assess, resolution.standalone_query,
            time_context=context, as_of=context.as_of,
        )
        india_relevance_s = time.perf_counter() - t0
        _emit(on_stage, "india_relevance", "done")
    except Exception as exc:  # noqa: BLE001 - stage boundary
        _emit(on_stage, "india_relevance", "error")
        return TimedRunResult(
            ok=False, plan=None, evidence=None, answer=None,
            timings=StageTimings(query_resolution_s=query_resolution_s, total_s=time.perf_counter() - started),
            failed_stage="india_relevance", error=_safe_error(exc), submitted_query=submitted, resolved_query=resolution.standalone_query, is_follow_up=resolution.is_follow_up, referenced_turn_ids=resolution.referenced_turn_ids,
            time_context=context,
            **memory_kwargs,
        )
    try:
        _emit(on_stage, "planner", "start")
        t0 = time.perf_counter()
        plan = call_with_time_context(
            pipeline.planner.plan, resolution.standalone_query,
            time_context=context, as_of=context.as_of, india_assessment=assessment,
        )
        planner_s = time.perf_counter() - t0
        _emit(on_stage, "planner", "done")
    except Exception as exc:  # noqa: BLE001 - stage boundary
        _emit(on_stage, "planner", "error")
        return TimedRunResult(
            ok=False, plan=None, evidence=None, answer=None,
            timings=StageTimings(query_resolution_s=query_resolution_s, india_relevance_s=india_relevance_s, total_s=time.perf_counter() - started),
            failed_stage="planner", error=_safe_error(exc), submitted_query=submitted, resolved_query=resolution.standalone_query, is_follow_up=resolution.is_follow_up, referenced_turn_ids=resolution.referenced_turn_ids,
            time_context=context,
            **memory_kwargs,
        )
    # T49: recomputed independently from the bound plan's own query_type,
    # never carried on QueryPlan itself (review #041 finding 2). Only
    # meaningful on the v3 path -- v2's query_type vocabulary/precedence
    # isn't what determine_plan_profile resolves against. Also requires a
    # non-empty query_type (review #042 finding 3): CompactQueryPlanner's
    # own malformed-output fallback (_deterministic_fallback_plan_v3) sets
    # query_type=() because no planner ever ran to choose one --
    # determine_plan_profile(()) falls through to "focused" by design (an
    # unrecognized/absent tag set resolves to the shallowest profile), which
    # would report a profile label on the one turn where no profile was
    # ever actually chosen.
    plan_profile = (
        determine_plan_profile(plan.query_type)
        if getattr(pipeline, "planner_v3_enabled", False) and plan.query_type
        else None
    )
    try:
        _emit(on_stage, "retrieval", "start")
        t0 = time.perf_counter()
        evidence = _retrieve_with_session_evidence_reuse(
            pipeline, plan, query=resolution.standalone_query, session_id=session_id,
        )
        retrieval_s = time.perf_counter() - t0
        _emit(on_stage, "retrieval", "done")
    except Exception as exc:  # noqa: BLE001 - stage boundary
        _emit(on_stage, "retrieval", "error")
        return TimedRunResult(
            ok=False, plan=plan, evidence=None, answer=None,
            timings=StageTimings(query_resolution_s=query_resolution_s, india_relevance_s=india_relevance_s, planner_s=planner_s, total_s=time.perf_counter() - started),
            failed_stage="retrieval", error=_safe_error(exc), submitted_query=submitted, resolved_query=resolution.standalone_query, is_follow_up=resolution.is_follow_up, referenced_turn_ids=resolution.referenced_turn_ids,
            plan_profile=plan_profile, time_context=context,
            **memory_kwargs,
        )
    try:
        _emit(on_stage, "reasoning", "start")
        t0 = time.perf_counter()
        answer = pipeline.reasoner.answer(evidence)
        reasoning_s = time.perf_counter() - t0
        _emit(on_stage, "reasoning", "done")
    except Exception as exc:  # noqa: BLE001 - stage boundary
        _emit(on_stage, "reasoning", "error")
        return TimedRunResult(
            ok=False, plan=plan, evidence=evidence, answer=None,
            timings=StageTimings(
                query_resolution_s=query_resolution_s, india_relevance_s=india_relevance_s, planner_s=planner_s, retrieval_s=retrieval_s,
                total_s=time.perf_counter() - started,
            ),
            failed_stage="reasoning", error=_safe_error(exc), submitted_query=submitted, resolved_query=resolution.standalone_query, is_follow_up=resolution.is_follow_up, referenced_turn_ids=resolution.referenced_turn_ids,
            plan_profile=plan_profile, time_context=context,
            **memory_kwargs,
        )
    return TimedRunResult(
        ok=True, plan=plan, evidence=evidence, answer=answer,
        timings=StageTimings(
            query_resolution_s=query_resolution_s, india_relevance_s=india_relevance_s, planner_s=planner_s, retrieval_s=retrieval_s, reasoning_s=reasoning_s,
            total_s=time.perf_counter() - started,
        ), submitted_query=submitted, resolved_query=resolution.standalone_query, is_follow_up=resolution.is_follow_up, referenced_turn_ids=resolution.referenced_turn_ids,
        plan_profile=plan_profile, time_context=context,
        **memory_kwargs,
    )


# --------------------------------------------------------------------------- #
# Presenters (pure; return plain data for any UI)
# --------------------------------------------------------------------------- #


def preview_text(text: str, limit: int) -> tuple[str, bool]:
    """Return a bounded preview and whether it was truncated."""
    if not isinstance(text, str):
        text = str(text)
    if limit < 1:
        limit = 1
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def planner_overview(plan: QueryPlan) -> dict[str, Any]:
    return {
        "original_query": plan.original_query,
        "normalized_query": plan.normalized_query,
        "as_of": plan.as_of,
        "query_type": list(plan.query_type),
        "principal_actors": list(plan.principal_actors),
        "secondary_actors": list(plan.secondary_actors),
        "india_level": plan.india_relevance.level,
        "india_treatment": plan.india_relevance.treatment,
        "india_reason": plan.india_relevance.reason,
        "india_assessment": plan.india_assessment.to_dict() if plan.india_assessment else None,
        "central_scenario": plan.central_scenario.core_event_or_relationship,
        "lens_allocation": [
            {
                "lens": lens.lens,
                "relevance_level": lens.relevance_level,
                "approximate_weight": lens.approximate_weight,
                "reason": lens.reason,
            }
            for lens in plan.lens_allocation
        ],
        "suggested_retrieval_order": list(plan.suggested_retrieval_order),
        "ambiguities": list(plan.ambiguities),
        # Invocation-owned only: a valid replacement plan may still be below
        # the exhaustive advisory floor after its one bounded correction call.
        "planner_degradations": list(plan.planner_degradations),
    }


def branch_breakdown(plan: QueryPlan) -> list[dict[str, Any]]:
    return [
        {
            "branch": branch.branch,
            "importance": branch.importance,
            "subqueries": [
                {
                    "id": sq.id,
                    "question": sq.question,
                    "priority": sq.priority,
                    "purpose": sq.purpose,
                    "dependencies": list(sq.dependencies),
                    "keyword_query": sq.keyword_query,
                    "semantic_query": sq.semantic_query,
                    "date_range": sq.date_range,
                }
                for sq in branch.subqueries
            ],
        }
        for branch in plan.analysis_branches
    ]


def retrieval_overview(evidence: EvidencePack) -> dict[str, Any]:
    primary = sum(1 for chunk in evidence.chunks if chunk.context_role == "primary")
    adjacent = sum(1 for chunk in evidence.chunks if chunk.context_role == "adjacent")
    return {
        "seed_count": len(evidence.seeds),
        "evidence_chunk_count": len(evidence.chunks),
        "primary_chunks": primary,
        "adjacent_chunks": adjacent,
        "degradations": list(evidence.degradations),
        # Backward-compatible retrieval execution metrics (T25). Secret-free.
        "metrics": evidence.metrics.to_dict(),
        "subquery_counts": [
            {
                "subquery_id": result.subquery_id,
                "bm25": result.bm25_count,
                "vector": result.vector_count,
                "fused": result.fused_count,
                "selected": len(result.candidates),
                "degradations": list(result.degradations),
            }
            for result in evidence.subquery_results
        ],
    }


def seed_rows(evidence: EvidencePack) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for rank, candidate in enumerate(evidence.seeds, start=1):
        hit = candidate.hit
        rows.append(
            {
                "rank": rank,
                "article_id": hit.article_id,
                "source_table": hit.source_table,
                "doc_id": hit.doc_id,
                "heading": hit.heading,
                "source_domain": hit.source_domain,
                "sourceurl": hit.sourceurl,
                "rrf_score": round(candidate.rrf_score, 6),
                "rerank_score": (
                    round(candidate.rerank_score, 6)
                    if candidate.rerank_score is not None
                    else None
                ),
                "bm25_rank": candidate.bm25_rank,
                "vector_rank": candidate.vector_rank,
                "subquery_ids": ", ".join(candidate.subquery_ids),
            }
        )
    return rows


def evidence_rows(evidence: EvidencePack, *, preview_chars: int = 280) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for chunk in evidence.chunks:
        hit = chunk.hit
        preview, truncated = preview_text(hit.chunk_text, preview_chars)
        # T33: doc_id is the grain-agnostic identity; chunk_position is
        # chunk-grain-only debug detail (None fields at article grain, where
        # there is no chunk position to report).
        chunk_position = (
            f"{hit.chunk_number + 1}/{hit.chunk_count}"
            if hit.chunk_number is not None and hit.chunk_count is not None
            else None
        )
        rows.append(
            {
                "doc_id": hit.doc_id,
                "context_role": chunk.context_role,
                "article_id": hit.article_id,
                "source_table": hit.source_table,
                "chunk_position": chunk_position,
                "heading": hit.heading,
                "source_domain": hit.source_domain,
                "sourceurl": hit.sourceurl,
                "seed_chunk_ids": ", ".join(chunk.seed_chunk_ids),
                "subquery_ids": ", ".join(chunk.subquery_ids),
                "seed_rank": chunk.seed_rank,
                "preview": preview,
                "preview_truncated": truncated,
                "text": hit.chunk_text,
            }
        )
    return rows


def citation_rows(answer: CitedAnswer, evidence: EvidencePack) -> list[dict[str, Any]]:
    # T33: doc_id-keyed (chunk-grain value is byte-identical to the pre-T33
    # chunk_id lookup, since doc_id == chunk_id there).
    by_id = {chunk.hit.doc_id: chunk for chunk in evidence.chunks}
    rows: list[dict[str, Any]] = []
    for citation in answer.draft.citations:
        first = by_id.get(citation.doc_ids[0])
        hit = first.hit if first is not None else None
        rows.append(
            {
                "marker": citation.marker,
                "doc_ids": ", ".join(citation.doc_ids),
                "heading": hit.heading if hit is not None else "",
                "source_domain": hit.source_domain if hit is not None else None,
                "sourceurl": hit.sourceurl if hit is not None else "",
            }
        )
    return rows


def answer_view(answer: CitedAnswer) -> dict[str, Any]:
    return {
        "text": answer.text,
        "limitations": list(answer.draft.limitations),
        "covered_subqueries": list(answer.draft.covered_subqueries),
        "unsupported_subqueries": list(answer.draft.unsupported_subqueries),
        "verifier_passes": answer.verifier_passes,
        "evidence_doc_ids": list(answer.evidence_doc_ids),
        "normalization_notes": list(answer.normalization_notes),
        "specialist_memos": [memo.to_dict() for memo in answer.specialist_memos],
        "specialist_degradations": list(answer.specialist_degradations),
        "specialist_routing": dict(answer.specialist_routing),
    }


# --------------------------------------------------------------------------- #
# Endpoint health diagnostics (no secrets in output)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class EndpointHealth:
    name: str
    target: str
    ok: bool
    detail: str
    latency_ms: float | None = None


def _models_probe_url(endpoint: str) -> str:
    base = endpoint.rstrip("/")
    if "/v1/" in base:
        base = base.split("/v1/")[0] + "/v1"
    elif not base.endswith("/v1"):
        base = base + "/v1"
    return base + "/models"


def _http_get(
    session: Any, url: str, *, timeout: float, auth: Any = None, verify: bool = True
) -> tuple[int | None, float, Any, str | None]:
    start = time.perf_counter()
    try:
        response = session.get(url, timeout=timeout, auth=auth, verify=verify)
        latency = (time.perf_counter() - start) * 1000.0
        body: Any = None
        try:
            body = response.json()
        except Exception:  # noqa: BLE001 - body may not be JSON
            body = None
        return response.status_code, latency, body, None
    except Exception as exc:  # noqa: BLE001 - connection/timeout boundary
        latency = (time.perf_counter() - start) * 1000.0
        return None, latency, None, type(exc).__name__


def _probe_openai_models(
    session: Any, name: str, endpoint: str, *, timeout: float, verify: bool
) -> EndpointHealth:
    url = _models_probe_url(endpoint)
    status, latency, _body, err = _http_get(session, url, timeout=timeout, verify=verify)
    if err is not None:
        return EndpointHealth(name, endpoint, False, f"unreachable ({err})", latency)
    if status == 200:
        return EndpointHealth(name, endpoint, True, "reachable (models 200)", latency)
    return EndpointHealth(
        name, endpoint, False,
        f"reachable but /v1/models returned HTTP {status}", latency,
    )


def check_endpoints(config: AppConfig, *, session: Any | None = None, timeout: float = 5.0) -> list[EndpointHealth]:
    """Probe every configured endpoint. Read-only; never sends or logs secrets."""
    config.validate()
    if session is None:
        import requests

        session = requests.Session()
    verify = config.verify_tls
    results: list[EndpointHealth] = []

    # LLM (reasoning + planner)
    results.append(
        _probe_openai_models(session, "LLM", config.llm_endpoint, timeout=timeout, verify=verify)
    )
    # Embedding (BGE-M3)
    results.append(
        _probe_openai_models(
            session, "Embedding (BGE-M3)", config.embedding_endpoint, timeout=timeout, verify=verify
        )
    )
    # Reranker (optional)
    if config.reranker_endpoint:
        results.append(
            _probe_openai_models(
                session, "Reranker (BGE)", config.reranker_endpoint, timeout=timeout, verify=verify
            )
        )
    else:
        results.append(EndpointHealth("Reranker (BGE)", "(disabled)", True, "not configured", None))

    # OpenSearch cluster health + index count
    base = config.opensearch_url.rstrip("/")
    auth = None
    if config.opensearch_user or os.environ.get(ENV_OPENSEARCH_USER):
        user = config.opensearch_user or os.environ.get(ENV_OPENSEARCH_USER)
        auth = (user, os.environ.get(ENV_OPENSEARCH_PASSWORD) or "")
    status, latency, body, err = _http_get(
        session, f"{base}/_cluster/health", timeout=timeout, auth=auth, verify=verify
    )
    if err is not None:
        results.append(EndpointHealth("OpenSearch", config.opensearch_url, False, f"unreachable ({err})", latency))
    elif status != 200:
        results.append(
            EndpointHealth("OpenSearch", config.opensearch_url, False, f"cluster health HTTP {status}", latency)
        )
    else:
        cluster_status = body.get("status") if isinstance(body, Mapping) else None
        c_status, _c_lat, c_body, c_err = _http_get(
            session, f"{base}/{config.opensearch_index}/_count", timeout=timeout, auth=auth, verify=verify
        )
        if c_err is None and c_status == 200 and isinstance(c_body, Mapping):
            count = c_body.get("count")
            results.append(
                EndpointHealth(
                    "OpenSearch", config.opensearch_url, True,
                    f"cluster {cluster_status}; index '{config.opensearch_index}' count {count}", latency,
                )
            )
        elif c_status == 404:
            results.append(
                EndpointHealth(
                    "OpenSearch", config.opensearch_url, False,
                    f"cluster {cluster_status} but index '{config.opensearch_index}' not found (HTTP 404)", latency,
                )
            )
        else:
            results.append(
                EndpointHealth(
                    "OpenSearch", config.opensearch_url, cluster_status in {"green", "yellow"},
                    f"cluster {cluster_status}; index count probe HTTP {c_status}", latency,
                )
            )
    return results


def actionable_hint(health: EndpointHealth) -> str:
    """A short, secret-free remediation hint for a failed probe."""
    if health.ok:
        return ""
    detail = health.detail.lower()
    if "unreachable" in detail:
        return f"Check the {health.name} host/port and that the service is up; no credentials are sent by this probe."
    if "not found" in detail or "404" in detail:
        return "The index is missing — confirm ingestion has created 'gdelt-chunks' or set the correct index."
    if "models returned" in detail or "http" in detail:
        return f"The {health.name} service answered but the OpenAI-compatible /v1/models route did not; verify the base URL and model server."
    return "Verify the endpoint configuration in the sidebar."
