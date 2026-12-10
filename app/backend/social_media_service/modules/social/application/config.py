"""Pipeline/retrieval configuration for the Social module.

Carries the same tunables the legacy ``app/config.py`` did (unchanged env var
names, so an existing ``.env`` needs no edits for these) plus the new
``OPENSEARCH`` block that replaces ``FaissConfig``. Nothing here may raise at
import time — validation happens in each dataclass's ``require_*()`` method,
called from the adapter that actually needs the value.
"""
import os
from dataclasses import dataclass, field

from social_media_service.platform.config import ConfigError, _int_env


def _float_env(key: str, default: str) -> float:
    raw = os.environ.get(key, default)
    try:
        return float(raw)
    except (TypeError, ValueError) as e:
        raise ConfigError(f"{key} must be a number, got {raw!r}") from e


def _require(value, key: str):
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ConfigError(f"{key} is not configured for the Social service")
    return value


def _first_env(*keys: str, default: str = "") -> str:
    for key in keys:
        value = os.environ.get(key)
        if value is not None and value.strip():
            return value
    return default


def _optional_env(*keys: str) -> str | None:
    value = _first_env(*keys)
    return value or None


@dataclass(frozen=True)
class EmbeddingConfig:
    base_url: str = os.environ.get("EMBEDDING_URL", "")
    rerank_url: str = os.environ.get("RERANK_URL", "")
    model: str = os.environ.get("EMBEDDING_MODEL", "bge-m3")
    rerank_model: str = os.environ.get("RERANK_MODEL", "bge-reranker")
    dim: int = _int_env("EMBEDDING_DIM", "1024")
    max_context_tokens: int = _int_env("EMBEDDING_MAX_TOKENS", "8192")

    def require_embed_url(self) -> str:
        return _require(self.base_url, "EMBEDDING_URL")

    def require_rerank_url(self) -> str:
        return _require(self.rerank_url, "RERANK_URL")


@dataclass(frozen=True)
class LLMConfig:
    base_url: str = os.environ.get("LLM_BASE_URL", "")
    model: str = os.environ.get("LLM_MODEL", "")
    api_key: str = os.environ.get("LLM_API_KEY", "")
    provider: str = os.environ.get("LLM_PROVIDER", "vllm")
    fast_base_url: str = os.environ.get("FAST_LLM_BASE_URL", "")
    fast_model: str = os.environ.get("FAST_LLM_MODEL", "")

    def is_configured(self) -> bool:
        return bool(self.base_url and self.model)

    def require(self) -> tuple[str, str]:
        return _require(self.base_url, "LLM_BASE_URL"), _require(self.model, "LLM_MODEL")

    def require_fast(self) -> tuple[str, str]:
        base_url = self.fast_base_url or self.base_url
        model = self.fast_model or self.model
        return _require(base_url, "LLM_BASE_URL"), _require(model, "LLM_MODEL")

    def has_distinct_fast_model(self) -> bool:
        return bool(self.fast_model) and self.fast_model != self.model


@dataclass(frozen=True)
class OpenSearchConfig:
    """Social's own index on Destination's existing shared OpenSearch cluster.

    The same cluster already serves News's chat (``RAG_OPENSEARCH_*``, index
    ``full-articles``) and the Summarizer (``SUMMARIZER_OPENSEARCH_*``) — see
    ``env_backend``. Social gets its own index rather than a new cluster;
    ``SOCIAL_OPENSEARCH_*`` is checked first and falls back to the shared
    ``RAG_OPENSEARCH_*`` connection settings so an incomplete ``SOCIAL_*``
    block still degrades to something usable instead of failing closed.
    """

    url: str = field(
        default_factory=lambda: _first_env(
            "SOCIAL_OPENSEARCH_URL", "RAG_OPENSEARCH_URL", "MEDIA_OPENSEARCH_URL"
        )
    )
    index: str = field(
        default_factory=lambda: _first_env("SOCIAL_OPENSEARCH_INDEX", default="social-posts")
    )
    user: str | None = field(
        default_factory=lambda: _optional_env("SOCIAL_OPENSEARCH_USER", "RAG_OPENSEARCH_USER")
    )
    password: str | None = field(
        default_factory=lambda: _optional_env(
            "SOCIAL_OPENSEARCH_PASSWORD", "RAG_OPENSEARCH_PASSWORD"
        )
    )
    timeout_s: float = field(
        default_factory=lambda: _float_env(
            "SOCIAL_OPENSEARCH_TIMEOUT_S", _first_env("RAG_OPENSEARCH_TIMEOUT_S", default="30")
        )
    )
    verify_tls: bool = field(
        default_factory=lambda: _first_env(
            "SOCIAL_OPENSEARCH_VERIFY_TLS", "RAG_OPENSEARCH_VERIFY_TLS", default="true"
        ).casefold()
        not in {"0", "false", "no"}
    )
    # Vector (kNN) search can be disabled independently of keyword search.
    # News runs with RAG_VECTOR_SEARCH_ENABLED=false today because its 5.4M
    # -vector index exceeds native OpenSearch k-NN cache on this cluster;
    # Social's per-platform indices are far smaller, but the switch exists so
    # ops can degrade to keyword-only without a code change if the same
    # capacity issue shows up here.
    vector_search_enabled: bool = field(
        default_factory=lambda: os.environ.get(
            "SOCIAL_OPENSEARCH_VECTOR_SEARCH_ENABLED", "true"
        ).casefold()
        not in {"0", "false", "no"}
    )

    # Put the platform/date filter INSIDE the kNN clause (native filtered kNN) instead of post-filtering an
    # over-fetched top-k. Only valid when the index's vector engine is faiss or lucene (the local app-os
    # `social-posts`); the live cluster's index is nmslib, which refuses filters, so this stays OFF by default.
    # With it on, a small platform returns a full page instead of 0-3 hits (docs/v2/PROPOSAL_social_filtered_knn.md).
    native_knn_filter: bool = field(
        default_factory=lambda: os.environ.get(
            "SOCIAL_OPENSEARCH_NATIVE_KNN_FILTER", "false"
        ).casefold()
        in {"1", "true", "yes"}
    )

    def require_url(self) -> str:
        return _require(self.url, "SOCIAL_OPENSEARCH_URL")

    def is_configured(self) -> bool:
        return bool(self.url)

    def __post_init__(self) -> None:
        if self.index and any(
            char not in "abcdefghijklmnopqrstuvwxyz0123456789._-" for char in self.index
        ):
            raise ConfigError("SOCIAL_OPENSEARCH_INDEX must be a lowercase OpenSearch index name")
        if self.password and not self.user:
            raise ConfigError("SOCIAL_OPENSEARCH_PASSWORD requires SOCIAL_OPENSEARCH_USER")


@dataclass(frozen=True)
class RetrievalConfig:
    recency_half_life_days: float = _float_env("RECENCY_HALF_LIFE_DAYS", "10.0")
    recency_weight: float = _float_env("RECENCY_WEIGHT", "0.25")
    recency_neutral_score: float = _float_env("RECENCY_NEUTRAL_SCORE", "0.5")
    candidate_pool_size: int = _int_env("CANDIDATE_POOL_SIZE", "180")
    max_per_author: int = _int_env("MAX_PER_AUTHOR", "3")
    max_per_platform: int = _int_env("MAX_PER_PLATFORM", "25")
    per_platform_quota: int = _int_env("PER_PLATFORM_QUOTA", "3")
    evidence_text_cap: int = _int_env("EVIDENCE_TEXT_CAP", "300")
    rerank_text_cap: int = _int_env("RERANK_TEXT_CAP", "400")
    max_evidence_per_subquery: int = _int_env("MAX_EVIDENCE_PER_SUBQUERY", "27")
    max_evidence_block_chars: int = _int_env("MAX_EVIDENCE_BLOCK_CHARS", "45000")


@dataclass(frozen=True)
class AgentConfigValues:
    retrieval_fanout_workers: int = _int_env("RETRIEVAL_FANOUT_WORKERS", "10")
    researcher_scope_min_cosine: float = _float_env("RESEARCHER_SCOPE_MIN_COSINE", "0.30")
    researcher_max_subqueries: int = _int_env("RESEARCHER_MAX_SUBQUERIES", "3")


EMBED = EmbeddingConfig()
LLM = LLMConfig()
OPENSEARCH = OpenSearchConfig()
RETRIEVAL = RetrievalConfig()
AGENTS = AgentConfigValues()
