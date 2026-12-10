"""Yukta Tool definitions for retrieval: one per platform, plus a cross-platform
search, a full-content lookup, and a short-circuit tool for known-empty platforms.
Attached to the Retrieval Agent - the agent decides which platform(s) are worth
searching for a given subquery, rather than Python statically deciding from the
planner's `platforms` hint.

All search tools are thin wrappers over ONE generic implementation,
`_search_normalized()`, parameterized off the `PLATFORMS` registry. There is
deliberately no per-platform field-mapping code: `models/platforms.py` already
holds every field the normalized shape needs (pk / text / url / author /
timestamp / hashtags / language / verified / engagement) plus the data-quality
quirks, so the generic function reads it rather than duplicating it nine times.

Note on `metadata_index.jsonl`: that file describes an attractive normalized
cross-platform shape, but it is a 45-row *sample export* (`metadata_summary.json`
reports `total_records: 45`, and its `recommended_retrieval_fields` list is
identical for all ten platforms including the zero-row WhatsApp entry) - not live
infrastructure. Building a real normalized table over the ~105k-row corpus, kept
joined to `embedding`/`text_search`, is a separate ETL project.
`_search_normalized()` keeps the same call signature either way, so such a table
can be swapped in behind it later with no change to the tool surface.
"""
import logging

from yukta import Tool, ToolParameter

from social_media_service.modules.social.application.config import RETRIEVAL
from social_media_service.modules.social.domain.platforms import EMPTY_PLATFORMS, PLATFORMS
from social_media_service.modules.social.infrastructure.db import dict_cursor, get_connection
from social_media_service.modules.social.pipeline.evidence import _extra_select_exprs
from social_media_service.modules.social.pipeline.retrieval_pipeline import retrieve_across_platforms, retrieve_for_subquery

logger = logging.getLogger(__name__)

# Per-platform search: how deep to go into each source before fusion, and how many
# results a single tool call may return.
PLATFORM_TOP_K_PER_SOURCE = 30
PLATFORM_TOP_N_DEFAULT = 8
PLATFORM_TOP_N_MAX = 10
# Cross-platform search: same per-source depth, applied to EVERY platform independently
# (see retrieve_across_platforms) rather than one shared global top-k. The output budget
# is the full per-subquery allowance, because it is being divided across up to 9
# platforms - at the old ceiling of 15 a quota of 3 each could not even be expressed.
ALL_TOP_K_PER_SOURCE = 30
ALL_TOP_N_DEFAULT = RETRIEVAL.max_evidence_per_subquery
ALL_TOP_N_MAX = RETRIEVAL.max_evidence_per_subquery

_SEMANTIC_PARAM = ToolParameter(
    name="semantic_query", type="string",
    description="Natural-language sentence describing what to search for (used for embedding similarity).",
    required=True,
)
_KEYWORD_PARAM = ToolParameter(
    name="keyword_query", type="string",
    description=("Short space-separated keyword list for keyword matching. Terms are matched "
                 "with OR, so extra terms broaden rather than narrow the search. Use quotes "
                 "for an exact phrase. Defaults to semantic_query if omitted."),
    required=False,
)
_TOP_N_PARAM = ToolParameter(
    name="top_n", type="integer",
    description=f"Max results to return (default {PLATFORM_TOP_N_DEFAULT}, "
                 f"max {PLATFORM_TOP_N_MAX} per platform / {ALL_TOP_N_MAX} for all-platforms).",
    required=False,
)
_SUBQUERY_ID_PARAM = ToolParameter(
    name="subquery_id",
    type="string",
    description=("The id of the subquery this search is for, copied verbatim from the plan. "
                 "Required so results can be attributed to the right subquery."),
    required=False,
)


def _format_hashtags(raw) -> list[str] | None:
    if not raw:
        return None
    if isinstance(raw, list):
        tags = raw
    elif isinstance(raw, dict):
        tags = list(raw.values())
    else:
        return None
    return [str(t) for t in tags][:15] or None


def _trim_evidence(evidence: list[dict]) -> list[dict]:
    """Shapes evidence for the tool result payload.

    Text is capped once here, at the same `evidence_text_cap` the rendered evidence
    block uses. The original code capped at 400 here and 300 in the renderer, so 100
    chars per item were fetched and then discarded.
    """
    cap = RETRIEVAL.evidence_text_cap
    trimmed = []
    for e in evidence:
        # final_score already blends relevance + recency (see evidence.py); it's what
        # the Retrieval Agent and Synthesis should treat as "how good is this result".
        # pure_relevance/recency are kept separately so Synthesis can reason about *why*
        # something ranked where it did (e.g. "recent but only tangentially relevant").
        item = {
            "platform": e.get("platform"),
            "pk": e.get("pk"),
            "url": e.get("url"),
            "author": e.get("author"),
            "timestamp": str(e.get("timestamp")) if e.get("timestamp") else None,
            "relevance_score": round(e.get("final_score", e.get("relevance_score", 0.0)), 4),
            "pure_relevance_score": round(e.get("relevance_score", 0.0), 4),
            "recency_score": e.get("recency_score"),
            "text": (e.get("text") or "")[:cap],
        }
        if e.get("subquery_id"):
            item["subquery_id"] = e["subquery_id"]
        hashtags = _format_hashtags(e.get("hashtags"))
        if hashtags:
            item["hashtags"] = hashtags
        if e.get("language"):
            item["language"] = e["language"]
        if e.get("is_verified") is not None:
            item["is_verified"] = e["is_verified"]
        if e.get("importance_score") is not None:
            item["importance_score"] = round(e["importance_score"], 4)
        if e.get("engagement"):
            item["engagement"] = e["engagement"]
        # Always present, both values meaningful: False means "this platform tracks no
        # engagement", which must not be confused with "this post got zero engagement".
        item["engagement_available"] = bool(e.get("engagement_available"))
        if e.get("timestamp_is_estimated"):
            item["timestamp_is_estimated"] = True
        if e.get("timestamp_precision") and e["timestamp_precision"] != "exact":
            item["timestamp_precision"] = e["timestamp_precision"]
        trimmed.append(item)
    return trimmed


def _search_normalized(semantic_query: str,
                        keyword_query: str | None = None,
                        platform: str | None = None,
                        top_n: int | None = None,
                        subquery_id: str | None = None) -> dict:
    """The single implementation behind every search tool.

    `platform=None` means search all platforms. Known-empty platforms short-circuit
    without touching Postgres.
    """
    if platform is not None and platform in EMPTY_PLATFORMS:
        return {
            "evidence": [],
            "stats": {"skipped": True, "reason": f"{platform} holds no rows", "evidence_count": 0},
        }
    if platform is not None and platform not in PLATFORMS:
        return {"error": f"unknown platform table '{platform}'",
                "evidence": [], "stats": {"evidence_count": 0}}

    if platform is None:
        # Cross-platform: fan out to every platform concurrently, then merge with a
        # per-platform quota. Deliberately NOT retrieve_for_subquery(platforms=None),
        # which takes a single *global* top-k: because youtube_comments and telegram are
        # together ~92k of ~105k vectors, that global cut structurally excluded the small
        # platforms, and a broad question came back answered from one or two sources.
        result = retrieve_across_platforms(
            semantic_query=semantic_query,
            keyword_query=keyword_query or semantic_query,
            top_k_per_source=ALL_TOP_K_PER_SOURCE,
            top_n_evidence=max(1, min(top_n or ALL_TOP_N_DEFAULT, ALL_TOP_N_MAX)),
            per_platform_quota=RETRIEVAL.per_platform_quota,
            use_reranker=True,
            subquery_id=subquery_id,
        )
    else:
        result = retrieve_for_subquery(
            semantic_query=semantic_query,
            keyword_query=keyword_query or semantic_query,
            platforms=[platform],
            top_k_per_source=PLATFORM_TOP_K_PER_SOURCE,
            top_n_evidence=max(1, min(top_n or PLATFORM_TOP_N_DEFAULT, PLATFORM_TOP_N_MAX)),
            use_reranker=True,
            subquery_id=subquery_id,
        )
    return {"evidence": _trim_evidence(result["evidence"]), "stats": result["stats"]}


def _make_platform_search_fn(table: str):
    def _search(semantic_query: str, keyword_query: str | None = None,
                 top_n: int = PLATFORM_TOP_N_DEFAULT, subquery_id: str | None = None) -> dict:
        return _search_normalized(semantic_query, keyword_query, platform=table,
                                   top_n=top_n, subquery_id=subquery_id)
    return _search


def _search_all_platforms(semantic_query: str, keyword_query: str | None = None,
                           top_n: int = ALL_TOP_N_DEFAULT,
                           subquery_id: str | None = None) -> dict:
    return _search_normalized(semantic_query, keyword_query, platform=None,
                               top_n=top_n, subquery_id=subquery_id)


def _make_empty_platform_fn(table: str):
    """Short-circuit for a platform known to hold zero rows: returns immediately
    without opening a connection or building a query.
    """
    def _search(semantic_query: str, keyword_query: str | None = None,
                 top_n: int = PLATFORM_TOP_N_DEFAULT, subquery_id: str | None = None) -> dict:
        logger.debug("search_%s short-circuited: platform holds no rows", table)
        return {
            "evidence": [],
            "stats": {"skipped": True, "reason": f"{table} holds no rows",
                       "evidence_count": 0, "subquery_id": subquery_id},
        }
    return _search


def _get_full_content(platform: str, pk: str) -> dict:
    if platform in EMPTY_PLATFORMS:
        return {"error": f"{platform} holds no rows"}
    if platform not in PLATFORMS:
        return {"error": f"unknown platform table '{platform}'"}
    spec = PLATFORMS[platform]
    url_expr = spec.url_col or f"{spec.pk_col}::text"
    ts_expr = spec.timestamp_col or "NULL"
    author_expr = spec.author_col or "NULL"
    extra = _extra_select_exprs(spec)
    extra_select = "".join(f", {col} AS {alias}" for col, alias in extra)
    conn = get_connection()
    try:
        with dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {spec.pk_col}::text AS pk, {spec.text_expr()} AS text, "
                f"{url_expr} AS url, {author_expr} AS author, {ts_expr} AS ts"
                f"{extra_select} "
                f"FROM {spec.table} WHERE {spec.pk_col}::text = %s",
                (pk,),
            )
            row = cur.fetchone()
    finally:
        conn.close()
    if row is None:
        return {"error": f"no row found for platform={platform} pk={pk}"}
    result = {
        "platform": spec.platform, "pk": row["pk"], "url": row["url"],
        "author": row["author"], "timestamp": str(row["ts"]) if row["ts"] else None,
        "text": row["text"],
    }
    hashtags = _format_hashtags(row.get("hashtags"))
    if hashtags:
        result["hashtags"] = hashtags
    if row.get("language"):
        result["language"] = row["language"]
    if row.get("is_verified") is not None:
        result["is_verified"] = row["is_verified"]
    if row.get("importance_score") is not None:
        result["importance_score"] = float(row["importance_score"])
    engagement = {
        alias[4:]: row[alias]
        for _, alias in extra
        if alias.startswith("eng_") and row.get(alias) is not None
    }
    if engagement:
        result["engagement"] = engagement
    result["engagement_available"] = bool(engagement) and spec.has_engagement_signal
    if spec.timestamp_is_estimated:
        result["timestamp_is_estimated"] = True
    if spec.timestamp_precision != "exact":
        result["timestamp_precision"] = spec.timestamp_precision
    return result


def build_platform_tools() -> list[Tool]:
    tools = []
    search_params = [_SEMANTIC_PARAM, _KEYWORD_PARAM, _TOP_N_PARAM, _SUBQUERY_ID_PARAM]

    for table, spec in PLATFORMS.items():
        tools.append(Tool(
            name=f"search_{table}",
            description=(
                f"Hybrid semantic+keyword search over {spec.platform} content only. "
                f"Use when the subquery is specifically about {spec.platform}."
            ),
            parameters=search_params,
            function=_make_platform_search_fn(table),
        ))

    # Known-empty platforms still get a tool, so the agent gets a clean empty result
    # instead of hallucinating a platform name or retrying. It never touches Postgres.
    for table in sorted(EMPTY_PLATFORMS):
        tools.append(Tool(
            name=f"search_{table}",
            description=(
                f"Search {table.replace('_posts', '')} content. NOTE: this platform "
                f"currently holds no data - this tool always returns an empty result. "
                f"Do not call it unless the subquery is specifically about "
                f"{table.replace('_posts', '')}."
            ),
            parameters=search_params,
            function=_make_empty_platform_fn(table),
        ))

    tools.append(Tool(
        name="search_all_platforms",
        description=(
            "Hybrid semantic+keyword search across ALL platforms at once. This searches "
            "every platform CONCURRENTLY and returns a balanced mix, capping how many "
            "results any single platform contributes, so no one high-volume platform "
            "dominates the answer. Platforms with no relevant content are simply left "
            "out. This is the DEFAULT choice for any subquery that is not about one "
            "specific platform - it is a single call that already covers all of them, so "
            "do NOT also call the individual search_<platform> tools alongside it."
        ),
        parameters=search_params,
        function=_search_all_platforms,
    ))

    tools.append(Tool(
        name="get_full_content",
        description=(
            "Fetch the untruncated text and metadata for one specific piece of content "
            "by its platform table name and primary key, e.g. after a search result's "
            "text looked truncated or you need the full post/transcript."
        ),
        parameters=[
            ToolParameter(name="platform", type="string", description="Platform table name, e.g. 'reddit_posts'.", required=True),
            ToolParameter(name="pk", type="string", description="Primary key value from a prior search result.", required=True),
        ],
        function=_get_full_content,
    ))

    return tools
