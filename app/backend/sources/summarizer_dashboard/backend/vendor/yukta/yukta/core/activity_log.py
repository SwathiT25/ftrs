"""
activity_log.py — Cross-session agent activity index.

Records every tool execution across all agents in a process-level in-memory
log. The log is queryable by agent_id, tool name, or outcome so orchestrators
and tests can inspect what happened across a full team run without touching
individual agent state.

Design notes
------------
- Process-global singleton (_GLOBAL_LOG) so any agent, coordinator, or test
  can append/query without passing a reference around.
- Thread-safe: a single RLock guards all mutations and reads.
- No disk I/O in the hot path; callers that want persistence can call export().
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional


@dataclass
class ActivityEntry:
    """A single recorded tool execution."""
    agent_id: str
    tool_name: str
    success: bool
    duration_ms: float
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())
    session_id: Optional[str] = None
    error: Optional[str] = None

    def to_dict(self):
        return {
            "agent_id": self.agent_id,
            "tool_name": self.tool_name,
            "success": self.success,
            "duration_ms": self.duration_ms,
            "timestamp": self.timestamp,
            "session_id": self.session_id,
            "error": self.error,
        }


class ActivityLog:
    """Thread-safe append-only activity log."""

    def __init__(self) -> None:
        self._entries: List[ActivityEntry] = []
        self._lock = threading.RLock()

    def record(
        self,
        agent_id: str,
        tool_name: str,
        success: bool,
        duration_ms: float = 0.0,
        session_id: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        entry = ActivityEntry(
            agent_id=agent_id,
            tool_name=tool_name,
            success=success,
            duration_ms=duration_ms,
            session_id=session_id,
            error=error,
        )
        with self._lock:
            self._entries.append(entry)

    def query(
        self,
        agent_id: Optional[str] = None,
        tool_name: Optional[str] = None,
        success: Optional[bool] = None,
        session_id: Optional[str] = None,
    ) -> List[ActivityEntry]:
        """Return entries matching all non-None filters (AND semantics)."""
        with self._lock:
            result = list(self._entries)
        if agent_id is not None:
            result = [e for e in result if e.agent_id == agent_id]
        if tool_name is not None:
            result = [e for e in result if e.tool_name == tool_name]
        if success is not None:
            result = [e for e in result if e.success == success]
        if session_id is not None:
            result = [e for e in result if e.session_id == session_id]
        return result

    def all(self) -> List[ActivityEntry]:
        with self._lock:
            return list(self._entries)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def export(self) -> List[dict]:
        """Return all entries as plain dicts (for serialisation)."""
        return [e.to_dict() for e in self.all()]


# ── Process-global singleton ──────────────────────────────────────────────────

_GLOBAL_LOG = ActivityLog()


def get_activity_log() -> ActivityLog:
    """Return the process-global ActivityLog instance."""
    return _GLOBAL_LOG


def reset_activity_log() -> None:
    """Clear the global log — intended for tests only."""
    _GLOBAL_LOG.clear()
