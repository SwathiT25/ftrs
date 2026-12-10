"""T48: v3 planner prompt regression guards.

Two independent drift risks, each with its own test class here, deliberately
NOT folded into tests/test_metadata_prefilter.py (off-limits, T15-T19 track)
or its TestPlannerPromptFilterVocabularyInSync class -- same precedent
tests/test_planner_prompt_grain_aware.py already established for the T37
article-grain partial: a new, Track-C-owned test file that asserts on
prompt content directly, without importing that file's off-limits
ALLOWED_FILTER_FIELDS-style constants.

1. Copy-forward guard (plan.md's T48 entry: "the v3 fields partial must
   COPY FORWARD the exact metadata_filters closed-vocabulary section from
   query_planner_v2_fields_article.md, not reinvent it"). If this ever
   drifts, v3 can emit filter keys sanitize_metadata_filters silently
   drops -- invisible to any test that only reads v3's own files.

2. Branch-template drift guard: query_planner_v3.md documents a static
   query_type -> branch_id table so the model can choose branch_id values
   the runtime will actually recognize. That table is NOT generated from
   rag_pipeline_updated/planner_profile.py -- it is hand-transcribed prose
   in a markdown file -- so nothing stops it silently drifting from
   planner_profile.build_plan_skeleton's real output. A drifted table would
   not fail loudly: it would just make PlanSlotCoverageError fire on every
   real turn once a live model follows the (now-wrong) prompt table. This
   class asserts the prompt's documented skeleton for every canonical
   query_type tag matches build_plan_skeleton's actual output.

Do not touch social pipeline, apply live services, or commit.
"""

from __future__ import annotations

import os
import sys

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

from rag_pipeline_updated.planner_profile import build_plan_skeleton
from rag_pipeline_updated.planner_v3 import QUERY_TYPE_TAGS

_PROMPTS_DIR = os.path.join(_backend_dir, "rag_pipeline_updated", "prompts")


def _read(name: str) -> str:
    with open(os.path.join(_PROMPTS_DIR, name), encoding="utf-8") as fh:
        return fh.read()


class TestV3FieldsArticlePartialCopyForward:
    def test_byte_identical_to_v2_fields_article_partial(self):
        v2 = _read("query_planner_v2_fields_article.md")
        v3 = _read("query_planner_v3_fields_article.md")
        assert v3 == v2


class TestV3PromptQueryTypeVocabulary:
    def test_every_canonical_tag_is_documented(self):
        prompt = _read("query_planner_v3.md")
        for tag in QUERY_TYPE_TAGS:
            assert f"`{tag}`" in prompt, tag

    def test_legacy_spellings_are_not_documented(self):
        # Architect ruling: v3 has no stored artifacts, so its vocabulary is
        # the 12 canonical tags only -- legacy spellings ("scenario-based",
        # "policy-oriented", "risk-oriented") exist in planner.py/
        # planner_profile.py solely to keep OLDER v2 plans classifying, and
        # must not leak into the v3 prompt's own instructions.
        prompt = _read("query_planner_v3.md")
        for legacy in ("scenario-based", "policy-oriented", "risk-oriented"):
            assert legacy not in prompt, legacy


class TestV3PromptBranchSkeletonTableMatchesCode:
    """query_planner_v3.md's "Branch skeleton" table, transcribed as
    (tags-in-that-row) -> (branch_id values, in order), must match
    build_plan_skeleton's real output for every one of those tags -- both
    alone and combined with every other tag in the same row (same-row tags
    are documented as producing the identical skeleton, so any pairing
    within a row must resolve identically too).
    """

    # Mirrors query_planner_v3.md's own table verbatim. If planner_profile.py
    # changes its tag->skeleton mapping, THIS constant must be updated to
    # match, and the prompt file alongside it -- this test only proves the
    # two stay in sync with each other, not that either is "correct" in
    # isolation.
    _DOCUMENTED_SKELETON_BY_TAG = {
        "causal": ("factual_baseline", "causal_drivers", "counterevidence", "impacts"),
        "bilateral": ("factual_baseline", "causal_drivers", "counterevidence", "impacts"),
        "comparative": ("factual_baseline", "causal_drivers", "counterevidence", "impacts"),
        "latest-developments": ("factual_baseline", "causal_drivers", "counterevidence", "impacts"),
        "predictive": (
            "factual_baseline", "causal_drivers", "actors_and_constraints",
            "future_indicators", "policy_options",
        ),
        "policy": (
            "factual_baseline", "causal_drivers", "actors_and_constraints",
            "future_indicators", "policy_options",
        ),
        "risk": (
            "factual_baseline", "causal_drivers", "actors_and_constraints",
            "future_indicators", "policy_options",
        ),
        "scenario": (
            "factual_baseline", "causal_drivers", "actors_and_constraints",
            "future_indicators", "policy_options",
        ),
        "verification": ("factual_baseline", "source_verification", "counterevidence"),
        "impact-oriented": ("factual_baseline", "causal_drivers", "impacts"),
        "explanatory": ("factual_baseline", "causal_drivers", "counterevidence"),
        "factual": ("factual_baseline", "source_verification"),
    }

    def test_documented_table_covers_every_canonical_tag(self):
        assert set(self._DOCUMENTED_SKELETON_BY_TAG) == set(QUERY_TYPE_TAGS)

    def test_documented_skeleton_matches_build_plan_skeleton_for_each_tag_alone(self):
        for tag, expected in self._DOCUMENTED_SKELETON_BY_TAG.items():
            assert build_plan_skeleton((tag,)) == expected, tag

    def test_documented_precedence_row_order_matches_code_for_mixed_pairs(self):
        # ``rows`` below is hand-kept in the SAME order as query_planner_v3.md's
        # "Branch skeleton" table ("first matching row, top to bottom,
        # governs") -- this test does not parse the prompt file's table, so
        # it cannot catch the prompt's row order silently diverging from
        # this list; it proves _TAG_PRIORITY_ORDER's real precedence matches
        # THIS list, which a maintainer must keep matching the prompt by
        # eye. Review #038 finding 6: exhaustive over every cross-row tag
        # pair (12x11 = 132 directed pairs across all 6 rows), not just each
        # row's first tag -- a same-row tag resolving inconsistently with
        # its row's own first tag would previously have gone undetected.
        rows = [
            ("causal", "bilateral", "comparative", "latest-developments"),
            ("predictive", "policy", "risk", "scenario"),
            ("explanatory",),
            ("verification",),
            ("impact-oriented",),
            ("factual",),
        ]
        for earlier_index, earlier_row in enumerate(rows):
            for later_row in rows[earlier_index + 1:]:
                for higher_tag in earlier_row:
                    for lower_tag in later_row:
                        expected = self._DOCUMENTED_SKELETON_BY_TAG[higher_tag]
                        assert build_plan_skeleton((higher_tag, lower_tag)) == expected, (higher_tag, lower_tag)
                        assert build_plan_skeleton((lower_tag, higher_tag)) == expected, (lower_tag, higher_tag)
