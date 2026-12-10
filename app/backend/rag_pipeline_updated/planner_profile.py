"""T47: planner v3 profile selection + deterministic branch-ID skeleton.

Purely additive scaffolding behind ``RAG_PLANNER_V3_ENABLED`` (default
``False``, see ``AppConfig.planner_v3_enabled``). Nothing in this module is
wired into the live ``QueryPlanner.plan()`` path -- ``planner.py``'s
``_minimum_plan_depth`` and ``prompts/query_planner_v2.md`` stay completely
untouched. This module deliberately does not import from ``planner.py``
so the decoupling is structural, not just documented (a few small tag
frozensets below are intentional near-duplicates of ``planner.py``'s own
``_ALWAYS_BROAD_QUERY_TYPES``/``_FOCUSED_QUERY_TYPES``/``_SCOPE_SENSITIVE_
QUERY_TYPES`` for exactly this reason -- see ``.pair/plan.md``'s T47 entry).

Source: ``rag_latency_reasoning_implementation_plan_sglang.md`` SS7.1
(``PLAN_PROFILES``) and SS7.2 (``BRANCH_TEMPLATES``). Design resolved via
four ``pair.sh ask`` rulings this session, recorded in
``.pair/checkpoints/driver/008.md`` and ``.pair/plan.md``'s T47 entry.
"""

from __future__ import annotations

from dataclasses import dataclass

from .india_router import IndiaRelevanceAssessment

# --- SS7.1: plan profiles ---------------------------------------------------


@dataclass(frozen=True)
class PlanProfile:
    """One profile's advisory depth floor plus its (unwired) binding caps.

    ``min_branches``/``min_subqueries`` are new v3-path floors -- NOT the
    same numbers as legacy ``planner.py``'s ``_minimum_plan_depth`` tiers
    (``(3,2)``/``(6,3)``/``(10,4)``), which stay completely untouched behind
    ``RAG_PLANNER_V3_ENABLED``. ``max_branches``/``max_subqueries``/
    ``max_articles`` are transcribed from the source doc for reference only;
    T47 does not wire them anywhere. Architect ruling (checkpoints/driver/
    008.md Ruling 1): maxes are genuinely binding caps -- a per-profile max
    could cut down what today's planner is permitted to emit, which floors do
    not do, since ``min_subqueries`` only gates whether depth-repair fires.
    """

    min_branches: int
    max_branches: int
    min_subqueries: int
    max_subqueries: int
    max_articles: int


# Transcribed verbatim from rag_latency_reasoning_implementation_plan_sglang.md
# SS7.1 PLAN_PROFILES. Deliberately a separate constant from
# determine_plan_profile (architect ruling, checkpoints/driver/008.md
# Ruling 1): "Profile names are internal identifiers with no external
# contract; depth floors are behavior. Coupling them means a later rename
# becomes a behavior change."
PLAN_PROFILES: dict[str, PlanProfile] = {
    "focused": PlanProfile(
        min_branches=2, max_branches=3, min_subqueries=3, max_subqueries=5, max_articles=12
    ),
    "broad": PlanProfile(
        min_branches=3, max_branches=5, min_subqueries=5, max_subqueries=8, max_articles=20
    ),
    "strategic": PlanProfile(
        min_branches=4, max_branches=6, min_subqueries=7, max_subqueries=10, max_articles=24
    ),
}

# Review #036 finding 1: frozenset iteration order varies per process under
# hash randomization, so a priority tuple built from frozenset(...) iteration
# (as this module originally did) makes build_plan_skeleton's multi-tag
# resolution non-deterministic across runs. Fixed by declaring explicit
# literal ORDER tuples first and deriving both the frozensets (for
# determine_plan_profile's membership tests) and the priority order (for
# build_plan_skeleton's tag resolution) from the SAME tuples, so membership
# and priority cannot drift apart by construction.

# Ruling 1 (checkpoints/driver/008.md): tags mapping to profile "broad".
_BROAD_TAG_ORDER: tuple[str, ...] = ("explanatory", "verification", "impact-oriented")
_BROAD_QUERY_TYPES = frozenset(_BROAD_TAG_ORDER)

# Ruling 1: tags mapping to profile "strategic" -- identical membership to
# legacy planner.py's _ALWAYS_BROAD_QUERY_TYPES, including its legacy
# spellings, reused here as a separate frozenset rather than an import (see
# module docstring: the decoupling from planner.py is structural).
_STRATEGIC_TAG_ORDER: tuple[str, ...] = (
    "latest-developments", "bilateral", "causal", "comparative",
    "predictive", "scenario", "policy", "risk",
    "scenario-based", "policy-oriented", "risk-oriented",
)
_STRATEGIC_QUERY_TYPES = frozenset(_STRATEGIC_TAG_ORDER)


def _normalize_tag(value: str) -> str:
    """Same canonical form as planner.py's ``_normalized_text`` (duplicated
    deliberately -- see module docstring)."""

    return " ".join(value.split()).casefold()


def determine_plan_profile(query_type: tuple[str, ...]) -> str:
    """Return one of ``"focused"``, ``"broad"``, ``"strategic"``.

    No ``scope`` parameter -- dropped per architect ruling (checkpoints/
    driver/008.md Ruling 1): it had no referent in this tree and would have
    reintroduced the India-level coupling T47 removes. Precedence when a
    query_type carries tags from more than one group: strategic beats broad
    beats the focused default, mirroring legacy ``_minimum_plan_depth``'s own
    check order (``_ALWAYS_BROAD_QUERY_TYPES`` checked before the
    focused/scope-sensitive tiers).
    """

    tags = {_normalize_tag(tag) for tag in query_type}
    if tags & _STRATEGIC_QUERY_TYPES:
        return "strategic"
    if tags & _BROAD_QUERY_TYPES:
        return "broad"
    return "focused"


# --- Ruling 2: India coverage pass-through ----------------------------------


@dataclass(frozen=True)
class IndiaCoveragePolicy:
    """Thin pass-through of India-router content.

    Deliberately carries NO depth/count fields (no level, no min_branches,
    no min_subqueries) -- this absence is structural proof that India
    coverage no longer drives plan size (architect ruling, checkpoints/
    driver/008.md Ruling 2). It expresses required content only: which
    dimensions/entities must be covered, what to avoid, the editorial
    treatment, and the recommended answer-weight guidance.
    """

    must_cover: tuple[str, ...]
    avoid: tuple[str, ...]
    treatment: str
    weight_guidance: str
    india_dimensions: tuple[str, ...]


def determine_india_coverage(assessment: IndiaRelevanceAssessment) -> IndiaCoveragePolicy:
    """Pure pass-through. Fields confirmed at india_router.py:82-96."""

    return IndiaCoveragePolicy(
        must_cover=assessment.must_cover,
        avoid=assessment.avoid,
        treatment=assessment.treatment,
        weight_guidance=assessment.recommended_answer_weight,
        india_dimensions=assessment.india_dimensions,
    )


# --- SS7.2: deterministic branch-ID skeleton --------------------------------

# Transcribed verbatim from rag_latency_reasoning_implementation_plan_sglang.md
# SS7.2 BRANCH_TEMPLATES, including "india_impact". "india_impact" is defined
# but deliberately UNWIRED in T47: gating its union on `treatment` (the
# architect's originally required design) turned out to have no ground truth
# to gate on -- india_router_v1.md's schema declares `treatment` as a bare
# nonblank string with zero enum/rubric (verified: the only literal value
# anywhere in this codebase is the app-owned fallback sentinel "none" at
# planner.py:270-272, which the router itself never produces; india_router.py
# :131 accepts any nonblank string). `must_cover` non-emptiness was already
# rejected (it's just `level > 0` restated, india_router.py:124-127) and
# `treatment != "none"` is even weaker (constant-true for every
# router-produced assessment). Inventing a keyword classifier over free text
# with no rubric was rejected too. See .pair/plan.md's T47 entry and
# checkpoints/driver/008.md for the full ruling chain; the prerequisite fix
# (a closed enum + rubric for `treatment` in the live router prompt) is its
# own, separately-approved ticket -- T47/T48 do not touch that prompt.
BRANCH_TEMPLATES: dict[str, tuple[str, ...]] = {
    "factual": ("factual_baseline", "source_verification"),
    "causal": ("factual_baseline", "causal_drivers", "counterevidence"),
    "impact": ("factual_baseline", "causal_drivers", "impacts"),
    "india_impact": (
        "factual_baseline",
        "local_and_pakistan_context",
        "india_security_and_diplomacy",
        "kashmir_implications",
    ),
    "scenario": (
        "factual_baseline",
        "causal_drivers",
        "actors_and_constraints",
        "future_indicators",
        "policy_options",
    ),
}

# Two of BRANCH_TEMPLATES' entries are too shallow for their own tags' profile
# floor (architect ruling, checkpoints/driver/008.md Ruling 3: "raise the
# skeleton, never lower the profile"). Rather than mutate BRANCH_TEMPLATES
# itself -- which stays a verbatim, citable transcription of source doc
# SS7.2 -- the two fixes are layered on top, each built from an existing
# BRANCH_TEMPLATES entry plus one branch name already present in a
# *different* entry's vocabulary (no invented branch names):
#   - "verification" maps to profile "broad" (min_branches=3) but
#     BRANCH_TEMPLATES["factual"] has only 2 branches. Add "counterevidence"
#     (already in BRANCH_TEMPLATES["causal"]) as a 3rd branch.
#   - causal/bilateral/comparative/latest-developments map to profile
#     "strategic" (min_branches=4) but BRANCH_TEMPLATES["causal"] has only 3
#     branches. Add "impacts" (already in BRANCH_TEMPLATES["impact"]) as a
#     4th branch -- i.e. the union of the causal and impact templates'
#     distinct branches.
_EXTENDED_TEMPLATES: dict[str, tuple[str, ...]] = {
    "verification": BRANCH_TEMPLATES["factual"] + ("counterevidence",),
    "causal_strategic": BRANCH_TEMPLATES["causal"] + ("impacts",),
}

# tag -> template key (key resolves through BRANCH_TEMPLATES or
# _EXTENDED_TEMPLATES). "latest-developments" is the flagged weakest cell
# here -- a freshness tag, not a depth-of-analysis tag -- documented as a
# known approximation per architect ruling, not a derived match.
_TAG_TEMPLATE_KEY: dict[str, str] = {
    "verification": "verification",
    "explanatory": "causal",
    "impact-oriented": "impact",
    "causal": "causal_strategic",
    "bilateral": "causal_strategic",
    "comparative": "causal_strategic",
    "latest-developments": "causal_strategic",  # weakest cell, see above
    "predictive": "scenario",
    "policy": "scenario",
    "risk": "scenario",
    "scenario": "scenario",
    "scenario-based": "scenario",
    "policy-oriented": "scenario",
    "risk-oriented": "scenario",
}

# Priority order for resolving a multi-tag query_type: any strategic-mapped
# tag present wins over any broad-mapped tag, matching determine_plan_profile
# precedence exactly (strategic beats broad beats the focused default) so the
# skeleton and the profile never disagree about which tag governs. Derived
# from the same literal order tuples _STRATEGIC_QUERY_TYPES/_BROAD_QUERY_TYPES
# were built from (review #036 finding 1) -- a plain tuple concatenation, not
# a frozenset iteration, so this is stable across process restarts/hash seeds.
_TAG_PRIORITY_ORDER: tuple[str, ...] = _STRATEGIC_TAG_ORDER + _BROAD_TAG_ORDER

_DEFAULT_TEMPLATE_KEY = "factual"


def skeleton_template_for(tag: str) -> str:
    """Return the BRANCH_TEMPLATES/_EXTENDED_TEMPLATES key for one tag.

    Unrecognized tags (including the no-tag/empty case) resolve to
    "factual", the 2-branch default matching profile "focused" (min
    branches 2).
    """

    return _TAG_TEMPLATE_KEY.get(_normalize_tag(tag), _DEFAULT_TEMPLATE_KEY)


def _template_for_key(key: str) -> tuple[str, ...]:
    if key in BRANCH_TEMPLATES:
        return BRANCH_TEMPLATES[key]
    return _EXTENDED_TEMPLATES[key]


def build_plan_skeleton(query_type: tuple[str, ...]) -> tuple[str, ...]:
    """Deterministic branch-ID skeleton for a query-type tag tuple (SS7.2).

    Signature is ``(query_type)`` only -- deliberately. India coverage does
    NOT participate here (architect ruling, checkpoints/driver/008.md's
    4th-ask follow-up): ``treatment`` has no enumerable domain to gate a
    union on without inventing an ungrounded classifier over free text, so
    ``india_impact`` stays defined in ``BRANCH_TEMPLATES`` but unwired.
    Accepting-and-ignoring an ``india_policy`` parameter here would be the
    same defect the architect already rejected once this session (an
    accepted-and-ignored ``scope`` parameter on ``determine_plan_profile``).

    Because this function takes no India-level input at all, its output is
    structurally invariant across India level -- there is nothing for level
    to affect.

    Review #036 finding 5: resolves through ``skeleton_template_for`` (the
    same per-tag resolution ``skeleton_template_for`` itself exposes) rather
    than a second, independent tag->key lookup, so there is exactly one
    resolution path instead of two that happen to agree today.
    """

    tags = {_normalize_tag(tag) for tag in query_type}
    for candidate in _TAG_PRIORITY_ORDER:
        if candidate in tags:
            return _template_for_key(skeleton_template_for(candidate))
    return _template_for_key(_DEFAULT_TEMPLATE_KEY)
