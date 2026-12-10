"""
runtime_orchestrator.py — Push-Based Signal Sources for Yukta agents.

``RuntimeOrchestrator`` maintains an asyncio event loop in a background thread
and exposes a thread-safe signal queue.  External producers push named signals
(with optional payloads) onto the queue; registered handlers are invoked
asynchronously as each signal arrives.

Design
------
- ``Signal`` dataclass: name, payload, source agent_id, timestamp.
- ``RuntimeOrchestrator``:
  - Starts an asyncio event loop in a daemon thread on ``start()``.
  - ``push(signal)`` enqueues from any thread; the loop drains the queue
    and calls matching handlers.
  - Handlers are registered per signal name (``register_handler``).
  - ``stop()`` drains remaining signals, cancels the loop, and joins the
    thread (with timeout).
  - Used as a context manager (``async with`` not required — plain ``with``).
- Thread-safety: the queue is ``asyncio.Queue`` accessed via
  ``loop.call_soon_threadsafe``; handler dispatch is on the loop thread only.
- No agent is imported — this layer is signal-routing only; callers wire
  handlers to actual agent/team invocations as needed.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Coroutine, Dict, List, Optional, Union

logger = logging.getLogger("yukta.runtime_orchestrator")

Handler = Union[
    Callable[["Signal"], None],
    Callable[["Signal"], Coroutine[Any, Any, None]],
]


# ── Signal dataclass ──────────────────────────────────────────────────────────

@dataclass
class Signal:
    """A named event pushed onto the RuntimeOrchestrator queue."""
    name: str
    payload: Any = None
    source: Optional[str] = None          # agent_id of the producer
    signal_id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "signal_id": self.signal_id,
            "name": self.name,
            "payload": self.payload,
            "source": self.source,
            "timestamp": self.timestamp,
        }


# ── RuntimeOrchestrator ───────────────────────────────────────────────────────

class RuntimeOrchestrator:
    """
    Push-based signal router with an asyncio event loop in a background thread.

    Usage::

        orch = RuntimeOrchestrator()
        orch.register_handler("task_ready", my_handler)
        orch.start()
        orch.push(Signal(name="task_ready", payload={"task": "do X"}))
        orch.stop()

    Or as a context manager::

        with RuntimeOrchestrator() as orch:
            orch.register_handler("ping", lambda s: print(s))
            orch.push(Signal(name="ping"))
    """

    def __init__(self, max_queue_size: int = 0) -> None:
        """
        Args:
            max_queue_size: Maximum number of queued signals (0 = unlimited).
        """
        self._max_queue_size = max_queue_size
        self._handlers: Dict[str, List[Handler]] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._queue: Optional[asyncio.Queue] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._running = False
        self._processed: List[Signal] = []   # for testing / introspection
        self._lock = threading.Lock()

    # ── Registration ─────────────────────────────────────────────────────────

    def register_handler(self, signal_name: str, handler: Handler) -> None:
        """
        Register *handler* for signals named *signal_name*.

        Multiple handlers can be registered per name; they are called in
        registration order.  Handlers may be sync or async callables.
        """
        with self._lock:
            self._handlers.setdefault(signal_name, []).append(handler)

    def unregister_handler(self, signal_name: str, handler: Handler) -> bool:
        """Remove a previously registered handler. Returns True if found."""
        with self._lock:
            handlers = self._handlers.get(signal_name, [])
            try:
                handlers.remove(handler)
                return True
            except ValueError:
                return False

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def start(self) -> None:
        """Start the background asyncio loop thread."""
        if self._running:
            raise RuntimeError("RuntimeOrchestrator is already running")

        self._loop = asyncio.new_event_loop()
        self._queue = asyncio.Queue(maxsize=self._max_queue_size)
        self._stop_event = asyncio.Event()

        self._thread = threading.Thread(
            target=self._run_loop,
            name="RuntimeOrchestrator",
            daemon=True,
        )
        self._thread.start()
        self._running = True
        logger.info("RuntimeOrchestrator started")

    def stop(self, timeout: float = 5.0) -> None:
        """
        Signal the loop to stop and wait for it to drain and exit.

        Any signals already in the queue when ``stop()`` is called are
        processed before the loop terminates.
        """
        if not self._running:
            return

        self._running = False
        if self._loop and self._stop_event:
            self._loop.call_soon_threadsafe(self._stop_event.set)

        if self._thread:
            self._thread.join(timeout=timeout)
            if self._thread.is_alive():
                logger.warning("RuntimeOrchestrator thread did not exit within %.1fs", timeout)

        logger.info("RuntimeOrchestrator stopped")

    def __enter__(self) -> "RuntimeOrchestrator":
        self.start()
        return self

    def __exit__(self, *_) -> None:
        self.stop()

    # ── Signal pushing ────────────────────────────────────────────────────────

    def push(self, signal: Signal) -> None:
        """
        Enqueue *signal* from any thread.

        Safe to call before or after the loop starts; if the loop is not
        running a warning is logged and the signal is dropped.
        """
        if not self._loop or not self._queue:
            logger.warning("RuntimeOrchestrator.push() called before start() — signal dropped: %s", signal.name)
            return
        self._loop.call_soon_threadsafe(self._queue.put_nowait, signal)

    def push_many(self, signals: List[Signal]) -> None:
        """Convenience method to enqueue multiple signals at once."""
        for sig in signals:
            self.push(sig)

    # ── Introspection ─────────────────────────────────────────────────────────

    @property
    def processed(self) -> List[Signal]:
        """Return a snapshot of all signals processed so far."""
        with self._lock:
            return list(self._processed)

    def processed_count(self) -> int:
        with self._lock:
            return len(self._processed)

    # ── Internal asyncio loop ─────────────────────────────────────────────────

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._drain_loop())
        finally:
            self._loop.close()

    async def _drain_loop(self) -> None:
        """Consume signals from the queue until the stop event is set."""
        stop = self._stop_event
        queue = self._queue

        while True:
            if stop.is_set() and queue.empty():
                break
            try:
                signal = queue.get_nowait()
            except asyncio.QueueEmpty:
                if stop.is_set():
                    break
                await asyncio.sleep(0.01)
                continue

            await self._dispatch(signal)
            queue.task_done()

    async def _dispatch(self, signal: Signal) -> None:
        """Invoke all handlers registered for signal.name."""
        with self._lock:
            handlers = list(self._handlers.get(signal.name, []))
            self._processed.append(signal)

        if not handlers:
            logger.debug("RuntimeOrchestrator: no handlers for signal '%s'", signal.name)
            return

        for handler in handlers:
            try:
                result = handler(signal)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as exc:
                logger.error(
                    "RuntimeOrchestrator: handler %r raised for signal '%s': %s",
                    handler, signal.name, exc,
                )


__all__ = ["Signal", "RuntimeOrchestrator"]
