"""News source adapter: validated unified plans to low-level News retrieval."""

from __future__ import annotations

import asyncio
import copy
import logging
import re
import threading
from dataclasses import replace
from datetime import date, datetime, timezone
from typing import Any, Callable, Collection, Sequence

from ..budgets import BudgetExceeded, RequestBudget
from ..contracts import (
    BranchResult,
    BranchStatus,
    EvidenceItem,
    RequestContext,
    SourcePlan,
    TimestampPrecision,
)
from ..pagination import MAX_EXCLUDED_IDS, decode_cursor, exclude_cursor
from ..scheduler import BoundedIOScheduler, get_default_scheduler
from .satp import (
    SATP_NATIVE_TABLE, fetch_satp, is_satp_native, satp_event_time, satp_index, satp_title, search_satp,
)

logger = logging.getLogger(__name__)

NEWS_MAX_EVIDENCE = 20
NEWS_MAX_RAW_CANDIDATES = 600
NEWS_MAX_OPENSEARCH_TIMEOUT_S = 60.0
NEWS_MAX_EMBEDDING_TIMEOUT_S = 10.0
NEWS_MAX_RERANK_TIMEOUT_S = 15.0
_SAFE_ID = re.compile(r"^[A-Za-z0-9_.\-]{1,200}$")
TRUSTED_NEWS_TABLE = "scraped_articles_trusted"


def _with_timeout(client: Any, timeout_cap: float,
                  owned_sessions: list[Any] | None = None) -> Any:
    """Return a per-request client copy with a tightened immutable config."""
    config = getattr(client, "config", None)
    if config is None or not hasattr(config, "timeout_s"):
        return copy.copy(client)
    clone = copy.copy(client)
    clone.config = replace(config, timeout_s=min(float(config.timeout_s), timeout_cap))
    if hasattr(client, "session"):
        import requests

        clone.session = requests.Session()
        if owned_sessions is not None:
            owned_sessions.append(clone.session)
    if hasattr(client, "_local") and getattr(client, "_injected_session", None) is None:
        clone._local = threading.local()
    return clone


def _request_retrieval(pipeline: Any, *, max_evidence: int, subquery_count: int) -> Any:
    """Clone the retrieval boundary and its HTTP clients; never mutate globals."""
    from rag_pipeline_updated.retrieval import HybridRetrievalPipeline

    live = pipeline.retrieval
    # The retrieval pipeline can ask for BM25, vector, trusted, and (for a
    # policy window) paired fallback lanes. Divide the existing per-channel
    # knobs so the worst-case raw request fan-out stays within 600 candidates.
    per_channel_cap = max(1, NEWS_MAX_RAW_CANDIDATES // (6 * max(1, subquery_count)))
    config = replace(
        live.config,
        recency_policy_enabled=True,
        max_articles_total=min(live.config.max_articles_total, max_evidence),
        per_subquery_k=min(max_evidence, per_channel_cap, live.config.rerank_pool_k),
        bm25_k=min(live.config.bm25_k, per_channel_cap),
        vector_k=min(live.config.vector_k, per_channel_cap),
        trusted_max_hits=min(live.config.trusted_max_hits, per_channel_cap),
        reranker_workers=1,
        trusted_timeout_s=min(float(live.config.trusted_timeout_s), NEWS_MAX_OPENSEARCH_TIMEOUT_S),
    )
    owned_sessions: list[Any] = []
    backend = _with_timeout(live.backend, NEWS_MAX_OPENSEARCH_TIMEOUT_S, owned_sessions)
    embedder = _with_timeout(live.embedder, NEWS_MAX_EMBEDDING_TIMEOUT_S, owned_sessions)
    reranker = (
        _with_timeout(live.reranker, NEWS_MAX_RERANK_TIMEOUT_S, owned_sessions)
        if live.reranker is not None else None
    )
    retrieval = HybridRetrievalPipeline(
        embedder=embedder,
        backend=backend,
        reranker=reranker,
        config=config,
        profile=live.profile,
    )
    retrieval._unified_owned_sessions = tuple(owned_sessions)
    retrieval._unified_owns_reranker_local = bool(
        reranker is not None and hasattr(reranker, "_local")
        and getattr(reranker, "_injected_session", None) is None
    )
    return retrieval


def _native_query_plan(source_plan: SourcePlan, context: RequestContext,
                       recent_window_days: int = 90) -> Any:
    """Build the existing News retrieval plan without invoking its LLM planner."""
    from rag_pipeline_updated.contracts import (
        AnalysisBranch,
        CentralScenario,
        IndiaRelevance,
        QueryPlan,
        Subquery,
    )
    from rag_pipeline_updated.time_context import TimeContext
    from rag_pipeline_updated.temporal_intent import (
        MODE_DEFAULT_RECENT,
        MODE_EXPLICIT_RANGE,
        MODE_LATEST,
        MODE_RELATIVE_WINDOW,
        POLICY_MODES,
        TEMPORAL_MODES,
        TemporalIntent,
        TemporalPlanIntent,
        parse_temporal_intent,
    )

    if context.scope.as_of != context.as_of:
        raise ValueError("RequestContext.as_of must equal TimeScope.as_of")
    time_context = TimeContext(context.as_of, source="injected")
    # Parse the resolved standalone question, not a raw follow-up such as
    # "what about social?"; the result is used only for unbounded scopes.
    question = context.question
    parsed_intent = parse_temporal_intent(
        question,
        time_context=time_context,
        default_window_days=recent_window_days,
    )
    mode = context.scope.mode if context.scope.mode in TEMPORAL_MODES else parsed_intent.mode
    if context.scope.strict and mode in POLICY_MODES:
        mode = MODE_RELATIVE_WINDOW if context.scope.start_utc or context.scope.end_utc else MODE_EXPLICIT_RANGE
    elif not context.scope.strict and mode not in POLICY_MODES:
        mode = MODE_LATEST if (context.scope.start_utc or context.scope.end_utc) else parsed_intent.mode

    if not context.scope.strict and not (context.scope.start_utc or context.scope.end_utc):
        # Preserve deterministic News latest/default policy windows when the
        # shared scope intentionally leaves the window unspecified.
        intent = parsed_intent
    else:
        # TemporalIntent's strict-scope representation requires two calendar
        # bounds. For one-sided TimeScopes, use a safe broad sentinel on the
        # missing side as a candidate prefilter, then enforce the exact
        # half-open interval against verified timestamps in the adapter.
        start_bound = context.scope.start_utc
        end_bound = context.scope.end_utc
        if context.scope.strict:
            # Unified scopes are half-open and cannot extend beyond their
            # request's frozen clock. A one-sided "since" scope therefore
            # ends at as_of, not date.max (whose native inclusive-date filter
            # would overflow while adding one day).
            start_bound = start_bound or datetime.min.replace(tzinfo=timezone.utc)
            end_bound = end_bound or context.as_of
        start_date = start_bound.date() if start_bound else date.min
        # An open end is "through the request instant" for every scope, not only
        # strict ones: date.max overflows when the native filter adds one day
        # (live 2026-10-07: every non-strict "latest" request failed with OverflowError).
        end_bound = end_bound or context.as_of
        end_date = end_bound.date()
        timestamp_precision = bool(context.scope.strict and start_bound and end_bound)
        intent = TemporalIntent(
            mode=mode,
            start_date=start_date,
            end_date=end_date,
            expressions=(context.scope.mode,),
            as_of=time_context.as_of,
            precision="timestamp" if timestamp_precision else "date",
            start_at=start_bound if timestamp_precision else None,
            end_at=end_bound if timestamp_precision else None,
        )
    subqueries = tuple(
        Subquery(
            id=query.id,
            question=query.semantic_query,
            semantic_query=query.semantic_query,
            keyword_query=query.keyword_query,
            entities_and_aliases=query.entities,
            date_range=(
                f"{context.scope.start_utc.isoformat()}..{context.scope.end_utc.isoformat()}"
                if context.scope.start_utc and context.scope.end_utc
                else context.scope.mode
            ),
            # Unified strict scope is applied below against verified source
            # timestamps. This legacy filter slot is deliberately not trusted
            # to represent exact half-open bounds.
            metadata_filters={},
            priority="HIGH",
            dependencies=(),
            purpose="unified source retrieval",
            expected_evidence=source_plan.coverage_goals,
            relevance_to_original_query=question,
        )
        for query in source_plan.subqueries
    )
    return QueryPlan(
        original_query=question,
        normalized_query="; ".join(query.semantic_query for query in source_plan.subqueries),
        as_of=time_context.as_of,
        query_type=("unified_news",),
        interpreted_objective={"source": "news"},
        ambiguities=(),
        time_scope=context.scope.model_dump(mode="json"),
        principal_actors=(),
        secondary_actors=(),
        lens_allocation=(),
        india_relevance=IndiaRelevance(
            level=0,
            reason="Unified plan supplies the India-relevance assessment.",
            treatment="weight_only",
        ),
        central_scenario=CentralScenario(
            core_event_or_relationship=question,
            direct_effects=(), reciprocal_effects=(), key_mechanisms=(), uncertainties=(),
        ),
        analysis_branches=(AnalysisBranch("news", "HIGH", subqueries),),
        scenario_matrix=(),
        critical_facts_to_establish=source_plan.coverage_goals,
        competing_interpretations_to_test=(),
        future_indicators=(),
        suggested_retrieval_order=tuple(query.id for query in subqueries),
        temporal_intent=TemporalPlanIntent(
            query_intent=intent,
            subquery_intents={query.id: intent for query in subqueries},
            branch_intents={"news": intent},
        ),
    )


def _parse_published_at(hit: Any) -> tuple[datetime | None, TimestampPrecision]:
    verified = hit.verified_published_at
    raw = hit.source.get("published_at")
    if isinstance(raw, datetime):
        raw_text = raw.isoformat()
    elif isinstance(raw, str):
        raw_text = raw.strip()
    else:
        raw_text = ""
    if not raw_text:
        return verified, TimestampPrecision.UNKNOWN if verified is None else TimestampPrecision.VERIFIED
    date_only = len(raw_text) == 10 and raw_text[4:5] == "-" and raw_text[7:8] == "-"
    if date_only:
        return verified, TimestampPrecision.DAY
    if verified is not None:
        return verified, TimestampPrecision.VERIFIED
    try:
        parsed = datetime.fromisoformat(raw_text.replace("Z", "+00:00"))
    except ValueError:
        return None, TimestampPrecision.UNKNOWN
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None, TimestampPrecision.UNKNOWN
    return parsed, TimestampPrecision.ESTIMATED


def _safe_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    return candidate if candidate.startswith(("https://", "http://")) else None


def _strict_timestamp_in_scope(context: RequestContext, timestamp: datetime | None) -> bool:
    if timestamp is None or not context.scope.contains(timestamp):
        return False
    # A strict open upper bound means "through the request instant", never
    # future evidence. Preserve TimeScope's exclusive-end convention.
    if context.scope.strict and context.scope.end_utc is None:
        return timestamp.astimezone(timezone.utc) < context.as_of
    return True


def _news_item(index: int, hit: Any, subquery_id: str, timestamp: datetime | None,
               precision: TimestampPrecision, relevance: float | None = None) -> EvidenceItem:
    return EvidenceItem(
        id=f"N-{index:03d}",
        source="news",
        native_id=f"{hit.source_table}:{hit.article_id}",
        title=hit.heading[:1000],
        url=_safe_url(hit.sourceurl),
        text=hit.chunk_text[:12000],
        published_at=timestamp,
        timestamp_precision=precision,
        subquery_id=subquery_id,
        metadata={
            "source_table": hit.source_table,
            "source_domain": hit.source_domain,
            "content_hash": hit.content_hash,
            # Scoring inputs for the citation's score (citations.py): the reranker probability for this
            # article (None when the reranker was unavailable) and whether it came from a trusted source.
            "relevance": relevance,
            "trusted": hit.source_table == TRUSTED_NEWS_TABLE,
        },
    )


def _satp_item(index: int, hit: dict[str, Any]) -> EvidenceItem:
    source = hit["source"]
    return EvidenceItem(
        id=f"N-{index:03d}",
        source="news",
        native_id=f"{SATP_NATIVE_TABLE}:{hit['doc_id']}",
        title=satp_title(source)[:1000],
        url=_safe_url(source.get("url")),
        text=str(source.get("content") or source.get("title") or "")[:12000],
        published_at=hit.get("published_at"),
        timestamp_precision=hit.get("precision", TimestampPrecision.UNKNOWN),
        subquery_id=hit["subquery_id"],
        metadata={
            "source_table": source.get("source_table"),
            "source_domain": source.get("source_domain") or "www.satp.org",
            "content_hash": source.get("content_hash"),
            "relevance": hit.get("score"),
            "trusted": True,
        },
    )


def _renumber(items: Sequence[EvidenceItem]) -> tuple[EvidenceItem, ...]:
    return tuple(item.model_copy(update={"id": f"N-{index:03d}"}) for index, item in enumerate(items, 1))


def _evidence_from_pack(pack: Any, source_plan: SourcePlan, context: RequestContext,
                        max_evidence: int, exclude: Collection[str] = (),
                        stats: dict[str, int] | None = None) -> tuple[tuple[EvidenceItem, ...], int, int]:
    """Select evidence; ``exclude`` holds native ids ("table:article") already returned on earlier pages.

    ``stats`` (optional out-param) receives ``articles`` (distinct articles in the pack) and
    ``available`` (admissible, not-excluded articles before the per-page cap).
    """
    allowed_subqueries = {query.id for query in source_plan.subqueries}
    chunks = list(pack.chunks)
    candidate_hits = {candidate.hit.doc_id: candidate.hit for candidate in pack.seeds}
    relevance: dict[str, float] = {}
    for candidate in pack.seeds:
        score = getattr(candidate, "rerank_score", None)
        if isinstance(score, (int, float)) and not isinstance(score, bool):
            relevance[candidate.hit.doc_id] = max(float(score), relevance.get(candidate.hit.doc_id, float("-inf")))
    seen_articles: set[tuple[str, str]] = set()
    selected: list[tuple[Any, str, datetime | None, TimestampPrecision]] = []
    excluded_ids: set[str] = set()
    all_articles: set[tuple[str, str]] = set()

    for chunk in chunks:
        hit = chunk.hit
        native_id = (str(hit.source_table), str(hit.article_id))
        all_articles.add(native_id)
        if f"{native_id[0]}:{native_id[1]}" in exclude:
            continue
        timestamp, precision = _parse_published_at(hit)
        if context.scope.strict and not context.scope.admits(timestamp, precision):
            excluded_ids.add(hit.doc_id)
            continue
        if native_id in seen_articles:
            continue
        seen_articles.add(native_id)
        subquery_id = next((sid for sid in chunk.subquery_ids if sid in allowed_subqueries), None)
        selected.append((hit, subquery_id or source_plan.subqueries[0].id, timestamp, precision))

    # Interleave subqueries so a long first result list cannot consume the full
    # evidence budget before later validated queries receive a representative.
    by_subquery = {query.id: [] for query in source_plan.subqueries}
    for item in selected:
        by_subquery[item[1]].append(item)
    balanced: list[tuple[Any, str, datetime | None, TimestampPrecision]] = []
    while len(balanced) < max_evidence:
        made_progress = False
        for query in source_plan.subqueries:
            bucket = by_subquery[query.id]
            if bucket and len(balanced) < max_evidence:
                balanced.append(bucket.pop(0))
                made_progress = True
        if not made_progress:
            break

    if stats is not None:
        stats.update(articles=len(all_articles), available=len(selected))
    evidence = [
        _news_item(index, hit, subquery_id, timestamp, precision, relevance.get(hit.doc_id))
        for index, (hit, subquery_id, timestamp, precision) in enumerate(balanced, start=1)
    ]
    return tuple(evidence), len(candidate_hits), len(excluded_ids)


def _recency_metrics(pack: Any) -> tuple[dict[str, float | int | str | bool], tuple[str, ...]]:
    from rag_pipeline_updated.recency import required_recency_limitations

    outcome = pack.recency_outcome
    metrics: dict[str, float | int | str | bool] = {}
    limitations: list[str] = []
    for name, value in vars(pack.metrics).items():
        if isinstance(value, (int, float, str, bool)):
            metrics[f"news_{name}"] = value
    if outcome is not None:
        for name, value in outcome.to_dict().items():
            if isinstance(value, (int, float, str, bool)):
                metrics[f"recency_{name}"] = value
        limitations.extend(required_recency_limitations(outcome))
    return metrics, tuple(dict.fromkeys(limitations))


class NewsAdapter:
    """Bounded adapter over ``pipeline.retrieval.retrieve(plan)`` only."""

    def __init__(self, *, pipeline_getter: Callable[[], Any] | None = None,
                 scheduler: BoundedIOScheduler | None = None,
                 max_evidence: int = NEWS_MAX_EVIDENCE,
                 recent_window_days: int = 90) -> None:
        self._pipeline_getter = pipeline_getter
        self._scheduler = scheduler or get_default_scheduler()
        self._max_evidence = max(1, min(int(max_evidence), NEWS_MAX_EVIDENCE))
        self._recent_window_days = max(1, int(recent_window_days))

    def _pipeline(self) -> Any:
        if self._pipeline_getter is None:
            from news_backend.services.pipeline_service import pipeline_holder

            return pipeline_holder.get()
        return self._pipeline_getter()

    async def retrieve(self, plan: SourcePlan, context: RequestContext,
                       budget: RequestBudget, cursor: str | None = None) -> BranchResult:
        """Retrieve one page. ``cursor`` is the ``continuation`` of this branch's previous page (opaque;
        omitted/invalid -> first page). The page excludes the cursor's native ids and widens the
        retrieval rank window by their count, so consecutive pages never repeat an article."""
        if plan.source != "news":
            raise ValueError("NewsAdapter requires a News SourcePlan")
        page = decode_cursor(cursor, source="news", kind="exclude")
        excluded = frozenset(page.ids) if page else frozenset()
        offset = page.offset if page else 0
        window = self._max_evidence + len(excluded)

        def resume(reason: str, status: BranchStatus, limitation: str, **extra: Any) -> BranchResult:
            # Nothing new was read: hand back the incoming cursor (or a fresh empty one) so the branch can resume.
            return BranchResult(
                source="news", status=status, limitations=(limitation,),
                incomplete_reason=reason, continuation=cursor if page else exclude_cursor("news", (), 0), **extra)

        try:
            budget.ensure_time()
        except BudgetExceeded:
            return resume("budget", BranchStatus.BUDGET_EXHAUSTED, "news_retrieval_budget_exhausted")

        def retrieve_pack() -> Any:
            pipeline = self._pipeline()
            retrieval = _request_retrieval(
                pipeline, max_evidence=window,
                subquery_count=len(plan.subqueries),
            )
            try:
                return retrieval.retrieve(_native_query_plan(plan, context, self._recent_window_days))
            finally:
                reranker = getattr(retrieval, "reranker", None)
                local_session = getattr(getattr(reranker, "_local", None), "session", None)
                sessions = list(getattr(retrieval, "_unified_owned_sessions", ()))
                if getattr(retrieval, "_unified_owns_reranker_local", False):
                    sessions.append(local_session)
                for session in dict.fromkeys(s for s in sessions if s is not None):
                    close = getattr(session, "close", None)
                    if callable(close):
                        try:
                            close()
                        except Exception:  # noqa: BLE001 - cleanup cannot mask retrieval result
                            logger.debug("Could not close request-local News HTTP session")

        index = satp_index()

        def retrieve_satp() -> list[dict[str, Any]]:
            pipeline = self._pipeline()
            live = pipeline.retrieval
            owned: list[Any] = []
            backend = _with_timeout(live.backend, NEWS_MAX_OPENSEARCH_TIMEOUT_S, owned)
            embedder = _with_timeout(live.embedder, NEWS_MAX_EMBEDDING_TIMEOUT_S, owned)
            reranker = (_with_timeout(live.reranker, NEWS_MAX_RERANK_TIMEOUT_S, owned)
                        if live.reranker is not None else None)
            try:
                return search_satp(backend, embedder, reranker, plan, context, index=index, exclude=excluded)
            finally:
                local = getattr(getattr(reranker, "_local", None), "session", None)
                for session in dict.fromkeys(s for s in (*owned, local) if s is not None):
                    try:
                        session.close()
                    except Exception:  # noqa: BLE001 - cleanup cannot mask retrieval result
                        logger.debug("Could not close request-local SATP HTTP session")

        timeout = max(0.0, budget.remaining_seconds - budget.reserve_seconds)
        try:
            news_task = self._scheduler.run_leaf(str(context.request_id), retrieve_pack, timeout_s=timeout)
            if index is None:
                pack, satp_hits = await news_task, []
            else:
                pack, satp_hits = await asyncio.gather(
                    news_task,
                    self._scheduler.run_leaf(str(context.request_id), retrieve_satp, timeout_s=timeout),
                    return_exceptions=True,
                )
                if isinstance(pack, BaseException):
                    raise pack
            satp_failed = isinstance(satp_hits, BaseException)
            if satp_failed:
                # Name the underlying error too (ExternalServiceError wraps timeouts, HTTP errors, reranker
                # failures alike); messages carry paths and status codes only, never request content.
                cause = satp_hits.__cause__
                logger.warning("Unified SATP retrieval failed (%s: %s; cause %s: %s)", type(satp_hits).__name__,
                               str(satp_hits)[:200], type(cause).__name__ if cause else "-", str(cause)[:200] if cause else "-")
                satp_hits = []
            stats: dict[str, int] = {}
            evidence, candidates, excluded_scope = _evidence_from_pack(
                pack, plan, context, self._max_evidence, excluded, stats
            )
            evidence = _renumber((*evidence, *(_satp_item(1, hit) for hit in satp_hits)))
            metrics, recency_limitations = _recency_metrics(pack)
            metrics.update({
                "candidate_count": candidates,
                "evidence_count": len(evidence),
                "satp_evidence_count": len(satp_hits),
                # Not a user-facing limitation (Keshav, 2026-10-27): a failed SATP lane is only logged and
                # recorded here; the answer is built from the News results alone.
                "satp_failed": satp_failed,
                "strict_scope_excluded": excluded_scope,
                "retrieval_total_s": float(getattr(pack.metrics, "total_s", 0.0)),
            })
            limitations = list(context.scope.limitations) + list(recency_limitations)
            if excluded_scope:
                limitations.append(
                    f"{excluded_scope} News candidate(s) lacked a verified publication timestamp in the requested scope."
                )
            limitations.extend(str(item) for item in pack.degradations)
            if not evidence:
                status = (
                    BranchStatus.DEPENDENCY_ERROR
                    if pack.degradations and not candidates
                    else BranchStatus.PARTIAL if excluded_scope else BranchStatus.NO_HITS
                )
            elif pack.degradations or excluded_scope:
                status = BranchStatus.PARTIAL
            else:
                status = BranchStatus.COMPLETE
            covered = tuple(dict.fromkeys(item.subquery_id for item in evidence))
            # More exists when admissible candidates were left over the page cap, or the retrieval window
            # itself was full (the pipeline stopped at its own cap, so deeper ranks may hold more).
            over_cap = stats.get("available", 0) > len(evidence)
            has_more = bool(evidence) and (over_cap or stats.get("articles", 0) >= window)
            reason = "cap" if over_cap else "error" if pack.degradations else None
            next_ids = (*page.ids, *(item.native_id for item in evidence)) if page else tuple(
                item.native_id for item in evidence)
            continuation = None
            if has_more or reason:
                continuation = exclude_cursor("news", next_ids[-MAX_EXCLUDED_IDS:], offset + len(evidence))
            return BranchResult(
                source="news", status=status, evidence=evidence,
                limitations=tuple(dict.fromkeys(limitations)),
                covered_subqueries=covered, metrics=metrics,
                has_more=has_more, continuation=continuation, incomplete_reason=reason,
            )
        except (asyncio.TimeoutError, TimeoutError):
            return resume("timeout", BranchStatus.BUDGET_EXHAUSTED, "news_retrieval_deadline_reached", metrics={})
        except Exception as exc:  # noqa: BLE001 - typed, non-sensitive branch failure
            logger.warning("Unified News retrieval failed (%s)", type(exc).__name__)
            return resume("error", BranchStatus.DEPENDENCY_ERROR, "news_retrieval_dependency_error",
                          metrics={"error_type": type(exc).__name__})

    async def fetch_items(self, ids: Sequence[str], context: RequestContext, budget: RequestBudget | None = None,
                          *, allowed_tables: Collection[str] | None = None,
                          subquery_id: str = "refetch") -> list[EvidenceItem]:
        """Re-read previously returned articles by native id ("table:article_id"); no search is run.

        The caller must already have checked the News entitlement for the current user (as the service
        does before any News stage). Ids outside ``allowed_tables`` (when given), malformed ids and ids a
        strict ``context.scope`` does not admit are dropped. Works at article-grain indexes (doc id is
        "table-article_id"); at chunk grain the lookup finds nothing and returns []. Order follows ``ids``.
        """
        wanted: dict[str, tuple[str, str]] = {}
        satp_wanted: list[str] = []
        order: list[str] = []          # doc ids ("table-article") and SATP native ids, in request order
        index = satp_index()
        for native in ids:
            table, _, article = str(native).partition(":")
            if allowed_tables is not None and table not in allowed_tables:
                continue
            if is_satp_native(native):
                if index is not None and native not in satp_wanted:
                    satp_wanted.append(native)
                    order.append(native)
                continue
            if not _SAFE_ID.match(table) or not _SAFE_ID.match(article):
                continue
            if f"{table}-{article}" not in wanted:
                wanted[f"{table}-{article}"] = (table, article)
                order.append(f"{table}-{article}")
        if not order:
            return []
        timeout = 30.0 if budget is None else max(0.0, budget.remaining_seconds - budget.reserve_seconds)

        def load() -> tuple[list[Any], dict[str, Any]]:
            live = self._pipeline().retrieval
            owned: list[Any] = []
            backend = _with_timeout(live.backend, NEWS_MAX_OPENSEARCH_TIMEOUT_S, owned)
            try:
                article_grain = getattr(getattr(live, "profile", None), "grain", "article") == "article"
                hits = list(backend.mget_chunks(list(wanted))) if wanted and article_grain else []
                docs = fetch_satp(backend, index, [n.partition(":")[2] for n in satp_wanted]) if satp_wanted else {}
                return hits, docs
            finally:
                for session in owned:
                    try:
                        session.close()
                    except Exception:  # noqa: BLE001
                        logger.debug("Could not close request-local News HTTP session")

        hits, satp_docs = await self._scheduler.run_leaf(str(context.request_id), load, timeout_s=timeout)
        by_doc = {hit.doc_id: hit for hit in hits if hit.doc_id in wanted}
        items: list[EvidenceItem] = []
        for key in order:
            if key in satp_wanted:
                doc_id = key.partition(":")[2]
                source = satp_docs.get(doc_id)
                if source is None:
                    continue
                timestamp, precision = satp_event_time(source)
                if context.scope.strict and not context.scope.admits(timestamp, precision):
                    continue
                items.append(_satp_item(len(items) + 1, {"doc_id": doc_id, "source": source, "score": None,
                                                         "subquery_id": subquery_id, "published_at": timestamp,
                                                         "precision": precision}))
                continue
            hit = by_doc.get(key)
            if hit is None:
                continue
            timestamp, precision = _parse_published_at(hit)
            if context.scope.strict and not context.scope.admits(timestamp, precision):
                continue
            items.append(_news_item(len(items) + 1, hit, subquery_id, timestamp, precision))
        return items
