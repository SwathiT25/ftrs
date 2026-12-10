"""Lazy, process-wide ``AgenticRAGPipeline`` singleton.

The pipeline wraps several long-lived HTTP clients (OpenSearch, the
embedding endpoint, the reranker) that are safe and desirable to reuse across
requests, plus config validation that should fail fast and loudly rather than
per-request. Configuration comes from the environment (``.env``) via
``env_config.app_config_from_env()`` -- anything unset there falls back to
``AppConfig``'s own hardcoded live defaults, so an incomplete ``.env`` still
produces a working config, never a half-built one.

Construction is deferred to the first ``/api/chat`` call (never at import or
app-startup time) and guarded by a lock so concurrent first requests build the
pipeline exactly once.
"""

from __future__ import annotations

import logging
import threading

from rag_pipeline_updated.app_support import AppConfig, build_pipeline_from_config
from rag_pipeline_updated.pipeline import AgenticRAGPipeline
from rag_pipeline_updated.tracing import (
    DEFAULT_ENDPOINT as DEFAULT_TRACE_ENDPOINT,
    DEFAULT_PROJECT_NAME as DEFAULT_TRACE_PROJECT,
)
from rag_pipeline_updated.tracing import enable_tracing

from .env_config import app_config_from_env

# Review 081 finding 1: T57's durable session-evidence store targets the
# same shaktidb_news database as everything else in this module (news
# history, stage metrics) -- reuse session_store's own lazy, already-pooled
# connection factory instead of standing up a second pool. Importing the
# function reference does not open a connection; _get_pool() itself is only
# ever called by build_pipeline_from_config when
# RAG_SESSION_EVIDENCE_REUSE_ENABLED is actually true.
from .session_store import _get_pool as _session_evidence_pool_factory

logger = logging.getLogger("backend.pipeline")


class PipelineHolder:
    """Double-checked-locking lazy singleton for one ``AgenticRAGPipeline``."""

    def __init__(self, config: AppConfig | None = None) -> None:
        # Deferred: reading env vars at PipelineHolder() construction time
        # (module import time, since pipeline_holder is a module-level
        # singleton below) would run before backend.main's load_dotenv().
        # Resolving it lazily inside get() guarantees .env is already loaded.
        self._config = config
        self._pipeline: AgenticRAGPipeline | None = None
        self._lock = threading.Lock()

    def get(self) -> AgenticRAGPipeline:
        pipeline = self._pipeline
        if pipeline is not None:
            return pipeline
        with self._lock:
            if self._pipeline is None:
                config = self._config or app_config_from_env()
                if config.trace:
                    # Fail-open by design (see tracing.enable_tracing):
                    # tracing must never block a pipeline build.
                    enable_tracing(
                        project_name=DEFAULT_TRACE_PROJECT,
                        endpoint=config.trace_endpoint or DEFAULT_TRACE_ENDPOINT,
                    )
                logger.info(
                    "building AgenticRAGPipeline (first request) llm_endpoint=%s llm_model=%s "
                    "opensearch_url=%s trace=%s",
                    config.llm_endpoint,
                    config.llm_model,
                    config.opensearch_url,
                    config.trace,
                )
                self._pipeline = build_pipeline_from_config(
                    config, session_evidence_pool_factory=_session_evidence_pool_factory,
                )
                logger.info("AgenticRAGPipeline ready")
            return self._pipeline


# One process-wide holder, imported by the chat router. Config is resolved
# from the environment lazily on first use, not at import time -- see the
# comment in __init__.
pipeline_holder = PipelineHolder()
