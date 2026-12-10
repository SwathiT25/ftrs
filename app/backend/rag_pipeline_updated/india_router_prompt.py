"""Versioned India Relevance Router system prompt artifact loader."""

from __future__ import annotations

from pathlib import Path

PROMPT_VERSION = "1.0.0"
_PROMPT_PATH = Path(__file__).with_name("prompts") / "india_router_v1.md"


def load_system_prompt() -> str:
    return _PROMPT_PATH.read_text(encoding="utf-8")
