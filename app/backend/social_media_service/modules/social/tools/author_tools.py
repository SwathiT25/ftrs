"""Author/channel-scoped retrieval: who published something, not what it says.

Every `search_*` tool in platform_tools.py filters only by platform and date
scope - a channel or account name goes into the embedding/tsquery as *content*,
so "the comments on Irrawaddy News' videos" matches posts that happen to mention
that name rather than content actually published by (or under) it. These tools
add the missing dimension by filtering on each platform's `author_col` from the
`PLATFORMS` registry.

Resolution happens INSIDE each fetch tool, deliberately. Scout runs with
`max_iter=1` (see agents/scout.py), so it cannot call a lookup tool, read the
result and then re-call a fetch tool with a corrected spelling - a
discover-then-fetch flow is impossible in one turn. Each fetch therefore
resolves the requested name itself and reports what it resolved to.
"""
import logging

from yukta import Tool, ToolParameter

from social_media_service.modules.social.application.config import RETRIEVAL
from social_media_service.modules.social.domain.platforms import EMPTY_PLATFORMS, PLATFORMS, PlatformSpec
from social_media_service.modules.social.pipeline import query_scope
from social_media_service.modules.social.infrastructure.db import dict_cursor, get_connection
from social_media_service.modules.social.pipeline.evidence import build_evidence_pack

logger = logging.getLogger(__name__)

AUTHOR_TOP_N_DEFAULT = RETRIEVAL.max_evidence_per_subquery
AUTHOR_TOP_N_MAX = RETRIEVAL.max_evidence_per_subquery
MAX_AUTHOR_MATCHES = 5
AUTHORS_LIST_LIMIT = 25
# Mirrors fuse_rrf's 1/(k+rank) shape so `_seed_relevance_from_rrf`'s
# normalization behaves the same way it does for a real fused list.
RRF_K = 60
# The comments table's FK to youtube_videos - see models/platforms.py, which
# builds youtube_comments' citation URL from this same column.
YOUTUBE_COMMENT_VIDEO_FK = "video_id"
# Shortest prefix the near-miss fallback will try, so a typo can't collapse into
# a one-letter pattern matching half the corpus.
MIN_PREFIX_CHARS = 5


def _candidate_limit(top_n: int) -> int:
    return max(top_n * 5, 100)


def _hits_from_pks(table: str, pks: list[str]) -> list[dict]:
    """Recency-ordered pks -> the `{table, pk, rrf_score}` shape evidence.py wants."""
    return [
        {"table": table, "pk": pk, "rrf_score": 1.0 / (RRF_K + rank)}
        for rank, pk in enumerate(pks, start=1)
    ]


def _authors_matching(cur, spec: PlatformSpec, pattern: str, limit: int) -> list[dict]:
    cur.execute(
        f"SELECT {spec.author_col} AS author, count(*) AS n "
        f"FROM {spec.table} "
        f"WHERE {spec.author_col} IS NOT NULL AND {spec.author_col} ILIKE %s "
        f"GROUP BY {spec.author_col} ORDER BY n DESC LIMIT %s",
        (pattern, limit),
    )
    return [{"author": r["author"], "count": r["n"]} for r in cur.fetchall()]


def _resolve_author(cur, spec: PlatformSpec, requested: str) -> tuple[list[dict], str]:
    """Resolve a requested name to real `author_col` values actually in the corpus.

    Falls back to a leading-prefix pattern when the exact substring matches
    nothing, which is what rescues a near-miss spelling: '%irrawadi%' cannot
    match "Irrawaddy", but '%irrawa%' can. A heuristic on purpose - `pg_trgm`
    similarity would be better but is not enabled anywhere in this codebase, so
    it cannot be assumed available.
    """
    term = (requested or "").strip()
    if not term:
        return [], "empty_request"

    matches = _authors_matching(cur, spec, f"%{term}%", MAX_AUTHOR_MATCHES)
    if matches:
        return matches, "exact_substring"

    longest = max(term.split(), key=len, default="")
    if len(longest) > MIN_PREFIX_CHARS:
        prefix = longest[:max(MIN_PREFIX_CHARS, len(longest) - 2)]
        matches = _authors_matching(cur, spec, f"%{prefix}%", MAX_AUTHOR_MATCHES)
        if matches:
            logger.info("author resolve: %r matched via prefix %r on %s",
                        term, prefix, spec.table)
            return matches, "prefix_heuristic"

    return [], "no_match"


def _not_found(platform: str, requested: str, resolution: str, nearby: list[dict],
               subquery_id: str | None) -> dict:
    """Distinguishes "no such author here" from "author found, nothing in range".

    Collapsing the two into an empty result is what produced an answer saying
    only "no evidence was retrieved", which reads as a corpus gap rather than an
    unmatched name.
    """
    return {
        "evidence": [],
        "stats": {
            "author_not_found": True,
            "platform": platform,
            "requested_author": requested,
            "resolution": resolution,
            "nearby_authors": nearby,
            "evidence_count": 0,
            "subquery_id": subquery_id,
        },
    }


def _pack(table: str, pks: list[str], query: str, top_n: int,
          use_reranker: bool, cap_per_author: bool) -> list[dict]:
    """Hand recency-ordered pks to the shared evidence pipeline.

    `max_per_author` must be lifted for a single-author fetch: evidence.py's
    `_apply_diversity` buckets by (table, author) and drops past the cap, so the
    default of 3 would silently truncate an author's whole feed to 3 items.
    `max_per_platform` gets the same treatment for the same reason - one
    platform is all there is here. The YouTube comment cascade DOES want the
    author cap, since there its "authors" are individual commenters and the cap
    stops one of them dominating the channel's comment set.
    """
    return build_evidence_pack(
        _hits_from_pks(table, pks),
        query=query,
        top_n=top_n,
        max_per_author=RETRIEVAL.max_per_author if cap_per_author else max(top_n, 1),
        max_per_platform=max(top_n, RETRIEVAL.max_per_platform),
        use_reranker=use_reranker,
    )


def _bounded_top_n(top_n: int | None) -> int:
    return max(1, min(top_n or AUTHOR_TOP_N_DEFAULT, AUTHOR_TOP_N_MAX))


def _trim(evidence: list[dict]) -> list[dict]:
    """Imported lazily: platform_tools pulls in the OpenSearch-backed retrieval chain at
    module scope, and nothing here needs it - same rationale as scout.py's lazy
    retrieval imports.
    """
    from social_media_service.modules.social.tools.platform_tools import _trim_evidence

    return _trim_evidence(evidence)


def list_authors(platform: str, name_contains: str | None = None,
                  limit: int = AUTHORS_LIST_LIMIT) -> dict:
    """Which accounts/channels/pages actually exist on a platform."""
    if platform in EMPTY_PLATFORMS:
        return {"authors": [], "stats": {"skipped": True, "reason": f"{platform} holds no rows"}}
    if platform not in PLATFORMS:
        return {"error": f"unknown platform table '{platform}'", "authors": []}
    spec = PLATFORMS[platform]
    if not spec.author_col:
        return {"error": f"{platform} carries no author column", "authors": []}

    bounded = max(1, min(limit or AUTHORS_LIST_LIMIT, 100))
    pattern = f"%{(name_contains or '').strip()}%"
    conn = get_connection()
    try:
        with dict_cursor(conn) as cur:
            authors = _authors_matching(cur, spec, pattern, bounded)
    finally:
        conn.close()
    return {
        "authors": authors,
        "stats": {"platform": platform, "author_field": spec.author_col,
                   "name_contains": name_contains, "returned": len(authors)},
    }


def get_content_by_author(platform: str, author: str, semantic_query: str | None = None,
                           keyword_query: str | None = None, top_n: int | None = None,
                           subquery_id: str | None = None) -> dict:
    """Everything a named account/channel/page itself published, newest first."""
    if platform in EMPTY_PLATFORMS:
        return {"evidence": [], "stats": {"skipped": True, "reason": f"{platform} holds no rows",
                                            "evidence_count": 0, "subquery_id": subquery_id}}
    if platform not in PLATFORMS:
        return {"error": f"unknown platform table '{platform}'", "evidence": [],
                "stats": {"evidence_count": 0}}
    spec = PLATFORMS[platform]
    if not spec.author_col:
        return {"error": f"{platform} carries no author column", "evidence": [],
                "stats": {"evidence_count": 0}}

    bounded_top_n = _bounded_top_n(top_n)
    conn = get_connection()
    try:
        with dict_cursor(conn) as cur:
            matches, resolution = _resolve_author(cur, spec, author)
            if not matches:
                return _not_found(platform, author, resolution,
                                   _authors_matching(cur, spec, "%", MAX_AUTHOR_MATCHES),
                                   subquery_id)

            names = [m["author"] for m in matches]
            date_sql, date_params = query_scope.sql_filter(spec)
            order_col = spec.timestamp_col or spec.pk_col
            cur.execute(
                f"SELECT {spec.pk_col}::text AS pk FROM {spec.table} "
                f"WHERE {spec.author_col} = ANY(%s) {date_sql} "
                f"ORDER BY {order_col} DESC NULLS LAST LIMIT %s",
                (names, *date_params, _candidate_limit(bounded_top_n)),
            )
            pks = [r["pk"] for r in cur.fetchall()]
    finally:
        conn.close()

    evidence = _pack(spec.table, pks, query=semantic_query or keyword_query or author,
                      top_n=bounded_top_n, use_reranker=bool(semantic_query),
                      cap_per_author=False)
    if subquery_id:
        for e in evidence:
            e["subquery_id"] = subquery_id

    return {
        "evidence": _trim(evidence),
        "stats": {
            "platform": platform,
            "requested_author": author,
            "resolved_authors": matches,
            "resolution": resolution,
            "rows_before_ranking": len(pks),
            "evidence_count": len(evidence),
            "subquery_id": subquery_id,
        },
    }


def get_youtube_comments_for_channel(channel: str, semantic_query: str | None = None,
                                      keyword_query: str | None = None,
                                      top_n: int | None = None,
                                      subquery_id: str | None = None) -> dict:
    """Comments left ON a channel's videos - a different thing from its own posts.

    youtube_comments' own author is the commenter, so the channel lives one hop
    away: resolve youtube_videos.channel_name, then take the comments on those
    video ids. The date scope is applied to the COMMENTS, not the videos - "the
    comments over the last month" means recent comments, which may well sit on
    older videos.
    """
    videos = PLATFORMS["youtube_videos"]
    comments = PLATFORMS["youtube_comments"]
    bounded_top_n = _bounded_top_n(top_n)

    conn = get_connection()
    try:
        with dict_cursor(conn) as cur:
            matches, resolution = _resolve_author(cur, videos, channel)
            if not matches:
                return _not_found("youtube_videos", channel, resolution,
                                   _authors_matching(cur, videos, "%", MAX_AUTHOR_MATCHES),
                                   subquery_id)

            names = [m["author"] for m in matches]
            cur.execute(
                f"SELECT {videos.pk_col}::text AS pk FROM {videos.table} "
                f"WHERE {videos.author_col} = ANY(%s)",
                (names,),
            )
            video_ids = [r["pk"] for r in cur.fetchall()]
            if not video_ids:
                return _not_found("youtube_videos", channel, "channel_has_no_videos", [],
                                   subquery_id)

            date_sql, date_params = query_scope.sql_filter(comments)
            cur.execute(
                f"SELECT {comments.pk_col}::text AS pk FROM {comments.table} "
                f"WHERE {YOUTUBE_COMMENT_VIDEO_FK}::text = ANY(%s) {date_sql} "
                f"ORDER BY {comments.timestamp_col} DESC NULLS LAST LIMIT %s",
                (video_ids, *date_params, _candidate_limit(bounded_top_n)),
            )
            pks = [r["pk"] for r in cur.fetchall()]
    finally:
        conn.close()

    evidence = _pack(comments.table, pks,
                      query=semantic_query or keyword_query or channel,
                      top_n=bounded_top_n, use_reranker=bool(semantic_query),
                      cap_per_author=True)
    if subquery_id:
        for e in evidence:
            e["subquery_id"] = subquery_id

    return {
        "evidence": _trim(evidence),
        "stats": {
            "requested_channel": channel,
            "resolved_channels": matches,
            "resolution": resolution,
            "videos_matched": len(video_ids),
            "rows_before_ranking": len(pks),
            "evidence_count": len(evidence),
            "subquery_id": subquery_id,
        },
    }


_SEMANTIC_PARAM = ToolParameter(
    name="semantic_query", type="string",
    description=("Optional topic to rank this author's content by. Omit to get their most "
                  "recent content regardless of topic."),
    required=False,
)
_KEYWORD_PARAM = ToolParameter(
    name="keyword_query", type="string",
    description="Optional space-separated keywords, matched with OR.", required=False,
)
_TOP_N_PARAM = ToolParameter(
    name="top_n", type="integer",
    description=f"Max results to return (default and max {AUTHOR_TOP_N_DEFAULT}).",
    required=False,
)
_SUBQUERY_ID_PARAM = ToolParameter(
    name="subquery_id", type="string",
    description="The id of the subquery this call is for, copied verbatim.", required=False,
)


def build_author_tools() -> list[Tool]:
    return [
        Tool(
            name="list_authors",
            description=(
                "List the accounts/channels/pages that actually exist on a platform, with how "
                "much each published. Use it to answer 'which channels/accounts are covered', or "
                "to check how a name is spelled in the corpus before quoting it back to the user."
            ),
            parameters=[
                ToolParameter(name="platform", type="string",
                               description="Platform table name, e.g. 'youtube_videos'.",
                               required=True, enum=list(PLATFORMS.keys())),
                ToolParameter(name="name_contains", type="string",
                               description="Optional case-insensitive fragment to filter names by.",
                               required=False),
                ToolParameter(name="limit", type="integer",
                               description=f"Max names to return (default {AUTHORS_LIST_LIMIT}).",
                               required=False),
            ],
            function=list_authors,
        ),
        Tool(
            name="get_content_by_author",
            description=(
                "Get content PUBLISHED BY a specific account/channel/page, newest first. Use this "
                "whenever the user names a specific author, account, page or channel - the "
                "search_<platform> tools match text content only and do NOT filter by who posted "
                "it, so they cannot answer 'what has X posted'. The name is resolved against the "
                "corpus automatically, so an approximate spelling is fine."
            ),
            parameters=[
                ToolParameter(name="platform", type="string",
                               description="Platform table name, e.g. 'youtube_videos', 'twitter_posts'.",
                               required=True, enum=list(PLATFORMS.keys())),
                ToolParameter(name="author", type="string",
                               description="Account/channel/page name as the user gave it.",
                               required=True),
                _SEMANTIC_PARAM, _KEYWORD_PARAM, _TOP_N_PARAM, _SUBQUERY_ID_PARAM,
            ],
            function=get_content_by_author,
        ),
        Tool(
            name="get_youtube_comments_for_channel",
            description=(
                "Get the comments left ON a YouTube channel's videos (audience reaction), as "
                "opposed to the channel's own videos. Use this for 'what are people saying in the "
                "comments on channel X', 'sentiment of comments on X's videos'. Note "
                "get_content_by_author with platform='youtube_comments' would filter by the "
                "COMMENTER's name instead, which is not the same question."
            ),
            parameters=[
                ToolParameter(name="channel", type="string",
                               description="YouTube channel name as the user gave it.", required=True),
                _SEMANTIC_PARAM, _KEYWORD_PARAM, _TOP_N_PARAM, _SUBQUERY_ID_PARAM,
            ],
            function=get_youtube_comments_for_channel,
        ),
    ]
