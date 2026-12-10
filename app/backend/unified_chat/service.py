"""Authenticated request lifecycle for unified News/Social chat.

Runtime stages are injected so this module imports no model, retrieval client,
or database connection at startup. The repository claim is committed before
memory/model work; all stage calls share one immutable request context/budget.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
import time
import weakref
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from fastapi import HTTPException

from .authorization import Entitlements, available_modes, select_mode
from .budgets import BudgetExceeded, RequestBudget
from .config import UnifiedConfig
from .contracts import (
    BranchResult,
    BranchStatus,
    ChatMode,
    RequestContext,
    TimeScope,
    TurnRequest,
)
from .conversation_state import (
    STATE_KEY, TurnStateHints, dump_state, load_state, model_summary, next_state, strip_internal_state,
)
from .coverage import evaluate_coverage, pagination_notes
from .followups import (
    SOURCE_NOT_AVAILABLE, UNRESOLVED_REFERENCE, Direct, FollowupPlan, effective_mode, followup_scope, ledger_question, plan_from_goal, resolve_followup,
)
from .pagination import merge_cursors, trim_cursor
from .source_score import with_display
from . import progress as _progress
from . import streaming as _streaming
from .memory import select_memory
from .persistence import (
    Claim,
    RepositoryConflict,
    RepositoryUnavailable,
    SessionNotFound,
    UnifiedChatRepository,
)
from .tracing import (
    bind_session, evidence_documents, set_current_span_attributes, set_documents,
    set_io, set_span_attributes, span,
)


def _trace_branch(target: Any, raw: Any) -> None:
    """Fill a RETRIEVER span from an adapter result (documents + status); never raises."""
    try:
        branch = raw if isinstance(raw, BranchResult) else BranchResult.model_validate(raw)
        set_documents(target, evidence_documents(branch.evidence))
        set_span_attributes(target, {
            "status": branch.status.value,
            "evidence_count": len(branch.evidence),
            "retrieval.limitations": list(branch.limitations),
            "retrieval.metrics": dict(branch.metrics),
        })
        set_io(target, output={
            "status": branch.status.value,
            "evidence_ids": [item.id for item in branch.evidence],
            "limitations": list(branch.limitations),
            "covered_subqueries": list(branch.covered_subqueries),
        })
    except Exception:
        pass


def _plan_queries(source_plan: Any) -> dict[str, Any]:
    try:
        return {
            "source": source_plan.source,
            "subqueries": [q.model_dump(mode="json") for q in source_plan.subqueries],
            "coverage_goals": list(source_plan.coverage_goals),
        }
    except Exception:
        return {}


logger = logging.getLogger(__name__)
_admission_lock = threading.Lock()
_admission_by_loop: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()


@dataclass(frozen=True)
class RuntimeStages:
    """Application-owned stage ports; no component may widen context scope.

    Planner: ``plan(context, memory, budget) -> UnifiedPlan``
    Adapter: ``retrieve(context, plan, budget) -> BranchResult``
    Reasoner: ``reason(context, plan, branch, budget) -> BranchMemo|answer``
    Synthesizer: ``synthesize(context, plan, branches, memos, budget) -> answer``
    Optional repairer: deterministic ``find_gaps`` and one ``repair`` call.
    """

    planner: Any
    adapters: dict[str, Any]
    reasoners: dict[str, Any]
    synthesizer: Any
    repairer: Any | None = None


def _as_dict(value: Any) -> dict[str, Any]:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return json.loads(json.dumps(value, default=str))
    raise TypeError("stage result must be a Pydantic model or dict")


def _callable(stage: Any, *names: str) -> Callable[..., Any]:
    for name in names:
        method = getattr(stage, name, None)
        if callable(method):
            return method
    if callable(stage):
        return stage
    raise RuntimeError("unified-chat stage is not configured")


async def _invoke(stage: Any, names: tuple[str, ...], **kwargs: Any) -> Any:
    result = _callable(stage, *names)(**kwargs)
    if asyncio.iscoroutine(result) or isinstance(result, asyncio.Future):
        return await result
    return result


class UnifiedChatService:
    def __init__(
        self,
        *,
        repository: UnifiedChatRepository,
        stages: RuntimeStages | None = None,
        config: UnifiedConfig | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        monotonic: Callable[[], float] = time.monotonic,
        intake: Any | None = None,
    ) -> None:
        self.repository = repository
        self.stages = stages
        self._injected_stages = stages is not None
        self.config = config
        self._now = now
        self._monotonic = monotonic
        self._intake = intake

    def _config(self) -> UnifiedConfig:
        try:
            return self.config or UnifiedConfig.from_env()
        except (TypeError, ValueError) as exc:
            logger.error("Unified chat configuration is invalid", exc_info=True)
            raise HTTPException(status_code=503, detail={"error": "unified_chat_unavailable"}) from exc

    def _production_stages(self, config: UnifiedConfig, mode: ChatMode) -> RuntimeStages:
        """Wire the agreed production components only when a turn is requested."""
        try:
            from .adapters import NewsAdapter
            from .llm import UnifiedYuktaLLM
            from .orchestrator import UnifiedOrchestrator
            from .reasoners import BranchReasoner
            from .synthesis import FinalSynthesizer

            llm = UnifiedYuktaLLM(config=config)
            planner = UnifiedOrchestrator(llm=llm)
            adapters = {"news": NewsAdapter()}
            reasoners = {"news": BranchReasoner(llm=llm)}
            if mode in (ChatMode.SOCIAL, ChatMode.HYBRID):
                from .adapters import SocialAdapter

                adapters["social"] = SocialAdapter()
                reasoners["social"] = BranchReasoner(llm=llm)
            return RuntimeStages(
                planner=planner,
                adapters=adapters,
                reasoners=reasoners,
                synthesizer=FinalSynthesizer(llm=llm, config=config),
                repairer=planner,
            )
        except Exception as exc:  # noqa: BLE001 - no runtime details escape the API
            logger.warning("Unified chat runtime is unavailable (%s)", type(exc).__name__)
            raise HTTPException(status_code=503, detail={"error": "unified_chat_runtime_unavailable"}) from exc

    def _ensure_production_stages(self, config: UnifiedConfig, mode: ChatMode) -> RuntimeStages | None:
        """Expand only production wiring when a later mode needs more ports."""
        if self._injected_stages:
            return self.stages
        required = {"news"} if mode == ChatMode.NEWS else {"social"} if mode == ChatMode.SOCIAL else {"news", "social"}
        if self.stages is None or not (
            required <= self.stages.adapters.keys()
            and required <= self.stages.reasoners.keys()
        ):
            self.stages = self._production_stages(config, mode)
        return self.stages

    async def capabilities(self, entitlements: Entitlements) -> dict[str, Any]:
        config = self._config()
        if not config.enabled:
            return {"enabled": False, "hybrid_enabled": False, "modes": []}
        try:
            available = await self.repository.is_available()
        except RepositoryUnavailable as exc:
            raise HTTPException(status_code=503, detail={"error": "unified_chat_persistence_unavailable"}) from exc
        enabled = bool(available)
        hybrid = enabled and config.hybrid_enabled
        return {
            "enabled": enabled,
            "hybrid_enabled": hybrid and entitlements.news and entitlements.social,
            "modes": available_modes(entitlements, hybrid_enabled=hybrid) if enabled else [],
        }

    async def ensure_ready(self) -> UnifiedConfig:
        config = self._config()
        if not config.enabled:
            raise HTTPException(status_code=404, detail={"error": "unified_chat_disabled"})
        try:
            ready = await asyncio.wait_for(self.repository.is_available(), timeout=3.5)
            if not ready:
                raise HTTPException(status_code=503, detail={"error": "unified_chat_persistence_unavailable"})
        except asyncio.TimeoutError as exc:
            raise HTTPException(status_code=504, detail={"error": "unified_chat_deadline_exceeded"}) from exc
        except RepositoryUnavailable as exc:
            raise HTTPException(status_code=503, detail={"error": "unified_chat_persistence_unavailable"}) from exc
        return config

    async def turn(
        self,
        user: dict[str, Any],
        request: TurnRequest,
        entitlements: Entitlements,
        *,
        ingress_time: float | None = None,
        ingress_as_of: datetime | None = None,
        tracker: "_progress.TurnTracker | None" = None,
    ) -> dict[str, Any]:
        config = self._config()
        if not config.enabled:
            raise HTTPException(status_code=404, detail={"error": "unified_chat_disabled"})
        if tracker is None:
            tracker = _progress.registry.begin(str(user["id"]), str(request.request_id))
        try:
            result = await self._turn_queued(
                user, request, entitlements, config,
                ingress_time=ingress_time, ingress_as_of=ingress_as_of, tracker=tracker,
            )
        except asyncio.CancelledError:
            tracker.finish("cancelled")
            raise
        except BaseException:
            tracker.finish("failed")
            raise
        tracker.finish("done")
        return result

    async def _turn_queued(
        self, user: dict[str, Any], request: TurnRequest, entitlements: Entitlements,
        config: UnifiedConfig, *, ingress_time: float | None, ingress_as_of: datetime | None,
        tracker: "_progress.TurnTracker",
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        with _admission_lock:
            admission = _admission_by_loop.get(loop)
            if admission is None:
                admission = asyncio.Semaphore(config.max_queued_requests + 1)
                _admission_by_loop[loop] = admission
        queue_started = self._monotonic()
        try:
            await asyncio.wait_for(admission.acquire(), timeout=config.max_queue_wait_seconds)
        except asyncio.TimeoutError as exc:
            raise HTTPException(status_code=503, detail={"error": "unified_chat_overloaded"}) from exc
        set_current_span_attributes({
            "queued_wait_ms": max(0.0, (self._monotonic() - queue_started) * 1000.0),
        })
        try:
            return await self._turn_admitted(
                user, request, entitlements,
                ingress=ingress_time if ingress_time is not None else self._monotonic(),
                as_of=ingress_as_of, tracker=tracker,
            )
        finally:
            admission.release()

    async def _turn_admitted(
        self, user: dict[str, Any], request: TurnRequest, entitlements: Entitlements, *,
        ingress: float, as_of: datetime | None, tracker: "_progress.TurnTracker | None" = None,
    ) -> dict[str, Any]:
        config = self._config()
        if not config.enabled:
            raise HTTPException(status_code=404, detail={"error": "unified_chat_disabled"})

        selected_mode, mode_selection = select_mode(
            request.mode, entitlements, hybrid_enabled=config.hybrid_enabled
        )
        # Freeze one instant. Semantic routing and temporal interpretation are
        # owned by the intake agent after authorization/idempotent claim.
        as_of = (as_of or self._now()).astimezone(timezone.utc)
        from .contracts import TimeScope
        scope = TimeScope(as_of=as_of, strict=False, mode="intake_pending")
        try:
            readiness_timeout = max(0.001, ingress + config.deadline_seconds - self._monotonic())
            with span("unified_chat.persistence_readiness", {"mode": selected_mode.value}):
                ready = await asyncio.wait_for(self.repository.is_available(), timeout=readiness_timeout)
            if not ready:
                raise HTTPException(status_code=503, detail={"error": "unified_chat_persistence_unavailable"})
        except asyncio.TimeoutError as exc:
            raise HTTPException(status_code=504, detail={"error": "unified_chat_deadline_exceeded"}) from exc
        except RepositoryUnavailable as exc:
            raise HTTPException(status_code=503, detail={"error": "unified_chat_persistence_unavailable"}) from exc

        session_id = request.session_id or uuid.uuid4()
        request_id = request.request_id
        submitted_payload = {
            "message": request.message,
            "requested_mode": request.mode.value if request.mode else None,
            "session_id": str(request.session_id) if request.session_id else None,
            "depth": request.depth,
            "stream": request.stream,
        }
        payload_hash = hashlib.sha256(
            json.dumps(submitted_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        claim: Claim | None = None
        budget: RequestBudget | None = None
        owner_id = str(user["id"])
        if tracker is not None:
            tracker.mode = selected_mode.value
        try:
            claim_timeout = max(0.001, ingress + config.deadline_seconds - self._monotonic())
            with span("unified_chat.request_claim", {"mode": selected_mode.value}):
                claim = await asyncio.wait_for(
                    self.repository.claim_turn(
                        owner_id=owner_id,
                        session_id=str(session_id),
                        session_id_supplied=request.session_id is not None,
                        request_id=str(request_id),
                        payload_hash=payload_hash,
                        submitted_query=request.message,
                        mode=selected_mode.value,
                        lease_seconds=max(120, int(config.deadline_seconds) + 30),
                    ),
                    timeout=claim_timeout,
                )
        except RepositoryConflict as exc:
            # Payload mismatch/concurrent claim is intentionally indistinguishable
            # in public detail; neither includes request text or DB diagnostics.
            raise HTTPException(status_code=409, detail={"error": "request_conflict"}) from exc
        except SessionNotFound as exc:
            raise HTTPException(status_code=404, detail={"error": "session_not_found"}) from exc
        except RepositoryUnavailable as exc:
            raise HTTPException(status_code=503, detail={"error": "unified_chat_persistence_unavailable"}) from exc
        except asyncio.TimeoutError as exc:
            raise HTTPException(status_code=504, detail={"error": "unified_chat_deadline_exceeded"}) from exc

        bind_session(claim.session_id)
        if claim.replay is not None:
            try:
                replay = strip_internal_state(_as_dict(claim.replay))
            except Exception as exc:  # noqa: BLE001 - stored JSON is a trust boundary
                raise HTTPException(status_code=503, detail={"error": "stored_turn_unavailable"}) from exc
            replay_mode = str(claim.mode or replay.get("mode", ""))
            allowed = set(available_modes(entitlements, hybrid_enabled=config.hybrid_enabled))
            if replay_mode not in allowed:
                raise HTTPException(status_code=403, detail={"error": "stored_turn_forbidden"})
            if any(str(c.get("source", "")) not in entitlements.allowed_sources for c in replay.get("citations", [])):
                raise HTTPException(status_code=403, detail={"error": "stored_turn_forbidden"})
            if replay.get("status") in {"failed", "cancelled"}:
                raise HTTPException(status_code=502, detail={"error": "previous_turn_failed", "next_action": "retry_with_new_request_id"})
            replay.update({
                "request_id": str(request_id),
                "session_id": claim.session_id,
                "turn_id": claim.turn_id,
                "mode": replay_mode,
            })
            return replay

        try:
            budget = RequestBudget(
                deadline=ingress + config.deadline_seconds,
                reserve_seconds=config.finalization_reserve_seconds,
                max_model_attempts=config.max_model_attempts,
                max_output_tokens=config.max_model_output_tokens,
                max_retrieval_attempts_per_source=config.max_retrieval_attempts_per_source,
                monotonic=self._monotonic,
            )
            if tracker is not None:
                tracker.attach_budget(budget)
            context = RequestContext(
                owner_id=owner_id,
                submitted_query=request.message,
                mode=selected_mode,
                request_id=request_id,
                session_id=uuid.UUID(claim.session_id),
                as_of=as_of,
                scope=scope,
                deadline=ingress + config.deadline_seconds,
            )
            remaining = max(0.001, ingress + config.deadline_seconds - self._monotonic())
            with span("unified_chat.memory", {"mode": selected_mode.value}) as memory_span:
                stored_memory = await asyncio.wait_for(
                    self.repository.get_memory(
                        owner_id=owner_id,
                        session_id=claim.session_id,
                        allowed_modes=set(available_modes(entitlements, hybrid_enabled=config.hybrid_enabled)),
                        limit=config.memory_max_turns,
                    ),
                    timeout=remaining,
                )
                memory = select_memory(
                    stored_memory, selected_mode,
                    allowed_modes=set(available_modes(entitlements, hybrid_enabled=config.hybrid_enabled)),
                    maxturns=config.memory_max_turns,
                    maxchars=min(config.memory_max_chars, config.memory_max_tokens),
                )
                memory = [
                    {
                        **item,
                        "submitted_query": item.get("submitted_query") or item.get("user_message", ""),
                    }
                    for item in memory
                ]
                set_io(memory_span, input={"stored_turns": len(stored_memory or ())}, output=memory)
            conversation_state = None
            if config.conversation_state_enabled:
                remaining = max(0.001, ingress + config.deadline_seconds - self._monotonic())
                try:
                    conversation_state = load_state(await asyncio.wait_for(
                        self.repository.get_conversation_state(
                            owner_id=owner_id,
                            session_id=claim.session_id,
                            allowed_modes=set(available_modes(entitlements, hybrid_enabled=config.hybrid_enabled)),
                        ),
                        timeout=remaining,
                    ))
                except (RepositoryUnavailable, SessionNotFound, asyncio.TimeoutError):
                    logger.warning("Conversation state unavailable; continuing without it")
            remaining = max(0.001, ingress + config.deadline_seconds - self._monotonic())
            response = await asyncio.wait_for(
                self._execute(context, memory, budget, mode_selection, tracker=tracker,
                              conversation_state=conversation_state),
                timeout=remaining,
            )
            result = _as_dict(response)
            result.update({
                "request_id": str(request_id),
                "session_id": claim.session_id,
                "turn_id": claim.turn_id,
                "mode": selected_mode.value,
                "mode_selection": mode_selection,
                "timings_ms": {**result.get("timings_ms", {}), "total": max(0.0, (self._monotonic() - ingress) * 1000)},
            })
            # Validate registry source scope again at the persistence boundary.
            citations = result.get("citations", [])
            selected_sources = {"news", "social"} if selected_mode == ChatMode.HYBRID else {selected_mode.value}
            if any(citation.get("source") not in selected_sources for citation in citations):
                raise RuntimeError("response contains citation from unauthorized source")
            result["coverage"] = self._safe_coverage(result.get("coverage", {}))
            set_current_span_attributes({
                "model_attempts": budget.model_attempts,
                "retrieval_attempts": sum(budget.retrieval_attempts.values()),
            })
            storage_status = result.get("status", "complete")
            if storage_status == "clarification_required":
                # A clarifying question is a normal Q/A turn: stored complete (the
                # DB CHECK has no clarification status) so memory/history include
                # it; response_json.status keeps the public distinction.
                storage_status = "complete"
            elif storage_status not in {"complete", "partial"}:
                storage_status = "failed"
            _progress.stage(tracker, "saving")
            remaining = max(0.001, ingress + config.deadline_seconds - self._monotonic())
            with span("unified_chat.persistence_complete", {"mode": selected_mode.value, "status": storage_status}):
                await asyncio.wait_for(
                    self.repository.complete_turn(
                        claim,
                        owner_id=owner_id,
                        status=storage_status,
                        response=result,
                        answer_markdown=result.get("answer_markdown", ""),
                        citations=citations,
                        coverage=result.get("coverage", {}),
                        timings_ms=result.get("timings_ms", {}),
                    ),
                    timeout=remaining,
                )
            # The stored copy keeps the internal state; the caller never sees it.
            return strip_internal_state(result)
        except HTTPException:
            if claim is not None:
                await self._fail_claim(claim, owner_id)
            raise
        except asyncio.CancelledError:
            if claim is not None:
                await self._fail_claim(claim, owner_id, status="cancelled")
            raise
        except Exception as exc:  # noqa: BLE001 - no exception text reaches the client
            logger.warning("Unified chat turn failed", exc_info=True)
            if claim is not None:
                await self._fail_claim(
                    claim, owner_id,
                    status="cancelled" if budget is not None and budget.cancelled else "failed",
                )
            if isinstance(exc, (BudgetExceeded, asyncio.TimeoutError)):
                raise HTTPException(status_code=504, detail={"error": "unified_chat_deadline_exceeded"}) from exc
            if isinstance(exc, RepositoryUnavailable):
                raise HTTPException(status_code=503, detail={"error": "unified_chat_persistence_unavailable"}) from exc
            raise HTTPException(status_code=502, detail={"error": "unified_chat_turn_failed"}) from exc

    @staticmethod
    def _safe_coverage(coverage: Any) -> dict[str, Any]:
        """Persist only the compact ledger, never evidence or source excerpts."""
        if not isinstance(coverage, dict):
            return {}
        safe: dict[str, Any] = {}
        for key, report in coverage.items():
            if key == "time" and isinstance(report, dict):
                safe[key] = {
                    name: report.get(name)
                    for name in (
                        "as_of_utc", "as_of_ist", "start_utc", "start_ist", "end_utc", "end_ist",
                        "mode", "strict", "allow_day_precision", "timezone", "phrase",
                    )
                    if name in report
                }
                safe[key]["limitations"] = list(report.get("limitations", []))
                continue
            if not isinstance(report, dict):
                continue
            planned = report.get("planned_subquery_ids")
            covered = report.get("covered_subquery_ids")
            missing = report.get("missing_subquery_ids")
            usable = report.get("usable_evidence_ids")
            unknown = report.get("unusable_time_evidence_ids")
            limitations = report.get("limitations", [])
            safe[key] = {
                "status": report.get("reported_branch_status", report.get("status", "unknown")),
                "queries": len(planned) if isinstance(planned, (tuple, list)) else int(report.get("queries", 0) or 0),
                "covered_queries": len(covered) if isinstance(covered, (tuple, list)) else int(report.get("covered_queries", 0) or 0),
                "missing_queries": len(missing) if isinstance(missing, (tuple, list)) else int(report.get("missing_queries", 0) or 0),
                "hits": len(usable) if isinstance(usable, (tuple, list)) else int(report.get("hits", 0) or 0),
                "usable_hits": int(report.get("usable_hits", len(usable) if isinstance(usable, (tuple, list)) else 0) or 0),
                "unknown_time": len(unknown) if isinstance(unknown, (tuple, list)) else int(report.get("unknown_time", 0) or 0),
                "estimated_time": int(report.get("estimated_time", 0) or 0),
                "day_precision_time": int(report.get("day_precision_time", 0) or 0),
                "verified_time": int(report.get("verified_time", 0) or 0),
                "limitations": [str(item)[:400] for item in (limitations if isinstance(limitations, (list, tuple)) else [])[:12]],
                "exhaustive": False,
            }
        return safe

    async def _fail_claim(self, claim: Claim, owner_id: str, *, status: str = "failed") -> None:
        try:
            await asyncio.wait_for(
                self.repository.fail_turn(
                    claim,
                    owner_id=owner_id,
                    status=status,
                    response={"status": "failed", "error": "turn_cancelled" if status == "cancelled" else "turn_failed"},
                ),
                timeout=1.0,
            )
        except Exception:  # noqa: BLE001 - preserve the original bounded public error
            logger.warning("Could not finalize unified chat claim", exc_info=True)

    async def _execute(self, context, memory, budget, mode_selection, tracker=None, conversation_state=None,
                       state_hints: TurnStateHints | None = None):
        """Run one turn. ``conversation_state``/``state_hints`` are used only when the flag is on;
        ``state_hints`` is where the follow-up resolver and adapter pagination hand over their data."""
        from .contracts import UnifiedPlan

        config = self._config()
        if self._intake is None:
            from .intake import IntakeAgent
            from .llm import UnifiedYuktaLLM
            self._intake = IntakeAgent(UnifiedYuktaLLM(config=config))
        _progress.stage(tracker, "understanding", mode=context.mode.value)
        intake_started = time.perf_counter()
        # The state summary rides in the same intake call (no extra model call); omitted -> intake is unchanged.
        intake_extra = {}
        if config.conversation_state_enabled and conversation_state is not None and conversation_state.goals:
            intake_extra["state_summary"] = model_summary(conversation_state)
        decision = await asyncio.wait_for(
            self._intake.assess(context=context, memory=memory, budget=budget, **intake_extra),
            timeout=max(0.05, budget.remaining_seconds - budget.reserve_seconds),
        )
        intake_ms = (time.perf_counter() - intake_started) * 1000
        if decision.action != "retrieve":
            clarify_state = {}
            # A fixed "which request do you mean?" reply must not open a pending goal out of "next 10".
            if (config.conversation_state_enabled and decision.action == "clarify"
                    and decision.answer_markdown not in (UNRESOLVED_REFERENCE, SOURCE_NOT_AVAILABLE)):
                clarify_state = self._state_payload(
                    conversation_state, context=context, plan=None, branches={}, outcome="clarify", hints=state_hints,
                )
            return self._direct_result(
                context, mode_selection, intake_ms, decision.answer_markdown,
                "clarification_required" if decision.action == "clarify" else "complete", extra=clarify_state,
            )
        followup: FollowupPlan | None = None
        if config.conversation_state_enabled and conversation_state is not None:
            authorized = ("news", "social") if context.mode == ChatMode.HYBRID else (context.mode.value,)
            resolved = resolve_followup(decision, conversation_state, authorized, context.submitted_query)
            if isinstance(resolved, Direct):
                return self._direct_result(context, mode_selection, intake_ms, resolved.text, resolved.status)
            followup = resolved
        if followup is None:
            context = context.model_copy(update={"scope": decision.scope(context.as_of)})
        else:
            # continue / ledger / expand run on the sources the goal (or the expansion) names; the stored time
            # window applies unless a refine states a new one.
            context = context.model_copy(update={"scope": followup_scope(context, followup, decision)})
            if followup.sources:
                context = context.model_copy(update={"mode": effective_mode(followup.sources)})
        static = followup is not None and followup.is_static
        self._ensure_production_stages(config, context.mode)
        budget.ensure_time()
        _progress.stage(tracker, "planning")
        planning_started = time.perf_counter()
        if static:
            # continue / answer_from_ledger: the stored plan is replayed; there is nothing to plan.
            plan = plan_from_goal(followup.goal, followup.sources)
        else:
            planner_kwargs: dict[str, Any] = {}
            if followup is not None:  # refine / expand: the planner keeps the goal's topic and applies the change
                planner_kwargs["followup"] = followup.planner_hint()
            with span("unified_chat.planning", {"mode": context.mode.value}, kind="AGENT") as planning_span:
                set_io(planning_span, input={
                    "query": context.submitted_query, "mode": context.mode.value,
                    "dialogue_memory": memory,
                    "time_scope": context.scope.model_dump(mode="json"),
                    **({"followup": planner_kwargs["followup"]} if planner_kwargs else {}),
                })
                plan = await asyncio.wait_for(
                    _invoke(self.stages.planner, ("plan",), context=context, memory=memory, budget=budget,
                            **planner_kwargs),
                    timeout=max(0.05, budget.remaining_seconds - budget.reserve_seconds),
                )
                set_io(planning_span, output=plan)
        planning_ms = (time.perf_counter() - planning_started) * 1000
        if not isinstance(plan, UnifiedPlan):
            plan = UnifiedPlan.model_validate(plan)
        if (plan.news is not None) != (context.mode in (ChatMode.NEWS, ChatMode.HYBRID)) or (
            plan.social is not None
        ) != (context.mode in (ChatMode.SOCIAL, ChatMode.HYBRID)):
            raise RuntimeError("planner source scope does not match authorized mode")

        # Later stages reason about the resolved question, not a raw follow-up.
        context = context.model_copy(update={"standalone_query": (
            ledger_question(followup.goal, context.submitted_query)
            if followup is not None and followup.action == "answer_from_ledger" else plan.standalone_query)})

        sources = [source for source in ("news", "social") if getattr(plan, source) is not None]
        _progress.stage(tracker, "searching", mode=context.mode.value)
        branch_tasks = {
            source: asyncio.create_task(self._run_branch(
                source, context, getattr(plan, source), budget,
                **({} if followup is None else {
                    "cursor": followup.cursors.get(source), "fetch_ids": followup.ledger_ids.get(source),
                    "id_base": followup.prior_returned.get(source, 0), "static": static,
                })))
            for source in sources
        }
        branches: dict[str, BranchResult] = {}
        memos: dict[str, Any] = {}
        coverage_reports: dict[str, dict[str, Any]] = {}
        branches_started = time.perf_counter()
        try:
            for completed in asyncio.as_completed(branch_tasks.values()):
                source, branch, memo, branch_coverage = await completed
                branches[source] = branch
                if branch_coverage is not None:
                    coverage_reports[source] = branch_coverage
                else:
                    report = evaluate_coverage(getattr(plan, source), branch, context.scope if (
                        context.scope.start_utc is not None or context.scope.end_utc is not None
                    ) else None)
                    coverage_reports[source] = report.to_dict()
                if memo is not None:
                    memos[source] = memo
        except BaseException:
            for task in branch_tasks.values():
                if not task.done():
                    task.cancel()
            await asyncio.gather(*branch_tasks.values(), return_exceptions=True)
            raise

        if not static and callable(getattr(self.stages.repairer, "assess_retrieval", None)):
            plan, branches, coverage_reports = await self._refine_relevance(
                context, plan, branches, coverage_reports, budget, config, tracker=tracker,
            )

        # Compatibility path for injected/legacy repair ports without semantic assessment.
        # One optional shared semantic repair. It must change exactly one
        # authorized source plan; retrieval is rerun before either reasoner.
        if (context.mode == ChatMode.HYBRID and self.stages.repairer is not None and not static
                and not callable(getattr(self.stages.repairer, "assess_retrieval", None))):
            gap_finder = getattr(self.stages.repairer, "find_gaps", None)
            if callable(gap_finder):
                gaps = gap_finder(plan=plan, branches=branches)
                if asyncio.iscoroutine(gaps):
                    gaps = await gaps
                if gaps:
                    try:
                        repair_source = next(
                            (item.get("source") for item in gaps if item.get("source") in sources),
                            None,
                        )
                        can_repair = (
                            repair_source is not None
                            and budget.retrieval_attempts.get(repair_source, 0)
                            < budget.max_retrieval_attempts_per_source
                            and budget.model_attempts == 2
                            and (budget.max_model_attempts is None or budget.model_attempts < budget.max_model_attempts)
                            and (budget.max_output_tokens is None or budget.reserved_output_tokens + 300 + 1200 + 1000 <= budget.max_output_tokens)
                            and budget.remaining_seconds > budget.reserve_seconds
                        )
                        repaired = None
                        if can_repair:
                            with span("unified_chat.semantic_repair", {"mode": context.mode.value}, kind="AGENT") as repair_span:
                                set_io(repair_span, input={"gaps": gaps})
                                repaired = await _invoke(
                                    self.stages.repairer,
                                    ("repair",), context=context, plan=plan, gaps=gaps,
                                    branches=branches, budget=budget,
                                )
                                set_io(repair_span, output=repaired)
                        if repaired is not None:
                            repaired = repaired if isinstance(repaired, UnifiedPlan) else UnifiedPlan.model_validate(repaired)
                            authorized = {s for s in ("news", "social") if getattr(repaired, s) is not None}
                            if authorized != set(sources):
                                raise ValueError("repair changed the authorized source set")
                            changed = [s for s in sources if getattr(repaired, s) != getattr(plan, s)]
                            if len(changed) != 1:
                                raise ValueError("repair must target exactly one source plan")
                            source = changed[0]
                            original_source_plan = getattr(plan, source)
                            repaired_source_plan = getattr(repaired, source)
                            original_queries = {query.id: query for query in original_source_plan.subqueries}
                            repaired_queries = {query.id: query for query in repaired_source_plan.subqueries}
                            if original_queries.keys() != repaired_queries.keys():
                                raise ValueError("repair changed the planned query set")
                            changed_queries = [
                                query_id for query_id in original_queries
                                if original_queries[query_id] != repaired_queries[query_id]
                            ]
                            if len(changed_queries) != 1:
                                raise ValueError("repair must change exactly one planned query")
                            target_id = changed_queries[0]
                            original_query = original_queries[target_id]
                            target_query = repaired_queries[target_id]
                            if (
                                target_query.entities != original_query.entities
                                or target_query.platforms != original_query.platforms
                                or target_query.author != original_query.author
                            ):
                                raise ValueError("repair changed a query scope constraint")
                            targeted_plan = repaired_source_plan.model_copy(update={
                                "subqueries": (target_query,),
                            })
                            budget.reserve_retrieval_attempt(source)
                            retry_raw = await asyncio.wait_for(
                                _invoke(
                                    self.stages.adapters[source], ("retrieve",),
                                    context=context, plan=targeted_plan, budget=budget,
                                ),
                                timeout=max(0.05, budget.remaining_seconds - budget.reserve_seconds),
                            )
                            retry_branch = retry_raw if isinstance(retry_raw, BranchResult) else BranchResult.model_validate(retry_raw)
                            if retry_branch.source != source:
                                raise ValueError("repair adapter returned a different source")
                            merged = self._merge_retry_branch(
                                branches[source], retry_branch, source,
                                getattr(repaired, source), context, config,
                            )
                            if merged is not None:
                                plan = repaired
                                branches[source] = merged
                                report = evaluate_coverage(
                                    getattr(plan, source), merged,
                                    context.scope if context.scope.start_utc or context.scope.end_utc else None,
                                )
                                coverage_reports[source] = report.to_dict()
                                branches[source] = merged.model_copy(update={
                                    "covered_subqueries": report.covered_subquery_ids,
                                })
                    except Exception as exc:  # noqa: BLE001 - initial evidence remains valid
                        logger.info("Optional unified-chat repair skipped (%s)", type(exc).__name__)

        # Reason only after deterministic retrieval refinement and the one
        # optional shared semantic repair have completed. This prevents memos
        # from being based on pre-retry coverage.
        if context.mode == ChatMode.HYBRID:
            async def reason(source: str):
                branch = branches[source]
                if not branch.evidence or branch.status in (
                    BranchStatus.NO_HITS, BranchStatus.DEPENDENCY_ERROR,
                    BranchStatus.BUDGET_EXHAUSTED,
                ):
                    return source, None
                try:
                    with span("unified_chat.reasoning", {"mode": context.mode.value, "source": source}, kind="AGENT") as reasoning_span:
                        set_io(reasoning_span, input={
                            "question": context.question,
                            "source": source,
                            "evidence_ids": [item.id for item in branch.evidence],
                        })
                        memo = await asyncio.wait_for(
                            _invoke(
                                self.stages.reasoners[source], ("reason",),
                                context=context, plan=getattr(plan, source), branch=branch,
                                budget=budget, max_tokens=8192, finalization=False,
                            ),
                            timeout=max(0.05, budget.remaining_seconds - budget.reserve_seconds),
                        )
                        set_io(reasoning_span, output=memo)
                    return source, memo
                except Exception as exc:  # noqa: BLE001 - preserve evidence as partial
                    logger.info("Unified %s reasoning branch failed: %s", source, type(exc).__name__)
                    branches[source] = branch.model_copy(update={
                        "status": BranchStatus.PARTIAL,
                        "limitations": (*branch.limitations, "source reasoning unavailable"),
                    })
                    return source, None

            _progress.stage(tracker, "reasoning")
            reason_tasks = [asyncio.create_task(reason(source)) for source in sources]
            try:
                for completed in asyncio.as_completed(reason_tasks):
                    source, memo = await completed
                    if memo is not None:
                        memos[source] = memo
            except BaseException:
                for task in reason_tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*reason_tasks, return_exceptions=True)
                raise

        branches_ms = (time.perf_counter() - branches_started) * 1000
        _progress.stage(tracker, "writing")
        synthesis_started = time.perf_counter()
        if context.mode == ChatMode.HYBRID:
            draft = await asyncio.wait_for(
                _invoke(
                        self.stages.synthesizer,
                        ("synthesize",), context=context, plan=plan, branches=branches,
                        memos=memos, budget=budget, max_tokens=8192, finalization=True,
                        coverage=coverage_reports,
                ),
                timeout=max(0.05, budget.remaining_seconds),
            )
        else:
            source = context.mode.value
            branch = branches[source]
            if branch.evidence:
                draft = await asyncio.wait_for(
                    _invoke(
                        self.stages.synthesizer,
                        ("single_source",), context=context, plan=getattr(plan, source),
                        branch=branch, budget=budget, max_tokens=8192, finalization=True,
                    ),
                    timeout=max(0.05, budget.remaining_seconds),
                )
            else:
                if branch.status == BranchStatus.DEPENDENCY_ERROR:
                    no_evidence_answer = f"I couldn't complete the {source} search because that source is unavailable."
                elif branch.status == BranchStatus.BUDGET_EXHAUSTED:
                    no_evidence_answer = f"The {source} search did not finish within the available time."
                else:
                    no_evidence_answer = f"I found no usable {source} evidence for this request."
                draft = {
                    "answer_markdown": no_evidence_answer,
                    "citations": [],
                    "status": "partial",
                }
        synthesis_ms = (time.perf_counter() - synthesis_started) * 1000
        result = _as_dict(draft)
        result.setdefault("answer_markdown", "")
        result.setdefault("citations", [])
        # Keep deterministic summary counts from the synthesizer, but rebuild
        # coverage from the service-validated reports (never adapter claims).
        summary = result.get("coverage", {})
        summary = summary if isinstance(summary, dict) else {}
        safe_coverage: dict[str, Any] = {}
        for source in sources:
            branch = branches[source]
            report = coverage_reports.get(source, {})
            prior = summary.get(source, {})
            prior = prior if isinstance(prior, dict) else {}
            metrics = branch.metrics
            covered_ids = report.get("covered_subquery_ids", ())
            missing_ids = report.get("missing_subquery_ids", ())
            unusable_ids = report.get("unusable_time_evidence_ids", ())
            safe_coverage[source] = {
                **prior,
                "status": branch.status.value,
                "queries": len(getattr(plan, source).subqueries),
                "covered_queries": len(covered_ids),
                "missing_queries": len(missing_ids),
                "hits": len(branch.evidence),
                "usable_hits": len(branch.evidence),
                "unknown_time": int(metrics.get("unknown_time", 0) or 0),
                "estimated_time": int(metrics.get("estimated_time", 0) or 0),
                "day_precision_time": sum(1 for item in branch.evidence if item.timestamp_precision.value == "day"),
                "verified_time": sum(
                    1 for item in branch.evidence
                    if item.timestamp_precision.value == "verified" and item.published_at is not None
                ),
                "unusable_time": len(unusable_ids),
                "limitations": list(dict.fromkeys((
                    *(prior.get("limitations", []) if isinstance(prior.get("limitations", []), (list, tuple)) else ()),
                    *(report.get("limitations", []) if isinstance(report.get("limitations", []), (list, tuple)) else ()),
                    *branch.limitations,
                )))[:12],
                "exhaustive": False,
            }
        from datetime import timezone as _timezone
        from zoneinfo import ZoneInfo
        ist = ZoneInfo("Asia/Kolkata")
        safe_coverage["time"] = {
            "as_of_utc": context.as_of.astimezone(_timezone.utc).isoformat(),
            "as_of_ist": context.as_of.astimezone(ist).isoformat(),
            "start_utc": context.scope.start_utc.isoformat() if context.scope.start_utc else None,
            "start_ist": context.scope.start_utc.astimezone(ist).isoformat() if context.scope.start_utc else None,
            "end_utc": context.scope.end_utc.isoformat() if context.scope.end_utc else None,
            "end_ist": context.scope.end_utc.astimezone(ist).isoformat() if context.scope.end_utc else None,
            "timezone": "Asia/Kolkata",
            "mode": context.scope.mode,
            "strict": context.scope.strict,
            "allow_day_precision": context.scope.allow_day_precision,
            "limitations": list(context.scope.limitations),
        }
        result["coverage"] = safe_coverage
        existing_timings = result.get("timings_ms", {})
        result["timings_ms"] = {
            **(existing_timings if isinstance(existing_timings, dict) else {}),
            "planning": round(planning_ms, 3),
            "intake": round(intake_ms, 3),
            "branches": round(branches_ms, 3),
            "synthesis": round(synthesis_ms, 3),
            # ttft_ms / writer_ttft_ms: first token of the final answer, from request ingress and from the
            # answer call (streaming.AnswerStream, bound by the router); absent when nothing streamed.
            **(_streaming.current().timings() if _streaming.current() is not None else {}),
        }
        result.setdefault("status", "complete" if all(b.status == BranchStatus.COMPLETE for b in branches.values()) else "partial")
        if any(branch.status != BranchStatus.COMPLETE for branch in branches.values()):
            result["status"] = "partial"
        result["mode_selection"] = mode_selection
        allowed_sources = ("news", "social") if context.mode == ChatMode.HYBRID else (context.mode.value,)
        note = getattr(plan, "reading_note", None)
        if note:
            safe_note = re.sub(r"([_*\\`])", r"\\\1", " ".join(note.replace("[", "(").replace("]", ")").split()))
            result["answer_markdown"] = f"_Read as: {safe_note}_\n\n{result.get('answer_markdown', '')}"
        if config.conversation_state_enabled:
            notes = pagination_notes(
                {source: branches[source] for source in sources}, followup.prior_returned if followup else None,
                hybrid=context.mode == ChatMode.HYBRID)
            if notes:
                result["answer_markdown"] = result.get("answer_markdown", "") + "\n\n" + "\n".join(f"_{n}_" for n in notes)
        result["resolved_question"] = {
            "kind": "resolved_question",
            "query": plan.standalone_query[:2000],
            **({"reading_note": note} if note else {}),
            "source_admissible": True,
            "authorized_sources": list(allowed_sources),
            "mode": context.mode.value,
        }
        topics = self._dialogue_topics(plan, result.get("citations", []))
        if topics:
            result["dialogue_topics"] = topics
        if config.conversation_state_enabled:
            hints, goal_query, state_branches = state_hints, None, branches
            if followup is not None:
                # The resolver's decision steers the update: the same goal gets the new page / source / refinement,
                # and each continued branch advances its own stored cursor (read from branch.continuation).
                hints = TurnStateHints(
                    action=followup.action, goal_id=followup.goal.goal_id,
                    branch_info={s: {"branch_ref": ref} for s, ref in followup.branch_refs.items()})
                if static or followup.action == "expand":
                    goal_query = followup.goal.standalone_query
                if followup.action == "answer_from_ledger":
                    state_branches = {}
            result.update(self._state_payload(
                conversation_state, context=context, plan=plan, branches=state_branches, hints=hints,
                standalone_query=goal_query,
            ))
        return result

    @staticmethod
    def _direct_result(context, mode_selection, intake_ms, text, status, extra=None) -> dict[str, Any]:
        """A turn answered without retrieval (intake reply, or a fixed follow-up message)."""
        selected_sources = ("news", "social") if context.mode == ChatMode.HYBRID else (context.mode.value,)
        return {
            **(extra or {}),
            "answer_markdown": text,
            "citations": [],
            "status": status,
            "coverage": {
                source: {
                    "status": "not_required", "queries": 0, "covered_queries": 0,
                    "missing_queries": 0, "hits": 0, "usable_hits": 0,
                    "unknown_time": 0, "estimated_time": 0, "day_precision_time": 0,
                    "verified_time": 0, "limitations": [], "exhaustive": False,
                }
                for source in selected_sources
            },
            "timings_ms": {"intake": intake_ms, "planning": 0.0, "branches": 0.0, "synthesis": 0.0},
            "mode_selection": mode_selection,
            "next_action": "clarify_query" if status == "clarification_required" else None,
        }

    @staticmethod
    def _state_payload(previous, *, context, plan, branches, outcome=None, hints=None,
                       standalone_query=None) -> dict[str, Any]:
        """``{STATE_KEY: new state}``; a failure here must never fail the turn."""
        try:
            state = next_state(previous, context=context, plan=plan, branches=branches, outcome=outcome, hints=hints,
                               standalone_query=standalone_query)
            return {STATE_KEY: dump_state(state)}
        except Exception:  # noqa: BLE001 - state is an optimisation, not the answer
            logger.warning("Conversation state update failed", exc_info=True)
            return {}

    @staticmethod
    def _dialogue_topics(plan: Any, citations: Any) -> list[str]:
        """Up to 8 short reference strings (planned entities + cited News titles).

        Stored only for answers that cite evidence. Reference for resolving
        "the one you mentioned"; never evidence. Social titles are empty and skipped.
        """
        if not isinstance(citations, (list, tuple)) or not citations:
            return []
        topics: list[str] = []

        def add(value: Any) -> None:
            if isinstance(value, str):
                text = " ".join(value.split())[:120]
                if text and text.lower() not in {t.lower() for t in topics} and len(topics) < 8:
                    topics.append(text)

        for source in ("news", "social"):
            source_plan = getattr(plan, source, None)
            for query in (source_plan.subqueries if source_plan is not None else ()):
                for entity in query.entities:
                    add(entity)
        for citation in citations:
            if isinstance(citation, dict) and citation.get("source") == "news":
                add(citation.get("title"))
        return topics

    async def _refine_relevance(self, context, plan, branches, reports, budget, config, tracker=None):
        """Assess both sources jointly; retry deficient branches concurrently, up to three searches.

        The assessor is advisory, not a final-answer rejection gate. Source/owner/
        time constraints remain server-owned. Useful earlier evidence survives retries.
        """
        final_allowance = 24576 if context.mode == ChatMode.HYBRID else 8192
        for round_index in range(3):
            if (budget.remaining_seconds <= budget.reserve_seconds
                    or (budget.max_output_tokens is not None and budget.reserved_output_tokens + 1600 + final_allowance > budget.max_output_tokens)
                    or (budget.max_model_attempts is not None and budget.model_attempts + (3 if context.mode == ChatMode.HYBRID else 1) >= budget.max_model_attempts)):
                break
            _progress.stage(tracker, "assessing")
            try:
                with span(
                    "unified_chat.relevance_assessment",
                    {"mode": context.mode.value, "retry_count": round_index}, kind="AGENT",
                ) as assess_span:
                    set_io(assess_span, input={
                        "question": plan.standalone_query,
                        "evidence_ids": {s: [e.id for e in b.evidence] for s, b in branches.items()},
                    })
                    assessment = await asyncio.wait_for(
                        self.stages.repairer.assess_retrieval(
                            context=context, plan=plan, branches=branches, budget=budget),
                        timeout=max(0.05, budget.remaining_seconds - budget.reserve_seconds),
                    )
                    set_io(assess_span, output=assessment)
            except Exception as exc:
                logger.info("Unified retrieval assessment unavailable (%s)", type(exc).__name__)
                for source, branch in branches.items():
                    branches[source] = branch.model_copy(update={
                        "status": BranchStatus.PARTIAL if branch.evidence else branch.status,
                        "limitations": tuple(dict.fromkeys((*branch.limitations, "semantic relevance assessment unavailable"))),
                    })
                break

            retries = {}
            updates = {}
            for source, branch in tuple(branches.items()):
                if branch.metrics.get("author_listing"):
                    # A newest-first author listing is exact by construction ("latest N posts from @x"): the
                    # posts are the answer even when their text does not mention the question's words, so the
                    # semantic filter would wrongly drop them. Keep them and do not retry.
                    branches[source] = branch.model_copy(update={
                        "metrics": {**branch.metrics, "semantic_assessment_complete": True}})
                    continue
                review = getattr(assessment, source, None)
                if review is None or getattr(review, "unassessed", False):
                    # Omitted by the assessor: keep evidence as retrieved; the
                    # end-of-loop "unassessed" limitation applies.
                    continue
                relevant = set(review.relevant_evidence_ids)
                kept = tuple(e for e in branch.evidence if e.id in relevant)
                status = branch.status
                if status not in (BranchStatus.DEPENDENCY_ERROR, BranchStatus.BUDGET_EXHAUSTED):
                    status = BranchStatus.PARTIAL if review.missing_aspects else (BranchStatus.COMPLETE if kept else BranchStatus.NO_HITS)
                branches[source] = branch.model_copy(update={
                    "evidence": kept, "status": status,
                    "metrics": {**branch.metrics, "semantic_relevant_hits": len(kept), "semantic_assessment_complete": True},
                    "limitations": tuple(dict.fromkeys((*(value for value in branch.limitations
                        if not value.startswith(("Uncovered requested aspect:", "planned subqueries without usable evidence:"))),
                        *(f"Uncovered requested aspect: {aspect}" for aspect in review.missing_aspects)))),
                })
                if (review.retry_plan is not None and round_index < 2
                        and budget.retrieval_attempts[source] < budget.max_retrieval_attempts_per_source
                        and branch.status not in (BranchStatus.DEPENDENCY_ERROR, BranchStatus.BUDGET_EXHAUSTED)):
                    updates[source] = review.retry_plan
                    retries[source] = asyncio.create_task(self._run_branch(
                        source, context, review.retry_plan, budget, span_prefix="retrieval_retry",
                    ))
            if not retries:
                break
            revised = plan.model_copy(update=updates)
            _progress.stage(tracker, "searching", mode=context.mode.value)
            try:
                for task in asyncio.as_completed(retries.values()):
                    source, retry, _, _ = await task
                    branches[source] = self._merge_retry_branch(
                        branches[source], retry, source, getattr(revised, source), context, config,
                    )
                    merged = branches[source]
                    branches[source] = merged.model_copy(update={
                        "status": BranchStatus.PARTIAL if merged.evidence else merged.status,
                        "metrics": {**merged.metrics, "semantic_assessment_complete": False},
                    })
            except BaseException:
                for task in retries.values():
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*retries.values(), return_exceptions=True)
                raise
            plan = revised

        for source, branch in branches.items():
            if branch.evidence and not branch.metrics.get("semantic_assessment_complete"):
                branch = branch.model_copy(update={
                    "status": BranchStatus.PARTIAL,
                    "limitations": tuple(dict.fromkeys((*branch.limitations,
                        "Requested coverage remains unassessed; retrieved evidence is not exhaustive."))),
                })
            report = evaluate_coverage(getattr(plan, source), branch,
                context.scope if context.scope.start_utc or context.scope.end_utc else None)
            reports[source] = report.to_dict()
            branches[source] = branch.model_copy(update={"covered_subqueries": report.covered_subquery_ids})
        return plan, branches, reports

    def _merge_retry_branch(self, original, retry, source, source_plan, context, config):
        if retry.status in (BranchStatus.DEPENDENCY_ERROR, BranchStatus.BUDGET_EXHAUSTED):
            return original.model_copy(update={
                "status": (
                    original.status
                    if not original.evidence and original.status == retry.status
                    else BranchStatus.PARTIAL
                ),
                "limitations": tuple(dict.fromkeys((*original.limitations, *retry.limitations))),
            })
        candidates = list(retry.evidence[:config.max_evidence_per_source])
        scope = context.scope
        if scope.start_utc is not None or scope.end_utc is not None:
            coverage = evaluate_coverage(source_plan, retry, scope)
            usable = set(coverage.usable_evidence_ids)
            candidates = [item for item in candidates if item.id in usable]
        known_native = {item.native_id for item in original.evidence}
        merged = list(original.evidence)
        for item in candidates:
            if item.native_id in known_native or len(merged) >= config.max_evidence_per_source:
                continue
            known_native.add(item.native_id)
            merged.append(item)
        merged = [item.model_copy(update={"id": f"{'N' if source == 'news' else 'S'}-{index:03d}"})
                  for index, item in enumerate(merged, start=1)]
        char_budget = max(1, config.max_evidence_tokens * 4 // (2 if context.mode == ChatMode.HYBRID else 1))
        item_limit = max(1, char_budget // max(1, len(merged)))
        merged = [item if len(item.text) <= item_limit else item.model_copy(update={"text": item.text[:item_limit]}) for item in merged]
        incomplete = {BranchStatus.PARTIAL, BranchStatus.DEPENDENCY_ERROR, BranchStatus.BUDGET_EXHAUSTED}
        if not merged and original.status in (BranchStatus.NO_HITS, BranchStatus.COMPLETE) and retry.status in (BranchStatus.NO_HITS, BranchStatus.COMPLETE):
            status = BranchStatus.NO_HITS
        else:
            status = (
                BranchStatus.PARTIAL
                if original.status in incomplete or retry.status in incomplete
                else BranchStatus.COMPLETE
            )
        # Pagination survives the merge: exclude cursors union (neither page repeats an item); a retry that found
        # evidence settles an original timeout/error (not a result cap).
        continuation = merge_cursors(original.continuation, retry.continuation, source=source)
        totals = [t for t in (original.estimated_total, retry.estimated_total) if t is not None]
        return BranchResult(
            source=source,
            status=status,
            evidence=tuple(merged),
            limitations=tuple(dict.fromkeys((*original.limitations, *retry.limitations))),
            covered_subqueries=tuple(dict.fromkeys((*original.covered_subqueries, *retry.covered_subqueries))),
            metrics={**original.metrics, **{f"repair_{k}": v for k, v in retry.metrics.items()}},
            has_more=original.has_more or retry.has_more, estimated_total=max(totals) if totals else None,
            continuation=continuation,
            incomplete_reason=(retry.incomplete_reason if retry.evidence and original.incomplete_reason != "cap"
                               else original.incomplete_reason or retry.incomplete_reason),
        )

    async def _run_branch(self, source: str, context: RequestContext, source_plan: Any, budget: RequestBudget, *,
                          span_prefix: str = "retrieval", cursor: str | None = None,
                          fetch_ids: tuple[str, ...] | None = None, id_base: int = 0, static: bool = False):
        """One source's evidence. Follow-up extras: ``cursor`` resumes the stored page (server-side, passed only to
        the adapter); ``fetch_ids`` re-reads earlier items by id instead of searching; ``id_base`` numbers a
        continued page after the earlier ones so citation ids stay unique; ``static`` skips targeted retries."""
        branch: BranchResult
        coverage_data: dict[str, Any] | None = None
        # A failed continued page keeps the stored cursor, so the branch can still be resumed.
        resume = (lambda reason: {"continuation": cursor, "incomplete_reason": reason}) if cursor else (lambda reason: {})
        try:
            budget.reserve_retrieval_attempt(source)
            timeout = max(0.05, budget.remaining_seconds - budget.reserve_seconds)
            max_evidence = self._config().max_evidence_per_source
            with span(f"{span_prefix}.{source}", {"source": source}, kind="RETRIEVER") as retrieval_span:
                set_io(retrieval_span, input=_plan_queries(source_plan))
                if fetch_ids is not None:
                    first = source_plan.subqueries[0].id
                    wanted = tuple(fetch_ids)[:max_evidence]
                    items = await asyncio.wait_for(
                        _invoke(self.stages.adapters[source], ("fetch_items",), ids=wanted, context=context,
                                budget=budget, subquery_id=first),
                        timeout=timeout,
                    )
                    lost = len(wanted) - len(items)
                    raw = BranchResult(
                        source=source, status=BranchStatus.COMPLETE if items else BranchStatus.NO_HITS,
                        evidence=tuple(items), covered_subqueries=(first,) if items else (),
                        limitations=(f"{lost} earlier result(s) are no longer available.",) if lost else (),
                    )
                else:
                    raw = await asyncio.wait_for(
                        _invoke(self.stages.adapters[source], ("retrieve",), context=context, plan=source_plan,
                                budget=budget, **({"cursor": cursor} if cursor is not None else {})),
                        timeout=timeout,
                    )
                _trace_branch(retrieval_span, raw)
            branch = raw if isinstance(raw, BranchResult) else BranchResult.model_validate(raw)
            if branch.source != source:
                raise RuntimeError("adapter returned the wrong source branch")
            if len(branch.evidence) > max_evidence:
                kept, dropped = branch.evidence[:max_evidence], branch.evidence[max_evidence:]
                update: dict[str, Any] = {
                    "evidence": kept,
                    "status": BranchStatus.PARTIAL,
                    "limitations": (*branch.limitations, "evidence reduced to the configured per-source cap"),
                }
                if branch.continuation:
                    # The adapter's cursor already skips the dropped items: re-aim it at what was kept.
                    update.update(has_more=True, continuation=trim_cursor(
                        branch.continuation, source=source, previous=cursor, kept=kept, dropped=dropped))
                branch = branch.model_copy(update=update)
            if id_base:
                prefix = "N" if source == "news" else "S"
                branch = branch.model_copy(update={"evidence": tuple(
                    item.model_copy(update={"id": f"{prefix}-{id_base + index:03d}"})
                    for index, item in enumerate(branch.evidence, start=1))})
            config = self._config()
            source_count = 2 if context.mode == ChatMode.HYBRID else 1
            source_char_budget = max(1, config.max_evidence_tokens * 4 // source_count)
            per_item_chars = max(1, source_char_budget // max(1, len(branch.evidence)))
            bounded_evidence = tuple(
                item if len(item.text) <= per_item_chars else item.model_copy(update={"text": item.text[:per_item_chars]})
                for item in branch.evidence
            )
            if bounded_evidence != branch.evidence:
                branch = branch.model_copy(update={"evidence": bounded_evidence})
        except BudgetExceeded:
            branch = BranchResult(source=source, status=BranchStatus.BUDGET_EXHAUSTED, limitations=("retrieval budget exhausted",),
                                  **resume("budget"))
        except asyncio.TimeoutError:
            branch = BranchResult(source=source, status=BranchStatus.BUDGET_EXHAUSTED, limitations=("retrieval deadline exceeded",),
                                  **resume("timeout"))
        except Exception as exc:  # noqa: BLE001
            logger.info("Unified %s retrieval branch failed: %s", source, type(exc).__name__)
            branch = BranchResult(source=source, status=BranchStatus.DEPENDENCY_ERROR, limitations=("source retrieval unavailable",),
                                  **resume("error"))

        scope = context.scope

        def scoped(candidate: BranchResult) -> tuple[BranchResult, dict[str, Any]]:
            precision_counts = {
                "unknown_time": sum(1 for item in candidate.evidence if item.timestamp_precision.value == "unknown" or item.published_at is None),
                "estimated_time": sum(1 for item in candidate.evidence if item.timestamp_precision.value == "estimated"),
                "day_precision_time": sum(1 for item in candidate.evidence if item.timestamp_precision.value == "day"),
                "verified_time": sum(1 for item in candidate.evidence if item.timestamp_precision.value == "verified" and item.published_at is not None),
            }
            metrics = dict(candidate.metrics)
            for key, count in precision_counts.items():
                metrics[key] = max(int(metrics.get(key, 0) or 0), count)
            candidate = candidate.model_copy(update={"metrics": metrics})
            report = evaluate_coverage(
                source_plan, candidate,
                scope if scope.start_utc is not None or scope.end_utc is not None else None,
            )
            data = report.to_dict()
            usable_ids = set(report.usable_evidence_ids)
            filtered = tuple(item for item in candidate.evidence if item.id in usable_ids)
            time_filtered = len(filtered) != len(candidate.evidence)
            status = candidate.status
            if time_filtered and status in (BranchStatus.COMPLETE, BranchStatus.NO_HITS):
                status = BranchStatus.PARTIAL
            data["reported_branch_status"] = status.value
            candidate = candidate.model_copy(update={
                "evidence": filtered,
                "status": status,
                "covered_subqueries": report.covered_subquery_ids,
                "limitations": tuple(dict.fromkeys((*candidate.limitations, *report.limitations))),
            })
            return candidate, data

        branch, coverage_data = scoped(branch)

        # Deterministically retry only uncovered planned queries, before this
        # branch's reasoner starts. Each adapter invocation consumes the shared
        # per-source attempt budget; time and authorization remain unchanged.
        deterministic_retry_limit = 1 if context.mode == ChatMode.HYBRID else 2
        if static or callable(getattr(self.stages.repairer, "assess_retrieval", None)):
            deterministic_retry_limit = 0  # Spend retries on agent-generated alternatives, not repeated searches.
        for _ in range(deterministic_retry_limit):
            missing_ids = tuple(coverage_data.get("missing_subquery_ids", ()))
            if branch.status in (BranchStatus.DEPENDENCY_ERROR, BranchStatus.BUDGET_EXHAUSTED):
                targeted_queries = source_plan.subqueries
            elif missing_ids:
                targeted_queries = tuple(q for q in source_plan.subqueries if q.id in missing_ids)
            else:
                break
            if (
                branch.status == BranchStatus.NO_HITS
                and len(source_plan.subqueries) == 1
                and tuple(targeted_queries) == tuple(source_plan.subqueries)
            ):
                # Repeating the identical single-query no-hit search adds no
                # coverage; leave the shared Hybrid semantic-repair slot free.
                break
            try:
                targeted_plan = source_plan.model_copy(update={"subqueries": targeted_queries})
                budget.reserve_retrieval_attempt(source)
                with span(f"retrieval_retry.{source}", {"source": source}, kind="RETRIEVER") as retry_span:
                    set_io(retry_span, input=_plan_queries(targeted_plan))
                    retry_raw = await asyncio.wait_for(
                        _invoke(
                            self.stages.adapters[source], ("retrieve",),
                            context=context, plan=targeted_plan, budget=budget,
                        ),
                        timeout=max(0.05, budget.remaining_seconds - budget.reserve_seconds),
                    )
                    _trace_branch(retry_span, retry_raw)
                retry = retry_raw if isinstance(retry_raw, BranchResult) else BranchResult.model_validate(retry_raw)
                if retry.source != source:
                    raise ValueError("retry adapter returned a different source")
                # Coverage checks use the original complete plan; the retry
                # itself is constrained to the missing subset above.
                retry_for_merge = retry
                if len(retry.evidence) > self._config().max_evidence_per_source:
                    retry_for_merge = retry.model_copy(update={
                        "evidence": retry.evidence[:self._config().max_evidence_per_source],
                        "status": BranchStatus.PARTIAL,
                    })
                combined = self._merge_retry_branch(
                    branch, retry_for_merge, source, source_plan, context, self._config(),
                )
                branch, coverage_data = scoped(combined)
            except BudgetExceeded:
                branch = branch.model_copy(update={
                    "status": BranchStatus.PARTIAL if branch.evidence else BranchStatus.BUDGET_EXHAUSTED,
                    "limitations": tuple(dict.fromkeys((*branch.limitations, "targeted retrieval retry budget exhausted"))),
                })
                branch, coverage_data = scoped(branch)
                break
            except asyncio.TimeoutError:
                branch = branch.model_copy(update={
                    "status": BranchStatus.PARTIAL if branch.evidence else BranchStatus.BUDGET_EXHAUSTED,
                    "limitations": tuple(dict.fromkeys((*branch.limitations, "targeted retrieval retry deadline exceeded"))),
                })
                branch, coverage_data = scoped(branch)
                break
            except Exception as exc:  # noqa: BLE001 - preserve useful earlier evidence
                logger.info("Unified %s targeted retry failed: %s", source, type(exc).__name__)
                branch = branch.model_copy(update={
                    "status": BranchStatus.PARTIAL if branch.evidence else BranchStatus.DEPENDENCY_ERROR,
                    "limitations": tuple(dict.fromkeys((*branch.limitations, "targeted retrieval retry unavailable"))),
                })
                branch, coverage_data = scoped(branch)

        if not branch.evidence or branch.status in (BranchStatus.NO_HITS, BranchStatus.DEPENDENCY_ERROR, BranchStatus.BUDGET_EXHAUSTED):
            return source, branch, None, coverage_data
        return source, branch, None, coverage_data

    async def list_sessions(
        self, owner_id: str, *, allowed_modes: set[str], limit: int = 50
    ) -> list[dict[str, Any]]:
        try:
            rows = await self.repository.list_sessions(owner_id, allowed_modes, limit)
        except RepositoryUnavailable as exc:
            raise HTTPException(status_code=503, detail={"error": "unified_chat_persistence_unavailable"}) from exc
        return [_as_dict(row) for row in rows]

    async def history(self, owner_id: str, session_id: str, allowed_modes: set[str]) -> list[dict[str, Any]]:
        try:
            rows = await self.repository.get_history(owner_id, session_id, allowed_modes)
        except SessionNotFound as exc:
            raise HTTPException(status_code=404, detail={"error": "session_not_found"}) from exc
        except RepositoryUnavailable as exc:
            raise HTTPException(status_code=503, detail={"error": "unified_chat_persistence_unavailable"}) from exc
        result = []
        allowed_sources = {s for mode in allowed_modes for s in ({"news", "social"} if mode == "hybrid" else {mode})}
        for row in rows:
            data = strip_internal_state(_as_dict(row))
            citations = data.get("citations_json", data.get("citations", [])) or []
            if any(item.get("source") not in allowed_sources for item in citations):
                continue
            # Stored scores follow the current display setting (number or colour), like a new answer.
            citations = [{**item, "score": with_display(item.get("score"), str(item.get("source") or ""))}
                         if isinstance(item, dict) else item for item in citations]
            result.append({
                "turn_id": str(data["turn_id"]),
                "submitted_query": data["submitted_query"],
                "answer_markdown": data["answer_markdown"],
                "mode": data["mode"],
                "coverage": data.get("coverage_json", data.get("coverage", {})) or {},
                "citations": citations,
                "created_at": data["created_at"],
                "timings_ms": data.get("timings_ms") if isinstance(data.get("timings_ms"), dict) else {},
            })
        return result

    async def delete_session(self, owner_id: str, session_id: str) -> bool:
        try:
            return await self.repository.delete_session(owner_id, session_id)
        except RepositoryUnavailable as exc:
            raise HTTPException(status_code=503, detail={"error": "unified_chat_persistence_unavailable"}) from exc

    async def delete_turn(self, owner_id: str, session_id: str, turn_id: str) -> bool:
        try:
            return await self.repository.delete_turn(owner_id, session_id, turn_id)
        except RepositoryUnavailable as exc:
            raise HTTPException(status_code=503, detail={"error": "unified_chat_persistence_unavailable"}) from exc
