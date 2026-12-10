"""One-attempt, schema-validated Yukta calls for unified chat.

Yukta's generic ``Agent.run`` loop can continue incomplete generations and its
OpenAI-compatible client retries transient HTTP errors by default. Unified chat
uses a fresh, tools-free basic agent and a direct single-turn completion instead.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from contextvars import copy_context
import inspect
import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, TypeVar

from pydantic import BaseModel, ValidationError

from . import streaming as _streaming
from .budgets import BudgetExceeded, RequestBudget
from .config import UnifiedConfig
from .tracing import (
    set_current_span_attributes, set_io, span, traced_llm_generate,
)

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class TextCompletion(BaseModel):
    """Transport result for unstructured answers, not a model JSON schema."""
    answer_markdown: str
    truncated: bool = False

MAX_PROMPT_CHARS = 64_000
MAX_RESPONSE_CHARS = 100_000


class UnifiedLLMError(RuntimeError):
    """Base error for a bounded unified-chat model call."""


class UnifiedLLMDisabled(UnifiedLLMError):
    """Raised when the unified-chat feature flag is off."""


class UnifiedLLMOverloaded(UnifiedLLMError):
    """Raised when the bounded model-call executor has no admission slot."""


class UnifiedLLMOutputError(UnifiedLLMError):
    """Raised when a response is truncated or fails the requested schema."""


@dataclass(frozen=True)
class YuktaModelConfig:
    base_url: str
    model: str
    connect_timeout_s: float = 4.0
    read_timeout_s: float = 500.0
    default_max_tokens: int = 768

    def __post_init__(self) -> None:
        if not self.base_url.strip() or not self.model.strip():
            raise ValueError("Yukta model endpoint and model must be configured")
        if self.connect_timeout_s <= 0 or self.read_timeout_s <= 0:
            raise ValueError("Yukta model timeouts must be positive")
        if self.default_max_tokens < 1:
            raise ValueError("default_max_tokens must be positive")


def _normalize_base_url(value: str) -> str:
    normalized = value.strip().rstrip("/")
    return normalized[:-3] if normalized.endswith("/v1") else normalized


def load_yukta_model_config() -> YuktaModelConfig:
    """Resolve News model settings first, then Social, without reading secrets.

    Imports happen only when a live call is about to be made. The News
    ``AppConfig`` deliberately contains no API keys; Social's API key is never
    accessed here.
    """
    try:
        from news_backend.services.env_config import app_config_from_env

        news = app_config_from_env()
        endpoint = news.llm_endpoint
        model = news.llm_model
        if endpoint and model:
            return YuktaModelConfig(_normalize_base_url(endpoint), model)
    except (ImportError, AttributeError, ValueError):
        logger.debug("News model configuration unavailable; checking Social config")

    try:
        from social_media_service.modules.social.application.config import LLM

        endpoint, model = LLM.require()
        return YuktaModelConfig(_normalize_base_url(endpoint), model)
    except (ImportError, AttributeError, ValueError) as exc:
        raise UnifiedLLMError(
            "Unified chat has no usable News or Social model configuration"
        ) from exc


class _BoundedModelExecutor:
    """Finite active+queued capacity; slots live until worker completion."""

    def __init__(self, *, workers: int = 1, queued: int = 8) -> None:
        if workers < 1 or queued < 0:
            raise ValueError("model executor workers must be positive and queued nonnegative")
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="unified-chat-llm"
        )
        self._slots = threading.BoundedSemaphore(workers + queued)

    def submit(
        self, fn: Callable[..., T], *args: Any
    ) -> tuple[concurrent.futures.Future[T], threading.Event]:
        if not self._slots.acquire(blocking=False):
            raise UnifiedLLMOverloaded("unified model-call capacity is full")
        started = threading.Event()
        context = copy_context()

        def run() -> T:
            started.set()
            return context.run(fn, *args)

        try:
            future = self._executor.submit(run)
        except BaseException:
            self._slots.release()
            raise
        future.add_done_callback(lambda _done: self._slots.release())
        return future, started


_default_executor: _BoundedModelExecutor | None = None
_default_executor_lock = threading.Lock()


def _get_default_executor(config: UnifiedConfig) -> _BoundedModelExecutor:
    global _default_executor
    with _default_executor_lock:
        if _default_executor is None:
            _default_executor = _BoundedModelExecutor(
                workers=config.active_model_calls,
                queued=config.max_queued_model_calls,
            )
        return _default_executor


def _schema_json(schema: type[BaseModel]) -> str:
    if hasattr(schema, "model_json_schema"):
        value = schema.model_json_schema()
    else:  # pragma: no cover - retained for compatible Pydantic v1 callers
        value = schema.schema()
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _parse_output(raw: str, schema: type[T]) -> T:
    if not isinstance(raw, str) or not raw.strip():
        raise UnifiedLLMOutputError("model returned an empty structured response")
    if len(raw) > MAX_RESPONSE_CHARS:
        raise UnifiedLLMOutputError("model response exceeded the configured size bound")
    if schema is TextCompletion:
        # Accept plain prose, with lenient compatibility for older JSON-style
        # responses. No answer schema/citation gate or repair call.
        try:
            legacy = json.loads(raw)
            if isinstance(legacy, dict) and isinstance(legacy.get("answer_markdown"), str):
                raw = legacy["answer_markdown"]
        except (ValueError, TypeError):
            pass
        return TextCompletion(answer_markdown=raw)
    try:
        # Do not strip fences, extract substrings, or accept trailing prose.
        if hasattr(schema, "model_validate_json"):
            return schema.model_validate_json(raw, strict=True)
        return schema.parse_raw(raw)  # pragma: no cover - Pydantic v1 compatibility
    except (ValidationError, ValueError, TypeError) as exc:
        if isinstance(exc, ValidationError):
            logger.info(
                "Unified schema rejected: schema=%s fields=%s",
                schema.__name__,
                [(item.get("loc"), item.get("type")) for item in exc.errors(include_input=False)[:12]],
            )
        raise UnifiedLLMOutputError(
            f"model response did not satisfy {schema.__name__}"
        ) from exc


def _without_auto_continuation(client_class: type) -> type:
    """Single-attempt generation with an explicit, Yukta-identical LLM span.

    The deployed ``trace_yukta`` decorator uses ``functools.wraps``. Require that
    wrapper chain and unwrap it explicitly (the wrapper only adds tracing, so the
    raw method is the one-turn implementation); the LLM span is then recreated
    here with Yukta's own extractors so Phoenix shows the same
    ``VLLMClient.generate`` span the Social pipeline emits. If the runtime
    changes the supported shape, fail closed.
    """
    decorated_generate = getattr(client_class, "generate", None)
    if not callable(decorated_generate) or not callable(
        getattr(decorated_generate, "__wrapped__", None)
    ):
        raise UnifiedLLMError("safe unwrapped Yukta generation method is unavailable")
    try:
        raw_generate = inspect.unwrap(decorated_generate)
    except (ValueError, TypeError) as exc:
        raise UnifiedLLMError("could not safely unwrap Yukta generation method") from exc
    if not callable(raw_generate) or raw_generate is decorated_generate:
        raise UnifiedLLMError("safe unwrapped Yukta generation method is unavailable")

    class NoAutoContinuationClient(client_class):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.unified_output_truncated = False

        def generate(self, *args: Any, **kwargs: Any) -> Any:
            # Raw Yukta call (one HTTP attempt, no continuation) inside our own
            # LLM span; the span is filled from the unmodified response.
            response = traced_llm_generate(
                self, args, kwargs, lambda: raw_generate(self, *args, **kwargs),
            )
            self.unified_output_truncated = bool(response.is_incomplete())
            if self.unified_output_truncated:
                response.finish_reason = "stop"
                response.incomplete = False
            return response

    return NoAutoContinuationClient


def _tap_stream(response: Any, answer_stream: "_streaming.AnswerStream") -> None:
    """Pass each streamed chunk's text to ``answer_stream`` on its way to Yukta's own SSE parser
    (``_extract_stream_content`` reads ``response.iter_lines``), which still accumulates the full answer."""
    inner = getattr(response, "iter_lines", None)
    if not callable(inner):
        return

    def iter_lines(*args: Any, **kwargs: Any):
        for line in inner(*args, **kwargs):
            raw = line if isinstance(line, bytes) else str(line).encode()
            # Only "data: " lines go on to Yukta: its parser compares a non-data bytes line against a str
            # prefix and raises TypeError (seen live: vLLM SSE comment/event lines), and it uses nothing else.
            if not raw.startswith(b"data: "):
                continue
            try:
                payload = raw[6:].strip()
                if payload != b"[DONE]":
                    choices = json.loads(payload).get("choices") or []
                    piece = (choices[0].get("delta") or {}).get("content") if choices else None
                    if isinstance(piece, str) and piece:
                        answer_stream.delta(piece)
            except (ValueError, AttributeError, UnicodeDecodeError, IndexError):
                pass
            yield raw

    response.iter_lines = iter_lines


class UnifiedYuktaLLM:
    """Async structured-output port backed by one direct Yukta completion.

    ``offline_call`` is an injection seam for deterministic tests. It receives
    the rendered prompt and output cap and returns raw JSON; no Yukta client,
    network access, or live benchmark is involved.
    """

    def __init__(
        self,
        *,
        config: UnifiedConfig | None = None,
        model_config: YuktaModelConfig | None = None,
        executor: _BoundedModelExecutor | None = None,
        offline_call: Callable[[str, int], str] | None = None,
    ) -> None:
        self.config = config if config is not None else UnifiedConfig.from_env()
        self._model_config = model_config
        self._executor = executor if executor is not None else _get_default_executor(self.config)
        self._offline_call = offline_call

    async def complete_text(self, prompt, *, budget, max_tokens=1000, finalization=True, stream=False):
        """``stream=True`` (the final answer only) streams from the model into the request's AnswerStream
        (streaming.py) when one is bound; without one it is an ordinary call."""
        return await self.complete_json(
            prompt, TextCompletion, budget=budget,
            max_tokens=max_tokens, finalization=finalization, stream=stream,
        )

    async def complete_json(
        self,
        prompt: str,
        schema: type[T],
        *,
        budget: RequestBudget,
        max_tokens: int | None = None,
        finalization: bool = False,
        stream: bool = False,
    ) -> T:
        """Generate and strictly validate one JSON object without retrying."""
        if not self.config.enabled:
            raise UnifiedLLMDisabled("unified chat is disabled")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt must be a non-empty string")
        if len(prompt) > MAX_PROMPT_CHARS:
            raise ValueError("prompt exceeded the configured size bound")
        if not isinstance(schema, type) or not issubclass(schema, BaseModel):
            raise TypeError("schema must be a Pydantic model class")
        if max_tokens is not None and (
            isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1
        ):
            raise ValueError("max_tokens must be a positive integer")

        output_cap = max_tokens if max_tokens is not None else 768
        if self.config.max_model_output_tokens is not None:
            output_cap = min(self.config.max_model_output_tokens, output_cap)
        if output_cap < 1:
            raise ValueError("max_tokens must be positive")
        budget.ensure_time(finalization=finalization)

        attempts_before = budget.model_attempts
        tokens_before = budget.reserved_output_tokens
        result: T | None = None
        span_name = "unified_chat.llm.complete_text" if schema is TextCompletion else "unified_chat.llm.complete_json"
        with span(
            span_name, {"stage": "llm", "llm.schema": schema.__name__, "llm.max_tokens": output_cap},
            kind="CHAIN",
        ) as call_span:
            set_io(call_span, input=prompt)
            try:
                future, started = self._executor.submit(
                    self._complete_sync,
                    prompt,
                    schema,
                    output_cap,
                    budget,
                    finalization,
                    stream and schema is TextCompletion,
                )
                future.add_done_callback(self._consume_future_result)
                result = await self._wait_for_future(
                    future, started, budget, finalization
                )
            except BaseException as exc:
                set_current_span_attributes({
                    "status": "error",
                    "model_attempts": budget.model_attempts - attempts_before,
                    "token_count": budget.reserved_output_tokens - tokens_before,
                })
                raise
            else:
                set_current_span_attributes({
                    "status": "ok",
                    "model_attempts": budget.model_attempts - attempts_before,
                    "token_count": budget.reserved_output_tokens - tokens_before,
                })
                set_io(call_span, output=(
                    result.answer_markdown if isinstance(result, TextCompletion) else result
                ))
        assert result is not None
        return result

    @staticmethod
    async def _wait_for_future(
        future: concurrent.futures.Future[T],
        started: threading.Event,
        budget: RequestBudget,
        finalization: bool,
    ) -> T:
        usable_at_submit = budget.remaining_seconds - (
            0.0 if finalization else budget.reserve_seconds
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, usable_at_submit)
        try:
            # Poll the concurrent future instead of wrapping it in an asyncio
            # Future: that preserves cancellation semantics across event loops.
            # Queue and HTTP work share one absolute usable-deadline budget.
            while not future.done():
                usable_now = budget.remaining_seconds - (
                    0.0 if finalization else budget.reserve_seconds
                )
                time_left = min(deadline - loop.time(), usable_now)
                if time_left <= 0:
                    if not started.is_set():
                        future.cancel()
                    raise BudgetExceeded(
                        "request deadline expired waiting for or running model call"
                    )
                await asyncio.sleep(min(0.01, time_left))
            if future.cancelled():
                raise BudgetExceeded("model call was cancelled before it started")
            return future.result()
        except asyncio.CancelledError:
            # The worker remains alive; its budget reservation and executor
            # slot remain consumed until the actual blocking request completes.
            if not started.is_set():
                future.cancel()
            raise

    @staticmethod
    def _consume_future_result(future: concurrent.futures.Future[Any]) -> None:
        try:
            if not future.cancelled():
                future.exception()
        except (asyncio.CancelledError, Exception):
            pass

    def _complete_sync(
        self,
        prompt: str,
        schema: type[T],
        max_tokens: int,
        budget: RequestBudget,
        finalization: bool,
        stream: bool = False,
    ) -> T:
        budget.ensure_time(finalization=finalization)
        # Runs in the executor's copied context, so the request's AnswerStream is visible here.
        answer_stream = _streaming.current() if stream else None
        if answer_stream is not None:
            answer_stream.writer_started()
        if self._offline_call is not None:
            reservation = budget.reserve_model_call(
                max_tokens, finalization=finalization
            )
            del reservation
            raw = self._offline_call(prompt, max_tokens)
            if answer_stream is not None:
                answer_stream.delta(raw)
            return _parse_output(raw, schema)

        model_config = self._model_config or load_yukta_model_config()
        remaining = budget.remaining_seconds
        usable_remaining = remaining - (0.0 if finalization else budget.reserve_seconds)
        if usable_remaining <= 0:
            raise BudgetExceeded("request deadline reserve reached before model call")
        connect_timeout = min(model_config.connect_timeout_s, max(0.05, usable_remaining / 3))
        read_timeout = min(
            model_config.read_timeout_s,
            max(0.05, usable_remaining - connect_timeout),
        )

        try:
            from yukta import AgentConfig, SystemPrompt, create_agent
            from yukta.core.Clients.vllm_client import VLLMClient
            from yukta.tools.tools_pro import ToolProcessor
        except ImportError as exc:  # pragma: no cover - deployed runtime only
            raise UnifiedLLMError("Yukta runtime is unavailable") from exc

        client_class = _without_auto_continuation(VLLMClient)
        client = client_class(
            model_name=model_config.model,
            base_url=_normalize_base_url(model_config.base_url),
            temperature=0.0,
            max_tokens=max_tokens,
            timeout=(connect_timeout, read_timeout),
            connect_timeout=connect_timeout,
            max_retries=0,
        )

        # Count at requests.Session.post, the actual transport boundary. The
        # deployed Yukta wrapper retries around this call; max_retries=0 keeps
        # the one logical generation to exactly one HTTP attempt.
        original_post = client._session.post

        def reserve_then_post(url: str, *args: Any, **kwargs: Any) -> Any:
            budget.ensure_time(finalization=finalization)
            latest_remaining = budget.remaining_seconds - (
                0.0 if finalization else budget.reserve_seconds
            )
            if latest_remaining <= 0:
                raise BudgetExceeded(
                    "request deadline reserve reached before model HTTP attempt"
                )
            latest_connect = min(
                model_config.connect_timeout_s, max(0.05, latest_remaining / 3)
            )
            latest_read = min(
                model_config.read_timeout_s,
                max(0.05, latest_remaining - latest_connect),
            )
            kwargs["timeout"] = (latest_connect, latest_read)
            budget.reserve_model_call(max_tokens, finalization=finalization)
            if answer_stream is not None and isinstance(kwargs.get("json"), dict):
                # Yukta pops "stream" from the generation params and only passes it to requests
                # (HTTP-level streaming): the payload itself never asks vLLM to stream. Ask here.
                kwargs["json"] = {**kwargs["json"], "stream": True}
            response = original_post(url, *args, **kwargs)
            if answer_stream is not None:
                _tap_stream(response, answer_stream)
            return response

        client._session.post = reserve_then_post
        text_mode = schema is TextCompletion
        system_text = "Write the user-facing answer in normal Markdown, not JSON." if text_mode else (
            "Return exactly one JSON object and no markdown or surrounding prose. "
            "The object must satisfy this JSON Schema: " + _schema_json(schema)
        )
        try:
            # VLLMClient construction is network-free. With persistence off,
            # Agent initialization skips chat/context-window setup, which
            # otherwise calls get_context_window()/get_model_info(); it also
            # prevents chat/run-state writes.
            agent = create_agent(
                name="unified-chat-structured-call",
                system_prompt=SystemPrompt("unified-chat-structured-call", system_text),
                tools_processor=ToolProcessor(),
                config=AgentConfig(
                    verbose=False,
                    auto_save_chat=False,
                    auto_save_chat_history=False,
                    max_iter=1,
                    timeout=max(1, int(read_timeout)),
                ),
                llm_client=client,
                permission_level="basic",
            )

            # Yukta's one-turn shape, intentionally not Agent.run(): that loop
            # can make up to three continuation calls after truncation.
            agent.messages = []
            agent._initialize_conversation()
            agent.messages.append({"role": "user", "content": prompt})
            response = client.generate(
                messages=agent.messages,
                tools=None,
                **({} if text_mode else {"response_format": {"type": "json_object"}}),
                **({"stream": True} if answer_stream is not None else {}),
                max_tokens=max_tokens,
            )
        except (BudgetExceeded, UnifiedLLMError):
            raise
        except Exception as exc:  # noqa: BLE001 - do not expose transport payloads
            logger.warning("unified model request failed (%s)", type(exc).__name__)
            raise UnifiedLLMError("unified model request failed") from exc
        finally:
            client._session.close()

        if client.unified_output_truncated and not text_mode:
            raise UnifiedLLMOutputError("model response was truncated")
        if getattr(response, "tool_calls", None):
            raise UnifiedLLMOutputError("tools are not accepted for structured calls")
        result = _parse_output(response.content or "", schema)
        if text_mode:
            result.truncated = client.unified_output_truncated
        return result
