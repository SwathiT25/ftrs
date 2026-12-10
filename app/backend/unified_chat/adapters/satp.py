"""SATP lane for the News branch: hybrid search over the ``satp-v1`` index (South Asia Terrorism Portal).

Runs beside the News retrieval on the same OpenSearch cluster, embedder (bge-m3) and reranker, and returns
reranked hits that ``NewsAdapter`` appends to its own evidence as trusted items. A failure here never fails
the News branch: the adapter records a limitation and keeps its News evidence.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Collection, Mapping, Sequence

from ..contracts import RequestContext, SourcePlan, TimestampPrecision

logger = logging.getLogger(__name__)

SATP_TABLE_PREFIX = "satp_"
SATP_NATIVE_TABLE = "satp"            # native ids are "satp:<opensearch _id>", e.g. "satp:incident-321"
SATP_MAX_EVIDENCE = 6
SATP_PER_LANE_K = 15
SATP_RERANK_POOL = 30
SATP_MIN_RELEVANCE = 0.05             # reranker probability below which an SATP hit is not shown at all
RERANK_CHARS = 1200                   # characters of title+content sent to the reranker (512-token model; see _rerank)
_INDEX_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,200}$")
_DOC_ID = re.compile(r"^[a-z_]+-[0-9]{1,12}$")
_SOURCE_EXCLUDES = ["embedding", "table_content"]
_DOC_TYPE_LABEL = {
    "incident": "incident", "terrorism_update": "terrorism update", "document": "document",
    "assessment": "assessment", "militant_group": "militant group profile",
    "second_sight_article": "Second Sight article",
}


def satp_index() -> str | None:
    """``UNIFIED_CHAT_SATP_INDEX`` (default ``satp-v1``); ``UNIFIED_CHAT_SATP_ENABLED=false`` turns the lane off."""
    if os.getenv("UNIFIED_CHAT_SATP_ENABLED", "true").strip().lower() in {"0", "false", "no", "off"}:
        return None
    index = os.getenv("UNIFIED_CHAT_SATP_INDEX", "satp-v1").strip()
    return index if _INDEX_NAME.fullmatch(index) else None


def is_satp_native(native_id: str) -> bool:
    table, _, doc = str(native_id).partition(":")
    return table == SATP_NATIVE_TABLE and bool(_DOC_ID.fullmatch(doc))


def _filters(context: RequestContext) -> list[dict[str, Any]]:
    """Scope bounds become an ``event_date`` range; a bounded scope therefore drops undated SATP documents."""
    bounds: dict[str, str] = {}
    if context.scope.start_utc is not None:
        bounds["gte"] = context.scope.start_utc.date().isoformat()
    end = context.scope.end_utc or (context.as_of if context.scope.strict else None)
    if end is not None:
        bounds["lte"] = end.date().isoformat()
    return [{"range": {"event_date": bounds}}] if bounds else []


def satp_event_time(source: Mapping[str, Any]) -> tuple[datetime | None, TimestampPrecision]:
    raw = source.get("event_date")
    if not isinstance(raw, str) or not raw:
        return None, TimestampPrecision.UNKNOWN
    try:
        day = datetime.strptime(raw[:10], "%Y-%m-%d")
    except ValueError:
        return None, TimestampPrecision.UNKNOWN
    return day.replace(tzinfo=timezone.utc), TimestampPrecision.DAY


def satp_title(source: Mapping[str, Any]) -> str:
    title = str(source.get("title") or "").strip()
    if title:
        return f"SATP: {title}"
    label = _DOC_TYPE_LABEL.get(str(source.get("doc_type") or ""), "record")
    parts = [p for p in (str(source.get("country") or "").strip(), str(source.get("event_date") or source.get("year") or "").strip()) if p]
    return f"SATP {label}" + (f" ({', '.join(parts)})" if parts else "")


def _rrf(lanes: Sequence[Sequence[str]]) -> list[str]:
    scores: dict[str, float] = {}
    for lane in lanes:
        for rank, doc_id in enumerate(lane, 1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (60 + rank)
    return sorted(scores, key=lambda d: -scores[d])


def search_satp(backend: Any, embedder: Any, reranker: Any, plan: SourcePlan, context: RequestContext, *,
                index: str, exclude: Collection[str] = (), limit: int = SATP_MAX_EVIDENCE) -> list[dict[str, Any]]:
    """Return up to ``limit`` reranked SATP hits: dicts with ``doc_id``, ``source``, ``score``, ``subquery_id``.

    ``backend`` is a request-local ``OpenSearchHTTPBackend`` (its ``_post`` carries auth/TLS/timeout);
    ``exclude`` holds native ids ("satp:<_id>") already shown on earlier pages. Without a reranker the lane
    returns nothing: an un-reranked SATP hit would carry no relevance to score it by.
    """
    if reranker is None or limit <= 0:
        return []
    excluded = [n.partition(":")[2] for n in exclude if is_satp_native(n)]
    filters = _filters(context)
    must_not = [{"ids": {"values": excluded[-500:]}}] if excluded else []
    vectors = embedder.embed([q.semantic_query for q in plan.subqueries])
    docs: dict[str, Mapping[str, Any]] = {}
    pools: dict[str, list[str]] = {}
    for query, vector in zip(plan.subqueries, vectors):
        knn: dict[str, Any] = {"vector": vector, "k": SATP_PER_LANE_K}
        if filters or must_not:
            knn["filter"] = {"bool": {"filter": filters, "must_not": must_not}}
        lanes = []
        for body in (
            {"size": SATP_PER_LANE_K, "_source": {"excludes": _SOURCE_EXCLUDES}, "query": {"knn": {"embedding": knn}}},
            {"size": SATP_PER_LANE_K, "_source": {"excludes": _SOURCE_EXCLUDES}, "query": {"bool": {
                "must": {"multi_match": {"query": query.keyword_query, "fields": ["title^2", "content"]}},
                "filter": filters, "must_not": must_not}}},
        ):
            hits = backend._post(f"{index}/_search", body).get("hits", {}).get("hits", [])
            lane = []
            for hit in hits:
                doc_id, source = hit.get("_id"), hit.get("_source")
                if isinstance(doc_id, str) and _DOC_ID.fullmatch(doc_id) and isinstance(source, Mapping):
                    docs.setdefault(doc_id, source)
                    lane.append(doc_id)
            lanes.append(lane)
        pools[query.id] = _rrf(lanes)[:SATP_RERANK_POOL]

    def admitted(doc_id: str) -> bool:
        return not context.scope.strict or context.scope.admits(*satp_event_time(docs[doc_id]))

    best: dict[str, tuple[float, str]] = {}
    for query in plan.subqueries:
        pool = [d for d in pools.get(query.id, ()) if _usable_text(docs[d]) and admitted(d)]
        if not pool:
            continue
        for doc_id, score in zip(pool, _rerank(reranker, query.semantic_query, [docs[d] for d in pool])):
            score = float(score)
            if score >= SATP_MIN_RELEVANCE and score > best.get(doc_id, (-1.0, ""))[0]:
                best[doc_id] = (score, query.id)
    out = []
    for doc_id, (score, sid) in sorted(best.items(), key=lambda kv: -kv[1][0])[:limit]:
        timestamp, precision = satp_event_time(docs[doc_id])
        out.append({"doc_id": doc_id, "source": docs[doc_id], "score": score, "subquery_id": sid,
                    "published_at": timestamp, "precision": precision})
    return out


def _rerank(reranker: Any, query: str, sources: Sequence[Mapping[str, Any]]) -> list[float]:
    """The reranker (bge-reranker) refuses a whole batch with HTTP 400 when any query+document passes its
    512-token context, and dense SATP incident text (names, numbers) gets there well before the 1,800
    characters the News lane sends. Send RERANK_CHARS, and on a refusal retry once at half that."""
    try:
        return reranker.rerank(query, [_usable_text(s, RERANK_CHARS) for s in sources])
    except Exception:  # noqa: BLE001 - one shorter retry; a second failure fails the SATP lane only
        logger.info("SATP rerank refused at %d chars; retrying at %d", RERANK_CHARS, RERANK_CHARS // 2)
        return reranker.rerank(query, [_usable_text(s, RERANK_CHARS // 2) for s in sources])


def fetch_satp(backend: Any, index: str, doc_ids: Sequence[str]) -> dict[str, Mapping[str, Any]]:
    """Re-read SATP documents by ``_id`` (no search); unknown ids are simply absent."""
    ids = [d for d in doc_ids if _DOC_ID.fullmatch(d)]
    if not ids:
        return {}
    # _mget takes source filtering as a URL parameter only; a "_source" key in the body is a 400.
    payload = backend._post(f"{index}/_mget?_source_excludes={','.join(_SOURCE_EXCLUDES)}", {"ids": ids})
    return {d["_id"]: d["_source"] for d in payload.get("docs", ())
            if d.get("found") and isinstance(d.get("_source"), Mapping)}


def _usable_text(source: Mapping[str, Any], chars: int = 1200) -> str:
    return f"{source.get('title') or ''}\n{source.get('content') or ''}".strip()[:chars]
