"""Time/coverage metadata and presentation-only answer finalization."""

from __future__ import annotations

from datetime import timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from .contracts import BranchResult, SourcePlan, TimeScope, TimestampPrecision

IST = ZoneInfo("Asia/Kolkata")


def _unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(value.strip() for value in values if isinstance(value, str) and value.strip()))


def news_recency_limitations(branch: BranchResult | None) -> list[str]:
    """Port the app-owned News disclosure contract without reading article text."""
    if branch is None or branch.source != "news":
        return []
    metrics = branch.metrics
    code = str(metrics.get("recency_code", ""))
    unknown = _nonnegative_int(metrics.get("recency_unknown_publication_date_count", 0))
    excluded = _nonnegative_int(metrics.get("recency_scope_excluded_count", metrics.get("strict_scope_excluded", 0)))
    anomalies = _nonnegative_int(metrics.get("recency_anomaly_count", 0))
    limitations: list[str] = []
    if code == "older_evidence_fallback":
        limitations.append("Application recency state: only older verified publication evidence was selected; no recent evidence was selected.")
    if code == "unknown_publication_dates" or unknown:
        limitations.append(f"Application recency state: {unknown} candidate document(s) had no verified publication date.")
    if code == "no_evidence":
        limitations.append("Application recency state: no verified evidence was available for this request.")
    if excluded:
        limitations.append(
            f"Application recency state: {excluded} candidate document(s) were excluded "
            "from the requested time scope because their publication timestamp was unverified or outside it."
        )
    if code == "date_anomaly" or anomalies:
        limitations.append(f"Application recency state: {anomalies} candidate document(s) had a publication date after the request as-of date and require caution.")
    return limitations


def _nonnegative_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def coverage_summary(
    *,
    plans: dict[str, SourcePlan | None],
    branches: dict[str, BranchResult],
    scope: TimeScope,
    reports: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for source, source_plan in plans.items():
        if source_plan is None:
            continue
        branch = branches.get(source)
        report = (reports or {}).get(source, {})
        items = tuple(branch.evidence) if branch else ()
        unknown = sum(
            1 for item in items
            if item.timestamp_precision == TimestampPrecision.UNKNOWN or item.published_at is None
        )
        estimated = sum(1 for item in items if item.timestamp_precision == TimestampPrecision.ESTIMATED)
        day_only = sum(1 for item in items if item.timestamp_precision == TimestampPrecision.DAY)
        verified = sum(1 for item in items if item.timestamp_precision == TimestampPrecision.VERIFIED and item.published_at is not None)
        usable = sum(
            1 for item in items
            if not scope.strict or (
                scope.admits(item.published_at, item.timestamp_precision)
            )
        )
        planned = list(report.get("planned_subquery_ids", [q.id for q in source_plan.subqueries]))
        evidence_covered = list(dict.fromkeys(
            item.subquery_id for item in items
            if item.subquery_id in planned
            and (item.title.strip() or item.text.strip())
            and (
                not scope.strict
                or scope.admits(item.published_at, item.timestamp_precision)
            )
        ))
        # Branch declarations are advisory. When the service has not supplied
        # its deterministic coverage report, derive coverage from evidence.
        covered = list(report.get("covered_subquery_ids", evidence_covered))
        if not report:
            covered = evidence_covered
        time_caveats: list[str] = []
        if source == "news" and (unknown or estimated or day_only):
            time_caveats.append(
                f"{unknown + estimated + day_only} News item(s) have publication-time precision below a verified instant."
            )
        if source == "social" and unknown:
            time_caveats.append(f"{unknown} Social item(s) have unknown timestamps and cannot establish when the posts were created.")
        if source == "social" and estimated:
            time_caveats.append(f"{estimated} Social item(s) have estimated timestamps; treat their timing as uncertain.")
        if source == "social" and day_only:
            time_caveats.append(f"{day_only} Social item(s) have day-only timestamps; exact posting times are unavailable.")
            if scope.strict and not scope.allow_day_precision:
                time_caveats.append(f"{day_only} day-precision Social item(s) cannot establish membership in the strict time window.")
        limitations = _unique((
            *(branch.limitations if branch else ("source result unavailable",)),
            *(report.get("limitations", []) if isinstance(report.get("limitations", []), (list, tuple)) else ()),
            *news_recency_limitations(branch),
            *time_caveats,
        ))
        output[source] = {
            "status": branch.status.value if branch else "dependency_error",
            "queries": len(planned),
            "query_ids": planned,
            "covered_queries": len(covered),
            "covered_query_ids": covered,
            "missing_query_ids": list(report.get("missing_subquery_ids", [q for q in planned if q not in covered])),
            "hits": len(items),
            "usable_hits": usable,
            "planned_subquery_ids": planned,
            "usable_evidence_ids": [
                item.id for item in items
                if not scope.strict or (
                    scope.admits(item.published_at, item.timestamp_precision)
                )
            ],
            "unusable_time_evidence_ids": [
                item.id for item in items
                if scope.strict and not (
                    scope.admits(item.published_at, item.timestamp_precision)
                )
            ],
            "unknown_time": unknown,
            "estimated_time": estimated,
            "day_precision_time": day_only,
            "verified_time": verified,
            "limitations": limitations,
            "exhaustive": False,
        }
    as_of = scope.as_of.astimezone(timezone.utc)
    time_limitations = list(scope.limitations)
    if any(item.startswith("vague_recent_window_days=") for item in scope.limitations):
        days = next(item.split("=", 1)[1] for item in scope.limitations if item.startswith("vague_recent_window_days="))
        time_limitations.append(f"Default recent window: {days} days; this policy window is not an exhaustive latest-content guarantee.")
    output["time"] = {
        "as_of_utc": as_of.isoformat(),
        "as_of_ist": as_of.astimezone(IST).isoformat(),
        "start_utc": scope.start_utc.isoformat() if scope.start_utc else None,
        "start_ist": scope.start_utc.astimezone(IST).isoformat() if scope.start_utc else None,
        "end_utc": scope.end_utc.isoformat() if scope.end_utc else None,
        "end_ist": scope.end_utc.astimezone(IST).isoformat() if scope.end_utc else None,
        "timezone": "Asia/Kolkata",
        "mode": scope.mode,
        "strict": scope.strict,
        "limitations": _unique(time_limitations),
    }
    return output


def finalize_response(
    *, answer_markdown: str, citations: list[dict[str, Any]], status: str,
    next_action: str | None, coverage: dict[str, Any], branches: dict[str, BranchResult],
    scope: TimeScope,
) -> dict[str, Any]:
    # Operational diagnostics remain in API metadata and traces, not the answer.
    return {
        "answer_markdown": answer_markdown.rstrip(),
        "citations": citations,
        "coverage": coverage,
        "status": status,
        "timings_ms": {},
        "next_action": next_action,
    }


__all__ = ["coverage_summary", "finalize_response", "news_recency_limitations"]
