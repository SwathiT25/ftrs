"""Deterministic retrieval pipeline for a single subquery: embed -> hybrid
search -> RRF fuse -> fetch content -> diversity cap -> rerank -> recency blend.

Called once per retrieval tool invocation. The agent stages (Researcher /
Planner / Retrieval / Synthesis / Verifier) sit outside this module - nothing
here calls an LLM.

`subquery_id` is carried through so results from a batched Retrieval call, where
one LLM turn emits tool calls spanning several subqueries, can be regrouped by
originating subquery. Diversity caps must apply *within* a subquery's own result
set, not across the merged batch - otherwise one subquery's results crowd out
another's, which is the same class of bug as the missing per-platform cap.
"""
import logging
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from social_media_service.modules.social.application.config import AGENTS, RETRIEVAL
from social_media_service.modules.social.domain.platforms import PLATFORMS
from social_media_service.modules.social.pipeline import query_scope
from social_media_service.modules.social.infrastructure.embedding_client import embed_query
from social_media_service.modules.social.pipeline.evidence import build_evidence_pack
from social_media_service.modules.social.pipeline.fusion import fuse_rrf
from social_media_service.modules.social.infrastructure.opensearch import keyword_search, vector_search
from social_media_service.modules.social.pipeline.tsquery import build_tsquery

logger = logging.getLogger(__name__)

# ONE executor, shared by every cross-platform fan-out in the process.
#
# This is deliberately module-level rather than per-call, because its worker count is the
# only thing bounding concurrent database work. retrieval/db.py's pool is
# ThreadedConnectionPool(minconn=2, maxconn=16) and getconn() *raises* PoolError when
# exhausted instead of waiting - so with RETRIEVAL_BATCH_MODE=parallel running 3
# subqueries, a per-call executor would put 3 x 10 = 30 branches on a 16-connection pool
# and fail outright. Sharing one executor makes branches from different subqueries queue
# against each other instead.
#
# Safe from deadlock because fan-out tasks never submit back into this executor.
_fanout_pool = ThreadPoolExecutor(
    max_workers=max(1, AGENTS.retrieval_fanout_workers),
    thread_name_prefix="platform-fanout",
)


def fanout_map(fn, args_list):
    """Run `fn(*args)` for each entry on the SHARED fan-out pool.

    Yields `(args[0], result)` where `result` is either the return value or the
    Exception it raised, so each caller decides per-item whether a failure matters.

    Exists so other per-table parallel work (`evidence.expand_truncated`) queues
    against the same `max_workers` ceiling instead of opening a private executor
    beside it - see this pool's comment for why that ceiling is the only thing
    bounding concurrent database work. Callers must not invoke this from inside a
    task already running on this pool, which would reintroduce the deadlock the
    no-resubmission rule prevents; every current caller runs on the request thread
    or a tool-dispatch thread, neither of which is a pool worker.
    """
    futures = {_fanout_pool.submit(fn, *args): args[0] for args in args_list}
    for future, key in futures.items():
        try:
            yield key, future.result()
        except Exception as e:  # noqa: BLE001 - handed back for the caller to classify
            yield key, e


def retrieve_for_subquery(semantic_query: str, keyword_query: str | None = None,
                           platforms: list[str] | None = None,
                           top_k_per_source: int = 50, top_n_evidence: int = 15,
                           max_per_author: int = RETRIEVAL.max_per_author,
                           max_per_platform: int = RETRIEVAL.max_per_platform,
                           use_reranker: bool = True,
                           subquery_id: str | None = None) -> dict:
    """Returns {"evidence": [...], "stats": {...}} for one subquery.

    `stats` records what each half of the hybrid search contributed, so a collapse
    to vector-only (the failure mode the OR-joined tsquery fixes) is visible rather
    than silent.
    """
    kw_query = keyword_query or semantic_query

    # The two halves fail INDEPENDENTLY, same as `_search_one_platform` below does
    # for the fan-out path and for the same reason: an OpenSearch outage (or a
    # missing dependency) must not also discard the keyword results, which are
    # served by an entirely different backend. Without this split a vector-side
    # failure turned a working hybrid search into no search at all.
    vec_hits: list[dict] = []
    kw_hits: list[dict] = []
    try:
        qvec = embed_query(semantic_query)
        vec_hits = vector_search(qvec, top_k=top_k_per_source, platforms=platforms)
    except Exception as e:  # noqa: BLE001 - degrade to keyword-only, don't fail the search
        logger.warning("vector half failed for subquery %r, continuing keyword-only: %s",
                       subquery_id or semantic_query[:40], e)
    try:
        kw_hits = keyword_search(kw_query, top_k=top_k_per_source, platforms=platforms)
    except Exception as e:  # noqa: BLE001 - degrade to vector-only
        logger.warning("keyword half failed for subquery %r, continuing vector-only: %s",
                       subquery_id or semantic_query[:40], e)

    fused = fuse_rrf(vec_hits, kw_hits)
    evidence = build_evidence_pack(
        fused, query=semantic_query, top_n=top_n_evidence,
        max_per_author=max_per_author, max_per_platform=max_per_platform,
        use_reranker=use_reranker,
    )

    if subquery_id:
        for e in evidence:
            e["subquery_id"] = subquery_id

    return {
        "evidence": evidence,
        "stats": {
            "subquery_id": subquery_id,
            "vector_hits": len(vec_hits),
            "keyword_hits": len(kw_hits),
            # Empty means the keyword half contributed nothing and RRF effectively
            # had one list. Worth surfacing: it was the silent default before the
            # tsquery fix, and it is the signal that it regressed.
            "keyword_query_used": build_tsquery(kw_query),
            "hybrid_collapsed_to_vector_only": len(kw_hits) == 0,
            "fused_hits": len(fused),
            "evidence_count": len(evidence),
            "reranked_count": sum(1 for e in evidence if e.get("rerank_applied")),
        },
    }


def _search_one_platform_scoped(table: str, qvec: list[float], kw_query: str,
                                 top_k_per_source: int,
                                 date_range: tuple[str | None, str | None]) -> dict:
    """Re-applies the caller's date scope before running `_search_one_platform` in
    this `_fanout_pool` worker thread - `query_scope`'s contextvar isn't inherited
    across the thread-pool boundary otherwise (see query_scope.py's docstring), and
    `keyword_search()` called from here would silently search with no date filter.
    """
    query_scope.apply(*date_range)
    return _search_one_platform(table, qvec, kw_query, top_k_per_source)


def _search_one_platform(table: str, qvec: list[float], kw_query: str,
                          top_k_per_source: int) -> dict:
    """One platform's half of the fan-out: vector + keyword + fuse, no content fetch.

    Both halves query the same shared OpenSearch index, scoped to this one table via
    a `terms` filter on `table` - unlike the retired client-side FAISS index, there is
    no global top-k to lose small platforms in (snapchat, pinterest, ...) behind: the
    filter makes each platform's search exhaustive over its own rows.

    Returns per-source counts as well as the fused list, so a keyword half that returned
    nothing stays visible per platform rather than being averaged away.

    The two halves fail INDEPENDENTLY. They used to share one try block with
    vector_search first, which meant an OpenSearch outage discarded the keyword
    results too - turning a single dependency failure into "no evidence found" on every
    platform at once, with nothing in the answer to indicate why. Either half alone is
    still useful retrieval, so whatever succeeds gets fused.
    """
    errors = []
    vec_hits: list[dict] = []
    kw_hits: list[dict] = []

    try:
        vec_hits = vector_search(qvec, top_k=top_k_per_source, platforms=[table])
    except Exception as e:  # noqa: BLE001
        logger.warning("vector search failed for %s: %s", table, e)
        errors.append(f"vector: {e}")

    try:
        kw_hits = keyword_search(kw_query, top_k=top_k_per_source, platforms=[table])
    except Exception as e:  # noqa: BLE001
        logger.warning("keyword search failed for %s: %s", table, e)
        errors.append(f"keyword: {e}")

    return {
        "table": table,
        "fused": fuse_rrf(vec_hits, kw_hits) if (vec_hits or kw_hits) else [],
        "vector_hits": len(vec_hits),
        "keyword_hits": len(kw_hits),
        "error": "; ".join(errors) if errors else None,
    }


def retrieve_across_platforms(semantic_query: str, keyword_query: str | None = None,
                               top_k_per_source: int = 30,
                               top_n_evidence: int = RETRIEVAL.max_evidence_per_subquery,
                               per_platform_quota: int = RETRIEVAL.per_platform_quota,
                               max_per_author: int = RETRIEVAL.max_per_author,
                               use_reranker: bool = True,
                               subquery_id: str | None = None) -> dict:
    """Searches EVERY platform concurrently and returns one merged, quota-balanced pack.

    Replaces the old `retrieve_for_subquery(platforms=None)` path for cross-platform
    search, which took a single *global* top-k from the combined client-side FAISS index that
    preceded OpenSearch here. Because
    youtube_comments and telegram together are ~92k of ~105k vectors, that global top-k
    structurally excluded the small platforms - a broad question came back answered from
    one or two sources.

    Platforms returning nothing are dropped silently: no "found nothing on Pinterest"
    noise reaches the evidence block or the answer.

    Reranking happens ONCE over the union rather than per platform, so relevance scores
    are directly comparable across platforms (scores from separate rerank calls are not),
    and it costs one round trip to the shared bge-m3 host instead of ten.
    """
    kw_query = keyword_query or semantic_query
    tables = list(PLATFORMS.keys())

    # Embedded once here rather than inside each branch. embed_query is lru_cached on
    # exact text, so the ten branches would share one HTTP call anyway - doing it up
    # front just makes that explicit and keeps the failure surface in one place.
    qvec = embed_query(semantic_query)
    date_range = query_scope.snapshot()

    futures = [
        _fanout_pool.submit(_search_one_platform_scoped, t, qvec, kw_query, top_k_per_source, date_range)
        for t in tables
    ]

    fused_all: list[dict] = []
    results: dict[str, dict] = {}
    for future in futures:
        r = future.result()
        results[r["table"]] = r
        fused_all.extend(r["fused"])

    # MUST be globally sorted before ranking. Each platform's slice arrives sorted, but the
    # concatenation is not, and everything downstream assumes descending score order:
    # build_evidence_pack -> _apply_diversity walks the list and stops at
    # CANDIDATE_POOL_SIZE, so an unsorted list fills the pool from whichever platforms
    # happen to be concatenated first and silently discards the rest before the reranker
    # sees them. That produced the "no evidence found" bug: for a China/Myanmar query the
    # pool was facebook+instagram+pinterest (53, 37 and 3 matching rows) while
    # youtube_comments' 7,372 matching rows sat past the cut and were thrown away.
    #
    # Sorting also interleaves round-robin for free: rrf_score is sum(1/(60+rank)) with
    # rank scoped per platform, so every platform's rank-1 item sorts together, then every
    # rank-2, and so on - exactly the balanced pool the per-platform quota expects.
    fused_all.sort(key=lambda h: h.get("rrf_score", 0.0), reverse=True)

    with_hits = [t for t, r in results.items() if r["fused"]]
    empty = [t for t, r in results.items() if not r["fused"]]
    total_keyword_hits = sum(r["keyword_hits"] for r in results.values())

    def _breakdown(kept_by_platform: dict[str, int]) -> dict:
        return {
            t: {
                "fused_hits": len(r["fused"]),
                "vector_hits": r["vector_hits"],
                "keyword_hits": r["keyword_hits"],
                # Keyed on PlatformSpec.platform, the display name evidence items carry
                # (e.g. "youtube_comment"), not the table name.
                "kept": kept_by_platform.get(PLATFORMS[t].platform, 0),
                **({"error": r["error"]} if r["error"] else {}),
            }
            for t, r in results.items()
        }

    if not fused_all:
        return {
            "evidence": [],
            "stats": {
                "subquery_id": subquery_id, "evidence_count": 0,
                "platforms_searched": len(tables), "platforms_with_hits": 0,
                "platforms_empty": empty,
                "platform_breakdown": _breakdown({}),
                "keyword_query_used": build_tsquery(kw_query),
            },
        }

    # Single merged content fetch + rerank over every surviving platform's candidates.
    evidence = build_evidence_pack(
        fused_all, query=semantic_query, top_n=top_n_evidence,
        max_per_author=max_per_author,
        max_per_platform=RETRIEVAL.max_per_platform,
        use_reranker=use_reranker,
        per_platform_quota=per_platform_quota,
    )

    if subquery_id:
        for e in evidence:
            e["subquery_id"] = subquery_id

    kept_by_platform: dict[str, int] = defaultdict(int)
    for e in evidence:
        kept_by_platform[e.get("platform") or "?"] += 1

    return {
        "evidence": evidence,
        "stats": {
            "subquery_id": subquery_id,
            "fused_hits": len(fused_all),
            "evidence_count": len(evidence),
            "platforms_searched": len(tables),
            "platforms_with_hits": len(with_hits),
            # Explicit, so run_stats shows that every platform was actually tried - a
            # single tool call in the trace otherwise hides the breadth entirely.
            "platforms_empty": empty,
            "platforms_contributing": sorted(kept_by_platform),
            "platform_breakdown": _breakdown(kept_by_platform),
            "per_platform_quota": per_platform_quota,
            "keyword_query_used": build_tsquery(kw_query),
            # True means the keyword half contributed nothing anywhere, so RRF had only
            # the vector list to work with. That was the silent default before the
            # OR-joined tsquery fix, and it's the signal that it has regressed.
            "hybrid_collapsed_to_vector_only": total_keyword_hits == 0,
            "reranked_count": sum(1 for e in evidence if e.get("rerank_applied")),
        },
    }


def regroup_by_subquery(evidence: list[dict],
                         default_id: str = "unknown") -> dict[str, list[dict]]:
    """Partitions a merged evidence list back into per-subquery buckets.

    Needed by the batched Retrieval path: one LLM turn emits tool calls for several
    subqueries, their results arrive interleaved, and everything downstream
    (diversity caps, the rendered evidence block, per-subquery "no evidence" notices)
    is defined per subquery.
    """
    grouped: dict[str, list[dict]] = defaultdict(list)
    for e in evidence:
        grouped[e.get("subquery_id") or default_id].append(e)
    return dict(grouped)


def cap_per_subquery(grouped: dict[str, list[dict]],
                      max_per_subquery: int = RETRIEVAL.max_evidence_per_subquery,
                      ) -> dict[str, list[dict]]:
    """Sorts each subquery's evidence by final_score and caps it independently.

    Applied per subquery rather than to the merged pool so a productive subquery
    cannot consume another's budget.
    """
    out: dict[str, list[dict]] = {}
    for sq_id, items in grouped.items():
        ranked = sorted(items, key=lambda e: e.get("final_score", 0.0), reverse=True)
        out[sq_id] = ranked[:max_per_subquery]
    return out
