"""Focused offline tests for the Yukta agentic runtime contract."""
from __future__ import annotations

import asyncio
import functools
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from adsb_backend.chat_harness.agentic.config import AgenticConfig
from adsb_backend.chat_harness.agentic.contracts import normalize_tool_spec
from adsb_backend.chat_harness.agentic.runtime import AgentRuntime


def _yukta_wrapped(function):
    """Mimic Yukta's ``functools.wraps`` tracing decorator without its enums."""
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        return function(*args, **kwargs)
    return wrapper


def test_config_and_contracts_are_importable_without_loading_yukta():
    # A fresh interpreter: any earlier test in the session may already have imported yukta.
    probe = (
        "import sys\n"
        "from adsb_backend.chat_harness.agentic.config import AgenticConfig\n"
        "from adsb_backend.chat_harness.agentic.contracts import normalize_tool_spec\n"
        "from adsb_backend.chat_harness.agentic.runtime import AgentRuntime\n"
        "assert 'yukta' not in sys.modules, 'yukta loaded at import'\n"
    )
    result = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                            cwd=Path(__file__).resolve().parents[1])
    assert result.returncode == 0, result.stderr
    cfg =AgenticConfig(max_request_workers=1, max_model_requests=1)
    assert cfg.max_context_tokens == 16_384
    assert AgenticConfig().max_model_requests == 1
    spec = normalize_tool_spec({
        "name": "lookup",
        "description": "look up a record",
        "parameters": [{"name": "key", "type": "string", "required": True}],
        "function": lambda key: key,
    })
    assert spec.name == "lookup"
    with pytest.raises(ValueError):
        AgenticConfig(max_model_requests=0)


def test_run_agent_uses_native_yukta_run_and_executes_registered_async_tool(monkeypatch):
    pytest.importorskip("yukta")
    from yukta.core.Chat.llm_response import LLMResponse
    import yukta.core.Clients.vllm_client as vllm_module

    calls = []

    class FakeClient:
        def __init__(self, *, model_name, base_url, **kwargs):
            self.model_name = model_name
            self.base_url = base_url
            self.config = {"timeout": kwargs.get("timeout")}
            self._model_info_cache = None
            self._model_info_cache_ts = 0

        def get_context_window(self):
            return 4096

        @_yukta_wrapped
        def generate(self, messages, tools=None, **kwargs):
            calls.append((messages, tools, kwargs))
            if len(calls) == 1:
                return LLMResponse(
                    tool_calls=[{
                        "id": "call-1",
                        "type": "function",
                        "function": {"name": "lookup", "arguments": '{"key":"ABC123"}'},
                    }],
                    finish_reason="tool_calls",
                )
            return LLMResponse(content='{"found":true}')

    monkeypatch.setattr(vllm_module, "VLLMClient", FakeClient)
    executed = []

    async def lookup(key: str):
        executed.append(key)
        return {"key": key, "found": True}

    async def run():
        runtime = AgentRuntime(AgenticConfig(
            max_request_workers=1,
            max_model_requests=1,
            max_context_tokens=4096,
        ))
        try:
            return await runtime.run_agent(
                "aircraft_status",
                "Return only facts supported by tool output.",
                {"question": "Find ABC123."},
                tools=[{
                    "name": "lookup",
                    "description": "Look up an aircraft by identifier.",
                    "parameters": [{"name": "key", "type": "string", "description": "Identifier", "required": True}],
                    "function": lookup,
                }],
                deadline=time.monotonic() + 15,
            )
        finally:
            await runtime.aclose()

    result = asyncio.run(run())
    assert executed == ["ABC123"]
    assert isinstance(result, dict) and result["success"] is True
    assert result["response"] == '{"found":true}'
    assert result["tool_calls"][0]["tool"] == "lookup"
    assert len(calls) == 2
    assert calls[0][1] and calls[0][1][0]["function"]["name"] == "lookup"
    # json_object response_format would forbid the tool call vLLM must emit.
    assert all("response_format" not in str(kwargs) for _, _, kwargs in calls)


def test_run_agent_rejects_unbounded_payload_before_framework_import():
    runtime = AgentRuntime(AgenticConfig(max_payload_chars=5, max_request_workers=1, max_model_requests=1))
    try:
        with pytest.raises(ValueError, match="payload exceeds"):
            asyncio.run(runtime.run_agent("role", "prompt", {"query": "too long"}, deadline=time.monotonic() + 1))
    finally:
        asyncio.run(runtime.aclose())


def test_bounded_messages_keep_system_and_newest_turns():
    from adsb_backend.chat_harness.agentic.runtime import _bounded_messages

    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "current question"},
        {"role": "assistant", "content": "old " * 100},
        {"role": "assistant", "content": "newest"},
    ]
    bounded = _bounded_messages(messages, 50)
    assert bounded[0]["role"] == "system"
    assert bounded[-1]["content"] == "newest"
    assert bounded[1]["content"] == "current question"
    assert sum(len(json.dumps(message)) for message in bounded) <= 150


def test_bounded_messages_preserve_current_question_and_complete_tool_groups():
    from adsb_backend.chat_harness.agentic.runtime import _bounded_messages

    current = {"role": "user", "content": "current question with authoritative bounds"}
    old_group = [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "old", "type": "function"}]},
        {"role": "tool", "tool_call_id": "old", "content": "old result " * 40},
    ]
    newest_group = [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "live-a", "type": "function"}, {"id": "live-b", "type": "function"}
        ]},
        {"role": "tool", "tool_call_id": "live-a", "content": '{"rows":[1]}'},
        {"role": "tool", "tool_call_id": "live-b", "content": '{"rows":[2]}'},
    ]
    messages = [{"role": "system", "content": "unaltered safety instructions"}, current, *old_group, *newest_group]
    bounded = _bounded_messages(messages, 200)
    assert bounded[0]["content"] == "unaltered safety instructions"
    assert bounded[1] == current
    assert all(message not in bounded for message in old_group)
    assert [message.get("tool_call_id") for message in bounded if message.get("role") == "tool"] == ["live-a", "live-b"]
    assert sum(len(json.dumps(message)) for message in bounded) <= 600


def test_oversized_protected_prompt_fails_closed_instead_of_truncating_safety():
    from adsb_backend.chat_harness.agentic.runtime import _bounded_messages

    with pytest.raises(ValueError, match="system prompt and current user payload"):
        _bounded_messages([
            {"role": "system", "content": "safety " * 40},
            {"role": "user", "content": "question"},
        ], 5)


def test_yukta_sensitive_log_filter_only_suppresses_adsb_worker_context():
    from adsb_backend.chat_harness.agentic.runtime import (
        _ADS_B_YUKTA_CONTEXT,
        _YuktaSensitiveLogFilter,
    )

    log_filter = _YuktaSensitiveLogFilter()
    record = __import__("logging").LogRecord("yukta.test", 40, __file__, 1, "payload", (), None)
    assert log_filter.filter(record) is True
    token = _ADS_B_YUKTA_CONTEXT.set(True)
    try:
        assert log_filter.filter(record) is False
    finally:
        _ADS_B_YUKTA_CONTEXT.reset(token)
    assert log_filter.filter(record) is True


def test_oversized_evidence_tool_result_keeps_identity_and_provenance():
    from adsb_backend.chat_harness.agentic.runtime import _bound_tool_result

    result = {
        "id": "evidence-123",
        "tool": "query_adsb_events",
        "status": "ok",
        "query": {"sql": "SELECT * FROM events WHERE event_time < '2026-10-07'"},
        "metric": "events",
        "time": "2026-10-07T00:00:00Z",
        "sources": ["adsb_events"],
        "rows": 200,
        "data": [{"id": f"row-{index}", "detail": "x" * 400} for index in range(200)],
        "truncated": False,
    }
    bounded = _bound_tool_result(result, 2400)
    assert len(json.dumps(bounded, ensure_ascii=False, default=str)) <= 2400
    assert bounded["id"] == result["id"]
    assert bounded["tool"] == result["tool"]
    assert bounded["status"] == result["status"]
    assert bounded["time"] == result["time"]
    assert bounded["sources"] == result["sources"]
    assert bounded["metric"] == result["metric"]
    assert bounded["truncated"] is True
    assert bounded.get("data")
    assert bounded.get("data_omitted_rows", 0) > 0 or bounded.get("data_omitted_chars", 0) > 0


def test_concurrent_parents_can_run_nested_specialists(monkeypatch):
    pytest.importorskip("yukta")
    from yukta.core.Chat.llm_response import LLMResponse
    import yukta.core.Clients.vllm_client as vllm_module

    class FakeClient:
        def __init__(self, *, model_name, base_url, **kwargs):
            self.model_name = model_name
            self.config = {"timeout": kwargs.get("timeout")}
            self._model_info_cache = None
            self._model_info_cache_ts = 0
            self.calls = 0

        def get_context_window(self):
            return 4096

        @_yukta_wrapped
        def generate(self, messages, tools=None, **kwargs):
            self.calls += 1
            if tools and self.calls == 1:
                return LLMResponse(tool_calls=[{
                    "id": f"call-{self.calls}",
                    "type": "function",
                    "function": {"name": "delegate", "arguments": json.dumps({"question": "nested"})},
                }], finish_reason="tool_calls")
            return LLMResponse(content='{"answer":"specialist result"}')

    monkeypatch.setattr(vllm_module, "VLLMClient", FakeClient)

    async def scenario():
        runtime = AgentRuntime(AgenticConfig(
            max_request_workers=2,
            max_nested_workers=2,
            max_model_requests=1,
        ))

        async def delegate(question):
            result = await runtime.run_agent(
                "specialist", "Answer the delegated question.", {"question": question}, deadline=deadline
            )
            return result["response"]

        deadline = time.monotonic() + 15
        parent_tool = {
            "name": "delegate",
            "description": "Delegate to a specialist.",
            "parameters": [{"name": "question", "type": "string", "required": True}],
            "function": delegate,
        }
        try:
            parents = await asyncio.gather(*(
                runtime.run_agent(
                    f"parent-{i}", "Use the delegate tool.", {"question": f"q{i}"},
                    tools=[parent_tool], deadline=deadline,
                ) for i in range(2)
            ))
            assert all(isinstance(result, dict) and result["success"] for result in parents)
            assert all("specialist result" in result["response"] for result in parents)
        finally:
            await runtime.aclose()

    asyncio.run(scenario())


def test_model_admission_wait_is_bounded_by_absolute_deadline(monkeypatch):
    pytest.importorskip("yukta")
    from yukta.core.Chat.llm_response import LLMResponse
    import yukta.core.Clients.vllm_client as vllm_module

    class FakeClient:
        def __init__(self, *, model_name, base_url, **kwargs):
            self.model_name = model_name
            self.config = {"timeout": kwargs.get("timeout")}
            self._model_info_cache = None
            self._model_info_cache_ts = 0

        def get_context_window(self):
            return 4096

        @_yukta_wrapped
        def generate(self, messages, tools=None, **kwargs):
            return LLMResponse(content='{"ok":true}')

    monkeypatch.setattr(vllm_module, "VLLMClient", FakeClient)

    async def scenario():
        runtime = AgentRuntime(AgenticConfig(max_request_workers=1, max_model_requests=1))
        assert runtime._model_gate.acquire(blocking=False)
        try:
            with pytest.raises(TimeoutError):
                await runtime.run_agent(
                    "deadline-test", "prompt", {"query": "x"}, deadline=time.monotonic() + 0.05
                )
        finally:
            runtime._model_gate.release()
            await runtime.aclose()

    asyncio.run(scenario())


def test_cancellation_stops_later_model_and_tool_work_and_cancels_active_tool(monkeypatch):
    pytest.importorskip("yukta")
    from yukta.core.Chat.llm_response import LLMResponse
    import yukta.core.Clients.vllm_client as vllm_module

    class FakeClient:
        def __init__(self, *, model_name, base_url, **kwargs):
            self.model_name = model_name
            self.config = {"timeout": kwargs.get("timeout")}
            self._model_info_cache = None
            self._model_info_cache_ts = 0
            self.calls = 0

        def get_context_window(self):
            return 4096

        @_yukta_wrapped
        def generate(self, messages, tools=None, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(tool_calls=[{
                    "id": "call-cancel",
                    "type": "function",
                    "function": {"name": "wait", "arguments": "{}"},
                }], finish_reason="tool_calls")
            return LLMResponse(content="should not be requested")

    monkeypatch.setattr(vllm_module, "VLLMClient", FakeClient)

    async def scenario():
        runtime = AgentRuntime(AgenticConfig(max_request_workers=1, max_nested_workers=1, max_model_requests=1))
        started = asyncio.Event()
        tool_cancelled = asyncio.Event()

        async def wait_tool():
            started.set()
            try:
                await asyncio.sleep(30)
            finally:
                tool_cancelled.set()

        task = asyncio.create_task(runtime.run_agent(
            "cancel-test",
            "Call the wait tool.",
            {"question": "cancel after the tool begins"},
            tools=[{
                "name": "wait",
                "description": "Wait for cancellation.",
                "parameters": [],
                "function": wait_tool,
            }],
            deadline=time.monotonic() + 30,
        ))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(tool_cancelled.wait(), timeout=2)
        finally:
            if not task.done():
                task.cancel()
            await runtime.aclose()

    asyncio.run(scenario())


def test_tracing_nests_llm_and_tool_spans_under_the_agent_span(monkeypatch):
    pytest.importorskip("yukta")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from yukta.core.Chat.llm_response import LLMResponse
    import yukta.core.Clients.vllm_client as vllm_module
    from adsb_backend.chat_harness.agentic import tracing

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(tracing, "_TRACER", provider.get_tracer("test"))
    monkeypatch.setenv("ADSB_YUKTA_TRACE_CONTENT", "true")
    turns = []

    class FakeClient:
        def __init__(self, *, model_name, base_url, **kwargs):
            self.config = {"timeout": kwargs.get("timeout")}
            self._model_info_cache = None
            self._model_info_cache_ts = 0

        def get_context_window(self):
            return 4096

        @_yukta_wrapped
        def generate(self, messages, tools=None, **kwargs):
            turns.append(1)
            if len(turns) == 1:
                return LLMResponse(tool_calls=[{"id": "c1", "type": "function", "function": {
                    "name": "lookup", "arguments": '{"key":"ABC123"}'}}], finish_reason="tool_calls")
            return LLMResponse(content='{"found":true}', usage={"total_tokens": 7})

    monkeypatch.setattr(vllm_module, "VLLMClient", FakeClient)

    async def lookup(key: str):
        return {"key": key, "found": True}

    async def run():
        runtime = AgentRuntime(AgenticConfig(max_request_workers=1, max_model_requests=1, max_context_tokens=4096))
        try:
            return await runtime.run_agent(
                "aircraft_status", "Use tools.", {"question": "Find ABC123."},
                tools=[{"name": "lookup", "description": "Look up.", "parameters": [
                    {"name": "key", "type": "string", "description": "Id", "required": True}], "function": lookup}],
                deadline=time.monotonic() + 15,
            )
        finally:
            await runtime.aclose()

    asyncio.run(run())
    spans = {s.name: s for s in exporter.get_finished_spans()}
    agent = spans["adsb.agent.aircraft_status"]
    assert agent.attributes["openinference.span.kind"] == "AGENT"
    assert "Find ABC123." in agent.attributes["input.value"]
    llm = [s for s in exporter.get_finished_spans() if s.name == "VLLMClient.generate"]
    assert len(llm) == 2 and all(s.parent.span_id == agent.context.span_id for s in llm)
    assert llm[0].attributes["llm.output_messages.0.message.tool_calls.0.tool_call.function.name"] == "lookup"
    tool = spans["lookup"]
    assert tool.attributes["openinference.span.kind"] == "TOOL"
    assert tool.parent.span_id == agent.context.span_id
    assert "ABC123" in tool.attributes["output.value"]


def test_tracing_off_exports_nothing_and_config_follows_phoenix(monkeypatch):
    from adsb_backend.chat_harness.agentic import tracing

    monkeypatch.setattr(tracing, "_TRACER", None)
    with tracing.span("adsb.chat") as span:
        assert span is None
    monkeypatch.delenv("ADSB_YUKTA_TRACING", raising=False)
    monkeypatch.setenv("PHOENIX_ENABLED", "true")
    monkeypatch.setenv("PHOENIX_ENDPOINT", "http://phoenix:6006/v1/traces")
    cfg = AgenticConfig.from_env()
    assert cfg.tracing_enabled and cfg.trace_endpoint == "http://phoenix:6006/v1/traces"
    assert cfg.trace_project == "fortress-adsb-chat"
    monkeypatch.setenv("ADSB_YUKTA_TRACING", "false")
    assert AgenticConfig.from_env().tracing_enabled is False


def test_progress_reports_agent_and_tool_activity_in_order(monkeypatch):
    pytest.importorskip("yukta")
    from yukta.core.Chat.llm_response import LLMResponse
    import yukta.core.Clients.vllm_client as vllm_module
    from adsb_backend.chat_harness.agentic import progress

    turns = []

    class FakeClient:
        def __init__(self, *, model_name, base_url, **kwargs):
            self.config = {"timeout": kwargs.get("timeout")}
            self._model_info_cache = None
            self._model_info_cache_ts = 0

        def get_context_window(self):
            return 4096

        @_yukta_wrapped
        def generate(self, messages, tools=None, **kwargs):
            turns.append(1)
            if len(turns) == 1:
                return LLMResponse(tool_calls=[{"id": "c1", "type": "function", "function": {
                    "name": "lookup", "arguments": '{"hex":"800c42"}'}}], finish_reason="tool_calls")
            return LLMResponse(content='{"found":true}')

    monkeypatch.setattr(vllm_module, "VLLMClient", FakeClient)

    async def lookup(hex: str):
        return {"rows": 3, "hex": hex}

    events = []

    async def run():
        token = progress.SINK.set(events.append)
        runtime = AgentRuntime(AgenticConfig(max_request_workers=1, max_model_requests=1, max_context_tokens=4096))
        try:
            return await runtime.run_agent(
                "aircraft", "Use tools.", {"question": "Status of 800c42?"},
                tools=[{"name": "lookup", "description": "Look up.", "parameters": [
                    {"name": "hex", "type": "string", "description": "Hex", "required": True}], "function": lookup}],
                deadline=time.monotonic() + 15,
            )
        finally:
            await runtime.aclose()
            progress.SINK.reset(token)

    asyncio.run(run())
    assert [e["kind"] for e in events] == ["agent_start", "tool_start", "tool_done", "agent_done"]
    assert events[1]["tool"] == "lookup" and events[1]["hints"] == ["hex 800c42"]
    assert events[2]["ok"] is True and events[2]["rows"] == 3
    assert events[3]["role"] == "aircraft" and events[3]["ok"] is True and events[3]["tool_calls"] == 1
