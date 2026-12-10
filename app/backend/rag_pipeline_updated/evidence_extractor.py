"""T51: deterministic evidence passage extraction (src T50+T51 folded).

Reduces a hit's full ``chunk_text`` (the article body at article grain, the
chunk body at chunk grain) down to the sentences/paragraphs most relevant to
the subqueries that retrieved it, before ``reasoning.render_evidence_payload``
ever puts it in the synthesis payload. No LLM call is involved: passages are
split and scored with a deterministic term-overlap heuristic, so the same
``EvidencePack`` always yields the same selection in the same order.

Architect ruling (plan.md T51): every identity/display field on
``EvidenceCard``/``EvidencePassage`` is read straight off an already
profile-resolved ``SearchHit`` -- ``hit.doc_id`` / ``hit.sourceurl`` /
``hit.heading`` / ``hit.source_domain`` / ``hit.chunk_text``, all populated by
``SearchHit.from_opensearch`` via ``IndexGrainProfile.field_map`` -- never
``hit.source["title"]`` / ``hit.source["url"]`` directly. That keeps this
module correct across index grains, including the pending T42 chunk-grain
removal.

Budget: this module owns only ``max_passages_per_chunk`` (how many passages
survive per hit). The per-hit character budget and the overall evidence
character budget are NOT reimplemented here -- callers pass in
``EvidenceRenderConfig.max_chars_per_chunk`` for the per-passage split and
``render_evidence_payload`` keeps enforcing ``max_total_chars`` exactly as it
did before this task, over the (now shorter) extracted text.

Review #052 fix pass (T51):
 1. Extraction is now gated by ``EvidenceRenderConfig.extraction_enabled`` --
    the disabled path in ``reasoning.render_evidence_payload`` is untouched,
    byte-identical pre-T51 legacy rendering.
 2. Passages are never mid-sentence character slices: ``truncate_without_
    fragment`` only keeps complete sentences within a budget.
 3. Selection is per attributed subquery/branch (round 1: each subquery's own
    best-scoring, still-unselected passage is reserved, in deterministic
    subquery-id order; round 2 fills any remaining capacity by score), not a
    single global ranking over one merged term union. Subquery term sets now
    also include ``expected_evidence``.
 4. The article's first (lead) passage is reserved as a fallback, and an
    ``evidence_extraction:low_confidence:<doc_id>`` note is raised, whenever
    every selected passage scored 0.0 against every attributed subquery.

Review #053 fix pass (T51):
 5. ``truncate_without_fragment`` skips an oversized atomic sentence (returns
    ``""``) instead of returning it whole, so the per-hit character budget is
    a hard cap, never a rare bounded overage.
 6. Paragraphs longer than the budget are split into sentence-level
    candidates (exact offsets, via ``_expand_oversized_span``) before
    scoring, so query terms in a paragraph's later sentences remain
    selectable instead of being truncated away before selection ever runs.

Review #054 fix pass (T51):
 7. ``build_evidence_card`` now takes the full per-hit ``max_chars_per_chunk``
    budget directly (not ``max_chars_per_chunk // max_passages_per_chunk``
    pre-divided by the caller) -- a single relevant complete sentence that
    fits the aggregate budget is no longer skipped just because it's larger
    than an arbitrary equal share of it.
 8. Selection is budget-aware: every candidate add (round 1 reservation,
    round 2 fill, and the lead fallback) is checked against the aggregate
    rendered length -- ``sum(len(p.text) for p in passages) + 2 *
    (len(passages) - 1)``, accounting for the ``"\\n\\n"`` separators
    ``EvidenceCard.text`` joins with -- so the final joined text can never
    exceed ``max_chars_per_chunk`` and a reserved per-subquery passage is
    never silently dropped by a later outer-truncation step in
    ``reasoning.render_evidence_payload``.

Review #055 fix pass (T51):
 9. Round-1 reservation is no longer strict subquery-order greedy: it was
    possible for an early subquery's largest-fitting candidate to consume
    the whole aggregate budget and leave no room for a later subquery whose
    only feasible candidate -- or a smaller candidate for the earlier
    subquery -- would have let both fit. ``_joint_subquery_reservation``
    replaces it with a deterministic bounded backtracking search that
    maximizes the number of attributed subqueries covered under the exact
    same hard budget (including join-separator overhead), tie-broken by
    total matched score, before round 2 and the lead fallback run
    unchanged. Search size is bounded (``_MAX_RESERVATION_CANDIDATES``
    alternatives considered per subquery, ``_MAX_RESERVATION_SEARCH_NODES``
    total nodes visited) with a greedy completion fallback past the node
    cap, so runtime stays bounded regardless of plan size.
 10. ``EvidenceCard.low_confidence`` is now also set when at least one
     attributed subquery had a candidate that scored > 0.0 against it
     somewhere in the hit, but the joint budget search still could not fit
     any of them into the final selection -- i.e. real, findable evidence
     for that subquery had to be dropped purely to respect the hard
     character budget. This is a new, additional trigger; the original
     "every selected passage scored 0.0" trigger (review #052 finding 4) is
     unchanged.

Review #056 fix pass (T51):
 11. The search's early-exit once ``max_passages`` reservations were used up
     also skipped checking whether a later subquery was freely covered by an
     already-selected candidate -- so a solution that in fact covered more
     subqueries for the same budget could lose a tie-break to one that
     didn't, because the extra free coverage was never observed. The walk
     now always continues through every subquery checking free coverage,
     only skipping the "reserve a *new* candidate" branch once the budget of
     reserved slots is spent.
 12. The fixed top-5-by-score cap on each subquery's candidate list is
     replaced by ``_dominance_frontier``: the (min length, max score)
     skyline over that subquery's own score>0.0 candidates. A candidate is
     dropped only when another candidate for the same subquery is both no
     worse in score and no larger, so the one short, lower-scoring candidate
     that happens to be the ONLY one able to fit jointly alongside another
     subquery's reservation is never discarded. Frontier size is bounded by
     the subquery's own distinct achievable score count, not an arbitrary
     cutoff. The node-budget fallback (pathological plan sizes only) is
     explicitly documented as best-effort past that point, not
     maximum-coverage-guaranteed -- only the search proper carries that
     guarantee.

Review #057 fix pass (T51):
 13. Finding 12's per-subquery scalar dominance was unsound: a candidate
     scoring lower for its OWN subquery than another candidate could still
     be the only one providing FREE joint coverage of a second subquery,
     but the scalar frontier dropped it before the joint search ever saw
     it. ``_dominance_frontier`` is replaced by ``_joint_dominance_frontier``,
     a single skyline computed over each candidate's full cross-subquery
     score VECTOR (one score per attributed subquery) plus length; a
     candidate is dropped only when another candidate is no worse across
     every subquery's score AND no larger, so a candidate that is uniquely
     necessary for any subquery (alone or jointly with another) is never
     discarded. Per-subquery ranked lists are now derived from this shared
     frontier.
 14. The tie-break's ``total_score`` summed matched scores by iterating the
     ``covered`` frozenset directly, whose iteration order depends on
     ``PYTHONHASHSEED``; since float addition is not associative, two
     equal-coverage alternatives with close fractional scores could compare
     differently -- and therefore select a different final passage --
     across process invocations. Fixed to sum over ``sorted(covered)`` so
     summation order, and therefore the result, is identical regardless of
     hash seed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from .contracts import QueryPlan, Subquery
from .retrieval import EvidenceChunk

# Blank-line-separated paragraphs.
_PARAGRAPH_SPLIT = re.compile(r"\n\s*\n+")
# Sentence boundary: punctuation followed by whitespace and a capital/digit/
# quote start -- imperfect (abbreviations, decimals) but deterministic, and
# extraction only needs "a reasonable span", not a linguistically perfect one.
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'‘“])")
_WORD_SPLIT = re.compile(r"[a-z0-9]+")

_STOPWORDS = frozenset(
    {
        "the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "is",
        "are", "was", "were", "be", "been", "being", "by", "with", "as",
        "at", "from", "that", "this", "these", "those", "it", "its",
        "into", "about", "over", "after", "before", "between", "than",
        "then", "will", "would", "could", "should", "can", "may", "might",
        "has", "have", "had", "not", "what", "which", "who", "whom",
        "when", "where", "why", "how", "did", "does", "do",
    }
)


def _words(text: str) -> list[str]:
    return _WORD_SPLIT.findall(text.lower())


def extract_query_terms(*texts: str) -> frozenset[str]:
    """Deterministic lowercase term set from question/keyword/entity text.

    Terms shorter than 3 characters and common stopwords are dropped so
    scoring isn't dominated by function words shared with almost any span.
    """
    terms: set[str] = set()
    for text in texts:
        if not text:
            continue
        for word in _words(text):
            if len(word) >= 3 and word not in _STOPWORDS:
                terms.add(word)
    return frozenset(terms)


def _subquery_terms(subquery: Subquery, original_query: str) -> frozenset[str]:
    """One subquery's own term set: question + keyword_query + entities +
    expected_evidence + the overall original query (review #052 finding 3 --
    expected_evidence is new; it wasn't scored before this fix pass)."""
    texts = [original_query, subquery.question, subquery.keyword_query]
    texts.extend(subquery.entities_and_aliases)
    texts.extend(subquery.expected_evidence)
    return extract_query_terms(*texts)


def query_terms_for_subqueries(plan: QueryPlan, subquery_ids: Sequence[str]) -> frozenset[str]:
    """Union of query terms for the subqueries that attributed this chunk.

    Falls back to every subquery in the plan when none of ``subquery_ids``
    matches one in ``plan`` (e.g. a seed chunk with no subquery attribution),
    so extraction never silently scores against an empty term set for a plan
    that does have subqueries. Kept as a standalone helper for callers that
    only need one merged term set (e.g. tests); ``build_evidence_card`` uses
    ``_terms_by_attributed_subquery`` instead so it can select per subquery.
    """
    terms_by_subquery = _terms_by_attributed_subquery(plan, subquery_ids)
    merged: set[str] = set()
    for terms in terms_by_subquery.values():
        merged |= terms
    return frozenset(merged)


def _terms_by_attributed_subquery(
    plan: QueryPlan, subquery_ids: Sequence[str]
) -> dict[str, frozenset[str]]:
    """Map each attributed subquery id to its OWN term set (review #052
    finding 3), so passage selection can reserve evidence per subquery
    instead of scoring against one merged union where an irrelevant-but-
    high-overlap passage for one branch can displace the only relevant
    passage for another. Falls back to every subquery in the plan when none
    of ``subquery_ids`` matches (unattributed chunk)."""
    all_subqueries = {
        subquery.id: subquery
        for branch in plan.analysis_branches
        for subquery in branch.subqueries
    }
    wanted = sorted({sid for sid in subquery_ids if sid in all_subqueries})
    if not wanted:
        wanted = sorted(all_subqueries)
    return {sid: _subquery_terms(all_subqueries[sid], plan.original_query) for sid in wanted}


@dataclass(frozen=True)
class EvidencePassage:
    """One deterministically-selected span of a hit's ``chunk_text``.

    ``start_offset``/``end_offset`` are character offsets into the source
    hit's own (already profile-resolved) ``chunk_text``, so a passage always
    maps back to an exact span of the source article/chunk, never to a
    reconstructed or rewritten string. ``matched_subquery_ids`` records which
    attributed subqueries this passage's text actually scores against (empty
    when it was included only as the low-confidence lead fallback).
    """

    text: str
    start_offset: int
    end_offset: int
    score: float
    matched_subquery_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.start_offset < 0 or self.end_offset < self.start_offset:
            raise ValueError(
                "EvidencePassage offsets must satisfy 0 <= start_offset <= end_offset"
            )


@dataclass(frozen=True)
class EvidenceCard:
    """A hit's reduced, citation-identity-preserving evidence surface.

    Every identity/display field is read straight off the already
    profile-resolved ``SearchHit`` (never ``hit.source[...]`` directly), and
    identity is keyed on ``doc_id`` -- never a grain-specific shape.
    ``low_confidence`` is True when every selected passage scored 0.0 against
    every attributed subquery (review #052 finding 4) -- callers surface this
    as an ``evidence_extraction:low_confidence:<doc_id>`` degradation note.
    """

    doc_id: str
    article_id: int | str
    sourceurl: str
    source_domain: str | None
    heading: str
    context_role: str
    subquery_ids: tuple[str, ...]
    passages: tuple[EvidencePassage, ...]
    low_confidence: bool = False

    @property
    def text(self) -> str:
        """Passages joined in source order, ready for payload rendering."""
        return "\n\n".join(passage.text for passage in self.passages)

    @property
    def total_chars(self) -> int:
        return sum(len(passage.text) for passage in self.passages)


def _spans_from_boundaries(text: str, boundaries: Sequence[tuple[int, int]]) -> list[tuple[str, int, int]]:
    """Trim each raw ``(start, end)`` span's whitespace, keeping offsets exact."""
    spans: list[tuple[str, int, int]] = []
    for start, end in boundaries:
        raw = text[start:end]
        stripped = raw.strip()
        if not stripped:
            continue
        left_pad = raw.index(stripped)
        span_start = start + left_pad
        span_end = span_start + len(stripped)
        spans.append((stripped, span_start, span_end))
    return spans


def _paragraph_boundaries(text: str) -> list[tuple[int, int]]:
    boundaries: list[tuple[int, int]] = []
    cursor = 0
    for match in _PARAGRAPH_SPLIT.finditer(text):
        if match.start() > cursor:
            boundaries.append((cursor, match.start()))
        cursor = match.end()
    if cursor < len(text):
        boundaries.append((cursor, len(text)))
    return boundaries


def _sentence_boundaries(text: str) -> list[tuple[int, int]]:
    boundaries: list[tuple[int, int]] = []
    cursor = 0
    for match in _SENTENCE_SPLIT.finditer(text):
        boundaries.append((cursor, match.start()))
        cursor = match.end()
    boundaries.append((cursor, len(text)))
    return boundaries


def split_into_passages(text: str) -> list[tuple[str, int, int]]:
    """Deterministically split ``text`` into ``(text, start_offset, end_offset)``
    spans in reading order.

    Paragraphs (blank-line separated) are used as the unit when the text has
    more than one; a single-paragraph (or paragraph-less) text falls back to
    sentence splitting so a single long chunk still yields multiple
    candidate passages to score and select from.
    """
    if not text:
        return []
    paragraph_boundaries = _paragraph_boundaries(text)
    if len(paragraph_boundaries) > 1:
        return _spans_from_boundaries(text, paragraph_boundaries)
    return _spans_from_boundaries(text, _sentence_boundaries(text))


def _expand_oversized_span(
    text: str, start: int, max_chars_per_chunk: int
) -> list[tuple[str, int, int]]:
    """Break one paragraph-level span longer than ``max_chars_per_chunk``
    into sentence-level sub-spans with exact absolute offsets (review #053
    finding 2). Without this, an oversized paragraph is truncated to its
    leading prefix before scoring even runs, so query terms in its later,
    complete sentences are never candidates and can be silently dropped from
    the evidence. A span already within budget is returned unchanged.
    """
    if len(text) <= max_chars_per_chunk:
        return [(text, start, start + len(text))]
    return [
        (sub_text, start + sub_start, start + sub_end)
        for sub_text, sub_start, sub_end in _spans_from_boundaries(text, _sentence_boundaries(text))
    ]


def truncate_without_fragment(text: str, max_chars: int) -> str:
    """Fit ``text`` within ``max_chars`` using only complete sentences
    (review #052 finding 2) -- never a mid-sentence character slice.

    Returns the longest prefix of ``text`` consisting of whole sentences
    whose length is ``<= max_chars``. If even the first sentence alone
    exceeds the budget, no sentence fits within the budget without
    fragmenting it, so the empty string is returned (review #053 finding 1
    -- an oversized atomic sentence must be skipped, never returned whole,
    or the hard per-hit character budget stops being hard). The result is
    always an exact prefix of ``text`` (``text[:len(result)] == result``),
    so offsets built from it stay exact.
    """
    if len(text) <= max_chars:
        return text
    end = 0
    for _, seg_end in _sentence_boundaries(text):
        if seg_end <= max_chars:
            end = seg_end
        else:
            break
    return text[:end]


def _score_passage(passage_text: str, query_terms: frozenset[str]) -> float:
    """Fraction of ``query_terms`` present in ``passage_text`` (0.0 when either
    side is empty). A coverage ratio rather than a raw hit count so a short,
    dense passage isn't penalized against a long one repeating the same term.
    """
    if not query_terms:
        return 0.0
    words = set(_words(passage_text))
    if not words:
        return 0.0
    return len(words & query_terms) / len(query_terms)


@dataclass(frozen=True)
class _Candidate:
    text: str
    start_offset: int
    end_offset: int


# Defensive circuit breaker for the review #055/#056/#057 joint reservation
# search -- see module docstring fix pass 9/11/13. Not expected to trigger
# for realistic plans (see ``_joint_dominance_frontier`` below for why the
# per-subquery branching factor stays naturally small); if it does, the
# fallback below is explicitly best-effort, not maximum-coverage-guaranteed
# (review #056 finding 2).
_MAX_RESERVATION_SEARCH_NODES = 20000


def _joint_dominance_frontier(
    subquery_ids: Sequence[str],
    terms_by_subquery: dict[str, frozenset[str]],
    candidates: Sequence[_Candidate],
) -> list[int]:
    """Every candidate with score>0.0 for at least one attributed subquery,
    minus the ones that can never be uniquely necessary for a joint fit
    against ANY subquery (review #056 finding 2, corrected by review #057
    finding 1).

    The review #056 fix pass computed this frontier per subquery using only
    that subquery's OWN score, which is unsound: a candidate can score lower
    than another candidate for its own subquery while uniquely providing
    FREE coverage of a second subquery. With a scalar per-subquery frontier,
    that candidate could be dropped from its own subquery's ranked list
    (dominated there in isolation) and would then never be considered for
    reservation at all -- silently losing the one joint solution that covers
    both subqueries from a single slot.

    Dominance must therefore be evaluated over the full cross-subquery score
    vector, not one subquery's scalar score. Candidate A is safe to drop
    only when some other candidate B has both a length <= A's length AND a
    score >= A's score against EVERY attributed subquery (not just A's
    "own" one): any joint solution using A can then always use B instead
    without losing coverage of any subquery or increasing rendered length.
    This is the (min length, max score-vector) skyline/Pareto frontier over
    all candidates -- no non-dominated candidate is ever discarded, so no
    candidate that is uniquely necessary for covering some subquery (alone
    or jointly with another) is ever lost. Its size is bounded by the
    number of distinct achievable score vectors, not by an arbitrary
    cutoff, so it stays small for realistic plans without needing one.

    Returns frontier indices in ``start_offset`` order; per-subquery ranking
    for the search below is derived from this shared frontier so ordering
    stays deterministic and completeness does not depend on it, since
    ``_joint_subquery_reservation`` keeps the best solution found by strict
    improvement, not by search order.
    """
    vectors = [
        tuple(_score_passage(candidate.text, terms_by_subquery[sid]) for sid in subquery_ids)
        for candidate in candidates
    ]
    lengths = [len(candidate.text) for candidate in candidates]
    eligible = [index for index, vector in enumerate(vectors) if any(v > 0.0 for v in vector)]

    def dominated(index: int) -> bool:
        for other in eligible:
            if other == index:
                continue
            if lengths[other] > lengths[index]:
                continue
            if any(vectors[other][k] < vectors[index][k] for k in range(len(subquery_ids))):
                continue
            strictly_better = lengths[other] < lengths[index] or vectors[other] != vectors[index]
            if not strictly_better:
                # Identical (length, score-vector) twin: break the tie by
                # index so exactly one survives, deterministically.
                strictly_better = other < index
            if strictly_better:
                return True
        return False

    frontier = [index for index in eligible if not dominated(index)]
    frontier.sort(key=lambda i: candidates[i].start_offset)
    return frontier


def _ranked_candidates_for_subquery(
    frontier: Sequence[int],
    terms: frozenset[str],
    candidates: Sequence[_Candidate],
) -> list[int]:
    """Frontier indices with score>0.0 against ``terms``, best-first."""
    return sorted(
        (index for index in frontier if _score_passage(candidates[index].text, terms) > 0.0),
        key=lambda i: (-_score_passage(candidates[i].text, terms), candidates[i].start_offset),
    )


def _joint_subquery_reservation(
    subquery_ids: Sequence[str],
    terms_by_subquery: dict[str, frozenset[str]],
    candidates: Sequence[_Candidate],
    *,
    max_passages: int,
    max_chars_per_chunk: int,
) -> tuple[frozenset[int], frozenset[str]]:
    """Deterministic bounded backtracking search for round-1 reservation.

    Unlike strict subquery-order greedy reservation, this searches jointly
    over which candidate (if any) to reserve for each attributed subquery,
    to maximize the number of subqueries covered under the hard aggregate
    budget (``rendered_len`` below mirrors ``EvidenceCard.text``'s
    ``"\\n\\n".join(...)`` cost exactly, same as review #054). Ties are
    broken by total matched score, then by exploration order, which is
    itself deterministic (subqueries in sorted id order, candidates in
    ``(-score, start_offset)`` order).

    A candidate already selected for an earlier subquery in this search that
    also happens to score > 0.0 against a later subquery covers that
    subquery for free -- no new passage/budget is spent. This is always
    taken when available since it can only help. Review #056 finding 1:
    once ``max_passages`` reserved slots are used up, the search must keep
    walking the remaining subqueries checking ONLY for this free coverage
    (never stopping early) before finalizing -- an already-reserved
    candidate chosen for one subquery can happen to also score > 0.0 for a
    later subquery, and that must still count, or a solution that in fact
    covers more subqueries for the same budget can lose a tie to one that
    doesn't.

    Returns ``(selected_indices, covered_subquery_ids)``.
    """
    joint_frontier = _joint_dominance_frontier(subquery_ids, terms_by_subquery, candidates) if candidates else []
    ranked_by_subquery: dict[str, list[int]] = {
        sid: (
            _ranked_candidates_for_subquery(joint_frontier, terms_by_subquery[sid], candidates)
            if terms_by_subquery[sid]
            else []
        )
        for sid in subquery_ids
    }

    def rendered_len(indices: frozenset[int]) -> int:
        if not indices:
            return 0
        return sum(len(candidates[i].text) for i in indices) + 2 * (len(indices) - 1)

    def total_score(selected: frozenset[int], covered: frozenset[str]) -> float:
        # Review #057 finding 2: iterate subquery ids in a fixed sorted
        # order, never over the raw `covered` frozenset -- frozenset
        # iteration order depends on PYTHONHASHSEED, and float addition is
        # not associative, so summing in hash order could make the
        # tie-break comparison (and therefore the final selection) vary
        # across process invocations for equal-coverage alternatives with
        # close fractional scores.
        return sum(
            max(
                (_score_passage(candidates[i].text, terms_by_subquery[sid]) for i in selected),
                default=0.0,
            )
            for sid in sorted(covered)
        )

    best: dict[str, frozenset] = {"selected": frozenset(), "covered": frozenset()}
    nodes = 0

    def better(selected: frozenset[int], covered: frozenset[str]) -> bool:
        if len(covered) != len(best["covered"]):
            return len(covered) > len(best["covered"])
        return total_score(selected, covered) > total_score(best["selected"], best["covered"])

    def search(pos: int, selected: frozenset[int], covered: frozenset[str]) -> bool:
        """Returns False once the node budget is exhausted (search must stop)."""
        nonlocal nodes
        nodes += 1
        if better(selected, covered):
            best["selected"] = selected
            best["covered"] = covered
        if nodes >= _MAX_RESERVATION_SEARCH_NODES:
            return False
        if pos >= len(subquery_ids):
            return True
        sid = subquery_ids[pos]
        terms = terms_by_subquery[sid]
        if not terms:
            return search(pos + 1, selected, covered)
        if any(_score_passage(candidates[i].text, terms) > 0.0 for i in selected):
            return search(pos + 1, selected, covered | {sid})
        # No free coverage available for this subquery. If every reservation
        # slot is already spent, no new candidate can be added for it either
        # -- move on (still checking later subqueries for free coverage),
        # rather than stopping the walk altogether (review #056 finding 1).
        if len(selected) >= max_passages:
            return search(pos + 1, selected, covered)
        if not search(pos + 1, selected, covered):
            return False
        for index in ranked_by_subquery[sid]:
            if index in selected:
                continue
            candidate_selected = selected | {index}
            if len(candidate_selected) > max_passages:
                continue
            if rendered_len(candidate_selected) > max_chars_per_chunk:
                continue
            if not search(pos + 1, candidate_selected, covered | {sid}):
                return False
        return True

    finished = search(0, frozenset(), frozenset())
    if not finished:
        # Node budget exhausted (pathological plan size, not expected in
        # practice -- see _joint_dominance_frontier). Best-effort completion from
        # the best partial solution found so far: greedily walk the
        # remaining subqueries taking free coverage or the first still-
        # fitting dominance-frontier candidate. This is explicitly NOT
        # maximum-coverage-guaranteed past this point (review #056 finding
        # 2) -- only the exact search above carries that guarantee.
        selected = set(best["selected"])
        covered = set(best["covered"])
        for sid in subquery_ids:
            if sid in covered or len(selected) >= max_passages:
                continue
            terms = terms_by_subquery[sid]
            if not terms:
                continue
            if any(_score_passage(candidates[i].text, terms) > 0.0 for i in selected):
                covered.add(sid)
                continue
            for index in ranked_by_subquery[sid]:
                if index in selected:
                    continue
                if rendered_len(frozenset(selected | {index})) <= max_chars_per_chunk:
                    selected.add(index)
                    covered.add(sid)
                    break
        best["selected"] = frozenset(selected)
        best["covered"] = frozenset(covered)

    return best["selected"], best["covered"]


def build_evidence_card(
    chunk: EvidenceChunk,
    plan: QueryPlan,
    *,
    max_passages: int,
    max_chars_per_chunk: int,
) -> EvidenceCard:
    """Select up to ``max_passages`` passages from ``chunk.hit.chunk_text``,
    never exceeding the aggregate ``max_chars_per_chunk`` budget once joined
    by ``EvidenceCard.text``'s ``"\\n\\n"`` separators (review #054).

    Selection (review #052 finding 3): round 1 reserves each attributed
    subquery's own best-scoring, still-unselected, budget-fitting passage in
    deterministic subquery-id order (so one branch's only relevant passage
    can't be displaced by another branch's); round 2 fills any remaining
    capacity by best overall score, ties broken by source order. The final
    selection is re-sorted into source order so the rendered text reads
    naturally.

    Finding 4: if every selected passage ends up scoring 0.0 against every
    attributed subquery (a "low confidence" extraction), the article's first
    passage is swapped in as a fallback so the opening context is never lost,
    and ``EvidenceCard.low_confidence`` is set.

    Review #054 finding 1: each candidate is fitted against the full
    ``max_chars_per_chunk`` budget, not an equal share of it divided by
    ``max_passages`` -- a single relevant complete sentence within the
    aggregate budget is never skipped just because it's bigger than
    ``max_chars_per_chunk // max_passages``.

    Review #054 finding 2: every candidate added to the selection (both
    rounds and the lead fallback) is checked against the rendered aggregate
    length including join-separator overhead, so the joined ``EvidenceCard
    .text`` this function returns already fits ``max_chars_per_chunk`` --
    ``render_evidence_payload``'s outer truncation step never has to drop a
    reserved per-subquery passage to re-enforce the budget.
    """
    if max_passages < 1:
        raise ValueError("max_passages must be a positive integer")
    if max_chars_per_chunk < 1:
        raise ValueError("max_chars_per_chunk must be a positive integer")

    hit = chunk.hit
    raw_spans = split_into_passages(hit.chunk_text)
    if not raw_spans:
        return EvidenceCard(
            doc_id=hit.doc_id,
            article_id=hit.article_id,
            sourceurl=hit.sourceurl,
            source_domain=hit.source_domain,
            heading=hit.heading,
            context_role=chunk.context_role,
            subquery_ids=chunk.subquery_ids,
            passages=(),
            low_confidence=True,
        )

    expanded_spans: list[tuple[str, int, int]] = []
    for passage_text, start, _ in raw_spans:
        expanded_spans.extend(_expand_oversized_span(passage_text, start, max_chars_per_chunk))

    candidates = [
        _Candidate(text=fitted, start_offset=start, end_offset=start + len(fitted))
        for passage_text, start, _ in expanded_spans
        if (fitted := truncate_without_fragment(passage_text, max_chars_per_chunk))
    ]
    if not candidates:
        # Every candidate span was an oversized atomic sentence that had to
        # be skipped (review #053 finding 1) -- same degraded shape as no
        # spans at all, rather than indexing into an empty candidate list.
        return EvidenceCard(
            doc_id=hit.doc_id,
            article_id=hit.article_id,
            sourceurl=hit.sourceurl,
            source_domain=hit.source_domain,
            heading=hit.heading,
            context_role=chunk.context_role,
            subquery_ids=chunk.subquery_ids,
            passages=(),
            low_confidence=True,
        )
    terms_by_subquery = _terms_by_attributed_subquery(plan, chunk.subquery_ids)

    def best_score(index: int) -> float:
        if not terms_by_subquery:
            return 0.0
        return max(_score_passage(candidates[index].text, terms) for terms in terms_by_subquery.values())

    def rendered_len(indices: Sequence[int]) -> int:
        # Mirrors EvidenceCard.text's "\n\n".join(...) exactly (review #054
        # finding 2) -- the join separators cost 2 chars each, between
        # passages, regardless of selection order.
        if not indices:
            return 0
        return sum(len(candidates[i].text) for i in indices) + 2 * (len(indices) - 1)

    def fits_after_adding(current: set[int], new_index: int) -> bool:
        return rendered_len((*current, new_index)) <= max_chars_per_chunk

    # Round 1 (review #055 finding 1): deterministic bounded backtracking
    # search over subquery -> candidate assignments jointly, instead of
    # strict subquery-order greedy reservation -- so an early subquery's
    # largest-fitting candidate can no longer silently starve the budget
    # for a later subquery whose only feasible candidate (or a smaller
    # candidate for the earlier subquery) would have let both fit.
    reserved, _reserved_covered = _joint_subquery_reservation(
        sorted(terms_by_subquery),
        terms_by_subquery,
        candidates,
        max_passages=max_passages,
        max_chars_per_chunk=max_chars_per_chunk,
    )
    selected: set[int] = set(reserved)

    # Round 2: fill remaining capacity by best overall score, source-order
    # ties, skipping any candidate that would blow the aggregate budget.
    if len(selected) < max_passages:
        for index in sorted(
            (i for i in range(len(candidates)) if i not in selected),
            key=lambda i: (-best_score(i), candidates[i].start_offset),
        ):
            if len(selected) >= max_passages:
                break
            if fits_after_adding(selected, index):
                selected.add(index)

    low_confidence = all(best_score(i) <= 0.0 for i in selected) if selected else True

    # Finding 4: reserve the lead passage as a fallback on low confidence.
    # Candidate 0's own text was already fitted to max_chars_per_chunk above,
    # so it always fits alone; swap out the worst (latest source-order)
    # reserved passage first if there's no free slot and it still fits.
    if low_confidence and 0 not in selected:
        if len(selected) < max_passages and fits_after_adding(selected, 0):
            selected.add(0)
        elif selected:
            worst = max(selected, key=lambda i: candidates[i].start_offset)
            candidate_selection = selected - {worst}
            if fits_after_adding(candidate_selection, 0):
                selected = candidate_selection
                selected.add(0)
        else:
            selected.add(0)

    # Review #055 finding 10: a subquery with real, findable evidence
    # somewhere in this hit (a candidate that scored > 0.0 against it) that
    # still didn't make it into the final selection means that evidence was
    # dropped purely to respect the hard character budget -- surfaced as an
    # additional low_confidence trigger alongside the original all-zero-score
    # case (review #052 finding 4).
    coverable = {
        sid
        for sid, terms in terms_by_subquery.items()
        if terms and any(_score_passage(c.text, terms) > 0.0 for c in candidates)
    }
    final_covered = {
        sid
        for sid, terms in terms_by_subquery.items()
        if terms and any(_score_passage(candidates[i].text, terms) > 0.0 for i in selected)
    }
    if coverable - final_covered:
        low_confidence = True

    ordered_indices = sorted(selected, key=lambda i: candidates[i].start_offset)
    passages = tuple(
        EvidencePassage(
            text=candidates[i].text,
            start_offset=candidates[i].start_offset,
            end_offset=candidates[i].end_offset,
            score=best_score(i),
            matched_subquery_ids=tuple(
                sorted(
                    sid
                    for sid, terms in terms_by_subquery.items()
                    if _score_passage(candidates[i].text, terms) > 0.0
                )
            ),
        )
        for i in ordered_indices
    )
    return EvidenceCard(
        doc_id=hit.doc_id,
        article_id=hit.article_id,
        sourceurl=hit.sourceurl,
        source_domain=hit.source_domain,
        heading=hit.heading,
        context_role=chunk.context_role,
        subquery_ids=chunk.subquery_ids,
        passages=passages,
        low_confidence=low_confidence,
    )
