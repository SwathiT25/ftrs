"""Shared LLM client construction for both flows (Flow 1's and Flow 2's LLMConfig
have identical fields/env vars, so one build_llm_client() serves both)."""
from __future__ import annotations

from typing import Optional

from yukta.core.Clients.base_client import BaseLLMClient
from yukta.core.Clients.llmclientfactory import LLMClientFactory, ModelType

from geoint.modules.assistant.infrastructure.config import LLMConfig


def build_llm_client(llm_config: LLMConfig, temperature: Optional[float] = None) -> BaseLLMClient:
    extra = {}
    if llm_config.api_key:
        extra["api_key"] = llm_config.api_key
    return LLMClientFactory.create_client(
        ModelType(llm_config.backend),
        model_name=llm_config.model_name,
        base_url=llm_config.base_url,
        temperature=temperature if temperature is not None else llm_config.temperature,
        **extra,
    )
