"""Bounded synchronous-I/O scheduler used by unified source adapters."""

from __future__ import annotations

import asyncio
import contextvars
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable


class SchedulerCapacityError(RuntimeError):
    """The deployment's bounded worker and waiting capacity is exhausted."""


@dataclass
class _RequestGate:
    semaphore: threading.BoundedSemaphore
    users: int = 0
    inflight: int = 0


class BoundedIOScheduler:
    """Bound active leaves and queued submissions; workers never wait on children.

    Threads cannot be safely killed. A timed-out/cancelled coroutine therefore
    leaves its permits attached to the concurrent Future until the real worker
    completes. This also makes cleanup independent of the event loop's lifetime.
    """

    def __init__(self, *, max_workers: int = 4, max_per_request: int = 2,
                 max_queued: int = 8, thread_name_prefix: str = "unified-io") -> None:
        if min(max_workers, max_per_request) < 1 or max_queued < 0:
            raise ValueError("invalid scheduler capacity")
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix=thread_name_prefix)
        self._deployment = threading.BoundedSemaphore(max_workers)
        self._max_per_request = max_per_request
        self._max_queued = max_queued
        self._queued = 0
        self._lock = threading.Lock()
        self._gates: dict[str, _RequestGate] = {}
        self._closed = False

    def _gate_for(self, request_id: str) -> _RequestGate:
        with self._lock:
            gate = self._gates.get(request_id)
            if gate is None:
                gate = _RequestGate(threading.BoundedSemaphore(self._request_limit))
                self._gates[request_id] = gate
            gate.users += 1
            return gate

    @property
    def _request_limit(self) -> int:
        return self._max_per_request

    def _cleanup_gate(self, request_id: str, gate: _RequestGate) -> None:
        with self._lock:
            if gate.users == 0 and gate.inflight == 0 and self._gates.get(request_id) is gate:
                del self._gates[request_id]

    def _release_user(self, request_id: str, gate: _RequestGate) -> None:
        with self._lock:
            gate.users -= 1
        self._cleanup_gate(request_id, gate)

    async def _acquire_deployment(self, deadline: float) -> None:
        if self._deployment.acquire(blocking=False):
            return
        with self._lock:
            if self._queued >= self._max_queued:
                raise SchedulerCapacityError("deployment scheduler queue is full")
            self._queued += 1
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                if self._deployment.acquire(blocking=False):
                    return
                await asyncio.sleep(min(0.005, remaining))
        finally:
            with self._lock:
                self._queued -= 1

    async def run_leaf(self, request_id: str, fn: Callable[..., Any], *args: Any,
                       timeout_s: float, **kwargs: Any) -> Any:
        if timeout_s <= 0:
            raise asyncio.TimeoutError
        deadline = time.monotonic() + timeout_s
        gate = self._gate_for(request_id)
        deployment_acquired = False
        request_acquired = False
        handed_to_worker = False
        released = False
        future: Future[Any] | None = None

        def release_worker() -> None:
            nonlocal released
            with self._lock:
                if released:
                    return
                released = True
                gate.inflight -= 1
            gate.semaphore.release()
            self._deployment.release()
            self._cleanup_gate(request_id, gate)

        try:
            with self._lock:
                if self._closed:
                    raise RuntimeError("scheduler is shut down")
            while not gate.semaphore.acquire(blocking=False):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                await asyncio.sleep(min(0.005, remaining))
            request_acquired = True
            await self._acquire_deployment(deadline)
            deployment_acquired = True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise asyncio.TimeoutError

            caller_context = contextvars.copy_context()
            with self._lock:
                gate.inflight += 1
            try:
                future = self._executor.submit(caller_context.run, fn, *args, **kwargs)
            except BaseException:
                with self._lock:
                    gate.inflight -= 1
                raise
            handed_to_worker = True

            # Done callback is deliberately on the concurrent Future, not its
            # asyncio wrapper: it fires even after asyncio.run() closes the loop.
            def on_done(done: Future[Any]) -> None:
                try:
                    done.exception()  # retrieve worker errors when caller timed out
                except BaseException:
                    pass
                release_worker()

            future.add_done_callback(on_done)
            while not future.done():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                await asyncio.sleep(min(0.005, remaining))
            return future.result()
        finally:
            if not handed_to_worker:
                if request_acquired:
                    gate.semaphore.release()
                if deployment_acquired:
                    self._deployment.release()
            self._release_user(request_id, gate)

    def shutdown(self, *, wait: bool = True) -> None:
        with self._lock:
            self._closed = True
        self._executor.shutdown(wait=wait, cancel_futures=False)


_DEFAULT_SCHEDULER: BoundedIOScheduler | None = None
_DEFAULT_LOCK = threading.Lock()


def get_default_scheduler() -> BoundedIOScheduler:
    global _DEFAULT_SCHEDULER
    with _DEFAULT_LOCK:
        if _DEFAULT_SCHEDULER is None:
            _DEFAULT_SCHEDULER = BoundedIOScheduler()
        return _DEFAULT_SCHEDULER
