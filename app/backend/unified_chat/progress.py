"""Process-local, owner-scoped turn progress and cancellation registry.

Keyed by ``(owner_id, request_id)``. Holds only a stage name, timestamps, the
running asyncio task and the request budget; never query text, evidence or
exception text. Entries live until 15 minutes after the turn finished. A single
worker is enforced by ``UnifiedConfig``, so process-local state is sufficient;
a restart simply forgets running turns (their DB leases expire on their own).
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any

FINISHED_TTL_SECONDS = 900.0
MAX_ENTRIES = 2000

STAGES = (
    "queued", "understanding", "planning", "searching", "assessing",
    "reasoning", "writing", "saving", "done", "failed", "cancelled",
)
TERMINAL_STAGES = frozenset({"done", "failed", "cancelled"})

_FIXED_LABELS = {
    "queued": "Waiting to start",
    "understanding": "Understanding your question",
    "planning": "Planning searches",
    "assessing": "Checking relevance",
    "reasoning": "Analysing sources",
    "writing": "Writing the answer",
    "saving": "Saving",
    "done": "Done",
    "failed": "Failed",
    "cancelled": "Cancelled",
}
_SEARCH_LABELS = {
    "news": "Searching news",
    "social": "Searching social media",
    "hybrid": "Searching news and social media",
}

_clock = time.monotonic


def label_for(stage: str, mode: str | None) -> str:
    if stage == "searching":
        return _SEARCH_LABELS.get(mode or "", _SEARCH_LABELS["hybrid"])
    return _FIXED_LABELS.get(stage, "Working")


class TurnTracker:
    """Mutable progress/cancel handle for one turn. Thread-safe."""

    def __init__(self, owner_id: str, request_id: str, *, registered: bool = True) -> None:
        self.owner_id = owner_id
        self.request_id = request_id
        self.registered = registered
        self.mode: str | None = None
        self.stage = "queued"
        self.task: Any = None
        self.budget: Any = None
        self.cancel_requested = False
        self._lock = threading.Lock()
        self._started = _clock()
        self._finished: float | None = None
        self._updated_at = datetime.now(timezone.utc)

    @property
    def finished(self) -> bool:
        return self._finished is not None

    def set_stage(self, stage: str, *, mode: str | None = None) -> None:
        if stage not in STAGES:
            raise ValueError("unknown progress stage")
        with self._lock:
            if self._finished is not None:
                return
            if mode is not None:
                self.mode = mode
            self.stage = stage
            self._updated_at = datetime.now(timezone.utc)
            if stage in TERMINAL_STAGES:
                self._finished = _clock()

    def finish(self, stage: str) -> None:
        """Set a terminal stage; a request cancelled by the user reports cancelled."""
        if stage not in TERMINAL_STAGES:
            raise ValueError("finish requires a terminal stage")
        self.set_stage("cancelled" if self.cancel_requested and stage == "failed" else stage)

    def attach_budget(self, budget: Any) -> None:
        self.budget = budget
        if self.cancel_requested:
            budget.cancel()

    def cancel(self) -> bool:
        """Cancel budget then task, once. False when already finished."""
        with self._lock:
            if self._finished is not None:
                return False
            already = self.cancel_requested
            self.cancel_requested = True
            budget, task = self.budget, self.task
        if budget is not None:
            budget.cancel()
        if not already and task is not None and not task.done():
            task.cancel()
        return True

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            end = self._finished if self._finished is not None else _clock()
            return {
                "request_id": self.request_id,
                "stage": self.stage,
                "label": label_for(self.stage, self.mode),
                "elapsed_ms": max(0, int((end - self._started) * 1000)),
                "updated_at": self._updated_at.isoformat(),
            }


class ProgressRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, str], TurnTracker] = {}

    def _purge(self) -> None:
        now = _clock()
        for key, entry in list(self._entries.items()):
            finished = entry._finished
            if finished is not None and now - finished > FINISHED_TTL_SECONDS:
                del self._entries[key]
        if len(self._entries) > MAX_ENTRIES:
            for key in sorted(self._entries, key=lambda k: self._entries[k]._started)[: len(self._entries) - MAX_ENTRIES]:
                if self._entries[key].finished:
                    del self._entries[key]

    def begin(self, owner_id: str, request_id: str) -> TurnTracker:
        """Register a turn. A live duplicate is never clobbered: the duplicate
        gets a detached tracker (its 409/replay must not rewrite the live one)."""
        key = (str(owner_id), str(request_id))
        with self._lock:
            self._purge()
            existing = self._entries.get(key)
            if existing is not None and not existing.finished:
                return TurnTracker(*key, registered=False)
            entry = TurnTracker(*key)
            self._entries[key] = entry
            return entry

    def get(self, owner_id: str, request_id: str) -> TurnTracker | None:
        with self._lock:
            self._purge()
            return self._entries.get((str(owner_id), str(request_id)))

    def running(self, owner_id: str, request_id: str) -> TurnTracker | None:
        entry = self.get(owner_id, request_id)
        return entry if entry is not None and not entry.finished else None

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


registry = ProgressRegistry()


def stage(tracker: TurnTracker | None, name: str, *, mode: str | None = None) -> None:
    """Null-safe stage setter for code paths that may run without a tracker."""
    if tracker is not None:
        tracker.set_stage(name, mode=mode)


__all__ = ["ProgressRegistry", "STAGES", "TurnTracker", "label_for", "registry", "stage"]
