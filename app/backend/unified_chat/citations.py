"""Request-local evidence registry and safe citation rendering."""

from __future__ import annotations

import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Iterable, Mapping
from urllib.parse import urlsplit

from .contracts import ChatMode, EvidenceItem
from .source_score import scores_for

_ID_RE = re.compile(r"^[NS]-[0-9]+$")
_MARKER_RE = re.compile(r"\[((?:N|S)-[0-9]+)\]")
_MARKDOWN_LINK_RE = re.compile(r"!?\[[^\]]*\]\s*\(", re.IGNORECASE)
_REFERENCE_LINK_RE = re.compile(r"!?\[[^\]]+\]\s*\[[^\]]*\]")
_CITATION_PAIR_RE = re.compile(r"\[[NS]-[0-9]+\]\s*\[[NS]-[0-9]+\]")
_HTML_RE = re.compile(r"<\s*/?\s*[a-zA-Z][^>]*>")
_URL_RE = re.compile(r"(?i)\b(?:https?://|javascript:|data:|vbscript:|www\.)[^\s<>]+")


@dataclass(frozen=True)
class CitationRegistry:
    items: Mapping[str, EvidenceItem]

    def public_citation(self, evidence_id: str, score: dict[str, Any] | None = None) -> dict[str, Any]:
        item = self.items[evidence_id]
        return {
            # source_score.py: the 0-1 score plus `display` (number or green/yellow colour); None = no chip.
            "score": score,
            "id": item.id,
            "source": item.source,
            "title": item.title,
            "url": safe_source_url(item.url),
            "published_at": item.published_at.isoformat() if item.published_at else None,
            "time_status": item.timestamp_precision.value,
            # Social posts have no title; the UI names them by platform ("Linkedin post").
            "platform": item.metadata.get("platform") if isinstance(item.metadata.get("platform"), str) else None,
        }


def allowed_sources(mode: ChatMode | str) -> frozenset[str]:
    value = mode.value if isinstance(mode, ChatMode) else str(mode)
    if value == "news":
        return frozenset({"news"})
    if value == "social":
        return frozenset({"social"})
    if value == "hybrid":
        return frozenset({"news", "social"})
    raise ValueError("unknown citation mode")


def safe_source_url(value: Any) -> str | None:
    """Accept only plain HTTP(S) destinations that need no Markdown escaping."""
    if not isinstance(value, str) or not value or value != value.strip():
        return None
    if any(ord(char) < 0x20 or char in "\\<>\"'`" for char in value):
        return None
    # Parentheses and backslashes are deliberately rejected: renderer behavior
    # differs across Markdown implementations, so IDs remain plain markers.
    if "(" in value or ")" in value or "\\" in value:
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme.lower() not in {"http", "https"}:
            return None
        if not parts.hostname or parts.username is not None or parts.password is not None:
            return None
        if parts.port is not None and not (1 <= parts.port <= 65535):
            return None
    except (ValueError, UnicodeError):
        return None
    return value


def build_registry(
    evidence: Iterable[EvidenceItem], mode: ChatMode | str
) -> CitationRegistry:
    allowed = allowed_sources(mode)
    registry: dict[str, EvidenceItem] = {}
    for item in evidence:
        if item.source not in allowed:
            raise ValueError("evidence source is outside the current request mode")
        expected = "N-" if item.source == "news" else "S-"
        if not item.id.startswith(expected) or not _ID_RE.fullmatch(item.id):
            raise ValueError("evidence ID does not match its source")
        previous = registry.get(item.id)
        if previous is not None and previous != item:
            raise ValueError("duplicate evidence ID has conflicting identity or content")
        if previous is None:
            registry[item.id] = item
    return CitationRegistry(MappingProxyType(registry))


def validate_and_render(
    answer_markdown: str,
    citation_ids: Iterable[str],
    registry: CitationRegistry,
) -> tuple[str, list[dict[str, Any]]] | None:
    """Validate model references and refuse model-supplied destinations/markup."""
    if not isinstance(answer_markdown, str) or not answer_markdown.strip():
        return None
    # Adjacent evidence markers are not reference-style Markdown links.
    # Each marker's registry membership is still verified below; arbitrary
    # reference links and images remain forbidden.
    reference_links = any(
        not _CITATION_PAIR_RE.fullmatch(match.group())
        for match in _REFERENCE_LINK_RE.finditer(answer_markdown)
    )
    if (_MARKDOWN_LINK_RE.search(answer_markdown)
            or reference_links
            or _HTML_RE.search(answer_markdown)):
        return None
    if "\\" in answer_markdown:
        return None
    # The only URL-like content allowed is refused, even when it is not a link.
    if _URL_RE.search(answer_markdown):
        return None
    ids = list(citation_ids)
    if any(not isinstance(value, str) or not _ID_RE.fullmatch(value) for value in ids):
        return None
    if len(ids) != len(set(ids)) or any(value not in registry.items for value in ids):
        return None
    markers = _MARKER_RE.findall(answer_markdown)
    # With usable evidence in the prompt, an uncited prose answer is not a
    # successful evidence-based draft even if its citation list is empty.
    if not markers:
        return (answer_markdown.strip(), []) if not ids and not registry.items else None
    if any(value not in registry.items or value not in ids for value in markers):
        return None
    if set(ids) != set(markers):
        return None
    scores = scores_for(answer_markdown, ids, registry.items)
    return answer_markdown.strip(), [registry.public_citation(value, scores.get(value)) for value in ids]


__all__ = [
    "CitationRegistry", "allowed_sources", "build_registry", "safe_source_url",
    "validate_and_render",
]
