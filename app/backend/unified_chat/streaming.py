"""Per-request answer stream: the final writer's text chunks and its time to first token.

The router opens one ``AnswerStream`` per turn and binds it with ``bind()`` before the turn task starts, so the
task (and the model-call worker thread, which runs in a copied context; ``llm._BoundedModelExecutor``) sees it
through ``current()``. Only the final answer call streams (``complete_text(stream=True)`` in synthesis); intake,
planning, assessment and reasoning calls never touch it. ``emit`` is called from the worker thread, so the router
passes a thread-safe function. Holds no prompt or evidence, only answer text and timestamps.
"""

from __future__ import annotations

import threading
import time
from contextvars import ContextVar
from typing import Any, Callable

_CURRENT: ContextVar["AnswerStream | None"] = ContextVar("unified_answer_stream", default=None)


class AnswerStream:
    def __init__(self, *, started_at: float | None = None, emit: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.started_at = time.monotonic() if started_at is None else started_at   # request ingress, monotonic
        self._emit = emit
        self._lock = threading.Lock()
        self.writer_started_at: float | None = None
        self.first_token_at: float | None = None

    def writer_started(self) -> None:
        """Called when the final answer call is sent; a retry or second writer call restarts the clock."""
        with self._lock:
            self.writer_started_at = time.monotonic()
            self.first_token_at = None
        self._send({"type": "answer_reset"})

    def delta(self, text: str) -> None:
        if not text:
            return
        first = False
        with self._lock:
            if self.first_token_at is None:
                self.first_token_at = time.monotonic()
                first = True
        if first:
            self._send({"type": "answer_start", **self.timings()})
        self._send({"type": "delta", "text": text})

    def timings(self) -> dict[str, float]:
        """ttft_ms: request ingress -> first answer token (what the user waits); writer_ttft_ms: answer call -> first token."""
        with self._lock:
            first, writer = self.first_token_at, self.writer_started_at
        if first is None:
            return {}
        out = {"ttft_ms": round((first - self.started_at) * 1000, 1)}
        if writer is not None:
            out["writer_ttft_ms"] = round((first - writer) * 1000, 1)
        return out

    def _send(self, event: dict[str, Any]) -> None:
        if self._emit is not None:
            try:
                self._emit(event)
            except Exception:  # noqa: BLE001 - a gone client never fails the turn
                pass


def bind(stream: AnswerStream | None):
    return _CURRENT.set(stream)


def reset(token) -> None:
    _CURRENT.reset(token)


def current() -> AnswerStream | None:
    return _CURRENT.get()
