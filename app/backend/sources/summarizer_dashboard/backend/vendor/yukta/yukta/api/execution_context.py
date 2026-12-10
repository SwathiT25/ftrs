"""
execution_context.py — Per-agent scoped execution context.

Each agent in a team can optionally run with its own isolated working directory,
environment variable overrides, and resource limits.  The ``ExecutionContext``
object is created from an ``ExecutionContextConfig`` and provides a context
manager that temporarily applies the scope (cwd, env) for the duration of the
agent's turn.

Design
------
- ``ExecutionContextConfig`` is a plain dataclass attached to ``AgentData.metadata``
  (key ``"exec_ctx"``) or constructed programmatically.
- ``ExecutionContext.scope()`` is a context manager. For cwd it uses
  ``os.chdir`` guarded by a try/finally restore; for env vars it patches
  ``os.environ`` and restores on exit. Both are thread-safe (per-thread cwd
  changes are not supported by the OS, but a best-effort lock is acquired so
  concurrent scopes don't interleave on the same process).
- ``AgentData`` metadata key ``"exec_ctx"`` stores a dict that can be
  deserialised into ``ExecutionContextConfig`` via ``from_dict()``.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
from dataclasses import dataclass, field
from typing import Dict, Generator, Optional

logger = logging.getLogger("yukta.execution_context")

# Process-wide lock so concurrent agent turns don't interleave cwd changes.
_CWD_LOCK = threading.Lock()


@dataclass
class ExecutionContextConfig:
    """
    Declarative configuration for an agent's execution scope.

    Attributes:
        working_dir:    Absolute (or relative) path to use as cwd during
                        the agent's turn. ``None`` means inherit from the
                        calling process.
        env_overrides:  Environment variable overrides applied for the
                        duration of the scope. Values set here are merged
                        on top of the current ``os.environ``; keys whose
                        value is ``None`` are *deleted* from the env.
        timeout_seconds: Soft wall-clock limit for the agent's turn.
                         Currently stored for downstream enforcement; not
                         enforced by ExecutionContext itself.
        max_memory_mb:  Soft memory ceiling (MB). Stored for downstream
                        enforcement only.
    """
    working_dir: Optional[str] = None
    env_overrides: Dict[str, Optional[str]] = field(default_factory=dict)
    timeout_seconds: Optional[float] = None
    max_memory_mb: Optional[int] = None

    @classmethod
    def from_dict(cls, data: dict) -> "ExecutionContextConfig":
        return cls(
            working_dir=data.get("working_dir"),
            env_overrides=data.get("env_overrides", {}),
            timeout_seconds=data.get("timeout_seconds"),
            max_memory_mb=data.get("max_memory_mb"),
        )

    def to_dict(self) -> dict:
        return {
            "working_dir": self.working_dir,
            "env_overrides": self.env_overrides,
            "timeout_seconds": self.timeout_seconds,
            "max_memory_mb": self.max_memory_mb,
        }


class ExecutionContext:
    """
    Applies a scoped execution environment for a single agent turn.

    Usage::

        cfg = ExecutionContextConfig(working_dir="/tmp/agent_a", env_overrides={"DEBUG": "1"})
        ctx = ExecutionContext(agent_id="agent_a", config=cfg)
        with ctx.scope():
            # cwd is /tmp/agent_a, os.environ["DEBUG"] == "1"
            run_agent(agent, prompt)
    """

    def __init__(self, agent_id: str, config: ExecutionContextConfig) -> None:
        self.agent_id = agent_id
        self.config = config

    @contextlib.contextmanager
    def scope(self) -> Generator[None, None, None]:
        """Context manager that applies cwd + env scoping for this agent."""
        cwd_changed = False
        original_cwd: Optional[str] = None
        env_snapshot: Dict[str, Optional[str]] = {}

        acquired = _CWD_LOCK.acquire(timeout=5.0)
        if not acquired:
            logger.warning(
                "ExecutionContext[%s]: could not acquire cwd lock — running without scope",
                self.agent_id,
            )
            yield
            return

        try:
            # Apply working_dir
            if self.config.working_dir:
                try:
                    original_cwd = os.getcwd()
                    os.chdir(self.config.working_dir)
                    cwd_changed = True
                    logger.debug(
                        "ExecutionContext[%s]: cwd → %s", self.agent_id, self.config.working_dir
                    )
                except OSError as exc:
                    logger.error(
                        "ExecutionContext[%s]: chdir to %r failed: %s",
                        self.agent_id, self.config.working_dir, exc,
                    )

            # Apply env overrides
            for key, value in self.config.env_overrides.items():
                env_snapshot[key] = os.environ.get(key)  # may be None (absent)
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

            yield

        finally:
            # Restore env
            for key, old_value in env_snapshot.items():
                if old_value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old_value

            # Restore cwd
            if cwd_changed and original_cwd:
                try:
                    os.chdir(original_cwd)
                except OSError as exc:
                    logger.error(
                        "ExecutionContext[%s]: could not restore cwd to %r: %s",
                        self.agent_id, original_cwd, exc,
                    )

            _CWD_LOCK.release()


def get_execution_context(agent_id: str, agent_metadata: dict) -> Optional[ExecutionContext]:
    """
    Build an ExecutionContext from metadata stored under key ``"exec_ctx"``.

    Returns ``None`` if no ``exec_ctx`` key is present.
    """
    raw = agent_metadata.get("exec_ctx")
    if raw is None:
        return None
    if isinstance(raw, ExecutionContextConfig):
        return ExecutionContext(agent_id=agent_id, config=raw)
    if isinstance(raw, dict):
        return ExecutionContext(agent_id=agent_id, config=ExecutionContextConfig.from_dict(raw))
    logger.warning("ExecutionContext[%s]: unexpected exec_ctx type %s — ignoring", agent_id, type(raw))
    return None


__all__ = ["ExecutionContextConfig", "ExecutionContext", "get_execution_context"]
