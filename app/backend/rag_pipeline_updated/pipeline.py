"""Top-level planner -> retrieval -> reasoning orchestration."""

from __future__ import annotations

from dataclasses import dataclass

from .conversation import ConversationMemory
from .contracts import QueryPlan
from .india_router import IndiaRelevanceAssessment, IndiaRelevanceRouter
from .memory_selector import CapsuleEmbedder, MemorySelection, select_from_memory
from .planner import QueryPlanner
from .reasoning import CitedAnswer, EvidenceReasoner
from .retrieval import EvidencePack, HybridRetrievalPipeline
from .query_resolver import QueryContextResolver, QueryResolution
from .time_context import TimeContext, call_with_time_context, resolve_request_time_context


@dataclass(frozen=True)
class RAGRun:
    plan: QueryPlan
    evidence: EvidencePack
    answer: CitedAnswer
    india_assessment: IndiaRelevanceAssessment | None = None
    query_resolution: QueryResolution | None = None
    memory_selection: MemorySelection | None = None
    # T66: the one request time every stage above ran under. Same object as
    # ``query_resolution.time_context`` and the source of ``plan.as_of``.
    time_context: TimeContext | None = None


class AgenticRAGPipeline:
    """A bounded pipeline with no autonomous retrieve-again loop."""

    def __init__(
        self,
        *,
        query_resolver: QueryContextResolver | None = None,
        india_router: IndiaRelevanceRouter | None = None,
        planner: QueryPlanner,
        retrieval: HybridRetrievalPipeline,
        reasoner: EvidenceReasoner,
        memory_embedder: CapsuleEmbedder | None = None,
        memory_selector_embedding_enabled: bool = True,
        planner_v3_enabled: bool = False,
        session_evidence_coordinator: object | None = None,
    ):
        self.query_resolver = query_resolver
        self.india_router = india_router
        self.planner = planner
        self.retrieval = retrieval
        self.reasoner = reasoner
        # Shared BGE-M3 embedder used for bounded in-memory capsule selection.
        # ``None`` is a valid, tested fail-open path (deterministic selection).
        self.memory_embedder = memory_embedder
        # T45: independent on/off switch, separate from memory_embedder being
        # set/None -- review #033 finding 1 found that nulling memory_embedder
        # alone doesn't work for run_rag_timed's duck-typed resolution (it
        # falls back to retrieval.embedder), so this flag is the one thing
        # both call sites (this class's own run() and app_support.py's
        # run_rag_timed) must consult directly.
        self.memory_selector_embedding_enabled = memory_selector_embedding_enabled
        # T49: which planner ``planner`` actually is (planner.QueryPlanner vs
        # rag_pipeline_updated.planner_v3.CompactQueryPlanner) is a
        # construction-time decision app_support.build_pipeline_from_config
        # already makes from config.planner_v3_enabled -- this flag just
        # carries that same fact onto the pipeline object so app_support.
        # run_rag_timed can recompute plan_profile (via planner_profile.
        # determine_plan_profile) without importing/isinstance-checking
        # CompactQueryPlanner, and without QueryPlan itself carrying a
        # profile field (contracts.py stays untouched; see planner_v3.py's
        # bind_application_owned_fields docstring, review #041 finding 2).
        self.planner_v3_enabled = planner_v3_enabled
        # T57: not consumed by this class's own run() (production traffic
        # goes through app_support.run_rag_timed, which duck-types this
        # attribute via getattr -- see _PipelineLike's own comment on why
        # optional pipeline attributes are read that way rather than added
        # to the Protocol). Stored here only so build_pipeline_from_config
        # has one place to attach it.
        self.session_evidence_coordinator = session_evidence_coordinator

    def run(
        self,
        query: str,
        *,
        as_of: str | None = None,
        memory: ConversationMemory | object | None = None,
        time_context: TimeContext | None = None,
    ) -> RAGRun:
        """Run one turn under exactly one request time.

        T66: this is one of the two ingress points (the other is
        ``app_support.run_rag_timed``, which production traffic uses) allowed
        to capture a clock reading. ``time_context`` wins when supplied,
        otherwise a legacy ``as_of`` is lifted into a context, otherwise the
        system clock is read **once** here -- the stages below never read one
        again, so a turn can no longer straddle midnight between the India
        router and the planner. ``call_with_time_context`` passes the context
        only to collaborators whose signature declares it, keeping every
        pre-T66 offline double working untouched.
        """
        context = resolve_request_time_context(time_context=time_context, as_of=as_of)
        embedder = self.memory_embedder if self.memory_selector_embedding_enabled else None
        selection = select_from_memory(query, memory, embedder=embedder) if memory is not None else MemorySelection.empty(query)
        resolution = (
            call_with_time_context(self.query_resolver.resolve, query, time_context=context, capsules=selection.capsules)
            if self.query_resolver
            else QueryResolution.passthrough(query, time_context=context)
        )
        standalone = resolution.standalone_query
        assessment = (
            call_with_time_context(self.india_router.assess, standalone, time_context=context, as_of=context.as_of)
            if self.india_router
            else None
        )
        plan = call_with_time_context(
            self.planner.plan, standalone, time_context=context, as_of=context.as_of, india_assessment=assessment,
        )
        evidence = self.retrieval.retrieve(plan)
        answer = self.reasoner.answer(evidence)
        return RAGRun(
            plan=plan, evidence=evidence, answer=answer, india_assessment=assessment,
            query_resolution=resolution, memory_selection=selection, time_context=context,
        )
