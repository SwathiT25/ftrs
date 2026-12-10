"""
run_registry.py — Team run registry for observability and resume.

Records every team run (start, end, status, rounds, final answer) in a
process-global in-memory registry. Orchestrators write records; callers
can inspect or replay from the registry.

Design
------
- Process-global singleton (_GLOBAL_REGISTRY) — zero config for basic use.
- Thread-safe via RLock.
- Each record has a unique run_id so callers can retrieve or compare runs.
- Status strings mirror LeaderCoordinator return reasons for easy filtering.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional


@dataclass
class TeamRunRecord:
    """Immutable snapshot of a single team run."""
    run_id: str
    team_id: str
    task: str
    status: str              # "running" | "success" | "failed" | "budget_exhausted" | "max_rounds_exceeded"
    started_at: str          # ISO-8601
    ended_at: Optional[str] = None
    rounds: int = 0
    final_answer: str = ""
    error: Optional[str] = None
    tokens_spent: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)

    def is_complete(self) -> bool:
        return self.ended_at is not None

    def duration_seconds(self) -> Optional[float]:
        if not self.ended_at:
            return None
        try:
            from datetime import datetime as _dt
            start = _dt.fromisoformat(self.started_at)
            end = _dt.fromisoformat(self.ended_at)
            return (end - start).total_seconds()
        except Exception:
            return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "team_id": self.team_id,
            "task": self.task,
            "status": self.status,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "rounds": self.rounds,
            "final_answer": self.final_answer,
            "error": self.error,
            "tokens_spent": self.tokens_spent,
            "metadata": self.metadata,
        }


class RunRegistry:
    """Thread-safe in-memory registry of team run records."""

    def __init__(self) -> None:
        self._records: Dict[str, TeamRunRecord] = {}
        self._lock = threading.RLock()

    def start_run(self, team_id: str, task: str, run_id: Optional[str] = None) -> str:
        """
        Register a new run as 'running'. Returns the run_id.
        Call finish_run() when the run completes.
        """
        rid = run_id or uuid.uuid4().hex[:12]
        record = TeamRunRecord(
            run_id=rid,
            team_id=team_id,
            task=task,
            status="running",
            started_at=datetime.now().isoformat(),
        )
        with self._lock:
            self._records[rid] = record
        return rid

    def finish_run(
        self,
        run_id: str,
        status: str,
        rounds: int = 0,
        final_answer: str = "",
        error: Optional[str] = None,
        tokens_spent: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Update an existing run record with completion details."""
        with self._lock:
            record = self._records.get(run_id)
            if record is None:
                return
            record.ended_at = datetime.now().isoformat()
            record.status = status
            record.rounds = rounds
            record.final_answer = final_answer
            record.error = error
            record.tokens_spent = tokens_spent
            if metadata:
                record.metadata.update(metadata)

    def get(self, run_id: str) -> Optional[TeamRunRecord]:
        with self._lock:
            return self._records.get(run_id)

    def all(self) -> List[TeamRunRecord]:
        with self._lock:
            return list(self._records.values())

    def query(
        self,
        team_id: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[TeamRunRecord]:
        with self._lock:
            result = list(self._records.values())
        if team_id is not None:
            result = [r for r in result if r.team_id == team_id]
        if status is not None:
            result = [r for r in result if r.status == status]
        return result

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._records)

    def export(self) -> List[Dict[str, Any]]:
        return [r.to_dict() for r in self.all()]


# ── Process-global singleton ──────────────────────────────────────────────────

_GLOBAL_REGISTRY = RunRegistry()


def get_run_registry() -> RunRegistry:
    """Return the process-global RunRegistry instance."""
    return _GLOBAL_REGISTRY


def reset_run_registry() -> None:
    """Clear the global registry — intended for tests only."""
    _GLOBAL_REGISTRY.clear()
