"""T47: planner v3 profile selection + deterministic branch-ID skeleton.

Covers rag_pipeline_updated/planner_profile.py end to end: determine_plan_
profile, determine_india_coverage/IndiaCoveragePolicy, BRANCH_TEMPLATES, and
build_plan_skeleton. Everything here is offline, unit-level, and exercises
ONLY the new additive module -- nothing wires RAG_PLANNER_V3_ENABLED to any
live behavior yet (that is T48's job).

Also proves the legacy path is untouched: it calls planner.py's own
_minimum_plan_depth directly to pin down the exact legacy numbers T47's new
profile floors deliberately diverge from (constraint #7 forbids *silent*
coverage reduction, not reduction itself -- these five deltas are named here
and in .pair/plan.md's T47 entry).

Do not touch social pipeline, apply live services, or commit.
"""

from __future__ import annotations

import inspect
import os
import sys

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

from rag_pipeline_updated.contracts import (
    CentralScenario as _CS,
    IndiaRelevance as _IR,
    QueryPlan,
)
from rag_pipeline_updated.india_router import IndiaRelevanceAssessment
from rag_pipeline_updated.planner import (
    _ALWAYS_BROAD_QUERY_TYPES,
    _FOCUSED_QUERY_TYPES,
    _SCOPE_SENSITIVE_QUERY_TYPES,
    _minimum_plan_depth,
)
from rag_pipeline_updated.planner_profile import (
    BRANCH_TEMPLATES,
    PLAN_PROFILES,
    IndiaCoveragePolicy,
    _BROAD_QUERY_TYPES,
    _EXTENDED_TEMPLATES,
    _STRATEGIC_QUERY_TYPES,
    _STRATEGIC_TAG_ORDER,
    _template_for_key,
    build_plan_skeleton,
    determine_india_coverage,
    determine_plan_profile,
    skeleton_template_for,
)


def _minimal_plan(query_type: tuple[str, ...]) -> QueryPlan:
    """Bare-minimum QueryPlan fixture -- _minimum_plan_depth only reads
    ``plan.query_type``, so every other field is a cheap placeholder."""

    return QueryPlan(
        original_query="q", normalized_query="q", as_of="2026-08-07",
        query_type=query_type, interpreted_objective={}, ambiguities=(),
        time_scope={}, principal_actors=(), secondary_actors=(),
        lens_allocation=(),
        india_relevance=_IR(level=0, reason="n/a", treatment="none"),
        central_scenario=_CS(
            core_event_or_relationship="t", direct_effects=(),
            reciprocal_effects=(), key_mechanisms=(), uncertainties=(),
        ),
        analysis_branches=(), scenario_matrix=(),
        critical_facts_to_establish=(), competing_interpretations_to_test=(),
        future_indicators=(), suggested_retrieval_order=(),
    )


def _assessment(level: int, treatment: str = "central") -> IndiaRelevanceAssessment:
    return IndiaRelevanceAssessment(
        level=level, confidence=0.8, explanation="explanation",
        treatment=treatment, primary_subject="subject",
        india_dimensions=("security",) if level > 0 else (),
        must_cover=("x",) if level > 0 else (),
        avoid=(),
    )


# --- determine_plan_profile: every tag group + default ---------------------


class TestDeterminePlanProfile:
    def test_broad_tags(self):
        for tag in ("explanatory", "verification", "impact-oriented"):
            assert determine_plan_profile((tag,)) == "broad", tag

    def test_strategic_tags(self):
        strategic_tags = (
            "latest-developments", "bilateral", "causal", "comparative",
            "predictive", "scenario", "policy", "risk",
            "scenario-based", "policy-oriented", "risk-oriented",
        )
        for tag in strategic_tags:
            assert determine_plan_profile((tag,)) == "strategic", tag

    def test_default_no_recognized_tag(self):
        assert determine_plan_profile(()) == "focused"
        assert determine_plan_profile(("totally-unrecognized-tag",)) == "focused"

    def test_no_scope_parameter(self):
        """Architect ruling (checkpoints/driver/008.md Ruling 1): scope was
        dropped, it had no referent in this tree."""

        params = list(inspect.signature(determine_plan_profile).parameters)
        assert params == ["query_type"]

    def test_strategic_beats_broad_when_both_present(self):
        assert determine_plan_profile(("explanatory", "causal")) == "strategic"

    def test_tag_normalization_matches_legacy_convention(self):
        """Same casefold/whitespace-collapse convention as planner.py's own
        _normalized_text -- verified by feeding it noisy casing/whitespace."""

        assert determine_plan_profile(("  Explanatory  ",)) == "broad"
        assert determine_plan_profile(("CAUSAL",)) == "strategic"


# --- determine_india_coverage / IndiaCoveragePolicy -------------------------


class TestDetermineIndiaCoverage:
    def test_pass_through_correctness(self):
        assessment = _assessment(level=4, treatment="central-subject")
        policy = determine_india_coverage(assessment)
        assert policy.must_cover == assessment.must_cover
        assert policy.avoid == assessment.avoid
        assert policy.treatment == assessment.treatment
        assert policy.weight_guidance == assessment.recommended_answer_weight
        assert policy.india_dimensions == assessment.india_dimensions

    def test_zero_depth_or_count_fields(self):
        """Structural proof (architect ruling, Ruling 2): India coverage
        cannot drive plan size because the type it returns has no field
        capable of expressing a count or a depth."""

        import dataclasses

        field_names = {f.name for f in dataclasses.fields(IndiaCoveragePolicy)}
        assert field_names == {
            "must_cover", "avoid", "treatment", "weight_guidance", "india_dimensions",
        }
        forbidden_substrings = ("branch", "subquer", "depth", "count", "min_", "max_", "level")
        for name in field_names:
            for forbidden in forbidden_substrings:
                assert forbidden not in name, (name, forbidden)


# --- BRANCH_TEMPLATES verbatim transcription --------------------------------


class TestBranchTemplatesTranscription:
    def test_exact_strings_from_source_doc_section_7_2(self):
        assert BRANCH_TEMPLATES == {
            "factual": ("factual_baseline", "source_verification"),
            "causal": ("factual_baseline", "causal_drivers", "counterevidence"),
            "impact": ("factual_baseline", "causal_drivers", "impacts"),
            "india_impact": (
                "factual_baseline", "local_and_pakistan_context",
                "india_security_and_diplomacy", "kashmir_implications",
            ),
            "scenario": (
                "factual_baseline", "causal_drivers", "actors_and_constraints",
                "future_indicators", "policy_options",
            ),
        }

    def test_india_impact_defined_but_unwired(self):
        """india_impact must exist in BRANCH_TEMPLATES (per source doc) but
        build_plan_skeleton must never return it -- there is no gate wired
        in T47 (architect ruling: treatment has no enumerable domain)."""

        assert "india_impact" in BRANCH_TEMPLATES
        all_tags = _STRATEGIC_QUERY_TYPES | _BROAD_QUERY_TYPES | {"", "unrecognized"}
        for tag in all_tags:
            assert skeleton_template_for(tag) != "india_impact"
            assert build_plan_skeleton((tag,)) != BRANCH_TEMPLATES["india_impact"]


# --- The required branch-count >= profile-min-branches invariant -----------


class TestBranchCountInvariant:
    """The exact invariant the architect named as T47's DONE WHEN test: for
    every tag in the union of all three legacy frozensets (plus the default/
    unclassified case), the skeleton this tag resolves to must have at least
    as many branches as that tag's own profile requires. This is the test
    that caught both original defects (verification's 2-branch skeleton
    under profile broad's min 3; the causal/bilateral/comparative/latest-
    developments group's 3-branch skeleton under profile strategic's min 4)."""

    def test_legacy_three_frozensets_union_matches_new_two_frozensets_union(self):
        """Guards against silent drift between planner.py's legacy tag sets
        and planner_profile.py's new ones -- both must describe the same
        real-world tag universe even though the modules are deliberately
        decoupled (see planner_profile.py's module docstring)."""

        legacy_union = _ALWAYS_BROAD_QUERY_TYPES | _SCOPE_SENSITIVE_QUERY_TYPES | _FOCUSED_QUERY_TYPES
        new_union = _STRATEGIC_QUERY_TYPES | _BROAD_QUERY_TYPES
        assert legacy_union == new_union

    def test_every_tag_and_the_default_case_satisfies_its_own_profile_floor(self):
        all_tags = sorted(_STRATEGIC_QUERY_TYPES | _BROAD_QUERY_TYPES) + [None]  # None = default/unclassified
        for tag in all_tags:
            query_type = (tag,) if tag is not None else ()
            profile_name = determine_plan_profile(query_type)
            skeleton = build_plan_skeleton(query_type)
            min_branches = PLAN_PROFILES[profile_name].min_branches
            assert len(skeleton) >= min_branches, (tag, profile_name, skeleton, min_branches)

    def test_extended_templates_actually_add_branches_not_just_meet_floor_by_luck(self):
        """Pin the two fixed cells exactly, so a future edit that silently
        shrinks them back below their floor is caught immediately."""

        assert skeleton_template_for("verification") == "verification"
        assert _EXTENDED_TEMPLATES["verification"] == (
            "factual_baseline", "source_verification", "counterevidence",
        )
        assert len(_EXTENDED_TEMPLATES["verification"]) == 3

        for tag in ("causal", "bilateral", "comparative", "latest-developments"):
            assert skeleton_template_for(tag) == "causal_strategic"
        assert _EXTENDED_TEMPLATES["causal_strategic"] == (
            "factual_baseline", "causal_drivers", "counterevidence", "impacts",
        )
        assert len(_EXTENDED_TEMPLATES["causal_strategic"]) == 4

    def test_multi_strategic_tag_resolution_is_deterministic_and_order_independent(self):
        """Review #036 finding 1/2: _TAG_PRIORITY_ORDER was originally built
        from frozenset(...) iteration, which varies per process under hash
        randomization -- invisible to any test mixing a strategic tag with a
        cross-group (broad) tag, since determine_plan_profile's own
        precedence (strategic beats broad) masks it. Only a query_type with
        TWO tags from the SAME group (both strategic, mapping to different
        templates -- 'causal' -> causal_strategic, 'scenario' -> scenario)
        exposes it: whichever tag _TAG_PRIORITY_ORDER lists first decides the
        skeleton, and that must be the same tag regardless of input order or
        process hash seed. Pinned exactly, both orderings, so a regression to
        frozenset-derived ordering is caught immediately rather than only
        reproducible via PYTHONHASHSEED experimentation."""

        expected = _template_for_key(skeleton_template_for(_STRATEGIC_TAG_ORDER[
            min(_STRATEGIC_TAG_ORDER.index("causal"), _STRATEGIC_TAG_ORDER.index("scenario"))
        ]))
        assert build_plan_skeleton(("causal", "scenario")) == expected
        assert build_plan_skeleton(("scenario", "causal")) == expected


# --- The two named, intended coverage deltas (constraint #7) ---------------


class TestNamedCoverageDeltas:
    """Constraint #7 forbids *silent* coverage reduction, not reduction
    itself. These are the FIVE intended, documented consequences of T47's
    latency optimization -- named explicitly here and in .pair/plan.md's T47
    entry, proven against the REAL (untouched) legacy function rather than
    restated numbers. Review #036 findings 3/4: the original two-delta class
    omitted the three largest reductions (all five tiers of the real legacy
    _minimum_plan_depth against their v3 successors, cross-checked)."""

    def test_delta_1_explanatory_and_verification_six_to_five_subqueries(self):
        for tag in ("explanatory", "verification"):
            for level in (0, 1, 2, 3):
                minimum = _minimum_plan_depth(_minimal_plan((tag,)), _assessment(level))
                assert minimum == (6, 3), (tag, level, minimum)
        broad = PLAN_PROFILES["broad"]
        assert (broad.min_subqueries, broad.min_branches) == (5, 3)
        assert broad.min_subqueries != 6, "must name the 6->5 subquery delta explicitly"

    def test_delta_2_impact_oriented_loses_the_level_3_ten_four_floor(self):
        """Legacy: `if assessment.level >= 3 and tags & _SCOPE_SENSITIVE_QUERY_TYPES:
        return 10, 4` (planner.py:571-572). In the real function this line
        only actually fires at level==3 -- levels 4-5 are intercepted by
        earlier, tag-independent checks (planner.py:564-567) before tags are
        even examined. T47 removes the level check entirely: impact-oriented
        always gets profile "broad" = (5, 3) regardless of level."""

        minimum_at_3 = _minimum_plan_depth(_minimal_plan(("impact-oriented",)), _assessment(3))
        assert minimum_at_3 == (10, 4)
        broad = PLAN_PROFILES["broad"]
        assert (broad.min_subqueries, broad.min_branches) == (5, 3)
        # Named, not accidental: this is constraint #4 (India-centric treatment
        # must not force unnecessary planning depth), the exact point of T47.
        assert determine_plan_profile(("impact-oriented",)) == "broad"

    def test_delta_3_always_broad_tags_ten_to_seven_subqueries(self):
        """planner.py:569-570: `if tags & _ALWAYS_BROAD_QUERY_TYPES: return
        10, 4` fires unconditionally at levels 0-3 (levels 4-5 are
        intercepted earlier, tag-independent -- see deltas 4/5) for all 11
        tags. Largest-population delta: 11 tags, vs delta 1's 2 and delta
        2's 1."""

        for tag in _STRATEGIC_QUERY_TYPES:
            for level in (0, 1, 2, 3):
                minimum = _minimum_plan_depth(_minimal_plan((tag,)), _assessment(level))
                assert minimum == (10, 4), (tag, level, minimum)
        strategic = PLAN_PROFILES["strategic"]
        assert (strategic.min_subqueries, strategic.min_branches) == (7, 4)
        assert strategic.min_subqueries != 10, "must name the 10->7 subquery delta explicitly"

    def test_delta_4_india_level_4_loses_the_level_based_ten_five_floor(self):
        """planner.py:566-567: `if assessment.level == 4: return 10, 5` fires
        before tags are even read -- EVERY query_type at level 4 gets (10,5)
        today, regardless of tag. T47's determine_plan_profile takes no
        level input at all, so the v3 floor is whatever the tag's own
        profile requires -- as low as focused's (3,2) for an untagged
        query_type, and never higher than strategic's (7,4)."""

        assert _minimum_plan_depth(_minimal_plan(()), _assessment(4)) == (10, 5)
        assert _minimum_plan_depth(_minimal_plan(("causal",)), _assessment(4)) == (10, 5)
        # v3: untagged -> focused (3,2); "causal" -> strategic (7,4). Both
        # strictly below today's level-4 floor of (10,5).
        assert PLAN_PROFILES[determine_plan_profile(())].min_subqueries < 10
        assert PLAN_PROFILES[determine_plan_profile(("causal",))].min_subqueries < 10
        assert all(p.min_subqueries <= 7 for p in PLAN_PROFILES.values())

    def test_delta_5_india_level_5_loses_the_level_based_twelve_six_floor(self):
        """planner.py:564-565: `if assessment.level == 5: return 12, 6` --
        same shape as delta 4, one level up, the single largest legacy floor
        in the whole function."""

        assert _minimum_plan_depth(_minimal_plan(()), _assessment(5)) == (12, 6)
        assert _minimum_plan_depth(_minimal_plan(("scenario",)), _assessment(5)) == (12, 6)
        assert PLAN_PROFILES[determine_plan_profile(())].min_subqueries < 12
        assert PLAN_PROFILES[determine_plan_profile(("scenario",))].min_subqueries < 12
        assert all(p.min_branches <= 6 for p in PLAN_PROFILES.values())


# --- Legacy planner behavior pinned (untouched proof) -----------------------


class TestLegacyPlannerUntouched:
    """Full tier regression on the REAL _minimum_plan_depth, proving T47
    introduced zero behavior change to the legacy advisory floor. Combined
    with `git diff` showing zero changes to planner.py/prompts/
    query_planner_v2.md (reported at review time), this is the "provably
    untouched" evidence the architect required."""

    def test_level_5_and_4_tiers_unchanged(self):
        assert _minimum_plan_depth(_minimal_plan(()), _assessment(5)) == (12, 6)
        assert _minimum_plan_depth(_minimal_plan(()), _assessment(4)) == (10, 5)

    def test_always_broad_tier_unchanged(self):
        for tag in sorted(_ALWAYS_BROAD_QUERY_TYPES):
            assert _minimum_plan_depth(_minimal_plan((tag,)), _assessment(0)) == (10, 4)

    def test_default_no_tag_tier_unchanged(self):
        assert _minimum_plan_depth(_minimal_plan(()), _assessment(0)) == (3, 2)


# --- India level-invariance (revised per architect's follow-up ruling) -----


class TestIndiaLevelInvariance:
    """Architect ruling (this session's 4th ask, follow-up to Ruling 3):
    with no union wired, this invariant is trivially true BY CONSTRUCTION --
    that is the point. It is the regression guard that fails the moment
    someone wires an india_impact gate without re-deciding this."""

    def test_build_plan_skeleton_signature_takes_no_india_input(self):
        params = list(inspect.signature(build_plan_skeleton).parameters)
        assert params == ["query_type"], (
            "build_plan_skeleton must not accept-and-ignore an india_policy "
            "parameter (architect ruling: same defect class as the rejected "
            "determine_plan_profile(query_type, scope) signature)."
        )

    def test_skeleton_byte_identical_across_india_level_0_to_5(self):
        for query_type in (("explanatory",), ("causal",), ("scenario",), ()):
            skeletons = set()
            for level in range(6):
                # india_policy is computed but never passed to
                # build_plan_skeleton -- demonstrating it structurally cannot
                # influence the result.
                _ = determine_india_coverage(_assessment(level))
                skeletons.add(build_plan_skeleton(query_type))
            assert len(skeletons) == 1, (query_type, skeletons)


# --- Global caps still bind (forward-looking bound) -------------------------


class TestGlobalCapsForwardLookingBound:
    """india_impact is UNWIRED in T47 -- no code performs a query-type-
    template union with it today (see planner_profile.py's module docstring
    and .pair/plan.md's T47 entry for why). This is a forward-looking bound
    only: IF a future ticket wires such a union, the worst case must not by
    itself exceed planner.py:588-595's global caps (12 branches / 20
    subqueries, fail-closed)."""

    def test_worst_case_hypothetical_union_stays_within_branch_cap(self):
        every_skeleton = {BRANCH_TEMPLATES["factual"]}
        for tag in sorted(_STRATEGIC_QUERY_TYPES | _BROAD_QUERY_TYPES):
            every_skeleton.add(build_plan_skeleton((tag,)))
        india_impact = set(BRANCH_TEMPLATES["india_impact"])
        for skeleton in every_skeleton:
            union = set(skeleton) | india_impact
            assert len(union) <= 12, (skeleton, union)

    def test_individual_templates_are_nowhere_near_the_subquery_cap(self):
        # No template has anywhere near 20 branches (max template size is 5),
        # and T47 assigns no subqueries per branch at all (that is T48's
        # planner-fill job) -- this is a sanity bound, not a live computation.
        for template in list(BRANCH_TEMPLATES.values()) + list(_EXTENDED_TEMPLATES.values()):
            assert len(template) <= 20
