"""Immutable, structured turn capsules for session memory.

A capsule is derived once, deterministically, from a fully validated
``QueryPlan`` / ``CitedAnswer`` / ``EvidencePack`` triple after a successful
run. There is no new LLM call and no change to the final-synthesis schema.
Capsules never carry the full assistant answer text; they are untrusted
*intent context* for a later query-resolution step, never evidence, and
never a citation source.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .contracts import QueryPlan
    from .reasoning import CitedAnswer
    from .retrieval import EvidencePack

_TURN_ID = re.compile(r"T[1-9]\d*\Z")

MAX_SUBMITTED_QUERY_CHARS = 4_000
MAX_RESOLVED_QUERY_CHARS = 6_000
MAX_AS_OF_CHARS = 40
MAX_TOPIC_CHARS = 200
MAX_ENTITIES = 12
MAX_ENTITY_CHARS = 120
MAX_INTENTS = 6
MAX_INTENT_CHARS = 60
MAX_DIMENSIONS = 8
MAX_DIMENSION_CHARS = 160
MAX_OUTLINE_ITEMS = 8
MAX_OUTLINE_ITEM_CHARS = 200
MAX_FOLLOW_UPS = 5
MAX_FOLLOW_UP_CHARS = 200
MAX_ANCHORS = 8
MAX_HEADING_CHARS = 200
MAX_SOURCEURL_CHARS = 2_000


class CapsuleValidationError(ValueError):
    """A capsule field violated its bound or shape."""


def _turn_id(value: str) -> str:
    if not isinstance(value, str) or not _TURN_ID.fullmatch(value):
        raise CapsuleValidationError("turn_id must be a stable positive T<number> identifier")
    return value


def _required_text(value: str, *, field: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CapsuleValidationError(f"{field} must be a non-empty string")
    value = value.strip()
    if len(value) > limit:
        raise CapsuleValidationError(f"{field} must be <= {limit} characters")
    return value


def _optional_text(value: str, *, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:limit].strip()


def _bounded_tuple(values, *, item_limit: int, count_limit: int) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, str):
            continue
        cleaned = value.strip()[:item_limit].strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
        if len(out) >= count_limit:
            break
    return tuple(out)


@dataclass(frozen=True)
class CitationAnchor:
    """One exact citation anchor: enough to identify a source, nothing more.

    T33: renamed from ``chunk_id`` to ``doc_id`` -- this is fed from
    ``reasoning.Citation.doc_ids`` (via ``derive_capsule``) and from
    ``session_store._reconstruct_capsule``'s persisted ``ordinal`` round-trip
    (where the value is actually a positional index string like "1", not a
    real doc/chunk identifier -- see ``untrusted_context()`` below; the field
    is reused for both, unchanged by this rename).
    """

    doc_id: str
    heading: str
    sourceurl: str

    def __post_init__(self) -> None:
        if not isinstance(self.doc_id, str) or not self.doc_id.strip():
            raise CapsuleValidationError("citation anchor doc_id must be a non-empty string")
        object.__setattr__(self, "heading", _optional_text(self.heading, limit=MAX_HEADING_CHARS))
        if not isinstance(self.sourceurl, str):
            raise CapsuleValidationError("citation anchor sourceurl must be a string")
        if len(self.sourceurl) > MAX_SOURCEURL_CHARS:
            raise CapsuleValidationError(f"citation anchor sourceurl must be <= {MAX_SOURCEURL_CHARS} characters")


@dataclass(frozen=True)
class TurnCapsule:
    """One successful, validated turn reduced to bounded structured intent context.

    Every field is derived, not model-authored prose reused verbatim: there is
    no full assistant answer text anywhere in this object.
    """

    turn_id: str
    submitted_query: str
    resolved_query: str
    as_of: str = ""
    topic: str = ""
    entities: tuple[str, ...] = ()
    query_intent: tuple[str, ...] = ()
    dimensions: tuple[str, ...] = ()
    answer_outline: tuple[str, ...] = ()
    follow_up_hooks: tuple[str, ...] = ()
    citation_anchors: tuple[CitationAnchor, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "turn_id", _turn_id(self.turn_id))
        object.__setattr__(
            self, "submitted_query",
            _required_text(self.submitted_query, field="submitted_query", limit=MAX_SUBMITTED_QUERY_CHARS),
        )
        object.__setattr__(
            self, "resolved_query",
            _required_text(self.resolved_query, field="resolved_query", limit=MAX_RESOLVED_QUERY_CHARS),
        )
        object.__setattr__(self, "as_of", _optional_text(self.as_of, limit=MAX_AS_OF_CHARS))
        object.__setattr__(self, "topic", _optional_text(self.topic, limit=MAX_TOPIC_CHARS))
        object.__setattr__(
            self, "entities",
            _bounded_tuple(self.entities, item_limit=MAX_ENTITY_CHARS, count_limit=MAX_ENTITIES),
        )
        object.__setattr__(
            self, "query_intent",
            _bounded_tuple(self.query_intent, item_limit=MAX_INTENT_CHARS, count_limit=MAX_INTENTS),
        )
        object.__setattr__(
            self, "dimensions",
            _bounded_tuple(self.dimensions, item_limit=MAX_DIMENSION_CHARS, count_limit=MAX_DIMENSIONS),
        )
        object.__setattr__(
            self, "answer_outline",
            _bounded_tuple(self.answer_outline, item_limit=MAX_OUTLINE_ITEM_CHARS, count_limit=MAX_OUTLINE_ITEMS),
        )
        object.__setattr__(
            self, "follow_up_hooks",
            _bounded_tuple(self.follow_up_hooks, item_limit=MAX_FOLLOW_UP_CHARS, count_limit=MAX_FOLLOW_UPS),
        )
        anchors = tuple(self.citation_anchors)[:MAX_ANCHORS]
        if any(not isinstance(anchor, CitationAnchor) for anchor in anchors):
            raise CapsuleValidationError("citation_anchors must contain CitationAnchor instances")
        object.__setattr__(self, "citation_anchors", anchors)

    @property
    def context_chars(self) -> int:
        return (
            len(self.submitted_query) + len(self.resolved_query) + len(self.as_of) + len(self.topic)
            + sum(len(item) for item in self.entities)
            + sum(len(item) for item in self.query_intent)
            + sum(len(item) for item in self.dimensions)
            + sum(len(item) for item in self.answer_outline)
            + sum(len(item) for item in self.follow_up_hooks)
            + sum(len(anchor.doc_id) + len(anchor.heading) + len(anchor.sourceurl) for anchor in self.citation_anchors)
        )

    def to_capsule(self) -> "TurnCapsule":
        """Uniform normalization hook shared with legacy fallback objects."""
        return self

    def capsule_text(self) -> str:
        """Compact text used for embedding/keyword hybrid selection scoring."""
        parts = [
            self.resolved_query, self.topic,
            " ".join(self.entities), " ".join(self.query_intent),
            " ".join(self.dimensions), " ".join(self.answer_outline),
        ]
        return " \n".join(part for part in parts if part)

    def untrusted_context(self) -> dict[str, object]:
        """Compact, closed field set sent to the query-context resolver.

        ``as_of`` and ``source_refs_conversation_reference_only`` are included
        so temporal ("as of that answer") and source-ordinal ("the second
        source") follow-ups can be resolved. Both are explicitly untrusted,
        conversation-reference-only identity: the resolver may only use them
        to build a ``standalone_query`` string. Neither field, nor anything
        derived from it, may become evidence or a citation downstream — only
        ``standalone_query`` ever reaches the planner/retrieval/reasoning
        stages, and those stages have no schema slot for anchor identity.
        """
        return {
            "turn_id": self.turn_id,
            "submitted_query": self.submitted_query,
            "resolved_query": self.resolved_query,
            "as_of": self.as_of,
            "topic": self.topic,
            "entities": list(self.entities),
            "query_intent": list(self.query_intent),
            "dimensions": list(self.dimensions),
            "answer_outline": list(self.answer_outline),
            "follow_up_hooks": list(self.follow_up_hooks),
            "source_refs_conversation_reference_only": [
                {"ordinal": index + 1, "heading": anchor.heading, "sourceurl": anchor.sourceurl}
                for index, anchor in enumerate(self.citation_anchors)
            ],
        }


def _dedupe(values) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value not in seen:
            seen.add(value)
            out.append(value)
    return tuple(out)


_HEADING_LINE = re.compile(r"^\s{0,3}#{1,6}\s+(.*\S)\s*$")
_BULLET_LINE = re.compile(r"^\s{0,3}(?:[-*+]|\d{1,3}[.)])\s+(.*\S)\s*$")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_MARKUP = re.compile(r"\*\*(.*?)\*\*|[*_`]")


def _clean_outline_text(text: str) -> str:
    text = _MARKUP.sub(lambda m: m.group(1) if m.group(1) is not None else "", text)
    return " ".join(text.split()).strip()


def _first_sentence(paragraph: str) -> str:
    collapsed = " ".join(paragraph.split())
    if not collapsed:
        return ""
    return _SENTENCE_SPLIT.split(collapsed, maxsplit=1)[0].strip()


def _extract_answer_outline(answer_markdown: str) -> tuple[str, ...]:
    """Deterministically derive an ordered outline from the actual answer text.

    Priority: markdown headings (in document order), else bullet/numbered
    list items (in document order), else each paragraph's leading sentence.
    This reflects the order the answer actually presented its points in, so
    ordinal follow-ups ("the second point") resolve against what the reader
    saw rather than internal subquery order.
    """
    if not isinstance(answer_markdown, str) or not answer_markdown.strip():
        return ()
    headings: list[str] = []
    bullets: list[str] = []
    for line in answer_markdown.splitlines():
        heading_match = _HEADING_LINE.match(line)
        if heading_match:
            cleaned = _clean_outline_text(heading_match.group(1))
            if cleaned:
                headings.append(cleaned)
            continue
        bullet_match = _BULLET_LINE.match(line)
        if bullet_match:
            cleaned = _clean_outline_text(bullet_match.group(1))
            if cleaned:
                bullets.append(cleaned)
    if headings:
        ordered = headings
    elif bullets:
        ordered = bullets
    else:
        ordered = []
        for paragraph in re.split(r"\n\s*\n", answer_markdown):
            sentence = _clean_outline_text(_first_sentence(paragraph))
            if sentence:
                ordered.append(sentence)
    return _bounded_tuple(ordered, item_limit=MAX_OUTLINE_ITEM_CHARS, count_limit=MAX_OUTLINE_ITEMS)


def derive_capsule(
    *,
    turn_id: str,
    submitted_query: str,
    resolved_query: str,
    plan: "QueryPlan",
    evidence: "EvidencePack",
    answer: "CitedAnswer",
) -> TurnCapsule:
    """Derive one immutable capsule from an already-validated successful run.

    No new LLM call is made and the final-synthesis schema is untouched: every
    field is a bounded projection of ``QueryPlan``, ``EvidencePack``, and
    ``CitedAnswer`` fields that already passed their own strict validation.
    """
    topic = plan.central_scenario.core_event_or_relationship or plan.normalized_query
    entities = _dedupe((*plan.principal_actors, *plan.secondary_actors))
    dimensions = tuple(branch.branch for branch in plan.analysis_branches)

    question_by_id: dict[str, str] = {
        subquery.id: subquery.question
        for branch in plan.analysis_branches
        for subquery in branch.subqueries
    }
    answer_outline = _extract_answer_outline(answer.draft.answer_markdown)
    if not answer_outline:
        # Fallback only: no headings/bullets/sentences could be extracted from
        # the actual answer text, so fall back to the covered subquery
        # questions in retrieval order.
        outline_ids = [
            subquery_id for subquery_id in plan.suggested_retrieval_order
            if subquery_id in answer.draft.covered_subqueries
        ] or list(answer.draft.covered_subqueries)
        answer_outline = tuple(question_by_id[sid] for sid in outline_ids if sid in question_by_id)
    follow_up_hooks = tuple(
        question_by_id[sid] for sid in answer.draft.unsupported_subqueries if sid in question_by_id
    )

    # T33: doc_id-keyed (chunk-grain value is byte-identical to the pre-T33
    # chunk_id lookup, since doc_id == chunk_id there).
    evidence_by_id = {chunk.hit.doc_id: chunk.hit for chunk in evidence.chunks}
    anchor_ids = _dedupe(
        doc_id for citation in answer.draft.citations for doc_id in citation.doc_ids
    )
    anchors = tuple(
        CitationAnchor(doc_id=doc_id, heading=evidence_by_id[doc_id].heading, sourceurl=evidence_by_id[doc_id].sourceurl)
        for doc_id in anchor_ids
        if doc_id in evidence_by_id
    )

    return TurnCapsule(
        turn_id=turn_id,
        submitted_query=submitted_query,
        resolved_query=resolved_query,
        as_of=plan.as_of,
        topic=topic,
        entities=entities,
        query_intent=plan.query_type,
        dimensions=dimensions,
        answer_outline=answer_outline,
        follow_up_hooks=follow_up_hooks,
        citation_anchors=anchors,
    )


def _rehydrate_anchor(obj: object) -> CitationAnchor | None:
    doc_id = getattr(obj, "doc_id", None)
    if not isinstance(doc_id, str) or not doc_id.strip():
        return None
    heading = getattr(obj, "heading", "")
    sourceurl = getattr(obj, "sourceurl", "")
    try:
        return CitationAnchor(
            doc_id=doc_id,
            heading=heading if isinstance(heading, str) else "",
            sourceurl=sourceurl if isinstance(sourceurl, str) else "",
        )
    except CapsuleValidationError:
        return None


def normalize_capsule_like(obj: object) -> TurnCapsule:
    """Normalize any capsule- or legacy-turn-shaped object into the current
    :class:`TurnCapsule` class, by duck-typed attribute access rather than
    trusting ``isinstance`` or a stale object's own ``to_capsule()``.

    Covers a stale class identity surviving a module reload (Streamlit
    hot-reload, or a stale object pulled back out of session state): if
    ``to_capsule()`` itself returns an object that is not the *current*
    ``TurnCapsule`` class, its fields are read structurally and rebuilt into a
    current instance instead of being trusted as-is. Objects that only expose
    the legacy three-field shape (``turn_id``/``submitted_query``/
    ``resolved_query``) fall back to :func:`legacy_fallback_capsule`; no full
    legacy answer text is ever restored.
    """
    if isinstance(obj, TurnCapsule):
        return obj
    to_capsule = getattr(obj, "to_capsule", None)
    candidate = obj
    if callable(to_capsule):
        try:
            result = to_capsule()
        except Exception:
            result = None
        if isinstance(result, TurnCapsule):
            return result
        if result is not None:
            candidate = result
    turn_id = getattr(candidate, "turn_id", None)
    submitted_query = getattr(candidate, "submitted_query", None)
    resolved_query = getattr(candidate, "resolved_query", None)
    if not isinstance(turn_id, str) or not isinstance(submitted_query, str) or not isinstance(resolved_query, str):
        raise CapsuleValidationError("capsule-like object must expose turn_id/submitted_query/resolved_query strings")
    is_capsule_shaped = any(
        hasattr(candidate, attr) for attr in ("topic", "citation_anchors", "answer_outline", "as_of")
    )
    if not is_capsule_shaped:
        return legacy_fallback_capsule(candidate)
    anchors_raw = getattr(candidate, "citation_anchors", ())
    try:
        anchors_raw = tuple(anchors_raw)
    except TypeError:
        anchors_raw = ()
    anchors = tuple(anchor for anchor in (_rehydrate_anchor(item) for item in anchors_raw) if anchor is not None)

    def _tuple_field(name: str) -> tuple[str, ...]:
        value = getattr(candidate, name, ())
        try:
            return tuple(v for v in value if isinstance(v, str))
        except TypeError:
            return ()

    as_of = getattr(candidate, "as_of", "")
    topic = getattr(candidate, "topic", "")
    return TurnCapsule(
        turn_id=turn_id,
        submitted_query=submitted_query,
        resolved_query=resolved_query,
        as_of=as_of if isinstance(as_of, str) else "",
        topic=topic if isinstance(topic, str) else "",
        entities=_tuple_field("entities"),
        query_intent=_tuple_field("query_intent"),
        dimensions=_tuple_field("dimensions"),
        answer_outline=_tuple_field("answer_outline"),
        follow_up_hooks=_tuple_field("follow_up_hooks"),
        citation_anchors=anchors,
    )


def legacy_fallback_capsule(turn) -> TurnCapsule:
    """Bounded, safe capsule for a pre-capsule ``ConversationTurn``-shaped object.

    Accepts anything exposing ``turn_id``/``submitted_query``/``resolved_query``
    (including a stale class identity surviving a Streamlit module reload) and
    never raises for the absence of the newer structured fields.
    """
    turn_id = getattr(turn, "turn_id", None)
    submitted_query = getattr(turn, "submitted_query", None)
    resolved_query = getattr(turn, "resolved_query", None)
    if not isinstance(turn_id, str) or not isinstance(submitted_query, str) or not isinstance(resolved_query, str):
        raise CapsuleValidationError("legacy turn must expose turn_id/submitted_query/resolved_query strings")
    return TurnCapsule(
        turn_id=turn_id,
        submitted_query=submitted_query,
        resolved_query=resolved_query,
        topic=_optional_text(resolved_query, limit=MAX_TOPIC_CHARS),
    )
