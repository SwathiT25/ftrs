"""Arize Phoenix tracing bootstrap for the agent pipeline.

Yukta's agents/LLM clients already emit OpenInference spans via
`@trace_yukta` decorators - they're just no-ops until a TracerProvider is
registered. Calling `init_tracing()` once, early, wires that up. If
PHOENIX_ENABLED is false or the collector is unreachable, this degrades to
a silent no-op (per Yukta's own design) rather than breaking the pipeline.
"""
import logging

from social_media_service.platform.config import PHOENIX

logger = logging.getLogger(__name__)

_initialized = False


def init_tracing() -> bool:
    global _initialized
    if _initialized:
        return True
    if not PHOENIX.enabled:
        logger.debug("Phoenix tracing disabled (PHOENIX_ENABLED=false)")
        return False
    try:
        from yukta.instrumentation.setup import init_tracing as yukta_init_tracing
        ok = yukta_init_tracing(
            endpoint=PHOENIX.endpoint or None,
            project_name=PHOENIX.project_name,
            enabled=True,
        )
        _initialized = ok
        if ok:
            logger.info(
                "Phoenix tracing registered: project=%s endpoint=%s",
                PHOENIX.project_name, PHOENIX.endpoint,
            )
        return ok
    except Exception as e:  # noqa: BLE001 - tracing must never break the pipeline
        logger.warning("Phoenix tracing init failed, continuing untraced: %s", e)
        return False
