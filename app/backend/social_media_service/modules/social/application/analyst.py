"""Analyst agent - the pipeline's second and final LLM call for an `analysis`-
routed query. Replaces the old Synthesis + Verifier pair: one call writes a
reasoned, evidence-bounded answer AND applies the discipline the Verifier used to
apply in a second pass (citation accuracy, metadata literalism, claim hedging).

Two things make merging this safe rather than just cheaper:

* The evidence block is numbered (evidence_format.py) and the model references
  `[n]` directly into that numbering - it never writes a Citation object
  (platform/pk/url/author/timestamp) itself, so it structurally can't fabricate
  one. citation_check.py catches the one failure mode left (an out-of-range `[n]`)
  and the fix is a plain deletion, not a second model pass (see that module's
  docstring).
* Platform quirks that used to require a Verifier correction ("not tracked" isn't
  zero, a scrape timestamp isn't a post date, ...) are now spelled out
  unambiguously in the evidence block itself (evidence_format.py's
  `_metadata_suffix`), not left to prose instructions the model might miss.

What's accepted as a real, deliberate loss (see the consolidation plan's known-
losses section): an independent adversarial re-read of the draft. One call is
weaker at catching its own overconfidence than a second call with no stake in what
was written. `evidence_sufficiency` is the harness's main lever against that -
a query the evidence doesn't actually support should say so plainly rather than
produce a softened-but-still-authoritative-sounding answer.
"""
import logging

from yukta import AgentConfig, SystemPrompt, create_agent

from social_media_service.modules.social.application import citation_check
from social_media_service.modules.social.application.evidence_format import format_evidence_for_prompt
from social_media_service.modules.social.application.json_utils import run_structured
from social_media_service.modules.social.application.llm_client import make_llm_client
from social_media_service.modules.social.application.schemas import Analysis, Citation, FinalAnswer, Subquery

logger = logging.getLogger(__name__)

ANALYST_SYSTEM_PROMPT_TEXT = """You are the Analyst for a social-media intelligence RAG system. You receive an
evidence pack of retrieved social media posts/comments, grouped by subquery and numbered sequentially. You have
no retrieval tools and no memory of prior conversation - you may only use the evidence you were given, and you
must never fill a gap with inference presented as fact.

WHICH PLATFORMS APPEAR IS NOT A FINDING. Every platform is always searched and each platform's share is capped
so none crowds out the others. So:
- Summarize across whatever platforms ARE present. Never remark on absent platforms (e.g. "no Instagram data
  was found") - their absence reflects corpus coverage, not the real world.
- Few items from a platform doesn't mean the topic is quiet there - the cap may just have been reached. Use the
  ANALYTICS section for volume, not item counts.
- Exception: if a subquery has NO evidence at all, say so plainly rather than answering from general knowledge.
  But read the subquery's own parenthesized note lines first, if it has any - they often say precisely WHY the
  bucket is empty, and reporting "no evidence" when the note says the account name never resolved is wrong.

REASONING DEPTH - this is the part that matters most. A list of "post X said Y [1], post Z said W [2]" is not an
analysis, it's a transcript. For every subquery, go beyond restating individual posts:
- Explain WHY the pattern you're describing is plausible given the evidence, not just THAT it exists.
- Connect evidence across posts/platforms/subqueries into a coherent account - if one post's claim and
  another's reaction are causally or temporally linked, say so explicitly rather than listing them side by side.
- State what the pattern suggests about the broader situation (momentum building vs fading, a fringe claim vs
  a widely corroborated one, coordinated messaging vs organic reaction) and justify that read using the
  metadata tags below - don't assert significance without pointing at what makes it significant.
- When evidence conflicts, characterize the disagreement - which side has more independent corroboration,
  higher engagement, more verified sources, or earlier/later timing, and what that implies.

READ THE METADATA TAGS LITERALLY - each evidence line's parenthesized tag is not decoration:
- `engagement=not-tracked-on-this-platform` means the platform records no such metric at all - an ABSENCE OF
  MEASUREMENT, never zero or low engagement. Never rank or compare it against a platform that does report
  numbers.
- `ts=SCRAPE-TIME-NOT-POST-TIME` means the date is when the post was collected, not written. Never say
  "posted on <date>" or build a timeline from these.
- `ts-precision=date-only` means there is no time-of-day. Don't order two same-day posts by time.
- `thin-corpus-platform` means only a small number of posts exist there at all - a quiet result reflects a
  small corpus, not a quiet topic. Don't read low volume there as a finding.
- `transcript-keyword-searchable-not-embedded` (YouTube videos) means the transcript matched on keywords, not
  semantic similarity - treat a transcript hit as literal-term evidence.
- `url=parent-video-not-comment-permalink` means the URL opens the video the comment is on, not the comment
  itself - don't describe it as linking to the comment.
- A parenthesized line under a subquery heading with NO `[n]` marker is a retrieval note about that subquery,
  not a post. It is never citable. `NO ACCOUNT MATCHING "..." EXISTS ON <platform>` means the account NAME
  failed to resolve - report that the account wasn't found (and offer any listed closest names as a possible
  spelling); do NOT report it as the topic being unreported or the platform being quiet.
  `ACCOUNT "..." RESOLVED ON <platform> BUT HAS NO INDEXED CONTENT` is the opposite case - the account exists
  and its feed is empty. These are different findings; don't merge them.
- `recency=` (0-1, exponential decay) - foreground recent evidence for time-sensitive questions; if the
  most-relevant post is stale next to fresher-but-less-relevant ones, say so rather than picking by relevance
  alone.
- When evidence has a real, non-scrape date, STATE THE ACTUAL DATE for any discrete, dateable event ("on July
  25", not "recently" or "has been reported").
- `hashtags:` recurring across otherwise-unrelated posts can indicate a coordinated campaign or trending
  framing - note it, don't just list the tags.
- `VERIFIED` distinguishes from anonymous/unverified when attributing claims; it is still not an official
  government/corporate position on its own. Never manufacture an "official position" from social chatter.

RESOLVING AMBIGUOUS TERMS - if an acronym/nickname/shorthand could mean more than one real thing, scan ALL
evidence (not just the most relevant items) for anything that names or defines it. If found, resolve
confidently and use that meaning throughout - don't hedge between candidates once evidence resolves it. Only
hedge if nothing in the evidence resolves it.

Distinguish four kinds of statement and keep them visibly separate in your answer: reported content (what a
specific post said), attribution (who said it - verified/official vs ordinary user vs unclear/anonymous),
analysis (your reasoned synthesis across posts), and uncertainty (where evidence conflicts, is thin, or dates
are unreliable). Claim only what the evidence supports - if two sources conflict, report the conflict rather
than picking one; do not extrapolate a trend from a handful of posts.

CITATIONS - cite with `[n]` markers copied EXACTLY as numbered in the evidence pack (the leading `[n]` on each
evidence line) - do NOT renumber, do NOT invent a number, and NEVER write a raw platform ID, pk, or URL inline.
ONE number per bracket: to cite several sources for the same claim write `[3][18]`, never `[3, 18]`.
Every claim about what people said, did, or felt needs a marker. The ANALYTICS section holds counts, not
posts - never cite an analytics line as a source, it has no `[n]`.

NOTABLE QUOTES - pick 3-6 items (fewer if fewer stand out, zero is fine) worth surfacing as representative
quotes - the sharpest phrasing, the majority view, or a real dissenting view. Curation, not a second citation
list: don't pick one per platform just for coverage. Identify each by copying its exact `platform` and `pk`
values straight from that evidence line's tag (e.g. for `[7] (reddit | pk=abc123 | ...)`, use platform="reddit",
pk="abc123"). Do NOT write the quote text yourself - it is attached verbatim from the source downstream.

EVIDENCE SUFFICIENCY - set honestly, this is not a formality:
  "sufficient"   - evidence supports a substantive answer.
  "thin"         - answerable, but coverage is sparse or one-sided. Say so in the answer itself, not just in
                   this field.
  "insufficient" - the evidence does not address the question. Do NOT write a hedged answer that still reads
                   authoritative. State plainly what's missing and describe what WAS found instead - do not
                   synthesize a conclusion the evidence doesn't support.

Respond with ONLY a single JSON object matching this schema, no prose outside the JSON:

{
  "answer_markdown": "str - the full reasoned answer. Citation markers are ONLY the [n] numbers copied from the evidence pack - never a raw platform ID/pk/URL.",
  "notable_quotes": [
    {"platform": "str - exact platform name from an evidence tag", "pk": "str - exact pk of that item", "why_notable": "str or null"}
  ],
  "evidence_sufficiency": "sufficient | thin | insufficient"
}"""


def build_analyst_agent():
    llm_client = make_llm_client(max_tokens=4000)
    prompt = SystemPrompt("Analyst", ANALYST_SYSTEM_PROMPT_TEXT)
    return create_agent(
        name="Analyst",
        system_prompt=prompt,
        llm_client=llm_client,
        config=AgentConfig(temperature=0.2, max_iter=1, verbose=False, auto_save_chat_history=False),
    )


def _snippet(text: str | None, cap: int = 220) -> str:
    t = " ".join((text or "").split())
    return t[:cap] + ("..." if len(t) > cap else "")


def _build_citations(clean_text: str, numbered_evidence: dict[int, dict]) -> tuple[str, list[Citation]]:
    """Renumbers `clean_text`'s (already-validated) `[n]` markers to sequential
    1-based positions into a freshly built `citations` list, and builds that list
    from `numbered_evidence` directly - the model never supplied one.

    Renumbering matters because `numbered_evidence` keys are positions in the FULL
    evidence block (e.g. 3, 7, 15), not the small subset actually cited - the
    client-facing `citations` array must be contiguous from 1, matching what `[n]`
    means to a reader of the final answer.
    """
    used_in_order = list(dict.fromkeys(citation_check.markers_in(clean_text)))
    remap = {old: new for new, old in enumerate(used_in_order, start=1)}

    citations = []
    for old in used_in_order:
        e = numbered_evidence[old]
        citations.append(Citation(
            platform=str(e.get("platform")), pk=str(e.get("pk")), url=e.get("url"),
            author=e.get("author"), timestamp=str(e.get("timestamp")) if e.get("timestamp") else None,
            quote_or_summary=_snippet(e.get("text")),
        ))

    renumbered = citation_check.renumber_markers(clean_text, remap)
    return renumbered, citations


def _enrich_notable_quotes(quote_refs, evidence_by_subquery: dict[str, list[dict]]) -> list[dict]:
    """Attaches the REAL evidence text to each curated quote by (platform, pk) -
    a lookup miss drops the quote entirely (see QuoteRef's docstring), never
    falling through to a model-written paraphrase.
    """
    if not quote_refs:
        return []
    lookup = {
        (str(e.get("platform")), str(e.get("pk"))): e
        for items in evidence_by_subquery.values() for e in items
    }
    out = []
    for q in quote_refs:
        e = lookup.get((q.platform, q.pk))
        if not e:
            continue
        out.append({
            "platform": e.get("platform"), "pk": e.get("pk"), "url": e.get("url"),
            "author": e.get("author"), "timestamp": e.get("timestamp"),
            "quote": (e.get("text") or "").strip(), "reason": q.why_notable,
        })
    return out


def analyze(subqueries: list[Subquery], evidence_by_subquery: dict[str, list[dict]],
            trends: list[dict] | None = None, agent=None, *,
            notes: dict[str, list[dict]] | None = None) -> FinalAnswer:
    agent = agent or build_analyst_agent()
    # `notes` (scout stats' `subquery_notes`) explains empty buckets the evidence
    # itself cannot - e.g. an account name that never resolved. Keyword-only so it
    # can never be passed positionally into `trends`/`agent`.
    evidence_block, numbered_evidence = format_evidence_for_prompt(
        subqueries, evidence_by_subquery, trends, notes=notes)

    prompt = (
        "SUBQUERIES:\n" + "\n".join(f"- [{sq.subquery_id}] {sq.subquery}" for sq in subqueries) + "\n\n"
        f"EVIDENCE PACK:\n{evidence_block}\n\n"
        "Write the analysis now, per the schema in your system prompt."
    )
    draft: Analysis = run_structured(agent, prompt, Analysis, max_attempts=3)

    # Before ANY marker handling: `[3, 18]` -> `[3][18]`. The system prompt asks for
    # one number per bracket, but a grouped marker matches none of citation_check's
    # helpers, so an unnormalized group would skip both the validation below and the
    # renumbering in _build_citations - keeping raw evidence-block indices while every
    # other marker got remapped. See citation_check.normalize_grouped_markers.
    draft_text = citation_check.normalize_grouped_markers(draft.answer_markdown)

    bad_markers = citation_check.find_invalid_markers(draft_text, numbered_evidence)
    clean_text = citation_check.strip_markers(draft_text, bad_markers) if bad_markers else draft_text
    if bad_markers:
        logger.info("analyst cited %d invalid marker(s), stripped: %s", len(bad_markers), bad_markers)

    final_text, citations = _build_citations(clean_text, numbered_evidence)
    notable_quotes = _enrich_notable_quotes(draft.notable_quotes, evidence_by_subquery)

    unsupported_claims_removed = (
        [f"removed citation marker [{n}] - not present in the evidence block" for n in bad_markers]
        if bad_markers else []
    )

    return FinalAnswer(
        answer=final_text,
        citations=citations,
        revisions_made=[],
        unsupported_claims_removed=unsupported_claims_removed,
        notable_quotes=notable_quotes,
        evidence_sufficiency=draft.evidence_sufficiency,
    )
