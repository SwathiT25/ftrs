"""Versioned prompt loader for the stateless follow-up query resolver."""

from pathlib import Path

PROMPT_VERSION = "2.0.0"
_PROMPT_PATH = Path(__file__).with_name("prompts") / "query_resolver_v2.md"


def load_system_prompt() -> str:
    return _PROMPT_PATH.read_text(encoding="utf-8")
