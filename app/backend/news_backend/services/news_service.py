"""Recent-news query against the existing ``gdelt-chunks`` OpenSearch index.

Deliberately independent of ``rag_pipeline_updated.retrieval.HybridRetrievalPipeline``
(that path is hybrid BM25+vector search over planner subqueries; this is a
simple recent-documents fetch). It does reuse, from the existing pipeline
code, the things that encode the actual index contract rather than guessing:
``OpenSearchRetrievalConfig`` for connection/validation, ``SOURCE_FIELDS`` for
exactly which fields the ingester writes, and ``SearchHit.from_opensearch``
for hit parsing/validation (chunk_id lineage, required fields, etc).

ASSUMPTIONS (see the chat response for the full list): there is no confirmed
"topic" field or true publish timestamp in the index, so this clusters by
(source_domain, scraped_at date) and uses ``scraped_at`` as a ``published_at``
proxy, per the explicit fallback instruction. The country filter is matched
as free text against several plausible fields (`gdelt.action_country`,
`gdelt.action_location`, `risk.region/state/city`, `heading`) since the exact
semantics of those fields (code vs. name) could not be confirmed from the
code alone.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Mapping

from rag_pipeline_updated.app_support import (
    DEFAULT_OPENSEARCH_INDEX,
    DEFAULT_OPENSEARCH_URL,
    ENV_OPENSEARCH_PASSWORD,
    ENV_OPENSEARCH_USER,
)
from rag_pipeline_updated.retrieval import RetrievalValidationError, SearchHit
from rag_pipeline_updated.retrieval_clients import SOURCE_FIELDS, OpenSearchRetrievalConfig

logger = logging.getLogger("backend.news")


class NewsServiceError(RuntimeError):
    """A bounded OpenSearch failure for the recent-news query."""


@dataclass(frozen=True)
class TimelineEvent:
    date: str | None
    event: str
    url: str


@dataclass(frozen=True)
class NewsTopic:
    id: str
    headline: str
    snippet: str
    url: str
    source: str
    country: str
    published_at: str | None
    timeline: tuple[TimelineEvent, ...]


def _env_str(name: str) -> str | None:
    import os

    return os.environ.get(name)


class NewsQueryService:
    def __init__(self, config: OpenSearchRetrievalConfig | None = None, *, session: Any | None = None):
        self.config = config or OpenSearchRetrievalConfig(
            url=DEFAULT_OPENSEARCH_URL,
            index=DEFAULT_OPENSEARCH_INDEX,
            user=_env_str(ENV_OPENSEARCH_USER),
            password=_env_str(ENV_OPENSEARCH_PASSWORD),
        )
        if session is None:
            import requests

            session = requests.Session()
        self.session = session

    @property
    def _auth(self) -> tuple[str, str] | None:
        if self.config.user:
            return self.config.user, self.config.password or ""
        return None

    def _build_query(self, country: str | None) -> dict[str, Any]:
        # chunk_number == 0 is the lead/heading-bearing chunk per article per
        # the paragraph-chunking order documented in the ingester, so this
        # returns one representative chunk per article rather than every
        # paragraph of every article.
        must: list[dict[str, Any]] = [{"term": {"chunk_number": 0}}]
        if country and country.strip():
            term = country.strip()
            should = [
                {"match": {"gdelt.action_country": {"query": term}}},
                {"match": {"gdelt.action_location": {"query": term}}},
                {"match": {"risk.region": {"query": term}}},
                {"match": {"risk.state": {"query": term}}},
                {"match": {"risk.city": {"query": term}}},
                {"match": {"heading": {"query": term}}},
            ]
            must.append({"bool": {"should": should, "minimum_should_match": 1}})
        return {"bool": {"must": must}}

    def _search(self, *, size: int, country: str | None) -> list[SearchHit]:
        body = {
            "size": size,
            "_source": list(SOURCE_FIELDS),
            "query": self._build_query(country),
            "sort": [{"scraped_at": {"order": "desc", "unmapped_type": "date"}}],
            # Sorting by scraped_at instead of relevance makes OpenSearch return
            # "_score": null, which SearchHit.from_opensearch rejects as invalid.
            "track_scores": True,
        }
        url = f"{self.config.url.rstrip('/')}/{self.config.index}/_search"
        try:
            response = self.session.post(
                url,
                json=body,
                auth=self._auth,
                timeout=self.config.timeout_s,
                verify=self.config.verify_tls,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:  # HTTP client types vary under injected sessions
            raise NewsServiceError("OpenSearch recent-news query failed") from exc
        if not isinstance(payload, Mapping):
            raise NewsServiceError("OpenSearch recent-news response must be an object")
        hits_container = payload.get("hits")
        raw_hits = hits_container.get("hits") if isinstance(hits_container, Mapping) else None
        if not isinstance(raw_hits, list):
            raise NewsServiceError("OpenSearch recent-news response is missing hits.hits")
        hits: list[SearchHit] = []
        for item in raw_hits:
            try:
                hits.append(SearchHit.from_opensearch(item))
            except RetrievalValidationError as exc:
                # Skip a malformed document rather than failing the whole
                # request; the ingester's contract can drift over time.
                logger.warning("skipping malformed recent-news document: %s", exc)
        return hits

    @staticmethod
    def _date_key(scraped_at: Any) -> str:
        if isinstance(scraped_at, str) and len(scraped_at) >= 10:
            return scraped_at[:10]
        return "unknown-date"

    @staticmethod
    def _best_country(hit: SearchHit) -> str:
        gdelt = hit.source.get("gdelt")
        if isinstance(gdelt, Mapping):
            action_country = gdelt.get("action_country")
            if isinstance(action_country, str) and action_country.strip():
                return action_country.strip()
        risk = hit.source.get("risk")
        if isinstance(risk, Mapping):
            for field_name in ("region", "state", "city"):
                value = risk.get(field_name)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return "unknown"

    def _cluster_into_topics(self, hits: list[SearchHit], *, limit: int) -> list[NewsTopic]:
        buckets: dict[str, list[SearchHit]] = {}
        domains: dict[str, str] = {}
        for hit in hits:
            date_key = self._date_key(hit.source.get("scraped_at"))
            domain = (hit.source_domain or "unknown").strip() or "unknown"
            bucket_key = f"{domain.casefold()}|{date_key}"
            buckets.setdefault(bucket_key, []).append(hit)
            domains[bucket_key] = domain

        topics: list[NewsTopic] = []
        for bucket_key, articles in buckets.items():
            ordered = sorted(articles, key=lambda h: str(h.source.get("scraped_at") or ""), reverse=True)
            lead = ordered[0]

            timeline: list[TimelineEvent] = []
            seen_doc_ids: set[str] = set()
            for article in ordered:
                # Dedupe by doc_id (T33; was chunk_id, which is None at
                # article grain and would collapse every article past the
                # first in a bucket), not scraped_at: batch-scraped articles
                # routinely share an identical scraped_at timestamp, and
                # deduping on that would collapse distinct articles (and drop
                # their URLs) into a single timeline entry.
                if article.doc_id in seen_doc_ids:
                    continue
                seen_doc_ids.add(article.doc_id)
                scraped_at = article.source.get("scraped_at")
                scraped_at = scraped_at if isinstance(scraped_at, str) else None
                headline = article.heading.strip() or article.chunk_text[:120].strip()
                timeline.append(TimelineEvent(date=scraped_at, event=headline, url=article.sourceurl))
            timeline.sort(key=lambda event: event.date or "", reverse=True)

            snippet = lead.chunk_text.strip().replace("\n", " ")[:200]
            published_at = lead.source.get("scraped_at")
            topics.append(
                NewsTopic(
                    id=bucket_key,
                    headline=lead.heading.strip() or lead.chunk_text[:80].strip(),
                    snippet=snippet,
                    url=lead.sourceurl,
                    source=domains[bucket_key],
                    country=self._best_country(lead),
                    published_at=published_at if isinstance(published_at, str) else None,
                    timeline=tuple(timeline),
                )
            )

        topics.sort(key=lambda topic: topic.published_at or "", reverse=True)
        return topics[:limit]

    def fetch_recent_topics(self, *, limit: int, country: str | None) -> list[dict[str, Any]]:
        """Fetch and cluster recent news into topics. Returns plain dicts for the router."""
        bounded_limit = max(1, min(int(limit), 50))
        fetch_size = min(500, max(bounded_limit * 10, 50))
        hits = self._search(size=fetch_size, country=country)
        topics = self._cluster_into_topics(hits, limit=bounded_limit)
        return [
            {
                "id": topic.id,
                "headline": topic.headline,
                "snippet": topic.snippet,
                "url": topic.url,
                "source": topic.source,
                "country": topic.country,
                "published_at": topic.published_at,
                "timeline": [
                    {"date": event.date, "event": event.event, "url": event.url} for event in topic.timeline
                ],
            }
            for topic in topics
        ]


news_service = NewsQueryService()
