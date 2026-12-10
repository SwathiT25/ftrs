"""The `route="listing"` path (and the fallback text for `route="chitchat"`).

When Scout decides a request doesn't need reasoning over evidence - a request a
plain listing answers completely - the pipeline skips the Analyst and formats a
reply here instead.

This is deliberately **deterministic, with no LLM call**. Two reasons:

1. It's the fast path. Adding a second model call to list search results would
   defeat the point of routing.
2. There is nothing to reason about - the honest response is to present the
   evidence as found rather than paraphrase it, which is what an unverified LLM
   summary would be doing.

Citations are built from the same evidence the analysis path would have used, so a
direct answer is still fully sourced.

`CONVERSATIONAL_REPLY` is also what `route="chitchat"` resolves to (see
orchestrator.py) rather than trusting Scout's own turn text for that case -
whether a single completion reliably emits both a tool call and freestanding
prose is model-dependent and unverified, and this reply is static regardless.
"""
import logging

from social_media_service.modules.social.application.schemas import Citation, FinalAnswer

logger = logging.getLogger(__name__)

CONVERSATIONAL_REPLY = (
    "Hi! I'm a social-media intelligence assistant - I can search and analyze content across "
    "Facebook, Instagram, Pinterest, Reddit, Snapchat, Telegram, LinkedIn, X/Twitter, and YouTube "
    "(videos and comments). Ask me what people are saying about a topic, how a narrative is "
    "developing, or how much a subject is being discussed and when."
)

# Said when retrieval genuinely returned nothing. This must NOT be
# CONVERSATIONAL_REPLY: both empty paths below used to return the greeting, so a
# real "I found no matching posts" answer introduced the assistant instead, which
# reads as though the question was never understood.
NO_RESULTS_REPLY = (
    "I searched the indexed platforms and found no posts matching that. Nothing in "
    "the collected corpus matched, which isn't the same as the topic being quiet - "
    "try different or broader wording, or widen the date range if you gave one."
)

# How many results to list per subquery in a direct answer, and how much of each
# post's text to quote. Kept short: this is a listing, not an analysis.
MAX_ITEMS_PER_SUBQUERY = 6
SNIPPET_CHARS = 220


def _snippet(text: str | None) -> str:
    t = " ".join((text or "").split())
    return t[:SNIPPET_CHARS] + ("..." if len(t) > SNIPPET_CHARS else "")


def _note_sentence(note: dict) -> str:
    """A retrieval note as plain prose for a reader.

    `evidence_format.describe_retrieval_note` renders the same note dicts for the
    Analyst's prompt, in terse flagged form. This route has no model between the
    note and the user, so it needs the sentence a person would want to read.
    """
    if note.get("kind") != "author_not_found":
        return ""

    requested = note.get("requested") or "that account"
    platform = note.get("platform") or "that platform"

    if note.get("resolution") == "channel_has_no_videos":
        return (f'I found "{requested}" on {platform}, but it has no content indexed '
                f"yet - so there is nothing to list for it.")

    nearby = [str(a.get("author")) for a in (note.get("nearby_authors") or [])
              if a.get("author")]
    line = f'I could not find an account matching "{requested}" on {platform}.'
    if nearby:
        line += f" The closest names there are: {', '.join(nearby)}."
    return line


def _empty_reply(subqueries, notes: dict[str, list[dict]]) -> str:
    """What to say when nothing was retrieved.

    Prefers a retrieval note over the generic line, so a mistyped account name is
    reported as a mistyped name rather than as an empty corpus - the same
    distinction the analysis route preserves via
    `evidence_format.describe_retrieval_note`.
    """
    described: list[str] = []
    for sq in subqueries:
        for note in notes.get(sq.subquery_id) or []:
            sentence = _note_sentence(note)
            if sentence and sentence not in described:
                described.append(sentence)
    return "\n\n".join(described) if described else NO_RESULTS_REPLY


def build_direct_answer(subqueries, evidence_by_subquery: dict[str, list[dict]],
                         trends: list[dict] | None = None, *,
                         notes: dict[str, list[dict]] | None = None) -> FinalAnswer:
    """Formats a cited answer from retrieval results without an LLM call.

    Returns a `FinalAnswer` so the orchestrator's return shape is identical across
    every route and the API layer needs no branching.

    `notes` is scout stats' `subquery_notes`; it is what lets an empty result say
    WHY it is empty. Keyword-only so it can't be passed positionally into `trends`.
    """
    notes = notes or {}
    has_evidence = any(evidence_by_subquery.get(sq.subquery_id) for sq in subqueries)
    if not has_evidence and not trends:
        return FinalAnswer(answer=_empty_reply(subqueries, notes), citations=[])

    citations: list[Citation] = []
    seen: set[tuple[str, str]] = set()
    sections: list[str] = []

    for sq in subqueries:
        items = (evidence_by_subquery.get(sq.subquery_id) or [])[:MAX_ITEMS_PER_SUBQUERY]
        if not items:
            continue
        sections.append(f"**{sq.subquery}**\n")
        for e in items:
            key = (str(e.get("platform")), str(e.get("pk")))
            if key in seen:
                continue
            seen.add(key)
            citations.append(Citation(
                platform=str(e.get("platform")),
                pk=str(e.get("pk")),
                url=e.get("url"),
                author=e.get("author"),
                timestamp=str(e.get("timestamp")) if e.get("timestamp") else None,
                quote_or_summary=_snippet(e.get("text")),
            ))
            marker = len(citations)
            author = e.get("author") or "unknown author"
            sections.append(f"- {_snippet(e.get('text'))} — {author} on {e.get('platform')} [{marker}]")
        sections.append("")

    for t in (trends or []):
        # Trends are counts, not posts, so they get no citation marker.
        sections.append(t.get("summary", ""))

    if not sections:
        return FinalAnswer(answer=_empty_reply(subqueries, notes), citations=[])

    header = ("Here's what I found, listed as retrieved (no further analysis applied):\n")
    return FinalAnswer(
        answer=header + "\n" + "\n".join(sections).strip(),
        citations=citations,
    )
