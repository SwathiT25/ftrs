"""Optional, failure-isolated OpenInference tracing helpers for unified chat.

Since 2026-10-06 (Keshav's decision) spans carry content (prompts, questions,
answers, evidence) and OpenInference span kinds so Phoenix renders them like the
Social pipeline. ``UNIFIED_CHAT_TRACE_CONTENT=false`` restores the earlier
metadata-only behaviour: only allowlisted scalar attributes, no exception text.
Tracing must never fail or change a request: every helper swallows its own errors.
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
import datetime as _dt
import enum
import json
import os
import sys
import time
import traceback
from typing import Any, Iterator

# Metadata-only allowlist (content mode off).
_ALLOWED_ATTRIBUTE_NAMES = frozenset({
    "mode", "status", "source", "branch_count", "evidence_count", "query_count",
    "degradation_code", "retry_count", "token_count", "call_count", "stage",
    "model_attempts", "retrieval_attempts", "queued_wait_ms",
    "citation_markers_known", "citation_markers_unknown", "sentences_total",
    "sentences_with_marker", "grounded_sentence_ratio",
    "openinference.span.kind",
})

SPAN_KINDS = frozenset({"CHAIN", "LLM", "RETRIEVER", "AGENT", "TOOL", "EMBEDDING", "RERANKER"})
_DEFAULT_MAX_CHARS = 32_000
_MAX_DOCUMENTS = 64
_DOCUMENT_TEXT_CHARS = 2_000


_SESSION_ID: ContextVar[str | None] = ContextVar("unified_chat_trace_session", default=None)


def bind_session(session_id: Any) -> None:
    """Remember the unified session id so every later span (any task/thread) carries session.id."""
    try:
        _SESSION_ID.set(str(session_id) if session_id else None)
    except Exception:
        pass


def content_enabled() -> bool:
    """True unless UNIFIED_CHAT_TRACE_CONTENT is explicitly false (read per call)."""
    return os.environ.get("UNIFIED_CHAT_TRACE_CONTENT", "true").strip().lower() not in {
        "0", "false", "no", "off",
    }


def max_chars() -> int:
    try:
        value = int(os.environ.get("UNIFIED_CHAT_TRACE_MAX_CHARS", _DEFAULT_MAX_CHARS))
    except (TypeError, ValueError):
        return _DEFAULT_MAX_CHARS
    return value if value > 0 else _DEFAULT_MAX_CHARS


def _default(obj: Any) -> Any:
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if isinstance(obj, (_dt.datetime, _dt.date)):
        return obj.isoformat()
    if isinstance(obj, enum.Enum):
        return obj.value
    if isinstance(obj, (set, frozenset, tuple)):
        return list(obj)
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        return obj.to_dict()
    return str(obj)


def safe_json_dumps(obj: Any) -> str:
    """JSON-encode anything for a trace attribute (str passes through)."""
    if isinstance(obj, str):
        return obj
    try:
        return json.dumps(obj, default=_default, ensure_ascii=False)
    except Exception:
        return str(obj)


def _truncate(text: str) -> tuple[str, bool]:
    limit = max_chars()
    if len(text) <= limit:
        return text, False
    return f"{text[:limit]}...[truncated {len(text) - limit} chars]", True


def _coerce(value: Any) -> tuple[Any, bool] | None:
    """Return (otel value, was_truncated) or None to skip."""
    if value is None:
        return None
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return value, False
    if isinstance(value, str):
        return _truncate(value)
    if isinstance(value, enum.Enum):
        return _coerce(value.value)
    return _truncate(safe_json_dumps(value))


def _safe_attributes(attributes: dict[str, Any] | None) -> dict[str, Any]:
    safe: dict[str, Any] = {}
    if not attributes:
        return safe
    metadata_only = not content_enabled()
    for key, value in attributes.items():
        if metadata_only and (
            key not in _ALLOWED_ATTRIBUTE_NAMES or isinstance(value, (dict, list, tuple, set))
        ):
            continue
        coerced = _coerce(value)
        if coerced is not None:
            safe[key] = coerced[0]
    return safe


def set_span_attributes(target: Any, attributes: dict[str, Any]) -> None:
    """Set attributes (policy-filtered); telemetry must never break work."""
    if target is None:
        return
    try:
        for key, value in _safe_attributes(attributes).items():
            target.set_attribute(key, value)
    except Exception:
        pass


def set_current_span_attributes(attributes: dict[str, Any]) -> None:
    try:
        from opentelemetry import trace

        set_span_attributes(trace.get_current_span(), attributes)
    except Exception:
        pass


def set_io(target: Any, input: Any = None, output: Any = None) -> None:
    """Set input.value / output.value (+ mime type when the value is JSON). Content only."""
    if target is None or not content_enabled():
        return
    try:
        for prefix, value in (("input", input), ("output", output)):
            if value is None:
                continue
            is_json = not isinstance(value, str)
            coerced = _coerce(value)
            if coerced is None:
                continue
            text, truncated = coerced
            target.set_attribute(f"{prefix}.value", text if isinstance(text, str) else str(text))
            if is_json and not truncated:
                target.set_attribute(f"{prefix}.mime_type", "application/json")
    except Exception:
        pass


def set_session(target: Any, session_id: Any = None, user_id: Any = None) -> None:
    """Phoenix Sessions (session.id) and user.id. Content mode only."""
    if target is None or not content_enabled():
        return
    try:
        if session_id:
            target.set_attribute("session.id", str(session_id))
        if user_id:
            target.set_attribute("user.id", str(user_id))
    except Exception:
        pass


def set_metadata(target: Any, metadata: dict[str, Any]) -> None:
    """OpenInference ``metadata`` attribute (JSON). Content mode only."""
    if target is None or not content_enabled():
        return
    try:
        clean = {k: v for k, v in metadata.items() if v is not None}
        if clean:
            set_span_attributes(target, {"metadata": safe_json_dumps(clean)})
    except Exception:
        pass


def set_documents(target: Any, docs: Any) -> None:
    """OpenInference retrieval.documents.{i}.document.* from dicts with id/content/score/metadata."""
    if target is None:
        return
    try:
        metadata_only = not content_enabled()
        for index, doc in enumerate(list(docs or [])[:_MAX_DOCUMENTS]):
            if not isinstance(doc, dict):
                doc = {"content": str(doc)}
            base = f"retrieval.documents.{index}.document"
            if doc.get("id") is not None:
                target.set_attribute(f"{base}.id", str(doc["id"]))
            if doc.get("score") is not None:
                target.set_attribute(f"{base}.score", float(doc["score"]))
            if metadata_only:
                continue
            if doc.get("content"):
                target.set_attribute(f"{base}.content", _truncate(str(doc["content"]))[0])
            if doc.get("metadata"):
                target.set_attribute(f"{base}.metadata", _truncate(safe_json_dumps(doc["metadata"]))[0])
    except Exception:
        pass


def evidence_documents(items: Any) -> list[dict[str, Any]]:
    """EvidenceItem-like objects -> retrieval documents (text excerpt bounded to 2,000 chars)."""
    docs: list[dict[str, Any]] = []
    try:
        for item in items or ():
            meta = dict(getattr(item, "metadata", None) or {})
            published = getattr(item, "published_at", None)
            title = getattr(item, "title", "") or ""
            text = getattr(item, "text", "") or ""
            content = (f"{title}\n{text}" if title else text)[:_DOCUMENT_TEXT_CHARS]
            precision = getattr(item, "timestamp_precision", None)
            docs.append({
                "id": getattr(item, "id", None),
                "content": content,
                "metadata": {
                    "source": getattr(item, "source", None),
                    "title": title[:500],
                    "url": getattr(item, "url", None),
                    "published_at": published.isoformat() if published else None,
                    "timestamp_precision": getattr(precision, "value", precision),
                    "subquery_id": getattr(item, "subquery_id", None),
                    "native_id": getattr(item, "native_id", None),
                    "platform": meta.get("platform"),
                    "author": meta.get("author") or meta.get("username") or meta.get("account"),
                },
            })
    except Exception:
        pass
    return docs


def _kind_value(kind: Any) -> str:
    value = getattr(kind, "value", kind)
    value = str(value).upper()
    return value if value in SPAN_KINDS else "CHAIN"


def mark_error(target: Any, message: str | None = None) -> None:
    """Flag a span ERROR without raising (e.g. an HTTP error code)."""
    if target is None:
        return
    try:
        from opentelemetry.trace import Status, StatusCode

        detail = message if content_enabled() else None
        target.set_status(Status(StatusCode.ERROR, detail))
    except Exception:
        pass


def _record_exception(target: Any, exc: BaseException) -> None:
    try:
        from opentelemetry.trace import Status, StatusCode

        if not content_enabled():
            target.set_status(Status(StatusCode.ERROR))
            return
        target.record_exception(exc)
        target.set_status(Status(StatusCode.ERROR, str(exc)[:1000]))
        target.set_attribute("exception.type", exc.__class__.__name__)
        target.set_attribute("exception.message", str(exc)[:2000])
        target.set_attribute("exception.stacktrace", _truncate("".join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)))[0])
    except Exception:
        pass


def _mark_ok(target: Any) -> None:
    try:
        from opentelemetry.trace import Status, StatusCode

        current = getattr(target, "status", None)
        code = getattr(current, "status_code", StatusCode.UNSET)
        if code == StatusCode.UNSET:
            target.set_status(Status(StatusCode.OK))
    except Exception:
        pass


@contextmanager
def span(
    name: str, attributes: dict[str, Any] | None = None, *, kind: Any = "CHAIN"
) -> Iterator[Any]:
    """Create an OpenInference span (kind CHAIN by default); tracing can never fail the request.

    Exceptions are recorded with ERROR status like Yukta's tracer and re-raised
    unchanged; success sets OK unless the body already marked the span ERROR.
    """
    try:
        from opentelemetry import trace
        manager = trace.get_tracer("unified-chat").start_as_current_span(
            name,
            record_exception=False,
            set_status_on_exception=False,
        )
    except Exception:
        manager = nullcontext(None)
    try:
        current = manager.__enter__()
    except Exception:
        yield None
        return
    started = time.perf_counter()
    try:
        set_span_attributes(current, {"openinference.span.kind": _kind_value(kind), **(attributes or {})})
        set_session(current, session_id=_SESSION_ID.get())
        yield current
    except BaseException as exc:
        if current is not None:
            _record_exception(current, exc)
        try:
            manager.__exit__(*sys.exc_info())
        except Exception:
            pass
        raise
    else:
        if current is not None:
            _mark_ok(current)
            try:
                current.set_attribute("yukta.latency_ms", (time.perf_counter() - started) * 1000)
            except Exception:
                pass
        try:
            manager.__exit__(None, None, None)
        except Exception:
            pass


# --------------------------------------------------------------------------
# LLM spans (identical shape to Yukta's @trace_yukta on VLLMClient.generate)
# --------------------------------------------------------------------------

def _yukta_extractors():
    try:
        from yukta.instrumentation.extractors import (  # type: ignore
            extract_llm_attributes, extract_llm_input_details,
        )
        return extract_llm_input_details, extract_llm_attributes
    except Exception:
        return None


def _llm_input(target: Any, client: Any, messages: Any, tools: Any, kwargs: dict[str, Any]) -> None:
    try:
        if not content_enabled():
            set_span_attributes(target, {
                "llm.model_name": getattr(client, "model_name", None),
                "yukta.llm.max_tokens": kwargs.get("max_tokens"),
            })
            return
        extractors = _yukta_extractors()
        if extractors is not None:
            extractors[0](target, client, messages, tools, **{
                k: v for k, v in kwargs.items() if k not in ("messages", "tools")})
        else:  # pragma: no cover - Yukta always present in the runtime image
            set_span_attributes(target, {
                "llm.model_name": getattr(client, "model_name", None),
                "llm.input_messages": safe_json_dumps(messages),
                "input.value": safe_json_dumps(messages),
            })
    except Exception:
        pass


def _llm_output(target: Any, client: Any, messages: Any, tools: Any, response: Any) -> None:
    try:
        if not content_enabled():
            usage = getattr(response, "usage", None)
            attrs: dict[str, Any] = {"llm.model_name": getattr(client, "model_name", None)}
            if isinstance(usage, dict):
                attrs["llm.token_count.prompt"] = usage.get("prompt_tokens")
                attrs["llm.token_count.completion"] = usage.get("completion_tokens")
                attrs["llm.token_count.total"] = usage.get("total_tokens")
            for key, value in attrs.items():
                if isinstance(value, (int, float, str)):
                    target.set_attribute(key, value)
            return
        extractors = _yukta_extractors()
        if extractors is not None:
            extractors[1](target, client, messages, response, input_tools=tools)
        else:  # pragma: no cover
            content = getattr(response, "content", None)
            if content:
                target.set_attribute("output.value", content)
    except Exception:
        pass


def traced_llm_generate(client: Any, args: tuple, kwargs: dict[str, Any], call: Any, *, name: str = "VLLMClient.generate") -> Any:
    """Run ``call()`` inside a kind=LLM span populated like Yukta's trace_yukta.

    ``post`` receives the raw response *before* the caller normalises it, so the
    span reports the model's real finish_reason / is_incomplete.
    """
    messages = kwargs.get("messages") or (args[0] if args else [])
    tools = kwargs.get("tools") or (args[1] if len(args) > 1 else None)
    with span(name, kind="LLM") as llm_span:
        _llm_input(llm_span, client, messages, tools, kwargs)
        response = call()
        _llm_output(llm_span, client, messages, tools, response)
        return response


__all__ = [
    "bind_session", "content_enabled", "evidence_documents", "mark_error", "safe_json_dumps",
    "set_current_span_attributes", "set_documents", "set_io", "set_metadata",
    "set_session", "set_span_attributes", "span", "traced_llm_generate",
]
