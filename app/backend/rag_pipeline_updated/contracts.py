"""Strict, stdlib-only contracts for untrusted Query Planner output."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Mapping, Sequence

if TYPE_CHECKING:
    from .india_router import IndiaRelevanceAssessment
    from .temporal_intent import TemporalPlanIntent


PRIORITIES = frozenset({"CRITICAL", "HIGH", "MEDIUM", "LOW"})
INDIA_WEIGHT_GUIDANCE: dict[int, tuple[float, float]] = {
    0: (0.0, 3.0),
    1: (3.0, 8.0),
    2: (8.0, 20.0),
    3: (20.0, 40.0),
    4: (50.0, 80.0),
    5: (80.0, 100.0),
}
_WEIGHT_RANGE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*%\s*$")
_JSON_FENCE = re.compile(r"\A\s*```json\s*\n(.*?)\n?```\s*\Z", re.IGNORECASE | re.DOTALL)
_ROOT_KEYS = frozenset({
    "original_query", "normalized_query", "as_of", "query_type", "interpreted_objective",
    "ambiguities", "time_scope", "principal_actors", "secondary_actors", "lens_allocation",
    "india_relevance", "central_scenario", "analysis_branches", "scenario_matrix",
    "critical_facts_to_establish", "competing_interpretations_to_test", "future_indicators",
    "suggested_retrieval_order",
})
_LENS_KEYS = frozenset({"lens", "relevance_level", "approximate_weight", "reason"})
_INDIA_RELEVANCE_KEYS = frozenset({"level", "reason", "treatment"})
_CENTRAL_SCENARIO_KEYS = frozenset({
    "core_event_or_relationship", "direct_effects", "reciprocal_effects", "key_mechanisms", "uncertainties",
})
_BRANCH_KEYS = frozenset({"branch", "importance", "subqueries"})
_SUBQUERY_KEYS = frozenset({
    "id", "question", "semantic_query", "keyword_query", "entities_and_aliases", "date_range",
    "metadata_filters", "priority", "dependencies", "purpose", "expected_evidence",
    "relevance_to_original_query",
})


class PlannerValidationError(ValueError):
    """Actionable validation error for an untrusted planner response."""


def _fail(path: str, message: str) -> None:
    raise PlannerValidationError(f"{path}: {message}")


def _object(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        _fail(path, "must be a JSON object")
    return value


def _strict_object(value: Any, path: str, required_keys: frozenset[str]) -> Mapping[str, Any]:
    data = _object(value, path)
    actual_keys = set(data)
    missing = sorted(required_keys - actual_keys)
    extra = sorted(actual_keys - required_keys)
    if missing:
        _fail(path, f"is missing required keys: {missing}")
    if extra:
        _fail(path, f"contains unknown keys: {extra}")
    return data


def _list(value: Any, path: str) -> Sequence[Any]:
    if not isinstance(value, list):
        _fail(path, "must be a JSON array")
    return value


def _string(value: Any, path: str, *, nonempty: bool = True) -> str:
    if not isinstance(value, str):
        _fail(path, "must be a string")
    if nonempty and not value.strip():
        _fail(path, "must not be blank")
    return value


def _strings(value: Any, path: str) -> tuple[str, ...]:
    return tuple(_string(item, f"{path}[{index}]") for index, item in enumerate(_list(value, path)))


def _priority(value: Any, path: str) -> str:
    priority = _string(value, path)
    if priority not in PRIORITIES:
        _fail(path, f"must be one of {sorted(PRIORITIES)}; got {priority!r}")
    return priority


def _weight_range(value: Any, path: str) -> tuple[float, float, str]:
    weight = _string(value, path)
    match = _WEIGHT_RANGE.match(weight)
    if not match:
        _fail(path, "must use the form 'min-max%', for example '8-20%'")
    minimum, maximum = float(match.group(1)), float(match.group(2))
    if minimum > maximum or minimum < 0 or maximum > 100:
        _fail(path, "must be an ascending percentage range within 0-100")
    return minimum, maximum, weight


def extract_json_payload(raw: str) -> Mapping[str, Any]:
    """Accept a raw JSON object or exactly one complete ```json fenced object."""
    if not isinstance(raw, str) or not raw.strip():
        _fail("planner_output", "must be a non-empty raw JSON object or one complete ```json fence")
    candidate = raw.strip()
    if candidate.count("```") > 2:
        _fail("planner_output", "must contain exactly one complete markdown JSON fence and no surrounding prose")
    fence = _JSON_FENCE.match(candidate)
    if fence:
        candidate = fence.group(1).strip()
    elif "```" in candidate:
        _fail("planner_output", "must contain exactly one complete markdown JSON fence and no surrounding prose")
    def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        decoded: dict[str, Any] = {}
        for key, value in pairs:
            if key in decoded:
                _fail("planner_output", f"contains duplicate JSON key {key!r}")
            decoded[key] = value
        return decoded

    try:
        decoded = json.loads(candidate, object_pairs_hook=reject_duplicate_keys)
    except json.JSONDecodeError as exc:
        _fail("planner_output", f"invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}")
    return _object(decoded, "planner_output")


def bind_query_plan_identity(raw: str, *, original_query: str, as_of: str) -> str:
    """Bind invocation-owned fields after safe extraction and root-schema validation.

    The model output remains untrusted for every substantive planning field.  The
    caller, however, owns the exact submitted query and invocation date, so those
    two root fields are deterministically replaced before the normal complete
    plan validation runs.
    """
    data = _strict_object(extract_json_payload(raw), "planner_output", _ROOT_KEYS)
    bound_data = dict(data)
    bound_data["original_query"] = original_query
    bound_data["as_of"] = as_of
    _normalize_india_lens_display_metadata(bound_data)
    return json.dumps(bound_data, separators=(",", ":"))


def bind_query_plan_india_assessment(
    raw: str,
    *,
    original_query: str,
    as_of: str,
    assessment: "IndiaRelevanceAssessment",
) -> str:
    """Bind trusted router fields while leaving the substantive plan fail-closed.

    This intentionally does not create, remove, or select an India lens.  It
    only replaces the redundant model-owned values after the planner supplied
    one structurally valid India lens. Missing, duplicate, malformed, and all
    non-India/substantive planning data then reach the unchanged strict parser.
    """
    data = _strict_object(extract_json_payload(raw), "planner_output", _ROOT_KEYS)
    bound_data = dict(data)
    bound_data["original_query"] = original_query
    bound_data["as_of"] = as_of
    _strict_object(bound_data.get("india_relevance"), "india_relevance", _INDIA_RELEVANCE_KEYS)
    bound_data["india_relevance"] = {
        "level": assessment.level,
        "reason": assessment.explanation,
        "treatment": assessment.treatment,
    }
    india_index = _normalize_non_india_lens_relevance_levels(bound_data)
    if india_index is not None:
        minimum, maximum = INDIA_WEIGHT_GUIDANCE[assessment.level]
        rebound_lenses = list(_list(bound_data.get("lens_allocation"), "lens_allocation"))
        india_lens = dict(_strict_object(rebound_lenses[india_index], f"lens_allocation[{india_index}]", _LENS_KEYS))
        india_lens["relevance_level"] = assessment.level
        india_lens["approximate_weight"] = f"{minimum:g}-{maximum:g}%"
        rebound_lenses[india_index] = india_lens
        bound_data["lens_allocation"] = rebound_lenses
    return json.dumps(bound_data, separators=(",", ":"))


def _normalize_non_india_lens_relevance_levels(data: dict[str, Any]) -> int | None:
    """Clear redundant non-India lens levels after closed-schema validation.

    A relevance level belongs exclusively to the canonical India lens.  Once
    the root caller has established closed lens objects and exactly one
    canonical India lens, an integer 0-5 on a non-India lens is redundant
    model display metadata and is deterministically cleared. Other types or
    values remain fail-closed rather than being erased. This deliberately does
    not repair any other field or create/select an India lens.
    """
    lenses = _list(data.get("lens_allocation"), "lens_allocation")
    parsed_lenses = [
        _strict_object(lens, f"lens_allocation[{index}]", _LENS_KEYS)
        for index, lens in enumerate(lenses)
    ]
    india_indexes = [
        index for index, lens in enumerate(parsed_lenses)
        if _string(lens.get("lens"), f"lens_allocation[{index}].lens").strip().casefold() == "india"
    ]
    if len(india_indexes) != 1:
        return None

    india_index = india_indexes[0]
    normalized_lenses = [dict(lens) for lens in parsed_lenses]
    for index, lens in enumerate(normalized_lenses):
        if index != india_index:
            level = lens.get("relevance_level")
            if level is None:
                continue
            if isinstance(level, bool) or not isinstance(level, int) or level not in INDIA_WEIGHT_GUIDANCE:
                _fail(
                    f"lens_allocation[{index}].relevance_level",
                    "must be null or an integer between 0 and 5 before normalization",
                )
            lens["relevance_level"] = None
    data["lens_allocation"] = normalized_lenses
    return india_index


def _normalize_india_lens_display_metadata(data: dict[str, Any]) -> None:
    """Bind the redundant India lens display fields to the validated India level.

    This is deliberately narrower than plan repair.  It only runs after the
    root and India/lens closed schemas are intact, needs one canonical India
    lens, and refuses to act on an unknown India level or unknown India-lens
    relevance level.  The separate non-India level normalization remains
    limited to that redundant display metadata; every substantive field is
    left for the ordinary strict parser to validate unchanged.
    """
    india_data = _strict_object(data.get("india_relevance"), "india_relevance", _INDIA_RELEVANCE_KEYS)
    india_level = india_data.get("level")
    if (
        isinstance(india_level, bool)
        or not isinstance(india_level, int)
        or india_level not in INDIA_WEIGHT_GUIDANCE
    ):
        return

    india_index = _normalize_non_india_lens_relevance_levels(data)
    if india_index is None:
        return

    normalized_lenses = list(_list(data.get("lens_allocation"), "lens_allocation"))
    india_lens = _strict_object(normalized_lenses[india_index], f"lens_allocation[{india_index}]", _LENS_KEYS)
    lens_level = india_lens.get("relevance_level")
    if (
        isinstance(lens_level, bool)
        or not isinstance(lens_level, int)
        or lens_level not in INDIA_WEIGHT_GUIDANCE
    ):
        return

    minimum, maximum = INDIA_WEIGHT_GUIDANCE[india_level]
    normalized_lens = dict(india_lens)
    normalized_lens["relevance_level"] = india_level
    normalized_lens["approximate_weight"] = f"{minimum:g}-{maximum:g}%"
    normalized_lenses[india_index] = normalized_lens
    data["lens_allocation"] = normalized_lenses


@dataclass(frozen=True)
class LensAllocation:
    lens: str
    relevance_level: int | None
    approximate_weight: str
    reason: str


@dataclass(frozen=True)
class IndiaRelevance:
    level: int
    reason: str
    treatment: str


@dataclass(frozen=True)
class CentralScenario:
    core_event_or_relationship: str
    direct_effects: tuple[str, ...]
    reciprocal_effects: tuple[str, ...]
    key_mechanisms: tuple[str, ...]
    uncertainties: tuple[str, ...]


@dataclass(frozen=True)
class Subquery:
    id: str
    question: str
    semantic_query: str
    keyword_query: str
    entities_and_aliases: tuple[str, ...]
    date_range: str
    metadata_filters: Mapping[str, Any]
    priority: str
    dependencies: tuple[str, ...]
    purpose: str
    expected_evidence: tuple[str, ...]
    relevance_to_original_query: str


@dataclass(frozen=True)
class AnalysisBranch:
    branch: str
    importance: str
    subqueries: tuple[Subquery, ...]


@dataclass(frozen=True)
class QueryPlan:
    original_query: str
    normalized_query: str
    as_of: str
    query_type: tuple[str, ...]
    interpreted_objective: Mapping[str, Any]
    ambiguities: tuple[str, ...]
    time_scope: Mapping[str, Any]
    principal_actors: tuple[str, ...]
    secondary_actors: tuple[str, ...]
    lens_allocation: tuple[LensAllocation, ...]
    india_relevance: IndiaRelevance
    central_scenario: CentralScenario
    analysis_branches: tuple[AnalysisBranch, ...]
    scenario_matrix: tuple[Mapping[str, Any], ...]
    critical_facts_to_establish: tuple[str, ...]
    competing_interpretations_to_test: tuple[str, ...]
    future_indicators: tuple[str, ...]
    suggested_retrieval_order: tuple[str, ...]
    # Invocation-owned context attached by the router after the closed planner
    # contract has parsed. Kept optional for direct/offline planner callers.
    india_assessment: "IndiaRelevanceAssessment | None" = None
    # Invocation-owned planner diagnostics. These are deliberately outside the
    # model's closed JSON contract: a repair warning must not be forgeable by a
    # model response and remains visible to operators/presenters.
    planner_degradations: tuple[str, ...] = ()
    # Invocation-owned temporal scope (T67), resolved deterministically from
    # the analyst's own words against the request TimeContext. Deliberately
    # NOT derived from the model-authored ``time_scope`` above or from any
    # ``Subquery.date_range``; both stay untouched but non-authoritative.
    # Optional so every pre-T67 caller and offline planner double is unchanged.
    temporal_intent: "TemporalPlanIntent | None" = None


def _parse_lens_allocation(value: Any, path: str) -> LensAllocation:
    data = _strict_object(value, path, _LENS_KEYS)
    lens_name = _string(data.get("lens"), f"{path}.lens")
    canonical_india = lens_name.strip().casefold() == "india"
    level = data.get("relevance_level")
    if canonical_india:
        if isinstance(level, bool) or not isinstance(level, int) or level not in INDIA_WEIGHT_GUIDANCE:
            _fail(f"{path}.relevance_level", "must be an integer between 0 and 5 for the India lens")
        lens_name = "India"
    elif level is not None:
        _fail(f"{path}.relevance_level", "must be null for every non-India lens")
    _, _, weight = _weight_range(data.get("approximate_weight"), f"{path}.approximate_weight")
    return LensAllocation(
        lens=lens_name,
        relevance_level=level,
        approximate_weight=weight,
        reason=_string(data.get("reason"), f"{path}.reason"),
    )


def _parse_india_relevance(value: Any) -> IndiaRelevance:
    data = _strict_object(value, "india_relevance", _INDIA_RELEVANCE_KEYS)
    level = data.get("level")
    if isinstance(level, bool) or not isinstance(level, int) or level not in INDIA_WEIGHT_GUIDANCE:
        _fail("india_relevance.level", "must be an integer between 0 and 5")
    return IndiaRelevance(
        level=level,
        reason=_string(data.get("reason"), "india_relevance.reason"),
        treatment=_string(data.get("treatment"), "india_relevance.treatment"),
    )


def _parse_subquery(value: Any, path: str) -> Subquery:
    data = _strict_object(value, path, _SUBQUERY_KEYS)
    return Subquery(
        id=_string(data.get("id"), f"{path}.id"),
        question=_string(data.get("question"), f"{path}.question"),
        semantic_query=_string(data.get("semantic_query"), f"{path}.semantic_query"),
        keyword_query=_string(data.get("keyword_query"), f"{path}.keyword_query"),
        entities_and_aliases=_strings(data.get("entities_and_aliases"), f"{path}.entities_and_aliases"),
        date_range=_string(data.get("date_range"), f"{path}.date_range"),
        metadata_filters=dict(_object(data.get("metadata_filters"), f"{path}.metadata_filters")),
        priority=_priority(data.get("priority"), f"{path}.priority"),
        dependencies=_strings(data.get("dependencies"), f"{path}.dependencies"),
        purpose=_string(data.get("purpose"), f"{path}.purpose"),
        expected_evidence=_strings(data.get("expected_evidence"), f"{path}.expected_evidence"),
        relevance_to_original_query=_string(
            data.get("relevance_to_original_query"), f"{path}.relevance_to_original_query"
        ),
    )


def _parse_branch(value: Any, path: str) -> AnalysisBranch:
    data = _strict_object(value, path, _BRANCH_KEYS)
    subqueries = tuple(
        _parse_subquery(item, f"{path}.subqueries[{index}]")
        for index, item in enumerate(_list(data.get("subqueries"), f"{path}.subqueries"))
    )
    if not subqueries:
        _fail(f"{path}.subqueries", "must contain at least one subquery")
    return AnalysisBranch(
        branch=_string(data.get("branch"), f"{path}.branch"),
        importance=_priority(data.get("importance"), f"{path}.importance"),
        subqueries=subqueries,
    )


def _validate_dependencies(subqueries: Sequence[Subquery], retrieval_order: Sequence[str]) -> None:
    by_id: dict[str, Subquery] = {}
    for subquery in subqueries:
        if subquery.id in by_id:
            _fail("analysis_branches", f"contains duplicate subquery id {subquery.id!r}")
        by_id[subquery.id] = subquery
    for subquery in subqueries:
        for dependency in subquery.dependencies:
            if dependency not in by_id:
                _fail(f"subquery[{subquery.id}].dependencies", f"references unknown subquery id {dependency!r}")
            if dependency == subquery.id:
                _fail(f"subquery[{subquery.id}].dependencies", "must not depend on itself")
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> None:
        if node in visiting:
            _fail("analysis_branches", f"contains cyclic dependency involving subquery id {node!r}")
        if node in visited:
            return
        visiting.add(node)
        for dependency in by_id[node].dependencies:
            visit(dependency)
        visiting.remove(node)
        visited.add(node)

    for identifier in by_id:
        visit(identifier)
    seen: set[str] = set()
    for identifier in retrieval_order:
        if identifier not in by_id:
            _fail("suggested_retrieval_order", f"references unknown subquery id {identifier!r}")
        if identifier in seen:
            _fail("suggested_retrieval_order", f"contains duplicate subquery id {identifier!r}")
        seen.add(identifier)
    missing = sorted(set(by_id) - seen)
    if missing:
        _fail("suggested_retrieval_order", f"must include every subquery id exactly once; missing {missing}")
    position = {identifier: index for index, identifier in enumerate(retrieval_order)}
    for subquery in subqueries:
        for dependency in subquery.dependencies:
            if position[dependency] >= position[subquery.id]:
                _fail(
                    "suggested_retrieval_order",
                    f"must place dependency {dependency!r} before dependent {subquery.id!r}",
                )


def _validate_india_weight(lenses: Sequence[LensAllocation], india: IndiaRelevance) -> None:
    india_lenses = [lens for lens in lenses if lens.lens == "India"]
    if len(india_lenses) != 1:
        _fail("lens_allocation", "must contain exactly one India lens allocation")
    india_lens = india_lenses[0]
    non_india_lenses = [lens for lens in lenses if lens.lens != "India"]
    if not non_india_lenses:
        _fail("lens_allocation", "must contain at least one non-India lens allocation")
    if india_lens.relevance_level != india.level:
        _fail("lens_allocation India relevance_level", f"must match india_relevance.level {india.level}")
    minimum, maximum, _ = _weight_range(india_lens.approximate_weight, "lens_allocation India approximate_weight")
    allowed_minimum, allowed_maximum = INDIA_WEIGHT_GUIDANCE[india.level]
    if minimum < allowed_minimum or maximum > allowed_maximum:
        _fail(
            "lens_allocation India approximate_weight",
            f"{minimum:g}-{maximum:g}% is outside level {india.level} guidance {allowed_minimum:g}-{allowed_maximum:g}%",
        )
    india_midpoint = (minimum + maximum) / 2
    non_india_midpoints = [
        sum(_weight_range(lens.approximate_weight, f"lens_allocation {lens.lens} approximate_weight")[:2]) / 2
        for lens in non_india_lenses
    ]
    if india.level <= 2 and not any(midpoint > india_midpoint for midpoint in non_india_midpoints):
        _fail(
            "lens_allocation",
            "India levels 0-2 require at least one non-India lens with a greater weight midpoint",
        )
    if india.level >= 4 and any(midpoint > india_midpoint for midpoint in non_india_midpoints):
        _fail(
            "lens_allocation",
            "India levels 4-5 require India to have at least as great a weight midpoint as every non-India lens",
        )


def parse_query_plan(raw: str) -> QueryPlan:
    """Extract and validate a planner response into a complete QueryPlan."""
    data = _strict_object(extract_json_payload(raw), "planner_output", _ROOT_KEYS)
    india = _parse_india_relevance(data.get("india_relevance"))
    lenses = tuple(
        _parse_lens_allocation(item, f"lens_allocation[{index}]")
        for index, item in enumerate(_list(data.get("lens_allocation"), "lens_allocation"))
    )
    if not lenses:
        _fail("lens_allocation", "must contain at least one allocation")
    _validate_india_weight(lenses, india)
    scenario_data = _strict_object(data.get("central_scenario"), "central_scenario", _CENTRAL_SCENARIO_KEYS)
    scenario = CentralScenario(
        core_event_or_relationship=_string(
            scenario_data.get("core_event_or_relationship"), "central_scenario.core_event_or_relationship"
        ),
        direct_effects=_strings(scenario_data.get("direct_effects"), "central_scenario.direct_effects"),
        reciprocal_effects=_strings(scenario_data.get("reciprocal_effects"), "central_scenario.reciprocal_effects"),
        key_mechanisms=_strings(scenario_data.get("key_mechanisms"), "central_scenario.key_mechanisms"),
        uncertainties=_strings(scenario_data.get("uncertainties"), "central_scenario.uncertainties"),
    )
    branches = tuple(
        _parse_branch(item, f"analysis_branches[{index}]")
        for index, item in enumerate(_list(data.get("analysis_branches"), "analysis_branches"))
    )
    if not branches:
        _fail("analysis_branches", "must contain at least one branch")
    order = _strings(data.get("suggested_retrieval_order"), "suggested_retrieval_order")
    all_subqueries = tuple(subquery for branch in branches for subquery in branch.subqueries)
    _validate_dependencies(all_subqueries, order)
    matrix = tuple(
        dict(_object(item, f"scenario_matrix[{index}]"))
        for index, item in enumerate(_list(data.get("scenario_matrix"), "scenario_matrix"))
    )
    return QueryPlan(
        original_query=_string(data.get("original_query"), "original_query"),
        normalized_query=_string(data.get("normalized_query"), "normalized_query"),
        as_of=_string(data.get("as_of"), "as_of"),
        query_type=_strings(data.get("query_type"), "query_type"),
        interpreted_objective=dict(_object(data.get("interpreted_objective"), "interpreted_objective")),
        ambiguities=_strings(data.get("ambiguities"), "ambiguities"),
        time_scope=dict(_object(data.get("time_scope"), "time_scope")),
        principal_actors=_strings(data.get("principal_actors"), "principal_actors"),
        secondary_actors=_strings(data.get("secondary_actors"), "secondary_actors"),
        lens_allocation=lenses,
        india_relevance=india,
        central_scenario=scenario,
        analysis_branches=branches,
        scenario_matrix=matrix,
        critical_facts_to_establish=_strings(data.get("critical_facts_to_establish"), "critical_facts_to_establish"),
        competing_interpretations_to_test=_strings(
            data.get("competing_interpretations_to_test"), "competing_interpretations_to_test"
        ),
        future_indicators=_strings(data.get("future_indicators"), "future_indicators"),
        suggested_retrieval_order=order,
    )
