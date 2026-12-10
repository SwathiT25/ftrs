"""Build ``rag_pipeline_updated.app_support.AppConfig`` from environment variables.

Originally the backend used ``AppConfig()`` with no overrides (all
hardcoded live defaults). The ops handoff ``.env`` now supplies a full
non-secret configuration (endpoints, models, token budgets, retrieval
bounds, specialist settings, tracing) alongside the existing secrets, so
this module reads all of it -- anything left unset in the environment falls
back to ``AppConfig``'s own defaults, never to a value invented here.

Every RAG_* variable name below is taken verbatim from the handoff .env; see
``ENV_VAR_MAP`` for the full name -> AppConfig field mapping.
"""

from __future__ import annotations

import os

from rag_pipeline_updated.app_support import AppConfig

_TRUE_VALUES = {"true", "1", "yes", "on"}
_FALSE_VALUES = {"false", "0", "no", "off"}


def _env(name: str) -> str | None:
    """Return a trimmed env var value, or None if unset/blank.

    Blank is treated the same as unset (falls back to the AppConfig
    default) rather than being coerced into an empty string / zero, since a
    blank RAG_LLM_MODEL etc. in a hand-edited .env is far more likely to
    mean "not filled in yet" than "use an empty string".
    """
    value = os.environ.get(name)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _env_str(name: str, default: str) -> str:
    value = _env(name)
    return value if value is not None else default


def _env_optional_str(name: str, default: str | None) -> str | None:
    value = _env(name)
    return value if value is not None else default


def _env_int(name: str, default: int) -> int:
    value = _env(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"environment variable {name}={value!r} must be an integer") from exc


def _env_float(name: str, default: float) -> float:
    value = _env(name)
    if value is None:
        return default
    try:
        return float(value)
    except ValueError as exc:
        raise ValueError(f"environment variable {name}={value!r} must be a number") from exc


def _env_bool(name: str, default: bool) -> bool:
    value = _env(name)
    if value is None:
        return default
    lowered = value.casefold()
    if lowered in _TRUE_VALUES:
        return True
    if lowered in _FALSE_VALUES:
        return False
    raise ValueError(f"environment variable {name}={value!r} must be a boolean (true/false)")


def app_config_from_env() -> AppConfig:
    """Read every non-secret RAG_* env var into an ``AppConfig``.

    Secrets (``RAG_LLM_API_KEY``, ``RAG_EMBEDDING_API_KEY``,
    ``RAG_RERANKER_API_KEY``, ``RAG_OPENSEARCH_USER``,
    ``RAG_OPENSEARCH_PASSWORD``) are deliberately NOT read here --
    ``AppConfig`` never carries secrets (see its own docstring), and
    ``build_pipeline_from_config`` already reads those five directly from
    the environment at pipeline-build time. Duplicating that here would
    just be two places that could disagree.
    """
    defaults = AppConfig()
    return AppConfig(
        # Reasoning / planning / India routing / follow-up resolution.
        llm_endpoint=_env_str("RAG_LLM_ENDPOINT", defaults.llm_endpoint),
        llm_model=_env_str("RAG_LLM_MODEL", defaults.llm_model),
        planner_model=_env_optional_str("RAG_PLANNER_MODEL", defaults.planner_model),
        india_router_model=_env_optional_str("RAG_INDIA_ROUTER_MODEL", defaults.india_router_model),
        query_resolver_model=_env_optional_str("RAG_QUERY_RESOLVER_MODEL", defaults.query_resolver_model),
        planner_max_tokens=_env_int("RAG_PLANNER_MAX_TOKENS", defaults.planner_max_tokens),
        query_resolver_max_tokens=_env_int("RAG_QUERY_RESOLVER_MAX_TOKENS", defaults.query_resolver_max_tokens),
        reasoning_max_tokens=_env_int("RAG_REASONING_MAX_TOKENS", defaults.reasoning_max_tokens),
        # BGE-M3 embeddings.
        embedding_endpoint=_env_str("RAG_EMBEDDING_ENDPOINT", defaults.embedding_endpoint),
        embedding_model=_env_str("RAG_EMBEDDING_MODEL", defaults.embedding_model),
        vector_dimension=_env_int("RAG_EMBEDDING_DIMENSION", defaults.vector_dimension),
        # BGE reranker.
        reranker_endpoint=_env_optional_str("RAG_RERANKER_ENDPOINT", defaults.reranker_endpoint),
        reranker_model=_env_str("RAG_RERANKER_MODEL", defaults.reranker_model),
        reranker_style=_env_str("RAG_RERANKER_STYLE", defaults.reranker_style),
        reranker_timeout_s=_env_float("RAG_RERANKER_TIMEOUT_S", defaults.reranker_timeout_s),
        reranker_workers=_env_int("RAG_RERANKER_WORKERS", defaults.reranker_workers),
        # OpenSearch. opensearch_user/opensearch_timeout_s intentionally NOT
        # read from RAG_OPENSEARCH_USER/PASSWORD here -- those are secrets,
        # handled by rag_pipeline_updated.app_support.build_pipeline_from_config
        # itself, straight from the environment.
        opensearch_url=_env_str("RAG_OPENSEARCH_URL", defaults.opensearch_url),
        opensearch_index=_env_str("RAG_OPENSEARCH_INDEX", defaults.opensearch_index),
        opensearch_timeout_s=_env_float("RAG_OPENSEARCH_TIMEOUT_S", defaults.opensearch_timeout_s),
        # Index grain (T31 seam). Hit-parsing honors this as of T39.5, but
        # query-body field projection does not yet (T39.6, pending) -- do
        # not set "article" before T40's live verification.
        index_grain=_env_str("RAG_INDEX_GRAIN", defaults.index_grain),
        # AppConfig has one shared verify_tls flag (LLM + embedding +
        # reranker + OpenSearch all use it) -- there is no per-service knob
        # to map RAG_OPENSEARCH_VERIFY_TLS onto more precisely.
        verify_tls=_env_bool("RAG_OPENSEARCH_VERIFY_TLS", defaults.verify_tls),
        # Retrieval bounds.
        bm25_k=_env_int("RAG_BM25_K", defaults.bm25_k),
        vector_k=_env_int("RAG_VECTOR_K", defaults.vector_k),
        rerank_pool_k=_env_int("RAG_RERANK_POOL_K", defaults.rerank_pool_k),
        per_subquery_k=_env_int("RAG_PER_SUBQUERY_K", defaults.per_subquery_k),
        max_articles=_env_int("RAG_MAX_ARTICLES", defaults.max_articles),
        max_per_domain=_env_int("RAG_MAX_PER_DOMAIN", defaults.max_per_domain),
        adjacent_radius=_env_int("RAG_ADJACENT_RADIUS", defaults.adjacent_radius),
        vector_search_enabled=_env_bool(
            "RAG_VECTOR_SEARCH_ENABLED", defaults.vector_search_enabled
        ),
        max_evidence_chunks=_env_int("RAG_MAX_EVIDENCE_CHUNKS", defaults.max_evidence_chunks),
        max_evidence_chars=_env_int("RAG_MAX_EVIDENCE_CHARS", defaults.max_evidence_chars),
        max_chars_per_chunk=_env_int("RAG_MAX_CHARS_PER_CHUNK", defaults.max_chars_per_chunk),
        # T51: deterministic evidence passage extraction.
        max_passages_per_chunk=_env_int(
            "RAG_MAX_PASSAGES_PER_CHUNK", defaults.max_passages_per_chunk
        ),
        # T51 review #052 finding 1: independently revertible switch.
        evidence_extraction_enabled=_env_bool(
            "RAG_EVIDENCE_EXTRACTION_ENABLED", defaults.evidence_extraction_enabled
        ),
        # Trusted article BM25 (T14).
        trusted_bm25_index=_env_str("RAG_TRUSTED_INDEX", defaults.trusted_bm25_index),
        trusted_enabled=_env_bool("RAG_TRUSTED_ENABLED", defaults.trusted_enabled),
        trusted_max_hits=_env_int("RAG_TRUSTED_MAX_HITS", defaults.trusted_max_hits),
        trusted_timeout_s=_env_float("RAG_TRUSTED_TIMEOUT_S", defaults.trusted_timeout_s),
        trusted_fail_open=_env_bool("RAG_TRUSTED_FAIL_OPEN", defaults.trusted_fail_open),
        # Metadata prefilter (T5).
        prefilter_enabled=_env_bool("RAG_PREFILTER_ENABLED", defaults.prefilter_enabled),
        prefilter_max_article_ids=_env_int(
            "RAG_PREFILTER_MAX_ARTICLE_IDS", defaults.prefilter_max_article_ids
        ),
        recency_policy_enabled=_env_bool(
            "RAG_RECENCY_POLICY_ENABLED", defaults.recency_policy_enabled
        ),
        recency_default_days=_env_int(
            "RAG_RECENCY_DEFAULT_DAYS", defaults.recency_default_days
        ),
        recency_weight=_env_float("RAG_RECENCY_WEIGHT", defaults.recency_weight),
        recency_min_relevance_ratio=_env_float(
            "RAG_RECENCY_MIN_RELEVANCE_RATIO", defaults.recency_min_relevance_ratio
        ),
        # Coverage-aware global evidence selection (T50): no env wiring for
        # the selection utility weights (T50 review #048 finding 4, per
        # plan.md's own record) -- AppConfig's internal deterministic
        # defaults apply unconditionally.
        # Specialist reasoning.
        specialist_reasoning=_env_bool("RAG_SPECIALIST_REASONING", defaults.specialist_reasoning),
        specialist_workers=_env_int("RAG_SPECIALIST_WORKERS", defaults.specialist_workers),
        specialist_max_tokens=_env_int("RAG_SPECIALIST_MAX_TOKENS", defaults.specialist_max_tokens),
        adaptive_specialists_enabled=_env_bool(
            "RAG_ADAPTIVE_SPECIALISTS_ENABLED", defaults.adaptive_specialists_enabled
        ),
        structured_claims_enabled=_env_bool(
            "RAG_STRUCTURED_CLAIMS_ENABLED", defaults.structured_claims_enabled
        ),
        # T56: deterministic paragraph-doc_id citation rollout is opt-in;
        # legacy marker parsing remains an independent explicit rollback gate.
        structured_doc_id_citations_enabled=_env_bool(
            "RAG_STRUCTURED_DOC_ID_CITATIONS_ENABLED",
            defaults.structured_doc_id_citations_enabled,
        ),
        legacy_marker_parser_enabled=_env_bool(
            "RAG_LEGACY_MARKER_PARSER_ENABLED",
            defaults.legacy_marker_parser_enabled,
        ),
        # Optional tracing.
        trace=_env_bool("RAG_TRACE", defaults.trace),
        trace_endpoint=_env_optional_str("RAG_TRACE_ENDPOINT", defaults.trace_endpoint),
        # T44 (code half): see AppConfig.persist_stage_metrics's own comment
        # for why this defaults to False independent of the live migration.
        persist_stage_metrics=_env_bool(
            "RAG_PERSIST_STAGE_METRICS_ENABLED", defaults.persist_stage_metrics
        ),
        # T45: see AppConfig.memory_selector_embedding_enabled's own comment --
        # independent of RAG_VECTOR_SEARCH_ENABLED, defaults True (unchanged
        # behavior).
        memory_selector_embedding_enabled=_env_bool(
            "RAG_MEMORY_SELECTOR_EMBEDDING_ENABLED", defaults.memory_selector_embedding_enabled
        ),
        # T47: see AppConfig.planner_v3_enabled's own comment -- still
        # unconsumed through T48, default False.
        planner_v3_enabled=_env_bool("RAG_PLANNER_V3_ENABLED", defaults.planner_v3_enabled),
        # T48: see AppConfig.sglang_json_schema_enabled's own comment --
        # scoped to the v3 planner call site only, default False.
        sglang_json_schema_enabled=_env_bool(
            "RAG_SGLANG_JSON_SCHEMA_ENABLED", defaults.sglang_json_schema_enabled
        ),
        # T57: see AppConfig.session_evidence_reuse_enabled's own comment --
        # default False, independent of persist_stage_metrics/T51.5.
        session_evidence_reuse_enabled=_env_bool(
            "RAG_SESSION_EVIDENCE_REUSE_ENABLED", defaults.session_evidence_reuse_enabled
        ),
        session_evidence_ttl_seconds=_env_float(
            "RAG_SESSION_EVIDENCE_TTL_SECONDS", defaults.session_evidence_ttl_seconds
        ),
    )
