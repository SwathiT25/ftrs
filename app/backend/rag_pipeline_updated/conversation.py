"""Immutable, session-owned conversation memory contracts.

This module deliberately has no Streamlit, database, cache, or filesystem
dependency.  The UI owns where the resulting ``ConversationMemory`` instance
lives; pipeline objects only receive an immutable snapshot as untrusted query
context. Memory stores structured :class:`~rag_pipeline.memory_capsule.TurnCapsule`
objects, never a full assistant answer.
"""

from __future__ import annotations

from dataclasses import dataclass

from .memory_capsule import TurnCapsule, legacy_fallback_capsule, normalize_capsule_like

DEFAULT_MEMORY_MAX_TURNS = 6
MAX_MEMORY_MAX_TURNS = 12
DEFAULT_MEMORY_TOTAL_CHARS = 24_000
MAX_MEMORY_TOTAL_CHARS = 48_000
# Kept for backward-compatible imports; capsule field bounds now live in
# rag_pipeline.memory_capsule.
MAX_SUBMITTED_QUERY_CHARS = 4_000
MAX_RESOLVED_QUERY_CHARS = 6_000
MAX_ASSISTANT_CONTEXT_CHARS = 12_000
SESSION_MEMORY_KEY = "gdelt_conversation_memory"


@dataclass(frozen=True)
class ConversationTurn:
    """Legacy pre-capsule turn shape, kept only for safe fallback conversion.

    A ``ConversationMemory`` never appends one of these anymore; it exists so a
    turn persisted by an older session (including one surviving a Streamlit
    module reload with a stale class identity) still converts to a bounded,
    valid :class:`TurnCapsule` instead of crashing the session.
    """

    turn_id: str
    submitted_query: str
    resolved_query: str
    assistant_answer: str

    def __post_init__(self) -> None:
        if not isinstance(self.turn_id, str) or not self.turn_id.startswith("T") or not self.turn_id[1:].isdigit() or int(self.turn_id[1:]) < 1:
            raise ValueError("turn_id must be a stable positive T<number> identifier")
        if not isinstance(self.submitted_query, str) or not self.submitted_query.strip():
            raise ValueError("submitted_query must be a non-empty string")
        if not isinstance(self.resolved_query, str) or not self.resolved_query.strip():
            raise ValueError("resolved_query must be a non-empty string")
        if not isinstance(self.assistant_answer, str) or not self.assistant_answer.strip():
            raise ValueError("assistant_answer must be a non-empty string")

    @property
    def context_chars(self) -> int:
        return len(self.submitted_query) + len(self.resolved_query) + len(self.assistant_answer)

    def to_capsule(self) -> TurnCapsule:
        return legacy_fallback_capsule(self)


def _normalize(turns: tuple[object, ...]) -> tuple[TurnCapsule, ...]:
    return tuple(normalize_capsule_like(turn) for turn in turns)


@dataclass(frozen=True)
class ConversationMemory:
    """A bounded snapshot of :class:`TurnCapsule` turns, oldest-first."""

    turns: tuple[TurnCapsule, ...] = ()
    next_turn_number: int = 1
    max_turns: int = DEFAULT_MEMORY_MAX_TURNS
    max_total_chars: int = DEFAULT_MEMORY_TOTAL_CHARS

    def __post_init__(self) -> None:
        if isinstance(self.max_turns, bool) or not isinstance(self.max_turns, int) or not 1 <= self.max_turns <= MAX_MEMORY_MAX_TURNS:
            raise ValueError(f"max_turns must be between 1 and {MAX_MEMORY_MAX_TURNS}")
        if isinstance(self.max_total_chars, bool) or not isinstance(self.max_total_chars, int) or not 1 <= self.max_total_chars <= MAX_MEMORY_TOTAL_CHARS:
            raise ValueError(f"max_total_chars must be between 1 and {MAX_MEMORY_TOTAL_CHARS}")
        if isinstance(self.next_turn_number, bool) or not isinstance(self.next_turn_number, int) or self.next_turn_number < 1:
            raise ValueError("next_turn_number must be a positive integer")
        # Normalize any legacy turn shape (including a stale class identity
        # surviving a module reload) before every other invariant is checked.
        normalized = _normalize(tuple(self.turns))
        if normalized != self.turns:
            object.__setattr__(self, "turns", normalized)
        ids = [turn.turn_id for turn in self.turns]
        if len(ids) != len(set(ids)):
            raise ValueError("turn IDs must be unique")
        numbers = [int(turn_id[1:]) for turn_id in ids]
        if numbers != sorted(numbers):
            raise ValueError("turn IDs must be in stable chronological order")
        if numbers and self.next_turn_number <= numbers[-1]:
            raise ValueError("next_turn_number must exceed every existing turn ID")
        bounded = self._evict(tuple(self.turns), self.max_turns, self.max_total_chars)
        if bounded != self.turns:
            object.__setattr__(self, "turns", bounded)

    @staticmethod
    def _evict(turns: tuple[TurnCapsule, ...], max_turns: int, max_total_chars: int) -> tuple[TurnCapsule, ...]:
        kept = list(turns)
        while kept and (len(kept) > max_turns or sum(turn.context_chars for turn in kept) > max_total_chars):
            kept.pop(0)
        return tuple(kept)

    @property
    def total_context_chars(self) -> int:
        return sum(turn.context_chars for turn in self.turns)

    def rebound(self, *, max_turns: int, max_total_chars: int) -> "ConversationMemory":
        return ConversationMemory(self.turns, self.next_turn_number, max_turns, max_total_chars)

    def append_capsule(self, capsule: TurnCapsule) -> "ConversationMemory":
        if not isinstance(capsule, TurnCapsule):
            raise ValueError("append_capsule requires a TurnCapsule instance")
        expected_turn_id = f"T{self.next_turn_number}"
        if capsule.turn_id != expected_turn_id:
            raise ValueError(f"capsule.turn_id must be {expected_turn_id!r}, got {capsule.turn_id!r}")
        return ConversationMemory(
            self.turns + (capsule,), self.next_turn_number + 1,
            self.max_turns, self.max_total_chars,
        )


def _rehydrate_memory(value: object, *, max_turns: int, max_total_chars: int) -> ConversationMemory:
    """Structurally rebuild a ``ConversationMemory``-shaped object whose class
    identity went stale (e.g. it survived a Streamlit module reload) instead
    of discarding its turns outright."""
    raw_turns = getattr(value, "turns", ())
    try:
        raw_turns = tuple(raw_turns)
    except TypeError:
        raw_turns = ()
    normalized = _normalize(raw_turns)
    highest = max((int(turn.turn_id[1:]) for turn in normalized), default=0)
    next_turn_number = getattr(value, "next_turn_number", None)
    if isinstance(next_turn_number, bool) or not isinstance(next_turn_number, int) or next_turn_number <= highest:
        next_turn_number = highest + 1
    return ConversationMemory(normalized, next_turn_number, max_turns, max_total_chars)


def session_memory(state: dict, *, enabled: bool, max_turns: int, max_total_chars: int) -> ConversationMemory:
    """Read/rebound session-owned memory without importing Streamlit.

    ``state`` is deliberately duck-typed so tests can use a plain dictionary.
    The only caller that persists the returned object is Streamlit UI code.
    """
    if not enabled:
        state.pop(SESSION_MEMORY_KEY, None)
        return ConversationMemory(max_turns=max_turns, max_total_chars=max_total_chars)
    value = state.get(SESSION_MEMORY_KEY)
    if isinstance(value, ConversationMemory):
        memory = value
    elif hasattr(value, "turns"):
        # Capsule-shaped but a stale class identity (module reload survivor):
        # rehydrate its turns rather than silently discarding session history.
        memory = _rehydrate_memory(value, max_turns=max_turns, max_total_chars=max_total_chars)
    else:
        memory = ConversationMemory(max_turns=max_turns, max_total_chars=max_total_chars)
    memory = memory.rebound(max_turns=max_turns, max_total_chars=max_total_chars)
    state[SESSION_MEMORY_KEY] = memory
    return memory


def clear_session_memory(state: dict) -> None:
    state.pop(SESSION_MEMORY_KEY, None)


def remember_capsule(state: dict, *, memory: ConversationMemory, capsule: TurnCapsule) -> ConversationMemory:
    """Explicit UI-boundary mutation for a successfully validated run only."""
    updated = memory.append_capsule(capsule)
    state[SESSION_MEMORY_KEY] = updated
    return updated
