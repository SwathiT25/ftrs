"""Small deterministic dialogue-only memory selection for unified chat."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any

from .contracts import ChatMode
from .conversation_state import strip_internal_state


_MODE_SOURCES = {
    "news": {"news"},
    "social": {"social"},
    "hybrid": {"news", "social"},
}
CLARIFICATION_MAX_CHARS = 500
TOPIC_MAX_ITEMS = 8
TOPIC_MAX_CHARS = 120


def _mode_name(value: Any) -> str:
    return value.value if isinstance(value, ChatMode) else str(value)


def _clean_topics(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    topics: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            text = " ".join(item.split())[:TOPIC_MAX_CHARS]
            if text not in topics:
                topics.append(text)
        if len(topics) >= TOPIC_MAX_ITEMS:
            break
    return topics


def select_memory(
    turns: Sequence[Mapping[str, Any]],
    mode: ChatMode | str,
    maxturns: int = 6,
    maxchars: int = 8000,
    allowed_modes: Collection[ChatMode | str] | None = None,
) -> list[dict[str, Any]]:
    """Select successful dialogue references from any currently entitled mode.

    The UI shows one continuous thread across news/social/hybrid, so a turn is
    admitted when its mode is in ``allowed_modes`` (default: only the selected
    mode). Memory holds the user's own questions, the resolved standalone
    question, a bounded clarifying question the assistant asked (turns that
    ended ``clarification_required`` are stored ``complete``) and up to eight
    short topic strings of the previous answer; never answer prose or source
    facts. A resolved-question capsule must be marked source-admissible and its
    authorized sources must be a subset of the union of sources of the allowed
    modes. Turns must come from an owner-checked store, chronologically.
    """
    if maxturns < 0 or maxchars < 0:
        raise ValueError("memory caps must be non-negative")
    selected_mode = _mode_name(mode)
    if selected_mode not in _MODE_SOURCES:
        raise ValueError("mode must be news, social, or hybrid")
    modes = {selected_mode} if allowed_modes is None else {_mode_name(m) for m in allowed_modes}
    modes &= set(_MODE_SOURCES)
    allowed_sources: set[str] = set().union(*(_MODE_SOURCES[m] for m in modes)) if modes else set()

    eligible: list[dict[str, Any]] = []
    for turn in turns:
        if not isinstance(turn, Mapping):
            continue
        if _mode_name(turn.get("mode")) not in modes:
            continue
        response = turn.get("response_json")
        response = strip_internal_state(response) if isinstance(response, Mapping) else {}
        statuses = [value for value in (turn.get("status"), response.get("status")) if value is not None]
        normalized_statuses = [value.strip().lower() for value in statuses if isinstance(value, str)]
        if not statuses or len(normalized_statuses) != len(statuses):
            continue
        clarification = False
        if set(normalized_statuses) == {"complete", "clarification_required"}:
            clarification = True
        elif (
            any(value not in {"complete", "partial"} for value in normalized_statuses)
            or len(set(normalized_statuses)) != 1
        ):
            continue
        if turn.get("success") is False:
            continue
        message = turn.get("submitted_query", turn.get("user_message"))
        if not isinstance(message, str) or not message.strip():
            continue
        item: dict[str, Any] = {
            "turn_id": str(turn.get("turn_id") or turn.get("id") or ""),
            "submitted_query": message.strip(),
        }
        capsule = response.get("resolved_question")
        if isinstance(capsule, Mapping):
            capsule_sources = capsule.get("authorized_sources")
            query = capsule.get("query")
            capsule_mode = capsule.get("mode")
            if (
                capsule.get("kind") == "resolved_question"
                and capsule.get("source_admissible") is True
                and (capsule_mode is None or _mode_name(capsule_mode) in modes)
                and isinstance(capsule_sources, (list, tuple, set))
                and bool(capsule_sources)
                and all(isinstance(source, str) for source in capsule_sources)
                and set(capsule_sources).issubset(allowed_sources)
                and isinstance(query, str)
                and query.strip()
            ):
                item["resolved_question"] = query.strip()
                topics = _clean_topics(response.get("dialogue_topics"))
                if topics:
                    item["dialogue_topics"] = topics
        if clarification:
            asked = response.get("assistant_clarification", turn.get("assistant_clarification"))
            if not isinstance(asked, str) or not asked.strip():
                asked = response.get("answer_markdown")
            if isinstance(asked, str) and asked.strip():
                item["assistant_clarification"] = asked.strip()[:CLARIFICATION_MAX_CHARS]
        eligible.append(item)

    if maxturns == 0 or maxchars == 0:
        return []
    eligible = eligible[-maxturns:]
    remaining = maxchars
    bounded_reversed: list[dict[str, Any]] = []
    for source_item in reversed(eligible):
        if remaining <= 0:
            break
        item = dict(source_item)
        resolved = item.pop("resolved_question", None)
        clarification_text = item.pop("assistant_clarification", None)
        topics = item.pop("dialogue_topics", None)
        # The character cap covers all serialized dialogue text (question,
        # capsule, clarification, topics); IDs and keys are fixed metadata.
        query = item["submitted_query"][:remaining]
        left = remaining - len(query)
        if not query:
            continue
        item["submitted_query"] = query
        if isinstance(resolved, str) and len(resolved) <= left:
            item["resolved_question"] = resolved
            left -= len(resolved)
        if isinstance(clarification_text, str) and clarification_text and len(clarification_text) <= left:
            item["assistant_clarification"] = clarification_text
            left -= len(clarification_text)
        if topics:
            kept: list[str] = []
            for topic in topics:
                if len(topic) > left:
                    break
                kept.append(topic)
                left -= len(topic)
            if kept:
                item["dialogue_topics"] = kept
        bounded_reversed.append(item)
        remaining = left
    return list(reversed(bounded_reversed))


__all__ = ["select_memory"]
