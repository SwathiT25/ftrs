"""Server-side execution of a validated follow-up: which goal, which sources, which stored plan and cursors.

``intake.validate_followup`` has already checked the model's goal id / source against the summary it was shown;
``resolve_followup`` re-checks against the real state (compacted goals, resumable branches, ledger contents,
authorized sources) and gathers everything the service needs. Cursors live only in ``FollowupPlan.cursors``
(``repr=False``) and go straight to the adapter; nothing here is ever serialized into a prompt, trace or response.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .contracts import ChatMode, RequestContext, SourcePlan, TimeScope, UnifiedPlan
from .conversation_state import ConversationState, Goal

UNRESOLVED_REFERENCE = ("I couldn't tell which earlier request you mean. Could you restate what you'd like me to "
                        "continue, refine or expand on?")
SOURCE_NOT_AVAILABLE = ("That source isn't available in the current chat mode. Switch the mode to include it, "
                        "then ask again.")
NO_MORE_RESULTS = "There are no further results to continue for that request. Ask it again, or refine it, and I will search again."
NO_LEDGER = "I no longer have the earlier results for that request to answer from. Ask it again and I will search."
GOAL_FORGOTTEN = "The details of that earlier request are no longer kept. Please restate it."
_PLAN_QUERY_KEYS = ("semantic_query", "keyword_query", "entities", "platforms", "author")


@dataclass(frozen=True)
class Direct:
    """A fixed reply that needs no search and no model: ``status`` is the public turn status."""

    text: str
    status: str = "clarification_required"
    keep_state: bool = False


@dataclass(frozen=True)
class FollowupPlan:
    action: str
    goal: Goal
    diff: dict[str, Any]
    sources: tuple[str, ...]
    cursors: dict[str, str] = field(default_factory=dict, repr=False)
    branch_refs: dict[str, str] = field(default_factory=dict)
    prior_returned: dict[str, int] = field(default_factory=dict)
    ledger_ids: dict[str, tuple[str, ...]] = field(default_factory=dict, repr=False)

    @property
    def runs_planner(self) -> bool:
        return self.action in ("refine", "expand")

    @property
    def is_static(self) -> bool:
        """continue / answer_from_ledger: replay the stored plan, no planner, no relevance repair."""
        return self.action in ("continue", "answer_from_ledger")

    def planner_hint(self) -> dict[str, Any]:
        """Model-facing view for refine/expand: the earlier request and the change; no ids, cursors or params."""
        previous: dict[str, list[dict[str, Any]]] = {}
        for source in ("news", "social"):
            snap = self.goal.plan.get(source)
            if isinstance(snap, dict):
                previous[source] = [{k: q[k] for k in _PLAN_QUERY_KEYS if q.get(k)} for q in snap.get("subqueries", ())
                                    if isinstance(q, dict)]
        hint: dict[str, Any] = {"action": self.action, "previous_request": self.goal.standalone_query,
                                "previous_subqueries": previous, "change": self.diff}
        if self.action == "expand":
            hint["add_source"] = self.sources[0]
        return hint


def effective_mode(sources: tuple[str, ...]) -> ChatMode:
    return ChatMode.HYBRID if len(sources) > 1 else ChatMode(sources[0])


def plan_from_goal(goal: Goal, sources: tuple[str, ...]) -> UnifiedPlan | None:
    """Rebuild the goal's stored plan for ``sources``; None when the snapshot cannot supply it."""
    snap = goal.plan
    try:
        parts = {s: SourcePlan.model_validate({"source": s, **snap[s]}) for s in sources}
        route = snap.get("route")
        return UnifiedPlan(
            standalone_query=goal.standalone_query, india_relevance=str(snap.get("india_relevance") or "indirect"),
            route=route if route in ("analysis", "listing", "chitchat") else "analysis", **parts)
    except (KeyError, TypeError, ValueError):
        return None


def resolve_followup(decision: Any, state: ConversationState, authorized: tuple[str, ...],
                     message: str) -> FollowupPlan | Direct | None:
    """None -> run the normal path (new, or a refine whose goal is gone); Direct -> fixed reply; else a FollowupPlan."""
    action = getattr(decision, "followup_action", None)
    if action in (None, "new", "clarify"):
        return None
    goal = next((g for g in state.goals if g.goal_id == decision.goal_id), None)
    if goal is None:
        return None if action == "refine" else Direct(UNRESOLVED_REFERENCE)
    if goal.compact:
        return None if action == "refine" else Direct(GOAL_FORGOTTEN)
    by_ref = {b.branch_ref: b for b in state.branches}
    branches = [by_ref[r] for r in goal.branch_refs if r in by_ref]
    diff = dict(decision.diff or {})
    if action == "refine":
        if goal.status == "pending":  # the message answers the clarifying question that left this goal pending
            diff["clarification_answer"] = message[:500]
        return FollowupPlan("refine", goal, diff, sources=())
    if action == "expand":
        source = decision.expand_source
        if source not in authorized:
            return Direct(SOURCE_NOT_AVAILABLE)
        return FollowupPlan("expand", goal, {}, sources=(source,))

    sources = tuple(s for s in goal.sources if s in authorized)
    if not sources:
        return Direct(SOURCE_NOT_AVAILABLE)
    latest = {b.source: b for b in branches}  # one branch per source per goal; the newest wins
    if action == "continue":
        cursors = {s: latest[s].cursor for s in sources if s in latest and latest[s].resumable and latest[s].cursor}
        sources = tuple(s for s in sources if s in cursors)
        if not sources:
            return Direct(NO_MORE_RESULTS, status="complete", keep_state=True)
        extra: dict[str, Any] = {
            "cursors": cursors, "branch_refs": {s: latest[s].branch_ref for s in sources},
            "prior_returned": {s: latest[s].returned for s in sources}}
    else:
        ledger = {i.ref: i for i in state.ledger}
        ids = {s: tuple(ledger[r].item_id for r in goal.ledger_refs if r in ledger and ledger[r].source == s)
               for s in sources}
        ids = {s: v for s, v in ids.items() if v}
        sources = tuple(s for s in sources if s in ids)
        if not sources:
            return Direct(NO_LEDGER, status="complete", keep_state=True)
        extra = {"ledger_ids": ids}
    if plan_from_goal(goal, sources) is None:
        return Direct(UNRESOLVED_REFERENCE)
    return FollowupPlan(action, goal, {}, sources=sources, **extra)


def followup_scope(context: RequestContext, fp: FollowupPlan, decision: Any) -> TimeScope:
    """Time scope for a follow-up: the goal's stored window, unless a refine states a new one."""
    stored = fp.goal.time_window
    states_window = fp.action == "refine" and (
        "time_window" in fp.diff or decision.start_utc or decision.end_utc
        or decision.time_mode not in ("open", "default_recent"))
    if states_window or (stored is None and fp.action == "refine"):
        return decision.scope(context.as_of)
    if stored is None or (stored.start is None and stored.end is None):
        return TimeScope(as_of=context.as_of, strict=False, mode="open")
    end = min(stored.end, context.as_of) if stored.end else None
    return TimeScope(as_of=context.as_of, start_utc=stored.start, end_utc=end, strict=stored.strict,
                     allow_day_precision=stored.allow_day_precision, mode=stored.mode or "followup")


def ledger_question(goal: Goal, message: str) -> str:
    """What a ledger answer reasons about: the user's own words, anchored to the goal they refer to."""
    return f"{message.strip()} (about: {goal.standalone_query})"[:2000]
