"""Social's OpenSearch HTTP adapter — ported from Revamp's
``media_service.modules.social.infrastructure.opensearch`` and adapted to
Destination's shared OpenSearch cluster and platform registry.

Replaces the legacy pair of ``app/retrieval/vector_search.py`` (client-side
FAISS) and ``app/retrieval/keyword_search.py`` (Postgres ts_rank) with one
hybrid-capable index. ``vector_search()`` and ``keyword_search()`` below
return the exact same ``[{"table", "pk", "score", "rank"}, ...]`` contract
those two modules did, so ``pipeline/retrieval_pipeline.py``'s RRF fusion and
``pipeline/evidence.py``'s content-fetch-by-(table, pk) needed no changes —
only the low-level search calls were swapped.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import quote

from social_media_service.modules.social.application.config import OPENSEARCH
from social_media_service.modules.social.domain.platforms import PLATFORMS
from social_media_service.modules.social.pipeline import query_scope
from social_media_service.modules.social.pipeline.tsquery import build_tsquery
from social_media_service.platform.errors import DependencyError

logger = logging.getLogger(__name__)


def document_id(table: str, pk: str) -> str:
    """Stable OpenSearch document id for one platform row."""
    return f"{table}:{pk}"


def _platform_filter(platforms: Sequence[str] | None) -> dict[str, Any] | None:
    if platforms is None:
        return None
    known = [table for table in platforms if table in PLATFORMS]
    if not known:
        return {"terms": {"table": []}}
    return {"terms": {"table": known}}


def _date_filter(date_range: tuple[str | None, str | None]) -> dict[str, Any] | None:
    start_date, end_date = date_range
    if not start_date and not end_date:
        return None
    bounds: dict[str, str] = {}
    if start_date:
        bounds["gte"] = start_date
    if end_date:
        bounds["lte"] = end_date
    return {
        "bool": {
            "should": [
                {"term": {"timestamp_is_estimated": True}},
                {"range": {"timestamp": bounds}},
            ],
            "minimum_should_match": 1,
        }
    }


def build_filters(
    platforms: Sequence[str] | None = None,
    date_range: tuple[str | None, str | None] | None = None,
) -> list[dict[str, Any]]:
    filters = []
    platform_clause = _platform_filter(platforms)
    if platform_clause is not None:
        filters.append(platform_clause)
    date_clause = _date_filter(date_range if date_range is not None else query_scope.snapshot())
    if date_clause is not None:
        filters.append(date_clause)
    return filters


# Discovered live against the shared cluster's existing social-posts index
# (already populated before this port ran, engine=nmslib per its _settings):
# OpenSearch's k-NN plugin only supports the *native* knn.filter clause for
# the lucene/faiss engines. Against nmslib it fails every filtered vector
# search outright:
#   query_shard_exception: "Engine [NMSLIB] does not support filters"
# That is not a config knob on our side -- rebuilding this shared, already-
# populated index onto a different engine is out of scope for a retrieval
# swap. Instead, a platform/date-filtered vector search below wraps the knn
# clause in an outer bool.filter, which OpenSearch runs as a POST-filter:
# nmslib still does an unfiltered top-k ANN search, then the filter is
# applied to those k results. To keep a low-cardinality platform (e.g.
# pinterest) from being filtered down to nothing, `k` is over-fetched when a
# filter is present -- the same "can't pre-filter cheaply, so over-fetch and
# filter after" trade-off the retired FAISS module made for platform sets it
# couldn't build a dedicated sub-index for.
_VECTOR_OVERFETCH_MULTIPLIER = 8
_VECTOR_OVERFETCH_CAP = 2000


def build_vector_query(
    vector: Sequence[float], *, size: int,
    platforms: Sequence[str] | None = None,
    date_range: tuple[str | None, str | None] | None = None,
    native_filter: bool | None = None,
) -> dict[str, Any]:
    """`native_filter` puts the filters inside the kNN clause (faiss/lucene only). None = the
    SOCIAL_OPENSEARCH_NATIVE_KNN_FILTER switch (off by default: the live index is nmslib, which refuses filters)."""
    if size <= 0:
        raise ValueError("OpenSearch result size must be positive")
    filters = build_filters(platforms, date_range)
    if not filters:
        return {"size": size, "query": {"knn": {"embedding": {"vector": list(vector), "k": size}}}}
    if native_filter is None:
        native_filter = OPENSEARCH.native_knn_filter
    if native_filter:
        return {
            "size": size,
            "query": {"knn": {"embedding": {
                "vector": list(vector), "k": size, "filter": {"bool": {"filter": filters}},
            }}},
        }
    knn_k = min(size * _VECTOR_OVERFETCH_MULTIPLIER, _VECTOR_OVERFETCH_CAP)
    return {
        "size": size,
        "query": {
            "bool": {
                "must": [{"knn": {"embedding": {"vector": list(vector), "k": knn_k}}}],
                "filter": filters,
            }
        },
    }


def build_bm25_query(
    query: str, *, size: int,
    platforms: Sequence[str] | None = None,
    date_range: tuple[str | None, str | None] | None = None,
) -> dict[str, Any]:
    tsquery = build_tsquery(query)
    if not tsquery:
        return {"size": size, "query": {"match_none": {}}}
    filters = build_filters(platforms, date_range)
    text_query = {
        "simple_query_string": {
            "query": tsquery,
            "fields": ["text"],
            "default_operator": "or",
        }
    }
    bool_query: dict[str, Any] = {"must": [text_query]}
    if filters:
        bool_query["filter"] = filters
    return {"size": size, "query": {"bool": bool_query}}


def parse_search_hits(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    hits_container = payload.get("hits")
    if not isinstance(hits_container, Mapping) or not isinstance(hits_container.get("hits"), list):
        raise DependencyError("OpenSearch Social response is missing hits.hits")
    results = []
    for rank, raw_hit in enumerate(hits_container["hits"], start=1):
        if not isinstance(raw_hit, Mapping):
            raise DependencyError("OpenSearch Social hit is not an object")
        source = raw_hit.get("_source") or {}
        stable_id = str(raw_hit.get("_id") or "")
        table = str(source.get("table") or "")
        pk = str(source.get("pk") or "")
        if (not table or not pk) and ":" in stable_id:
            table, pk = stable_id.split(":", 1)
        if table not in PLATFORMS or not pk:
            raise DependencyError("OpenSearch Social hit has an invalid stable identifier")
        try:
            score = float(raw_hit.get("_score") or 0.0)
        except (TypeError, ValueError) as exc:
            raise DependencyError("OpenSearch Social hit score is invalid") from exc
        results.append({"table": table, "pk": pk, "score": score, "rank": rank})
    return results


class SocialOpenSearchClient:
    """Small synchronous requests-based adapter; every failure is explicit."""

    def __init__(self, config=OPENSEARCH, *, session: Any | None = None):
        self.config = config
        self._native_filter_refused = False
        if session is None:
            import requests

            session = requests.Session()
        self.session = session

    @property
    def _auth(self) -> tuple[str, str] | None:
        if self.config.user:
            return self.config.user, self.config.password or ""
        return None

    def _url(self, path: str) -> str:
        return f"{self.config.require_url().rstrip('/')}/{path.lstrip('/')}"

    def _request(
        self, method: str, path: str, *, allow_not_found: bool = False, **kwargs
    ) -> Mapping[str, Any] | None:
        try:
            response = self.session.request(
                method, self._url(path), auth=self._auth, timeout=self.config.timeout_s,
                verify=self.config.verify_tls, **kwargs,
            )
            if allow_not_found and getattr(response, "status_code", None) == 404:
                return None
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:  # noqa: BLE001 - HTTP client implementations vary under test seams
            raise DependencyError("Social OpenSearch request failed") from exc
        if not isinstance(payload, Mapping):
            raise DependencyError("Social OpenSearch response must be an object")
        return payload

    def ensure_index(self) -> None:
        """Create the index with its mapping if it doesn't already exist."""
        existing = self._request("HEAD", self.config.index, allow_not_found=True)
        if existing is not None:
            return
        mapping = {
            "settings": {"index": {"knn": True}},
            "mappings": {
                "properties": {
                    "table": {"type": "keyword"},
                    "pk": {"type": "keyword"},
                    "text": {"type": "text"},
                    "timestamp": {"type": "date", "ignore_malformed": True},
                    "timestamp_is_estimated": {"type": "boolean"},
                    "embedding": {
                        "type": "knn_vector",
                        "dimension": 1024,
                        "method": {
                            "name": "hnsw",
                            "space_type": "cosinesimil",
                            "engine": "nmslib",
                        },
                    },
                }
            },
        }
        self._request("PUT", self.config.index, json=mapping)

    def bulk(self, lines: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
        body = "".join(json.dumps(dict(line), separators=(",", ":")) + "\n" for line in lines)
        payload = self._request(
            "POST", f"{self.config.index}/_bulk", data=body,
            headers={"Content-Type": "application/x-ndjson", "Accept": "application/json"},
        )
        if payload.get("errors") is True:
            raise DependencyError("Social OpenSearch bulk request contained item failures")
        return payload

    def bulk_index_rows(self, rows: Sequence[Mapping[str, Any]]) -> int:
        """Index (or overwrite) a batch of rows. Each row must carry
        ``table``, ``pk``, ``text``, and ``embedding``; ``timestamp`` and
        ``timestamp_is_estimated`` are optional. Returns the row count sent.
        """
        if not rows:
            return 0
        lines: list[Mapping[str, Any]] = []
        for row in rows:
            doc_id = document_id(str(row["table"]), str(row["pk"]))
            lines.append({"index": {"_index": self.config.index, "_id": doc_id}})
            lines.append({k: v for k, v in row.items() if v is not None})
        self.bulk(lines)
        return len(rows)

    def search(self, body: Mapping[str, Any]) -> list[dict[str, Any]]:
        payload = self._request("POST", f"{self.config.index}/_search", json=dict(body))
        return parse_search_hits(payload)

    def vector_search(
        self, vector: Sequence[float], *, top_k: int = 50,
        platforms: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        if self._native_filter_refused:
            return self.search(build_vector_query(vector, size=top_k, platforms=platforms, native_filter=False))
        try:
            return self.search(build_vector_query(vector, size=top_k, platforms=platforms))
        except DependencyError as exc:
            # An nmslib index answers 400 "Engine [NMSLIB] does not support filters": remember it and use the
            # post-filter from now on. Any other failure (timeout, 5xx) is still raised.
            response = getattr(exc.__cause__, "response", None)
            if (OPENSEARCH.native_knn_filter and getattr(response, "status_code", None) == 400
                    and "does not support filters" in str(getattr(response, "text", ""))):
                logger.warning("social-posts refused the native kNN filter; falling back to the post-filter")
                self._native_filter_refused = True
                return self.search(build_vector_query(vector, size=top_k, platforms=platforms, native_filter=False))
            raise

    def keyword_search(
        self, query: str, *, top_k: int = 50,
        platforms: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        return self.search(build_bm25_query(query, size=top_k, platforms=platforms))

    def get_document(self, table: str, pk: str) -> dict[str, Any] | None:
        payload = self._request(
            "GET", f"{self.config.index}/_doc/{quote(document_id(table, pk), safe='')}",
            allow_not_found=True,
        )
        if payload is None:
            return None
        source = payload.get("_source")
        return dict(source) if isinstance(source, Mapping) else None

    def platform_counts(self) -> dict[str, int]:
        payload = self._request(
            "POST", f"{self.config.index}/_search", json={
                "size": 0,
                "aggs": {"platforms": {"terms": {"field": "table", "size": len(PLATFORMS)}}},
            },
        )
        buckets = payload.get("aggregations", {}).get("platforms", {}).get("buckets", [])
        return {
            str(bucket["key"]): int(bucket["doc_count"])
            for bucket in buckets
            if isinstance(bucket, Mapping)
        }


_client: SocialOpenSearchClient | None = None


def get_client() -> SocialOpenSearchClient:
    global _client
    if _client is None:
        _client = SocialOpenSearchClient()
    return _client


def vector_search(
    query_vector: list[float], top_k: int = 50, platforms: list[str] | None = None
) -> list[dict]:
    """Same contract as the retired ``app/retrieval/vector_search.vector_search``:
    ``[{"table", "pk", "score", "rank"}, ...]``. Fails open to an empty list
    when kNN search is disabled for this deployment (see
    ``OPENSEARCH.vector_search_enabled``).
    """
    if not OPENSEARCH.vector_search_enabled:
        return []
    return get_client().vector_search(query_vector, top_k=top_k, platforms=platforms)


def keyword_search(
    query: str, top_k: int = 50, platforms: list[str] | None = None
) -> list[dict]:
    """Same contract as the retired ``app/retrieval/keyword_search.keyword_search``."""
    return get_client().keyword_search(query, top_k=top_k, platforms=platforms)


def platform_vector_counts() -> dict[str, int]:
    """Per-platform indexed document count — the OpenSearch-era equivalent of
    the old FAISS ``platform_vector_counts()``, used by the admin status route.
    """
    return get_client().platform_counts()


def reload() -> None:
    """No-op: OpenSearch is a remote index, not a locally-loaded file — there
    is nothing to reload. Kept so ``/admin/reload-index`` can call it
    unconditionally without branching on retrieval backend.
    """
    return None
