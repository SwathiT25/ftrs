"""Coverage-aware global evidence selection (T50, source doc Phase 3, §8.1-8.3).

Replaces the previous purely round-robin/RRF-score global merge
(``retrieval._merge_global_seeds``) with a three-pass selector:

1. Mandatory branch coverage -- every analysis branch gets its best available
   candidate before anything else is picked.
2. Corroboration -- CRITICAL-importance branches get a second, independently
   sourced (different domain) candidate where one exists.
3. Marginal utility -- the remaining slots (up to the unchanged
   ``max_articles_total`` cap) go to whichever candidate maximizes a utility
   function that treats relevance, trusted-source membership, new-branch
   coverage, and corroboration as additive components, and exact per-domain
   duplication as a penalty (§8.3). Trusted-source membership is a utility
   term here -- never a multiplier that can outrank a strongly relevant,
   non-trusted candidate.

T50 review #048 finding 3: a freshness utility term was scaffolded here
(``SelectionPolicy.freshness_weight``) but always multiplied by a hardcoded
``0.0`` since ``published_at`` is not populated on the live index (T51.5,
unbackfilled) -- an accepted non-zero weight would have silently had no
effect. Removed entirely rather than left as a silently-ignored setting;
re-add it as a real bounded freshness score once T51.5 lands real data.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Sequence

from .contracts import AnalysisBranch, QueryPlan
from .retrieval import RetrievalCandidate, SubqueryRetrieval


@dataclass(frozen=True)
class SelectionPolicy:
    """Utility weights for the marginal-utility pass (source doc §8.3)."""

    trusted_weight: float = 0.15
    coverage_weight: float = 0.2
    corroboration_weight: float = 0.1
    duplication_penalty: float = 0.5
    recency_weight: float = 0.05
    recency_min_relevance_ratio: float = 0.85


@dataclass(frozen=True)
class CoverageReport:
    """Which branches ended up covered/corroborated by a selection."""

    mandatory_branch_ids: tuple[str, ...]
    covered_branch_ids: tuple[str, ...]
    uncovered_branch_ids: tuple[str, ...]
    corroborated_branch_ids: tuple[str, ...]

    @property
    def mandatory_coverage_ratio(self) -> float:
        if not self.mandatory_branch_ids:
            return 1.0
        return len(self.covered_branch_ids) / len(self.mandatory_branch_ids)


def _domain(candidate: RetrievalCandidate) -> str:
    """Normalized source domain, or ``""`` if unknown/whitespace-only.

    T50 (review #045 finding 3): casefold alone left a whitespace-only
    ``source_domain`` (e.g. ``"   "``) truthy, letting it count as an
    "independent" domain for CRITICAL-branch corroboration. Stripping first
    and rejecting the empty result closes that.
    """
    return (candidate.hit.source_domain or "").strip().casefold()


class CoverageEvaluator:
    """Maps candidates to the plan branch(es) their subqueries belong to.

    A plan's ``analysis_branches`` has no explicit "mandatory" flag, so every
    branch is treated as mandatory for pass 1 (matching the "branch coverage"
    optimization objective in §8.1: the plan itself decided every branch was
    worth analyzing). CRITICAL-importance branches additionally go through
    the corroboration pass, since ``importance`` is the one signal on
    ``AnalysisBranch`` that distinguishes "critical fact" branches from the
    rest.
    """

    def __init__(self, plan: QueryPlan):
        # T50 review #044 finding 1: a merged candidate's ``subquery_ids`` can
        # span multiple branches once ``_dedupe_and_merge`` unions provenance
        # across subqueries -- map each subquery to ALL branches it belongs
        # to (a branch's own subqueries are unique to it, but a merged
        # article can carry subquery_ids from several branches at once).
        self._branches_by_subquery: dict[str, list[AnalysisBranch]] = {}
        for branch in plan.analysis_branches:
            for subquery in branch.subqueries:
                self._branches_by_subquery.setdefault(subquery.id, []).append(branch)
        self.mandatory_branches: tuple[AnalysisBranch, ...] = tuple(plan.analysis_branches)
        self.critical_branches: tuple[AnalysisBranch, ...] = tuple(
            branch for branch in plan.analysis_branches if branch.importance == "CRITICAL"
        )

    def branches_for(self, candidate: RetrievalCandidate) -> tuple[AnalysisBranch, ...]:
        """Every branch this candidate's subqueries belong to, in plan order,
        deduplicated (a merged candidate can carry subquery_ids from
        multiple branches -- see ``__init__``)."""
        seen: dict[str, AnalysisBranch] = {}
        for subquery_id in candidate.subquery_ids:
            for branch in self._branches_by_subquery.get(subquery_id, ()):
                seen.setdefault(branch.branch, branch)
        return tuple(seen.values())

    def candidates_for_branch(
        self, candidates: Sequence[RetrievalCandidate], branch: AnalysisBranch
    ) -> list[RetrievalCandidate]:
        subquery_ids = {subquery.id for subquery in branch.subqueries}
        return [c for c in candidates if subquery_ids.intersection(c.subquery_ids)]

    def report(self, selected: Sequence[RetrievalCandidate]) -> CoverageReport:
        # T50 review #046 finding 2: corroboration means "a second,
        # independently sourced (different, known domain) candidate", same
        # bar pass 2 applies during selection -- so this counts distinct
        # non-empty domains per branch, not raw candidate count. Two
        # same-domain hits, or a hit with an empty/whitespace-only domain,
        # must not report a branch as corroborated.
        counts: dict[str, int] = {}
        domains_by_branch: dict[str, set[str]] = {}
        for candidate in selected:
            domain = _domain(candidate)
            for branch in self.branches_for(candidate):
                counts[branch.branch] = counts.get(branch.branch, 0) + 1
                if domain:
                    domains_by_branch.setdefault(branch.branch, set()).add(domain)
        mandatory_ids = tuple(branch.branch for branch in self.mandatory_branches)
        covered = tuple(branch_id for branch_id in mandatory_ids if counts.get(branch_id, 0) >= 1)
        uncovered = tuple(branch_id for branch_id in mandatory_ids if counts.get(branch_id, 0) == 0)
        corroborated = tuple(
            branch_id for branch_id in mandatory_ids if len(domains_by_branch.get(branch_id, ())) >= 2
        )
        return CoverageReport(
            mandatory_branch_ids=mandatory_ids,
            covered_branch_ids=covered,
            uncovered_branch_ids=uncovered,
            corroborated_branch_ids=corroborated,
        )


def _doc_identity(candidate: RetrievalCandidate) -> tuple[str, object]:
    """Grain-independent "one document" key (T50 review #044 finding 6).

    ``SearchHit.article_key`` (``sourceurl``/``content_hash``) can collide
    across distinct ``source_table``s -- e.g. a trusted-index row and a
    normal-index row scraped from the same URL with identical content are
    two different documents (different ``doc_id``, different provenance),
    and merging them on ``article_key`` would silently drop the trusted
    one's identity/citation. ``(source_table, article_id)`` is stable across
    an article's chunks (unlike per-chunk ``doc_id``) yet distinguishes
    cross-table duplicates (unlike ``article_key``).
    """
    hit = candidate.hit
    return hit.source_table, hit.article_id


def _dedupe_and_merge(
    results: Sequence[SubqueryRetrieval],
) -> dict[tuple[str, object], RetrievalCandidate]:
    """Collapse per-subquery candidates to one entry per document, merging
    ``subquery_ids`` the same way ``retrieval._merge_global_seeds`` did.

    When two subqueries surface the same document, the higher-scoring
    candidate becomes the representative (its rerank/rrf score and other
    fields are the ones the selector reasons over) with a deterministic,
    order-independent tie-break on ``doc_id`` for equal scores (T50 review
    #044 finding 5); its ``subquery_ids`` absorb the other's so
    branch-coverage lookups still see every contributing subquery, and
    ``from_trusted_channel`` is OR-ed across both sides (finding 3) so a
    trusted duplicate is never demoted to untrusted just because a
    higher-scoring, non-trusted duplicate won the merge.
    """
    merged: dict[tuple[str, object], RetrievalCandidate] = {}
    for result in results:
        for candidate in result.candidates:
            key = _doc_identity(candidate)
            existing = merged.get(key)
            if existing is None:
                merged[key] = candidate
                continue
            combined_ids = tuple(dict.fromkeys((*existing.subquery_ids, *candidate.subquery_ids)))
            trusted = existing.from_trusted_channel or candidate.from_trusted_channel
            if candidate.effective_score > existing.effective_score or (
                candidate.effective_score == existing.effective_score
                and candidate.hit.doc_id < existing.hit.doc_id
            ):
                winner = candidate
            else:
                winner = existing
            merged[key] = replace(
                winner, subquery_ids=combined_ids, from_trusted_channel=trusted
            )
    return merged


def _utility(
    candidate: RetrievalCandidate,
    *,
    evaluator: CoverageEvaluator,
    selected: Sequence[RetrievalCandidate],
    policy: SelectionPolicy,
    branch: AnalysisBranch | None = None,
    relevance_floor: float = 0.0,
) -> float:
    """Additive selection utility (source doc §8.3).

    Trusted-source value, coverage, and corroboration are weighted additive
    terms; only exact per-domain duplication is penalized. This is
    deliberately not multiplicative -- a multiplier on ``relevance_score``
    could let a weak trusted candidate outrank a strongly relevant one, which
    is the exact failure mode this ticket removes.

    ``branch``, when given (passes 1/2), pins the coverage/corroboration
    computation to that specific branch -- required since a merged candidate
    can belong to several branches (T50 review #044 finding 1) and passes
    1/2 are evaluating it for one branch's pool specifically. When omitted
    (pass 3), the best signal across ALL of the candidate's branches is used,
    so a multi-branch article still gets credit for whichever of its
    branches it would newly cover or corroborate.
    """
    branches = (branch,) if branch is not None else evaluator.branches_for(candidate)
    domain = _domain(candidate)
    new_coverage = 0.0
    corroboration_value = 0.0
    for b in branches:
        branch_domains = {_domain(c) for c in selected if b in evaluator.branches_for(c)}
        if not branch_domains:
            new_coverage = 1.0
        # T50 review #046 finding 2: an empty/whitespace-only domain can
        # never establish independence -- it isn't a known source at all --
        # so it must never earn corroboration_weight here (pass 3 has no
        # pass-2-style "eligible pool" filter to catch this upstream).
        elif domain and domain not in branch_domains:
            corroboration_value = 1.0
    same_domain_selected = sum(1 for c in selected if _domain(c) == domain) if domain else 0
    return (
        candidate.effective_score
        + policy.trusted_weight * (1.0 if candidate.from_trusted_channel else 0.0)
        + policy.coverage_weight * new_coverage
        + policy.corroboration_weight * corroboration_value
        - policy.duplication_penalty * same_domain_selected
        + (policy.recency_weight if candidate.recent_lane and candidate.effective_score >= relevance_floor else 0.0)
    )


def _best_by_utility(
    pool: Sequence[RetrievalCandidate],
    *,
    evaluator: CoverageEvaluator,
    selected: Sequence[RetrievalCandidate],
    policy: SelectionPolicy,
    branch: AnalysisBranch | None = None,
) -> RetrievalCandidate | None:
    if not pool:
        return None
    relevance_floor = max((candidate.effective_score for candidate in pool), default=0.0) * policy.recency_min_relevance_ratio
    scored = [
        (
            _utility(candidate, evaluator=evaluator, selected=selected, policy=policy, branch=branch, relevance_floor=relevance_floor),
            candidate,
        )
        for candidate in pool
    ]
    # Deterministic tie-break: highest utility, then highest raw relevance,
    # then doc_id -- so equal-utility ties never depend on input/dict order.
    scored.sort(key=lambda pair: (-pair[0], -pair[1].effective_score, pair[1].hit.doc_id))
    return scored[0][1]


class CoverageAwareSelector:
    """The three-pass global evidence selector described in source doc §8.2."""

    def __init__(self, policy: SelectionPolicy | None = None):
        self.policy = policy or SelectionPolicy()

    def select_global_evidence(
        self,
        results: Sequence[SubqueryRetrieval],
        plan: QueryPlan,
        *,
        limit: int,
        max_per_source_domain: int,
    ) -> list[RetrievalCandidate]:
        evaluator = CoverageEvaluator(plan)
        ordered_all = list(_dedupe_and_merge(results).values())

        selected: list[RetrievalCandidate] = []
        selected_keys: set[tuple[str, object]] = set()
        domain_counts: dict[str, int] = {}

        def take(candidate: RetrievalCandidate) -> None:
            selected.append(candidate)
            selected_keys.add(_doc_identity(candidate))
            domain = _domain(candidate)
            if domain:
                domain_counts[domain] = domain_counts.get(domain, 0) + 1

        def eligible(
            candidates: Sequence[RetrievalCandidate], *, enforce_domain_cap: bool = True
        ) -> list[RetrievalCandidate]:
            return [
                c
                for c in candidates
                if _doc_identity(c) not in selected_keys
                and (
                    not enforce_domain_cap
                    or not _domain(c)
                    or domain_counts.get(_domain(c), 0) < max_per_source_domain
                )
            ]

        # Pass 1: mandatory branch coverage -- every branch gets its best
        # available candidate first, whenever one exists. T50 review #048
        # finding 1: mandatory coverage takes precedence over
        # ``max_per_source_domain`` here -- two branches whose only
        # candidates share an already-capped domain must not leave the
        # later branch uncovered just because an earlier branch's pick (or
        # an unrelated candidate) filled that domain's quota first. The
        # domain cap still applies normally to passes 2/3 below, and a
        # mandatory pick still counts toward ``domain_counts`` for those
        # later passes.
        for branch in evaluator.mandatory_branches:
            if len(selected) >= limit:
                break
            pool = eligible(
                evaluator.candidates_for_branch(ordered_all, branch), enforce_domain_cap=False
            )
            best = _best_by_utility(
                pool, evaluator=evaluator, selected=selected, policy=self.policy, branch=branch
            )
            if best is not None:
                take(best)

        # Pass 2: corroboration -- CRITICAL branches get a second,
        # independently sourced candidate (a genuinely different, non-empty
        # domain from whatever is already selected for that branch) where
        # one exists. A candidate with no known domain (T50 review #044
        # finding 4) cannot establish independence, since ``_domain``'s ""
        # sentinel would otherwise always look "different" from any known
        # domain.
        for branch in evaluator.critical_branches:
            if len(selected) >= limit:
                break
            branch_domains = {_domain(c) for c in selected if branch in evaluator.branches_for(c)}
            pool = [
                c
                for c in eligible(evaluator.candidates_for_branch(ordered_all, branch))
                if _domain(c) and _domain(c) not in branch_domains
            ]
            best = _best_by_utility(
                pool, evaluator=evaluator, selected=selected, policy=self.policy, branch=branch
            )
            if best is not None:
                take(best)

        # Pass 3: marginal utility over everything remaining, until the
        # unchanged max_articles_total cap is reached or candidates run out.
        while len(selected) < limit:
            pool = eligible(ordered_all)
            best = _best_by_utility(pool, evaluator=evaluator, selected=selected, policy=self.policy)
            if best is None:
                break
            take(best)

        return selected
