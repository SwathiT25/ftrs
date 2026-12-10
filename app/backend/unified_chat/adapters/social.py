"""Bounded low-level adapter for native Social vector/BM25 retrieval.

Author filters use exact, parameterized equality only on allowlisted platform
author columns. Platforms without an author column are skipped for that query;
the adapter never broadens an author request to unfiltered evidence. Aggregate
author/corpus counts are not available through this retrieval path.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import math
import re
from time import monotonic as _monotonic
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, Collection, Sequence

from ..budgets import BudgetExceeded, RequestBudget
from ..citations import safe_source_url
from ..contracts import (
    BranchResult, BranchStatus, EvidenceItem, RequestContext, SourcePlan,
    TimestampPrecision,
)
from ..pagination import MAX_EXCLUDED_IDS, MAX_OFFSET, PageCursor, decode_cursor, encode_cursor, exclude_cursor
from ..scheduler import BoundedIOScheduler, SchedulerCapacityError, get_default_scheduler

logger = logging.getLogger(__name__)

MAX_EVIDENCE = 27
SOCIAL_MIN_RELEVANCE = 0.05     # reranker probability below which a post is dropped (same floor as the SATP lane)
MAX_RAW_CANDIDATES = 1200
MAX_CONTENT_CANDIDATES = 300
MAX_OPENSEARCH_TIMEOUT_S = 60.0
MAX_EMBEDDING_TIMEOUT_S = 10.0
MAX_RERANK_TIMEOUT_S = 15.0
DB_STATEMENT_TIMEOUT_MS = 10000   # default; UNIFIED_CHAT_SOCIAL_DB_TIMEOUT_MS overrides (read at use)


def _db_timeout_ms() -> int:
    """Per-statement limit for the social listing/count/content queries. 2 s was too tight (2026-10-22):
    a cold scan of telegram_posts (~1 s idle) timed out under load. Clamped to 0.5-60 s."""
    try:
        value = int(os.environ.get("UNIFIED_CHAT_SOCIAL_DB_TIMEOUT_MS", DB_STATEMENT_TIMEOUT_MS))
    except ValueError:
        value = DB_STATEMENT_TIMEOUT_MS
    return max(500, min(value, 60000))


DB_LOCK_TIMEOUT_MS = 500


def _scope_dates(context: RequestContext) -> tuple[str | None, str | None]:
    start = context.scope.start_utc
    end = context.scope.end_utc or (context.as_of if context.scope.strict else None)
    return (
        start.astimezone(timezone.utc).date().isoformat() if start else None,
        (end.astimezone(timezone.utc).date() + timedelta(days=1)).isoformat() if end else None,
    )


def _strict_prefilter(body: dict[str, Any], context: RequestContext) -> dict[str, Any]:
    """Replace the native broad/estimated date clause with exact verified bounds."""
    query = body.get("query", {})
    target = query.get("bool", {}) if isinstance(query, dict) else {}
    if not isinstance(target, dict):
        return body
    filters = target.setdefault("filter", [])
    if not isinstance(filters, list):
        filters = [filters]
        target["filter"] = filters
    start = context.scope.start_utc
    end = context.scope.end_utc or context.as_of
    bounds: dict[str, str] = {"lt": end.isoformat()}
    if start is not None:
        bounds["gte"] = start.isoformat()
    filters.extend([
        {"term": {"timestamp_is_estimated": False}},
        {"range": {"timestamp": bounds}},
    ])
    return body


def _time_value(value: Any) -> tuple[datetime | None, TimestampPrecision]:
    if value is None:
        return None, TimestampPrecision.UNKNOWN
    if isinstance(value, date) and not isinstance(value, datetime):
        return datetime.combine(value, time.min, tzinfo=timezone.utc), TimestampPrecision.DAY
    if isinstance(value, str):
        raw = value.strip()
        if len(raw) == 10:
            try:
                parsed_date = date.fromisoformat(raw)
                return datetime.combine(parsed_date, time.min, tzinfo=timezone.utc), TimestampPrecision.DAY
            except ValueError:
                return None, TimestampPrecision.UNKNOWN
        try:
            value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None, TimestampPrecision.UNKNOWN
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        return None, TimestampPrecision.UNKNOWN
    return value.astimezone(timezone.utc), TimestampPrecision.VERIFIED


class _SocialRuntime:
    """Request-local HTTP sessions and a bounded native metadata fetch."""

    def __init__(self) -> None:
        import requests
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry
        from dataclasses import replace
        from social_media_service.modules.social.application.config import EMBED, OPENSEARCH
        from social_media_service.modules.social.infrastructure.opensearch import SocialOpenSearchClient

        self.embed_config = EMBED
        self.search_config = replace(OPENSEARCH, timeout_s=min(float(OPENSEARCH.timeout_s), MAX_OPENSEARCH_TIMEOUT_S))
        self._requests = requests
        self._embed_session = requests.Session()
        self._search_session = requests.Session()
        self._rerank_session = requests.Session()
        no_retry = Retry(total=0, connect=0, read=0, redirect=0, status=0)
        for session in (self._embed_session, self._search_session, self._rerank_session):
            session.mount("http://", HTTPAdapter(max_retries=no_retry))
            session.mount("https://", HTTPAdapter(max_retries=no_retry))
        self._search = SocialOpenSearchClient(self.search_config, session=self._search_session)

    def vector_enabled(self) -> bool:
        return bool(self.embed_config.base_url)

    def embed_queries(self, queries: list[str]) -> list[list[float]]:
        if not queries:
            return []
        response = self._embed_session.post(
            self.embed_config.require_embed_url(),
            json={"model": self.embed_config.model, "input": queries},
            timeout=(3, MAX_EMBEDDING_TIMEOUT_S),
            allow_redirects=False,
        )
        response.raise_for_status()
        data = response.json().get("data")
        if not isinstance(data, list) or len(data) != len(queries):
            raise ValueError("embedding response count mismatch")
        data.sort(key=lambda row: int(row["index"]))
        vectors = [row["embedding"] for row in data]
        if any(len(vector) != self.embed_config.dim for vector in vectors):
            raise ValueError("embedding response dimension mismatch")
        return vectors

    def search_many(self, operations: list[dict[str, Any]]) -> list[dict[str, Any] | Exception]:
        from social_media_service.modules.social.infrastructure.opensearch import parse_search_hits

        index = self.search_config.index
        body = "".join(
            '{"index":' + json.dumps(index) + "}\n"
            + json.dumps(operation["body"], separators=(",", ":")) + "\n"
            for operation in operations
        )
        payload = self._search._request(
            "POST", "_msearch", data=body,
            headers={"Content-Type": "application/x-ndjson"},
            allow_redirects=False,
        )
        responses = payload.get("responses") if payload else None
        if not isinstance(responses, list) or len(responses) != len(operations):
            raise ValueError("OpenSearch msearch response count mismatch")
        parsed: list[dict[str, Any] | Exception] = []
        for response in responses:
            try:
                if not isinstance(response, dict) or response.get("error"):
                    raise ValueError("OpenSearch subquery failed")
                parsed.append(parse_search_hits(response))
            except Exception as exc:  # bounded per-operation degradation
                parsed.append(exc)
        return parsed

    def fetch_content(self, hits: list[dict[str, Any]], context: RequestContext,
                      query_authors: dict[str, str | None] | None = None) -> dict[tuple[str, str], dict[str, Any]]:
        """Fetch at most 300 candidate rows in one explicit read-only transaction."""
        from social_media_service.modules.social.domain.platforms import PLATFORMS
        from social_media_service.modules.social.infrastructure.db import dict_cursor, get_connection

        query_authors = query_authors or {}
        by_table: dict[str, dict[str, Any]] = defaultdict(lambda: {"general": set(), "authors": defaultdict(set)})
        for hit in hits[:MAX_RAW_CANDIDATES]:
            table, pk = str(hit.get("table", "")), str(hit.get("pk", ""))
            if table not in PLATFORMS or not pk:
                continue
            subquery_ids = hit.get("subquery_ids", set())
            unscoped = any(query_authors.get(sid) is None for sid in subquery_ids)
            if unscoped:
                by_table[table]["general"].add(pk)
            for sid in subquery_ids:
                author = query_authors.get(sid)
                if author is not None:
                    by_table[table]["authors"][author].add(pk)
        if not by_table:
            return {}

        conn = get_connection()
        content: dict[tuple[str, str], dict[str, Any]] = {}
        discard_connection = False
        cur = None
        try:
            cur = dict_cursor(conn)
            cur.execute("BEGIN READ ONLY")
            cur.execute(
                "SELECT set_config('statement_timeout', %s, true), "
                "set_config('lock_timeout', %s, true)",
                (f"{_db_timeout_ms()}ms", f"{DB_LOCK_TIMEOUT_MS}ms"),
            )
            for table, grouped in by_table.items():
                spec = PLATFORMS[table]
                general_pks = grouped["general"]
                author_groups = grouped["authors"] if spec.author_col else {}
                url_expr = spec.url_col or f"{spec.pk_col}::text"
                timestamp_expr = spec.timestamp_col or "NULL"
                author_expr = spec.author_col or "NULL"
                extras: list[tuple[str, str]] = []
                for col, alias in (
                    (spec.hashtags_col, "hashtags"), (spec.language_col, "language"),
                    (spec.verified_col, "is_verified"), (spec.importance_col, "importance_score"),
                ):
                    if col:
                        extras.append((col, alias))
                extras.extend((col, f"eng_{name}") for name, col in spec.engagement_cols.items())
                extra_sql = "".join(f", {col} AS {alias}" for col, alias in extras)
                alternatives: list[str] = []
                params: list[Any] = []
                if general_pks:
                    alternatives.append(f"{spec.pk_col}::text = ANY(%s)")
                    params.append(list(general_pks))
                for author, pks in author_groups.items():
                    alternatives.append(f"({spec.pk_col}::text = ANY(%s) AND lower({spec.author_col}) = lower(%s))")
                    params.extend((list(pks), author))
                if not alternatives:
                    continue
                predicates = ["(" + " OR ".join(alternatives) + ")"]
                if context.scope.strict:
                    if (not spec.timestamp_col or spec.timestamp_is_estimated
                            or spec.timestamp_missing or (spec.timestamp_precision == "date_only"
                            and not context.scope.allow_day_precision)):
                        continue
                    predicates.append(f"{spec.timestamp_col} IS NOT NULL")
                    start, end = context.scope.start_utc, context.scope.end_utc or context.as_of
                    if start:
                        predicates.append(f"{spec.timestamp_col} >= %s")
                        params.append(start)
                    predicates.append(f"{spec.timestamp_col} < %s")
                    params.append(end)
                elif context.scope.start_utc and spec.timestamp_col:
                    predicates.append(f"({spec.timestamp_col} IS NULL OR {spec.timestamp_col} >= %s)")
                    params.append(context.scope.start_utc)
                if not context.scope.strict and context.scope.end_utc and spec.timestamp_col:
                    predicates.append(f"({spec.timestamp_col} IS NULL OR {spec.timestamp_col} < %s)")
                    params.append(context.scope.end_utc)
                sql = (
                    f"SELECT {spec.pk_col}::text AS pk, LEFT({spec.text_expr()}, 12000) AS text, "
                    f"{url_expr} AS url, {author_expr} AS author, {timestamp_expr} AS ts{extra_sql} "
                    f"FROM {table} WHERE {' AND '.join(predicates)} LIMIT %s"
                )
                cur.execute(sql, (*params, MAX_RAW_CANDIDATES))
                for row in cur.fetchall():
                    engagement = {
                        alias[4:]: row[alias] for _, alias in extras
                        if alias.startswith("eng_") and row.get(alias) is not None
                    }
                    content[(table, str(row["pk"]))] = {
                        "text": row.get("text") or "", "url": row.get("url"),
                        "author": row.get("author"), "timestamp": row.get("ts"),
                        "platform": spec.platform, "hashtags": row.get("hashtags"),
                        "language": row.get("language"), "is_verified": row.get("is_verified"),
                        "importance_score": row.get("importance_score"),
                        "engagement": engagement or None,
                        "timestamp_is_estimated": spec.timestamp_is_estimated,
                        "timestamp_precision": spec.timestamp_precision,
                    }
        finally:
            # Pooled connections are autocommit; rollback ends the explicit
            # transaction and clears SET LOCAL before the connection is returned.
            if cur is not None:
                try:
                    cur.close()
                except Exception:
                    pass
            try:
                with conn.cursor() as cleanup_cur:
                    cleanup_cur.execute("ROLLBACK")
            except Exception:
                discard_connection = True
                pool = getattr(conn, "_pool", None)
                raw_conn = getattr(conn, "_conn", None)
                if pool is not None and raw_conn is not None:
                    pool.putconn(raw_conn, close=True)
                else:
                    try:
                        getattr(conn, "_conn", conn).close()
                    except Exception:
                        pass
            if not discard_connection:
                conn.close()
        return content

    def closest_author(self, table: str, author: str) -> str | None:
        """The existing author name on `table` closest to `author` (difflib ratio >= AUTHOR_MATCH_CUTOFF), or None.

        Used only when the exact (case-insensitive) name has no posts, so a typo such as "Rationl314159"
        still finds "Rational314159". Distinct names are cached per table for AUTHOR_CACHE_TTL_S.
        """
        import difflib
        names = self._author_names(table)
        if not names:
            return None
        wanted = author.lstrip("@").casefold()
        match = difflib.get_close_matches(wanted, list(names), n=1, cutoff=AUTHOR_MATCH_CUTOFF)
        return names[match[0]] if match else None

    def _author_names(self, table: str) -> dict[str, str]:
        """casefolded name -> most frequent original spelling, for one platform table (cached)."""
        from social_media_service.modules.social.domain.platforms import PLATFORMS
        from social_media_service.modules.social.infrastructure.db import dict_cursor, get_connection
        spec = PLATFORMS.get(table)
        if spec is None or not spec.author_col:
            return {}
        cached = _AUTHOR_CACHE.get(table)
        if cached and cached[0] > _monotonic():
            return cached[1]
        conn = get_connection()
        cur = None
        discard_connection = False
        names: dict[str, str] = {}
        try:
            cur = dict_cursor(conn)
            cur.execute("BEGIN READ ONLY")
            cur.execute("SELECT set_config('statement_timeout', %s, true)", (f"{AUTHOR_LIST_TIMEOUT_MS}ms",))
            cur.execute(f"SELECT {spec.author_col} AS a, count(*) AS n FROM {table} "
                        f"WHERE {spec.author_col} IS NOT NULL AND {spec.author_col} <> '' GROUP BY 1")
            best: dict[str, tuple[int, str]] = {}
            for row in cur.fetchall():
                original = str(row["a"]).lstrip("@")
                key = original.casefold()
                if key not in best or row["n"] > best[key][0]:
                    best[key] = (row["n"], original)
            names = {k: v for k, (_, v) in best.items()}
        finally:
            if cur is not None:
                try:
                    cur.close()
                except Exception:
                    pass
            try:
                with conn.cursor() as cleanup_cur:
                    cleanup_cur.execute("ROLLBACK")
            except Exception:
                discard_connection = True
                pool = getattr(conn, "_pool", None)
                raw_conn = getattr(conn, "_conn", None)
                if pool is not None and raw_conn is not None:
                    pool.putconn(raw_conn, close=True)
                else:
                    try:
                        getattr(conn, "_conn", conn).close()
                    except Exception:
                        pass
            if not discard_connection:
                conn.close()
        _AUTHOR_CACHE[table] = (_monotonic() + AUTHOR_CACHE_TTL_S, names)
        return names

    def _author_predicates(self, spec: Any, author: str, context: RequestContext) -> tuple[list[str], list[Any]]:
        predicates = [f"lower({spec.author_col}) = lower(%s)", f"{spec.timestamp_col} IS NOT NULL"]
        params: list[Any] = [author]
        if context.scope.strict:
            if context.scope.start_utc:
                predicates.append(f"{spec.timestamp_col} >= %s")
                params.append(context.scope.start_utc)
            predicates.append(f"{spec.timestamp_col} < %s")
            params.append(context.scope.end_utc or context.as_of)
        else:
            predicates.append(f"{spec.timestamp_col} < %s")
            params.append(context.as_of)
        return predicates, params

    def count_author_posts(self, table: str, author: str, context: RequestContext) -> int | None:
        """Bounded count of one author's posts in the listing window (same filters as list_author_pks).

        Counts at most COUNT_CAP + 1 rows under the 2 s statement timeout; None when the table has no
        author/timestamp column, the count reaches the cap, or the query fails/times out.
        """
        from social_media_service.modules.social.domain.platforms import PLATFORMS
        from social_media_service.modules.social.infrastructure.db import dict_cursor, get_connection
        spec = PLATFORMS.get(table)
        if spec is None or not spec.author_col or not spec.timestamp_col:
            return None
        predicates, params = self._author_predicates(spec, author, context)
        sql = (f"SELECT count(*) AS n FROM (SELECT 1 FROM {table} WHERE {' AND '.join(predicates)} "
               f"LIMIT %s) t")
        conn = get_connection()
        cur = None
        discard_connection = False
        try:
            cur = dict_cursor(conn)
            cur.execute("BEGIN READ ONLY")
            cur.execute(
                "SELECT set_config('statement_timeout', %s, true), set_config('lock_timeout', %s, true)",
                (f"{_db_timeout_ms()}ms", f"{DB_LOCK_TIMEOUT_MS}ms"),
            )
            cur.execute(sql, (*params, COUNT_CAP + 1))
            row = cur.fetchone()
            n = int(row["n"]) if row else 0
            return n if n <= COUNT_CAP else None
        finally:
            if cur is not None:
                try:
                    cur.close()
                except Exception:
                    pass
            try:
                with conn.cursor() as cleanup_cur:
                    cleanup_cur.execute("ROLLBACK")
            except Exception:
                discard_connection = True
                pool = getattr(conn, "_pool", None)
                raw_conn = getattr(conn, "_conn", None)
                if pool is not None and raw_conn is not None:
                    pool.putconn(raw_conn, close=True)
                else:
                    try:
                        getattr(conn, "_conn", conn).close()
                    except Exception:
                        pass
            if not discard_connection:
                conn.close()

    def list_author_pks(self, table: str, author: str, context: RequestContext, limit: int,
                        after: tuple[datetime, str] | None = None) -> list[str]:
        """Newest-first primary keys of one author's posts on one platform (case-insensitive author).

        Order is (timestamp DESC, pk DESC) and ``after=(timestamp, pk)`` returns only rows strictly after
        that key (keyset pagination). Read-only and bounded like fetch_content. A strict time scope is
        respected; otherwise no window is applied, so "latest posts" means the newest posts the corpus holds.
        """
        from social_media_service.modules.social.domain.platforms import PLATFORMS
        from social_media_service.modules.social.infrastructure.db import dict_cursor, get_connection
        spec = PLATFORMS.get(table)
        if spec is None or not spec.author_col or not spec.timestamp_col:
            return []
        predicates, params = self._author_predicates(spec, author, context)
        if after is not None:
            predicates.append(f"({spec.timestamp_col}, {spec.pk_col}) < (%s, %s)")
            params.extend(after)
        sql = (f"SELECT {spec.pk_col}::text AS pk FROM {table} WHERE {' AND '.join(predicates)} "
               f"ORDER BY {spec.timestamp_col} DESC, {spec.pk_col} DESC LIMIT %s")
        conn = get_connection()
        cur = None
        discard_connection = False
        try:
            cur = dict_cursor(conn)
            cur.execute("BEGIN READ ONLY")
            cur.execute(
                "SELECT set_config('statement_timeout', %s, true), set_config('lock_timeout', %s, true)",
                (f"{_db_timeout_ms()}ms", f"{DB_LOCK_TIMEOUT_MS}ms"),
            )
            cur.execute(sql, (*params, max(1, min(int(limit), MAX_EVIDENCE + 1))))
            return [str(row["pk"]) for row in cur.fetchall()]
        finally:
            if cur is not None:
                try:
                    cur.close()
                except Exception:
                    pass
            try:
                with conn.cursor() as cleanup_cur:
                    cleanup_cur.execute("ROLLBACK")
            except Exception:
                discard_connection = True
                pool = getattr(conn, "_pool", None)
                raw_conn = getattr(conn, "_conn", None)
                if pool is not None and raw_conn is not None:
                    pool.putconn(raw_conn, close=True)
                else:
                    try:
                        getattr(conn, "_conn", conn).close()
                    except Exception:
                        pass
            if not discard_connection:
                conn.close()

    def rerank(self, query: str, documents: list[str]) -> list[dict[str, Any]]:
        if not documents or not self.embed_config.rerank_url:
            return []
        response = self._rerank_session.post(
            self.embed_config.require_rerank_url(),
            json={"model": self.embed_config.rerank_model, "query": query, "documents": documents},
            timeout=(3, MAX_RERANK_TIMEOUT_S),
            allow_redirects=False,
        )
        response.raise_for_status()
        result = response.json().get("results", [])
        return result if isinstance(result, list) else []

    def close(self) -> None:
        for session in (self._embed_session, self._search_session, self._rerank_session):
            session.close()


def _failure(context: RequestContext, status: BranchStatus, *limitations: str) -> BranchResult:
    return BranchResult(source="social", status=status, limitations=tuple(limitations))


def _resumable(result: BranchResult, cursor: str | None, reason: str | None = None) -> BranchResult:
    """Mark a failed/exhausted branch resumable: re-offer the incoming cursor (or a fresh empty one)."""
    if reason is None:
        reason = "budget" if result.status == BranchStatus.BUDGET_EXHAUSTED else "error"
    keep = cursor if decode_cursor(cursor, source="social") is not None else exclude_cursor("social", (), 0)
    return result.model_copy(update={"continuation": keep, "incomplete_reason": reason})


_LISTING_WORDS = re.compile(r"\b(latest|recent|newest|most recent|last)\b", re.I)
_LISTING_COUNT = re.compile(r"\b(\d{1,2})\s+(?:latest\s+|recent\s+|new\s+)?(?:x\s+)?(?:posts?|tweets?|messages?|updates?|videos?|reels?|stories)\b", re.I)
DEFAULT_LISTING_SIZE = 10


def _platform_label(table: str) -> str:
    """"telegram_posts" -> "Telegram", "youtube_comments" -> "YouTube comments" (for user-facing notes)."""
    base, _, kind = table.partition("_")
    name = {"youtube": "YouTube", "linkedin": "LinkedIn"}.get(base, base.capitalize())
    return name if kind in ("", "posts") else f"{name} {kind}"
# Page requests that name a count without a noun: "next 20", "another 5", "20 more".
_PAGE_COUNT = re.compile(r"\b(?:next|another|other|more|further)\s+(\d{1,2})\b|\b(\d{1,2})\s+more\b", re.I)
_PLATFORM_ALIASES: dict[str, tuple[str, ...]] = {
    "x": ("twitter",), "x.com": ("twitter",), "twitter.com": ("twitter",), "tweet": ("twitter",), "tweets": ("twitter",),
    "ig": ("instagram",), "insta": ("instagram",), "fb": ("facebook",), "meta": ("facebook",),
    "youtube": ("youtube_video", "youtube_comment"), "yt": ("youtube_video", "youtube_comment"),
    "tg": ("telegram",), "snap": ("snapchat",),
}
AUTHOR_MATCH_CUTOFF = 0.85       # difflib ratio; "Rationl314159" vs "Rational314159" = 0.96, "rational" vs "rationalism" = 0.84 (rejected)
AUTHOR_CACHE_TTL_S = 1800.0
AUTHOR_LIST_TIMEOUT_MS = 10000
COUNT_CAP = 10000                # author_listing estimated_total: counts stop here (then total is unknown)
_SAFE_ID = re.compile(r"^[A-Za-z0-9_.\-]{1,200}$")
_AUTHOR_CACHE: dict[str, tuple[float, dict[str, str]]] = {}


def _listing_size(context: RequestContext) -> int | None:
    """How many of an author's newest posts the user asked for, or None when it is not a listing request."""
    text = f"{context.submitted_query} {context.standalone_query or ''}"
    # The current message wins over the stored question: on a continue the standalone query is the goal's original
    # ("all the X posts by @x"), so "give next 20" must be read from the message itself.
    count = None
    for part in (context.submitted_query or "", context.standalone_query or ""):
        count = _LISTING_COUNT.search(part) or _PAGE_COUNT.search(part)
        if count:
            break
    if not count and not _LISTING_WORDS.search(text):
        return None
    n = int(next(g for g in count.groups() if g)) if count else DEFAULT_LISTING_SIZE
    return max(1, min(n, MAX_EVIDENCE))


class SocialAdapter:
    def __init__(self, *, scheduler: BoundedIOScheduler | None = None,
                 runtime_factory: Callable[[], Any] | None = None) -> None:
        self._scheduler = scheduler or get_default_scheduler()
        self._runtime_factory = runtime_factory or _SocialRuntime

    async def retrieve(self, plan: SourcePlan, context: RequestContext,
                       budget: RequestBudget, cursor: str | None = None) -> BranchResult:
        """Retrieve one page. ``cursor`` is the ``continuation`` of this branch's previous page (opaque;
        omitted/invalid/foreign -> first page). Failed or timed-out branches come back resumable: the
        incoming cursor (or a fresh empty one) in ``continuation`` and ``incomplete_reason`` set."""
        if plan.source != "social":
            return _failure(context, BranchStatus.PARTIAL, "Social adapter received a non-Social plan.")
        try:
            budget.ensure_time()
        except BudgetExceeded:
            return _resumable(_failure(context, BranchStatus.BUDGET_EXHAUSTED, "Social retrieval did not start before the request reserve."), cursor)
        timeout = budget.remaining_seconds - budget.reserve_seconds
        if timeout <= 0:
            return _resumable(_failure(context, BranchStatus.BUDGET_EXHAUSTED, "Social retrieval did not start before the request reserve."), cursor)
        try:
            result = await self._scheduler.run_leaf(
                str(context.request_id), self._retrieve_sync, plan, context, cursor,
                timeout_s=timeout,
            )
        except (asyncio.TimeoutError, SchedulerCapacityError):
            return _resumable(_failure(context, BranchStatus.BUDGET_EXHAUSTED, "Bounded Social retrieval capacity or deadline was exhausted.", ), cursor, "timeout")
        return _resumable(result, cursor) if result.status in (BranchStatus.DEPENDENCY_ERROR, BranchStatus.BUDGET_EXHAUSTED) else result

    async def fetch_items(self, ids: Sequence[str], context: RequestContext, budget: RequestBudget | None = None,
                          *, allowed_tables: Collection[str] | None = None,
                          subquery_id: str = "refetch") -> list[EvidenceItem]:
        """Re-read previously returned posts by native id ("table:pk"); no search is run.

        Only the existing bounded content fetch (``fetch_content``) is used, with ``context`` supplying the
        time scope (a strict scope is enforced as for retrieval). The caller must already have checked the
        Social entitlement for the current user; ids whose table is unknown, has no searchable corpus, is not
        in ``allowed_tables`` (when given) or is malformed are dropped. Order follows ``ids``.
        """
        timeout = 30.0 if budget is None else max(0.0, budget.remaining_seconds - budget.reserve_seconds)
        return await self._scheduler.run_leaf(
            str(context.request_id), self._fetch_items_sync, tuple(ids), context, allowed_tables, subquery_id,
            timeout_s=timeout,
        )

    def _fetch_items_sync(self, ids: tuple[str, ...], context: RequestContext,
                          allowed_tables: Collection[str] | None, subquery_id: str) -> list[EvidenceItem]:
        from social_media_service.modules.social.domain.platforms import EMPTY_PLATFORMS, PLATFORMS

        wanted: dict[tuple[str, str], None] = {}
        for native in ids:
            table, _, pk = str(native).partition(":")
            if (table not in PLATFORMS or table in EMPTY_PLATFORMS or not _SAFE_ID.match(pk)
                    or (allowed_tables is not None and table not in allowed_tables)):
                continue
            wanted.setdefault((table, pk))
        if not wanted:
            return []
        runtime = self._runtime_factory()
        try:
            hits = [{"table": t, "pk": pk, "score": 0.0, "subquery_ids": {subquery_id}} for t, pk in wanted]
            content = runtime.fetch_content(hits, context, {})
        finally:
            try:
                runtime.close()
            except Exception:
                logger.debug("Social request-local client cleanup failed")
        items: list[EvidenceItem] = []
        for key in wanted:
            row = content.get(key)
            if not row or not str(row.get("text") or "").strip():
                continue
            timestamp, precision = _time_value(row.get("timestamp"))
            if row.get("timestamp_is_estimated"):
                precision = TimestampPrecision.ESTIMATED
            elif row.get("timestamp_precision") == "date_only" and precision == TimestampPrecision.VERIFIED:
                precision = TimestampPrecision.DAY
            items.append(EvidenceItem(
                id=f"S-{len(items) + 1:03d}", source="social", native_id=f"{key[0]}:{key[1]}",
                title="", url=safe_source_url(row.get("url")), text=str(row["text"])[:12000],
                published_at=timestamp, timestamp_precision=precision, subquery_id=subquery_id,
                metadata={"platform": row.get("platform"), "author": row.get("author"),
                          "is_verified": row.get("is_verified"), "hashtags": row.get("hashtags"),
                          "language": row.get("language"), "engagement": row.get("engagement")},
            ))
        return items

    def _author_listing(self, plan: SourcePlan, context: RequestContext, runtime: Any,
                        query_platforms: dict[str, tuple[str, ...]], limitations: list[str], n: int,
                        cursor: str | None = None) -> BranchResult:
        """Answer "latest N posts from @author" from the database, newest first, instead of a relevance search.

        Keyset-paginated on (timestamp DESC, pk DESC). ``cursor`` (a ``keyset`` cursor from the previous
        page's ``continuation``) restores the author as matched, the time window and the last position
        per (subquery, table); the page is the next rows strictly after those keys. Each table is read
        with n+1 rows so ``has_more`` is exact; ``estimated_total`` is a bounded count taken on page one.
        """
        limitations = [value for value in limitations if not value.startswith("Author-scoped Social results are a bounded")]
        page = decode_cursor(cursor, source="social", kind="keyset")
        if page is not None:
            listing_scope = context.model_copy(update={"scope": context.scope.model_copy(
                update={"start_utc": page.start, "end_utc": page.end, "strict": page.strict})})
        else:
            listing_scope = context if context.scope.strict else context.model_copy(
                update={"scope": context.scope.model_copy(update={"start_utc": None, "end_utc": None})})
        positions: dict[str, tuple[datetime, str]] = dict(page.positions) if page else {}
        hits: list[dict[str, Any]] = []
        authors = {query.id: (page.authors.get(query.id) if page else None) or query.author for query in plan.subqueries}
        overflow = False
        for query in plan.subqueries:
            if not query.author:
                continue
            tables = query_platforms.get(query.id, ())

            def list_pks(table: str, author: str) -> list[str]:
                after = positions.get(f"{query.id}|{table}")
                extra = {"after": after} if after else {}
                return runtime.list_author_pks(table, author, listing_scope, n + 1, **extra)

            found: list[tuple[str, str]] = []
            failed: list[str] = []
            for table in tables:
                # One slow or failing table must not discard the others' posts (2026-10-22: a 2 s timeout on
                # telegram_posts, whose lower(channel_name) has no index, failed "posts of @ArianaNews_" while
                # twitter_posts had 11). It is skipped and named; the branch fails only if every table did.
                try:
                    pks = list_pks(table, authors[query.id])
                except Exception as exc:
                    logger.warning("Social author listing failed on %s (%s)", table, type(exc).__name__)
                    failed.append(table)
                    continue
                overflow = overflow or len(pks) > n
                found.extend((table, pk) for pk in pks)
            if failed and len(failed) == len(tables):
                raise RuntimeError("author listing failed on every platform")
            if failed:
                names = ", ".join(_platform_label(t) for t in failed)
                limitations.append(f"{names} could not be searched in time; posts there may be missing.")
            closest = getattr(runtime, "closest_author", None)
            if not found and closest is not None and page is None:
                # No exact (case-insensitive) match: try the closest existing name on each requested platform.
                for table in tables:
                    try:
                        close = closest(table, query.author)
                    except Exception as exc:  # name lookup is best effort; never fail the branch on it
                        logger.warning("Social author lookup failed (%s)", type(exc).__name__)
                        close = None
                    if close and close.casefold() != query.author.lstrip("@").casefold():
                        try:
                            pks = list_pks(table, close)
                        except Exception as exc:
                            logger.warning("Social author listing failed on %s (%s)", table, type(exc).__name__)
                            continue
                        if pks:
                            limitations.append(f"No posts by @{query.author.lstrip('@')} were found; showing @{close}, "
                                               f"the closest matching account name. Check the handle.")
                            authors[query.id] = close
                            overflow = overflow or len(pks) > n
                            found = [(table, pk) for pk in pks]
                            break
            for table, pk in found:
                hits.append({"table": table, "pk": pk, "score": 0.0, "subquery_ids": {query.id}})
        content = runtime.fetch_content(hits, listing_scope, authors) if hits else {}
        rows: list[tuple[dict[str, Any], str]] = []
        seen: set[tuple[str, str]] = set()
        for hit in hits:
            key = (hit["table"], hit["pk"])
            row = content.get(key)
            if key in seen or not row or not str(row.get("text") or "").strip():
                continue
            seen.add(key)
            timestamp, precision = _time_value(row.get("timestamp"))
            if row.get("timestamp_is_estimated"):
                precision = TimestampPrecision.ESTIMATED
            elif row.get("timestamp_precision") == "date_only" and precision == TimestampPrecision.VERIFIED:
                precision = TimestampPrecision.DAY
            hit.update(row)
            hit["timestamp"], hit["timestamp_precision_enum"] = timestamp, precision
            rows.append((hit, next(iter(hit["subquery_ids"]))))
        # Stable sort: ties keep each table's own (timestamp, pk) DESC order, so every table's returned rows
        # stay a prefix of its ordering and the per-table last key is a valid keyset position.
        rows.sort(key=lambda item: item[0]["timestamp"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        has_more = len(rows) > n or overflow
        rows = rows[:n]
        listed = ", ".join(sorted({f"@{str(a).lstrip('@')}" for a in authors.values() if a}))
        if not rows:
            return BranchResult(source="social", status=BranchStatus.NO_HITS,
                                limitations=tuple(dict.fromkeys(limitations + [f"No posts by {listed} were found on the requested platforms."])),
                                metrics={"author_listing": True, "evidence_count": 0},
                                estimated_total=page.total if page else None)
        evidence = tuple(EvidenceItem(
            id=f"S-{index:03d}", source="social", native_id=f"{hit['table']}:{hit['pk']}",
            title="", url=safe_source_url(hit.get("url")), text=str(hit["text"])[:12000],
            published_at=hit["timestamp"], timestamp_precision=hit["timestamp_precision_enum"], subquery_id=sid,
            metadata={"platform": hit.get("platform"), "author": hit.get("author"),
                      "is_verified": hit.get("is_verified"), "hashtags": hit.get("hashtags"),
                      "language": hit.get("language"), "engagement": hit.get("engagement")},
        ) for index, (hit, sid) in enumerate(rows, 1))
        total = page.total if page else self._listing_total(runtime, plan, query_platforms, authors, listing_scope)
        continuation = None
        if has_more:
            for hit, sid in rows:
                if hit["timestamp"] is not None:
                    positions[f"{sid}|{hit['table']}"] = (hit["timestamp"], hit["pk"])
            scope = listing_scope.scope
            continuation = encode_cursor(PageCursor(
                kind="keyset", source="social", strict=scope.strict, start=scope.start_utc, end=scope.end_utc,
                authors={sid: a for sid, a in authors.items() if a}, positions=positions, total=total))
        if page:
            note = f"Listed the next {len(evidence)} posts by {listed}, newest first, after the previous page (author listing, not a relevance search)."
        else:
            note = f"Listed the {len(evidence)} newest posts by {listed}, newest first (author listing, not a relevance search)."
        return BranchResult(
            source="social", status=BranchStatus.COMPLETE, evidence=evidence,
            limitations=tuple(dict.fromkeys(limitations + [note])),
            covered_subqueries=tuple(dict.fromkeys(item.subquery_id for item in evidence)),
            metrics={"author_listing": True, "evidence_count": len(evidence), "requested": n},
            has_more=has_more, estimated_total=total, continuation=continuation,
        )

    @staticmethod
    def _listing_total(runtime: Any, plan: SourcePlan, query_platforms: dict[str, tuple[str, ...]],
                       authors: dict[str, str | None], scope_context: RequestContext) -> int | None:
        """Sum of bounded per-(table, author) counts over the listing window; None unless every count is known."""
        counter = getattr(runtime, "count_author_posts", None)
        if counter is None:
            return None
        total, counted = 0, set()
        try:
            for query in plan.subqueries:
                author = authors.get(query.id)
                for table in query_platforms.get(query.id, ()):
                    if not author or (table, author.casefold()) in counted:
                        continue
                    counted.add((table, author.casefold()))
                    count = counter(table, author, scope_context)
                    if count is None:
                        return None
                    total += int(count)
        except Exception as exc:  # an estimate must never fail the page
            logger.warning("Social listing count failed (%s)", type(exc).__name__)
            return None
        return total

    def _retrieve_sync(self, plan: SourcePlan, context: RequestContext, cursor: str | None = None) -> BranchResult:
        limitations: list[str] = []
        if any(query.author for query in plan.subqueries):
            limitations.append(
                "Author-scoped Social results are a bounded relevance sample and cannot list every matching post."
            )
        try:
            from social_media_service.modules.social.domain.platforms import EMPTY_PLATFORMS, PLATFORMS
            from social_media_service.modules.social.infrastructure.opensearch import build_bm25_query, build_vector_query
        except Exception as exc:
            logger.warning("Social retrieval modules unavailable (%s)", type(exc).__name__)
            return _failure(context, BranchStatus.DEPENDENCY_ERROR, "Social retrieval dependencies are unavailable.")

        all_platforms = tuple(PLATFORMS)
        aliases: dict[str, list[str]] = defaultdict(list)
        for table, spec in PLATFORMS.items():
            aliases[spec.platform.casefold()].append(table)
        # Everyday names the planner and users write ("X", "IG", "YouTube") -> canonical platform names.
        for common, canonical in _PLATFORM_ALIASES.items():
            for target in canonical:
                for table, spec in PLATFORMS.items():
                    if spec.platform == target and table not in aliases[common]:
                        aliases[common].append(table)
        query_platforms: dict[str, tuple[str, ...]] = {}
        for query in plan.subqueries:
            requested = tuple(query.platforms)
            selected_list: list[str] = []
            unknown: list[str] = []
            for value in requested:
                if value in PLATFORMS or value in EMPTY_PLATFORMS:
                    resolved = [value]
                else:
                    resolved = aliases.get(value.casefold(), [])
                if not resolved:
                    unknown.append(value)
                for table in resolved:
                    if table not in selected_list:
                        selected_list.append(table)
            if unknown:
                return _failure(context, BranchStatus.PARTIAL, "Requested Social platform is unsupported; no unrelated platform was searched.")
            selected = tuple(selected_list) if requested else all_platforms
            if query.author:
                supported = tuple(table for table in selected if table in PLATFORMS and PLATFORMS[table].author_col)
                skipped = len(selected) - len(supported)
                if skipped:
                    limitations.append(
                        f"Author filter for subquery {query.id} was unsupported on {skipped} requested Social platform(s); those were skipped."
                    )
                selected = supported
            if any(table in EMPTY_PLATFORMS for table in selected):
                limitations.append("One or more requested Social platforms are known to have no searchable corpus.")
            query_platforms[query.id] = tuple(table for table in selected if table in PLATFORMS)

        if not any(query_platforms.values()):
            status = BranchStatus.PARTIAL if limitations or any(q.author for q in plan.subqueries) else BranchStatus.NO_HITS
            return _failure(context, status, *limitations, "No requested Social platform had a supported searchable author field.")

        runtime = None
        try:
            runtime = self._runtime_factory()
            listing_n = _listing_size(context) if any(q.author for q in plan.subqueries) else None
            if listing_n:
                return self._author_listing(plan, context, runtime, query_platforms, limitations, listing_n, cursor)
            page = decode_cursor(cursor, source="social", kind="exclude")
            excluded = frozenset(page.ids) if page else frozenset()
            lane_offset = page.offset if page else 0
            vector_enabled = bool(runtime.vector_enabled())
            vectors: list[list[float]] = []
            if vector_enabled:
                try:
                    vectors = runtime.embed_queries([query.semantic_query for query in plan.subqueries])
                except Exception as exc:
                    limitations.append("Social semantic retrieval was unavailable; keyword retrieval was used where possible.")
                    logger.warning("Social embedding attempt failed (%s)", type(exc).__name__)
            else:
                limitations.append("Social embeddings are not configured; keyword retrieval was used.")

            date_range = _scope_dates(context)
            operations: list[dict[str, Any]] = []
            operation_keys: list[tuple[str, str, str]] = []
            requested_pairs = [(query, table) for query in plan.subqueries for table in query_platforms[query.id]]
            lanes_per_pair = (2 if vectors else 1)
            per_operation = min(30, max(1, MAX_RAW_CANDIDATES // max(1, len(requested_pairs) * lanes_per_pair)))
            for query_index, query in enumerate(plan.subqueries):
                for table in query_platforms[query.id]:
                    if vectors:
                        vector_body = build_vector_query(
                            vectors[query_index], size=per_operation + lane_offset, platforms=[table],
                            date_range=(None, None) if context.scope.strict else date_range,
                        )
                        vector_body["_source"] = ["table", "pk"]
                        operations.append({"body": vector_body})
                        if context.scope.strict:
                            operations[-1]["body"] = _strict_prefilter(operations[-1]["body"], context)
                        operation_keys.append((query.id, table, "vector"))
                    keyword_body = build_bm25_query(
                        query.keyword_query, size=per_operation + lane_offset, platforms=[table],
                        date_range=(None, None) if context.scope.strict else date_range,
                    )
                    keyword_body["_source"] = ["table", "pk"]
                    operations.append({"body": keyword_body})
                    if context.scope.strict:
                        operations[-1]["body"] = _strict_prefilter(operations[-1]["body"], context)
                    operation_keys.append((query.id, table, "bm25"))
            raw_count = 0
            try:
                responses = runtime.search_many(operations)
            except Exception as exc:
                logger.warning("Social search attempt failed (%s)", type(exc).__name__)
                return _failure(context, BranchStatus.DEPENDENCY_ERROR, *limitations, "Social search dependency failed.")

            lane_hits: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
            successful = 0
            failed = 0
            lanes_full = False       # a lane filled its window, so deeper ranks may hold more
            for key, response in zip(operation_keys, responses):
                if isinstance(response, Exception):
                    failed += 1
                    continue
                successful += 1
                bounded_hits = response[lane_offset:lane_offset + per_operation]
                lane_hits[key].extend(bounded_hits)
                raw_count += len(bounded_hits)
                lanes_full = lanes_full or len(response) >= lane_offset + per_operation
            if successful == 0:
                return _failure(context, BranchStatus.DEPENDENCY_ERROR, *limitations, "Social search dependencies failed for all requested lanes.")
            if failed:
                limitations.append("Some Social search lanes failed; returned evidence is partial.")
            ranked: dict[tuple[str, str], dict[str, Any]] = {}
            for query in plan.subqueries:
                for table in query_platforms[query.id]:
                    combined: dict[str, dict[str, Any]] = {}
                    for lane in ("vector", "bm25"):
                        hits = lane_hits.get((query.id, table, lane), [])
                        for rank, hit in enumerate(hits, start=1):
                            pk = str(hit["pk"])
                            item = combined.setdefault(pk, {"table": table, "pk": pk, "score": 0.0, "subquery_ids": set(), "lanes": set()})
                            item["score"] += 1.0 / (60 + rank)
                            item["subquery_ids"].add(query.id)
                            item["lanes"].add(lane)
                    for item in combined.values():
                        key = (table, item["pk"])
                        current = ranked.get(key)
                        if current is None:
                            ranked[key] = item
                        else:
                            current["score"] += item["score"]
                            current["subquery_ids"].update(item["subquery_ids"])
                            current["lanes"].update(item["lanes"])
            fused = sorted(ranked.values(), key=lambda row: row["score"], reverse=True)[:MAX_CONTENT_CANDIDATES]
            fused = [hit for hit in fused if f"{hit['table']}:{hit['pk']}" not in excluded]

            def next_page(returned: tuple[str, ...], leftover: int) -> tuple[bool, str | None]:
                """(has_more, cursor): same rank window while candidates are left over, else the next window."""
                step = 0 if leftover else per_operation
                more = bool(leftover) or (lanes_full and lane_offset + step <= MAX_OFFSET and step > 0)
                ids = (*(page.ids if page else ()), *returned)[-MAX_EXCLUDED_IDS:]
                return more, exclude_cursor("social", ids, lane_offset + step) if more else None

            if not fused:
                status = BranchStatus.PARTIAL if limitations else BranchStatus.NO_HITS
                more, resume_cursor = next_page((), 0)
                return BranchResult(source="social", status=status, limitations=tuple(dict.fromkeys(limitations)), metrics={"raw_candidates": raw_count, "search_lanes_succeeded": successful, "search_lanes_failed": failed},
                                    has_more=more, continuation=resume_cursor, incomplete_reason="error" if failed else None)

            authors = {query.id: query.author for query in plan.subqueries}
            content = runtime.fetch_content(fused, context, authors)
            excluded_time = 0
            uncertain_time = 0
            candidates: list[dict[str, Any]] = []
            for hit in fused:
                row = content.get((hit["table"], hit["pk"]))
                if not row or not str(row.get("text") or "").strip():
                    continue
                matched_subqueries = {
                    sid for sid in hit.get("subquery_ids", ())
                    if authors.get(sid) is None or str(row.get("author") or "").casefold() == str(authors[sid]).casefold()
                }
                if not matched_subqueries:
                    continue
                hit["subquery_ids"] = matched_subqueries
                timestamp, precision = _time_value(row.get("timestamp"))
                if row.get("timestamp_is_estimated"):
                    precision = TimestampPrecision.ESTIMATED
                elif row.get("timestamp_precision") == "date_only" and precision == TimestampPrecision.VERIFIED:
                    precision = TimestampPrecision.DAY
                if precision != TimestampPrecision.VERIFIED:
                    uncertain_time += 1
                if context.scope.strict and not context.scope.admits(timestamp, precision):
                    excluded_time += 1
                    continue
                if timestamp is not None and timestamp >= context.as_of:
                    continue
                if timestamp is not None and not context.scope.contains(timestamp) and (context.scope.start_utc or context.scope.end_utc):
                    continue
                hit.update(row)
                hit["timestamp"] = timestamp
                hit["timestamp_precision_enum"] = precision
                candidates.append(hit)
            if excluded_time:
                limitations.append(f"Strict time scope excluded {excluded_time} Social candidates with uncertain or out-of-window timestamps.")
            if uncertain_time and not context.scope.strict:
                limitations.append(f"{uncertain_time} Social candidates have estimated, day-only, or unknown timestamps; their timing is not asserted as precise.")
            if not candidates:
                status = BranchStatus.PARTIAL if excluded_time or limitations else BranchStatus.NO_HITS
                return BranchResult(source="social", status=status, limitations=tuple(dict.fromkeys(limitations)), metrics={"raw_candidates": raw_count, "strict_time_excluded": excluded_time})

            # Reuse the native diversity and RRF-seed helpers only; the native
            # evidence builder (and its hidden retrying reranker) is intentionally bypassed.
            from social_media_service.modules.social.pipeline.evidence import _apply_diversity, _seed_relevance_from_rrf, _select_with_platform_quota
            pool_size = len(candidates)      # includes candidates the diversity cap drops: a later page can reach them
            candidates = _apply_diversity(candidates, {(h["table"], h["pk"]): h for h in candidates}, 3, 25)
            for item in candidates:
                item["rrf_score"] = item.get("score", 0.0)
            _seed_relevance_from_rrf(candidates)
            documents = [str(hit.get("text", ""))[:400] for hit in candidates]
            reranked: dict[int, float] = {}
            if documents:
                try:
                    # Rerank each candidate against the subquery that found it and keep its best score, as the
                    # News and SATP lanes do. One query of all subqueries joined together scored posts by stray
                    # token overlap ("Bla Bla Bla" 0.96 for a BLA subquery) and most on-topic posts near 0.
                    known = {query.id for query in plan.subqueries}
                    for query in plan.subqueries:
                        indexes = [i for i, hit in enumerate(candidates)
                                   if query.id in hit.get("subquery_ids", ()) or not known & set(hit.get("subquery_ids", ()))]
                        if not indexes:
                            continue
                        for item in runtime.rerank(query.semantic_query[:2000], [documents[i] for i in indexes]):
                            position = int(item.get("index", -1))
                            score = float(item.get("relevance_score", 0.0))
                            if 0 <= position < len(indexes) and math.isfinite(score):
                                index = indexes[position]
                                reranked[index] = max(score, reranked.get(index, float("-inf")))
                except Exception as exc:
                    limitations.append("Social reranking was unavailable; reciprocal-rank fusion ordering was retained.")
                    logger.warning("Social rerank attempt failed (%s)", type(exc).__name__)
            # Do not compare calibrated rerank scores with normalized RRF seeds.
            # Partial rerank batches retain one consistent RRF ranking scale.
            complete_rerank = len(reranked) == len(documents) and bool(documents)
            low_relevance = 0
            if complete_rerank:
                for index, hit in enumerate(candidates):
                    hit["relevance_score"] = reranked[index]
                # A post only the vector lane found must convince the reranker; one the keyword lane found contains the
                # search terms and stays, ranked by its score. The reranker scores topical posts far below 0.05 against a
                # broad subquery ("recent discussions about China on X": a China Daily editorial 0.035, Wang Yi meeting
                # Jordan's FM 0.001), so an absolute floor on everything left "no usable evidence" for such questions.
                # Without a full rerank nothing is dropped.
                kept = [hit for hit in candidates
                        if hit["relevance_score"] >= SOCIAL_MIN_RELEVANCE or "bm25" in hit.get("lanes", ())]
                low_relevance = len(candidates) - len(kept)
                candidates, pool_size = kept, pool_size - low_relevance
            for hit in candidates:
                timestamp = hit["timestamp"]
                # Frozen request clock; uncertain timestamps remain neutral.
                recency = 0.5 if hit["timestamp_precision_enum"] != TimestampPrecision.VERIFIED else math.pow(0.5, max(0.0, (context.as_of - timestamp).total_seconds() / 86400.0) / 10.0)
                recency_weight = 0.0 if context.scope.strict else 0.25
                hit["final_score"] = (1 - recency_weight) * hit["relevance_score"] + recency_weight * recency
            candidates.sort(key=lambda row: row["final_score"], reverse=True)
            candidates = _select_with_platform_quota(candidates, MAX_EVIDENCE, 3)

            by_subquery: dict[str, list[dict[str, Any]]] = {query.id: [] for query in plan.subqueries}
            for hit in candidates:
                for sid in hit.get("subquery_ids", ()):
                    if sid in by_subquery and hit not in by_subquery[sid]:
                        by_subquery[sid].append(hit)
            chosen: list[tuple[dict[str, Any], str]] = []
            seen: set[tuple[str, str]] = set()
            while len(chosen) < MAX_EVIDENCE:
                progressed = False
                for query in plan.subqueries:
                    bucket = by_subquery[query.id]
                    while bucket:
                        hit = bucket.pop(0)
                        key = (hit["table"], hit["pk"])
                        if key in seen:
                            continue
                        seen.add(key)
                        chosen.append((hit, query.id))
                        progressed = True
                        break
                    if len(chosen) >= MAX_EVIDENCE:
                        break
                if not progressed:
                    break
            evidence = tuple(EvidenceItem(
                id=f"S-{index:03d}", source="social", native_id=f"{hit['table']}:{hit['pk']}",
                title="", url=safe_source_url(hit.get("url")), text=str(hit["text"])[:12000],
                published_at=hit["timestamp"], timestamp_precision=hit["timestamp_precision_enum"],
                subquery_id=sid,
                metadata={"platform": hit.get("platform"), "author": hit.get("author"),
                          "is_verified": hit.get("is_verified"), "hashtags": hit.get("hashtags"),
                          "language": hit.get("language"), "engagement": hit.get("engagement"),
                          # Scoring inputs (citations.py): the reranker probability, only when the rerank ran
                          # for the whole pool (otherwise relevance_score is an RRF seed on another scale), and
                          # trust -- every Social source counts as trusted.
                          "relevance": float(hit["relevance_score"]) if complete_rerank else None,
                          "trusted": True},
            ) for index, (hit, sid) in enumerate(chosen, 1))
            leftover = max(0, pool_size - len(evidence))
            has_more, continuation = next_page(tuple(item.native_id for item in evidence), leftover) if evidence else (False, None)
            reason = "error" if failed else "cap" if leftover else None
            if reason == "cap" and not evidence:
                # Nothing on this page passed the relevance check, so resuming the same window would return the same
                # nothing ("continue" looped on "result cap reached"). Resume one window deeper, or claim no cap.
                deeper = lanes_full and lane_offset + per_operation <= MAX_OFFSET
                reason, has_more = ("cap", True) if deeper else (None, False)
                continuation = exclude_cursor("social", tuple(page.ids if page else ()), lane_offset + per_operation) if deeper else None
            elif reason and continuation is None:
                continuation = exclude_cursor("social", (*(page.ids if page else ()), *(i.native_id for i in evidence)), lane_offset)
            if not evidence:
                status = BranchStatus.PARTIAL if limitations else BranchStatus.NO_HITS
            elif failed or limitations or set(item.subquery_id for item in evidence) != {q.id for q in plan.subqueries}:
                status = BranchStatus.PARTIAL
            else:
                status = BranchStatus.COMPLETE
            return BranchResult(
                source="social", status=status, evidence=evidence,
                limitations=tuple(dict.fromkeys(limitations)),
                covered_subqueries=tuple(dict.fromkeys(item.subquery_id for item in evidence)),
                metrics={"raw_candidates": raw_count, "evidence_count": len(evidence),
                         "strict_time_excluded": excluded_time, "search_lanes_succeeded": successful,
                         "search_lanes_failed": failed, "uncertain_timestamps": uncertain_time,
                         "low_relevance_dropped": low_relevance},
                has_more=has_more, continuation=continuation, incomplete_reason=reason,
            )
        except Exception as exc:
            logger.warning("Social adapter failed (%s)", type(exc).__name__)
            return _failure(context, BranchStatus.DEPENDENCY_ERROR, *limitations, "Social retrieval dependency failed.")
        finally:
            if runtime is not None:
                try:
                    runtime.close()
                except Exception:
                    logger.debug("Social request-local client cleanup failed")


__all__ = ["SocialAdapter"]
