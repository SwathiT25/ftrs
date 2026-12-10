"""Compatibility logging setup for the analytics pipeline.

The service uses the normal Gunicorn/application error log. This helper remains
for command-line compatibility, but deliberately does not create an
separate RAG trace file or clear handlers installed by the host process.
"""
from __future__ import annotations

import logging

BUILD_STAMP = "analytics_rag normal-service-logging"
_CONFIGURED = False


def setup_tracing(force: bool = False) -> str:
    """Configure ordinary stderr logging without creating a trace file."""
    global _CONFIGURED
    if _CONFIGURED and not force:
        return "stderr"

    formatter = "%(asctime)s %(levelname)-7s %(name)s:%(funcName)s:%(lineno)d | %(message)s"
    logging.basicConfig(level=logging.WARNING, format=formatter, force=False)
    for noisy in ("yukta", "httpx", "httpx2", "httpcore", "urllib3", "duckdb"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("analytics_rag").debug("Analytics logging ready: normal service log")
    _CONFIGURED = True
    return "stderr"


def init_phoenix_tracing() -> bool:
    """Export Yukta agent/LLM spans to Phoenix when PHOENIX_COLLECTOR_ENDPOINT is set.

    Off (a no-op) unless the endpoint is configured, so a missing collector can
    never affect answers. A failure here is logged and swallowed.
    """
    import os
    endpoint = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "").strip()
    if not endpoint:
        return False
    try:
        from yukta import init_tracing
        started = init_tracing(
            backends=[f"phoenix={endpoint}"],
            project_name=os.getenv("PHOENIX_PROJECT_NAME", "geoint-assistant"),
        )
        if started:
            _only_assistant_spans()
        return started
    except Exception as exc:  # tracing must never break the assistant
        logging.getLogger("analytics_rag").warning("Phoenix tracing disabled: %s", exc)
        return False


def _only_assistant_spans() -> None:
    """Keep Phoenix to the chatbot: spans from anything but the Yukta agents (HTTP requests, health checks,
    database or library instrumentation) are dropped before they are exported."""
    from opentelemetry import trace
    from opentelemetry.sdk.trace import SpanProcessor

    class _OnlyYukta(SpanProcessor):
        def __init__(self, inner):
            self._inner = inner

        def on_start(self, span, parent_context=None):
            scope = getattr(span, "instrumentation_scope", None)
            if getattr(scope, "name", "") == "yukta":
                self._inner.on_start(span, parent_context)

        def on_end(self, span):
            scope = getattr(span, "instrumentation_scope", None)
            if getattr(scope, "name", "") == "yukta":
                self._inner.on_end(span)

        def shutdown(self):
            self._inner.shutdown()

        def force_flush(self, timeout_millis: int = 30000):
            return self._inner.force_flush(timeout_millis)

    try:
        multi = trace.get_tracer_provider()._active_span_processor
        multi._span_processors = tuple(_OnlyYukta(p) for p in multi._span_processors)
    except Exception as exc:  # never let tracing affect answers
        logging.getLogger("analytics_rag").warning("Could not restrict traces to the chatbot: %s", exc)


def traced_run(pipeline, query: str, **kwargs):
    """Run one chatbot question as a single trace: it starts when the question arrives and holds every step under it (the router, the
    agents, each model call and tool call), with the question as input and the answer as output. Tracing off, or failing, runs it plainly."""
    try:
        from yukta.instrumentation import semconv
        from yukta.instrumentation.tracer import yukta_tracer
    except Exception:
        return pipeline.run(query, **kwargs)
    try:
        from geoint.sdk import scope as _scope
        actor = _scope.current_actor()
    except Exception:
        actor = None
    meta = {"mode": kwargs.get("mode"), "history_turns": len(kwargs.get("history") or []), "user": str(actor) if actor else None}
    with yukta_tracer.start_span("chatbot", "chain", tags=["chatbot"], metadata={k: v for k, v in meta.items() if v is not None}) as span:
        try:
            semconv.set_io(span, input_value=query)
        except Exception:
            pass
        try:
            result = pipeline.run(query, **kwargs)
        except Exception as exc:
            yukta_tracer.record_exception(span, exc)
            raise
        try:
            semconv.set_io(span, output_value=result.get("answer") or "")
            semconv.set_metadata(span, {"flow": result.get("flow"), "intent": result.get("intent")})
        except Exception:
            pass
        return result


def traced_tool(name: str, handler):
    """Wrap one assistant tool (SQL, live change detection, dates, place lookup) so each call is a step of the chatbot trace,
    with its arguments in and its result out. Anything wrong with tracing runs the tool plainly."""
    try:
        from yukta.instrumentation import semconv
        from yukta.instrumentation.tracer import yukta_tracer
    except Exception:
        return handler

    def run(args, state, snap, progress):
        with yukta_tracer.start_span(f"tool:{name}", "tool") as span:
            try:
                semconv.set_io(span, input_value=args)
            except Exception:
                pass
            try:
                out = handler(args, state, snap, progress)
            except Exception as exc:
                yukta_tracer.record_exception(span, exc)
                raise
            try:
                semconv.set_io(span, output_value=out)
            except Exception:
                pass
            return out

    return run
