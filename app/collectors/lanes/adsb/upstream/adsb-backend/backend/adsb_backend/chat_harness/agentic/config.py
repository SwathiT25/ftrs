"""Isolated configuration for the ADS-B Yukta runtime.

This module deliberately does not import the legacy chat harness or its client
configuration. Environment access is deferred until ``from_env`` is called.
"""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class AgenticConfig:
    base_url: str = "http://10.10.180.241:30004"
    model: str = "gemma-4-26b-a4b-it"
    temperature: float = 0.2
    request_timeout_seconds: float = 500.0
    max_request_workers: int = 4
    max_nested_workers: int = 4
    max_model_requests: int = 1
    max_context_tokens: int = 16_384
    max_tool_result_chars: int = 24_000
    max_payload_chars: int = 48_000
    tracing_enabled: bool = False
    trace_endpoint: str | None = None
    trace_project: str = "fortress-adsb-chat"

    def __post_init__(self) -> None:
        if not self.base_url.strip():
            raise ValueError("base_url must not be empty")
        if not self.model.strip():
            raise ValueError("model must not be empty")
        if self.temperature < 0 or self.temperature > 2:
            raise ValueError("temperature must be between 0 and 2")
        if self.request_timeout_seconds <= 0:
            raise ValueError("request_timeout_seconds must be positive")
        if self.max_request_workers < 1 or self.max_nested_workers < 1 or self.max_model_requests < 1:
            raise ValueError("worker and model request limits must be positive")
        if min(self.max_context_tokens, self.max_tool_result_chars, self.max_payload_chars) < 1:
            raise ValueError("context and payload bounds must be positive")

    @classmethod
    def from_env(cls) -> "AgenticConfig":
        """Load only the Yukta runtime's documented endpoint/model settings."""
        base_url = os.getenv("LLM_BASE") or os.getenv("LLM_BASE_URL") or cls.base_url
        base_url = base_url.rstrip("/")
        if base_url.endswith("/v1"):
            base_url = base_url[:-3]
        return cls(
            base_url=base_url,
            model=os.getenv("LLM_MODEL", cls.model),
            temperature=_float_env("ADSB_YUKTA_TEMPERATURE", cls.temperature),
            request_timeout_seconds=_float_env("ADSB_YUKTA_REQUEST_TIMEOUT_SECONDS", cls.request_timeout_seconds),
            max_request_workers=_int_env("ADSB_YUKTA_REQUEST_WORKERS", cls.max_request_workers),
            max_nested_workers=_int_env("ADSB_YUKTA_NESTED_WORKERS", cls.max_nested_workers),
            max_model_requests=_int_env("ADSB_YUKTA_MODEL_CONCURRENCY", cls.max_model_requests),
            max_context_tokens=_int_env("ADSB_YUKTA_MAX_CONTEXT_TOKENS", cls.max_context_tokens),
            max_tool_result_chars=_int_env("ADSB_YUKTA_MAX_TOOL_RESULT_CHARS", cls.max_tool_result_chars),
            max_payload_chars=_int_env("ADSB_YUKTA_MAX_PAYLOAD_CHARS", cls.max_payload_chars),
            # Follows the platform's Phoenix switch unless set explicitly.
            tracing_enabled=(os.getenv("ADSB_YUKTA_TRACING") or os.getenv("PHOENIX_ENABLED") or "").strip().lower()
            in {"1", "true", "yes", "on"},
            trace_endpoint=(os.getenv("ADSB_YUKTA_TRACE_ENDPOINT") or os.getenv("PHOENIX_ENDPOINT")
                            or os.getenv("RAG_TRACE_ENDPOINT") or None),
            trace_project=os.getenv("ADSB_YUKTA_PHOENIX_PROJECT") or cls.trace_project,
        )


def _float_env(name: str, default: float) -> float:
    value = os.getenv(name)
    return default if value is None else float(value)


def _int_env(name: str, default: int) -> int:
    value = os.getenv(name)
    return default if value is None else int(value)
