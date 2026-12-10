"""Central configuration for the social-media RAG backend.

All secrets come from environment variables (.env for local dev), never
hardcoded, never logged, never passed as CLI args.

SAFETY: there are deliberately **no defaults for credentials or production
endpoints**. This module previously defaulted PG_HOST/PG_USER/PG_PASSWORD to the
real production database, which meant a missing or unloaded .env silently
connected to prod instead of failing. Now a missing value raises
`ConfigError` at the point of use.

Validation happens in `require_*()` methods called from the connection/request
entry points, **not** at import time - so importing this module (and therefore
the whole app, and the pure-function test suite) never requires a .env.
"""
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


class ConfigError(RuntimeError):
    """Raised when a required configuration value is missing or malformed."""


def _require(value, key: str):
    """Fails loudly rather than falling back to a production default."""
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ConfigError(
            f"{key} is not set. Copy backend/.env.example to backend/.env and fill it in - "
            f"this is intentionally not defaulted, so a missing .env can never silently "
            f"connect to production."
        )
    return value


def _int_env(key: str, default: str) -> int:
    raw = os.environ.get(key, default)
    try:
        return int(raw)
    except (TypeError, ValueError) as e:
        raise ConfigError(f"{key} must be an integer, got {raw!r}") from e


def _float_env(key: str, default: str) -> float:
    raw = os.environ.get(key, default)
    try:
        return float(raw)
    except (TypeError, ValueError) as e:
        raise ConfigError(f"{key} must be a number, got {raw!r}") from e


@dataclass(frozen=True)
class PostgresConfig:
    host: str = os.environ.get("PG_HOST", "")
    port: int = _int_env("PG_PORT", "5432")
    user: str = os.environ.get("PG_USER", "")
    password: str = os.environ.get("PG_PASSWORD", "")
    dbname: str = os.environ.get("PG_DBNAME", "")

    def as_dsn_kwargs(self) -> dict:
        """Validates on the way out - every caller goes through here, so there is
        no path that reaches psycopg2 with a half-populated DSN.

        The keepalive settings matter because this host is not local to the
        container -- PG_HOST is a LAN address reached through the Docker
        bridge network, and connections sit pooled and idle between requests.
        With no keepalives, an idle connection sends no traffic at all, so a
        stateful firewall or NAT between here and PG_HOST can silently evict
        it well within the OS's ~2h default keepalive-idle time, and neither
        end finds out until the connection is next used. These values make
        the OS probe an idle connection after 30s, every 10s, giving up after
        3 misses (~60s to detect a truly dead peer) -- which both keeps
        genuinely-alive connections from being evicted for looking idle, and
        gets a dead one flagged well before it would otherwise sit stale for
        the ~25+ minutes a chat request's pool checkout can go between uses.
        """
        return {
            "host": _require(self.host, "PG_HOST"),
            "port": self.port,
            "user": _require(self.user, "PG_USER"),
            "password": _require(self.password, "PG_PASSWORD"),
            "dbname": _require(self.dbname, "PG_DBNAME"),
            "connect_timeout": 5,
            "keepalives": 1,
            "keepalives_idle": 30,
            "keepalives_interval": 10,
            "keepalives_count": 3,
        }

    def is_configured(self) -> bool:
        return all([self.host, self.user, self.password, self.dbname])


@dataclass(frozen=True)
class NewsPostgresConfig:
    """Connection settings for the separate news conversation database."""

    host: str = os.environ.get("NEWS_PG_HOST", "")
    port: int = _int_env("NEWS_PG_PORT", "5432")
    user: str = os.environ.get("NEWS_PG_USER", "")
    password: str = os.environ.get("NEWS_PG_PASSWORD", "")
    dbname: str = os.environ.get("NEWS_PG_DBNAME", "")

    def as_dsn_kwargs(self) -> dict:
        # See PostgresConfig.as_dsn_kwargs for why these keepalive values are
        # here -- same reasoning, same remote-LAN-host situation, independent
        # pool.
        return {
            "host": _require(self.host, "NEWS_PG_HOST"),
            "port": self.port,
            "user": _require(self.user, "NEWS_PG_USER"),
            "password": _require(self.password, "NEWS_PG_PASSWORD"),
            "dbname": _require(self.dbname, "NEWS_PG_DBNAME"),
            "connect_timeout": 5,
            "keepalives": 1,
            "keepalives_idle": 30,
            "keepalives_interval": 10,
            "keepalives_count": 3,
        }

    def is_configured(self) -> bool:
        return all([self.host, self.user, self.password, self.dbname])


@dataclass(frozen=True)
class AuthConfig:
    """Login/RBAC settings for the app_users table in the news database.

    The accounts themselves live in `shaktidb_news` alongside the news
    conversation history, so there is no separate connection config here -
    `auth.user_store` uses `NEWS_PG` above.
    """

    jwt_secret: str = os.environ.get("AUTH_JWT_SECRET", "")
    # 8h - one working shift. There is no refresh-token flow, so a longer TTL
    # would widen the window in which a stolen token stays usable, and a much
    # shorter one would sign analysts out mid-investigation.
    access_token_ttl_seconds: int = _int_env("AUTH_TOKEN_TTL_SECONDS", "28800")
    bootstrap_admin_username: str = os.environ.get("AUTH_BOOTSTRAP_ADMIN_USERNAME", "")
    bootstrap_admin_password: str = os.environ.get("AUTH_BOOTSTRAP_ADMIN_PASSWORD", "")
    # A session counts as "online right now" if it was last seen within this
    # window. Separate from access_token_ttl_seconds above: a token stays
    # cryptographically valid for up to 8h after a tab is closed, which is
    # useless for "who's live right now" - this is the freshness floor the
    # login-sessions dashboard actually uses for that.
    active_window_seconds: int = _int_env("AUTH_ACTIVE_WINDOW_SECONDS", "120")

    def require_jwt_secret(self) -> str:
        """Validates on the way out, like PostgresConfig.as_dsn_kwargs.

        A weak or placeholder signing key is worse than a missing one - it
        boots successfully and mints forgeable tokens - so both fail here
        rather than defaulting.
        """
        secret = _require(self.jwt_secret, "AUTH_JWT_SECRET")
        if secret.strip().lower() in _PLACEHOLDER_SECRETS:
            raise ConfigError(
                "AUTH_JWT_SECRET is still the template placeholder. Generate one with: "
                'python -c "import secrets; print(secrets.token_urlsafe(48))"'
            )
        if len(secret) < MIN_JWT_SECRET_CHARS:
            raise ConfigError(
                f"AUTH_JWT_SECRET must be at least {MIN_JWT_SECRET_CHARS} characters "
                f"(got {len(secret)}). Generate one with: "
                'python -c "import secrets; print(secrets.token_urlsafe(48))"'
            )
        return secret

    def is_configured(self) -> bool:
        return bool(self.jwt_secret.strip())

    def has_bootstrap_admin(self) -> bool:
        return bool(
            self.bootstrap_admin_username.strip()
            and self.bootstrap_admin_password.strip()
        )


MIN_JWT_SECRET_CHARS = 32

# Rejected verbatim by require_jwt_secret(). The template ships the
# angle-bracket form, and copying it unchanged must fail loudly.
_PLACEHOLDER_SECRETS = frozenset(
    (
        "<auth_jwt_secret>",
        "changeme",
        "change_me",
        "secret",
        "password",
        "your-secret-here",
    )
)


@dataclass(frozen=True)
class EmbeddingConfig:
    """bge-m3 embeddings and the cross-encoder reranker.

    `rerank_model` is SEPARATE from `model` and must be, because the two are
    served by different vLLM instances hosting differently-named models:
    `EMBEDDING_URL` (:11450) serves `bge-m3`, while `RERANK_URL` (:11451) serves
    `bge-reranker` (BAAI/bge-reranker-large). Sending `EMBEDDING_MODEL` to the
    rerank endpoint — which is what `rerank()` used to do — gets
    `404 {"message": "The model 'bge-m3' does not exist."}` on every single call,
    so the reranker never ran and every query silently fell back to RRF ordering
    while paying ~6s of retry backoff for the privilege.

    The default is the real hosted name rather than empty, so the reranker works
    without an `.env` change; override `RERANK_MODEL` if the deployment differs.
    """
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
    """Chat-completion backend for the agent stages.

    `fast_*` targets the Researcher and Planner, which only paraphrase and
    classify (no open-ended generation) and so run well on a smaller/faster
    model. Both fall back to the main model when unset, so the split is opt-in
    and the pipeline works with a single configured endpoint.
    """
    base_url: str = os.environ.get("LLM_BASE_URL", "")
    model: str = os.environ.get("LLM_MODEL", "")
    api_key: str = os.environ.get("LLM_API_KEY", "")
    provider: str = os.environ.get("LLM_PROVIDER", "vllm")  # vllm | openai | anthropic | ollama
    fast_base_url: str = os.environ.get("FAST_LLM_BASE_URL", "")
    fast_model: str = os.environ.get("FAST_LLM_MODEL", "")

    def is_configured(self) -> bool:
        return bool(self.base_url and self.model)

    def require(self) -> tuple[str, str]:
        return _require(self.base_url, "LLM_BASE_URL"), _require(self.model, "LLM_MODEL")

    def require_fast(self) -> tuple[str, str]:
        """Falls back to the main model when FAST_LLM_* is unset."""
        base_url = self.fast_base_url or self.base_url
        model = self.fast_model or self.model
        return _require(base_url, "LLM_BASE_URL"), _require(model, "LLM_MODEL")

    def has_distinct_fast_model(self) -> bool:
        return bool(self.fast_model) and self.fast_model != self.model


@dataclass(frozen=True)
class PhoenixConfig:
    enabled: bool = os.environ.get("PHOENIX_ENABLED", "false").lower() == "true"
    endpoint: str = os.environ.get("PHOENIX_ENDPOINT", "")
    project_name: str = os.environ.get("PHOENIX_PROJECT_NAME", "fortress-media-rag")


@dataclass(frozen=True)
class FaissConfig:
    index_dir: Path = BASE_DIR / "data" / "faiss_index"
    index_path: Path = field(default_factory=lambda: BASE_DIR / "data" / "faiss_index" / "content.index")
    id_map_path: Path = field(default_factory=lambda: BASE_DIR / "data" / "faiss_index" / "id_map.json")
    # Platforms with at most this many vectors get a dedicated sub-index built by
    # reconstructing their rows out of the combined index, instead of being filtered
    # post-hoc out of a global top-k. Without this, snapchat (10 vectors of ~105k) and
    # pinterest (77) essentially never survive a global neighbor search, so their own
    # search tool returns nothing even when relevant content exists.
    partition_max_vectors: int = _int_env("PARTITION_MAX_VECTORS", "5000")


@dataclass(frozen=True)
class RetrievalConfig:
    """Ranking and diversity tunables. Previously module-level magic numbers in
    evidence.py; surfaced here so they can be tuned without a code change.
    """
    # Exponential recency decay half-life. The old hardcoded 10 days is aggressive
    # for an archival corpus - a 60-day-old post lands at ~0.015 - so it is now
    # tunable rather than implicit.
    recency_half_life_days: float = _float_env("RECENCY_HALF_LIFE_DAYS", "10.0")
    recency_weight: float = _float_env("RECENCY_WEIGHT", "0.25")
    # Missing timestamps score neutral, not zero, so a schema gap isn't read as staleness.
    recency_neutral_score: float = _float_env("RECENCY_NEUTRAL_SCORE", "0.5")
    # Candidates that survive diversity capping and go to the reranker. Sized for the
    # 9-way cross-platform fan-out: at 100 the reranker saw only ~11 per platform to pick
    # its quota of 3 from, which is thin. 180 gives ~20 each. Cost is one larger rerank
    # call - measured ~473ms for 100 documents, so roughly +400ms against a ~25s query.
    candidate_pool_size: int = _int_env("CANDIDATE_POOL_SIZE", "180")
    max_per_author: int = _int_env("MAX_PER_AUTHOR", "3")
    # Pool-level cap: bounds any one platform's share of the ~100 candidates that reach
    # the reranker. Distinct from per_platform_quota below, which governs the FINAL cut.
    max_per_platform: int = _int_env("MAX_PER_PLATFORM", "25")
    # Final-selection quota: how many items a single platform may contribute to the
    # evidence actually handed to Synthesis. This is the cap that makes a cross-platform
    # answer cross-platform. It has to be well below max_evidence_per_subquery or one
    # high-volume platform (youtube_comments is ~72% of the corpus) simply wins every
    # slot on relevance mass alone.
    per_platform_quota: int = _int_env("PER_PLATFORM_QUOTA", "3")
    # One cap, applied once, when the evidence pack is rendered. Replaces the old
    # pair of independent caps (400 chars in the tools, 300 in the renderer) that
    # meant the extra 100 chars were fetched and then thrown away.
    evidence_text_cap: int = _int_env("EVIDENCE_TEXT_CAP", "300")
    # Per-document input cap for the RERANK call only (not the display cap above).
    # bge-reranker-large has max_model_len=512 TOKENS, and vLLM rejects the whole
    # batch with a 400 if any single document exceeds it - so one long document
    # silently costs the entire query its reranking.
    #
    # 400 rather than the previous hardcoded 2000, measured against real corpus
    # rows: the worst density observed is 2.58 chars/token (Devanagari in
    # snapchat_posts), where 2000 chars is ~775 tokens. At 2000, 15 of 31 sampled
    # long documents blew the window; 800 cleared that sample but still needed a
    # backoff retry on a real 58-document candidate pool, so the default is one
    # step lower to keep the common case at a single round trip. Latin text runs
    # ~4 chars/token, so this mostly truncates the dense-script tail - and 400
    # chars is ample for judging topical relevance, which is all the reranker does.
    # `evidence._rerank_with_backoff` still covers anything denser.
    rerank_text_cap: int = _int_env("RERANK_TEXT_CAP", "400")
    # ~3 per platform x 9-10 platforms. Raised from 15, which could not represent that
    # platforms at all.
    max_evidence_per_subquery: int = _int_env("MAX_EVIDENCE_PER_SUBQUERY", "27")
    # Raised alongside the above: 27 items at ~500 rendered chars each is ~13.5k per
    # subquery, so a 3-subquery plan reaches ~40k and would have silently truncated at
    # the old 30k. 45k is ~11-12k tokens, which sits comfortably inside the model's
    # 65,536-token context next to the plan JSON, system prompt and draft.
    max_evidence_block_chars: int = _int_env("MAX_EVIDENCE_BLOCK_CHARS", "45000")


@dataclass(frozen=True)
class AgentConfigValues:
    # Workers in the ONE shared executor that runs per-platform search branches
    # (retrieval/pipeline.py). This is a hard ceiling on concurrent database work no
    # matter how many of Scout's own tool calls are in flight, because every fan-out
    # queues in the same executor. It MUST stay below retrieval/db.py's pool maxconn
    # (16): that pool *raises* when exhausted rather than blocking, so an unbounded
    # fan-out across Scout's (capped at 4) concurrent search calls x 10 platforms
    # would fail outright.
    # 10, one per registered platform: at 9 against 10 tables one branch always
    # queued behind the rest, serialising the tail of every cross-platform search.
    # Still well under db.py's maxconn=16, and this ceiling now also bounds
    # `evidence.expand_truncated`, which used to open its own executor beside it.
    retrieval_fanout_workers: int = _int_env("RETRIEVAL_FANOUT_WORKERS", "10")
    # Deterministic scope floor for Scout's search calls: cosine similarity against
    # `resolved_query`. Deliberately low - it exists to catch gross drift, not to
    # force subqueries to paraphrase the main query. Good decomposition (reciprocal
    # "how does B affect A" branches, counter-narrative angles) is *supposed* to sit
    # far from the original in embedding space, so a high floor would suppress
    # exactly the subqueries worth having.
    researcher_scope_min_cosine: float = _float_env("RESEARCHER_SCOPE_MIN_COSINE", "0.30")
    researcher_max_subqueries: int = _int_env("RESEARCHER_MAX_SUBQUERIES", "3")


PG = PostgresConfig()
NEWS_PG = NewsPostgresConfig()
AUTH = AuthConfig()
EMBED = EmbeddingConfig()
LLM = LLMConfig()
PHOENIX = PhoenixConfig()
FAISS = FaissConfig()
RETRIEVAL = RetrievalConfig()
AGENTS = AgentConfigValues()
