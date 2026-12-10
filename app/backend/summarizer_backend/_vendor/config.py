"""LLM configuration for the summarizer's make_llm_client() call.

Trimmed from Fotress_SNSF's backend/app/config.py -- this service has no
Postgres, embedding, FAISS, or agent-retrieval config to carry, since it
only ever calls make_llm_client() (see app/agents/llm_client.py).

SAFETY: no defaults for credentials or production endpoints, same as the
source file -- a missing or unloaded .env fails loudly via ConfigError
instead of silently connecting to production.
"""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# _vendor/ -> summarizer_backend/ -> backend/. One level deeper than the source
# file (backend/app/config.py) because this copy is vendored a directory further
# down; the .env it reads is still the single backend/.env the whole unified
# process shares.
BASE_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(BASE_DIR / ".env")


class ConfigError(RuntimeError):
    """Raised when a required configuration value is missing or malformed."""


def _require(value, key: str):
    """Fails loudly rather than falling back to a production default."""
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ConfigError(
            f"{key} is not set. Copy backend/.env.template to backend/.env and fill it in - "
            f"this is intentionally not defaulted, so a missing .env can never silently "
            f"connect to production."
        )
    return value


@dataclass(frozen=True)
class LLMConfig:
    """Chat-completion backend for the summarizer's report-writing call."""
    base_url: str = os.environ.get("LLM_BASE_URL", "")
    model: str = os.environ.get("LLM_MODEL", "")
    api_key: str = os.environ.get("LLM_API_KEY", "")
    provider: str = os.environ.get("LLM_PROVIDER", "vllm")  # vllm | openai | anthropic | ollama
    fast_base_url: str = os.environ.get("FAST_LLM_BASE_URL", "")
    fast_model: str = os.environ.get("FAST_LLM_MODEL", "")

    def is_configured(self) -> bool:
        return bool(self.base_url and self.model)

    def require(self) -> tuple[str, str]:
        return _require(self.base_url, "LLM_BASE_URL"), _require(self.model, "LLM_MODEL")

    def require_fast(self) -> tuple[str, str]:
        """Falls back to the main model when FAST_LLM_* is unset."""
        base_url = self.fast_base_url or self.base_url
        model = self.fast_model or self.model
        return _require(base_url, "LLM_BASE_URL"), _require(model, "LLM_MODEL")

    def has_distinct_fast_model(self) -> bool:
        return bool(self.fast_model) and self.fast_model != self.model


LLM = LLMConfig()
