"""Optional, failure-isolated Phoenix (OpenInference) tracing for the ADS-B Yukta chat.

The chat gets its own TracerProvider and Phoenix project (``ADSB_YUKTA_PHOENIX_PROJECT``,
default ``fortress-adsb-chat``) so its traces do not mix with the social/news project that
owns the process-global provider. One question yields one trace:

    adsb.chat (CHAIN) -> adsb.agent.<role> (AGENT) -> VLLMClient.generate (LLM)
                                                   -> <tool name> (TOOL) -> nested agents

Spans carry content (question, prompts, tool arguments/results, answer) so Phoenix shows
what happened; ``ADSB_YUKTA_TRACE_CONTENT=false`` keeps only role/outcome/latency metadata.
Yukta's own decorators stay bypassed (runtime.py), so nothing is exported twice. Tracing
must never fail or change a request: every helper swallows its own errors.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator

log = logging.getLogger("adsb.chat_harness.agentic.tracing")

_MAX_CHARS = 32_000
_LOCK = threading.Lock()
_TRACER: Any = None
_INITIALIZED = False


def initialize(*, enabled: bool, endpoint: str | None = None, project: str = "fortress-adsb-chat") -> bool:
    """Build this chat's exporter once. Disabled, or no endpoint, means every span is a no-op."""
    global _TRACER, _INITIALIZED
    if not enabled or not endpoint:
        return False
    with _LOCK:
        if _INITIALIZED:
            return _TRACER is not None
        _INITIALIZED = True
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor

            provider = TracerProvider(resource=Resource.create({
                "service.name": "fortress-adsb-chat",
                "openinference.project.name": project,
            }))
            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
            _TRACER = provider.get_tracer("adsb.chat_harness.agentic")
        except Exception as exc:  # tracing must never break answering
            log.info("ADS-B chat tracing unavailable (%s)", type(exc).__name__)
            _TRACER = None
    return _TRACER is not None


def enabled() -> bool:
    return _TRACER is not None


def content_enabled() -> bool:
    return os.getenv("ADSB_YUKTA_TRACE_CONTENT", "true").strip().lower() not in {"0", "false", "no", "off"}


def _text(value: Any) -> str:
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(value)
    return text if len(text) <= _MAX_CHARS else text[:_MAX_CHARS] + "…[truncated]"


def set_attrs(target: Any, attributes: dict[str, Any]) -> None:
    if target is None:
        return
    for key, value in attributes.items():
        if value is None:
            continue
        try:
            if not isinstance(value, (str, bool, int, float)):
                value = _text(value)
            target.set_attribute(key, value)
        except Exception:
            pass


def set_io(target: Any, input: Any = None, output: Any = None) -> None:
    """OpenInference input/output, only in content mode."""
    if target is None or not content_enabled():
        return
    if input is not None:
        set_attrs(target, {"input.value": _text(input), "input.mime_type": "application/json"
                           if not isinstance(input, str) else "text/plain"})
    if output is not None:
        set_attrs(target, {"output.value": _text(output), "output.mime_type": "application/json"
                           if not isinstance(output, str) else "text/plain"})


def mark_error(target: Any, message: str) -> None:
    if target is None:
        return
    try:
        from opentelemetry.trace import Status, StatusCode

        target.set_status(Status(StatusCode.ERROR, message[:500] if content_enabled() else None))
    except Exception:
        pass


@contextmanager
def span(name: str, *, kind: str = "CHAIN", attributes: dict[str, Any] | None = None) -> Iterator[Any]:
    """An OpenInference span; yields None when tracing is off. Exceptions are recorded and re-raised."""
    tracer = _TRACER
    if tracer is None:
        yield None
        return
    try:
        manager = tracer.start_as_current_span(name, record_exception=False, set_status_on_exception=False)
        current = manager.__enter__()
    except Exception:
        yield None
        return
    started = time.perf_counter()
    try:
        set_attrs(current, {"openinference.span.kind": kind, **(attributes or {})})
        yield current
    except BaseException as exc:
        mark_error(current, f"{type(exc).__name__}: {exc}")
        try:
            if content_enabled():
                current.record_exception(exc)
            manager.__exit__(type(exc), exc, exc.__traceback__)
        except Exception:
            pass
        raise
    else:
        try:
            from opentelemetry.trace import Status, StatusCode

            if getattr(getattr(current, "status", None), "status_code", None) != StatusCode.ERROR:
                current.set_status(Status(StatusCode.OK))
            current.set_attribute("adsb.latency_ms", (time.perf_counter() - started) * 1000)
            manager.__exit__(None, None, None)
        except Exception:
            pass


def current_context() -> Any:
    """Capture the active trace context so work on another thread or task can join it."""
    try:
        from opentelemetry import context

        return context.get_current()
    except Exception:
        return None


@contextmanager
def attached(ctx: Any) -> Iterator[None]:
    """Make ``ctx`` (from ``current_context``) the parent of spans opened inside."""
    token = None
    if ctx is not None and _TRACER is not None:
        try:
            from opentelemetry import context

            token = context.attach(ctx)
        except Exception:
            token = None
    try:
        yield
    finally:
        if token is not None:
            try:
                from opentelemetry import context

                context.detach(token)
            except Exception:
                pass


def _get(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def llm_span_attributes(target: Any, *, model: str, messages: Any, tools: Any, response: Any = None) -> None:
    """OpenInference LLM attributes, shaped like Yukta's own trace_yukta spans."""
    if target is None:
        return
    attrs: dict[str, Any] = {"llm.model_name": model, "llm.provider": "vllm",
                             "llm.tool_count": len(tools or ())}
    if content_enabled():
        for i, message in enumerate(messages or ()):
            attrs[f"llm.input_messages.{i}.message.role"] = _get(message, "role")
            content = _get(message, "content")
            if content is not None:
                attrs[f"llm.input_messages.{i}.message.content"] = _text(content)
            for j, call in enumerate(_get(message, "tool_calls") or ()):
                function = _get(call, "function") or {}
                attrs[f"llm.input_messages.{i}.message.tool_calls.{j}.tool_call.function.name"] = _get(function, "name")
        for i, tool in enumerate(tools or ()):
            attrs[f"llm.tools.{i}.tool.json_schema"] = _text(tool)
    if response is not None:
        usage = _get(response, "usage") or {}
        attrs.update({
            "llm.token_count.prompt": _get(usage, "prompt_tokens"),
            "llm.token_count.completion": _get(usage, "completion_tokens"),
            "llm.token_count.total": _get(usage, "total_tokens"),
            "llm.finish_reason": _get(response, "finish_reason"),
        })
        calls = _get(response, "tool_calls") or ()
        attrs["llm.output_messages.0.message.role"] = "assistant"
        if content_enabled():
            content = _get(response, "content")
            if content:
                attrs["llm.output_messages.0.message.content"] = _text(content)
            for j, call in enumerate(calls):
                function = _get(call, "function") or {}
                attrs[f"llm.output_messages.0.message.tool_calls.{j}.tool_call.function.name"] = _get(function, "name")
                attrs[f"llm.output_messages.0.message.tool_calls.{j}.tool_call.function.arguments"] = _get(function, "arguments")
            set_io(target, output=_get(response, "content") or [_get(_get(c, "function") or {}, "name") for c in calls])
    set_attrs(target, attrs)


def set_current_error(exc: BaseException) -> None:
    """Record a handled exception on the active span (the caller turns it into a reply)."""
    if _TRACER is None:
        return
    try:
        from opentelemetry import trace

        current = trace.get_current_span()
        mark_error(current, f"{type(exc).__name__}: {exc}")
        if content_enabled():
            current.record_exception(exc)
    except Exception:
        pass
