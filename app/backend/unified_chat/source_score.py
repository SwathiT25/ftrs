"""Per-source score (0-1) shown beside each citation of a unified answer.

Combines how well the item matches the question with how trusted its source is, multiplicatively, so a
trusted source that barely matches cannot outrank a strong match (a weighted *geometric* mean, after the
source-reliability-prior and multiplicative-gate designs in arXiv 2607.22584 and VG-RAG):

    news    score = relevance^0.75 x trust^0.25 x corroboration
    social  score = relevance            (every Social source counts as trusted)

What the chat shows (the number, or only a green/yellow colour) is chosen by display_mode() below.

relevance      the bge-reranker probability the adapter recorded (metadata "relevance"); no score is shown
               when it is missing, because the fallback ordering (RRF) is not on the same scale
trust          1.0 for scraped_articles_trusted and SATP (metadata "trusted"), 0.6 for other News
corroboration  how many distinct outlets the answer cites in the same sentence as this item:
               1 -> 0.85, 2 -> 0.93, 3+ -> 1.0 (independent confirmation, after ClaimTrust arXiv 2503.10702)
"""
from __future__ import annotations

import math
import os
import re
from typing import Any, Iterable, Mapping

from .contracts import EvidenceItem

RELEVANCE_WEIGHT = 0.75
TRUST_WEIGHT = 0.25
TRUST_OTHER_NEWS = 0.6
CORROBORATION = {1: 0.85, 2: 0.93}          # 3 or more outlets -> 1.0
BANDS = ((0.75, "high"), (0.5, "medium"))   # below 0.5 -> "low"

# What the chat shows for each source, chosen by UNIFIED_CHAT_SOURCE_SCORE_DISPLAY (read at use):
#   "support" (default) a green/yellow dot, no number: a trusted News source (curated trusted feeds, SATP) is
#                       always green with a "T"; any other source is green when it backs the answer sentences
#                       that cite it and yellow when it backs them only partly or not at all (support.py, one
#                       LLM call after the answer). If grading fails the answer falls back to the "colour" rule;
#   "colour"            a green/yellow dot, no number: green for a trusted News source (curated trusted feeds,
#                       SATP) whatever its relevance, otherwise green when relevant and yellow when less so;
#   "score"             the 0-1 score chip with the high/medium/low band, as above.
# The score is computed every time; only `display` / `colour` (and `support`) differ.
DISPLAY_SUPPORT, DISPLAY_COLOUR, DISPLAY_SCORE = "support", "colour", "score"
SUPPORT_COLOUR = {"supported": "green", "partial": "yellow", "unsupported": "yellow"}
# "Relevant" thresholds on the reranker probability, per source. Social posts score far lower than News
# on the same reranker (cited sources, 27-31/10/2026: News median 0.84, Social median 0.15), so one
# threshold would show almost every Social source as yellow.
RELEVANT_DEFAULTS = {"news": 0.5, "social": 0.1}

_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|\n+")
# Answers cite as [N-001] or as groups like [N-001, S-002] (synthesis._answer_citations accepts both).
_GROUP_RE = re.compile(r"\[([NS]-[0-9]+(?:\s*,\s*[NS]-[0-9]+)*)\]")
_ID_RE = re.compile(r"[NS]-[0-9]+")


def _relevance(item: EvidenceItem) -> float | None:
    value = item.metadata.get("relevance")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return min(1.0, max(0.0, float(value)))


def outlet(item: EvidenceItem) -> str:
    """Who published it: the News domain (SATP is one outlet), the Social platform + author."""
    meta = item.metadata
    if item.source == "news":
        return str(meta.get("source_domain") or item.native_id.partition(":")[0]).lower()
    return f"{meta.get('platform') or ''}:{meta.get('author') or item.native_id}".lower()


def corroborating_outlets(answer_markdown: str, items: Mapping[str, EvidenceItem]) -> dict[str, int]:
    """evidence id -> distinct outlets *of its own source* cited in any sentence that cites it (itself included).

    A Social post next to a News article does not corroborate it (the answer prompt says the same:
    cross-source presence is not independent corroboration), so outlets are counted per source.
    """
    seen: dict[str, set[str]] = {}
    for sentence in _SENTENCE_RE.split(answer_markdown or ""):
        ids = dict.fromkeys(i for group in _GROUP_RE.findall(sentence) for i in _ID_RE.findall(group))
        cited = [items[i] for i in ids if i in items]
        for item in cited:
            seen.setdefault(item.id, set()).update(outlet(other) for other in cited if other.source == item.source)
    return {evidence_id: len(outlets) for evidence_id, outlets in seen.items()}


def score(item: EvidenceItem, outlets: int = 1) -> dict[str, Any] | None:
    relevance = _relevance(item)
    if relevance is None:
        return None
    if item.source == "social":
        trust, corroboration, value = 1.0, None, relevance
    else:
        trust = 1.0 if item.metadata.get("trusted") is True else TRUST_OTHER_NEWS
        corroboration = CORROBORATION.get(max(1, outlets), 1.0)
        value = relevance ** RELEVANCE_WEIGHT * trust ** TRUST_WEIGHT * corroboration
    value = round(min(1.0, max(0.0, value)), 2)
    return {
        "value": value,
        "band": next((name for floor, name in BANDS if value >= floor), "low"),
        "relevance": round(relevance, 2),
        "trusted": trust == 1.0,
        "outlets": max(1, outlets) if item.source == "news" else None,
    }


def display_mode() -> str:
    value = os.environ.get("UNIFIED_CHAT_SOURCE_SCORE_DISPLAY", DISPLAY_SUPPORT).strip().lower()
    return value if value in (DISPLAY_SCORE, DISPLAY_COLOUR) else DISPLAY_SUPPORT


def relevant_threshold(source: str) -> float:
    """UNIFIED_CHAT_RELEVANT_NEWS / UNIFIED_CHAT_RELEVANT_SOCIAL, else RELEVANT_DEFAULTS (read at use)."""
    default = RELEVANT_DEFAULTS.get(source, RELEVANT_DEFAULTS["news"])
    try:
        return float(os.environ.get(f"UNIFIED_CHAT_RELEVANT_{source.upper()}", default))
    except ValueError:
        return default


def with_display(value: Mapping[str, Any] | None, source: str, trusted: bool = False) -> dict[str, Any] | None:
    """`value` (a score() result, possibly stored earlier) plus `display` and, in colour mode, `colour`.

    Also used on history, so a stored turn follows the current setting. `trusted` marks a trusted News source
    whose score is None (no reranker relevance): in colour mode it is still green."""
    base = {k: v for k, v in (value or {}).items() if k not in ("display", "colour")}
    mode = display_mode()
    if mode == DISPLAY_SCORE:
        return {**base, "display": DISPLAY_SCORE} if value else None
    if mode == DISPLAY_SUPPORT and base.get("support") in SUPPORT_COLOUR:
        trusted_news = source == "news" and (trusted or base.get("trusted") is True)
        return {**base, "display": DISPLAY_SUPPORT, "colour": support_colour(base["support"], trusted_news)}
    base.pop("support", None)
    if source == "news" and (trusted or base.get("trusted") is True):
        colour = "green"
    elif isinstance(base.get("relevance"), (int, float)):
        colour = "green" if base["relevance"] >= relevant_threshold(source) else "yellow"
    else:
        return None
    if not base:
        base = {"value": None, "band": None, "relevance": None, "trusted": True, "outlets": None}
    return {**base, "display": DISPLAY_COLOUR, "colour": colour}


def support_colour(support: str, trusted_news: bool) -> str:
    """Trusted News is always green (its dot also carries a "T"); every other source is coloured by its grade."""
    return "green" if trusted_news else SUPPORT_COLOUR.get(support, "yellow")


def with_support(value: Mapping[str, Any] | None, source: str, trusted: bool, support: str) -> dict[str, Any]:
    """`value` switched to the support display: colour from `support` (supported / partial / unsupported),
    except a trusted News source, which is always green."""
    base = {k: v for k, v in (value or {}).items() if k not in ("display", "colour")}
    if not base:
        base = {"value": None, "band": None, "relevance": None, "trusted": trusted or source == "social", "outlets": None}
    trusted_news = source == "news" and (trusted or base.get("trusted") is True)
    return {**base, "support": support, "display": DISPLAY_SUPPORT, "colour": support_colour(support, trusted_news)}


def citing_sentences(answer_markdown: str) -> dict[str, list[str]]:
    """evidence id -> the answer sentences that cite it, in order (the markers left in)."""
    out: dict[str, list[str]] = {}
    for sentence in _SENTENCE_RE.split(answer_markdown or ""):
        text = sentence.strip()
        if not text:
            continue
        for evidence_id in dict.fromkeys(i for group in _GROUP_RE.findall(text) for i in _ID_RE.findall(group)):
            out.setdefault(evidence_id, []).append(text)
    return out


def scores_for(answer_markdown: str, ids: Iterable[str], items: Mapping[str, EvidenceItem]) -> dict[str, dict[str, Any] | None]:
    outlets = corroborating_outlets(answer_markdown, items)
    return {
        i: with_display(score(items[i], outlets.get(i, 1)), items[i].source,
                        trusted=items[i].source == "news" and items[i].metadata.get("trusted") is True)
        for i in ids if i in items
    }
