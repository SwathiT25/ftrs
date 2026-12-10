"""Bounded, deterministic per-session research state for unified chat follow-ups.

The state records *what was retrieved and how to resume it*, never what it said:
ledger items hold ids and metadata only (no title/text/url/snippet field exists),
branches hold server-side retrieval parameters and opaque cursors, goals hold the
user's intent. Updates are pure functions (no LLM). ``model_summary`` is the only
view meant for a model and omits cursors, parameters and native ids.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from pydantic import Field, field_validator

from .contracts import ContractModel
from .pagination import MAX_CURSOR_CHARS

STATE_KEY = "_conversation_state"
STATE_VERSION = 1

MAX_FULL_GOALS = 8
MAX_COMPACT_GOALS = 24
KEEP_RECENT_COMPLETE = 2  # complete goals touched most recently stay in full
MAX_LEDGER_ITEMS = 200
MAX_BRANCHES = 24
MAX_STATE_BYTES = 96 * 1024   # a few exclude cursors (each up to ~4 KB) must fit without trimming goals
MAX_PLAN_BYTES = 6000
MAX_PARAMETERS_BYTES = 4000
COMPACT_QUERY_CHARS = 120

GoalStatus = Literal["complete", "partial", "pending", "blocked"]
IncompleteReason = Literal["cap", "timeout", "budget", "error"]
Source = Literal["news", "social"]
# Actions that act on an existing goal (the resolver's `new` creates one).
_GOAL_ACTIONS = {"refine", "continue", "expand", "answer_from_ledger"}


def _json_size(value: Any) -> int:
    return len(json.dumps(value, default=str, separators=(",", ":")).encode("utf-8"))


def _short_strings(values: Iterable[Any], limit: int, chars: int) -> tuple[str, ...]:
    out: list[str] = []
    for value in values or ():
        if isinstance(value, str):
            text = " ".join(value.split())[:chars]
            if text and text not in out:
                out.append(text)
        if len(out) >= limit:
            break
    return tuple(out)


class LedgerItem(ContractModel):
    ref: str = Field(min_length=2, max_length=16)
    source: Source
    platform: str | None = Field(default=None, max_length=40)
    item_id: str = Field(min_length=1, max_length=300)
    author: str | None = Field(default=None, max_length=200)
    published_at: datetime | None = None
    rank: int = Field(ge=0)
    branch_ref: str = Field(min_length=2, max_length=16)


class BranchContinuation(ContractModel):
    branch_ref: str = Field(min_length=2, max_length=16)
    source: Source
    platform: str | None = Field(default=None, max_length=40)
    parameters: dict[str, Any] = Field(default_factory=dict)
    matched: int = Field(default=0, ge=0)
    returned: int = Field(default=0, ge=0)
    has_more: bool = False
    estimated_total: int | None = Field(default=None, ge=0)
    cursor: str | None = Field(default=None, max_length=MAX_CURSOR_CHARS)
    incomplete_reason: IncompleteReason | None = None

    @field_validator("parameters")
    @classmethod
    def parameters_are_bounded(cls, value: dict[str, Any]) -> dict[str, Any]:
        if _json_size(value) > MAX_PARAMETERS_BYTES:
            raise ValueError("branch parameters too large")
        return value

    @property
    def resumable(self) -> bool:
        return bool(self.cursor and (self.has_more or self.incomplete_reason))


class TimeWindow(ContractModel):
    start: datetime | None = None
    end: datetime | None = None
    strict: bool = False
    allow_day_precision: bool = False
    mode: str = Field(default="", max_length=64)


class Goal(ContractModel):
    goal_id: str = Field(min_length=2, max_length=16)
    turn_index: int = Field(ge=0)
    updated_turn: int = Field(ge=0)
    standalone_query: str = Field(max_length=2000)
    status: GoalStatus
    compact: bool = False
    mode: str = Field(default="", max_length=16)
    sources: tuple[Source, ...] = ()
    platforms: tuple[str, ...] = Field(default=(), max_length=12)
    entities: tuple[str, ...] = Field(default=(), max_length=8)
    time_window: TimeWindow | None = None
    ledger_refs: tuple[str, ...] = ()
    branch_refs: tuple[str, ...] = ()
    # Server-side replay parameters (per-source subqueries/filters); never model-facing.
    plan: dict[str, Any] = Field(default_factory=dict)

    @field_validator("plan")
    @classmethod
    def plan_is_bounded(cls, value: dict[str, Any]) -> dict[str, Any]:
        if _json_size(value) > MAX_PLAN_BYTES:
            raise ValueError("plan snapshot too large")
        return value


class ConversationState(ContractModel):
    version: int = STATE_VERSION
    goals: tuple[Goal, ...] = ()
    ledger: tuple[LedgerItem, ...] = ()
    branches: tuple[BranchContinuation, ...] = ()
    goal_seq: int = 0
    ledger_seq: int = 0
    branch_seq: int = 0


class ItemRef(ContractModel):
    """What an adapter hands over per returned item: ids and metadata only."""

    item_id: str = Field(min_length=1, max_length=300)
    platform: str | None = Field(default=None, max_length=40)
    author: str | None = Field(default=None, max_length=200)
    published_at: datetime | None = None


class BranchUpdate(ContractModel):
    """One branch's result for this turn. ``branch_ref`` set -> continue that branch."""

    source: Source
    platform: str | None = Field(default=None, max_length=40)
    branch_ref: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    matched: int = Field(default=0, ge=0)
    items: tuple[ItemRef, ...] = ()
    has_more: bool = False
    estimated_total: int | None = Field(default=None, ge=0)
    cursor: str | None = Field(default=None, max_length=MAX_CURSOR_CHARS)
    incomplete_reason: IncompleteReason | None = None


_INCOMPLETE_BY_STATUS = {"partial": "cap", "budget_exhausted": "budget", "dependency_error": "error"}


def branch_update_from_result(
    source: str, branch: Any, *, parameters: Mapping[str, Any] | None = None,
    branch_ref: str | None = None, cursor: str | None = None,
) -> BranchUpdate:
    """Build a BranchUpdate from a BranchResult, reading pagination fields defensively."""
    items = []
    for item in getattr(branch, "evidence", ()) or ():
        meta = getattr(item, "metadata", None) or {}
        author = meta.get("author")
        platform = meta.get("platform")
        items.append(ItemRef(
            item_id=str(item.native_id)[:300],
            platform=str(platform)[:40] if platform else None,
            author=str(author)[:200] if author else None,
            published_at=getattr(item, "published_at", None),
        ))
    status = getattr(getattr(branch, "status", None), "value", getattr(branch, "status", None))
    params = dict(parameters or {})
    if _json_size(params) > MAX_PARAMETERS_BYTES:
        params = {}
    estimated = getattr(branch, "estimated_total", None)
    return BranchUpdate(
        source=source,  # type: ignore[arg-type]
        branch_ref=branch_ref,
        parameters=params,
        matched=len(items),
        items=tuple(items),
        has_more=bool(getattr(branch, "has_more", False)),
        estimated_total=estimated if isinstance(estimated, int) and estimated >= 0 else None,
        cursor=cursor if cursor is not None else (
            getattr(branch, "continuation", None) or getattr(branch, "cursor", None)),
        incomplete_reason=getattr(branch, "incomplete_reason", None) or _INCOMPLETE_BY_STATUS.get(str(status)),  # type: ignore[arg-type]
    )


def _next_ref(prefix: str, seq: int) -> str:
    return f"{prefix}{seq}"


def _goal_status(branches: Sequence[BranchContinuation], returned_any: bool) -> GoalStatus:
    if not branches:
        return "complete"
    if all(b.incomplete_reason == "error" and b.returned == 0 for b in branches) and not returned_any:
        return "blocked"
    if any(b.incomplete_reason or b.resumable for b in branches):
        return "partial"
    return "complete"


def _time_window(value: Any) -> TimeWindow | None:
    if value is None:
        return None
    if isinstance(value, TimeWindow):
        return value
    return TimeWindow.model_validate(value)


def update_state(
    previous: ConversationState | None,
    *,
    turn_index: int,
    standalone_query: str,
    mode: str,
    sources: Sequence[str] = (),
    platforms: Sequence[str] = (),
    entities: Sequence[str] = (),
    time_window: Any = None,
    plan: Mapping[str, Any] | None = None,
    branches: Sequence[BranchUpdate] = (),
    outcome: Literal["clarify", "blocked"] | None = None,
    action: str = "new",
    goal_id: str | None = None,
) -> ConversationState:
    """Return the state after one turn. Pure; no I/O, no model.

    ``new`` (or an unknown ``goal_id``) opens a goal. ``continue``/``refine``/
    ``expand``/``answer_from_ledger`` on an existing ``goal_id`` update THAT goal:
    items are appended to the ledger, continued branches advance their cursor,
    and a refine replaces the goal's branches for the sources it re-ran.
    ``outcome="clarify"`` leaves the goal ``pending``; ``"blocked"`` marks failure
    or lack of authorization.
    """
    state = previous or ConversationState()
    goals = list(state.goals)
    ledger = list(state.ledger)
    branch_list = list(state.branches)
    goal_seq, ledger_seq, branch_seq = state.goal_seq, state.ledger_seq, state.branch_seq

    existing = next((g for g in goals if g.goal_id == goal_id and not g.compact), None) if goal_id else None
    if action not in _GOAL_ACTIONS:
        existing = None
    if existing is None:
        goal_seq += 1
        goal = Goal(
            goal_id=_next_ref("g", goal_seq), turn_index=turn_index, updated_turn=turn_index,
            standalone_query=standalone_query[:2000] or "-", status="complete",
        )
        goals.append(goal)
    else:
        goal = existing

    goal_branch_refs = list(goal.branch_refs)
    goal_ledger_refs = list(goal.ledger_refs)
    by_ref = {b.branch_ref: b for b in branch_list}
    if existing is not None and action == "refine":
        # Re-run sources replace their old branches; the ledger keeps ids for dedupe.
        rerun = {b.source for b in branches}
        gone = {r for r in goal_branch_refs if r in by_ref and by_ref[r].source in rerun}
        goal_branch_refs = [r for r in goal_branch_refs if r not in gone]
        branch_list = [b for b in branch_list if b.branch_ref not in gone]
        by_ref = {b.branch_ref: b for b in branch_list}

    seen = {(i.source, i.platform, i.item_id): i for i in ledger}
    returned_any = False
    for update in branches:
        prior = by_ref.get(update.branch_ref) if update.branch_ref else None
        if prior is not None and prior.branch_ref in goal_branch_refs:
            ref = prior.branch_ref
            base_rank = prior.returned
        else:
            prior = None
            branch_seq += 1
            ref = _next_ref("b", branch_seq)
            base_rank = 0
        added = 0
        for item in update.items:
            key = (update.source, item.platform or update.platform, item.item_id)
            entry = seen.get(key)
            if entry is None:
                ledger_seq += 1
                entry = LedgerItem(
                    ref=_next_ref("l", ledger_seq), source=update.source,
                    platform=item.platform or update.platform, item_id=item.item_id,
                    author=item.author, published_at=item.published_at,
                    rank=base_rank + added, branch_ref=ref,
                )
                ledger.append(entry)
                seen[key] = entry
            if entry.ref not in goal_ledger_refs:
                goal_ledger_refs.append(entry.ref)
            added += 1
        returned_any = returned_any or added > 0
        new_branch = BranchContinuation(
            branch_ref=ref, source=update.source, platform=update.platform,
            parameters=update.parameters if prior is None or update.parameters else prior.parameters,
            matched=update.matched if prior is None else max(prior.matched, update.matched),
            returned=base_rank + added,
            has_more=update.has_more, estimated_total=update.estimated_total,
            cursor=update.cursor if (update.has_more or update.incomplete_reason) else None,
            incomplete_reason=update.incomplete_reason,
        )
        if prior is None:
            branch_list.append(new_branch)
            goal_branch_refs.append(ref)
        else:
            branch_list = [new_branch if b.branch_ref == ref else b for b in branch_list]
        by_ref[ref] = new_branch

    goal_branches = [by_ref[r] for r in goal_branch_refs if r in by_ref]
    if outcome == "clarify":
        status: GoalStatus = "pending"
    elif outcome == "blocked":
        status = "blocked"
    elif goal_branches:
        status = _goal_status(goal_branches, returned_any or bool(goal_ledger_refs))
    else:
        status = goal.status if existing is not None else "complete"

    merged_sources = tuple(dict.fromkeys((*(goal.sources if existing else ()), *sources))) if action == "expand" \
        else (tuple(sources) or (goal.sources if existing else ()))
    updated = goal.model_copy(update={
        "updated_turn": turn_index,
        "standalone_query": (standalone_query[:2000] or goal.standalone_query) if (action != "continue" or existing is None) else goal.standalone_query,
        "status": status,
        "mode": mode or goal.mode,
        "sources": merged_sources,
        "platforms": _short_strings(platforms, 12, 40) or (goal.platforms if existing else ()),
        "entities": _short_strings(entities, 8, 80) or (goal.entities if existing else ()),
        "time_window": _time_window(time_window) if time_window is not None else (goal.time_window if existing else None),
        "ledger_refs": tuple(goal_ledger_refs),
        "branch_refs": tuple(goal_branch_refs),
        # expand adds a source: keep the earlier sources' stored plans next to the new one.
        "plan": _bounded_plan({**goal.plan, **plan} if (existing is not None and action == "expand") else plan)
        if plan is not None else (goal.plan if existing else {}),
    })
    goals = [updated if g.goal_id == goal.goal_id else g for g in goals]
    return _enforce_bounds(ConversationState(
        goals=tuple(goals), ledger=tuple(ledger), branches=tuple(branch_list),
        goal_seq=goal_seq, ledger_seq=ledger_seq, branch_seq=branch_seq,
    ))


def _bounded_plan(plan: Mapping[str, Any]) -> dict[str, Any]:
    data = json.loads(json.dumps(plan, default=str))
    return data if _json_size(data) <= MAX_PLAN_BYTES else {}


def _compact_goal(goal: Goal) -> Goal:
    return goal.model_copy(update={
        "compact": True, "standalone_query": goal.standalone_query[:COMPACT_QUERY_CHARS],
        "platforms": (), "entities": (), "time_window": None,
        "ledger_refs": (), "branch_refs": (), "plan": {},
    })


def _prune(state: ConversationState) -> ConversationState:
    """Drop orphans and dangling refs so every reference resolves."""
    branch_refs = {r for g in state.goals for r in g.branch_refs}
    branches = tuple(b for b in state.branches if b.branch_ref in branch_refs)
    live_branches = {b.branch_ref for b in branches}
    ledger_refs = {r for g in state.goals for r in g.ledger_refs}
    ledger = tuple(i for i in state.ledger if i.ref in ledger_refs and i.branch_ref in live_branches)
    live_ledger = {i.ref for i in ledger}
    goals = tuple(
        g.model_copy(update={
            "branch_refs": tuple(r for r in g.branch_refs if r in live_branches),
            "ledger_refs": tuple(r for r in g.ledger_refs if r in live_ledger),
        })
        for g in state.goals
    )
    return state.model_copy(update={"goals": goals, "branches": branches, "ledger": ledger})


def _enforce_bounds(state: ConversationState) -> ConversationState:
    goals = list(state.goals)
    # Complete goals other than the most recently touched ones shrink to one line.
    recent_complete = sorted(
        (g for g in goals if g.status == "complete" and not g.compact),
        key=lambda g: g.updated_turn, reverse=True,
    )[:KEEP_RECENT_COMPLETE]
    keep = {g.goal_id for g in recent_complete}
    goals = [_compact_goal(g) if g.status == "complete" and not g.compact and g.goal_id not in keep else g for g in goals]

    def compact_oldest(prefer_complete: bool) -> bool:
        full = [g for g in goals if not g.compact]
        pool = [g for g in full if g.status == "complete"] if prefer_complete else full
        if not pool:
            return False
        oldest = min(pool, key=lambda g: g.updated_turn)
        goals[goals.index(oldest)] = _compact_goal(oldest)
        return True

    while sum(1 for g in goals if not g.compact) > MAX_FULL_GOALS:
        compact_oldest(True) or compact_oldest(False)
    compact = [g for g in goals if g.compact]
    for g in sorted(compact, key=lambda g: g.updated_turn)[: max(0, len(compact) - MAX_COMPACT_GOALS)]:
        goals.remove(g)

    out = _prune(state.model_copy(update={"goals": tuple(goals)}))
    if len(out.ledger) > MAX_LEDGER_ITEMS:
        drop = {i.ref for i in sorted(out.ledger, key=lambda i: int(i.ref[1:]))[: len(out.ledger) - MAX_LEDGER_ITEMS]}
        out = _drop_ledger(out, drop)
    if len(out.branches) > MAX_BRANCHES:
        owner = {r: g.updated_turn for g in out.goals for r in g.branch_refs}
        victims = sorted(out.branches, key=lambda b: (owner.get(b.branch_ref, 0), int(b.branch_ref[1:])))
        drop_b = {b.branch_ref for b in victims[: len(out.branches) - MAX_BRANCHES]}
        out = _prune(out.model_copy(update={"goals": tuple(
            g.model_copy(update={"branch_refs": tuple(r for r in g.branch_refs if r not in drop_b)}) for g in out.goals
        )}))
    # Size cap: oldest compact line, then oldest full goal shrinks, then oldest ledger items.
    while _json_size(dump_state(out)) > MAX_STATE_BYTES:
        compact = [g for g in out.goals if g.compact]
        full = [g for g in out.goals if not g.compact]
        if compact:
            oldest = min(compact, key=lambda g: g.updated_turn)
            out = out.model_copy(update={"goals": tuple(g for g in out.goals if g is not oldest)})
        elif len(out.ledger) > 10:
            drop = {i.ref for i in sorted(out.ledger, key=lambda i: int(i.ref[1:]))[: max(1, len(out.ledger) // 4)]}
            out = _drop_ledger(out, drop)
        elif full:
            oldest = min(full, key=lambda g: g.updated_turn)
            out = out.model_copy(update={"goals": tuple(_compact_goal(g) if g is oldest else g for g in out.goals)})
        else:
            break
        out = _prune(out)
    return out


def _drop_ledger(state: ConversationState, drop: set[str]) -> ConversationState:
    return state.model_copy(update={
        "ledger": tuple(i for i in state.ledger if i.ref not in drop),
        "goals": tuple(
            g.model_copy(update={"ledger_refs": tuple(r for r in g.ledger_refs if r not in drop)}) for g in state.goals
        ),
    })


def check_integrity(state: ConversationState) -> list[str]:
    """Return a list of dangling-reference problems (empty when consistent)."""
    problems: list[str] = []
    branches = {b.branch_ref for b in state.branches}
    ledger = {i.ref for i in state.ledger}
    for goal in state.goals:
        problems += [f"{goal.goal_id}->{r}" for r in goal.branch_refs if r not in branches]
        problems += [f"{goal.goal_id}->{r}" for r in goal.ledger_refs if r not in ledger]
    problems += [f"{i.ref}->{i.branch_ref}" for i in state.ledger if i.branch_ref not in branches]
    return problems


def model_summary(state: ConversationState | None) -> dict[str, Any]:
    """Small LLM-safe view: goal intent, status and counts. No cursors, parameters, ids or content."""
    if state is None:
        return {"goals": []}
    by_ref = {b.branch_ref: b for b in state.branches}
    goals: list[dict[str, Any]] = []
    for goal in state.goals:
        entry: dict[str, Any] = {
            "id": goal.goal_id, "query": goal.standalone_query, "status": goal.status, "mode": goal.mode,
            "sources": list(goal.sources),
        }
        if not goal.compact:
            branches = [by_ref[r] for r in goal.branch_refs if r in by_ref]
            totals = [b.estimated_total for b in branches]
            entry.update({
                "platforms": list(goal.platforms),
                "entities": list(goal.entities),
                "time_window": (
                    {"start": goal.time_window.start.isoformat() if goal.time_window.start else None,
                     "end": goal.time_window.end.isoformat() if goal.time_window.end else None,
                     "strict": goal.time_window.strict}
                    if goal.time_window else None
                ),
                "returned": sum(b.returned for b in branches),
                "estimated_total": sum(t for t in totals if t is not None) if totals and all(t is not None for t in totals) else None,
                "has_more": any(b.resumable for b in branches),
            })
        goals.append(entry)
    return {"goals": goals}


@dataclass
class TurnStateHints:
    """Hook for later stages to steer ``next_state`` without touching service plumbing.

    ``action``/``goal_id``: the follow-up resolver's decision (default: a new goal).
    ``branch_info``: per source ``{"branch_ref", "parameters", "cursor", "platform"}`` supplied by the
    adapters' pagination; server-side only, never model-facing.
    """

    action: str = "new"
    goal_id: str | None = None
    branch_info: dict[str, dict[str, Any]] = field(default_factory=dict)


def next_state(
    previous: ConversationState | None, *, context: Any, plan: Any, branches: Mapping[str, Any],
    outcome: Literal["clarify", "blocked"] | None = None, hints: TurnStateHints | None = None,
    standalone_query: str | None = None,
) -> ConversationState:
    """Compute the post-turn state from a finished turn (duck-typed on RequestContext/UnifiedPlan/BranchResult)."""
    hints = hints or TurnStateHints()
    turn_index = max((g.updated_turn for g in previous.goals), default=0) + 1 if previous else 1
    scope = getattr(context, "scope", None)
    window = None
    if scope is not None and (scope.start_utc or scope.end_utc):
        window = TimeWindow(start=scope.start_utc, end=scope.end_utc, strict=bool(scope.strict),
                            allow_day_precision=bool(scope.allow_day_precision), mode=str(scope.mode or "")[:64])
    entities: list[str] = []
    platforms: list[str] = []
    snapshot: dict[str, Any] = {}
    if plan is not None:
        snapshot.update(route=getattr(plan, "route", "analysis"), india_relevance=str(getattr(plan, "india_relevance", "") or "indirect")[:200])
    sources: list[str] = []
    updates: list[BranchUpdate] = []
    for source in ("news", "social"):
        source_plan = getattr(plan, source, None) if plan is not None else None
        if source_plan is None:
            continue
        sources.append(source)
        for query in source_plan.subqueries:
            entities += list(query.entities) + ([query.author] if query.author else [])
            platforms += list(query.platforms)
        snapshot[source] = {
            "subqueries": [q.model_dump(mode="json") for q in source_plan.subqueries],
            "coverage_goals": list(source_plan.coverage_goals),
        }
        if source in branches:
            info = hints.branch_info.get(source) or {}
            params = info.get("parameters") or {"subquery_ids": [q.id for q in source_plan.subqueries]}
            update = branch_update_from_result(
                source, branches[source], parameters=params,
                branch_ref=info.get("branch_ref"), cursor=info.get("cursor"),
            )
            if info.get("platform"):
                update = update.model_copy(update={"platform": str(info["platform"])[:40]})
            updates.append(update)
    return update_state(
        previous, turn_index=turn_index,
        standalone_query=standalone_query or getattr(plan, "standalone_query", None) or getattr(context, "submitted_query", ""),
        mode=getattr(getattr(context, "mode", ""), "value", str(getattr(context, "mode", ""))),
        sources=sources, platforms=platforms, entities=entities, time_window=window,
        plan=snapshot if plan is not None else None, branches=updates, outcome=outcome,
        action=hints.action, goal_id=hints.goal_id,
    )


def dump_state(state: ConversationState) -> dict[str, Any]:
    return state.model_dump(mode="json")


def load_state(raw: Any) -> ConversationState | None:
    """Tolerant loader: anything malformed or from another version is no state."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, Mapping) or raw.get("version") != STATE_VERSION:
        return None
    try:
        return ConversationState.model_validate(raw)
    except ValueError:
        return None


def strip_internal_state(value: Any) -> Any:
    """Remove the internal state key from a response-like mapping (shallow copy)."""
    if isinstance(value, Mapping) and STATE_KEY in value:
        return {k: v for k, v in value.items() if k != STATE_KEY}
    return value


__all__ = [
    "STATE_KEY", "TurnStateHints", "next_state", "BranchContinuation", "BranchUpdate", "ConversationState", "Goal", "ItemRef", "LedgerItem",
    "TimeWindow", "branch_update_from_result", "check_integrity", "dump_state", "load_state", "model_summary",
    "strip_internal_state", "update_state",
]
