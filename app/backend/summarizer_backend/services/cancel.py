"""Cooperative cancellation for long summarize runs.

``search_and_summarize`` runs in a worker thread (``asyncio.to_thread``), which
cannot be killed. Instead the caller hands it a :class:`CancelToken` and the
service checks it at every natural boundary (between keywords, before each
retrieval / rerank batch / LLM call, before side effects). An in-flight HTTP
call to OpenSearch or the LLM is not interrupted; the run stops at the next
check after it returns.

``RunRegistry`` is process-local: ``{request_id: (owner, token)}``. With several
uvicorn workers a cancel POST could hit a different process than the run; the
deployed container runs one worker (see CLAUDE.md), and the disconnect poller
in the handler works regardless.
"""

from __future__ import annotations

import threading
import time


class SummarizeCancelled(Exception):
    """Raised inside the service when its CancelToken has been set."""


class CancelToken:
    def __init__(self) -> None:
        self._event = threading.Event()
        self.reason: str | None = None

    def cancel(self, reason: str = "cancelled") -> None:
        if not self._event.is_set():
            self.reason = reason
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise SummarizeCancelled(self.reason or "cancelled")


def check(cancel: "CancelToken | None") -> None:
    """No-op for ``None`` so callers without a token are unchanged."""
    if cancel is not None:
        cancel.raise_if_cancelled()


class RunRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._runs: dict[str, tuple[object, CancelToken, float]] = {}

    def register(self, request_id: str, owner: object, token: CancelToken) -> None:
        with self._lock:
            self._runs[request_id] = (owner, token, time.monotonic())

    def cancel(self, request_id: str, owner: object) -> bool:
        """True if a live run owned by ``owner`` was signalled."""
        with self._lock:
            entry = self._runs.get(request_id)
        if entry is None or entry[0] != owner:
            return False
        entry[1].cancel("endpoint")
        return True

    def remove(self, request_id: str, token: CancelToken) -> None:
        with self._lock:
            entry = self._runs.get(request_id)
            if entry is not None and entry[1] is token:
                del self._runs[request_id]

    def __contains__(self, request_id: str) -> bool:
        with self._lock:
            return request_id in self._runs


registry = RunRegistry()
