"""
setup.py — One-call OpenTelemetry / Phoenix tracer initialization for Yukta.

The framework's spans are created via ``yukta_tracer`` (instrumentation/tracer.py),
which calls ``opentelemetry.trace.get_tracer()``. That returns a no-op tracer unless a
global ``TracerProvider`` has been registered. Previously every user had to call
``phoenix.otel.register(...)`` by hand in their own script; the ``phoenix_endpoint``
value in config/main.yaml was read but never used.

``init_tracing`` closes that gap: it registers a provider (preferring Phoenix's
``phoenix.otel.register``, falling back to a plain OTLP/HTTP exporter) so traces flow to
Phoenix automatically. It is idempotent and will not clobber a provider the host app has
already configured.
"""

from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger("yukta.instrumentation.setup")

# Module-level guard so repeated calls (e.g. once per run_team) are cheap no-ops.
_TRACING_INITIALIZED = False
_TRACING_ENDPOINT: Optional[str] = None


def is_tracing_initialized() -> bool:
    return _TRACING_INITIALIZED


def _has_real_provider() -> bool:
    """True if a non-default (SDK) TracerProvider is already globally registered."""
    try:
        from opentelemetry import trace
        provider = trace.get_tracer_provider()
        # The API ships a ProxyTracerProvider/default until an SDK one is set.
        name = type(provider).__name__
        return name not in ("ProxyTracerProvider", "DefaultTracerProvider", "NoOpTracerProvider")
    except Exception:
        return False


def init_tracing(
    endpoint: Optional[str] = None,
    project_name: str = "yukta",
    enabled: bool = True,
    force: bool = False,
) -> bool:
    """Initialize tracing so Yukta spans are exported to Phoenix.

    Args:
        endpoint:     Phoenix/OTLP traces endpoint (e.g. http://localhost:6007/v1/traces).
                      If None, Phoenix/OTel defaults / env vars are used.
        project_name: Phoenix project name to group traces under.
        enabled:      When False, this is a no-op (returns False) — lets callers gate on
                      a config flag without branching.
        force:        Register even if a provider already exists (default: skip to avoid
                      clobbering a host-app-configured provider).

    Returns:
        True if this call registered a provider, False otherwise (disabled, already set,
        or no exporter library available).
    """
    global _TRACING_INITIALIZED, _TRACING_ENDPOINT

    if not enabled:
        return False
    if _TRACING_INITIALIZED and not force:
        return False
    if _has_real_provider() and not force:
        logger.debug("init_tracing: a TracerProvider is already registered — skipping.")
        _TRACING_INITIALIZED = True
        return False

    # Preferred path: Phoenix's own registration helper (sets global provider + processors).
    try:
        import phoenix.otel as otel  # type: ignore
        kwargs = {"project_name": project_name, "auto_instrument": False}
        if endpoint:
            kwargs["endpoint"] = endpoint
        otel.register(**kwargs)
        _TRACING_INITIALIZED = True
        _TRACING_ENDPOINT = endpoint
        logger.info("init_tracing: Phoenix tracing registered (project=%s, endpoint=%s)",
                    project_name, endpoint or "<default>")
        return True
    except ImportError:
        logger.debug("init_tracing: phoenix.otel unavailable — trying plain OTLP exporter.")
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("init_tracing: phoenix.otel.register failed (%s) — trying OTLP.", exc)

    # Fallback path: build an SDK provider with an OTLP/HTTP exporter manually.
    try:
        from opentelemetry import trace
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider = TracerProvider(resource=Resource.create({"service.name": project_name}))
        exporter = OTLPSpanExporter(endpoint=endpoint) if endpoint else OTLPSpanExporter()
        provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)
        _TRACING_INITIALIZED = True
        _TRACING_ENDPOINT = endpoint
        logger.info("init_tracing: OTLP tracing registered (endpoint=%s)", endpoint or "<default>")
        return True
    except Exception as exc:
        logger.warning("init_tracing: no tracing backend available (%s) — running untraced.", exc)
        return False


def init_tracing_from_config(config) -> bool:
    """Initialize tracing from a SystemConfig-like object.

    Honors ``config.open_telemetry`` (gate) and ``config.phoenix_endpoint``.
    Safe to call repeatedly; returns whatever ``init_tracing`` returns.
    """
    if config is None:
        return False
    enabled = bool(getattr(config, "open_telemetry", False))
    endpoint = getattr(config, "phoenix_endpoint", None)
    project = getattr(config, "system_name", "yukta") or "yukta"
    return init_tracing(endpoint=endpoint, project_name=project, enabled=enabled)


__all__ = ["init_tracing", "init_tracing_from_config", "is_tracing_initialized"]
