"""Native Yukta execution with bounded request and model concurrency."""
from __future__ import annotations

import asyncio
import contextvars
from concurrent.futures import TimeoutError as FutureTimeoutError
import json
import logging
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import MethodType
from typing import Any, Mapping, Sequence

from .config import AgenticConfig
from .contracts import ToolSpec, normalize_tool_spec
from . import progress, tracing

log = logging.getLogger("adsb.chat_harness.agentic.runtime")
_GATE_LOCK = threading.Lock()
_MODEL_GATES: dict[int, threading.BoundedSemaphore] = {}
_DEFAULT_RUNTIME: "AgentRuntime | None" = None
_DEFAULT_LOCK = threading.Lock()
_NESTED_AGENT_CONTEXT: contextvars.ContextVar[int] = contextvars.ContextVar(
    "adsb_yukta_nested_agent_depth", default=0
)
_ADS_B_YUKTA_CONTEXT: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "adsb_yukta_private_execution", default=False
)


class _YuktaSensitiveLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Yukta logs full model responses / tool exception text at debug and
        # error levels. Suppress only logs emitted by this harness's worker;
        # other Yukta consumers (including News/Social) remain unaffected.
        return not _ADS_B_YUKTA_CONTEXT.get()


def _suppress_yukta_content_logs() -> None:
    for name in (
        "yukta.core.Agent.agent",
        "yukta.core.Clients.base_client",
        "yukta.core.Clients.vllm_client",
    ):
        target = logging.getLogger(name)
        if not any(isinstance(item, _YuktaSensitiveLogFilter) for item in target.filters):
            target.addFilter(_YuktaSensitiveLogFilter())


class AgentRuntime:
    """Run real Yukta agents without persisting per-request chat history.

    ``deadline`` is an absolute ``time.monotonic()`` timestamp. When omitted,
    the configured request timeout (500 seconds by default) is used. Yukta's
    synchronous ``Agent.run`` runs on bounded worker pools; async registered
    tools are safely bridged back to the caller's running event loop.
    """

    def __init__(self, config: AgenticConfig | None = None) -> None:
        self.config = config or AgenticConfig.from_env()
        self._executor = ThreadPoolExecutor(
            max_workers=self.config.max_request_workers,
            thread_name_prefix="adsb-yukta-request",
        )
        self._nested_executor = ThreadPoolExecutor(
            max_workers=self.config.max_nested_workers,
            thread_name_prefix="adsb-yukta-nested",
        )
        self._request_slots = asyncio.Semaphore(self.config.max_request_workers)
        self._nested_slots = asyncio.Semaphore(self.config.max_nested_workers)
        with _GATE_LOCK:
            self._model_gate = _MODEL_GATES.setdefault(
                self.config.max_model_requests,
                threading.BoundedSemaphore(self.config.max_model_requests),
            )
        self._closed = False
        tracing.initialize(
            enabled=self.config.tracing_enabled,
            endpoint=self.config.trace_endpoint,
            project=self.config.trace_project,
        )

    async def run_agent(
        self,
        role: str,
        system_prompt: str,
        payload: dict[str, Any],
        *,
        tools: Sequence[ToolSpec | Mapping[str, Any]] = (),
        deadline: float | None = None,
        json_mode: bool = True,
    ) -> dict[str, Any] | str:
        """Build a native Yukta agent, call ``Agent.run``, and return its result."""
        if self._closed:
            raise RuntimeError("agent runtime is shut down")
        if not role or not isinstance(role, str):
            raise ValueError("role must be a non-empty string")
        if not isinstance(payload, dict):
            raise TypeError("payload must be a dict")
        try:
            payload_text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            raise TypeError("payload must contain only JSON-serializable values") from None
        if len(payload_text) > self.config.max_payload_chars:
            raise ValueError("agent payload exceeds configured character limit")
        deadline_at = time.monotonic() + self.config.request_timeout_seconds if deadline is None else float(deadline)
        if not math.isfinite(deadline_at) or deadline_at <= time.monotonic():
            raise TimeoutError("agent deadline has already expired")
        normalized_tools = tuple(normalize_tool_spec(tool) for tool in tools)
        loop = asyncio.get_running_loop()
        cancelled = threading.Event()
        nested = _NESTED_AGENT_CONTEXT.get() > 0
        slots = self._nested_slots if nested else self._request_slots
        executor = self._nested_executor if nested else self._executor
        await asyncio.wait_for(slots.acquire(), timeout=max(0.001, deadline_at - time.monotonic()))
        with tracing.span(f"adsb.agent.{role}", kind="AGENT",
                          attributes={"adsb.agent.role": role, "adsb.agent.tool_count": len(normalized_tools),
                                      "adsb.agent.nested": nested}) as span:
            tracing.set_io(span, input=payload)
            started = time.monotonic()
            progress.emit("agent_start", role=role, nested=nested)
            try:
                result = await self._await_agent(
                    loop, executor, slots, span, role, system_prompt, payload_text,
                    normalized_tools, deadline_at, json_mode, cancelled,
                )
            except BaseException:
                progress.emit("agent_done", role=role, ok=False, seconds=round(time.monotonic() - started, 1))
                raise
            progress.emit("agent_done", role=role, ok=True, seconds=round(time.monotonic() - started, 1),
                          tool_calls=len(result.get("tool_calls") or ()) if isinstance(result, dict) else 0)
            if isinstance(result, dict):
                tracing.set_attrs(span, {"adsb.agent.iterations": result.get("iterations"),
                                         "adsb.agent.tool_calls": len(result.get("tool_calls") or ()),
                                         "llm.token_count.total": result.get("tokens_used")})
                tracing.set_io(span, output=result.get("response"))
            else:
                tracing.set_io(span, output=result)
            return result

    async def _await_agent(self, loop, executor, slots, span, role, system_prompt, payload_text,
                           normalized_tools, deadline_at, json_mode, cancelled):
        try:
            # The worker thread joins this context, so its LLM and tool spans
            # nest under the agent span.
            future = loop.run_in_executor(
                executor,
                contextvars.copy_context().run,
                self._run_native,
                loop,
                role,
                system_prompt,
                payload_text,
                normalized_tools,
                deadline_at,
                json_mode,
                cancelled,
            )
        except BaseException:
            slots.release()
            raise

        # Keep the slot occupied if a timed-out synchronous Yukta run has not
        # actually stopped; otherwise repeated timeouts could queue unbounded work.
        future.add_done_callback(lambda _done: loop.call_soon_threadsafe(slots.release))
        try:
            # Periodic timer wakeups also service callbacks submitted from
            # Yukta's worker thread (notably async registered tools). The
            # shield keeps each polling timeout from cancelling the native
            # worker; the absolute request deadline remains authoritative.
            while True:
                remaining = deadline_at - time.monotonic()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                try:
                    result = await asyncio.wait_for(
                        asyncio.shield(future), timeout=min(remaining, 0.05)
                    )
                    break
                except asyncio.TimeoutError:
                    if future.done():
                        result = future.result()
                        break
                    if time.monotonic() >= deadline_at:
                        raise
        except asyncio.TimeoutError:
            cancelled.set()
            if span is not None:
                span.set_attribute("adsb.agent.outcome", "timeout")
            raise TimeoutError(f"Yukta agent {role!r} exceeded its request deadline") from None
        except asyncio.CancelledError:
            cancelled.set()
            if span is not None:
                span.set_attribute("adsb.agent.outcome", "cancelled")
            raise
        if isinstance(result, dict) and result.get("success") is False:
            tracing.mark_error(span, str(result.get("error") or result.get("response") or "agent failed"))
            if cancelled.is_set():
                raise RuntimeError(f"Yukta agent {role!r} was cancelled") from None
            if time.monotonic() >= deadline_at:
                raise TimeoutError(f"Yukta agent {role!r} exceeded its request deadline") from None
            # Yukta catches many LLM/tool exceptions and returns a failure
            # envelope; never let that envelope look like a plan/result.
            raise RuntimeError(f"Yukta agent {role!r} failed") from None
        if span is not None:
            span.set_attribute("adsb.agent.outcome", "complete")
        return result

    def _run_native(
        self,
        loop: asyncio.AbstractEventLoop,
        role: str,
        system_prompt: str,
        payload: str,
        tools: Sequence[ToolSpec],
        deadline_at: float,
        json_mode: bool,
        cancelled: threading.Event,
    ) -> dict[str, Any] | str:
        token = _ADS_B_YUKTA_CONTEXT.set(True)
        try:
            return self._run_native_inner(
                loop, role, system_prompt, payload, tools, deadline_at, json_mode, cancelled
            )
        finally:
            _ADS_B_YUKTA_CONTEXT.reset(token)

    def _run_native_inner(
        self,
        loop: asyncio.AbstractEventLoop,
        role: str,
        system_prompt: str,
        payload: str,
        tools: Sequence[ToolSpec],
        deadline_at: float,
        json_mode: bool,
        cancelled: threading.Event,
    ) -> dict[str, Any] | str:
        # Import Yukta only inside execution: importing this package causes no
        # model request, exporter setup, or optional-framework dependency load.
        from yukta import AgentConfig as YuktaAgentConfig
        from yukta import SystemPrompt, ToolProcessor, create_agent, create_custom_tool
        from yukta.core.Clients.vllm_client import VLLMClient

        _suppress_yukta_content_logs()

        remaining = deadline_at - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("agent deadline expired before Yukta startup")
        client = VLLMClient(
            model_name=self.config.model,
            base_url=self.config.base_url,
            temperature=self.config.temperature,
            timeout=remaining,
            connect_timeout=min(10.0, remaining),
            max_retries=0,
        )
        # Agent.__init__ calls get_context_window(), which otherwise makes a
        # synchronous /models request during construction. Seed its documented
        # cache so runtime startup is offline and deterministic.
        client._model_info_cache = {"id": self.config.model, "max_model_len": self.config.max_context_tokens}
        client._model_info_cache_ts = time.monotonic()

        original_generate = _unwrapped_method(client.generate, "LLM generate")

        def admitted_generate(_client, *, messages, tools=None, **kwargs):
            if cancelled.is_set():
                raise RuntimeError("agent request cancelled")
            remaining = deadline_at - time.monotonic()
            if remaining <= 0 or not self._model_gate.acquire(timeout=max(0.0, remaining)):
                raise TimeoutError("agent deadline expired waiting for model admission")
            remaining = deadline_at - time.monotonic()
            if cancelled.is_set() or remaining <= 0:
                self._model_gate.release()
                if cancelled.is_set():
                    raise RuntimeError("agent request cancelled")
                raise TimeoutError("agent deadline expired before model request")
            prior_timeout = _client.config.get("timeout")
            _client.config["timeout"] = min(remaining, self.config.request_timeout_seconds)
            bounded = _bounded_messages(messages, self.config.max_context_tokens)
            try:
                with tracing.span("VLLMClient.generate", kind="LLM") as llm_span:
                    tracing.llm_span_attributes(llm_span, model=self.config.model, messages=bounded, tools=tools)
                    response = original_generate(_client, messages=bounded, tools=tools, **kwargs)
                    tracing.llm_span_attributes(llm_span, model=self.config.model, messages=(), tools=tools,
                                                response=response)
                    return response
            finally:
                _client.config["timeout"] = prior_timeout
                self._model_gate.release()

        # Bypass Yukta's default tracing decorator: it records raw prompts and
        # outputs. Safe role/outcome spans are emitted by tracing.py instead.
        client.generate = MethodType(admitted_generate, client)

        processor = ToolProcessor()
        for spec in tools:
            processor.add_tool(
                create_custom_tool(
                    name=spec.name,
                    description=spec.description,
                    parameters=[dict(parameter) for parameter in spec.parameters],
                    function=_bridge_tool(spec, loop, deadline_at, cancelled, self.config.max_tool_result_chars),
                )
            )
        config = YuktaAgentConfig(
            temperature=self.config.temperature,
            timeout=max(1, int(remaining)),
            auto_save_chat=False,
            auto_save_chat_history=False,
            storage_backend=_volatile_storage_backend(),
            enable_logging=False,
            enable_memory_logging=False,
            max_history=48,
            max_iter=0,
            require_sandbox=False,
        )
        prompt = system_prompt or "You are a careful ADS-B assistant."
        agent = create_agent(
            name=role,
            system_prompt=SystemPrompt(role, prompt),
            tools_processor=processor,
            config=config,
            llm_client=client,
            permission_level="basic",
        )
        # Yukta's native methods are preserved; only its content-capturing
        # instrumentation wrappers are bypassed.
        agent.run = MethodType(_unwrapped_method(agent.run, "Agent.run"), agent)
        agent.execute_tool = MethodType(_unwrapped_method(agent.execute_tool, "Agent.execute_tool"), agent)
        # vLLM's json_object response_format constrains every turn to a JSON
        # message, which rules out tool calls: a tool-bearing role would only
        # ever describe its plan. Those roles return fenced/plain JSON that
        # the callers already parse leniently.
        kwargs = {"response_format": {"type": "json_object"}} if json_mode and not tools else {}
        result = agent.run(payload, llm_kwargs=kwargs or None)
        if not isinstance(result, (dict, str)):
            return str(result)
        return result

    async def aclose(self) -> None:
        """Stop accepting work and cancel queued (not already running) jobs."""
        if self._closed:
            return
        self._closed = True
        self._executor.shutdown(wait=False, cancel_futures=True)
        self._nested_executor.shutdown(wait=False, cancel_futures=True)


def _bridge_tool(
    spec: ToolSpec,
    loop: asyncio.AbstractEventLoop,
    deadline_at: float,
    cancelled: threading.Event,
    max_chars: int,
):
    task_ref: dict[str, asyncio.Task[Any]] = {}

    async def run_tool(trace_ctx, sink, arguments):
        task = asyncio.current_task()
        if task is not None:
            task_ref["task"] = task
        token = _NESTED_AGENT_CONTEXT.set(_NESTED_AGENT_CONTEXT.get() + 1)
        # Runs on the event loop outside the request's context: carry its progress sink over, so
        # this tool's events (and any nested agent it starts) reach the same stream.
        sink_token = progress.SINK.set(sink)
        started = time.monotonic()
        progress.emit("tool_start", tool=spec.name, hints=progress.argument_hints(arguments))
        # Runs on the event loop: re-enter the calling agent's trace explicitly.
        with tracing.attached(trace_ctx), tracing.span(spec.name, kind="TOOL",
                                                      attributes={"tool.name": spec.name}) as tool_span:
            tracing.set_io(tool_span, input=arguments)
            operation = asyncio.create_task(spec.function(**arguments))
            try:
                while not operation.done():
                    if cancelled.is_set():
                        operation.cancel()
                        await asyncio.gather(operation, return_exceptions=True)
                        raise RuntimeError("agent request cancelled during tool execution")
                    await asyncio.wait({operation}, timeout=0.05)
                result = operation.result()
                tracing.set_io(tool_span, output=result)
                rows = result.get("rows") if isinstance(result, dict) else None
                status = result.get("status") if isinstance(result, dict) else None
                # 'empty' (no data) is an answer, not a failure; only 'error' failed outright.
                progress.emit("tool_done", tool=spec.name, ok=status != "error",
                              status=status if isinstance(status, str) else None,
                              seconds=round(time.monotonic() - started, 1),
                              rows=rows if isinstance(rows, int) else None)
                return result
            except BaseException:
                progress.emit("tool_done", tool=spec.name, ok=False, seconds=round(time.monotonic() - started, 1))
                if not operation.done():
                    operation.cancel()
                    await asyncio.gather(operation, return_exceptions=True)
                raise
            finally:
                progress.SINK.reset(sink_token)
                _NESTED_AGENT_CONTEXT.reset(token)

    def invoke(**arguments):
        if cancelled.is_set():
            raise RuntimeError("agent request cancelled before tool execution")
        remaining = deadline_at - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("agent deadline expired before tool execution")
        coroutine = run_tool(tracing.current_context(), progress.SINK.get(), arguments)
        if not asyncio.iscoroutine(coroutine):
            raise TypeError(f"registered tool {spec.name!r} must be async")
        submitted = asyncio.run_coroutine_threadsafe(coroutine, loop)

        def cancel_tool() -> None:
            submitted.cancel()
            task = task_ref.get("task")
            if task is not None and not loop.is_closed():
                loop.call_soon_threadsafe(task.cancel)

        try:
            while True:
                if cancelled.is_set():
                    cancel_tool()
                    raise RuntimeError("agent request cancelled during tool execution")
                remaining = deadline_at - time.monotonic()
                if remaining <= 0:
                    cancel_tool()
                    raise TimeoutError("agent deadline expired during tool execution")
                try:
                    result = submitted.result(timeout=min(remaining, 0.1))
                    break
                except FutureTimeoutError:
                    continue
        except BaseException:
            cancel_tool()
            raise
        return _bound_tool_result(result, max_chars)

    return invoke


def _unwrapped_method(method, label: str):
    """Return Yukta's implementation beneath its prompt-capturing decorator."""
    implementation = getattr(getattr(method, "__func__", None), "__wrapped__", None)
    if not callable(implementation):
        raise RuntimeError(
            f"installed Yukta {label} lacks a verifiable tracing wrapper; refusing content-capturing fallback"
        )
    return implementation


def _volatile_storage_backend():
    """Construct an API-compatible Yukta store that never touches the filesystem."""
    try:
        from yukta.core.storage import BaseStorageBackend
    except ImportError:
        # Older Yukta forks expose the same duck-typed interface without the
        # base class at this module path; AgentConfig only calls its constructor.
        BaseStorageBackend = object

    class VolatileStorage(BaseStorageBackend):
        def save(self, session_id, data):
            return str(session_id)

        def load(self, session_id):
            return None

        def delete(self, session_id):
            return True

        def list_sessions(self):
            return []

    return VolatileStorage()


def _bound_tool_result(result: Any, max_chars: int) -> Any:
    """Bound evidence tool output while retaining provenance and row semantics."""
    encoded = json.dumps(result, default=str, ensure_ascii=False)
    if len(encoded) <= max_chars:
        return result
    if isinstance(result, Mapping) and any(
        key in result for key in ("id", "tool", "sources", "query", "metric", "time", "freshness")
    ):
        try:
            # Shared T3 capsule logic preserves evidence identity/provenance and
            # samples rows with explicit omission counts, avoiding a second,
            # drifting truncation implementation here.
            from .specialists import _compact_evidence_entry

            capsule = _compact_evidence_entry(dict(result), max_chars=max(256, max_chars - 128))
            if isinstance(capsule, dict):
                capsule["truncated"] = True
                capsule["result_omitted_chars"] = max(0, len(encoded) - len(json.dumps(capsule, default=str)))
                if len(json.dumps(capsule, default=str, ensure_ascii=False)) <= max_chars:
                    return capsule
        except Exception:
            # Fall through to the non-evidence bounded envelope if a capsule
            # cannot be safely formed; do not fail the registered tool call.
            pass
    allowance = max(0, max_chars - 180)
    return {
        "truncated": True,
        "original_chars": len(encoded),
        "omitted_chars": max(0, len(encoded) - allowance),
        "preview": encoded[:allowance],
    }


def _bounded_messages(messages: Any, max_tokens: int) -> list[dict[str, Any]]:
    """Bound context without cutting the system prompt or breaking tool turns."""
    if not isinstance(messages, list):
        return []
    budget = max_tokens * 3  # conservative versus Yukta's len(text)//4 estimate
    copied = [dict(message) for message in messages if isinstance(message, Mapping)]
    if not copied:
        return []
    protected: list[dict[str, Any]] = []
    index = 0
    if copied[0].get("role") == "system":
        protected.append(copied[0])
        index = 1
    if index < len(copied) and copied[index].get("role") == "user":
        protected.append(copied[index])
        index += 1
    used = sum(_message_size(message) for message in protected)
    if used > budget:
        raise ValueError("system prompt and current user payload exceed the configured context budget")

    groups = _message_groups(copied[index:])
    kept: list[list[dict[str, Any]]] = []
    for group in reversed(groups):
        size = sum(_message_size(message) for message in group)
        if used + size > budget:
            break
        kept.append(group)
        used += size
    return protected + [message for group in reversed(kept) for message in group]


def _message_size(message: Mapping[str, Any]) -> int:
    return len(json.dumps(message, default=str, ensure_ascii=False))


def _message_groups(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group assistant tool calls with every corresponding tool response."""
    groups: list[list[dict[str, Any]]] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        if message.get("role") == "tool":
            # A response without its requesting assistant message is invalid
            # context, so discard it rather than send an orphan to the model.
            index += 1
            continue
        calls = message.get("tool_calls") if message.get("role") == "assistant" else None
        if isinstance(calls, list) and calls:
            expected = {str(call.get("id")) for call in calls if isinstance(call, Mapping) and call.get("id")}
            group = [message]
            seen: set[str] = set()
            cursor = index + 1
            while cursor < len(messages) and messages[cursor].get("role") == "tool":
                response = messages[cursor]
                call_id = str(response.get("tool_call_id", ""))
                if call_id not in expected:
                    break
                group.append(response)
                seen.add(call_id)
                cursor += 1
            if expected and seen == expected:
                groups.append(group)
                index = cursor
                continue
            # Do not retain a dangling assistant tool-call request.
            index = max(index + 1, cursor)
            continue
        groups.append([message])
        index += 1
    return groups


def get_default_runtime() -> AgentRuntime:
    """Return the process runtime, constructing it without network access."""
    global _DEFAULT_RUNTIME
    with _DEFAULT_LOCK:
        if _DEFAULT_RUNTIME is None or _DEFAULT_RUNTIME._closed:
            _DEFAULT_RUNTIME = AgentRuntime()
        return _DEFAULT_RUNTIME


def get_runtime() -> AgentRuntime:
    """Canonical process-runtime name shared with the orchestration contract."""
    return get_default_runtime()


async def shutdown_runtime() -> None:
    """Integration shutdown hook for the process-wide Yukta runtime."""
    global _DEFAULT_RUNTIME
    with _DEFAULT_LOCK:
        runtime, _DEFAULT_RUNTIME = _DEFAULT_RUNTIME, None
    if runtime is not None:
        await runtime.aclose()
