"""T48: CompactQueryPlan/PlannedSubquery schema, response_format
construction, and bind_application_owned_fields.

Offline half only, per architect ruling (this session, see .pair/plan.md's
T48 entry): certifies parse -> validate -> bind correctness on hand-authored
fixtures. It deliberately does NOT and CANNOT certify the source doc's
">=99% valid plan output rate" bar -- that is a claim about how often the
deployed model under json_schema constraint complies, which no fixture
corpus can measure. That measurement is a separate, later, Keshav-gated
live-verification step (same class as T41/T43-live/T44-live).

Does not wire RAG_PLANNER_V3_ENABLED to QueryPlanner.plan() (T49's job) and
does not implement missing-slot backfill (T49's normalize_plan).

Do not touch social pipeline, apply live services, or commit.
"""

from __future__ import annotations

import os
import sys

import pytest
from pydantic import ValidationError

_backend_dir = os.path.join(os.path.dirname(__file__), "..")
if _backend_dir not in sys.path:
    sys.path.insert(0, _backend_dir)

from rag_pipeline_updated.contracts import QueryPlan
from rag_pipeline_updated.india_router import IndiaRelevanceAssessment
from rag_pipeline_updated.planner_v3 import (
    QUERY_TYPE_TAGS,
    CompactPlanValidationError,
    CompactQueryPlan,
    PlanSlotCoverageError,
    PlannedSubquery,
    bind_application_owned_fields,
    compact_query_plan_response_format,
    parse_compact_query_plan,
)


def _subquery(branch_id: str, subquery_id: str = "sq", priority: int = 1) -> dict:
    return {
        "subquery_id": subquery_id,
        "branch_id": branch_id,
        "keyword_query": "kw",
        "semantic_query": "sem",
        "metadata_filters": {},
        "priority": priority,
        "expected_evidence": "evidence",
    }


def _plan_payload(query_type: tuple[str, ...], branch_ids: tuple[str, ...]) -> dict:
    return {
        "query_type": list(query_type),
        "profile": "focused",
        "subqueries": [_subquery(branch_id, f"sq-{i}") for i, branch_id in enumerate(branch_ids)],
    }


def _assessment(level: int = 3) -> IndiaRelevanceAssessment:
    return IndiaRelevanceAssessment(
        level=level, confidence=0.8, explanation="explanation", treatment="central",
        primary_subject="subject", india_dimensions=("security",), must_cover=("x",), avoid=(),
    )


# --- CompactQueryPlan / PlannedSubquery schema ------------------------------


class TestCompactQueryPlanSchema:
    def test_valid_payload_parses(self):
        plan = CompactQueryPlan.model_validate(_plan_payload(("factual",), ("factual_baseline", "source_verification")))
        assert plan.query_type == ("factual",)
        assert plan.profile == "focused"
        assert len(plan.subqueries) == 2

    def test_query_type_rejects_out_of_vocabulary_tag(self):
        with pytest.raises(ValidationError):
            CompactQueryPlan.model_validate(_plan_payload(("not-a-real-tag",), ("factual_baseline",)))

    def test_query_type_rejects_empty_tuple(self):
        payload = _plan_payload((), ("factual_baseline",))
        with pytest.raises(ValidationError):
            CompactQueryPlan.model_validate(payload)

    def test_query_type_accepts_multiple_tags(self):
        plan = CompactQueryPlan.model_validate(
            _plan_payload(("causal", "bilateral"), ("factual_baseline", "causal_drivers", "counterevidence", "impacts"))
        )
        assert plan.query_type == ("causal", "bilateral")

    def test_subqueries_rejects_empty_list(self):
        payload = _plan_payload(("factual",), ())
        with pytest.raises(ValidationError):
            CompactQueryPlan.model_validate(payload)

    def test_root_rejects_unknown_key(self):
        payload = _plan_payload(("factual",), ("factual_baseline",))
        payload["central_scenario"] = {}
        with pytest.raises(ValidationError):
            CompactQueryPlan.model_validate(payload)

    def test_subquery_rejects_unknown_key(self):
        payload = _plan_payload(("factual",), ("factual_baseline",))
        payload["subqueries"][0]["question"] = "not allowed"
        with pytest.raises(ValidationError):
            CompactQueryPlan.model_validate(payload)

    def test_priority_rejects_out_of_range_value(self):
        payload = _plan_payload(("factual",), ("factual_baseline",))
        payload["subqueries"][0]["priority"] = 4
        with pytest.raises(ValidationError):
            CompactQueryPlan.model_validate(payload)

    def test_query_type_covers_all_12_canonical_tags(self):
        # Every canonical tag must independently validate alone.
        for tag in QUERY_TYPE_TAGS:
            CompactQueryPlan.model_validate(_plan_payload((tag,), ("factual_baseline",)))


# --- parse_compact_query_plan: extraction + validation boundary ------------


class TestParseCompactQueryPlan:
    def test_parses_raw_json_object(self):
        import json

        raw = json.dumps(_plan_payload(("factual",), ("factual_baseline", "source_verification")))
        plan = parse_compact_query_plan(raw)
        assert isinstance(plan, CompactQueryPlan)

    def test_parses_fenced_json(self):
        import json

        raw = "```json\n" + json.dumps(_plan_payload(("factual",), ("factual_baseline", "source_verification"))) + "\n```"
        plan = parse_compact_query_plan(raw)
        assert isinstance(plan, CompactQueryPlan)

    def test_malformed_json_raises_compact_plan_validation_error(self):
        with pytest.raises(CompactPlanValidationError):
            parse_compact_query_plan("not json at all")

    def test_out_of_vocabulary_tag_in_json_object_mode_raises_named_error_not_silently_default(self):
        # This is exactly the json_object-fallback hole flagged in the module
        # docstring: with constrained decoding off, nothing but this
        # validation step catches an out-of-vocabulary tag before it could
        # reach determine_plan_profile (which would otherwise silently
        # fall through to "focused"). Must raise, never fall through.
        import json

        raw = json.dumps(_plan_payload(("not-a-real-tag",), ("factual_baseline",)))
        with pytest.raises(CompactPlanValidationError):
            parse_compact_query_plan(raw)

    def test_empty_string_raises_compact_plan_validation_error(self):
        with pytest.raises(CompactPlanValidationError):
            parse_compact_query_plan("")


# --- compact_query_plan_response_format: both branches ---------------------


class TestResponseFormatConstruction:
    def test_json_object_mode_is_the_shared_shape(self):
        assert compact_query_plan_response_format(json_schema_enabled=False) == {"type": "json_object"}

    def test_json_schema_mode_embeds_compact_query_plan_schema(self):
        response_format = compact_query_plan_response_format(json_schema_enabled=True)
        assert response_format["type"] == "json_schema"
        assert response_format["json_schema"]["name"] == "compact_query_plan"
        assert response_format["json_schema"]["schema"] == CompactQueryPlan.model_json_schema()

    def test_json_schema_mode_schema_has_ref_for_nested_planned_subquery(self):
        # Documents the $ref/$defs decision recorded in the module docstring
        # and plan.md: Pydantic emits $ref for the nested PlannedSubquery
        # list, and T48 ships it as-is rather than manually inlining it.
        # This test pins that fact so a future dependency bump that changes
        # Pydantic's emission shape is caught, not silently assumed.
        schema = compact_query_plan_response_format(json_schema_enabled=True)["json_schema"]["schema"]
        assert "$defs" in schema
        assert "PlannedSubquery" in schema["$defs"]
        assert schema["properties"]["subqueries"]["items"] == {"$ref": "#/$defs/PlannedSubquery"}


# --- bind_application_owned_fields ------------------------------------------


class TestBindApplicationOwnedFieldsHappyPath:
    def test_binds_full_coverage_plan_to_query_plan(self):
        compact = CompactQueryPlan.model_validate(
            _plan_payload(("factual",), ("factual_baseline", "source_verification"))
        )
        plan = bind_application_owned_fields(compact, original_query="who did what", as_of="2026-08-07")
        assert isinstance(plan, QueryPlan)
        assert plan.original_query == "who did what"
        assert plan.as_of == "2026-08-07"
        assert plan.query_type == ("factual",)
        assert [branch.branch for branch in plan.analysis_branches] == ["factual_baseline", "source_verification"]

    def test_skeleton_reflects_query_type_not_models_profile_claim(self):
        # Model claims "strategic" but query_type is "factual" -- the bound
        # plan must reflect the real skeleton for "factual" (2 branches),
        # not the model's unverified profile self-assessment. compact.profile
        # is read nowhere in bind_application_owned_fields.
        payload = _plan_payload(("factual",), ("factual_baseline", "source_verification"))
        payload["profile"] = "strategic"
        compact = CompactQueryPlan.model_validate(payload)
        plan = bind_application_owned_fields(compact, original_query="q", as_of="2026-08-07")
        assert len(plan.analysis_branches) == 2

    def test_interpreted_objective_is_always_empty_v2_parity(self):
        # T49 revision (review #041 finding 2): profile is no longer bound
        # into interpreted_objective at all -- that field is fed verbatim
        # into the synthesis LLM's own payload (reasoning.py's
        # _jsonable_plan), so an internal routing knob has no business
        # there. interpreted_objective stays {} unconditionally, matching
        # v2's own degenerate precedent (planner.py:286) exactly, regardless
        # of query_type/profile.
        payload = _plan_payload(
            ("causal",), ("factual_baseline", "causal_drivers", "counterevidence", "impacts")
        )
        compact = CompactQueryPlan.model_validate(payload)
        plan = bind_application_owned_fields(compact, original_query="q", as_of="2026-08-07")
        assert plan.interpreted_objective == {}

    def test_subquery_ids_are_freshly_generated_not_copied_from_model(self):
        payload = _plan_payload(("factual",), ("factual_baseline", "source_verification"))
        payload["subqueries"][0]["subquery_id"] = "model-invented-id"
        compact = CompactQueryPlan.model_validate(payload)
        plan = bind_application_owned_fields(compact, original_query="q", as_of="2026-08-07")
        all_ids = [sq.id for branch in plan.analysis_branches for sq in branch.subqueries]
        assert "model-invented-id" not in all_ids
        assert all_ids == ["factual_baseline-1", "source_verification-1"]

    def test_multiple_subqueries_in_one_branch_get_positional_ids(self):
        payload = _plan_payload(("factual",), ("factual_baseline", "factual_baseline", "source_verification"))
        compact = CompactQueryPlan.model_validate(payload)
        plan = bind_application_owned_fields(compact, original_query="q", as_of="2026-08-07")
        baseline_branch = next(b for b in plan.analysis_branches if b.branch == "factual_baseline")
        assert [sq.id for sq in baseline_branch.subqueries] == ["factual_baseline-1", "factual_baseline-2"]

    def test_suggested_retrieval_order_covers_every_subquery_exactly_once_in_skeleton_order(self):
        payload = _plan_payload(("factual",), ("source_verification", "factual_baseline"))
        compact = CompactQueryPlan.model_validate(payload)
        plan = bind_application_owned_fields(compact, original_query="q", as_of="2026-08-07")
        # Skeleton order is (factual_baseline, source_verification) regardless
        # of the order subqueries appeared in the model's own output.
        assert plan.suggested_retrieval_order == ("factual_baseline-1", "source_verification-1")

    def test_field_by_field_leaf_binding(self):
        payload = _plan_payload(("factual",), ("factual_baseline", "source_verification"))
        payload["subqueries"][0]["keyword_query"] = "kw-1"
        payload["subqueries"][0]["semantic_query"] = "sem-1"
        payload["subqueries"][0]["metadata_filters"] = {"gkg.persons": "Narendra Modi"}
        payload["subqueries"][0]["priority"] = 1
        payload["subqueries"][0]["expected_evidence"] = "official statement"
        compact = CompactQueryPlan.model_validate(payload)
        plan = bind_application_owned_fields(compact, original_query="q", as_of="2026-08-07")
        bound = plan.analysis_branches[0].subqueries[0]
        assert bound.keyword_query == "kw-1"
        assert bound.semantic_query == "sem-1"
        assert bound.question == "sem-1"
        assert bound.relevance_to_original_query == "sem-1"
        assert bound.metadata_filters == {"gkg.persons": "Narendra Modi"}
        assert bound.priority == "CRITICAL"
        assert bound.expected_evidence == ("official statement",)
        assert bound.purpose == "official statement"
        assert bound.entities_and_aliases == ()
        assert bound.date_range == ""
        assert bound.dependencies == ()

    def test_priority_mapping_for_all_three_tiers(self):
        payload = _plan_payload(
            ("factual",),
            ("factual_baseline", "factual_baseline", "factual_baseline", "source_verification"),
        )
        for i, priority in enumerate((1, 2, 3)):
            payload["subqueries"][i]["priority"] = priority
        compact = CompactQueryPlan.model_validate(payload)
        plan = bind_application_owned_fields(compact, original_query="q", as_of="2026-08-07")
        baseline_branch = next(b for b in plan.analysis_branches if b.branch == "factual_baseline")
        bound_priorities = [sq.priority for sq in baseline_branch.subqueries]
        assert bound_priorities == ["CRITICAL", "HIGH", "MEDIUM"]

    def test_india_assessment_binds_when_supplied(self):
        compact = CompactQueryPlan.model_validate(
            _plan_payload(("factual",), ("factual_baseline", "source_verification"))
        )
        assessment = _assessment(level=4)
        plan = bind_application_owned_fields(
            compact, original_query="q", as_of="2026-08-07", india_assessment=assessment
        )
        assert plan.india_relevance.level == 4
        assert plan.india_relevance.reason == "explanation"
        assert plan.india_relevance.treatment == "central"
        assert plan.india_assessment is assessment

    def test_india_assessment_defaults_to_level_zero_none_when_absent(self):
        compact = CompactQueryPlan.model_validate(
            _plan_payload(("factual",), ("factual_baseline", "source_verification"))
        )
        plan = bind_application_owned_fields(compact, original_query="q", as_of="2026-08-07")
        assert plan.india_relevance.level == 0
        assert plan.india_relevance.treatment == "none"
        assert plan.india_assessment is None

    def test_degenerate_fields_are_empty_not_fabricated(self):
        compact = CompactQueryPlan.model_validate(
            _plan_payload(("factual",), ("factual_baseline", "source_verification"))
        )
        plan = bind_application_owned_fields(compact, original_query="q", as_of="2026-08-07")
        assert plan.lens_allocation == ()
        assert plan.scenario_matrix == ()
        assert plan.planner_degradations == ()
        assert plan.central_scenario.core_event_or_relationship == "q"
        assert plan.central_scenario.direct_effects == ()

    def test_covers_every_canonical_tag_alone_without_raising(self):
        from rag_pipeline_updated.planner_profile import build_plan_skeleton

        for tag in QUERY_TYPE_TAGS:
            skeleton = build_plan_skeleton((tag,))
            payload = _plan_payload((tag,), skeleton)
            compact = CompactQueryPlan.model_validate(payload)
            plan = bind_application_owned_fields(compact, original_query="q", as_of="2026-08-07")
            assert [b.branch for b in plan.analysis_branches] == list(skeleton), tag


class TestBindApplicationOwnedFieldsSlotCoverage:
    def test_missing_skeleton_slot_raises_plan_slot_coverage_error(self):
        # Skeleton for "factual" is (factual_baseline, source_verification);
        # this compact plan covers only the first slot.
        compact = CompactQueryPlan.model_validate(_plan_payload(("factual",), ("factual_baseline",)))
        with pytest.raises(PlanSlotCoverageError):
            bind_application_owned_fields(compact, original_query="q", as_of="2026-08-07")

    def test_unrecognized_branch_id_raises_plan_slot_coverage_error(self):
        compact = CompactQueryPlan.model_validate(
            _plan_payload(("factual",), ("factual_baseline", "source_verification", "not_a_real_branch"))
        )
        with pytest.raises(PlanSlotCoverageError):
            bind_application_owned_fields(compact, original_query="q", as_of="2026-08-07")

    def test_slot_coverage_error_does_not_fall_back_to_deterministic_fallback_plan(self):
        # Regression guard for the rejected (b) option from the design
        # ruling: a slot-short compact plan must raise, not silently
        # collapse into planner.py's single-subquery failure-path plan.
        compact = CompactQueryPlan.model_validate(_plan_payload(("factual",), ("factual_baseline",)))
        with pytest.raises(PlanSlotCoverageError) as excinfo:
            bind_application_owned_fields(compact, original_query="q", as_of="2026-08-07")
        assert "source_verification" in str(excinfo.value)
