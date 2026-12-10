"""Phoenix-compatible tracing bootstrap for the news RAG pipeline.

The shared Yukta OpenTelemetry bootstrap exports news spans to the in-network
Phoenix collector. Social and news run in one ASGI process, so they share one
provider/project; their existing stable span names identify the pipeline.
Missing tracing dependencies and collector failures are fail-open so they never
block a RAG run.
"""

from __future__ import annotations

import logging


logger = logging.getLogger("rag_pipeline.tracing")
DEFAULT_PROJECT_NAME = "fortress-media-rag"
DEFAULT_ENDPOINT = "http://phoenix:6006/v1/traces"
_REGISTERED = False


def enable_tracing(
    project_name: str = DEFAULT_PROJECT_NAME,
    endpoint: str = DEFAULT_ENDPOINT,
    *,
    batch: bool = True,
) -> bool:
    """Register Yukta/Phoenix tracing idempotently, or return False."""
    del batch  # Yukta's bootstrap owns exporter batching policy.
    global _REGISTERED
    if _REGISTERED:
        return True
    try:
        from yukta.instrumentation.setup import init_tracing as yukta_init

        ok = yukta_init(
            endpoint=endpoint or None,
            project_name=project_name,
            enabled=True,
        )
        _REGISTERED = bool(ok)
        if ok:
            logger.info(
                "Phoenix tracing registered: project=%s endpoint=%s",
                project_name,
                endpoint,
            )
        return bool(ok)
    except Exception as exc:  # noqa: BLE001 - tracing must be fail-open
        logger.warning("tracing unavailable (%s); continuing untraced", exc)
        return False
