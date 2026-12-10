"""Application-owned recency outcome for retrieval and final synthesis.

This module intentionally accepts only application-owned temporal intent/time
and normalized ``SearchHit`` metadata.  It never reads article text and never
asks the model to explain freshness or the current date.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Iterable, TYPE_CHECKING

if TYPE_CHECKING:
    from .retrieval import SearchHit
    from .temporal_intent import TemporalPlanIntent
    from .time_context import TimeContext


RECENCY_PROVENANCE = "application"
RECENCY_CODES = frozenset({
    "feature_disabled",
    "recent_evidence",
    "older_evidence_fallback",
    "unknown_publication_dates",
    "no_evidence",
    "date_anomaly",
    "explicit_scope_evidence",
})
RECENCY_POLICY_MODES = frozenset({"default_recent", "latest", "relative_window"})


def _policy_active(temporal_plan: TemporalPlanIntent | None, mode: str) -> bool:
    if mode in RECENCY_POLICY_MODES:
        return True
    if mode != "mixed" or temporal_plan is None:
        return False
    return any(
        intent.mode in RECENCY_POLICY_MODES
        for intent in temporal_plan.subquery_intents.values()
    )


def _date(value: str | None) -> date | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class RecencyOutcome:
    """Immutable, JSON-safe recency classification for one retrieval result."""

    code: str = "feature_disabled"
    provenance: str = RECENCY_PROVENANCE
    temporal_mode: str = ""
    window_start: str | None = None
    window_end: str | None = None
    as_of: str | None = None
    recent_candidate_count: int = 0
    older_candidate_count: int = 0
    recent_selected_count: int = 0
    older_selected_count: int = 0
    unknown_publication_date_count: int = 0
    fallback_reason: str = ""
    latest_verified_publication: str | None = None
    anomaly_count: int = 0
    # T73: enough precision to tell a calendar-day scope from an exact
    # timestamp scope, the scope kind retrieval enforced, and how many
    # candidate documents that enforcement dropped (missing/unverified or
    # out-of-scope publication instant).
    window_precision: str = "date"
    window_start_at: str | None = None
    window_end_at: str | None = None
    temporal_scope: str = ""
    scope_excluded_count: int = 0
    # Bounded application-owned identity sets used only to merge cached and
    # delta accounting. They are intentionally omitted from the LLM payload.
    candidate_ids: tuple[str, ...] = ()
    recent_candidate_ids: tuple[str, ...] = ()
    selected_ids: tuple[str, ...] = ()
    unknown_ids: tuple[str, ...] = ()
    anomaly_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.code not in RECENCY_CODES:
            raise ValueError(f"unknown recency code: {self.code!r}")
        if self.provenance != RECENCY_PROVENANCE:
            raise ValueError("recency provenance must be application-owned")
        if not isinstance(self.temporal_mode, str):
            raise ValueError("temporal_mode must be a string")
        for name in (
            "recent_candidate_count", "older_candidate_count",
            "recent_selected_count", "older_selected_count",
            "unknown_publication_date_count", "anomaly_count",
            "scope_excluded_count",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if not isinstance(self.fallback_reason, str):
            raise ValueError("fallback_reason must be a string")
        if self.window_precision not in {"date", "timestamp"}:
            raise ValueError("window_precision must be 'date' or 'timestamp'")
        if not isinstance(self.temporal_scope, str):
            raise ValueError("temporal_scope must be a string")

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "provenance": self.provenance,
            "temporal_mode": self.temporal_mode,
            "window_start": self.window_start,
            "window_end": self.window_end,
            "as_of": self.as_of,
            "recent_candidate_count": self.recent_candidate_count,
            "older_candidate_count": self.older_candidate_count,
            "recent_selected_count": self.recent_selected_count,
            "older_selected_count": self.older_selected_count,
            "unknown_publication_date_count": self.unknown_publication_date_count,
            "fallback_reason": self.fallback_reason,
            "latest_verified_publication": self.latest_verified_publication,
            "anomaly_count": self.anomaly_count,
            # T73
            "window_precision": self.window_precision,
            "window_start_at": self.window_start_at,
            "window_end_at": self.window_end_at,
            "temporal_scope": self.temporal_scope,
            "scope_excluded_count": self.scope_excluded_count,
        }


@dataclass(frozen=True)
class _IntentFields:
    mode: str = ""
    window_start: str | None = None
    window_end: str | None = None
    as_of: str | None = None
    precision: str = "date"
    start_at: str | None = None
    end_at: str | None = None
    scope: str = ""


def _intent_fields(temporal_plan: TemporalPlanIntent | None) -> _IntentFields:
    if temporal_plan is None:
        return _IntentFields()
    intent = temporal_plan.query_intent
    return _IntentFields(
        mode=intent.mode,
        window_start=intent.start_date.isoformat() if intent.start_date else None,
        window_end=intent.end_date.isoformat() if intent.end_date else None,
        as_of=intent.as_of,
        precision=getattr(intent, "precision", "date"),
        start_at=intent.start_at.isoformat() if getattr(intent, "start_at", None) else None,
        end_at=intent.end_at.isoformat() if getattr(intent, "end_at", None) else None,
        scope=getattr(intent, "scope", ""),
    )


def compute_recency_outcome(
    *,
    temporal_plan: TemporalPlanIntent | None,
    candidate_hits: Iterable[SearchHit],
    selected_hits: Iterable[SearchHit],
    recent_candidate_ids: set[str] | frozenset[str] = frozenset(),
    enabled: bool = True,
    scope_excluded_count: int = 0,
) -> RecencyOutcome | None:
    """Classify retrieval using verified ``published_at`` metadata only.

    ``scope_excluded_count`` (T73) is how many candidate documents retrieval
    already dropped for falling outside a strict scope; they are not in
    ``candidate_hits`` any more, so they are reported rather than re-derived.
    """
    if not enabled:
        return None
    fields = _intent_fields(temporal_plan)
    mode, window_start, window_end, as_of = fields.mode, fields.window_start, fields.window_end, fields.as_of
    candidates = {hit.doc_id: hit for hit in candidate_hits}
    selected = {hit.doc_id: hit for hit in selected_hits}
    verified_candidates = {
        doc_id: hit for doc_id, hit in candidates.items()
        if hit.verified_published_at is not None
    }
    verified_selected = {
        doc_id: hit for doc_id, hit in selected.items()
        if hit.verified_published_at is not None
    }
    recent_ids = set(recent_candidate_ids) & set(verified_candidates)
    recent_selected = set(selected) & recent_ids
    older_ids = set(verified_candidates) - recent_ids
    older_selected = set(verified_selected) - recent_selected
    unknown = len(set(candidates) - set(verified_candidates))
    as_of_date = _date(as_of)
    anomalies = sum(
        1 for hit in verified_candidates.values()
        if as_of_date is not None and hit.verified_published_at.date() > as_of_date
    )
    latest = max(
        (hit.verified_published_at for hit in verified_candidates.values()),
        default=None,
    )
    latest_iso = latest.astimezone(timezone.utc).isoformat() if latest else None
    policy_active = _policy_active(temporal_plan, mode)
    explicit_scope = not policy_active and mode not in {"", "ambiguous"}
    strict_scope = fields.scope == "strict"
    if anomalies:
        code, reason = "date_anomaly", "future_publication_date"
    elif explicit_scope and verified_selected:
        code, reason = "explicit_scope_evidence", ""
    elif recent_selected:
        code, reason = "recent_evidence", ""
    elif older_selected:
        code, reason = "older_evidence_fallback", "no_recent_selected_evidence"
    elif unknown:
        code, reason = "unknown_publication_dates", "publication_date_unverified"
    elif strict_scope and scope_excluded_count:
        # T73: every candidate was thrown out by the analyst's own bound. Say
        # so rather than reporting a generic "nothing found".
        code, reason = "no_evidence", "no_verified_evidence_in_scope"
    else:
        code, reason = "no_evidence", "no_verified_evidence"
    return RecencyOutcome(
        code=code, temporal_mode=mode, window_start=window_start,
        window_end=window_end, as_of=as_of,
        recent_candidate_count=len(recent_ids),
        older_candidate_count=len(older_ids),
        recent_selected_count=len(recent_selected),
        older_selected_count=len(older_selected),
        unknown_publication_date_count=unknown, fallback_reason=reason,
        latest_verified_publication=latest_iso, anomaly_count=anomalies,
        window_precision=fields.precision, window_start_at=fields.start_at,
        window_end_at=fields.end_at, temporal_scope=fields.scope,
        scope_excluded_count=scope_excluded_count,
        candidate_ids=tuple(sorted(candidates)),
        recent_candidate_ids=tuple(sorted(recent_ids)),
        selected_ids=tuple(sorted(selected)),
        unknown_ids=tuple(sorted(set(candidates) - set(verified_candidates))),
        anomaly_ids=tuple(sorted(
            doc_id for doc_id, hit in verified_candidates.items()
            if as_of_date is not None and hit.verified_published_at.date() > as_of_date
        )),
    )


def merge_recency_outcomes(*outcomes: RecencyOutcome | None) -> RecencyOutcome | None:
    """Merge cached and newly retrieved accounting without inventing evidence."""
    usable = [item for item in outcomes if item is not None]
    if not usable:
        return None
    first = usable[0]
    latest = max((item.latest_verified_publication for item in usable if item.latest_verified_publication), default=None)
    candidate_ids = set().union(*(item.candidate_ids for item in usable))
    recent_ids = set().union(*(item.recent_candidate_ids for item in usable))
    selected_ids = set().union(*(item.selected_ids for item in usable))
    unknown_ids = set().union(*(item.unknown_ids for item in usable))
    anomaly_ids = set().union(*(item.anomaly_ids for item in usable))
    code = first.code
    if any(item.code == "date_anomaly" for item in usable):
        code = "date_anomaly"
    elif any(item.code == "explicit_scope_evidence" for item in usable):
        code = "explicit_scope_evidence"
    elif any(item.code == "recent_evidence" for item in usable):
        code = "recent_evidence"
    elif any(item.code == "older_evidence_fallback" for item in usable):
        code = "older_evidence_fallback"
    elif any(item.code == "unknown_publication_dates" for item in usable):
        code = "unknown_publication_dates"
    return RecencyOutcome(
        code=code, temporal_mode=first.temporal_mode, window_start=first.window_start,
        window_end=first.window_end, as_of=first.as_of,
        recent_candidate_count=len(recent_ids),
        older_candidate_count=len((candidate_ids - recent_ids) - unknown_ids),
        recent_selected_count=len(selected_ids & recent_ids),
        older_selected_count=len((selected_ids - recent_ids) - unknown_ids),
        unknown_publication_date_count=len(unknown_ids),
        fallback_reason=next((item.fallback_reason for item in usable if item.fallback_reason), ""),
        latest_verified_publication=latest,
        anomaly_count=len(anomaly_ids),
        window_precision=first.window_precision, window_start_at=first.window_start_at,
        window_end_at=first.window_end_at, temporal_scope=first.temporal_scope,
        scope_excluded_count=sum(item.scope_excluded_count for item in usable),
        candidate_ids=tuple(sorted(candidate_ids)),
        recent_candidate_ids=tuple(sorted(recent_ids)),
        selected_ids=tuple(sorted(selected_ids)),
        unknown_ids=tuple(sorted(unknown_ids)),
        anomaly_ids=tuple(sorted(anomaly_ids)),
    )


def required_recency_limitations(outcome: RecencyOutcome | None) -> tuple[str, ...]:
    """Return canonical disclosure lines; never uses evidence/article text."""
    if outcome is None:
        return ()
    required: list[str] = []
    if outcome.code == "older_evidence_fallback":
        required.append("Application recency state: only older verified publication evidence was selected; no recent evidence was selected.")
    if outcome.code == "unknown_publication_dates" or outcome.unknown_publication_date_count:
        required.append(f"Application recency state: {outcome.unknown_publication_date_count} candidate document(s) had no verified publication date.")
    if outcome.code == "no_evidence":
        required.append("Application recency state: no verified evidence was available for this request.")
    if outcome.scope_excluded_count:
        # T73: the analyst's own bound removed candidates. Disclose the count
        # so "nothing in the past 24 hours" is never mistaken for "nothing
        # exists" -- and never answered with older evidence labelled current.
        required.append(
            f"Application recency state: {outcome.scope_excluded_count} candidate document(s) were excluded "
            "from the requested time scope because their publication timestamp was unverified or outside it."
        )
    if outcome.code == "date_anomaly" or outcome.anomaly_count:
        required.append(f"Application recency state: {outcome.anomaly_count} candidate document(s) had a publication date after the request as-of date and require caution.")
    return tuple(required)
