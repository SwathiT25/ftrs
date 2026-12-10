"""End-to-end orchestration of the 2-agent pipeline.

    Scout -> [route] -> direct_answer / Analyst

Stage 1 (Scout) resolves conversation history into a self-contained
`resolved_query`, decides the route, and - unless the query is pure chit-chat -
calls whichever search tools it needs, all in one turn, dispatched concurrently
(tool_dispatch.py). The retrieval chain underneath (embed -> hybrid search -> RRF
-> evidence pack) is unchanged from the previous 5-stage design; only the agent
layer above it was collapsed - see scout.py and analyst.py for what replaced
Researcher+Planner+Retrieval Agent and Synthesis+Verifier respectively.

route="chitchat" -> the static CONVERSATIONAL_REPLY, no further calls.
route="listing"  -> direct_answer.py formats a cited reply with no further calls.
route="analysis" -> the Analyst (Stage 2) writes a reasoned, evidence-bounded
                    answer in one call.

Round-trip depth is 1 for chit-chat, 1 for a listing, and 2 for an analytical
query (occasionally 3, if Scout's `begin` call is missing and needs its one
repair retry) - down from 3/3/5 in the previous design.
"""
import logging

from openinference.semconv.trace import OpenInferenceSpanKindValues
from yukta.instrumentation.tracer import safe_json_dumps, yukta_tracer

from social_media_service.modules.social.application import analyst, citation_check, scout
from social_media_service.modules.social.application.direct_answer import CONVERSATIONAL_REPLY, build_direct_answer
from social_media_service.modules.social.application.schemas import Begin, FinalAnswer
from social_media_service.modules.social.tools.analytics_tools import compute_growth_rate_pct, get_volume_trend
from social_media_service.platform.tracing import init_tracing

logger = logging.getLogger(__name__)

init_tracing()  # no-op if PHOENIX_ENABLED=false or the collector is unreachable

# Recognizably a leaked validation-retry artifact rather than real content. Kept
# from the previous design as a cheap backstop, per the consolidation plan's
# invariant to keep this post-processing regardless of what the LLM stages do.
_LEAK_MARKERS = ("schema", "valid string", "apologize", "previous response", "json object",
                 "validation", "must be a valid")


def _looks_like_leak(text: str | None) -> bool:
    if not text:
        return False
    lowered = text.lower()
    return any(marker in lowered for marker in _LEAK_MARKERS)


def _failure(stage: str, error: str, **extra) -> dict:
    logger.warning("pipeline failed at %s: %s", stage, error)
    return {"success": False, "stage": stage, "error": error, **extra}


def _effective_route(begin: Begin) -> tuple[str, bool]:
    """Escalates a low-confidence listing to analysis; reports whether it did.

    Same fail-open reasoning as scout.py's scope filter and its
    "fail open to search_all_platforms" fallback: when the call is uncertain,
    prefer the strictly more thorough path over silently skipping the Analyst.
    A bare listing is the one route that produces a user-facing answer with no
    reasoning applied at all, so an unsure listing is the expensive mistake.
    """
    if begin.route == "listing" and begin.route_confidence == "low":
        return "analysis", True
    return begin.route, False


def _build_volume_trend(begin: Begin, user_query: str) -> dict | None:
    """Always-on volume/trend enrichment, independent of the route Scout picked or
    of any search it ran. `get_volume_trend` is no longer model-visible at all
    (dropped from Scout's tool catalog - see scout.py's module docstring), so this
    is now its only caller. Best-effort: failure here must not fail the whole
    query, since this is enrichment, not the answer itself.
    """
    keyword_query = (begin.resolved_query or "").strip() or user_query
    try:
        payload = get_volume_trend(keyword_query=keyword_query,
                                    start_date=begin.start_date, end_date=begin.end_date)
    except Exception as e:  # noqa: BLE001 - enrichment, not critical path
        logger.warning("volume trend computation failed: %s", e)
        return None
    if payload.get("error") or not payload.get("daily_totals"):
        return None
    daily = payload["daily_totals"]
    return {
        "keyword_query": payload["keyword_query"],
        "total_matches": payload["total_matches"],
        "daily_totals": daily,
        "daily_bucket_count": payload.get("daily_bucket_count", len(daily)),
        "growth_rate_pct": compute_growth_rate_pct(daily),
        "by_platform_totals": {
            t: sum(r["count"] for r in rows) for t, rows in payload.get("by_platform", {}).items()
        },
    }


def answer_query(user_query: str, conversation_history: list[dict] | None = None) -> dict:
    """Runs the pipeline and returns a result dict. Thin wrapper around
    `_run_pipeline()` that opens ONE root span for the whole request, so Scout's
    call and (when it runs) the Analyst's call nest under one coherent trace
    instead of showing up as disconnected roots - same rationale as the previous
    5-stage design's version of this function. The same OTel-context-across-
    threads caveat that motivated `retrieval_agent.py`'s old `_run_parallel` now
    applies to Scout's concurrent tool dispatch (see `tool_dispatch.py`).
    """
    with yukta_tracer.start_span("answer_query", OpenInferenceSpanKindValues.CHAIN) as root_span:
        root_span.set_attribute("input.value", user_query)
        try:
            result = _run_pipeline(user_query, conversation_history)
        except Exception as e:  # noqa: BLE001 - record then propagate, never swallow
            yukta_tracer.record_exception(root_span, e)
            raise
        root_span.set_attribute("yukta.pipeline.success", bool(result.get("success")))
        root_span.set_attribute(
            "output.value",
            safe_json_dumps(result.get("answer") if result.get("success") else result.get("error")),
        )
        return result


def _run_pipeline(user_query: str, conversation_history: list[dict] | None = None) -> dict:
    """The actual pipeline body - see `answer_query()` for the tracing wrapper.

    On success: {"success": True, "answer", "citations", "route", "needs_analysis",
    "notable_quotes", "volume_trend", "run_stats", ...}. `needs_analysis` is kept
    for API/frontend compatibility (True iff route == "analysis"); `route` is the
    new, more precise field alongside it.
    On failure: {"success": False, "stage", "error", ...} - never a fabricated answer.

    `conversation_history`: [{"role": "user"|"assistant", "content": str}, ...],
    oldest first. This is SERVER-owned - api.py reads it from the Postgres-backed
    `app/session_store.py` (last 3 successful turns) and passes it in; the client
    no longer sends it. The agent layer itself stays stateless: it receives history
    as an argument and holds nothing between requests. Only Scout reads it (capped
    again to 4 turns / 400 chars inside Scout) to resolve follow-up references into
    a self-contained `resolved_query`, so everything downstream runs on text that
    already stands alone.
    """
    run_stats: dict = {}

    try:
        begin, subqueries, evidence_by_subquery, scout_stats = scout.run_scout(
            user_query, conversation_history=conversation_history,
        )
    except scout.ScoutBeginMissingError as e:
        return _failure("scout", str(e))
    except Exception as e:  # noqa: BLE001 - covers Begin validation failures and any
        # LLM-backend/retrieval-infrastructure failure inside Scout's one turn; unlike
        # the old design's split "llm_unavailable" vs "research"/"planning"/"retrieval"
        # stages, Scout's single call doesn't distinguish these - see scout.py.
        return _failure("scout", str(e))
    run_stats["scout"] = scout_stats
    effective_route, escalated = _effective_route(begin)
    logger.info("scout resolved route=%s (effective=%s) confidence=%s subqueries=%d query=%r",
                begin.route, effective_route, begin.route_confidence, len(subqueries),
                begin.resolved_query)
    if escalated:
        logger.info("orchestrator: escalated low-confidence listing route to analysis for query=%r",
                    begin.resolved_query)
    run_stats["routing"] = {
        "route": begin.route,
        "route_confidence": begin.route_confidence,
        "effective_route": effective_route,
        "escalated": escalated,
        "resolved_query": begin.resolved_query,
    }

    # Always computed once there's a real topic, independent of route or of
    # whether any search actually ran (e.g. still runs for a "listing" route).
    volume_trend = _build_volume_trend(begin, user_query)

    # Per-subquery retrieval notes (currently: an account name that didn't resolve).
    # Both answer-producing routes need these, because they are the only thing that
    # can explain an empty bucket as something other than an empty corpus.
    subquery_notes = scout_stats.get("subquery_notes") or {}

    if effective_route == "chitchat":
        return {
            "success": True, "answer": CONVERSATIONAL_REPLY, "citations": [],
            "route": "chitchat", "needs_analysis": False, "notable_quotes": [],
            "volume_trend": volume_trend, "run_stats": run_stats,
        }

    if effective_route == "listing":
        direct: FinalAnswer = build_direct_answer(
            subqueries, evidence_by_subquery, notes=subquery_notes)
        return {
            "success": True,
            "answer": citation_check.linkify_markers(direct.answer, direct.citations),
            "citations": [c.model_dump() for c in direct.citations],
            "route": "listing", "needs_analysis": False, "notable_quotes": [],
            "volume_trend": volume_trend, "run_stats": run_stats,
        }

    # route == "analysis"
    try:
        final: FinalAnswer = analyst.analyze(
            subqueries, evidence_by_subquery, notes=subquery_notes)
    except Exception as e:  # noqa: BLE001 - covers LLM-backend failures and contract
        # validation failures from the Analyst's run_structured call
        # `run_stats`, not a top-level "scout" key: api.py only forwards
        # result["run_stats"], so retrieval stats attached anywhere else were
        # computed and then dropped on exactly the failures that need them.
        return _failure("analysis", str(e), run_stats=run_stats)

    answer = citation_check.scrub_raw_citation_ids(final.answer, final.citations)
    if _looks_like_leak(answer) and not final.citations:
        # An uncited answer that also reads like retry chatter is not an answer.
        return _failure("analysis", "final answer looked like a leaked retry artifact",
                         run_stats=run_stats)

    # LAST, deliberately. The scrub above replaces any occurrence of a citation's own
    # URL with its `[n]` marker - including one sitting inside a link destination - so
    # linkifying first would leave every link pointing at `[n]` instead of its source.
    # Running it here also keeps the leak check above reading plain marker text.
    answer = citation_check.linkify_markers(answer, final.citations)

    return {
        "success": True,
        "answer": answer,
        "citations": [c.model_dump() for c in final.citations],
        "route": "analysis",
        "needs_analysis": True,
        "revisions_made": final.revisions_made,
        "unsupported_claims_removed": final.unsupported_claims_removed,
        "notable_quotes": final.notable_quotes,
        "evidence_sufficiency": final.evidence_sufficiency,
        "volume_trend": volume_trend,
        "run_stats": run_stats,
    }
