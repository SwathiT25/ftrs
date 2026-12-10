"""Owner-scoped, bounded reads of saved ADS-B chat history.

The chat endpoint remains responsible for saving conversations through the
existing ``/api/chats`` API. This module only retrieves history for context.
"""
from __future__ import annotations

import json
from typing import Any, Mapping, Sequence


MAX_HISTORY_MESSAGES = 12
MAX_HISTORY_CHARS = 24_000
MAX_MESSAGE_CHARS = 4_000


class SessionLookupError(LookupError):
    """A supplied session id is malformed or not owned by the caller."""


def normalize_history(messages: Any, *, max_messages: int = MAX_HISTORY_MESSAGES,
                      max_chars: int = MAX_HISTORY_CHARS) -> list[dict[str, str]]:
    """Return only bounded user/assistant text messages, preserving newest turns."""
    if isinstance(messages, str):
        try:
            messages = json.loads(messages)
        except (TypeError, ValueError):
            return []
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes)):
        return []

    valid: list[dict[str, str]] = []
    for item in messages:
        if not isinstance(item, Mapping):
            continue
        role = item.get("role")
        content = item.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str):
            continue
        content = content.strip()
        if not content:
            continue
        valid.append({"role": role, "content": content[-MAX_MESSAGE_CHARS:]})

    kept: list[dict[str, str]] = []
    used = 0
    for item in reversed(valid[-max_messages:]):
        remaining = max_chars - used
        if remaining <= 0:
            break
        content = item["content"]
        if len(content) > remaining:
            content = content[-remaining:]
        kept.append({"role": item["role"], "content": content})
        used += len(content)
    return list(reversed(kept))


async def load_session_history(app_pool: Any, session_id: Any, owner: str) -> list[dict[str, str]]:
    """Read an existing session only when both its id and owner match.

    The parameterized query intentionally returns the same not-found result for
    nonexistent and other-owner ids, avoiding an ownership oracle.
    """
    try:
        parsed_id = int(session_id)
    except (TypeError, ValueError, OverflowError):
        raise SessionLookupError("chat session not found") from None
    if parsed_id <= 0 or parsed_id > 9_223_372_036_854_775_807 or app_pool is None:
        raise SessionLookupError("chat session not found")

    async with app_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT messages FROM chat_sessions WHERE id = $1 AND user_id = $2",
            parsed_id,
            owner,
        )
    if not row:
        raise SessionLookupError("chat session not found")
    messages = row.get("messages") if isinstance(row, Mapping) else row["messages"]
    return normalize_history(messages)
