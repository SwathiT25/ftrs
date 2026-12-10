"""Keyword + date-range search over the ``gdelt-chunks`` OpenSearch index,
summarized into a report by the LLM.

Reuses the social-media RAG pipeline's own retrieval code rather than
reimplementing keyword search: ``OpenSearchHTTPBackend.bm25_search`` (built
for the planner pipeline, but a plain, self-contained call underneath it) and
``SearchHit`` for parsing. Connection setup mirrors ``news_service.py``
exactly (same ``DEFAULT_OPENSEARCH_*`` + env auth), for consistency with its
sibling rather than a second config path.

BM25 alone ranks on lexical term overlap, which lets weakly-related documents
(sharing one word with the query) outrank genuinely on-topic ones -- exactly
the "results aren't related to the keyword" complaint. The fix is the same
retrieve-then-rerank pattern the main RAG pipeline already uses (see
``app_support.py``'s ``build_pipeline_from_config``): cast a wide BM25 net for
recall, then re-score every candidate with the already-configured BGE
cross-encoder reranker (``RAG_RERANKER_*`` env vars,
``BGERerankerHTTPClient``) for genuine semantic relevance, and sort/dedup by
*that* score instead of the raw BM25 score. Falls back to BM25 order if the
reranker isn't configured or the call fails -- degraded ranking, not a broken
feature.

No genuine publish-date field exists in this index -- see
``retrieval_clients.DATE_FILTER_FIELDS`` (only ``scraped_at``/``indexed_at``).
``scraped_at`` is deliberately NOT used for filtering, defaulting, or any
other date *decision* in this module -- it was found to actively mislead
(an article scraped in late July can carry a June or even April dateline).
The only real date is the one printed in the article's own wire-style
opening ("New Delhi, July 3 :"), extracted by ``_extract_dateline`` and used
for every date-based decision: which articles match a requested date/range,
and what the date picker defaults to. ``scraped_at`` still appears in the
OpenSearch query as a sampling mechanism where OpenSearch's lack of a real
date index leaves no alternative (see ``fetch_date_bounds``'s docstring) --
never as the value a user-facing decision is actually made on.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import date
from typing import Any

import requests

from app.agents.llm_client import make_llm_client
from rag_pipeline_updated.retrieval import RetrievalValidationError, SearchHit
from rag_pipeline_updated.retrieval_clients import (
    BGERerankerHTTPClient,
    ExternalServiceError,
    OpenSearchHTTPBackend,
    OpenSearchRetrievalConfig,
    RerankerConfig,
)

logger = logging.getLogger("backend.summarizer")

# Same literal defaults as Fotress_SNSF's rag_pipeline_updated/app_support.py
# (DEFAULT_OPENSEARCH_URL/INDEX) -- kept here directly instead of importing
# app_support, which would drag in the whole Yukta agentic pipeline (planner,
# reasoning, india_router, ...) this feature never uses; see this package's
# __init__.py docstring.
_DEFAULT_OPENSEARCH_URL = "http://10.10.180.48:9200"
_DEFAULT_OPENSEARCH_INDEX = "gdelt-chunks"

# How many deduplicated articles are fed into the LLM prompt, and how much of
# each one's text -- bounded the same way this codebase already bounds
# evidence packs elsewhere (RETRIEVAL_CONFIG.evidence_text_cap /
# max_evidence_per_subquery in app/config.py), so one broad keyword doesn't
# blow the prompt up or make the summarization call unpredictably slow.
_SUMMARY_INPUT_ARTICLES = 15
_SNIPPET_CHARS_FOR_LLM = 400
# Wide net for BM25 recall; the reranker (semantic, not lexical) then picks
# the genuinely relevant ones out of this pool. One batched rerank call, not
# one per candidate, so a bigger pool here is cheap. Larger than it would
# need to be for relevance alone, because there's no date filter at the query
# level anymore (see search_and_summarize) -- this pool has to be big enough
# that, after being narrowed to just the requested date window by extracted
# content date, enough candidates still remain.
_BM25_CANDIDATE_POOL = 300
# Below this reranker score, a candidate is discarded rather than padded into
# the results just to reach `limit` -- see the comment at its use site for
# the empirical basis. Only applied when reranking actually ran (raw BM25
# scores are a completely different, unbounded scale).
_MIN_RELEVANCE_SCORE = 0.05

# Wire-service articles conventionally open with a dateline -- "New Delhi,
# July 3 :", "BEIJING, June 17 (Xinhua)" -- which is the article's real date.
# Best-effort extraction from the first ~120 chars (where a real dateline
# lives; a date mentioned deeper in the body is just part of the story, not
# the dateline). Not every article has a parseable dateline -- when it
# doesn't, callers must treat the article's date as unknown, never fall back
# to scraped_at (see module docstring).
_MONTH_NUMBERS = {
    name: i
    for i, names in enumerate(
        [
            ("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"),
            ("may",), ("june", "jun"), ("july", "jul"), ("august", "aug"),
            ("september", "sep", "sept"), ("october", "oct"), ("november", "nov"), ("december", "dec"),
        ],
        start=1,
    )
    for name in names
}
_DATELINE_RE = re.compile(
    r"\b(" + "|".join(sorted(_MONTH_NUMBERS, key=len, reverse=True)) + r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s*(\d{4}))?\b",
    re.IGNORECASE,
)


def _extract_dateline(text: str) -> str | None:
    if not text:
        return None
    match = _DATELINE_RE.search(text[:120])
    if not match:
        return None
    month = _MONTH_NUMBERS.get(match.group(1).lower())
    day = int(match.group(2))
    if not month or not (1 <= day <= 31):
        return None
    year = match.group(3)
    if not year:
        # No year in the dateline (common) -- not inferred from scraped_at
        # (see module docstring); the current real-world year is the only
        # date-independent assumption available.
        year = date.today().year
    try:
        return f"{int(year):04d}-{month:02d}-{day:02d}"
    except ValueError:
        return None


class SummarizerError(RuntimeError):
    """A bounded failure in the search-and-summarize path."""


def _env_str(name: str) -> str | None:
    import os

    return os.environ.get(name)


def _config() -> OpenSearchRetrievalConfig:
    return OpenSearchRetrievalConfig(
        url=_DEFAULT_OPENSEARCH_URL,
        index=_DEFAULT_OPENSEARCH_INDEX,
        user=_env_str("RAG_OPENSEARCH_USER"),
        password=_env_str("RAG_OPENSEARCH_PASSWORD"),
    )


_backend: OpenSearchHTTPBackend | None = None


def _get_backend() -> OpenSearchHTTPBackend:
    global _backend
    if _backend is None:
        _backend = OpenSearchHTTPBackend(_config())
    return _backend


_reranker: BGERerankerHTTPClient | None = None
_reranker_checked = False


def _get_reranker() -> BGERerankerHTTPClient | None:
    """None if RAG_RERANKER_ENDPOINT isn't configured -- same optional-reranker
    convention as Fotress_SNSF's build_pipeline_from_config (app_support.py),
    reimplemented here via direct env reads instead of AppConfig (see this
    package's __init__.py docstring for why)."""
    global _reranker, _reranker_checked
    if not _reranker_checked:
        _reranker_checked = True
        endpoint = _env_str("RAG_RERANKER_ENDPOINT")
        if endpoint:
            _reranker = BGERerankerHTTPClient(
                RerankerConfig(
                    endpoint=endpoint,
                    model=_env_str("RAG_RERANKER_MODEL") or "bge-reranker",
                    request_style=_env_str("RAG_RERANKER_STYLE") or "jina",
                    timeout_s=float(_env_str("RAG_RERANKER_TIMEOUT_S") or "60"),
                    api_key=_env_str("RAG_RERANKER_API_KEY"),
                )
            )
        else:
            logger.warning("RAG_RERANKER_ENDPOINT not set; summarizer search will rank by raw BM25 score only")
    return _reranker


# The real, confirmed constraint (found by getting the actual error body,
# not just the status code): "This model's maximum context length is 512
# tokens" -- PER document, not a batch-count limit (an initial theory that a
# document-count cutoff was involved was wrong: a 25-document batch could
# succeed while a later, *smaller* 23-document batch failed, because it
# happened to include one long article; count was never the variable).
# ~4 chars/token for English is the usual rule of thumb, so 512 tokens is
# roughly 2000 chars, but the query text shares that same 512-token budget
# and tokenization is never exactly 4 chars/token -- capped well under that
# for headroom rather than cutting it close.
_RERANK_DOC_CHAR_CAP = 1000
# Generous batch size purely as a payload-size safety margin now that the
# actual per-document limit is handled -- not load-bearing the way it was
# suspected to be.
_RERANK_BATCH_SIZE = 50


def _rerank_all(reranker: BGERerankerHTTPClient, keyword: str, hits: list[SearchHit]) -> dict[str, float]:
    scores: dict[str, float] = {}
    for start in range(0, len(hits), _RERANK_BATCH_SIZE):
        batch = hits[start : start + _RERANK_BATCH_SIZE]
        documents = [hit.document_text[:_RERANK_DOC_CHAR_CAP] for hit in batch]
        batch_scores = reranker.rerank(keyword, documents)
        scores.update({hit.chunk_id: score for hit, score in zip(batch, batch_scores)})
    return scores


_session = requests.Session()


_DATE_BOUNDS_SAMPLE_SIZE = 500


def fetch_date_bounds() -> dict[str, str | None]:
    """{"min_date", "max_date"} (YYYY-MM-DD) computed from real article dates
    extracted from content (_extract_dateline) -- never from scraped_at (see
    module docstring). OpenSearch has no indexed real-date field, so there is
    no way to ask it directly for "the true min/max article date" the way an
    indexed sort could; a `random_score` sample of lead chunks
    (chunk_number=0, one per article) stands in for that, deliberately
    *not* ordered by scraped_at even as a sampling detail, so the sample
    isn't skewed toward whatever happened to be scraped most recently. Larger
    than the search candidate pool because this only has to run once per page
    load, not once per keyword search."""
    config = _config()
    auth = (config.user, config.password or "") if config.user else None
    try:
        response = _session.post(
            f"{config.url.rstrip('/')}/{config.index}/_search",
            json={
                "size": _DATE_BOUNDS_SAMPLE_SIZE,
                "_source": ["chunk_text"],
                "query": {
                    "function_score": {
                        "query": {"term": {"chunk_number": 0}},
                        "random_score": {},
                    }
                },
            },
            auth=auth,
            timeout=config.timeout_s,
            verify=config.verify_tls,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception:
        logger.exception("date-bounds sample query failed")
        return {"min_date": None, "max_date": None}

    hits = payload.get("hits", {}).get("hits") if isinstance(payload.get("hits"), dict) else None
    if not hits:
        return {"min_date": None, "max_date": None}

    dates = [
        extracted
        for hit in hits
        if (extracted := _extract_dateline((hit.get("_source") or {}).get("chunk_text", "")))
    ]
    if not dates:
        return {"min_date": None, "max_date": None}
    return {"min_date": min(dates), "max_date": max(dates)}


def _dedup_by_article(hits: list[SearchHit], scores: dict[str, float]) -> list[SearchHit]:
    """A keyword can match multiple paragraph chunks of the same article;
    keep only the highest-scoring chunk per article_id, in score order.
    `scores` is keyed by chunk_id -- rerank scores when available, BM25
    scores otherwise (SearchHit is frozen, so scores live alongside it rather
    than mutating .score in place)."""
    best: dict[int, SearchHit] = {}
    for hit in hits:
        current = best.get(hit.article_id)
        if current is None or scores[hit.chunk_id] > scores[current.chunk_id]:
            best[hit.article_id] = hit
    return sorted(best.values(), key=lambda h: scores[h.chunk_id], reverse=True)


def _build_summary_prompt(keyword: str, date_from: str, date_to: str, articles: list[SearchHit]) -> str:
    lines = [
        f'Search keyword: "{keyword}"',
        f"Date range: {date_from} to {date_to}",
        "",
        "Articles (numbered, most relevant first):",
    ]
    for i, hit in enumerate(articles[:_SUMMARY_INPUT_ARTICLES], start=1):
        snippet = hit.chunk_text[:_SNIPPET_CHARS_FOR_LLM].replace("\n", " ").strip()
        lines.append(f"{i}. {hit.heading.strip()}\n   {snippet}")
    return "\n".join(lines)


_SUMMARY_SYSTEM_PROMPT = (
    "You are an intelligence analyst writing a situation report for other analysts. "
    "Given a numbered list of news articles, write a concise, well-organized report: "
    "open with a short overview of the overall situation, then group related events into "
    "themes with a paragraph each, referencing specific articles by their number where "
    "relevant (e.g. \"(see #3)\"). Note any trends or escalation you can infer from dates and "
    "recurring actors. Do not invent facts not present in the articles. Do not include a "
    "references/bibliography section -- the article list is shown separately."
)


def _gdelt_metadata_filters(
    countries: list[str] | None, root_codes: list[str] | None, event_codes: list[str] | None
) -> dict[str, Any]:
    """Builds the `terms` filter dict bm25_search's build_filter_clauses()
    expects (retrieval_clients.py) -- gdelt.action_country/event_root_code/
    event_code are all in ALLOWED_FILTER_FIELDS/KEYWORD_FILTER_FIELDS already.
    An axis with no selections is simply omitted, not sent as an empty list
    (build_filter_clauses rejects empty-list filters as invalid)."""
    filters: dict[str, Any] = {}
    if countries:
        filters["gdelt.action_country"] = list(countries)
    if root_codes:
        filters["gdelt.event_root_code"] = list(root_codes)
    if event_codes:
        filters["gdelt.event_code"] = list(event_codes)
    return filters


def search_and_summarize(
    keyword: str,
    date_from: str,
    date_to: str,
    limit: int = 20,
    *,
    countries: list[str] | None = None,
    root_codes: list[str] | None = None,
    event_codes: list[str] | None = None,
) -> dict[str, Any]:
    backend = _get_backend()
    metadata_filters = _gdelt_metadata_filters(countries, root_codes, event_codes)
    try:
        # No scraped_at filter here on purpose (see module docstring) -- there
        # is no real date field OpenSearch can filter on, so this searches by
        # keyword across the whole index and the date decision happens below,
        # against each candidate's own extracted content date. countries/
        # root_codes/event_codes (Daily Digest only, see routers/digest.py)
        # narrow by GDELT's own structured fields on the same document,
        # independent of that dateline-based date decision.
        hits = backend.bm25_search(keyword, metadata_filters, size=_BM25_CANDIDATE_POOL)
    except (RetrievalValidationError, ExternalServiceError) as exc:
        raise SummarizerError(f"search failed for keyword={keyword!r}") from exc

    # The only date decision in this function: does this candidate's own,
    # extracted article date fall in the requested window? A candidate with
    # no parseable dateline can't be confirmed either way and is excluded
    # rather than guessed in via scraped_at.
    datelines = {hit.chunk_id: _extract_dateline(hit.chunk_text) for hit in hits}
    hits = [
        hit for hit in hits
        if datelines[hit.chunk_id] is not None and date_from <= datelines[hit.chunk_id] <= date_to
    ]

    # BM25 order by default; replaced with true semantic relevance below when
    # the reranker is available (see module docstring for why this matters).
    scores = {hit.chunk_id: hit.score for hit in hits}
    used_reranker = False
    reranker = _get_reranker()
    if reranker and hits:
        try:
            scores = _rerank_all(reranker, keyword, hits)
            used_reranker = True
        except (RetrievalValidationError, ExternalServiceError):
            logger.exception("reranker call failed for keyword=%r; falling back to BM25 order", keyword)

    # BM25's OR-semantics multi_match matches a document containing *any* one
    # query term -- for a multi-word keyword like "Pakistan-occupied Kashmir"
    # that pulls in every article mentioning just "Pakistan" (a much more
    # common word than the actual topic), so the candidate pool can be mostly
    # noise even before reranking. The reranker's relative order over that
    # pool was still correct (confirmed empirically: the one candidate
    # actually about Kashmir scored ~6x higher than the next-best), but
    # taking the top `limit` regardless of *absolute* score papered over the
    # fact that nothing in the pool was a strong match, and the LLM summary
    # ended up faithfully describing the noise instead. This score is a
    # calibrated probability-like value (cross-encoder sigmoid output), not a
    # percentile, so an absolute floor is meaningful across different
    # queries: genuinely relevant results in testing scored 0.9+, while an
    # essentially-unrelated pool topped out at 0.012.
    if used_reranker:
        hits = [hit for hit in hits if scores[hit.chunk_id] >= _MIN_RELEVANCE_SCORE]

    articles = _dedup_by_article(hits, scores)[:limit]

    if not articles:
        return {
            "summary": (
                "No sufficiently relevant articles were found for this keyword and date range. "
                "Try a broader date range or a different keyword."
            ),
            "count": 0,
            "events": [],
        }

    try:
        client = make_llm_client(max_tokens=2048)
        response = client.generate(
            [
                {"role": "system", "content": _SUMMARY_SYSTEM_PROMPT},
                {"role": "user", "content": _build_summary_prompt(keyword, date_from, date_to, articles)},
            ]
        )
        summary = response.content
    except Exception:
        logger.exception("summarization LLM call failed for keyword=%r", keyword)
        summary = (
            "Automatic summarization is unavailable right now; showing the matching "
            "articles below without a generated report."
        )

    events = [
        {
            "id": hit.chunk_id,
            "headline": hit.heading.strip(),
            "snippet": hit.chunk_text[:280].replace("\n", " ").strip(),
            "url": hit.sourceurl,
            "source": hit.source_domain,
            "scraped_at": hit.source.get("scraped_at"),
            "dateline": datelines[hit.chunk_id],
            "score": round(scores[hit.chunk_id], 3),
        }
        for hit in articles
    ]
    return {"summary": summary, "count": len(events), "events": events}
