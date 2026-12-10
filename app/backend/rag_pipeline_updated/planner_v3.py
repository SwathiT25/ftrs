"""T48/T49: compact planner v3 schema, SGLang response_format construction,
application-owned field binding, deterministic normalization, and the
live ``CompactQueryPlanner``.

Behind ``RAG_PLANNER_V3_ENABLED``/``RAG_SGLANG_JSON_SCHEMA_ENABLED`` (both
default ``False``). ``planner.py``'s legacy ``QueryPlanner`` and
``prompts/query_planner_v2*.md`` are completely untouched -- ``planner.py``
must stay absent from ``git diff --stat`` for both tickets (T49's own
DONE WHEN, since "v2 path byte-unchanged" is unprovable if v3 control flow
lives in that file). This module does not modify or import BEHAVIOR from
``planner.py`` -- only ``planner_profile`` (T47, also untouched),
``contracts``/``india_router`` for the shared ``QueryPlan`` dataclasses and
trusted assessment type, and ``planner_prompt_v3`` (T49, sibling to
``planner_prompt.py``). **One ruled exception (T49 architect ruling):**
``planner.QueryPlannerConfig`` -- a plain config dataclass, no v2-prompt or
v2-schema logic -- is imported and reused verbatim rather than inventing a
parallel config dataclass; no new env vars exist for the v3 planner's own
endpoint/model/timeout/max_tokens. Everything else v2-behavioral
(``YuktaQueryPlannerFactory``, the fallback-plan builder, dedup
canonicalization) is a deliberate near-duplicate here, not an import --
same structural-decoupling convention ``planner_profile.py`` already
established for its own near-duplicate tag frozensets.

**T48 scope (schema + binder):** the ``CompactQueryPlan``/``PlannedSubquery``
schema, both ``response_format`` construction branches, and
``bind_application_owned_fields`` -- a pure function that binds one
already-schema-valid ``CompactQueryPlan`` onto its own deterministic
skeleton (via ``planner_profile.build_plan_skeleton``). A slot-coverage
mismatch there raises ``PlanSlotCoverageError`` -- callers that skip T49's
``normalize_plan`` (below) still get this raised, unmodified from T48.

**T49 scope (normalize + live planner):** ``validate_and_deduplicate_
subqueries``, ``normalize_plan`` (drop -> dedup -> backfill -> bind, never
a second LLM call), and ``CompactQueryPlanner`` -- the class
``app_support.build_pipeline_from_config`` constructs instead of
``planner.QueryPlanner`` when ``config.planner_v3_enabled`` is true,
implementing the exact same duck-typed interface ``pipeline.py``'s
``AgenticRAGPipeline.run()`` calls: ``plan(query, *, as_of=None,
india_assessment=None) -> QueryPlan``.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .contracts import (
    AnalysisBranch,
    CentralScenario,
    IndiaRelevance,
    PlannerValidationError,
    QueryPlan,
    Subquery,
    extract_json_payload,
)
from .index_profile import CHUNK_GRAIN_PROFILE, IndexGrainProfile
from .planner import QueryPlannerConfig  # ruled exception -- see module docstring
from .planner_prompt_v3 import load_system_prompt_v3
from .india_router import IndiaRelevanceAssessment
from .planner_profile import build_plan_skeleton
from .temporal_intent import attach_temporal_intent
from .time_context import TimeContext, normalize_as_of

# The 12 canonical query_type tags from prompts/query_planner_v2.md:63-65.
# Deliberately excludes v2's legacy spellings ("scenario-based",
# "policy-oriented", "risk-oriented") -- those exist in planner.py/
# planner_profile.py only to keep OLDER STORED v2 plans classifying
# correctly; v3 has no stored artifacts yet, so its enum is the canonical
# set only (architect ruling). Constraining this in the Pydantic schema
# (rather than validating after the fact) is deliberate: under
# RAG_SGLANG_JSON_SCHEMA_ENABLED, constrained decoding makes an
# out-of-vocabulary tag structurally impossible, which is the single
# largest lever on this ticket's own valid-output-rate bar. It also closes
# a real silent-degradation hole in the json_object fallback path:
# determine_plan_profile() falls through to "focused" -- the shallowest
# profile -- for any tag it does not recognize, with no error anywhere.
QUERY_TYPE_TAGS: tuple[str, ...] = (
    "latest-developments", "factual", "explanatory", "causal", "impact-oriented",
    "bilateral", "comparative", "predictive", "scenario", "policy", "risk", "verification",
)
QueryTypeTag = Literal[
    "latest-developments", "factual", "explanatory", "causal", "impact-oriented",
    "bilateral", "comparative", "predictive", "scenario", "policy", "risk", "verification",
]

# PlannedSubquery.priority (Literal[1,2,3]) -> contracts.Subquery.priority
# (one of contracts.PRIORITIES). The compact schema's 3-tier priority is
# deliberately mapped onto only 3 of the 4 legacy strings -- "LOW" is never
# produced by v3; there is no source-doc guidance requiring it, and
# priority is read only for downstream display/lens-keyword text (verified:
# grep for ".priority"/".importance" across rag_pipeline_updated/*.py turns
# up app_support.py's response serialization and reasoning.py's synthesis
# payload -- neither branches retrieval or ordering behavior on the value).
_PRIORITY_TO_LEGACY_STRING: dict[int, str] = {1: "CRITICAL", 2: "HIGH", 3: "MEDIUM"}
_BRANCH_IMPORTANCE = "HIGH"


class PlannedSubquery(BaseModel):
    """SS7.3, transcribed verbatim. Closed schema: no extra keys accepted."""

    model_config = ConfigDict(extra="forbid")

    subquery_id: str
    branch_id: str
    keyword_query: str
    semantic_query: str
    metadata_filters: dict[str, Any] = Field(default_factory=dict)
    priority: Literal[1, 2, 3]
    expected_evidence: str


class CompactQueryPlan(BaseModel):
    """SS7.3, with one deviation from the doc's literal ``query_type: str``.

    ``query_type`` is a non-empty tuple of canonical tags, not a scalar
    (architect ruling, this session). v2's own prompt asks for "one or more"
    tags and its parsed contract is ``tuple[str, ...]`` (contracts.py:318);
    ``planner_profile.determine_plan_profile``/``build_plan_skeleton``
    (T47, approved and committed) are built around resolving *multiple*
    tags deterministically via ``_TAG_PRIORITY_ORDER`` -- a real query
    routinely carries 2+ tags (e.g. both "causal" and "bilateral"), and a
    scalar would silently narrow v3 below v2 and make T47's tie-break logic
    dead code on the only call path it was built for.
    """

    model_config = ConfigDict(extra="forbid")

    query_type: tuple[QueryTypeTag, ...] = Field(min_length=1)
    profile: Literal["focused", "broad", "strategic"]
    subqueries: list[PlannedSubquery] = Field(min_length=1)


class CompactPlanValidationError(ValueError):
    """Raised when raw planner output fails CompactQueryPlan validation.

    Covers malformed/non-JSON output and closed-schema violations, and --
    in json_object (non-constrained) mode specifically -- an
    out-of-vocabulary query_type tag, which nothing but this validation
    step catches (see module docstring). Deliberately a plain ValueError
    subclass local to this module, not contracts.PlannerValidationError:
    v3's error hierarchy stays structurally decoupled from v2's, same
    convention planner_profile.py already established for the rest of the
    v3 path.
    """


class PlanSlotCoverageError(ValueError):
    """Raised when a CompactQueryPlan's branch grouping does not exactly
    match its own deterministic skeleton (planner_profile.build_plan_skeleton
    over the plan's own query_type): a skeleton slot with no subquery, a
    subquery whose branch_id names no skeleton slot, or both.
    """


def compact_query_plan_response_format(*, json_schema_enabled: bool) -> dict[str, object]:
    """Build the ``response_format`` payload for the v3 planner LLM call.

    ``json_schema_enabled=False`` (default) keeps the same shape all 5
    existing agent factories already use. ``json_schema_enabled=True``
    switches to SGLang-style JSON-schema constrained decoding (source doc
    SS7.4). Either way, the returned content must still be validated with
    Pydantic (``parse_compact_query_plan``) -- constrained decoding is a
    generation-time aid, not a substitute for validation.

    ``CompactQueryPlan.model_json_schema()`` emits ``$defs``/``$ref`` for
    the nested ``PlannedSubquery`` list (verified by inspection this
    session). This is not recursion -- SS7.4 only prohibits recursive
    schemas -- but constrained-decoding backends have handled ``$ref``
    unevenly. Decision (architect condition, recorded here per the
    ruling): ship the schema as Pydantic emits it, ``$ref`` included, and
    leave verifying the deployed SGLang build's ``$ref`` support to this
    same ticket's live-verification half (Keshav-gated, not part of T48's
    own completion) -- SS7.4's "pin and test the SGLang version" is itself
    a live-endpoint action, not something an offline ticket can discharge.
    """

    if not json_schema_enabled:
        return {"type": "json_object"}
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "compact_query_plan",
            "schema": CompactQueryPlan.model_json_schema(),
        },
    }


def parse_compact_query_plan(raw: str) -> CompactQueryPlan:
    """Extract and validate one CompactQueryPlan from raw model output.

    Accepts a raw JSON object or exactly one complete ```json fence, same
    boundary contracts.extract_json_payload already enforces for v2 (reused
    verbatim: it is a generic, stdlib-only JSON-extraction helper with no
    v2-schema coupling). Raises CompactPlanValidationError -- never lets a
    pydantic.ValidationError or contracts.PlannerValidationError cross this
    module's boundary -- so callers only need to catch one exception type
    regardless of which validation step failed.
    """

    try:
        payload = extract_json_payload(raw)
    except (PlannerValidationError, TypeError) as exc:
        raise CompactPlanValidationError(str(exc)) from exc
    try:
        return CompactQueryPlan.model_validate(payload)
    except ValidationError as exc:
        raise CompactPlanValidationError(str(exc)) from exc


def _bind_subquery(planned: PlannedSubquery, subquery_id: str) -> Subquery:
    """Degenerate-fill the 6 contracts.Subquery fields PlannedSubquery does
    not carry (SS7.2: the model fills only retrieval fields). Mirrors
    planner.py's own precedent for degenerate construction
    (_deterministic_fallback_plan, planner.py:232-300): reuse an existing
    field verbatim rather than inventing prose. Verified safe by grep: none
    of question/entities_and_aliases/date_range/dependencies/purpose/
    relevance_to_original_query drive retrieval or ordering logic anywhere
    outside contracts.py itself; they are read only for downstream
    display/lens-keyword text (app_support.py's response serialization,
    specialist_reasoning.py's lens-keyword concatenation).
    """

    return Subquery(
        id=subquery_id,
        question=planned.semantic_query,
        semantic_query=planned.semantic_query,
        keyword_query=planned.keyword_query,
        entities_and_aliases=(),
        date_range="",
        metadata_filters=dict(planned.metadata_filters),
        priority=_PRIORITY_TO_LEGACY_STRING[planned.priority],
        dependencies=(),
        purpose=planned.expected_evidence,
        expected_evidence=(planned.expected_evidence,),
        relevance_to_original_query=planned.semantic_query,
    )


def bind_application_owned_fields(
    compact: CompactQueryPlan,
    *,
    original_query: str,
    as_of: str,
    india_assessment: IndiaRelevanceAssessment | None = None,
) -> QueryPlan:
    """Bind one schema-valid CompactQueryPlan onto its own skeleton.

    ``branch_id`` and ``subquery_id`` are application-owned (SS7.2/7.3).
    Skeleton branch IDs come from ``build_plan_skeleton`` over ``compact.
    query_type``, and every bound ``Subquery.id`` is a fresh
    ``f"{branch_id}-{position}"`` -- the model's own ``subquery_id`` values
    are never read at all (grouping is by ``branch_id`` only;
    ``_bind_subquery`` ignores ``PlannedSubquery.subquery_id`` entirely),
    let alone copied into the bound plan.

    ``profile`` is intentionally NOT computed or stored here (T49 revision,
    review #041 finding 2): an earlier version of this function wrote
    ``determine_plan_profile(compact.query_type)`` into
    ``interpreted_objective["plan_profile"]``, but that field is fed
    verbatim into the synthesis LLM's own payload (``reasoning.py``'s
    ``_jsonable_plan``) -- an internal routing knob has no business in the
    text a model reads as "the objective interpretation." ``QueryPlan``
    has no dedicated ``profile`` field and this module does not add one;
    ``interpreted_objective`` stays ``{}`` here, exact v2 parity
    (``planner.py:286``). Callers that need the profile (T49's
    ``CompactQueryPlanner``/``run_rag_timed``) recompute it independently
    from the bound plan's own ``query_type`` via
    ``planner_profile.determine_plan_profile`` -- a pure function, cheap to
    call twice, and this keeps profile derivation entirely out of the
    shared ``QueryPlan`` contract.

    A subquery's ``branch_id`` is grouping intent, not a trusted label: it
    is accepted only when it names one of this plan's own skeleton slots
    exactly. Raises PlanSlotCoverageError, never silently drops or
    backfills, when the grouping does not exactly cover the skeleton --
    either a slot with no subquery, an unrecognized branch_id, or both.
    ``normalize_plan`` (T49, below) is the caller that pre-filters/backfills
    before this function ever sees a mismatch; direct callers/tests still
    get the raised error for an as-is mismatch.
    """

    skeleton = build_plan_skeleton(compact.query_type)
    by_branch: dict[str, list[PlannedSubquery]] = {}
    for planned in compact.subqueries:
        by_branch.setdefault(planned.branch_id, []).append(planned)

    missing = [branch_id for branch_id in skeleton if branch_id not in by_branch]
    unknown = sorted(set(by_branch) - set(skeleton))
    if missing or unknown:
        raise PlanSlotCoverageError(
            f"compact plan branch grouping does not match its own skeleton "
            f"{skeleton!r}: missing slot(s) {missing!r}, unrecognized branch_id(s) {unknown!r}"
        )

    branches = tuple(
        AnalysisBranch(
            branch=branch_id,
            importance=_BRANCH_IMPORTANCE,
            subqueries=tuple(
                _bind_subquery(planned, f"{branch_id}-{position + 1}")
                for position, planned in enumerate(by_branch[branch_id])
            ),
        )
        for branch_id in skeleton
    )
    retrieval_order = tuple(
        subquery.id for branch in branches for subquery in branch.subqueries
    )

    if india_assessment is not None:
        india_relevance = IndiaRelevance(
            level=india_assessment.level,
            reason=india_assessment.explanation,
            treatment=india_assessment.treatment,
        )
    else:
        india_relevance = IndiaRelevance(
            level=0, reason="planner v3: no India assessment supplied", treatment="none"
        )

    central_scenario = CentralScenario(
        core_event_or_relationship=original_query,
        direct_effects=(),
        reciprocal_effects=(),
        key_mechanisms=(),
        uncertainties=(),
    )

    return QueryPlan(
        original_query=original_query,
        normalized_query=original_query,
        as_of=as_of,
        query_type=compact.query_type,
        interpreted_objective={},
        ambiguities=(),
        time_scope={},
        principal_actors=(),
        secondary_actors=(),
        lens_allocation=(),
        india_relevance=india_relevance,
        central_scenario=central_scenario,
        analysis_branches=branches,
        scenario_matrix=(),
        critical_facts_to_establish=(),
        competing_interpretations_to_test=(),
        future_indicators=(),
        suggested_retrieval_order=retrieval_order,
        india_assessment=india_assessment,
        planner_degradations=(),
    )


# --- T49: deterministic normalization (drop -> dedup -> backfill), never a
# second LLM call -------------------------------------------------------


def _normalized_text(value: str) -> str:
    """Same canonical comparison form as planner.py's own ``_normalized_text``
    (planner.py:544-547) and planner_profile.py's ``_normalize_tag`` --
    duplicated deliberately, not imported: this module's structural
    decoupling from planner.py (see module docstring) covers this helper
    too, and planner_profile.py's copy is named/scoped for tags, not
    arbitrary query text.
    """

    return " ".join(value.split()).casefold()


# Deterministic fallback query text per skeleton branch_id (source doc
# SS7.5). Reachable set is exactly these 8 -- verified against
# planner_profile.py's actual tag->template resolution, not the doc's
# BRANCH_TEMPLATES dict as written: no canonical query_type tag maps to
# BRANCH_TEMPLATES["india_impact"] (unreachable until T47.5's union
# lands), so none of its 3 branches -- including india_security_and_
# diplomacy, one of the doc's own 4 example templates -- belong here.
# Adding one would be dead code today and a KeyError trap once T47.5
# lands (a real id this dict is one entry short for). 3 of the 8 wordings
# below are the doc's own examples (factual_baseline, causal_drivers,
# counterevidence); the other 5 are this session's extrapolation in the
# same terse style, architect-confirmed (see .pair/plan.md's T49 entry).
FALLBACK_QUERY_TEMPLATES: dict[str, str] = {
    "factual_baseline": "{query} timeline facts dates",
    "causal_drivers": "{query} causes drivers reasons",
    "counterevidence": "{query} disputed claims criticism alternative explanation",
    "source_verification": "{query} primary source official confirmation",
    "impacts": "{query} consequences effects impact",
    "actors_and_constraints": "{query} actors interests constraints",
    "future_indicators": "{query} future outlook indicators signals",
    "policy_options": "{query} policy options recommendations response",
}
# Backfilled leaves are a gap-filling default, not an operator-flagged
# priority -- 2 (HIGH) mirrors _bind_subquery's own mapping for the
# compact schema's middle tier (see planner_v3.py's priority-mapping
# table in plan.md's T48 entry); never 1 (CRITICAL, reserved for content
# the model itself flagged) or 3 (MEDIUM, would rank a filled gap below
# ordinary model-authored leaves for no reason).
_FALLBACK_PRIORITY = 2


def _fallback_subquery(branch_id: str, original_query: str) -> PlannedSubquery:
    query_text = FALLBACK_QUERY_TEMPLATES[branch_id].format(query=original_query)
    return PlannedSubquery(
        subquery_id=f"backfill-{branch_id}",
        branch_id=branch_id,
        keyword_query=query_text,
        semantic_query=query_text,
        metadata_filters={},
        priority=_FALLBACK_PRIORITY,
        expected_evidence=f"deterministic backfill for skeleton slot {branch_id!r}",
    )


def validate_and_deduplicate_subqueries(
    subqueries: list[PlannedSubquery],
) -> tuple[list[PlannedSubquery], int]:
    """Global (not per-branch) dedup on the ``(semantic_query,
    keyword_query)`` pair, keep-first (source doc SS7.5's
    ``validate_and_deduplicate``, architect-corrected scope).

    Deliberately plan-wide, matching planner.py's own validator
    (``planner.py:600-628`` checks ``seen_semantic``/``seen_keyword``
    across the whole plan, not per branch) -- a per-branch rule would be
    weaker on both axes and let two branches issue the same retrieval
    twice for zero new evidence. Deliberately a pair match (AND on both
    fields), looser than v2's OR-based reject (fail the whole plan if
    EITHER field repeats): a repair path backfilling one dropped leaf can
    afford to keep a same-keyword-different-semantic leaf; v2's validator
    rejecting an entire plan over one repeated field cannot.

    Returns ``(kept, dropped_count)``.
    """

    seen: set[tuple[str, str]] = set()
    kept: list[PlannedSubquery] = []
    for planned in subqueries:
        key = (_normalized_text(planned.semantic_query), _normalized_text(planned.keyword_query))
        if key in seen:
            continue
        seen.add(key)
        kept.append(planned)
    return kept, len(subqueries) - len(kept)


def normalize_plan(
    compact: CompactQueryPlan,
    *,
    original_query: str,
    as_of: str,
    india_assessment: IndiaRelevanceAssessment | None = None,
) -> QueryPlan:
    """Deterministic repair pipeline: drop -> dedup -> backfill -> bind.

    Never issues a second LLM call under any circumstance (source doc
    SS7.5's entire point -- this function exists so
    :class:`CompactQueryPlanner` never needs one). Order is fixed and
    load-bearing: a slot emptied by the unknown-branch_id drop must still
    be eligible for backfill, and dedup must run before backfill so a
    freshly-backfilled leaf can never collide with a duplicate that
    should have been dropped.

    1. **Drop** every subquery whose ``branch_id`` names no skeleton slot
       (architect-corrected review #038 finding 5: drop-and-continue, not
       fail-closed -- ``branch_id`` is grouping intent, not trusted
       content; a hallucinated label doesn't make the model's actual
       ``semantic_query``/``keyword_query`` suspect). Every dropped
       branch_id is named in a ``planner_degradations`` entry -- nothing
       silent.
    2. **Dedup** the survivors via :func:`validate_and_deduplicate_subqueries`.
       A nonzero drop count also gets a named degradation entry (review
       #042 finding 1: this is model-content loss too, and both T48's and
       T49's live DONE WHEN halves are *measured* rates -- a stored turn
       with no record of what was patched cannot support that measurement
       later).
    3. **Backfill** any skeleton slot still uncovered with one
       deterministic :func:`_fallback_subquery`. Every backfilled
       branch_id also gets a named degradation entry (same reason).
    4. **Bind** the repaired plan via :func:`bind_application_owned_fields`.
       By construction, branch grouping now exactly covers the skeleton
       (no unknown branch_ids survive the drop; no slot is empty after
       backfill), so ``PlanSlotCoverageError`` is not expected to raise
       from this call path -- it remains raised by the pure binder for
       direct callers/tests that skip this function.
    """

    skeleton = build_plan_skeleton(compact.query_type)
    skeleton_set = set(skeleton)

    recognized = [p for p in compact.subqueries if p.branch_id in skeleton_set]
    dropped_branch_ids = sorted({p.branch_id for p in compact.subqueries if p.branch_id not in skeleton_set})

    deduped, dropped_duplicate_count = validate_and_deduplicate_subqueries(recognized)

    covered = {p.branch_id for p in deduped}
    backfilled_branch_ids = [branch_id for branch_id in skeleton if branch_id not in covered]
    backfilled = [_fallback_subquery(branch_id, original_query) for branch_id in backfilled_branch_ids]

    repaired = compact.model_copy(update={"subqueries": deduped + backfilled})
    plan = bind_application_owned_fields(
        repaired, original_query=original_query, as_of=as_of, india_assessment=india_assessment
    )

    degradations: list[str] = [
        f"planner_v3:dropped_unrecognized_branch_id:{branch_id}" for branch_id in dropped_branch_ids
    ]
    if dropped_duplicate_count:
        degradations.append(f"planner_v3:deduplicated_subqueries:{dropped_duplicate_count}")
    degradations.extend(f"planner_v3:backfilled_slot:{branch_id}" for branch_id in backfilled_branch_ids)
    if degradations:
        plan = replace(plan, planner_degradations=tuple(degradations))
    return plan


# --- T49: CompactQueryPlanner -- the live planner.QueryPlanner.plan()
# replacement, selected at pipeline-construction time -------------------


def _deterministic_fallback_plan_v3(
    *,
    submitted_query: str,
    as_of: str,
    india_assessment: IndiaRelevanceAssessment | None,
    reason: str,
) -> QueryPlan:
    """v3 twin of planner.py's ``_deterministic_fallback_plan`` (planner.py:
    232-300) -- deliberately duplicated, not imported (module docstring):
    that function is generic ``contracts.QueryPlan`` degenerate
    construction with no v2-prompt/schema coupling, so duplicating it here
    keeps this module's decoupling promise intact for BEHAVIOR (not just
    the one ruled ``QueryPlannerConfig`` data-only exception). Used when
    the v3 planner call itself fails: invalid/empty JSON, a truncated
    response, or any other error raised out of ``CompactQueryPlanner._live_
    callable``/``parse_compact_query_plan``. Degradation strings are
    prefixed ``planner_v3:`` (vs. v2's ``planner:``) so operators can tell
    which planner path degraded from the string alone.
    """

    subquery_id = "fallback-1"
    subquery = Subquery(
        id=subquery_id,
        question=submitted_query,
        semantic_query=submitted_query,
        keyword_query=submitted_query,
        entities_and_aliases=(),
        date_range="",
        metadata_filters={},
        priority="CRITICAL",
        dependencies=(),
        purpose="Deterministic fallback retrieval after a planner v3 failure.",
        expected_evidence=(),
        relevance_to_original_query=submitted_query,
    )
    branch = AnalysisBranch(branch="fallback", importance="CRITICAL", subqueries=(subquery,))
    india_relevance = IndiaRelevance(
        level=0, reason="planner v3 unavailable; India relevance not assessed", treatment="none"
    )
    central_scenario = CentralScenario(
        core_event_or_relationship=submitted_query,
        direct_effects=(), reciprocal_effects=(), key_mechanisms=(), uncertainties=(),
    )
    return QueryPlan(
        original_query=submitted_query,
        normalized_query=submitted_query,
        as_of=as_of,
        query_type=(),
        interpreted_objective={},
        ambiguities=(),
        time_scope={},
        principal_actors=(),
        secondary_actors=(),
        lens_allocation=(),
        india_relevance=india_relevance,
        central_scenario=central_scenario,
        analysis_branches=(branch,),
        scenario_matrix=(),
        critical_facts_to_establish=(),
        competing_interpretations_to_test=(),
        future_indicators=(),
        suggested_retrieval_order=(subquery_id,),
        india_assessment=india_assessment,
        planner_degradations=(f"planner_v3:fallback_deterministic_plan:{reason}",),
    )


class CompactQueryPlannerFactory:
    """Construct one tools-free Yukta agent for the v3 compact planner,
    without importing Yukta at import time.

    Deliberate near-duplicate of ``planner.YuktaQueryPlannerFactory``'s
    agent-construction mechanics (endpoint normalization, auto-continuation
    suppression) -- see module docstring for why this is duplicated rather
    than imported.
    """

    YUKTA_ROOT = Path("/data/keshav/yukta")

    @staticmethod
    def _normalize_endpoint(endpoint: str) -> str:
        normalized = endpoint.rstrip("/")
        return normalized[:-3] if normalized.endswith("/v1") else normalized

    @staticmethod
    def _without_auto_continuation(vllm_client_class):
        """Expose true generation truncation rather than silently appending
        turns -- same rationale as planner.py's own version (planner.py:
        166-189): a closed JSON plan must be one complete model response.
        """

        class NoAutoContinuationVLLMClient(vllm_client_class):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.gdelt_output_truncated = False

            def generate(self, *args, **kwargs):
                response = super().generate(*args, **kwargs)
                self.gdelt_output_truncated = response.is_incomplete()
                if self.gdelt_output_truncated:
                    response.finish_reason, response.incomplete = "stop", False
                return response

        return NoAutoContinuationVLLMClient

    def build(
        self,
        config: QueryPlannerConfig,
        *,
        profile: IndexGrainProfile = CHUNK_GRAIN_PROFILE,
        json_schema_enabled: bool = False,
    ):
        root = str(self.YUKTA_ROOT)
        if root not in sys.path:
            raise RuntimeError(
                "Yukta must be supplied through PYTHONPATH=/data/keshav/yukta; it is not installed by this project."
            )
        try:
            from yukta import AgentConfig, SystemPrompt, create_agent
            from yukta.core.Clients.vllm_client import VLLMClient
            from yukta.tools.tools_pro import ToolProcessor
        except ImportError as exc:  # pragma: no cover - live mode only
            raise RuntimeError(
                "Yukta is unavailable. Run with PYTHONPATH=/data/keshav/yukta and the project venv."
            ) from exc
        client_options: dict[str, object] = {
            "temperature": config.temperature,
            "max_tokens": config.max_tokens,
            "timeout": config.timeout_s,
            "response_format": compact_query_plan_response_format(json_schema_enabled=json_schema_enabled),
        }
        if config.api_key:
            client_options["api_key"] = config.api_key
        client = self._without_auto_continuation(VLLMClient)(
            model_name=config.model,
            base_url=self._normalize_endpoint(config.endpoint),
            **client_options,
        )
        return create_agent(
            name="gdelt-query-planner-v3",
            system_prompt=SystemPrompt("gdelt-query-planner-v3", load_system_prompt_v3(profile)),
            tools_processor=ToolProcessor(),
            config=AgentConfig(
                verbose=False,
                auto_save_chat=False,
                auto_save_chat_history=False,
                max_iter=1,
            ),
            llm_client=client,
        )


class CompactQueryPlanner:
    """v3 compact-schema planner. Exactly one LLM call per :meth:`plan`
    invocation, on every path -- happy, drop, dedup, backfill, and the
    malformed-output fallback all resolve without a second call (T49's
    entire point; see :func:`normalize_plan`).

    Implements the same duck-typed interface as ``planner.QueryPlanner``
    (``pipeline.py:67``'s call site does not care which): ``plan(query, *,
    as_of=None, india_assessment=None) -> QueryPlan``. Selected instead of
    ``QueryPlanner`` at construction time in
    ``app_support.build_pipeline_from_config`` based on ``config.
    planner_v3_enabled`` -- never both behind a runtime selector.
    """

    def __init__(
        self,
        config: QueryPlannerConfig | None = None,
        *,
        planner_callable=None,
        factory: CompactQueryPlannerFactory | None = None,
        profile: IndexGrainProfile = CHUNK_GRAIN_PROFILE,
        json_schema_enabled: bool = False,
    ):
        if planner_callable is None and config is None:
            raise ValueError("provide either planner_callable for offline use or a live QueryPlannerConfig")
        self._config = config
        self._planner_callable = planner_callable
        self._factory = factory or CompactQueryPlannerFactory()
        self.profile = profile
        self.json_schema_enabled = json_schema_enabled

    def _live_callable(self):
        if self._config is None:
            raise RuntimeError("live compact planner requires QueryPlannerConfig")
        agent = self._factory.build(
            self._config, profile=self.profile, json_schema_enabled=self.json_schema_enabled
        )

        def invoke(query: str, as_of: str | None) -> str:
            current_date = as_of or "not supplied"
            response = agent.invoke(
                "Current date: " + current_date + "\nUser query: " + query,
                use_llm=True,
                reset_conversation=True,
                llm_kwargs={"temperature": self._config.temperature},
            )
            if getattr(agent.llm_client, "gdelt_output_truncated", False):
                raise RuntimeError(
                    "Yukta Query Planner v3 response reached the "
                    f"{self._config.max_tokens}-token output limit"
                )
            if not isinstance(response, str):
                raise RuntimeError("Yukta Query Planner v3 returned a non-string response")
            return response

        return invoke

    def plan(
        self,
        query: str,
        *,
        as_of: str | None = None,
        india_assessment: IndiaRelevanceAssessment | None = None,
        time_context: TimeContext | None = None,
    ) -> QueryPlan:
        """``time_context`` (T66) is the authoritative request time captured
        once at ingress; it is the sole source of ``normalized_as_of`` when
        present, so the "Current date:" line of the v3 prompt and the
        ``as_of`` bound by ``bind_application_owned_fields`` (and by the
        deterministic fallback plan) all come from the application, never from
        a clock read here and never from model output -- ``CompactQueryPlan``
        has no ``as_of`` field at all."""
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        submitted_query = query.strip()
        normalized_as_of = normalize_as_of(as_of, time_context=time_context)
        # Review #042 finding 2: the try/except spans ONLY the LLM call and
        # parse_compact_query_plan -- matching planner.py:440-465's own
        # precedent exactly (that try wraps the call + _bind_and_parse,
        # nothing else). normalize_plan is deliberately OUTSIDE it: a repair
        # bug (e.g. FALLBACK_QUERY_TEMPLATES one entry short of a real
        # branch_id once T47.5's union lands) is an application defect, not
        # a model-output problem, and must not be laundered into a
        # degraded single-subquery plan under a misleading "KeyError"
        # reason -- it must propagate and fail the turn loudly, same as
        # planner.py's own post-parse safety checks running outside its try.
        try:
            if self._planner_callable is not None:
                raw_plan = self._planner_callable(submitted_query, normalized_as_of)
            else:
                raw_plan = self._live_callable()(submitted_query, normalized_as_of)
            compact = parse_compact_query_plan(raw_plan)
        except Exception as exc:  # noqa: BLE001 - any planner-call/validation failure degrades, mirrors planner.py's own precedent, never fails the turn
            plan = _deterministic_fallback_plan_v3(
                submitted_query=submitted_query,
                as_of=normalized_as_of,
                india_assessment=india_assessment,
                reason=type(exc).__name__,
            )
        else:
            plan = normalize_plan(
                compact,
                original_query=submitted_query,
                as_of=normalized_as_of,
                india_assessment=india_assessment,
            )
        # T67: both paths -- the normalized plan and the deterministic fallback
        # -- carry the same application-owned temporal intent. A no-op without
        # a time_context, so legacy callers see the pre-T67 plan.
        return attach_temporal_intent(plan, query=submitted_query, time_context=time_context)
