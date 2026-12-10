"""LLM client adapter for Yukta multi-agent framework and inference engines."""

from __future__ import annotations

import logging
from typing import Any, Optional

from ...platform.config import Settings, get_settings

logger = logging.getLogger(__name__)


def build_llm_client(
    backend: Optional[str] = None,
    model_name: Optional[str] = None,
    base_url: Optional[str] = None,
    temperature: Optional[float] = None,
    api_key: Optional[str] = None,
) -> Any:
    """Construct an LLM client using Yukta's LLMClientFactory."""
    settings = get_settings()
    backend_val = backend or settings.llm_backend
    model_name_val = model_name or settings.llm_model_name
    base_url_val = base_url or settings.llm_base_url
    temp_val = temperature if temperature is not None else settings.llm_temperature
    key_val = api_key if api_key is not None else settings.llm_api_key

    from yukta.core.Clients.llmclientfactory import LLMClientFactory, ModelType

    extra: dict[str, Any] = {}
    if key_val:
        extra["api_key"] = key_val

    return LLMClientFactory.create_client(
        ModelType(backend_val),
        model_name=model_name_val,
        base_url=base_url_val,
        temperature=temp_val,
        **extra,
    )

