"""Bounded, deterministic in-memory turn-capsule selection.

Runs before the query-context resolver. Selection uses a hybrid score: 50%
BGE-M3 cosine similarity, 25% entity/topic overlap, 15% keyword overlap, 10%
recency. Anaphora, ordinals, and explicit ``T<number>`` references force
inclusion of the referenced turn(s); an explicit reference to an unknown turn
id is rejected. Embedding exceptions or a malformed batch response fail open
to a deterministic entity/keyword/recency-only selection and never fail the
query.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, replace
from typing import Protocol, Sequence

from .memory_capsule import TurnCapsule, normalize_capsule_like

DEFAULT_TOP_K = 3
MAX_SELECTION_CONTEXT_CHARS = 6_000
# This is comfortably above the JSON envelope for a minimally populated
# capsule, while still allowing callers to exercise a deliberately tight cap.
# Smaller public budgets cannot represent resolver context truthfully.
MIN_SELECTION_CONTEXT_CHARS = 512

_EMBEDDING_WEIGHT = 0.50
_OVERLAP_WEIGHT = 0.25
_KEYWORD_WEIGHT = 0.15
_RECENCY_WEIGHT = 0.10
_FALLBACK_TOTAL = _OVERLAP_WEIGHT + _KEYWORD_WEIGHT + _RECENCY_WEIGHT
_FALLBACK_OVERLAP_WEIGHT = _OVERLAP_WEIGHT / _FALLBACK_TOTAL
_FALLBACK_KEYWORD_WEIGHT = _KEYWORD_WEIGHT / _FALLBACK_TOTAL
_FALLBACK_RECENCY_WEIGHT = _RECENCY_WEIGHT / _FALLBACK_TOTAL

_TURN_ID = re.compile(r"\bT([1-9]\d*)\b")
_WORD = re.compile(r"[A-Za-z0-9]+")
_ANAPHORA_ORDINAL = frozenset({
    "it", "its", "that", "this", "they", "them", "those", "these", "he", "she", "him", "her",
    "first", "second", "third", "fourth", "fifth", "last", "latter", "former", "previous",
    "prior", "earlier", "above", "aforementioned", "same",
})


class MemorySelectionError(ValueError):
    """The submitted query referenced an unknown turn id."""


class CapsuleEmbedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


@dataclass(frozen=True)
class MemorySelection:
    query: str
    capsules: tuple[TurnCapsule, ...]
    selected_turn_ids: tuple[str, ...]
    forced_turn_ids: tuple[str, ...]
    context_chars: int
    degraded: bool
    degradation_reason: str | None = None

    @staticmethod
    def empty(query: str) -> "MemorySelection":
        return MemorySelection(
            query=query, capsules=(), selected_turn_ids=(), forced_turn_ids=(),
            context_chars=0, degraded=False, degradation_reason=None,
        )


def _tokens(text: str) -> set[str]:
    return {match.group(0).casefold() for match in _WORD.finditer(text)}


def _jaccard(a: set[str], b: set[str]) -> float:
    union = a | b
    if not union:
        return 0.0
    return len(a & b) / len(union)


def extract_explicit_turn_ids(query: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(f"T{match.group(1)}" for match in _TURN_ID.finditer(query)))


def _has_anaphora_or_ordinal(query: str) -> bool:
    return bool(_tokens(query) & _ANAPHORA_ORDINAL)


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _valid_vector(vector: object, dim: int | None) -> bool:
    if not isinstance(vector, list) or not vector:
        return False
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in vector):
        return False
    if not all(math.isfinite(float(value)) for value in vector):
        return False
    return dim is None or len(vector) == dim


def _embed_batch(embedder, query: str, capsules: Sequence[TurnCapsule]) -> tuple[list[list[float]] | None, str | None]:
    """Exactly one batch embedding request for [query] + every capsule text."""
    if embedder is None:
        return None, "embedding_unavailable"
    texts = [query] + [capsule.capsule_text() or capsule.resolved_query for capsule in capsules]
    try:
        vectors = embedder.embed(texts)
    except Exception:  # noqa: BLE001 - any embedding fault fails open, never raises
        return None, "embedding_request_failed"
    if not isinstance(vectors, list) or len(vectors) != len(texts):
        return None, "embedding_shape_invalid"
    dim = len(vectors[0]) if isinstance(vectors[0], list) and vectors[0] else None
    if dim is None or any(not _valid_vector(vector, dim) for vector in vectors):
        return None, "embedding_shape_invalid"
    return vectors, None


_COMPACTABLE_LIST_FIELDS = ("follow_up_hooks", "query_intent", "entities")
_COMPACTABLE_TEXT_FIELDS = ("resolved_query", "submitted_query", "topic")
_ORDINAL_WORDS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4,
    "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
}


def _payload_chars(capsules: Sequence[TurnCapsule]) -> int:
    """Actual size of the compact JSON payload the resolver receives -- the
    real quantity the hard cap bounds, not any single capsule's field-sum."""
    return len(json.dumps([c.untrusted_context() for c in capsules], ensure_ascii=False, sort_keys=True))


def _fits(candidate: TurnCapsule, already: list[TurnCapsule], max_chars: int) -> bool:
    return _payload_chars(already + [candidate]) <= max_chars


def _ordinal_prefix_to_preserve(query: str, *, kinds: tuple[str, ...], item_count: int) -> int:
    """Return the ordinal prefix needed to retain the query's identity.

    The resolver numbers answer-outline items and source references from their
    stored order.  Retaining an ordinal item therefore also requires retaining
    every preceding item; otherwise the old second item becomes the first.
    """
    tokens = _tokens(query)
    if not any(kind in tokens or f"{kind}s" in tokens for kind in kinds):
        return 0
    if "last" in tokens:
        return item_count
    return max((ordinal for word, ordinal in _ORDINAL_WORDS.items() if word in tokens), default=0)


def _compact_capsule_to_fit(
    candidate: TurnCapsule, already: list[TurnCapsule], max_chars: int, *, query: str,
) -> TurnCapsule:
    """Deterministically shrink a forced capsule until it fits the remaining
    budget, instead of dropping it or letting the payload exceed the cap.

    Shrinks low-value list fields, then redundant submitted/resolved query
    prose.  Only after that does it trim answer/source lists, retaining the
    ordinal prefix requested by ``query`` so e.g. "second point" and "second
    source" keep their exact second item and its original ordinal.
    """
    current = candidate
    if _fits(current, already, max_chars):
        return current
    for field_name in _COMPACTABLE_LIST_FIELDS:
        values = getattr(current, field_name)
        while values and not _fits(current, already, max_chars):
            values = values[:-1]
            current = replace(current, **{field_name: values})
    guard = 0
    while not _fits(current, already, max_chars) and guard < 40:
        guard += 1
        lengths = {name: len(getattr(current, name)) for name in _COMPACTABLE_TEXT_FIELDS}
        largest = max(lengths, key=lengths.get)
        if lengths[largest] <= 1:
            break
        text = getattr(current, largest)
        current = replace(current, **{largest: text[: max(1, len(text) * 2 // 3)]})
    protected_outline = _ordinal_prefix_to_preserve(
        query, kinds=("point", "item"), item_count=len(current.answer_outline),
    )
    protected_anchors = _ordinal_prefix_to_preserve(
        query, kinds=("source", "article"), item_count=len(current.citation_anchors),
    )
    protected_dimensions = _ordinal_prefix_to_preserve(
        query, kinds=("branch", "branches", "dimension"), item_count=len(current.dimensions),
    )
    for field_name, protected_count in (
        ("dimensions", protected_dimensions),
        ("answer_outline", protected_outline),
        ("citation_anchors", protected_anchors),
    ):
        values = getattr(current, field_name)
        while len(values) > protected_count and not _fits(current, already, max_chars):
            values = values[:-1]
            current = replace(current, **{field_name: values})
    return current


def _minimal_capsule(candidate: TurnCapsule) -> TurnCapsule:
    """Smallest valid resolver representation for reservation calculations."""
    return replace(
        candidate, submitted_query="q", resolved_query="q", as_of="", topic="",
        entities=(), query_intent=(), dimensions=(), answer_outline=(),
        follow_up_hooks=(), citation_anchors=(),
    )


def select(
    query: str,
    capsules: Sequence[TurnCapsule],
    *,
    embedder: CapsuleEmbedder | None = None,
    top_k: int = DEFAULT_TOP_K,
    max_context_chars: int = MAX_SELECTION_CONTEXT_CHARS,
) -> MemorySelection:
    """Select a bounded, ordered subset of ``capsules`` as resolver context."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    if not capsules:
        return MemorySelection.empty(query)
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        raise ValueError("top_k must be a positive integer")
    if (
        isinstance(max_context_chars, bool)
        or not isinstance(max_context_chars, int)
        or max_context_chars < MIN_SELECTION_CONTEXT_CHARS
    ):
        raise ValueError(
            f"max_context_chars must be an integer >= {MIN_SELECTION_CONTEXT_CHARS}"
        )

    by_id = {capsule.turn_id: capsule for capsule in capsules}
    if len(by_id) != len(capsules):
        raise ValueError("capsules must have unique turn_ids")

    explicit_ids = extract_explicit_turn_ids(query)
    unknown = sorted({turn_id for turn_id in explicit_ids if turn_id not in by_id})
    if unknown:
        raise MemorySelectionError(f"query references unknown turn id(s): {unknown}")

    forced_ids = list(dict.fromkeys(explicit_ids))
    if not forced_ids and _has_anaphora_or_ordinal(query):
        forced_ids.append(capsules[-1].turn_id)

    vectors, degradation_reason = _embed_batch(embedder, query, capsules)
    degraded = vectors is None

    query_tokens = _tokens(query)
    n = len(capsules)
    scored: list[tuple[float, int, str]] = []
    for index, capsule in enumerate(capsules):
        overlap_tokens = _tokens(" ".join((*capsule.entities, capsule.topic, *capsule.dimensions)))
        overlap_score = _jaccard(query_tokens, overlap_tokens)
        keyword_tokens = _tokens(" ".join((capsule.submitted_query, capsule.resolved_query, *capsule.answer_outline)))
        keyword_score = _jaccard(query_tokens, keyword_tokens)
        recency_score = index / (n - 1) if n > 1 else 1.0
        if degraded:
            total = (
                _FALLBACK_OVERLAP_WEIGHT * overlap_score
                + _FALLBACK_KEYWORD_WEIGHT * keyword_score
                + _FALLBACK_RECENCY_WEIGHT * recency_score
            )
        else:
            embedding_score = max(0.0, _cosine(vectors[0], vectors[index + 1]))
            total = (
                _EMBEDDING_WEIGHT * embedding_score
                + _OVERLAP_WEIGHT * overlap_score
                + _KEYWORD_WEIGHT * keyword_score
                + _RECENCY_WEIGHT * recency_score
            )
        scored.append((total, index, capsule.turn_id))

    # Deterministic order: highest score first; ties break by recency (a
    # higher original index is more recent), then by turn_id.
    ranked = sorted(scored, key=lambda item: (-item[0], -item[1], item[2]))

    selected_ids: list[str] = []
    for turn_id in forced_ids:
        if turn_id not in selected_ids:
            selected_ids.append(turn_id)
    for _total, _index, turn_id in ranked:
        if len(selected_ids) >= top_k:
            break
        if turn_id not in selected_ids:
            selected_ids.append(turn_id)

    # Enforce the hard cap against the actual serialized resolver payload, in
    # ``selected_ids`` order (forced references first). A forced reference
    # that alone would exceed the remaining budget is compacted deterministically
    # so it is never silently dropped and the payload never exceeds the cap; a
    # non-forced candidate that doesn't fit is simply skipped.
    bounded: list[TurnCapsule] = []
    for selected_index, turn_id in enumerate(selected_ids):
        candidate = by_id[turn_id]
        future_forced_ids = [
            later_id for later_id in selected_ids[selected_index + 1:]
            if later_id in forced_ids
        ]
        # Forced IDs are processed first.  Reserve each later forced turn's
        # minimum valid JSON representation so an earlier oversized turn
        # cannot consume the entire context budget and starve it.
        reserved_forced_chars = sum(
            _payload_chars([_minimal_capsule(by_id[later_id])])
            for later_id in future_forced_ids
        )
        candidate_budget = max_context_chars - reserved_forced_chars
        if _fits(candidate, bounded, candidate_budget if turn_id in forced_ids else max_context_chars):
            bounded.append(candidate)
            continue
        if turn_id in forced_ids:
            compacted = _compact_capsule_to_fit(
                candidate, bounded, candidate_budget, query=query,
            )
            # Never append an over-budget capsule.  An explicit forced turn
            # that cannot be represented even after safe compaction is a
            # caller-visible bounded-context error, not a silent cap breach.
            if not _fits(compacted, bounded, candidate_budget) or not _fits(compacted, bounded, max_context_chars):
                raise MemorySelectionError(
                    f"forced turn {turn_id} cannot fit max_context_chars={max_context_chars}"
                )
            bounded.append(compacted)
        # non-forced candidates that don't fit are skipped, not compacted.

    bounded_by_id = {capsule.turn_id: capsule for capsule in bounded}
    # Chronological order for a readable resolver transcript, using the
    # (possibly compacted) bounded instances -- never the original oversized
    # ones, or the cap could be exceeded again after reordering.
    chronological = tuple(bounded_by_id[capsule.turn_id] for capsule in capsules if capsule.turn_id in bounded_by_id)
    return MemorySelection(
        query=query,
        capsules=chronological,
        selected_turn_ids=tuple(capsule.turn_id for capsule in chronological),
        forced_turn_ids=tuple(forced_ids),
        context_chars=_payload_chars(chronological),
        degraded=degraded,
        degradation_reason=degradation_reason if degraded else None,
    )


def normalize_to_capsules(memory: object) -> tuple[TurnCapsule, ...]:
    """Accept ``ConversationMemory``, a bare sequence of turns, or ``None``.

    Any item lacking structured capsule fields (a legacy ``ConversationTurn``,
    including one surviving a Streamlit module reload with a stale class
    identity) is converted through :func:`legacy_fallback_capsule`.
    """
    if memory is None:
        return ()
    turns = getattr(memory, "turns", memory)
    try:
        items = tuple(turns)
    except TypeError as exc:
        raise ValueError("memory must be iterable or expose a .turns sequence") from exc
    return tuple(normalize_capsule_like(item) for item in items)


def select_from_memory(
    query: str,
    memory: object,
    *,
    embedder: CapsuleEmbedder | None = None,
    top_k: int = DEFAULT_TOP_K,
    max_context_chars: int = MAX_SELECTION_CONTEXT_CHARS,
) -> MemorySelection:
    """Normalize ``memory`` to capsules, then run bounded hybrid selection."""
    capsules = normalize_to_capsules(memory)
    if not capsules:
        return MemorySelection.empty(query)
    return select(query, capsules, embedder=embedder, top_k=top_k, max_context_chars=max_context_chars)
