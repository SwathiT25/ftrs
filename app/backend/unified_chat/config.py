"""Lazily loaded, fail-closed runtime limits for unified chat."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping


def _flag(env: Mapping[str, str], name: str, default: bool = False) -> bool:
    raw = env.get(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean value")


def _positive_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    try:
        value = default if raw is None else int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if value < 1:
        raise ValueError(f"{name} must be positive")
    return value


def _bounded_int(env: Mapping[str, str], name: str, default: int, low: int, high: int) -> int:
    raw = env.get(name)
    try:
        value = default if raw is None else int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return value


@dataclass(frozen=True)
class UnifiedConfig:
    enabled: bool = False
    shadow_enabled: bool = False
    hybrid_enabled: bool = False
    conversation_state_enabled: bool = False
    deadline_seconds: float = 500.0
    finalization_reserve_seconds: float = 0.0
    recent_window_days: int = 90
    memory_max_turns: int = 6
    memory_max_tokens: int = 2000
    memory_max_chars: int = 8000
    max_evidence_tokens: int = 12000
    max_evidence_per_source: int = 32
    max_evidence_total: int = 64
    max_raw_candidates_per_source: int = 1200
    max_model_attempts: int | None = None
    max_model_output_tokens: int | None = None
    max_retrieval_attempts_per_source: int = 3
    active_model_calls: int = 3
    max_queued_model_calls: int = 8
    max_queued_requests: int = 8
    max_queue_wait_seconds: float = 1.0
    io_operations_per_request: int = 2
    deployment_io_operations: int = 4
    worker_count: int = 1
    shared_limiter_enabled: bool = False

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        worker_count: int | None = None,
        shared_limiter_enabled: bool = False,
    ) -> "UnifiedConfig":
        """Read config only when called; no environment is captured at import."""
        env = os.environ if environ is None else environ
        configured_workers = worker_count
        if configured_workers is None:
            configured_workers = _positive_int(
                env,
                "UNIFIED_CHAT_WORKERS",
                _positive_int(env, "WEB_CONCURRENCY", 1),
            )
        if configured_workers > 1 and not shared_limiter_enabled:
            raise ValueError(
                "UNIFIED_CHAT requires one worker until a deployment-wide shared limiter is implemented"
            )

        return cls(
            enabled=_flag(env, "UNIFIED_CHAT_ENABLED"),
            shadow_enabled=_flag(env, "UNIFIED_CHAT_SHADOW_ENABLED"),
            hybrid_enabled=_flag(env, "UNIFIED_CHAT_HYBRID_ENABLED"),
            conversation_state_enabled=_flag(env, "UNIFIED_CHAT_CONVERSATION_STATE_ENABLED"),
            active_model_calls=_bounded_int(env, "UNIFIED_CHAT_ACTIVE_MODEL_CALLS", 3, 1, 8),
            max_queued_model_calls=_bounded_int(env, "UNIFIED_CHAT_MAX_QUEUED_MODEL_CALLS", 8, 0, 64),
            worker_count=configured_workers,
            shared_limiter_enabled=shared_limiter_enabled,
        )
