from __future__ import annotations

from typing import Any, Iterable, Protocol

from ...platform.errors import DeliveryError
from ...runner.ledger import Ledger
from ...runner.retry import retry_call


class Sink(Protocol):
    """One owner endpoint. `send(batch)` must be idempotent by `unit_key` on the owner's side as well."""
    def send(self, units: "list[dict[str, Any]]") -> None: ...


class Deliverer:
    """Idempotent, retried, dead-lettering delivery of units to a Sink.

    A unit is {"key": <deterministic id>, "payload": {...}}. Units already delivered (ledger) are skipped, so re-running a window
    never doubles rows. A unit whose batch keeps failing is moved to the dead-letter list instead of being lost.
    """
    def __init__(self, feed: str, ledger: Ledger, sink: Sink, run_id: int, attempts: int = 5, base: float = 2.0, cap: float = 900.0, sleep=None):
        self.feed, self.ledger, self.sink, self.run_id = feed, ledger, sink, run_id
        self.attempts, self.base, self.cap = attempts, base, cap
        self._sleep = sleep

    def deliver(self, units: Iterable[dict[str, Any]], batch_size: int = 200, progress: "Any" = None) -> "tuple[int, int, int]":
        """Returns (delivered, skipped_already_delivered, dead_lettered)."""
        fresh, skipped = [], 0
        for u in units:
            if self.ledger.is_delivered(self.feed, u["key"]):
                skipped += 1
            else:
                fresh.append(u)
        delivered = dead = 0
        for i in range(0, len(fresh), batch_size):
            batch = fresh[i:i + batch_size]
            kw = {} if self._sleep is None else {"sleep": self._sleep}
            try:
                retry_call(lambda b=batch: self.sink.send(b), self.attempts, self.base, self.cap, retry_on=(DeliveryError, OSError), **kw)
            except (DeliveryError, OSError) as exc:
                for u in batch:
                    self.ledger.dead_letter(self.feed, u["key"], u["payload"], str(exc), self.attempts)
                dead += len(batch)
                continue
            for u in batch:
                self.ledger.mark_delivered(self.feed, u["key"], self.run_id)
            delivered += len(batch)
            if progress:
                progress(delivered + dead, len(fresh))
        return delivered, skipped, dead
