"""HTTP adapters and safe OpenSearch query construction for T13 retrieval."""

from __future__ import annotations

import json
import math
import re
import threading
import types
from datetime import date, datetime, timedelta
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .contracts import Subquery
from .retrieval import (
    MAX_TRUSTED_OPENSEARCH_TIMEOUT_S,
    CHUNK_GRAIN_PROFILE,
    ExternalServiceError,
    IndexGrainProfile,
    RetrievalValidationError,
    SearchHit,
    SubquerySearchRequest,
    SubquerySearchResult,
    _prefilter_hits_to_article_ids,
    _prefilter_hits_to_doc_ids,
)


KEYWORD_FILTER_FIELDS = frozenset(
    {
        "chunk_id",
        "sourceurl",
        "source_domain",
        "heading_source",
        "content_hash",
        "chunker_version",
        "embedding_model",
        "gdelt.actor1_name",
        "gdelt.actor2_name",
        "gdelt.actor1_country",
        "gdelt.actor2_country",
        "gdelt.event_code",
        "gdelt.event_base_code",
        "gdelt.event_root_code",
        "gdelt.action_country",
        "gdelt.action_location",
        "risk.event_type",
        "risk.threat_level",
        "risk.region",
        "risk.state",
        "risk.city",
    }
)
INTEGER_FILTER_FIELDS = frozenset(
    {
        "article_id",
        "globaleventid",
        "chunk_number",
        "chunk_count",
        "gdelt.quad_class",
    }
)
FLOAT_FILTER_FIELDS = frozenset({"risk.risk_score", "risk.future_risk"})
DATE_FILTER_FIELDS = frozenset({"scraped_at", "indexed_at"})
GEO_FILTER_FIELDS = frozenset({"gdelt.action_geo"})
ALLOWED_FILTER_FIELDS = (
    KEYWORD_FILTER_FIELDS
    | INTEGER_FILTER_FIELDS
    | FLOAT_FILTER_FIELDS
    | DATE_FILTER_FIELDS
    | GEO_FILTER_FIELDS
)
RANGE_OPERATORS = frozenset({"gt", "gte", "lt", "lte"})
_DISTANCE = re.compile(r"^\d+(?:\.\d+)?(?:m|km|mi|yd)$", re.IGNORECASE)
_INDEX_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


def _inclusive_publication_range(
    publication_range: tuple[str, str], precision: str = "date"
) -> dict[str, dict[str, str]]:
    """Build an inclusive ``published_at`` range clause.

    ``precision == "date"``: OpenSearch parses a date-only ``lte`` value as
    midnight at the beginning of that date, so the next UTC calendar day is
    used as an exclusive bound and the public ``[start, end]`` contract
    includes every instant on ``end``.

    ``precision == "timestamp"`` (T73): both values are exact ISO-8601 UTC
    instants and are applied as-is with ``gte``/``lte``. They are never
    widened to a whole day -- "past 24 hours" must not become "yesterday and
    today".
    """
    start, end = publication_range
    if precision == "timestamp":
        for label, value in (("start", start), ("end", end)):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.tzinfo.utcoffset(parsed) is None:
                raise RetrievalValidationError(f"timestamp publication_range {label} must be timezone-aware")
        return {"published_at": {"gte": start, "lte": end}}
    if precision != "date":
        raise RetrievalValidationError("publication precision must be 'date' or 'timestamp'")
    end_exclusive = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
    return {"published_at": {"gte": start, "lt": end_exclusive}}

# Cold k-NN graph loading can legitimately exceed an ordinary HTTP default.
# Keep the operational value bounded even for direct backend consumers.
DEFAULT_OPENSEARCH_TIMEOUT_S = 120.0
MAX_OPENSEARCH_TIMEOUT_S = 600.0
# Trusted article BM25 search timeout (T14). Small dedicated cap so trusted
# lookups cannot block a request when the index is slow to warm or absent.
# ``MAX_TRUSTED_OPENSEARCH_TIMEOUT_S`` is owned by ``retrieval`` (enforced in
# ``RetrievalConfig``) and re-exported here for callers/tests of this module.
DEFAULT_TRUSTED_OPENSEARCH_TIMEOUT_S = 10.0


def _format_opensearch_timeout(timeout_s: float) -> str:
    """Format a bounded query timeout accepted by OpenSearch 3.x.

    OpenSearch rejects fractional second strings such as ``10.0s`` in a
    request body. Config values are floats for the Python transport, so round
    them up to an integer number of seconds for the DSL (a sub-second value is
    represented as the smallest safe ``1s`` timeout).
    """
    return f"{max(1, math.ceil(float(timeout_s)))}s"


# Canonical lineage value for the trusted PostgreSQL table. The OpenSearch
# index name is configurable, but trusted queries remain source-scoped.
TRUSTED_SOURCE_TABLE = "raw.scraped_articles_trusted"

# OpenSearch's default max result window (T5 metadata prefilter). Requesting
# more than this without ``search_after``/scroll raises a transport error, so
# the prefilter query size is always clamped to it regardless of the
# configured ``max_article_ids`` cap.
DEFAULT_PREFILTER_RESULT_WINDOW = 10000

# One process-wide gate protects the stats recheck + scoped clear pair. It is
# deliberately not an inter-process/distributed lock: each process can issue
# at most one clear for its own concurrent retrievals, and the endpoint itself
# remains index-scoped.
_KNN_CACHE_MAINTENANCE_LOCK = threading.Lock()
_KNN_CACHE_CLEAR_GENERATIONS: dict[tuple[str, str], int] = {}

SOURCE_FIELDS = (
    "chunk_id",
    "source_table",
    "article_id",
    "globaleventid",
    "sourceurl",
    "source_domain",
    "chunk_number",
    "chunk_count",
    "paragraph_start",
    "paragraph_end",
    "char_start",
    "char_end",
    "token_count",
    "char_count",
    "heading",
    "heading_source",
    "chunk_text",
    "scraped_at",
    "published_at",
    "published_at_raw",
    "published_at_source",
    "published_at_confidence",
    "language",
    "content_hash",
    "duplicate_cluster_id",
    "chunker_version",
    "embedding_model",
    "indexed_at",
    "config_hash",
    "gdelt",
    "risk",
)


def _number(value: Any, path: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RetrievalValidationError(f"{path} must be numeric")
    if not math.isfinite(float(value)):
        raise RetrievalValidationError(f"{path} must be finite")
    return value


def _exact_value(
    field_name: str, value: Any, *, profile: IndexGrainProfile = CHUNK_GRAIN_PROFILE
) -> str | int | float:
    field_type = profile.filter_field_types.get(field_name)
    if field_type == "keyword":
        if not isinstance(value, str) or not value.strip():
            raise RetrievalValidationError(f"metadata filter {field_name!r} must be a non-blank string")
        return value
    if field_type == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise RetrievalValidationError(f"metadata filter {field_name!r} must be an integer")
        return value
    if field_type == "float":
        return _number(value, f"metadata filter {field_name!r}")
    if field_type == "date":
        if not isinstance(value, str) or not value.strip():
            raise RetrievalValidationError(f"metadata filter {field_name!r} must be a non-blank date string")
        return value
    raise RetrievalValidationError(f"metadata filter field {field_name!r} does not support exact matching")


def _geo_clause(field_name: str, value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != {"lat", "lon", "distance"}:
        raise RetrievalValidationError(
            f"metadata filter {field_name!r} must contain exactly lat, lon, distance"
        )
    lat = float(_number(value["lat"], f"metadata filter {field_name!r}.lat"))
    lon = float(_number(value["lon"], f"metadata filter {field_name!r}.lon"))
    distance = value["distance"]
    if lat < -90 or lat > 90 or lon < -180 or lon > 180:
        raise RetrievalValidationError(f"metadata filter {field_name!r} has invalid latitude/longitude")
    if not isinstance(distance, str) or not _DISTANCE.fullmatch(distance.strip()):
        raise RetrievalValidationError(
            f"metadata filter {field_name!r}.distance must look like 25km, 500m, or 10mi"
        )
    return {
        "geo_distance": {
            "distance": distance.strip(),
            field_name: {"lat": lat, "lon": lon},
        }
    }


def build_filter_clauses(
    metadata_filters: Mapping[str, Any],
    *,
    profile: IndexGrainProfile = CHUNK_GRAIN_PROFILE,
) -> list[dict[str, Any]]:
    """Translate the planner's declarative filters into a whitelisted DSL subset.

    ``profile`` (T37) makes the whitelist and per-field type dispatch grain-
    aware: defaults to CHUNK_GRAIN_PROFILE so every existing call site that
    does not pass ``profile=`` keeps today's chunk-grain behaviour byte-
    identical (same convention as ``_bm25_query_body``/``_vector_query_body``
    since T35.5 and ``HybridRetrievalPipeline``/``OpenSearchHTTPBackend``
    since T34/T39.5).
    """
    if not isinstance(metadata_filters, Mapping):
        raise RetrievalValidationError("metadata_filters must be an object")
    clauses: list[dict[str, Any]] = []
    for field_name in sorted(metadata_filters):
        field_type = profile.filter_field_types.get(field_name)
        if field_name not in profile.filter_field_whitelist:
            raise RetrievalValidationError(
                f"unsupported metadata filter field {field_name!r}; publication/event dates are not mapped"
            )
        value = metadata_filters[field_name]
        if field_type == "geo":
            clauses.append(_geo_clause(field_name, value))
            continue
        if isinstance(value, list):
            if not value:
                raise RetrievalValidationError(f"metadata filter {field_name!r} list must not be empty")
            clauses.append(
                {"terms": {field_name: [_exact_value(field_name, item, profile=profile) for item in value]}}
            )
            continue
        if isinstance(value, Mapping):
            if field_type == "keyword":
                raise RetrievalValidationError(f"metadata filter {field_name!r} does not support ranges")
            operators = set(value)
            if not operators or not operators <= RANGE_OPERATORS:
                raise RetrievalValidationError(
                    f"metadata filter {field_name!r} range keys must be from {sorted(RANGE_OPERATORS)}"
                )
            range_values: dict[str, Any] = {}
            for operator in sorted(operators):
                item = value[operator]
                if field_type == "date":
                    if not isinstance(item, str) or not item.strip():
                        raise RetrievalValidationError(
                            f"metadata filter {field_name!r}.{operator} must be a date string"
                        )
                    range_values[operator] = item
                elif field_type == "integer":
                    if isinstance(item, bool) or not isinstance(item, int):
                        raise RetrievalValidationError(
                            f"metadata filter {field_name!r}.{operator} must be an integer"
                        )
                    range_values[operator] = item
                else:
                    range_values[operator] = _number(
                        item, f"metadata filter {field_name!r}.{operator}"
                    )
            clauses.append({"range": {field_name: range_values}})
            continue
        clauses.append({"term": {field_name: _exact_value(field_name, value, profile=profile)}})
    return clauses


def sanitize_metadata_filters(
    metadata_filters: Mapping[str, Any],
    *,
    profile: IndexGrainProfile = CHUNK_GRAIN_PROFILE,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """Drop unknown planner filter keys instead of failing the whole batch.

    build_filter_clauses() raises on any field outside the active grain's
    whitelist, and every subquery's search body is built before the single
    _msearch is sent -- so one invented key in one subquery poisons the
    entire request. The planner prompt's own JSON contract still invites
    open, task-specific keys in general (only metadata_filters is a closed
    vocabulary), so an unrecognized key here is expected, not a bug in the
    model's output.

    ``profile`` (T37) makes the whitelist check grain-aware: defaults to
    CHUNK_GRAIN_PROFILE so every existing call site that does not pass
    ``profile=`` keeps today's chunk-grain behaviour byte-identical.

    Returns (clean_filters, dropped_field_names) so the caller can degrade
    visibly (append to `degradations`) rather than silently. A type/shape
    error on a field that IS in the whitelist is a real contract violation,
    not an unmodeled taxonomy the model reached for -- that still raises via
    build_filter_clauses downstream, unchanged.
    """
    if not isinstance(metadata_filters, Mapping):
        raise RetrievalValidationError("metadata_filters must be an object")
    clean: dict[str, Any] = {}
    dropped: list[str] = []
    for field_name, value in metadata_filters.items():
        if field_name in profile.filter_field_whitelist:
            clean[field_name] = value
        else:
            dropped.append(field_name)
    return clean, tuple(sorted(dropped))


@dataclass(frozen=True)
class OpenSearchRetrievalConfig:
    url: str = "http://127.0.0.1:9200"
    index: str = "gdelt-chunks"
    user: str | None = None
    password: str | None = field(default=None, repr=False)
    timeout_s: float = DEFAULT_OPENSEARCH_TIMEOUT_S
    verify_tls: bool = True
    # Trusted article BM25 index (T14). When set, overrides ``index`` for
    # the trusted search path; defaults to the main index for compatibility.
    trusted_bm25_index: str | None = None

    def __post_init__(self) -> None:
        if not self.url.strip():
            raise ValueError("OpenSearch URL must not be blank")
        if not _INDEX_NAME.fullmatch(self.index):
            raise ValueError("OpenSearch index must contain only lowercase letters, numbers, '.', '_', or '-'")
        if self.trusted_bm25_index is not None and not _INDEX_NAME.fullmatch(self.trusted_bm25_index):
            raise ValueError(
                "OpenSearch trusted_bm25_index must contain only lowercase letters, "
                "numbers, '.', '_', or '-'"
            )
        if isinstance(self.timeout_s, bool) or not isinstance(self.timeout_s, (int, float)):
            raise ValueError("OpenSearch timeout_s must be a number")
        if not 0 < self.timeout_s <= MAX_OPENSEARCH_TIMEOUT_S:
            raise ValueError(f"OpenSearch timeout_s must be > 0 and <= {MAX_OPENSEARCH_TIMEOUT_S}")
        if self.password and not self.user:
            raise ValueError("OpenSearch password requires a user")


class OpenSearchHTTPBackend:
    is_production_backend = True

    def __init__(
        self,
        config: OpenSearchRetrievalConfig,
        *,
        session: Any | None = None,
        profile: IndexGrainProfile = CHUNK_GRAIN_PROFILE,
    ):
        self.config = config
        if session is None:
            import requests

            session = requests.Session()
        self.session = session
        # T39.5: which IndexGrainProfile this backend parses hits with (used
        # by _parse_search_hits). Defaults to CHUNK_GRAIN_PROFILE so every
        # existing caller that does not pass profile= -- including test
        # fixtures -- keeps today's chunk-grain behaviour byte-identical.
        # Mirrors the exact convention HybridRetrievalPipeline.__init__
        # established in T34 (defaulted keyword param, not positional).
        self.profile = profile

    @property
    def _auth(self) -> tuple[str, str] | None:
        if self.config.user:
            return self.config.user, self.config.password or ""
        return None

    def _url(self, path: str) -> str:
        return f"{self.config.url.rstrip('/')}/{path.lstrip('/')}"

    def _post(self, path: str, body: Mapping[str, Any], *, _timeout: float | None = None) -> Mapping[str, Any]:
        try:
            response = self.session.post(
                self._url(path),
                json=body,
                auth=self._auth,
                timeout=_timeout if _timeout is not None else self.config.timeout_s,
                verify=self.config.verify_tls,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:  # HTTP client types vary under injected sessions
            raise ExternalServiceError(f"OpenSearch request failed for {path}") from exc
        if not isinstance(payload, Mapping):
            raise ExternalServiceError(f"OpenSearch response for {path} must be an object")
        return payload

    def _get(self, path: str) -> Mapping[str, Any]:
        try:
            response = self.session.get(
                self._url(path),
                auth=self._auth,
                timeout=self.config.timeout_s,
                verify=self.config.verify_tls,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:  # HTTP client types vary under injected sessions
            raise ExternalServiceError(f"OpenSearch request failed for {path}") from exc
        if not isinstance(payload, Mapping):
            raise ExternalServiceError(f"OpenSearch response for {path} must be an object")
        return payload

    def _post_without_body(self, path: str) -> Mapping[str, Any]:
        try:
            response = self.session.post(
                self._url(path),
                auth=self._auth,
                timeout=self.config.timeout_s,
                verify=self.config.verify_tls,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:  # HTTP client types vary under injected sessions
            raise ExternalServiceError(f"OpenSearch request failed for {path}") from exc
        if not isinstance(payload, Mapping):
            raise ExternalServiceError(f"OpenSearch response for {path} must be an object")
        return payload

    @staticmethod
    def _cache_capacity_reached(payload: Mapping[str, Any]) -> bool:
        """Validate the k-NN stats envelope and inspect every returned node.

        OpenSearch returns a non-empty ``nodes`` object. The node payload has
        varied across k-NN versions (the capacity flag may be nested), so the
        flag is searched recursively within each node. A node without exactly
        typed capacity metadata, or with node-level failure metadata, is not a
        safe "not full" result and is rejected for fail-open handling.
        """
        if "_nodes" in payload:
            envelope = payload["_nodes"]
            if not isinstance(envelope, Mapping):
                raise ExternalServiceError("OpenSearch k-NN stats _nodes envelope is invalid")
            counts: dict[str, int] = {}
            for name in ("total", "successful", "failed"):
                value = envelope.get(name)
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ExternalServiceError("OpenSearch k-NN stats _nodes counts are invalid")
                counts[name] = value
            if (
                counts["total"] == 0
                or counts["successful"] == 0
                or counts["failed"] != 0
                or counts["successful"] > counts["total"]
                or counts["failed"] > counts["total"]
                or counts["successful"] + counts["failed"] > counts["total"]
            ):
                raise ExternalServiceError("OpenSearch k-NN stats _nodes counts are inconsistent")
            envelope_nodes = payload.get("nodes")
            if not isinstance(envelope_nodes, Mapping) or len(envelope_nodes) != counts["successful"]:
                raise ExternalServiceError("OpenSearch k-NN stats _nodes node count is inconsistent")

        nodes = payload.get("nodes") if isinstance(payload, Mapping) else None
        if not isinstance(nodes, Mapping) or not nodes:
            raise ExternalServiceError("OpenSearch k-NN stats nodes object is missing or empty")
        full = False
        for node_id, node in nodes.items():
            if not isinstance(node_id, str) or not node_id.strip() or not isinstance(node, Mapping) or not node:
                raise ExternalServiceError("OpenSearch k-NN stats node metadata is incomplete")
            if "error" in node:
                raise ExternalServiceError("OpenSearch k-NN stats contains node failure metadata")
            found_flag = False
            node_full = False

            def inspect(value: Any) -> None:
                nonlocal found_flag, node_full
                if isinstance(value, Mapping):
                    if "error" in value:
                        raise ExternalServiceError("OpenSearch k-NN stats contains node failure metadata")
                    if "cache_capacity_reached" in value:
                        found_flag = True
                        if not isinstance(value["cache_capacity_reached"], bool):
                            raise ExternalServiceError(
                                "OpenSearch k-NN stats capacity flag is invalid"
                            )
                        node_full = node_full or value["cache_capacity_reached"]
                    for item in value.values():
                        inspect(item)
                elif isinstance(value, list):
                    for item in value:
                        inspect(item)

            inspect(node)
            if not found_flag:
                raise ExternalServiceError("OpenSearch k-NN stats node capacity metadata is incomplete")
            full = node_full or full
        return full

    @staticmethod
    def _clear_succeeded(payload: Mapping[str, Any]) -> bool:
        shards = payload.get("_shards")
        if not isinstance(shards, Mapping):
            return False
        counts: dict[str, int] = {}
        for name in ("total", "successful", "failed"):
            value = shards.get(name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                return False
            counts[name] = value
        # A yellow single-node index can legitimately report unassigned shard
        # copies: the documented live clear response is total=2, successful=1,
        # failed=0. Require at least one success and reject impossible counts,
        # while allowing successful+failed < total for unassigned copies.
        return (
            counts["total"] > 0
            and counts["successful"] >= 1
            and counts["successful"] <= counts["total"]
            and counts["failed"] <= counts["total"]
            and counts["successful"] + counts["failed"] <= counts["total"]
            and counts["failed"] == 0
        )

    def maybe_clear_knn_cache(
        self, *, enabled: bool = True
    ) -> tuple[int, bool, bool, bool, bool, str | None]:
        """Fail-open native k-NN cache maintenance before vector retrieval.

        Returns ``(requests, checked, full, cleared, failed, detail)`` through a
        compact six-value tuple. The stats check is intentionally one request
        unless full; a full result takes the process lock, rechecks, and then
        performs no more than one validated index-scoped clear POST.
        """
        if not enabled:
            return 0, False, False, False, False, "disabled"
        requests = 0
        generation_key = (self.config.url.rstrip("/"), self.config.index)
        with _KNN_CACHE_MAINTENANCE_LOCK:
            observed_generation = _KNN_CACHE_CLEAR_GENERATIONS.get(generation_key, 0)
        requests += 1
        try:
            stats = self._get("_plugins/_knn/stats")
        except ExternalServiceError as exc:
            return requests, True, False, False, True, f"stats:{type(exc).__name__}"
        try:
            full = self._cache_capacity_reached(stats)
        except ExternalServiceError as exc:
            return requests, True, False, False, True, f"stats:{type(exc).__name__}"
        if not full:
            return requests, True, False, False, False, "not_full"

        with _KNN_CACHE_MAINTENANCE_LOCK:
            requests += 1
            try:
                stats = self._get("_plugins/_knn/stats")
            except ExternalServiceError as exc:
                return requests, True, True, False, True, f"recheck:{type(exc).__name__}"
            try:
                recheck_full = self._cache_capacity_reached(stats)
            except ExternalServiceError as exc:
                return requests, True, True, False, True, f"recheck:{type(exc).__name__}"
            if not recheck_full:
                return requests, True, True, False, False, "recheck_not_full"
            # Another retrieval that observed the same full state may have
            # already attempted the one allowed clear while this caller waited.
            # This suppresses a concurrent duplicate without suppressing a later
            # retrieval that starts after this generation has changed.
            current_generation = _KNN_CACHE_CLEAR_GENERATIONS.get(generation_key, 0)
            if current_generation != observed_generation:
                return requests, True, True, False, False, "coalesced"
            requests += 1
            try:
                cleared = self._post_without_body(
                    f"_plugins/_knn/clear_cache/{self.config.index}"
                )
            except ExternalServiceError as exc:
                _KNN_CACHE_CLEAR_GENERATIONS[generation_key] = current_generation + 1
                return requests, True, True, False, True, f"clear:{type(exc).__name__}"
            _KNN_CACHE_CLEAR_GENERATIONS[generation_key] = current_generation + 1
            if not self._clear_succeeded(cleared):
                return requests, True, True, False, True, "clear:partial_or_invalid_shards"
            return requests, True, True, True, False, "cleared"

    def _post_ndjson(self, path: str, lines: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
        """POST an NDJSON body (one JSON object per line, terminal newline).

        The body is assembled from ``json.dumps`` of each object rather than raw
        string interpolation, guaranteeing well-formed JSON per line, and sent
        with the ``application/x-ndjson`` content type ``_msearch`` requires.
        """
        payload_text = "".join(json.dumps(line, separators=(",", ":")) + "\n" for line in lines)
        try:
            response = self.session.post(
                self._url(path),
                data=payload_text,
                headers={
                    "Content-Type": "application/x-ndjson",
                    "Accept": "application/json",
                },
                auth=self._auth,
                timeout=self.config.timeout_s,
                verify=self.config.verify_tls,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:  # HTTP client types vary under injected sessions
            raise ExternalServiceError(f"OpenSearch request failed for {path}") from exc
        if not isinstance(payload, Mapping):
            raise ExternalServiceError(f"OpenSearch response for {path} must be an object")
        return payload

    def _parse_search_hits(self, payload: Mapping[str, Any]) -> list[SearchHit]:
        # T39.5: no longer a @staticmethod -- needs self.profile to parse
        # hits at the grain this backend was constructed for. Every call
        # site already invokes this as self._parse_search_hits(payload), so
        # no call-site changes were needed.
        hits_container = payload.get("hits")
        if not isinstance(hits_container, Mapping) or not isinstance(hits_container.get("hits"), list):
            raise ExternalServiceError("OpenSearch search response is missing hits.hits")
        return [SearchHit.from_opensearch(item, profile=self.profile) for item in hits_container["hits"]]

    @staticmethod
    def _bm25_query_body(
        query: str,
        metadata_filters: Mapping[str, Any],
        *,
        prefilter_article_ids: Sequence[int] | Sequence[str] | None = None,
        source_table: str | None = None,
        publication_range: tuple[str, str] | None = None,
        publication_precision: str = "date",
        profile: IndexGrainProfile = CHUNK_GRAIN_PROFILE,
    ) -> dict[str, Any]:
        # T35.5: fields list is built from profile.field_map's "heading"/"text"
        # canonical slots instead of a hardcoded chunk-grain literal, so this
        # stays a @staticmethod (kept for backward compat with
        # tests/test_metadata_prefilter.py's 5 unbound static calls, which
        # pass no profile and silently default to CHUNK_GRAIN_PROFILE --
        # byte-identical to the old hardcoded list). Internal callers below
        # pass profile=self.profile explicitly.
        if not isinstance(query, str) or not query.strip():
            raise RetrievalValidationError("BM25 query must be non-blank")
        filters = build_filter_clauses(metadata_filters, profile=profile)
        if prefilter_article_ids is not None:
            # T38: article grain passes source_table-qualified doc_id strings
            # here instead of bare int article_ids (a bare article_id has no
            # source_table dimension and can collide across tables at article
            # grain's shared index). An empty sequence carries no type
            # information -- it falls through to the `else` branch, which is
            # byte-identical to pre-T38's only behavior ({"terms": {"article_id":
            # []}}), and is functionally equivalent at either grain since an
            # empty `terms` filter matches zero documents regardless of field.
            ids_list = list(prefilter_article_ids)
            if ids_list and isinstance(ids_list[0], str):
                filters.append({"terms": {"_id": ids_list}})
            else:
                filters.append({"terms": {"article_id": ids_list}})
        if source_table is not None and source_table.strip():
            filters.append({"term": {"source_table": source_table.strip()}})
        if publication_range is not None:
            filters.append({"range": _inclusive_publication_range(publication_range, publication_precision)})
            filters.append({"terms": {"published_at_confidence": ["verified", "high"]}})
            filters.append({"exists": {"field": "published_at_source"}})
        text_query: dict[str, Any] = {
            "multi_match": {
                "query": query,
                "fields": [f"{profile.field_map['heading']}^3", profile.field_map["text"]],
                "type": "best_fields",
            }
        }
        if filters:
            return {"bool": {"must": [text_query], "filter": filters}}
        return text_query

    @staticmethod
    def _vector_query_body(
        vector: Sequence[float],
        metadata_filters: Mapping[str, Any],
        size: int,
        *,
        prefilter_article_ids: Sequence[int] | Sequence[str] | None = None,
        source_table: str | None = None,
        publication_range: tuple[str, str] | None = None,
        publication_precision: str = "date",
        profile: IndexGrainProfile = CHUNK_GRAIN_PROFILE,
    ) -> dict[str, Any]:
        # T37: gains profile= alongside _bm25_query_body's own convention
        # (T35.5) so its build_filter_clauses() call is grain-aware too.
        # Stays a @staticmethod (test_metadata_prefilter.py's unbound static
        # calls pass no profile and silently default to CHUNK_GRAIN_PROFILE
        # -- byte-identical to before). Internal callers below pass
        # profile=self.profile explicitly.
        filters = build_filter_clauses(metadata_filters, profile=profile)
        if prefilter_article_ids is not None:
            # T38: see _bm25_query_body's identical branch/comment -- article
            # grain passes doc_id strings, chunk grain (and any empty
            # sequence, which carries no type info) keeps the pre-T38
            # article_id-keyed clause.
            ids_list = list(prefilter_article_ids)
            if ids_list and isinstance(ids_list[0], str):
                filters.append({"terms": {"_id": ids_list}})
            else:
                filters.append({"terms": {"article_id": ids_list}})
        if source_table is not None and source_table.strip():
            filters.append({"term": {"source_table": source_table.strip()}})
        if publication_range is not None:
            filters.append({"range": _inclusive_publication_range(publication_range, publication_precision)})
            filters.append({"terms": {"published_at_confidence": ["verified", "high"]}})
            filters.append({"exists": {"field": "published_at_source"}})
        knn_query: dict[str, Any] = {"knn": {"embedding": {"vector": list(vector), "k": size}}}
        if filters:
            return {"bool": {"must": [knn_query], "filter": filters}}
        return knn_query

    def bm25_search(
        self,
        query: str,
        metadata_filters: Mapping[str, Any],
        size: int,
        *,
        prefilter_article_ids: Sequence[int] | Sequence[str] | None = None,
    ) -> list[SearchHit]:
        if size < 1:
            raise RetrievalValidationError("BM25 size must be positive")
        query_body = self._bm25_query_body(
            query, metadata_filters, prefilter_article_ids=prefilter_article_ids,
            profile=self.profile,
        )
        payload = self._post(
            f"{self.config.index}/_search",
            {"size": size, "_source": list(self.profile.source_fields), "query": query_body},
        )
        return self._parse_search_hits(payload)

    def trusted_bm25_search(
        self,
        query: str,
        metadata_filters: Mapping[str, Any],
        *,
        size: int = 15,
        timeout_s: float = DEFAULT_TRUSTED_OPENSEARCH_TIMEOUT_S,
        prefilter_article_ids: Sequence[int] | Sequence[str] | None = None,
        source_table: str | None = None,
    ) -> list[SearchHit]:
        """BM25-only search on the trusted-articles index (T14).

        Uses a small dedicated timeout so trusted lookups cannot block a
        request when the index is slow to warm or absent.  Results are
        capped at ``size`` (default 15) and merged into the existing
        fusion pipeline as trusted-membership metadata; this method does not
        alter relevance or apply a score multiplier. Defaults to ``source_table`` of
        ``raw.scraped_articles_trusted`` when not explicitly provided.
        """
        if size < 1:
            raise RetrievalValidationError("trusted_bm25 size must be positive")
        if not isinstance(query, str) or not query.strip():
            raise RetrievalValidationError("trusted_bm25 query must be non-blank")
        if (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, (int, float))
            or not math.isfinite(float(timeout_s))
            or not 0 < timeout_s <= MAX_TRUSTED_OPENSEARCH_TIMEOUT_S
        ):
            raise RetrievalValidationError(
                "trusted_bm25 timeout must be > 0 and <= "
                f"{MAX_TRUSTED_OPENSEARCH_TIMEOUT_S}"
            )
        # Resolve the target index from the grain profile, not merely from
        # whether trusted_bm25_index is null. At article grain
        # (trusted_channel_shape == "same_index_filtered") there structurally
        # IS no separate trusted index -- trusted docs are a source_table-
        # filtered subset of the main index -- so trusted_bm25_index must be
        # ignored even if it still holds a stale/default string value (T36).
        # At chunk grain ("separate_index") this is exactly today's logic:
        # prefer the explicit trusted index when configured, otherwise fall
        # back to the default index.
        if self.profile.trusted_channel_shape == "same_index_filtered":
            target_index = self.config.index
        else:
            target_index = (
                self.config.trusted_bm25_index
                or self.config.index
            )
        # Build the query body with the same filter pipeline, adding the
        # source_table constraint so we only match trusted documents. At
        # chunk grain the profile carries no source_table value, so this
        # falls through to the qualified module-level constant exactly as
        # before; at article grain the profile's unqualified value is used.
        effective_source_table = (
            source_table or self.profile.trusted_source_table_value or TRUSTED_SOURCE_TABLE
        )
        trusted_prefilter_ids = (
            prefilter_article_ids if target_index == self.config.index else None
        )
        query_body = self._bm25_query_body(
            query,
            metadata_filters,
            prefilter_article_ids=trusted_prefilter_ids,
            source_table=effective_source_table,
            profile=self.profile,
        )
        payload = self._post(
            f"{target_index}/_search",
            {
                "size": size,
                "_source": list(self.profile.source_fields),
                "query": query_body,
                # No total-hit counting: trusted lookups only need the top
                # ``size`` hits, so exhaustive counting is unnecessary cost.
                "track_total_hits": False,
            },
            _timeout=timeout_s,
        )
        # A trusted response that reports ``timed_out: true`` returned
        # partial/empty hits rather than an ``error``. Surface it as a
        # service failure so the caller degrades the trusted channel
        # (empty trusted_hits, trusted_error) instead of fusing incomplete
        # results — mirrors the batched ``_msearch`` path. (T14 review 014 P2)
        if payload.get("timed_out") is True:
            raise ExternalServiceError("trusted BM25 search timed out")
        try:
            return self._parse_search_hits(payload)
        except Exception as exc:
            # A malformed trusted response must not take down the normal
            # retrieval channels in the sequential fallback.
            raise ExternalServiceError("trusted BM25 response is invalid") from exc

    def vector_search(
        self,
        vector: list[float],
        metadata_filters: Mapping[str, Any],
        size: int,
        *,
        prefilter_article_ids: Sequence[int] | Sequence[str] | None = None,
    ) -> list[SearchHit]:
        if size < 1:
            raise RetrievalValidationError("vector size must be positive")
        query_body = self._vector_query_body(
            vector, metadata_filters, size, prefilter_article_ids=prefilter_article_ids,
            profile=self.profile,
        )
        payload = self._post(
            f"{self.config.index}/_search",
            {"size": size, "_source": list(self.profile.source_fields), "query": query_body},
        )
        return self._parse_search_hits(payload)

    def batch_hybrid_search(
        self, requests: Sequence[SubquerySearchRequest]
    ) -> list[SubquerySearchResult]:
        """Run every BM25 + vector + trusted subsearch in one ``_msearch`` request.

        The request contains, in planner order, each subquery's BM25 search,
        (when a query vector is present) its vector search, and (T14, when
        ``request.trusted_size`` is set) one BM25-only subsearch against the
        trusted-article index — so OpenSearch executes up to 3N subsearches
        over a single HTTP round trip. The trusted subsearch targets the
        trusted index via its own ``_msearch`` header (rather than a separate
        request), is filtered to ``source_table: raw.scraped_articles_trusted``,
        carries a small result cap (``trusted_size``) and its own short
        query-level ``timeout``, and disables total-hit counting. The
        response's ``responses`` array is validated for exact count and
        order; an individual subsearch that returns an ``error`` object
        degrades only that channel for that subquery, leaving the rest intact
        (including the other two channels and every other subquery).
        """
        if not requests:
            return []
        # Same profile-driven resolution as trusted_bm25_search (T36): article
        # grain has no separate trusted index structurally, so the profile
        # forces the main index regardless of trusted_bm25_index's value.
        if self.profile.trusted_channel_shape == "same_index_filtered":
            trusted_index = self.config.index
        else:
            trusted_index = self.config.trusted_bm25_index or self.config.index
        lines: list[Mapping[str, Any]] = []
        # Each entry records which (subquery, channel) the corresponding response
        # position belongs to, so per-item failures map back deterministically.
        slots: list[tuple[str, str]] = []
        for request in requests:
            if request.bm25_size < 1 or request.vector_size < 1:
                raise RetrievalValidationError("batch search sizes must be positive")
            if request.trusted_size is not None and request.trusted_size < 1:
                raise RetrievalValidationError("batch search sizes must be positive")
            if request.trusted_timeout_s is not None and (
                isinstance(request.trusted_timeout_s, bool)
                or not isinstance(request.trusted_timeout_s, (int, float))
                or not math.isfinite(float(request.trusted_timeout_s))
                or not 0 < request.trusted_timeout_s <= MAX_TRUSTED_OPENSEARCH_TIMEOUT_S
            ):
                raise RetrievalValidationError(
                    "trusted timeout must be > 0 and <= "
                    f"{MAX_TRUSTED_OPENSEARCH_TIMEOUT_S}"
                )
            def append_lane(lane: str, publication_range: tuple[str, str] | None) -> None:
                suffix = "" if lane == "broad" else "_recent"
                lines.append({})
                lines.append({
                    "size": request.bm25_size,
                    "_source": list(self.profile.source_fields),
                    "query": self._bm25_query_body(
                        request.keyword_query, request.metadata_filters,
                        prefilter_article_ids=request.prefilter_article_ids,
                        publication_range=publication_range,
                        publication_precision=request.publication_precision,
                        profile=self.profile,
                    ),
                })
                slots.append((request.subquery_id, f"bm25{suffix}"))
                if request.vector is not None:
                    lines.append({})
                    lines.append({
                        "size": request.vector_size,
                        "_source": list(self.profile.source_fields),
                        "query": self._vector_query_body(
                            request.vector, request.metadata_filters, request.vector_size,
                            prefilter_article_ids=request.prefilter_article_ids,
                            publication_range=publication_range,
                            publication_precision=request.publication_precision,
                            profile=self.profile,
                        ),
                    })
                    slots.append((request.subquery_id, f"vector{suffix}"))
                if request.trusted_size is not None:
                    lines.append({"index": trusted_index})
                    trusted_source_table = (
                        self.profile.trusted_source_table_value or TRUSTED_SOURCE_TABLE
                    )
                    trusted_body: dict[str, Any] = {
                        "size": request.trusted_size,
                        "_source": list(self.profile.source_fields),
                        "query": self._bm25_query_body(
                            request.keyword_query, request.metadata_filters,
                            prefilter_article_ids=(
                                request.prefilter_article_ids
                                if trusted_index == self.config.index else None
                            ),
                            source_table=trusted_source_table,
                            publication_range=publication_range,
                            publication_precision=request.publication_precision,
                            profile=self.profile,
                        ),
                        "track_total_hits": False,
                    }
                    if request.trusted_timeout_s is not None:
                        trusted_body["timeout"] = _format_opensearch_timeout(request.trusted_timeout_s)
                    lines.append(trusted_body)
                    slots.append((request.subquery_id, f"trusted{suffix}"))

            # Lane policy (T73):
            #   recent_lane  -- bare policy language (default/latest): broad is
            #                   deliberately unbounded so strong older evidence
            #                   remains reachable, plus a bounded recent lane
            #                   whose hits are tagged for disclosure.
            #   strict_scope -- the analyst named the span (today, yesterday,
            #                   "past 24 hours", "in 2021"): ONE bounded lane
            #                   and no unbounded fallback, so an out-of-scope
            #                   article can never enter the candidate pool.
            #   neither      -- no bound (open scope / policy disabled).
            if request.strict_scope:
                append_lane("broad", request.publication_range)
            else:
                append_lane("broad", None if request.recent_lane else request.publication_range)
                if request.recent_lane and request.publication_range is not None:
                    append_lane("recent", request.publication_range)
        payload = self._post_ndjson(f"{self.config.index}/_msearch", lines)
        responses = payload.get("responses")
        if not isinstance(responses, list) or len(responses) != len(slots):
            got = len(responses) if isinstance(responses, list) else type(responses).__name__
            raise ExternalServiceError(
                f"OpenSearch _msearch returned {got} responses for {len(slots)} subsearches"
            )
        bm25: dict[str, tuple[SearchHit, ...]] = {}
        vector: dict[str, tuple[SearchHit, ...]] = {}
        trusted: dict[str, tuple[SearchHit, ...]] = {}
        bm25_error: dict[str, str] = {}
        vector_error: dict[str, str] = {}
        trusted_error: dict[str, str] = {}
        recent_bm25: dict[str, tuple[SearchHit, ...]] = {}
        recent_vector: dict[str, tuple[SearchHit, ...]] = {}
        recent_trusted: dict[str, tuple[SearchHit, ...]] = {}
        recent_bm25_error: dict[str, str] = {}
        recent_vector_error: dict[str, str] = {}
        recent_trusted_error: dict[str, str] = {}
        channel_store: dict[str, tuple[dict[str, tuple[SearchHit, ...]], dict[str, str]]] = {
            "bm25": (bm25, bm25_error),
            "vector": (vector, vector_error),
            "trusted": (trusted, trusted_error),
            "bm25_recent": (recent_bm25, recent_bm25_error),
            "vector_recent": (recent_vector, recent_vector_error),
            "trusted_recent": (recent_trusted, recent_trusted_error),
        }
        for (subquery_id, channel), response in zip(slots, responses):
            if not isinstance(response, Mapping):
                if channel.endswith("trusted"):
                    trusted_error[subquery_id] = "ExternalServiceError"
                    trusted[subquery_id] = ()
                    continue
                raise ExternalServiceError("OpenSearch _msearch response item must be an object")
            store, errors = channel_store[channel]
            if "error" in response:
                errors[subquery_id] = "ExternalServiceError"
                store[subquery_id] = ()
                continue
            # A trusted subsearch that reports ``timed_out: true`` returned
            # partial/empty hits rather than an ``error`` object. Treat it as a
            # trusted-channel degradation so incomplete trusted results are not
            # fused, while BM25/vector for the same subquery are preserved. A
            # normal successful response carries ``timed_out: false`` and is left
            # untouched. (T14 review 014 P2)
            if channel.endswith("trusted") and response.get("timed_out") is True:
                errors[subquery_id] = "ExternalServiceError"
                store[subquery_id] = ()
                continue
            try:
                store[subquery_id] = tuple(self._parse_search_hits(response))
            except Exception:
                if not channel.endswith("trusted"):
                    raise
                # A malformed trusted response is isolated to the trusted
                # channel; normal BM25/vector results remain usable.
                errors[subquery_id] = "ExternalServiceError"
                store[subquery_id] = ()
        return [
            SubquerySearchResult(
                subquery_id=request.subquery_id,
                bm25_hits=bm25.get(request.subquery_id, ()),
                vector_hits=vector.get(request.subquery_id, ()),
                bm25_error=bm25_error.get(request.subquery_id),
                vector_error=vector_error.get(request.subquery_id),
                trusted_hits=trusted.get(request.subquery_id, ()),
                trusted_error=trusted_error.get(request.subquery_id),
                recent_bm25_hits=recent_bm25.get(request.subquery_id, ()),
                recent_vector_hits=recent_vector.get(request.subquery_id, ()),
                recent_trusted_hits=recent_trusted.get(request.subquery_id, ()),
                recent_bm25_error=recent_bm25_error.get(request.subquery_id),
                recent_vector_error=recent_vector_error.get(request.subquery_id),
                recent_trusted_error=recent_trusted_error.get(request.subquery_id),
            )
            for request in requests
        ]

    def mget_chunks(self, chunk_ids: list[str]) -> list[SearchHit]:
        if len(chunk_ids) != len(set(chunk_ids)):
            raise RetrievalValidationError("mget chunk_ids must be unique")
        if not chunk_ids:
            return []
        payload = self._post(
            f"{self.config.index}/_mget",
            {
                "docs": [
                    {"_id": chunk_id, "_source": list(SOURCE_FIELDS)}
                    for chunk_id in chunk_ids
                ]
            },
        )
        documents = payload.get("docs")
        if not isinstance(documents, list):
            raise ExternalServiceError("OpenSearch mget response is missing docs")
        hits: list[SearchHit] = []
        for document in documents:
            if not isinstance(document, Mapping):
                raise ExternalServiceError("OpenSearch mget document must be an object")
            if not document.get("found"):
                continue
            hit = dict(document)
            hit["_score"] = 0.0
            hits.append(SearchHit.from_opensearch(hit))
        return hits

    def prefilter_metadata(
        self,
        subqueries: Sequence[Subquery],
        *,
        max_article_ids: int,
        profile: IndexGrainProfile = CHUNK_GRAIN_PROFILE,
    ) -> dict[str, list[int] | list[str]]:
        """Bounded metadata-only prefilter (T5): map subqueries to article IDs.

        For each subquery with non-empty (whitelisted) ``metadata_filters``,
        runs one metadata-only, filter-context subsearch (no text relevance,
        no ``chunk_text``/scoring) inside a single ``_msearch`` request,
        collapsed to unique identity values so chunk-level storage never
        inflates the article budget. Subqueries with no eligible filters are
        skipped entirely (absent from both the request and the result dict).
        The per-subquery result is capped at ``max_article_ids``, and the
        query ``size`` is separately clamped to OpenSearch's default result
        window so a large cap cannot trigger a transport error.

        T38: ``article_id`` alone is not a safe collapse/identity key at
        article grain (``profile.trusted_channel_shape ==
        "same_index_filtered"``) -- ``scraped_articles`` and
        ``scraped_articles_trusted`` share one OpenSearch index and can carry
        the same numeric ``article_id`` for two different real documents. At
        that grain: the OpenSearch-side ``collapse: {"field": "article_id"}``
        clause is OMITTED entirely (there is no chunk-multiplication to
        collapse away when one document already is one article), and the
        client-side collapse uses ``_prefilter_hits_to_doc_ids`` (keyed on the
        source_table-qualified ``doc_id``, i.e. the real OpenSearch ``_id``)
        instead of ``_prefilter_hits_to_article_ids``. At chunk grain
        (``"separate_index"``) both stay byte-identical to pre-T38: the
        collapse clause is present and the result is client-side-collapsed on
        bare ``article_id`` via ``_prefilter_hits_to_article_ids``.

        T37 follow-up (found during verification, fixed rather than left as a
        known gap): ``profile`` is an explicit defaulted parameter, NOT read
        from ``self.profile`` -- ``tests/test_metadata_prefilter.py``
        (off-limits) invokes this method unbound against a bare
        ``MagicMock()`` ``self`` with no real ``.profile`` attribute, and a
        bare MagicMock's auto-generated ``.profile`` is not
        ``CHUNK_GRAIN_PROFILE`` and would silently corrupt the filter-type
        dispatch below. An explicit defaulted parameter (the same convention
        as ``_bm25_query_body``'s ``profile=`` kwarg, T35.5) sidesteps this
        entirely: the off-limits test never passes ``profile=``, so it keeps
        defaulting to ``CHUNK_GRAIN_PROFILE`` exactly as before, while the
        real caller (``HybridRetrievalPipeline._run_prefilter``, which has
        ``self.profile``) passes it explicitly.
        """
        if isinstance(max_article_ids, bool) or not isinstance(max_article_ids, int):
            raise RetrievalValidationError("prefilter max_article_ids must be an integer")
        if max_article_ids < 1:
            raise RetrievalValidationError("prefilter max_article_ids must be >= 1")
        # T38: at article grain, article_id has no source_table dimension and
        # collapsing/collecting on it alone would conflate two distinct real
        # documents that happen to share a numeric article_id across tables.
        use_doc_ids = profile.trusted_channel_shape == "same_index_filtered"
        eligible: list[tuple[str, Mapping[str, Any], list[dict[str, Any]]]] = []
        for subquery in subqueries:
            clauses = build_filter_clauses(subquery.metadata_filters, profile=profile)
            if clauses:
                eligible.append((subquery.id, subquery.metadata_filters, clauses))
        if not eligible:
            return {}
        size = min(max_article_ids, DEFAULT_PREFILTER_RESULT_WINDOW)
        lines: list[Mapping[str, Any]] = []
        for _subquery_id, metadata_filters, clauses in eligible:
            source_fields = sorted({"article_id", *metadata_filters.keys()})
            query_body: dict[str, Any] = {
                "size": size,
                "_source": source_fields,
                "query": {"bool": {"filter": clauses}},
            }
            if not use_doc_ids:
                query_body["collapse"] = {"field": "article_id"}
            lines.append({})
            lines.append(query_body)
        payload = self._post_ndjson(f"{self.config.index}/_msearch", lines)
        responses = payload.get("responses")
        if not isinstance(responses, list) or len(responses) != len(eligible):
            got = len(responses) if isinstance(responses, list) else type(responses).__name__
            raise ExternalServiceError(
                f"OpenSearch prefilter _msearch returned {got} responses for {len(eligible)} subsearches"
            )
        result: dict[str, list[int] | list[str]] = {}
        for (subquery_id, _metadata_filters, _clauses), response in zip(eligible, responses):
            if not isinstance(response, Mapping):
                raise ExternalServiceError("OpenSearch prefilter response item is not an object")
            if "error" in response:
                error_obj = response["error"]
                reason = error_obj.get("reason") if isinstance(error_obj, Mapping) else error_obj
                raise ExternalServiceError(
                    f"OpenSearch prefilter subsearch failed: {reason or 'unknown'}"
                )
            if response.get("timed_out") is True:
                raise ExternalServiceError("OpenSearch prefilter subsearch timed out")
            hits_container = response.get("hits")
            if not isinstance(hits_container, Mapping) or not isinstance(hits_container.get("hits"), list):
                raise ExternalServiceError("OpenSearch prefilter response is missing hits.hits list")
            pseudo_hits: list[Any] = []
            for hit in hits_container["hits"]:
                if not isinstance(hit, Mapping):
                    raise ExternalServiceError("OpenSearch prefilter hit must be an object")
                source = hit.get("_source")
                if not isinstance(source, Mapping):
                    raise ExternalServiceError("OpenSearch prefilter hit._source must be an object")
                article_id = source.get("article_id")
                if isinstance(article_id, bool) or not isinstance(article_id, int):
                    raise ExternalServiceError("OpenSearch prefilter hit article_id must be an integer")
                doc_id: str | None = None
                if use_doc_ids:
                    # doc_id is the real OpenSearch _id (already
                    # source_table-qualified by construction, T32's
                    # id_builder: f"{source_table}-{article_id}") -- reading
                    # it directly off the hit avoids needing source_table as
                    # an extra requested _source field.
                    hit_id = hit.get("_id")
                    if not isinstance(hit_id, str) or not hit_id.strip():
                        raise ExternalServiceError("OpenSearch prefilter hit._id must be a non-blank string")
                    doc_id = hit_id
                pseudo_hits.append(types.SimpleNamespace(article_id=article_id, doc_id=doc_id))
            result[subquery_id] = (
                _prefilter_hits_to_doc_ids(pseudo_hits, cap=max_article_ids)
                if use_doc_ids
                else _prefilter_hits_to_article_ids(pseudo_hits, cap=max_article_ids)
            )
        return result


@dataclass(frozen=True)
class EmbeddingQueryConfig:
    endpoint: str
    model: str = "bge-m3"
    vector_dimension: int = 1024
    api_key: str | None = field(default=None, repr=False)
    timeout_s: float = 60.0
    verify_tls: bool = True

    def __post_init__(self) -> None:
        if not self.endpoint.strip() or not self.model.strip():
            raise ValueError("embedding endpoint and model must not be blank")
        if self.vector_dimension < 1 or self.timeout_s <= 0:
            raise ValueError("embedding vector_dimension and timeout_s must be positive")


class OpenAIQueryEmbeddingClient:
    def __init__(self, config: EmbeddingQueryConfig, *, session: Any | None = None):
        self.config = config
        if session is None:
            import requests

            session = requests.Session()
        self.session = session

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts or any(not isinstance(text, str) or not text.strip() for text in texts):
            raise RetrievalValidationError("embedding texts must be a non-empty list of non-blank strings")
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        try:
            response = self.session.post(
                self.config.endpoint,
                json={"model": self.config.model, "input": texts},
                headers=headers,
                timeout=self.config.timeout_s,
                verify=self.config.verify_tls,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            raise ExternalServiceError("embedding request failed") from exc
        data = payload.get("data") if isinstance(payload, Mapping) else None
        if not isinstance(data, list) or len(data) != len(texts):
            raise ExternalServiceError("embedding response count does not match input count")
        ordered: list[list[float] | None] = [None] * len(texts)
        for item in data:
            if not isinstance(item, Mapping):
                raise ExternalServiceError("embedding response item must be an object")
            index = item.get("index")
            vector = item.get("embedding")
            if isinstance(index, bool) or not isinstance(index, int) or index < 0 or index >= len(texts):
                raise ExternalServiceError(f"embedding response has invalid index {index!r}")
            if ordered[index] is not None:
                raise ExternalServiceError(f"embedding response has duplicate index {index}")
            if not isinstance(vector, list) or len(vector) != self.config.vector_dimension:
                raise ExternalServiceError(
                    f"embedding response dimension must be {self.config.vector_dimension}"
                )
            normalized: list[float] = []
            for value in vector:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ExternalServiceError("embedding vector values must be numeric")
                numeric = float(value)
                if not math.isfinite(numeric):
                    raise ExternalServiceError("embedding vector values must be finite")
                normalized.append(numeric)
            ordered[index] = normalized
        if any(vector is None for vector in ordered):
            raise ExternalServiceError("embedding response is missing one or more indexes")
        return [vector for vector in ordered if vector is not None]


@dataclass(frozen=True)
class RerankerConfig:
    endpoint: str
    model: str = "bge-reranker"
    request_style: str = "jina"
    api_key: str | None = field(default=None, repr=False)
    timeout_s: float = 60.0
    verify_tls: bool = True

    def __post_init__(self) -> None:
        if not self.endpoint.strip():
            raise ValueError("reranker endpoint must not be blank")
        if self.request_style not in {"jina", "tei"}:
            raise ValueError("reranker request_style must be 'jina' or 'tei'")
        if self.request_style == "jina" and not self.model.strip():
            raise ValueError("jina-style reranker model must not be blank")
        if self.timeout_s <= 0:
            raise ValueError("reranker timeout_s must be positive")


class BGERerankerHTTPClient:
    """Support Jina/v1-rerank and Hugging Face TEI rerank response shapes.

    Reranker calls run concurrently (one per subquery). An injected session is
    used as-is so tests keep a single observable fake and drive concurrency with
    their own synchronization. When no session is injected, each worker thread
    lazily creates and reuses its own ``requests.Session`` (thread-local), since a
    ``requests.Session`` is not safe to share across threads for live HTTP.
    """

    def __init__(self, config: RerankerConfig, *, session: Any | None = None):
        self.config = config
        self._injected_session = session
        self._local = threading.local()

    def _session(self) -> Any:
        if self._injected_session is not None:
            return self._injected_session
        session = getattr(self._local, "session", None)
        if session is None:
            import requests

            session = requests.Session()
            self._local.session = session
        return session

    def rerank(self, query: str, documents: list[str]) -> list[float]:
        if not isinstance(query, str) or not query.strip():
            raise RetrievalValidationError("reranker query must be non-blank")
        if not documents or any(not isinstance(item, str) or not item.strip() for item in documents):
            raise RetrievalValidationError("reranker documents must be non-empty strings")
        if self.config.request_style == "jina":
            request_body: dict[str, Any] = {
                "model": self.config.model,
                "query": query,
                "documents": documents,
                "top_n": len(documents),
                "return_documents": False,
            }
        else:
            request_body = {"query": query, "texts": documents}
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        try:
            response = self._session().post(
                self.config.endpoint,
                json=request_body,
                headers=headers,
                timeout=self.config.timeout_s,
                verify=self.config.verify_tls,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            raise ExternalServiceError("reranker request failed") from exc
        results = payload.get("results") if isinstance(payload, Mapping) else payload
        if not isinstance(results, list) or len(results) != len(documents):
            raise ExternalServiceError("reranker response must contain one result per document")
        scores: list[float | None] = [None] * len(documents)
        for item in results:
            if not isinstance(item, Mapping):
                raise ExternalServiceError("reranker result must be an object")
            index = item.get("index")
            value = item.get("relevance_score", item.get("score"))
            if isinstance(index, bool) or not isinstance(index, int) or index < 0 or index >= len(documents):
                raise ExternalServiceError(f"reranker response has invalid index {index!r}")
            if scores[index] is not None:
                raise ExternalServiceError(f"reranker response has duplicate index {index}")
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ExternalServiceError(f"reranker score for index {index} must be numeric")
            numeric = float(value)
            if not math.isfinite(numeric):
                raise ExternalServiceError(f"reranker score for index {index} must be finite")
            scores[index] = numeric
        if any(score is None for score in scores):
            raise ExternalServiceError("reranker response is missing one or more indexes")
        return [score for score in scores if score is not None]
