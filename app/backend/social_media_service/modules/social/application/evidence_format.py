"""Shared plain-text rendering of the evidence pack, plus the citation numbering
that lets the Analyst reference sources by position instead of writing citation
objects itself.

Rendered ONCE per request by the orchestrator and passed to the Analyst (and to
citation_check.py's post-hoc validation), so nothing downstream re-renders the
same evidence into slightly different text.

Hard-capped by character budget as well as per-subquery item count: the
per-subquery cap bounds each subquery individually, but a plan with several
subqueries can still sum to a prompt that overflows the model's context. This is
the backstop that guarantees a bounded prompt regardless.

Analytics (volume trends) render in their own section, never as evidence lines.
They aren't citable posts, and the previous design's habit of injecting them into
the ranked pool with a hardcoded top score meant they displaced real evidence.

CITATION NUMBERING: each evidence line gets ONE sequential number across the whole
block (not per-subquery), rendered as the line's leading `[n]` - the ONLY thing
inside square brackets. All the item's own metadata (platform, author, ts, url,
...) moves into parens so the model can't confuse "the citation marker to
reference" with "a metadata tag to read". `format_evidence_for_prompt` returns
`(text, numbered)`, where `numbered` maps each `n` back to the original evidence
dict - analyst.py looks its own `[n]` markers up against this mapping to build the
final `Citation` objects itself, so the model never writes a citation object
(platform/pk/url/author/timestamp) and can't transcribe one wrong.
"""
import logging

from social_media_service.modules.social.application.schemas import Subquery
from social_media_service.modules.social.application.config import RETRIEVAL
from social_media_service.modules.social.domain.platforms import LANGUAGE_SENTINELS

logger = logging.getLogger(__name__)

MAX_EVIDENCE_BLOCK_CHARS = RETRIEVAL.max_evidence_block_chars
EVIDENCE_TEXT_CAP = RETRIEVAL.evidence_text_cap

# Platforms whose corpus is small enough that a thin result set reflects the data,
# not the absence of whatever's being searched for (models/platforms.py: pinterest
# ~77 vectors, snapchat ~10, versus tens of thousands for the other platforms).
THIN_CORPUS_PLATFORMS = frozenset({"pinterest", "snapchat"})


def _metadata_suffix(e: dict) -> str:
    parts = []
    if e.get("is_verified"):
        parts.append("VERIFIED")

    language = e.get("language")
    if language and language.strip().lower() not in LANGUAGE_SENTINELS:
        parts.append(f"lang={language}")

    engagement = e.get("engagement")
    if engagement:
        parts.append("engagement:" + ",".join(f"{k}={v}" for k, v in engagement.items()))
    elif e.get("engagement_available") is False:
        # Explicit, because an absent engagement block otherwise reads as "zero reach".
        # reddit carries no engagement columns at all and snapchat's are unpopulated, so
        # without this those platforms look uniformly unengaging for a schema/collection
        # reason that has nothing to do with their content.
        parts.append("engagement=not-tracked-on-this-platform")

    if e.get("importance_score") is not None:
        parts.append(f"importance={e['importance_score']}")
    hashtags = e.get("hashtags")
    if hashtags:
        parts.append("hashtags:" + ",".join(f"#{h}" for h in hashtags[:8]))
    recency = e.get("recency_score")
    if recency is not None:
        parts.append(f"recency={recency}")
    if e.get("timestamp_is_estimated"):
        # reddit: the stored posted_at is really scraped_at, so ts is when we saw the
        # post, not when it was written.
        parts.append("ts=SCRAPE-TIME-NOT-POST-TIME")
    if e.get("timestamp_precision") == "date_only":
        # linkedin and snapchat: midnight-normalized dates, so time-of-day ordering is
        # an artifact (see _display_timestamp, which also strips the fake time-of-day
        # from `ts=`).
        parts.append("ts-precision=date-only")

    platform = e.get("platform")
    if platform == "youtube_comment":
        parts.append("url=parent-video-not-comment-permalink")
    elif platform == "youtube_video":
        parts.append("transcript-keyword-searchable-not-embedded")
    if platform in THIN_CORPUS_PLATFORMS:
        parts.append("thin-corpus-platform")

    return ", ".join(parts)


def _display_timestamp(e: dict) -> str:
    ts = e.get("timestamp")
    if not ts:
        return "unknown"
    if e.get("timestamp_precision") == "date_only":
        # `ts` is already a str() by the time it reaches here (platform_tools.py's
        # _trim_evidence) - splitting off everything after the first space drops the
        # midnight-normalized time-of-day rather than presenting a fake time.
        return str(ts).split(" ")[0]
    return str(ts)


def _evidence_line(n: int, e: dict) -> str:
    meta = _metadata_suffix(e)
    # `pk` is included so the Analyst can identify a notable_quote by (platform, pk)
    # without needing a second citation-index indirection - see QuoteRef's docstring.
    tag = (
        f"{e.get('platform')} | pk={e.get('pk')} | author={e.get('author')} | "
        f"ts={_display_timestamp(e)} | url={e.get('url')}"
        f"{(' | ' + meta) if meta else ''}"
    )
    return f"   [{n}] ({tag}) {(e.get('text') or '')[:EVIDENCE_TEXT_CAP]}"


def describe_retrieval_note(note: dict) -> str:
    """One line for a note `scout._harvest` attached to a subquery, for the prompt.

    Deliberately FACTUAL ONLY, with no instruction about what to do about it - that
    belongs in the Analyst's system prompt (which has a bullet for these lines),
    not restated inside the evidence block where it would read as data. The listing
    route renders the same note dicts in plain prose of its own
    (`direct_answer._note_sentence`), since this wording is shaped for a prompt
    rather than for a reader.

    The distinction this preserves is the whole reason
    `tools/author_tools.py::_not_found` exists: an empty bucket because the account
    NAME never resolved is a completely different finding from an empty bucket
    because that account has nothing indexed, and both are different again from "the
    topic is unreported". Collapsing them is what produced answers reading only "no
    evidence was retrieved".
    """
    if note.get("kind") != "author_not_found":
        return ""

    requested = note.get("requested") or "the requested account"
    platform = note.get("platform") or "this platform"

    if note.get("resolution") == "channel_has_no_videos":
        return (f'ACCOUNT "{requested}" RESOLVED ON {platform} BUT HAS NO INDEXED '
                f"CONTENT - an empty feed, not an absent account.")

    nearby = [str(a.get("author")) for a in (note.get("nearby_authors") or [])
              if a.get("author")]
    line = (f'NO ACCOUNT MATCHING "{requested}" EXISTS ON {platform} - the name did '
            f"not resolve, so this is NOT evidence that the topic is unreported.")
    if nearby:
        line += f" (closest names on {platform}: {'; '.join(nearby)})"
    return line


def format_evidence_for_prompt(subqueries: list[Subquery],
                                evidence_by_subquery: dict[str, list[dict]],
                                trends: list[dict] | None = None,
                                notes: dict[str, list[dict]] | None = None,
                                ) -> tuple[str, dict[int, dict]]:
    """Returns (evidence_block_text, numbered_evidence) - see module docstring for
    the numbering scheme.

    `notes` is `scout` stats' `subquery_notes`, keyed by subquery_id. Notes render
    as parenthesised lines with NO `[n]` marker, keeping them on the same side of
    the convention as metadata tags: readable, but structurally uncitable.
    """
    lines: list[str] = []
    numbered: dict[int, dict] = {}
    counter = 0
    notes = notes or {}

    def _render_bucket(sq_id: str, label: str, evidence: list[dict]) -> None:
        nonlocal counter
        lines.append(f"\n-- Subquery [{sq_id}]: {label}")

        described = [d for d in (describe_retrieval_note(n)
                                 for n in notes.get(sq_id) or []) if d]
        for d in described:
            lines.append(f"   ({d})")

        if not evidence:
            # A note already explains this bucket far more precisely than the
            # generic line would, so don't append both.
            if not described:
                lines.append("   NO EVIDENCE RETRIEVED FOR THIS SUBQUERY.")
            return
        for e in evidence:
            counter += 1
            numbered[counter] = e
            lines.append(_evidence_line(counter, e))

    for sq in subqueries:
        _render_bucket(sq.subquery_id, sq.subquery, evidence_by_subquery.get(sq.subquery_id, []))

    # Any bucket not named in `subqueries` (shouldn't normally happen, but a
    # concurrently-dispatched turn can echo an id we didn't expect) still gets
    # rendered rather than silently dropped.
    planned = {sq.subquery_id for sq in subqueries}
    for sq_id, evidence in evidence_by_subquery.items():
        if sq_id in planned or not evidence:
            continue
        _render_bucket(sq_id, "(unplanned id)", evidence)

    if trends:
        lines.append("\n-- ANALYTICS (counts, not citable posts - do not cite these as sources)")
        for t in trends:
            sq = t.get("subquery_id")
            lines.append(f"   [{sq or 'all'}] {t.get('summary', '')}")

    full = "\n".join(lines)
    if len(full) > MAX_EVIDENCE_BLOCK_CHARS:
        full, numbered = _truncate_block(lines, numbered)
    return full, numbered


def _truncate_block(lines: list[str],
                    numbered: dict[int, dict]) -> tuple[str, dict[int, dict]]:
    """Cut the block to the char budget AT A LINE BOUNDARY, and drop any evidence
    item that didn't survive the cut from `numbered`.

    Pruning `numbered` is the point. Truncating the text alone left the full map
    behind, so a marker referencing a cut item passed
    `citation_check.find_invalid_markers` (the number IS in `numbered`) and
    `analyst._build_citations` then promoted it to a real Citation - a citation
    pointing at evidence the model was never shown. §6's claim that an out-of-range
    marker is the only failure mode left holds only if these two agree, so they are
    now derived from the same cut.

    Cutting mid-line would also strand a half-rendered evidence item that reads as
    complete, so the boundary is the line, not the character.
    """
    kept: list[str] = []
    used = 0
    for line in lines:
        cost = len(line) + 1  # the "\n" join adds one per line
        if used + cost > MAX_EVIDENCE_BLOCK_CHARS:
            break
        kept.append(line)
        used += cost

    surviving = "\n".join(kept)
    # An evidence line is exactly what `_evidence_line` rendered: "   [n] (...".
    still_present = {n for n in numbered if f"   [{n}] (" in surviving}
    dropped = len(numbered) - len(still_present)
    if dropped:
        logger.warning(
            "evidence block truncated at %d chars: %d of %d items dropped and removed "
            "from the citable set", MAX_EVIDENCE_BLOCK_CHARS, dropped, len(numbered),
        )
    return (surviving + "\n\n[...evidence pack truncated to fit context budget...]",
            {n: e for n, e in numbered.items() if n in still_present})
