"""Thread-safe request-local attempt and output budgets."""

from __future__ import annotations

import time
from dataclasses import dataclass
from threading import Event, Lock
from typing import Callable, Literal


class BudgetExceeded(RuntimeError):
    """Raised when a bounded request cannot safely start more work."""


class RequestCancelled(BudgetExceeded):
    """Raised once the client disconnected or cancelled; no new work may start."""


@dataclass(frozen=True)
class ModelCallReservation:
    attempt_number: int
    max_tokens: int
    finalization: bool


class RequestBudget:
    """Counters and a monotonic deadline shared by all request stages.

    Call ``reserve_model_call`` immediately before each actual HTTP attempt;
    retries must reserve again. No network/client lock is held by this class.
    """

    def __init__(
        self,
        deadline: float | None = None,
        *,
        timeout_seconds: float = 500.0,
        reserve_seconds: float = 0.0,
        max_model_attempts: int | None = None,
        max_output_tokens: int | None = None,
        max_retrieval_attempts_per_source: int = 3,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if timeout_seconds <= 0 or reserve_seconds < 0 or reserve_seconds >= timeout_seconds:
            raise ValueError("timeout must be positive and reserve must be in [0, timeout)")
        if (any(limit is not None and limit < 1 for limit in (max_model_attempts, max_output_tokens))
                or max_retrieval_attempts_per_source < 1):
            raise ValueError("attempt and token limits must be positive")
        self._monotonic = monotonic
        self.deadline = deadline if deadline is not None else monotonic() + timeout_seconds
        self.reserve_seconds = reserve_seconds
        self.max_model_attempts = max_model_attempts
        self.max_output_tokens = max_output_tokens
        self.max_retrieval_attempts_per_source = max_retrieval_attempts_per_source
        self._lock = Lock()
        self._cancelled = Event()
        self._model_attempts = 0
        self._reserved_output_tokens = 0
        self._retrieval_attempts: dict[str, int] = {"news": 0, "social": 0}

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, self.deadline - self._monotonic())

    @property
    def model_attempts(self) -> int:
        with self._lock:
            return self._model_attempts

    @property
    def reserved_output_tokens(self) -> int:
        with self._lock:
            return self._reserved_output_tokens

    @property
    def retrieval_attempts(self) -> dict[str, int]:
        with self._lock:
            return dict(self._retrieval_attempts)

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def cancel(self) -> None:
        """Idempotent, thread-safe: every later reservation/time check raises.

        Calls already inside an HTTP request cannot be interrupted; they finish
        and their results are discarded.
        """
        self._cancelled.set()

    def ensure_time(self, *, finalization: bool = False) -> None:
        if self._cancelled.is_set():
            raise RequestCancelled("request was cancelled")
        remaining = self.remaining_seconds
        if remaining <= 0 or (not finalization and remaining <= self.reserve_seconds):
            raise BudgetExceeded("request deadline or finalization reserve reached")

    def reserve_model_call(
        self, max_tokens: int, *, finalization: bool = False
    ) -> ModelCallReservation:
        if max_tokens < 1:
            raise ValueError("max_tokens must be positive")
        self.ensure_time(finalization=finalization)
        with self._lock:
            if self.max_model_attempts is not None and self._model_attempts >= self.max_model_attempts:
                raise BudgetExceeded("model attempt limit reached")
            if self.max_output_tokens is not None and self._reserved_output_tokens + max_tokens > self.max_output_tokens:
                raise BudgetExceeded("model output-token budget reached")
            self._model_attempts += 1
            self._reserved_output_tokens += max_tokens
            return ModelCallReservation(
                attempt_number=self._model_attempts,
                max_tokens=max_tokens,
                finalization=finalization,
            )

    def reserve_retrieval_attempt(self, source: Literal["news", "social"]) -> int:
        self.ensure_time()
        with self._lock:
            attempts = self._retrieval_attempts[source]
            if attempts >= self.max_retrieval_attempts_per_source:
                raise BudgetExceeded(f"{source} retrieval attempt limit reached")
            attempts += 1
            self._retrieval_attempts[source] = attempts
            return attempts
