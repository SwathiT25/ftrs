"""Deterministic query/time coverage accounting; never infer exhaustiveness."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .contracts import BranchResult, SourcePlan, TimeScope, TimestampPrecision


@dataclass(frozen=True)
class CoverageReport:
    source: str
    planned_subquery_ids: tuple[str, ...]
    covered_subquery_ids: tuple[str, ...]
    missing_subquery_ids: tuple[str, ...]
    relevant_evidence_ids: tuple[str, ...]
    usable_evidence_ids: tuple[str, ...]
    unusable_time_evidence_ids: tuple[str, ...]
    reported_branch_status: str
    limitations: tuple[str, ...]
    exhaustive: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "source": self.source,
            "planned_subquery_ids": list(self.planned_subquery_ids),
            "covered_subquery_ids": list(self.covered_subquery_ids),
            "missing_subquery_ids": list(self.missing_subquery_ids),
            "relevant_evidence_ids": list(self.relevant_evidence_ids),
            "usable_evidence_ids": list(self.usable_evidence_ids),
            "unusable_time_evidence_ids": list(self.unusable_time_evidence_ids),
            "reported_branch_status": self.reported_branch_status,
            "limitations": list(self.limitations),
            "exhaustive": False,
        }


def evaluate_coverage(
    plan: SourcePlan,
    result: BranchResult,
    scope: TimeScope | None = None,
) -> CoverageReport:
    if plan.source != result.source:
        raise ValueError("source plan and branch result must refer to the same source")

    planned_ids = tuple(query.id for query in plan.subqueries)
    relevant = tuple(item for item in result.evidence if item.title.strip() or item.text.strip())
    planned_set = set(planned_ids)
    undeclared = sorted({item.subquery_id for item in relevant} - planned_set)
    if undeclared:
        raise ValueError("evidence references unplanned subquery ids: " + ", ".join(undeclared))

    usable_ids: list[str] = []
    unusable_time_ids: list[str] = []
    non_strict_time_caveats: list[str] = []
    older_policy_context_ids: list[str] = []
    # Never trust adapter-declared query coverage without usable evidence.
    covered: set[str] = set()

    for evidence in relevant:
        time_usable = True
        if scope is not None and scope.strict:
            # Exact-time requests require instants; calendar scopes may admit
            # fully contained publication days. Estimated/missing remain excluded.
            time_usable = scope.admits(evidence.published_at, evidence.timestamp_precision)
            if not time_usable:
                unusable_time_ids.append(evidence.id)
        elif scope is not None and (
            evidence.timestamp_precision != TimestampPrecision.VERIFIED
            or evidence.published_at is None
        ):
            # Vague recent/latest windows are policy scopes; do not discard
            # contextual hits solely for uncertain time, but expose caveats.
            non_strict_time_caveats.append(evidence.id)
        elif scope is not None and scope.strict is False and not scope.contains(evidence.published_at):
            # Keep older verified evidence as context in policy recency mode,
            # but do not hide that it falls outside the policy window.
            older_policy_context_ids.append(evidence.id)
        if time_usable:
            usable_ids.append(evidence.id)
            covered.add(evidence.subquery_id)

    covered_ids = tuple(item for item in planned_ids if item in covered)
    missing_ids = tuple(item for item in planned_ids if item not in covered)
    limitations = list(result.limitations)
    if missing_ids:
        limitations.append("planned subqueries without usable evidence: " + ", ".join(missing_ids))
    if unusable_time_ids:
        limitations.append("evidence not verified inside requested time scope: " + ", ".join(unusable_time_ids))
    if non_strict_time_caveats:
        limitations.append("non-strict-scope evidence has estimated or unknown timestamps: " + ", ".join(non_strict_time_caveats))
    if older_policy_context_ids:
        limitations.append("older evidence retained as context outside the non-strict recency window: " + ", ".join(older_policy_context_ids))
    if result.status.value != "complete":
        limitations.append("branch reported status: " + result.status.value)

    # Even hits for every planned query do not demonstrate retrieval exhaustiveness.
    return CoverageReport(
        source=plan.source,
        planned_subquery_ids=planned_ids,
        covered_subquery_ids=covered_ids,
        missing_subquery_ids=missing_ids,
        relevant_evidence_ids=tuple(item.id for item in relevant),
        usable_evidence_ids=tuple(usable_ids),
        unusable_time_evidence_ids=tuple(unusable_time_ids),
        reported_branch_status=result.status.value,
        limitations=tuple(dict.fromkeys(limitations)),
    )


_NOUN = {"news": "articles", "social": "posts"}
_REASON = {"cap": "the result cap was reached", "timeout": "it ran out of time",
           "budget": "the request budget ran out", "error": "the source was unavailable"}


def pagination_notes(branches: Mapping[str, BranchResult], prior_returned: Mapping[str, int] | None = None,
                     *, hybrid: bool = False) -> list[str]:
    """Deterministic (no model) coverage lines for paged or incomplete branches.

    ``has_more`` -> "Showing 10 of ~47 posts; ask for more to continue." (``shown`` is cumulative over the pages of
    one request: ``prior_returned`` plus this page). ``incomplete_reason`` -> that source was incomplete and,
    when a resume cursor exists, can be continued. Cursors themselves are never read or printed here.
    """
    notes: list[str] = []
    for source, branch in branches.items():
        noun = _NOUN.get(source, "items")
        label = f"{source.capitalize()}: " if hybrid else ""
        shown = int((prior_returned or {}).get(source, 0)) + len(branch.evidence)
        total = branch.estimated_total
        if branch.has_more and shown:      # nothing shown: "more are available" would be a false promise
            if total is not None and total >= shown:
                notes.append(f"{label}Showing {shown} of ~{total} {noun}; ask for more to continue.")
            else:
                notes.append(f"{label}Showing {shown} {noun} so far; more are available, ask for more to continue.")
        reason = branch.incomplete_reason
        if reason and not (reason == "cap" and branch.has_more):
            resume = " Ask me to continue and I will resume it." if branch.continuation else ""
            notes.append(f"{source.capitalize()} search was incomplete ({_REASON.get(reason, reason)}).{resume}")
    return notes


__all__ = ["CoverageReport", "evaluate_coverage", "pagination_notes"]
