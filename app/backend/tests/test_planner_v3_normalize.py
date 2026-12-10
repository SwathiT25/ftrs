"""T49: normalize_plan (drop -> dedup -> backfill -> bind) and
CompactQueryPlanner -- the live QueryPlanner.plan() replacement.

Offline half only, same DONE WHEN split as T48: a call-counting spy proves
CompactQueryPlanner.plan() makes exactly ONE LLM call per invocation on
every path (happy, drop, dedup, backfill, malformed-output-fallback); a
structural bound on backfill size; planner.py absent from git diff --stat
(verified separately, not a pytest assertion -- see plan.md's T49 entry);
the v3 prompt loader's chunk-grain fail-fast. Live half (measured
zero-repair-call rate / valid-output rate on a real or replayed workload)
is deferred, Keshav-gated, same class as T41/T43-live/T44-live/T48-live.

Do not touch social pipeline, apply live services, or commit.
"""

from __future__ import annotations

import json
import os
import sys

import pytest

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

from rag_pipeline_updated.app_support import AppConfig, build_pipeline_from_config
from rag_pipeline_updated.contracts import PlannerValidationError, QueryPlan
from rag_pipeline_updated.index_profile import ARTICLE_GRAIN_PROFILE, CHUNK_GRAIN_PROFILE, IndexGrainConfigError
from rag_pipeline_updated.planner import QueryPlanner
from rag_pipeline_updated.planner_prompt_v3 import load_system_prompt_v3
from rag_pipeline_updated.planner_v3 import (
    FALLBACK_QUERY_TEMPLATES,
    CompactQueryPlan,
    CompactQueryPlanner,
    PlanSlotCoverageError,
    bind_application_owned_fields,
    normalize_plan,
    validate_and_deduplicate_subqueries,
)


def _subquery(branch_id: str, subquery_id: str, *, semantic: str | None = None, keyword: str | None = None, priority: int = 1) -> dict:
    return {
        "subquery_id": subquery_id,
        "branch_id": branch_id,
        "keyword_query": keyword or f"kw-{subquery_id}",
        "semantic_query": semantic or f"sem-{subquery_id}",
        "metadata_filters": {},
        "priority": priority,
        "expected_evidence": "evidence",
    }


def _plan_payload(query_type: tuple[str, ...], subqueries: list[dict]) -> dict:
    return {"query_type": list(query_type), "profile": "focused", "subqueries": subqueries}


# --- validate_and_deduplicate_subqueries ------------------------------------


class TestValidateAndDeduplicateSubqueries:
    def test_no_duplicates_keeps_everything(self):
        compact = CompactQueryPlan.model_validate(
            _plan_payload(("factual",), [_subquery("factual_baseline", "a"), _subquery("source_verification", "b")])
        )
        kept, dropped = validate_and_deduplicate_subqueries(compact.subqueries)
        assert len(kept) == 2
        assert dropped == 0

    def test_exact_duplicate_pair_dropped_keep_first(self):
        compact = CompactQueryPlan.model_validate(
            _plan_payload(
                ("factual",),
                [
                    _subquery("factual_baseline", "a", semantic="s", keyword="k"),
                    _subquery("factual_baseline", "b", semantic="s", keyword="k"),
                ],
            )
        )
        kept, dropped = validate_and_deduplicate_subqueries(compact.subqueries)
        assert [p.subquery_id for p in kept] == ["a"]
        assert dropped == 1

    def test_whitespace_and_case_insensitive(self):
        compact = CompactQueryPlan.model_validate(
            _plan_payload(
                ("factual",),
                [
                    _subquery("factual_baseline", "a", semantic="Foo  Bar", keyword="Baz"),
                    _subquery("factual_baseline", "b", semantic="foo bar", keyword="baz"),
                ],
            )
        )
        kept, dropped = validate_and_deduplicate_subqueries(compact.subqueries)
        assert len(kept) == 1
        assert dropped == 1

    def test_global_not_per_branch(self):
        # Same (semantic, keyword) pair across two DIFFERENT branches is
        # still a duplicate -- architect-corrected scope (review #038
        # finding 4): planner.py's own validator is plan-wide, not
        # per-branch, and a per-branch rule would be weaker on both axes.
        compact = CompactQueryPlan.model_validate(
            _plan_payload(
                ("factual",),
                [
                    _subquery("factual_baseline", "a", semantic="s", keyword="k"),
                    _subquery("source_verification", "b", semantic="s", keyword="k"),
                ],
            )
        )
        kept, dropped = validate_and_deduplicate_subqueries(compact.subqueries)
        assert len(kept) == 1
        assert dropped == 1

    def test_same_keyword_different_semantic_is_not_a_duplicate(self):
        # Deliberate pair-match (AND), looser than v2's OR-based reject.
        compact = CompactQueryPlan.model_validate(
            _plan_payload(
                ("factual",),
                [
                    _subquery("factual_baseline", "a", semantic="s1", keyword="k"),
                    _subquery("source_verification", "b", semantic="s2", keyword="k"),
                ],
            )
        )
        kept, dropped = validate_and_deduplicate_subqueries(compact.subqueries)
        assert len(kept) == 2
        assert dropped == 0


# --- FALLBACK_QUERY_TEMPLATES coverage/distinctness -------------------------


class TestFallbackQueryTemplates:
    def test_every_reachable_branch_id_has_a_template(self):
        from rag_pipeline_updated.planner_profile import build_plan_skeleton
        from rag_pipeline_updated.planner_v3 import QUERY_TYPE_TAGS

        for tag in QUERY_TYPE_TAGS:
            for branch_id in build_plan_skeleton((tag,)):
                assert branch_id in FALLBACK_QUERY_TEMPLATES, (tag, branch_id)

    def test_india_impact_branches_are_not_templated(self):
        # Unreachable until T47.5's union lands -- must not be dead code
        # here, and must not silently mask a future KeyError once reachable.
        for branch_id in ("india_security_and_diplomacy", "local_and_pakistan_context", "kashmir_implications"):
            assert branch_id not in FALLBACK_QUERY_TEMPLATES

    def test_templates_pairwise_distinct_after_normalization(self):
        from rag_pipeline_updated.planner_v3 import _normalized_text

        normalized = [_normalized_text(t.format(query="q")) for t in FALLBACK_QUERY_TEMPLATES.values()]
        assert len(normalized) == len(set(normalized))


# --- normalize_plan: drop -> dedup -> backfill -> bind ----------------------


class TestNormalizePlanDrop:
    def test_unrecognized_branch_id_is_dropped_not_fail_closed(self):
        compact = CompactQueryPlan.model_validate(
            _plan_payload(
                ("factual",),
                [
                    _subquery("factual_baseline", "a"),
                    _subquery("source_verification", "b"),
                    _subquery("not_a_real_branch", "c"),
                ],
            )
        )
        plan = normalize_plan(compact, original_query="q", as_of="2026-08-07")
        assert isinstance(plan, QueryPlan)
        assert "not_a_real_branch" not in {b.branch for b in plan.analysis_branches}

    def test_dropped_branch_id_is_named_in_planner_degradations(self):
        compact = CompactQueryPlan.model_validate(
            _plan_payload(
                ("factual",),
                [
                    _subquery("factual_baseline", "a"),
                    _subquery("source_verification", "b"),
                    _subquery("bogus_branch", "c"),
                ],
            )
        )
        plan = normalize_plan(compact, original_query="q", as_of="2026-08-07")
        assert any("bogus_branch" in d for d in plan.planner_degradations)

    def test_no_drop_means_no_degradations(self):
        compact = CompactQueryPlan.model_validate(
            _plan_payload(("factual",), [_subquery("factual_baseline", "a"), _subquery("source_verification", "b")])
        )
        plan = normalize_plan(compact, original_query="q", as_of="2026-08-07")
        assert plan.planner_degradations == ()


class TestNormalizePlanDedupDegradation:
    def test_dedup_count_is_named_in_planner_degradations(self):
        # Review #042 finding 1: dedup is model-content loss too, not just
        # the unknown-branch_id drop -- both T48's and T49's live DONE WHEN
        # halves are measured rates, so a stored turn must be able to tell
        # "the model covered its own skeleton" from "we patched N slots."
        compact = CompactQueryPlan.model_validate(
            _plan_payload(
                ("factual",),
                [
                    _subquery("factual_baseline", "a", semantic="s", keyword="k"),
                    _subquery("factual_baseline", "b", semantic="s", keyword="k"),
                    _subquery("source_verification", "c"),
                ],
            )
        )
        plan = normalize_plan(compact, original_query="q", as_of="2026-08-07")
        assert "planner_v3:deduplicated_subqueries:1" in plan.planner_degradations

    def test_no_duplicates_means_no_dedup_degradation(self):
        compact = CompactQueryPlan.model_validate(
            _plan_payload(("factual",), [_subquery("factual_baseline", "a"), _subquery("source_verification", "b")])
        )
        plan = normalize_plan(compact, original_query="q", as_of="2026-08-07")
        assert not any(d.startswith("planner_v3:deduplicated_subqueries:") for d in plan.planner_degradations)


class TestNormalizePlanBackfill:
    def test_missing_slot_is_backfilled_deterministically(self):
        compact = CompactQueryPlan.model_validate(
            _plan_payload(("factual",), [_subquery("factual_baseline", "a")])
        )
        plan = normalize_plan(compact, original_query="what happened", as_of="2026-08-07")
        branches = {b.branch: b for b in plan.analysis_branches}
        assert set(branches) == {"factual_baseline", "source_verification"}
        backfilled = branches["source_verification"].subqueries[0]
        assert backfilled.semantic_query == FALLBACK_QUERY_TEMPLATES["source_verification"].format(query="what happened")

    def test_backfilled_slot_is_named_in_planner_degradations(self):
        # Review #042 finding 1: backfill previously recorded nothing.
        compact = CompactQueryPlan.model_validate(
            _plan_payload(("factual",), [_subquery("factual_baseline", "a")])
        )
        plan = normalize_plan(compact, original_query="q", as_of="2026-08-07")
        assert "planner_v3:backfilled_slot:source_verification" in plan.planner_degradations

    def test_full_coverage_means_no_backfill_degradation(self):
        compact = CompactQueryPlan.model_validate(
            _plan_payload(("factual",), [_subquery("factual_baseline", "a"), _subquery("source_verification", "b")])
        )
        plan = normalize_plan(compact, original_query="q", as_of="2026-08-07")
        assert not any(d.startswith("planner_v3:backfilled_slot:") for d in plan.planner_degradations)

    def test_drop_then_backfill_refills_the_emptied_slot(self):
        # A slot emptied by the unknown-branch_id drop must still be
        # eligible for backfill -- order is drop -> dedup -> backfill.
        compact = CompactQueryPlan.model_validate(
            _plan_payload(
                ("factual",),
                [_subquery("factual_baseline", "a"), _subquery("bogus_branch_pretending_to_be_source_verification", "b")],
            )
        )
        plan = normalize_plan(compact, original_query="q", as_of="2026-08-07")
        branches = {b.branch: b for b in plan.analysis_branches}
        assert set(branches) == {"factual_baseline", "source_verification"}
        assert branches["source_verification"].subqueries[0].id == "source_verification-1"

    def test_structural_bound_total_subqueries_after_backfill(self):
        # total <= kept-after-dedup + len(skeleton) -- NOT a PLAN_PROFILES.
        # max_* check (those stay unwired; asserting them here would
        # silently decide an open question -- architect ruling).
        from rag_pipeline_updated.planner_profile import build_plan_skeleton

        compact = CompactQueryPlan.model_validate(
            _plan_payload(
                ("causal",),
                [
                    _subquery("factual_baseline", "a"),
                    _subquery("factual_baseline", "a2"),
                    _subquery("factual_baseline", "a2dup", semantic="sem-a2", keyword="kw-a2"),  # dup of a2
                ],
            )
        )
        skeleton = build_plan_skeleton(compact.query_type)
        kept, _ = validate_and_deduplicate_subqueries(
            [p for p in compact.subqueries if p.branch_id in set(skeleton)]
        )
        plan = normalize_plan(compact, original_query="q", as_of="2026-08-07")
        total_after = sum(len(b.subqueries) for b in plan.analysis_branches)
        assert total_after <= len(kept) + len(skeleton)


class TestNormalizePlanNeverRaisesSlotCoverageError:
    def test_binder_still_raises_directly_for_a_raw_mismatch(self):
        # PlanSlotCoverageError stays raised by the pure binder for direct
        # callers/tests that skip normalize_plan -- T49 does not remove
        # T48's own guarantee, it just pre-filters before ever reaching it.
        compact = CompactQueryPlan.model_validate(
            _plan_payload(("factual",), [_subquery("factual_baseline", "a")])
        )
        with pytest.raises(PlanSlotCoverageError):
            bind_application_owned_fields(compact, original_query="q", as_of="2026-08-07")

    def test_normalize_plan_never_raises_for_the_same_input(self):
        compact = CompactQueryPlan.model_validate(
            _plan_payload(("factual",), [_subquery("factual_baseline", "a")])
        )
        plan = normalize_plan(compact, original_query="q", as_of="2026-08-07")
        assert isinstance(plan, QueryPlan)


# --- CompactQueryPlanner: exactly one LLM call per plan() -------------------


def _compact_payload_json(query_type: tuple[str, ...], subqueries: list[dict]) -> str:
    return json.dumps(_plan_payload(query_type, subqueries))


class _CountingCallable:
    def __init__(self, response: str):
        self.response = response
        self.calls: list[tuple[str, str | None]] = []

    def __call__(self, query: str, as_of: str | None) -> str:
        self.calls.append((query, as_of))
        return self.response


class TestCompactQueryPlannerCallCount:
    def test_happy_path_exactly_one_call(self):
        spy = _CountingCallable(
            _compact_payload_json(("factual",), [_subquery("factual_baseline", "a"), _subquery("source_verification", "b")])
        )
        planner = CompactQueryPlanner(planner_callable=spy)
        plan = planner.plan("what happened", as_of="2026-08-07")
        assert len(spy.calls) == 1
        assert isinstance(plan, QueryPlan)

    def test_drop_path_exactly_one_call(self):
        spy = _CountingCallable(
            _compact_payload_json(
                ("factual",),
                [_subquery("factual_baseline", "a"), _subquery("source_verification", "b"), _subquery("bogus", "c")],
            )
        )
        planner = CompactQueryPlanner(planner_callable=spy)
        planner.plan("what happened", as_of="2026-08-07")
        assert len(spy.calls) == 1

    def test_dedup_path_exactly_one_call(self):
        spy = _CountingCallable(
            _compact_payload_json(
                ("factual",),
                [
                    _subquery("factual_baseline", "a", semantic="s", keyword="k"),
                    _subquery("factual_baseline", "b", semantic="s", keyword="k"),
                    _subquery("source_verification", "c"),
                ],
            )
        )
        planner = CompactQueryPlanner(planner_callable=spy)
        planner.plan("what happened", as_of="2026-08-07")
        assert len(spy.calls) == 1

    def test_backfill_path_exactly_one_call(self):
        spy = _CountingCallable(_compact_payload_json(("factual",), [_subquery("factual_baseline", "a")]))
        planner = CompactQueryPlanner(planner_callable=spy)
        planner.plan("what happened", as_of="2026-08-07")
        assert len(spy.calls) == 1

    def test_malformed_output_fallback_path_exactly_one_call(self):
        spy = _CountingCallable("not json at all")
        planner = CompactQueryPlanner(planner_callable=spy)
        plan = planner.plan("what happened", as_of="2026-08-07")
        assert len(spy.calls) == 1
        assert plan.analysis_branches[0].branch == "fallback"
        assert any("fallback_deterministic_plan" in d for d in plan.planner_degradations)

    def test_out_of_vocabulary_tag_fallback_path_exactly_one_call(self):
        spy = _CountingCallable(_compact_payload_json(("not-a-real-tag",), [_subquery("factual_baseline", "a")]))
        planner = CompactQueryPlanner(planner_callable=spy)
        plan = planner.plan("what happened", as_of="2026-08-07")
        assert len(spy.calls) == 1
        assert plan.analysis_branches[0].branch == "fallback"

    def test_requires_either_callable_or_config(self):
        with pytest.raises(ValueError):
            CompactQueryPlanner()


class TestCompactQueryPlannerDoesNotLaunderRepairBugs:
    """Review #042 finding 2: the try/except in plan() spans ONLY the LLM
    call + parse_compact_query_plan, matching planner.py:440-465's own
    precedent exactly. normalize_plan is deliberately outside it -- a
    repair-pipeline defect is an application bug, not a model-output
    problem, and must propagate/fail the turn loudly rather than degrade
    to a single-subquery fallback under a misleading exception-type
    reason string."""

    def test_a_normalize_plan_defect_propagates_not_laundered_into_fallback(self, monkeypatch):
        import rag_pipeline_updated.planner_v3 as planner_v3_module

        def _broken_normalize_plan(*args, **kwargs):
            raise KeyError("simulated FALLBACK_QUERY_TEMPLATES gap")

        monkeypatch.setattr(planner_v3_module, "normalize_plan", _broken_normalize_plan)
        spy = _CountingCallable(
            _compact_payload_json(("factual",), [_subquery("factual_baseline", "a"), _subquery("source_verification", "b")])
        )
        planner = planner_v3_module.CompactQueryPlanner(planner_callable=spy)
        with pytest.raises(KeyError):
            planner.plan("what happened", as_of="2026-08-07")


# --- planner_prompt_v3: chunk-grain fail-fast --------------------------------


class TestLoadSystemPromptV3:
    def test_article_grain_loads(self):
        prompt = load_system_prompt_v3(ARTICLE_GRAIN_PROFILE)
        assert "Legal metadata_filters fields" in prompt
        assert "gkg.persons" in prompt  # article-grain field, confirms the partial concatenated

    def test_chunk_grain_fails_fast(self):
        # No query_planner_v3_fields_chunk.md exists yet (T49 design gap,
        # architect-flagged) -- must raise, not send an incomplete prompt.
        with pytest.raises(IndexGrainConfigError):
            load_system_prompt_v3(CHUNK_GRAIN_PROFILE)

    def test_default_profile_is_chunk_grain_and_therefore_fails_fast(self):
        # Same reachable-by-misconfiguration risk the architect flagged:
        # the default profile argument is CHUNK_GRAIN_PROFILE.
        with pytest.raises(IndexGrainConfigError):
            load_system_prompt_v3()


# --- app_support.build_pipeline_from_config: construction-time selection ---


class TestBuildPipelineFromConfigPlannerSelection:
    def test_default_constructs_legacy_query_planner(self):
        pipeline = build_pipeline_from_config(AppConfig())
        assert isinstance(pipeline.planner, QueryPlanner)
        assert pipeline.planner_v3_enabled is False

    def test_planner_v3_enabled_constructs_compact_query_planner(self):
        pipeline = build_pipeline_from_config(AppConfig(planner_v3_enabled=True))
        assert isinstance(pipeline.planner, CompactQueryPlanner)
        assert pipeline.planner_v3_enabled is True

    def test_exactly_one_planner_constructed_never_both(self):
        pipeline = build_pipeline_from_config(AppConfig(planner_v3_enabled=True))
        assert not isinstance(pipeline.planner, QueryPlanner) or isinstance(pipeline.planner, CompactQueryPlanner)
        # CompactQueryPlanner is not a QueryPlanner subclass -- this is a
        # real either/or, not an isinstance ambiguity.
        assert isinstance(pipeline.planner, CompactQueryPlanner)
        assert not isinstance(pipeline.planner, QueryPlanner)

    def test_sglang_json_schema_flag_reaches_compact_query_planner(self):
        pipeline = build_pipeline_from_config(
            AppConfig(planner_v3_enabled=True, sglang_json_schema_enabled=True)
        )
        assert pipeline.planner.json_schema_enabled is True

    def test_sglang_json_schema_flag_defaults_false(self):
        pipeline = build_pipeline_from_config(AppConfig(planner_v3_enabled=True))
        assert pipeline.planner.json_schema_enabled is False


# --- run_rag_timed: plan_profile recomputation + guard ----------------------


class _StubPlanner:
    def __init__(self, plan):
        self._plan = plan

    def plan(self, query, *, as_of=None, india_assessment=None):
        return self._plan


class _StubIndiaRouter:
    def assess(self, query, *, as_of=None):
        return None


class _RaisingRetrieval:
    def retrieve(self, plan):
        raise RuntimeError("stop before reasoning -- retrieval isn't this test's concern")


class _FakePipelineForPlanProfile:
    """Minimal _PipelineLike double that reaches the planner stage and then
    fails at retrieval -- run_rag_timed's retrieval-failure branch still
    threads plan_profile through, so this is sufficient to test the guard
    without mocking evidence/reasoner too."""

    def __init__(self, *, plan, planner_v3_enabled):
        self.query_resolver = None
        self.india_router = _StubIndiaRouter()
        self.planner = _StubPlanner(plan)
        self.retrieval = _RaisingRetrieval()
        self.reasoner = None
        self.memory_embedder = None
        self.memory_selector_embedding_enabled = True
        self.planner_v3_enabled = planner_v3_enabled


class TestRunRagTimedPlanProfile:
    def test_v3_plan_with_real_query_type_gets_plan_profile(self):
        from rag_pipeline_updated.app_support import run_rag_timed
        from rag_pipeline_updated.planner_v3 import CompactQueryPlan, bind_application_owned_fields

        compact = CompactQueryPlan.model_validate(
            _plan_payload(("causal",), [_subquery("factual_baseline", "a"), _subquery("causal_drivers", "b"), _subquery("counterevidence", "c"), _subquery("impacts", "d")])
        )
        plan = bind_application_owned_fields(compact, original_query="q", as_of="2026-08-07")
        pipeline = _FakePipelineForPlanProfile(plan=plan, planner_v3_enabled=True)

        result = run_rag_timed(pipeline, "q")

        assert result.plan_profile == "strategic"

    def test_v2_pipeline_never_gets_plan_profile(self):
        from rag_pipeline_updated.app_support import run_rag_timed
        from rag_pipeline_updated.planner_v3 import CompactQueryPlan, bind_application_owned_fields

        compact = CompactQueryPlan.model_validate(
            _plan_payload(("factual",), [_subquery("factual_baseline", "a"), _subquery("source_verification", "b")])
        )
        plan = bind_application_owned_fields(compact, original_query="q", as_of="2026-08-07")
        pipeline = _FakePipelineForPlanProfile(plan=plan, planner_v3_enabled=False)

        result = run_rag_timed(pipeline, "q")

        assert result.plan_profile is None

    def test_v3_fallback_plan_with_empty_query_type_gets_no_plan_profile(self):
        # Review #042 finding 3: the malformed-output fallback sets
        # query_type=() because no planner ever ran to choose one --
        # determine_plan_profile(()) would otherwise report "focused" on
        # the one turn where no profile was ever actually chosen.
        from rag_pipeline_updated.app_support import run_rag_timed
        from rag_pipeline_updated.planner_v3 import _deterministic_fallback_plan_v3

        fallback_plan = _deterministic_fallback_plan_v3(
            submitted_query="q", as_of="2026-08-07", india_assessment=None, reason="RuntimeError"
        )
        assert fallback_plan.query_type == ()
        pipeline = _FakePipelineForPlanProfile(plan=fallback_plan, planner_v3_enabled=True)

        result = run_rag_timed(pipeline, "q")

        assert result.plan_profile is None
