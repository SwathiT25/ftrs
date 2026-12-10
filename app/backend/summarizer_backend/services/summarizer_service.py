"""Hybrid keyword + semantic, date-range search over the ``gdelt-chunks``
OpenSearch index, summarized into a report by the LLM.

Reuses the social-media RAG pipeline's own retrieval code rather than
reimplementing search: ``OpenSearchHTTPBackend.bm25_search``/``vector_search``
(built for the planner pipeline, but plain, self-contained calls underneath
it) and ``SearchHit`` for parsing. Connection setup mirrors ``news_service.py``
exactly (same ``DEFAULT_OPENSEARCH_*`` + env auth), for consistency with its
sibling rather than a second config path.

The ``keyword`` a caller passes in may be a comma-separated list
("india,china,pakistan,bangladesh") -- ``_split_keywords`` breaks it into
individual terms, and ``search_and_summarize`` runs the full BM25 + vector
recall pass (and later, reranking) separately per term, unioning the pools by
doc_id rather than sending the whole string to OpenSearch as one combined
phrase. A single-word keyword is just the N=1 case of that same loop.

Two problems, two fixes, both in ``search_and_summarize``:

- BM25 alone only finds articles sharing a literal word with the query, so a
  relevant article covering the same event in different words (a protest
  reported as "unrest" or "demonstrations") never enters the candidate pool
  at all -- a recall gap. Fixed by also running a vector (semantic) search
  over the keyword's embedding (``_embed_keyword``, reads the same
  ``EMBEDDING_URL``/``EMBEDDING_MODEL`` env vars the social pipeline uses)
  and unioning its hits into the BM25 pool by chunk_id. Fails open to
  BM25-only recall when embedding is unset or the call fails.
- BM25 (and vector similarity) both rank on shallow signal, which lets a
  weakly-related document outrank a genuinely on-topic one -- exactly the
  "results aren't related to the keyword" complaint. Fixed by the same
  retrieve-then-rerank pattern the main RAG pipeline already uses (see
  ``app_support.py``'s ``build_pipeline_from_config``): cast a wide net for
  recall (both channels above), then re-score every candidate with the
  already-configured BGE cross-encoder reranker (``RAG_RERANKER_*`` env vars,
  ``BGERerankerHTTPClient``) for genuine semantic relevance, and sort/dedup by
  *that* score instead of the raw retrieval score. Falls back to BM25/vector
  order if the reranker isn't configured or the call fails -- degraded
  ranking, not a broken feature.

``scraped_at`` is deliberately NOT used for filtering, defaulting, or any
other date *decision* for GDELT-discovered articles (``source_table`` other
than ``scraped_articles_trusted``) in this module -- it was found to
actively mislead (an article scraped in late July can carry a June or even
April dateline). ``scraped_at`` still appears in the OpenSearch query as a
sampling mechanism where OpenSearch's lack of a real date index leaves no
alternative (see ``fetch_date_bounds``'s docstring) -- never as the value a
user-facing decision is actually made on for that source.

A candidate's real date is instead resolved from four signals, tried in
order of reliability (``_resolve_hit_date``):

0. **Trusted-source articles** (``hit.source_table ==
   "scraped_articles_trusted"``) come from a curated, directly-scraped
   source list (``trusted_sources_url``), not from GDELT event/mention
   discovery, so signals 1-2 below never match for them -- there is nothing
   to look up in GDELT's tables for a URL GDELT never saw. They still carry
   their own ``published_at`` (signal 3), which is what actually resolves
   them; never their ``scraped_at``/``ingested_at``, which reflects when the
   batch ingestion job ran, not when the article was published -- confirmed
   directly against production, a single ingestion day's trusted batch
   spanned publish dates from three-plus weeks earlier.
1. GDELT's raw mentions table, ``raw.gdelt_mentions.mentiontimedate`` in
   shaktidb_news (``_resolve_mention_dates``), matched by this exact article's own URL
   (``mentionidentifier``) via ``_news_dsn()`` -- when
   GDELT recorded *this specific article* as a mention, which stays accurate
   even when an old event is picked up again by a brand-new article (unlike
   signal 2 below, which is event-level, not article-level).
2. The GDELT event's own ``dateadded`` (``_resolve_event_dates``),
   ``raw.gdelt_events`` in shaktidb_news looked up by the ``gdelt.globaleventid`` a
   candidate's metadata carries -- a real, indexed timestamp from the raw feed
   itself (via ``_news_dsn()``), not a guess and not a derived table. This is
   when the *event* was first identified, not necessarily when this specific
   article ran -- weaker than signal 1, used only when no mention-table match
   exists. Every GDELT stamp is UTC and is converted to IST (``_DAY_TZ``) before
   it is compared with a requested day or handed to the UI.
3. ``published_at`` metadata, when OpenSearch has it -- populated on ~9% of
   candidates, and largely a *different* 9% than the others, so it still
   adds real coverage on top of them.
4. The date printed in the article's own wire-style opening ("New Delhi,
   July 3 :"), extracted by ``_extract_dateline`` -- populated on ~10-27% of
   candidates depending on keyword, and the only signal available at all
   before this module could reach GDELT's own tables.

Combined, these catch meaningfully more candidates than any one alone
(measured overlap: mostly disjoint, not redundant) -- important because a
"Single Date" search only keeps candidates whose resolved date falls exactly
on the requested day, so every candidate that resolves to *no* date at all is
simply invisible to it regardless of topical relevance. Even combined, none
of the GDELT-derived signals (1-2) can resolve a date more recent than
GDELT's own event/mention pipeline has processed for that specific URL --
observed in practice to lag freshly-scraped articles by roughly a week, a
constraint of GDELT's own processing, not of this lookup.

A second, distinct recall gap sits upstream of all of the above: retrieval
itself. ``backend.bm25_search``/``vector_search`` rank purely on text
relevance (OpenSearch's ``multi_match`` score) with no notion of date at
all, and are capped at ``_BM25_CANDIDATE_POOL`` results. Against a corpus
spanning years, a common single-word keyword's top-N most *textually*
relevant documents are effectively date-random -- a specific day's articles
are a thin slice of everything that word ever matched, so they rarely
survive into that capped top-N at all (measured directly: for a real
one-day, ~1000-3000-article slice, only 0-2 of them showed up in the
default 300-result pool). No amount of downstream date-resolution logic
helps once the relevant articles never entered the pool to begin with.

``_date_scoped_article_ids`` fixes this for narrow date windows (see its own
docstring) by resolving the date-qualified article universe FIRST, from
GDELT's raw event/mention tables plus trusted-source ingestion time, and
passing it to bm25_search/vector_search as ``prefilter_article_ids`` --
so relevance ranking only ever competes within that day's own articles,
never the whole historical corpus. Falls back to the original,
unrestricted relevance-first retrieval (unchanged) for date ranges too wide
to resolve this way -- see ``_DATE_PREFILTER_MAX_DAYS``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
import requests
from psycopg.rows import dict_row

# Vendored copies, not backend/app/ and backend/rag_pipeline_updated/. Those
# top-level packages exist in this repo but hold much larger, diverged versions
# of the same modules (thousands of differing lines), so the summarizer keeps
# the trimmed variants it was written against under _vendor/.
from .._vendor.index_profile import IndexGrainProfile, get_index_grain_profile
from .._vendor.llm_client import make_llm_client
from .cancel import CancelToken, SummarizeCancelled, check as _check_cancel  # noqa: F401
from . import satp_lane
from . import sources as source_filter
from .._vendor.retrieval import RetrievalValidationError, SearchHit
from .._vendor.retrieval_clients import (
    BGERerankerHTTPClient,
    ExternalServiceError,
    OpenSearchHTTPBackend,
    OpenSearchRetrievalConfig,
    RerankerConfig,
    build_filter_clauses,
)

logger = logging.getLogger("backend.summarizer")

# Same literal defaults as Fotress_SNSF's rag_pipeline_updated/app_support.py
# (DEFAULT_OPENSEARCH_URL/INDEX) -- kept here directly instead of importing
# app_support, which would drag in the whole Yukta agentic pipeline (planner,
# reasoning, india_router, ...) this feature never uses; see this package's
# __init__.py docstring.
_DEFAULT_OPENSEARCH_URL = "http://10.10.180.48:9200"
_DEFAULT_OPENSEARCH_INDEX = "gdelt-chunks"

# Upper bound on how much of each article's text goes into the LLM prompt ("report" depth reads
# more of each article than "summary"); lowered automatically when many articles are summarized
# (see _build_summary_prompt).
_SNIPPET_CHARS_FOR_LLM = 400
_REPORT_SNIPPET_CHARS_FOR_LLM = 700
_SUMMARY_MAX_TOKENS = 2048
_REPORT_MAX_TOKENS = 4096
# The summary is written over EVERY relevant article (reranker score >= _COMPLETE_MIN_SCORE), not
# just the first 15/25: at most this many, highest relevance first, ...
_SUMMARY_MAX_ARTICLES = int(os.environ.get("SUMMARIZER_SUMMARY_MAX_ARTICLES", "600"))
# ... inside this prompt budget (characters; ~3.3 chars/token keeps it well inside the model's
# 64k-token context with room for the output). With many articles each snippet is shortened to
# fit rather than articles being dropped.
_SUMMARY_PROMPT_CHAR_BUDGET = int(os.environ.get("SUMMARIZER_SUMMARY_PROMPT_CHARS", "150000"))
_MIN_SNIPPET_CHARS = 80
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
# Every date_from/date_to this module accepts is a calendar day in _DAY_TZ (the analysts' own
# timezone, IST by default) -- that is what the Report Generator's date picker, the Daily
# Digest's "today" and an Alert Session's local windows all mean. GDELT's own timestamps
# (raw.gdelt_events.dateadded, raw.gdelt_mentions.mentiontimedate, event_base.dateadded_ts) are UTC, so
# every date signal is converted into _DAY_TZ before it's compared against those bounds, and
# the UTC lookup ranges are derived from the _DAY_TZ day boundaries -- comparing a UTC date
# against an IST date silently dropped 5.5 hours of every day.
_DAY_TZ = ZoneInfo(os.environ.get("SUMMARIZER_DAY_TZ", "Asia/Kolkata"))


def _parse_ts(value: Any) -> datetime | None:
    """A datetime or ISO string -> tz-aware datetime (naive values are UTC, GDELT's own zone),
    or None when it carries no usable time-of-day (date-only strings, garbage)."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and len(value) > 10:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _day_of(value: Any) -> str | None:
    """The _DAY_TZ calendar day (YYYY-MM-DD) a timestamp falls on; a date-only string is
    taken as already being a local day."""
    dt = _parse_ts(value)
    if dt is not None:
        return dt.astimezone(_DAY_TZ).date().isoformat()
    if isinstance(value, str) and len(value) >= 10:
        try:
            return date.fromisoformat(value[:10]).isoformat()
        except ValueError:
            return None
    return None


def _day_bounds_utc(date_from: str, date_to: str) -> tuple[datetime, datetime]:
    """[date_from 00:00, date_to+1 00:00) in _DAY_TZ, as UTC datetimes."""
    start = datetime.combine(date.fromisoformat(date_from), datetime.min.time(), tzinfo=_DAY_TZ)
    end = datetime.combine(date.fromisoformat(date_to) + timedelta(days=1), datetime.min.time(), tzinfo=_DAY_TZ)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def _gdelt_compact(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S")


def _compact_to_iso(value: str) -> str | None:
    """GDELT's YYYYMMDDHHMMSS (UTC) -> ISO-8601 with an explicit +00:00 offset."""
    if not value or len(value) < 14 or not value[:14].isdigit():
        return None
    return f"{value[0:4]}-{value[4:6]}-{value[6:8]}T{value[8:10]}:{value[10:12]}:{value[12:14]}+00:00"


_DATELINE_RE = re.compile(
    r"\b(" + "|".join(sorted({n.capitalize() for n in _MONTH_NUMBERS} | {n.upper() for n in _MONTH_NUMBERS},
                              key=len, reverse=True))
    + r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s*(\d{4}))?\b",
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
    today = datetime.now(_DAY_TZ).date()
    try:
        if year:
            return date(int(year), month, day).isoformat()
        # No year in the dateline (common) -- not inferred from scraped_at (see module
        # docstring). The current year, unless that puts it in the future (a "Dec 28" dateline
        # read in early January is last year's).
        resolved = date(today.year, month, day)
        if resolved > today + timedelta(days=1):
            resolved = date(today.year - 1, month, day)
        return resolved.isoformat()
    except ValueError:
        # Not a real calendar date ("Feb 30").
        return None


def _news_dsn() -> str | None:
    """DSN of ``shaktidb_news`` -- where the raw GDELT feed this module reads lives
    (``raw.gdelt_events`` / ``raw.gdelt_mentions``). ``S2_NEWS_DSN`` if set, else ``S2_PG_DSN`` with its
    database swapped to ``shaktidb_news`` (same server and credentials; the same rule as
    ``s2grid_backend.config.s2_news_dsn``, copied here because this package is deliberately self-contained).
    ``None`` when neither is configured. Once ``S2_PG_DSN`` itself points at ``shaktidb_news`` the swap is
    a no-op."""
    explicit = (os.environ.get("S2_NEWS_DSN") or "").strip()
    if explicit:
        return explicit
    dsn = (os.environ.get("S2_PG_DSN") or "").strip()
    if not dsn:
        return None
    if "://" in dsn:                                    # postgresql://user:pw@host:port/dbname?opts
        return re.sub(r"^([^/]+://[^/]*)/[^?\s]*", r"\1/shaktidb_news", dsn, count=1)
    if "dbname=" in dsn:
        return re.sub(r"dbname=\S*", "dbname=shaktidb_news", dsn)
    return f"{dsn} dbname=shaktidb_news"


def _event_dateadded(globaleventids: list[str]) -> dict[str, str]:
    """{globaleventid: 'YYYYMMDDHHMMSS' (UTC, GDELT's own text format)} from ``raw.gdelt_events.dateadded`` in
    shaktidb_news (``_news_dsn()``), one batched indexed lookup (primary key on ``globaleventid``, a text column).

    ``dateadded`` is when GDELT first recorded the *event*; it is the same instant the metrics pipeline stores as
    ``dateadded_ts`` (checked on 3,000 events: identical to the second). Reading the raw feed means this signal
    never depends on a derived table being up to date. Best-effort: returns {} (never raises) if no news DSN is
    configured or the query fails."""
    ids = sorted({str(int(g)) for g in globaleventids if str(g).isdigit()})
    if not ids:
        return {}
    dsn = _news_dsn()
    if not dsn:
        return {}
    try:
        with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=10) as conn:
            conn.read_only = True
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT globaleventid, dateadded FROM raw.gdelt_events WHERE globaleventid = ANY(%s)",
                    (ids,),
                )
                rows = cur.fetchall()
    except Exception:
        logger.exception("GDELT event lookup failed; falling back to the other date signals")
        return {}
    return {
        str(row["globaleventid"]): row["dateadded"]
        for row in rows if row["dateadded"] and len(row["dateadded"]) >= 14 and row["dateadded"][:14].isdigit()
    }


def _resolve_event_dates(globaleventids: list[str]) -> dict[str, str]:
    """{globaleventid: YYYY-MM-DD} -- the day the GDELT event was first recorded, as a calendar day in
    ``_DAY_TZ`` (IST). GDELT stamps are UTC, so the stamp is converted to IST *before* the day is taken: the UTC
    date alone would file 18:30-24:00 UTC events under the previous IST day.

    Source: ``raw.gdelt_events.dateadded`` (see ``_event_dateadded``). One batched query for the whole candidate
    pool, not one per document. Best-effort: returns {} (never raises) -- this is one of the date signals
    (``_resolve_hit_date``), never the only one a search depends on."""
    out: dict[str, str] = {}
    for gid, stamp in _event_dateadded(globaleventids).items():
        day = _day_of(_compact_to_iso(stamp))
        if day:
            out[gid] = day
    return out


def _resolve_mention_dates(urls: list[str]) -> dict[str, str]:
    """{sourceurl: YYYY-MM-DD} from GDELT's raw mentions table
    (``raw.gdelt_mentions`` in shaktidb_news, via ``_news_dsn()``),
    matched by ``mentionidentifier`` -- this specific article's own URL --
    rather than by ``globaleventid``.

    This is a different, usually more precise signal than the event table:
    ``event_base.dateadded_ts`` is when the *event* was first identified by
    GDELT, which can be from an earlier, different article about the same
    underlying event; ``raw.gdelt_mentions.mentiontimedate`` is when *this exact
    URL* was recorded as a mention of it, so it stays accurate even when an
    old event is picked up again by a brand-new article.

    One batched query for the whole candidate pool. Best-effort: returns {}
    (never raises) if no news DSN is configured (``_news_dsn()``) or the query fails -- one
    signal among several in ``_resolve_hit_date``, never the only one a
    search depends on. When a URL has multiple mention rows (re-mentioned
    across several GDELT export batches), the earliest mentiontimedate wins,
    closest to when GDELT first saw the article."""
    urls = [u for u in urls if u]
    if not urls:
        return {}
    dsn = _news_dsn()
    if not dsn:
        return {}
    try:
        with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=10) as conn:
            conn.read_only = True
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT mentionidentifier, mentiontimedate FROM raw.gdelt_mentions "
                    "WHERE mentionidentifier = ANY(%s)",
                    (urls,),
                )
                rows = cur.fetchall()
    except Exception:
        logger.exception("GDELT mention-date lookup failed; continuing without it")
        return {}
    result: dict[str, str] = {}
    for row in rows:
        url = row["mentionidentifier"]
        mtd = row["mentiontimedate"]
        # GDELT mention-date format: YYYYMMDDHHMMSS (text column, not a
        # timestamp type -- same shape as raw.gdelt_events.dateadded).
        if not url or not mtd or len(mtd) < 8 or not mtd[:8].isdigit():
            continue
        # Earliest mention by full timestamp, then converted to the local day -- the UTC date
        # alone would file 18:30-24:00 UTC mentions under the previous IST day.
        iso = _compact_to_iso(mtd)
        resolved = _day_of(iso) if iso else f"{mtd[0:4]}-{mtd[4:6]}-{mtd[6:8]}"
        if url not in result or resolved < result[url]:
            result[url] = resolved
    return result


# --- Full-precision publish timestamps (display only) --------------------------------------
#
# _resolve_event_dates/_resolve_mention_dates/_resolve_hit_date above are deliberately
# date-only: `dateline` drives the "does this candidate fall in the requested day" filter at
# this module's one date decision (see the search function below), and comparing a full
# datetime string against a plain YYYY-MM-DD date_from/date_to bound would silently break that
# comparison. These three mirror them exactly -- same tables, same priority order, same
# best-effort semantics -- but keep the real clock time GDELT's mention/event timestamps
# already carry instead of truncating it away, purely so the UI/email can show a genuine
# "Published" time rather than the scraped_at pipeline-ingestion time (found to actively
# mislead for GDELT-discovered articles -- see this module's own docstring -- and not a
# publish time at all).

def _to_day_tz_iso(dt: datetime) -> str:
    """An aware datetime as ISO-8601 in ``_DAY_TZ`` (IST, ``+05:30``): every time this module hands to the UI,
    the e-mails or the alert-window filter is expressed in IST, never as a bare UTC string."""
    return dt.astimezone(_DAY_TZ).isoformat()


def _resolve_event_times(globaleventids: list[str]) -> dict[str, str]:
    """{globaleventid: ISO datetime in IST (``_DAY_TZ``)} from ``raw.gdelt_events.dateadded``, full precision --
    see ``_resolve_event_dates`` for the source and the best-effort contract this mirrors."""
    out: dict[str, str] = {}
    for gid, stamp in _event_dateadded(globaleventids).items():
        dt = _parse_ts(_compact_to_iso(stamp))
        if dt is not None:
            out[gid] = _to_day_tz_iso(dt)
    return out


def _resolve_mention_times(urls: list[str]) -> dict[str, str]:
    """{sourceurl: ISO datetime in IST (``_DAY_TZ``)} from raw.gdelt_mentions.mentiontimedate (format
    YYYYMMDDHHMMSS, a real clock time -- see _resolve_mention_dates for the query/best-effort
    contract this mirrors), full precision. Earliest mention wins, same as
    _resolve_mention_dates."""
    urls = [u for u in urls if u]
    if not urls:
        return {}
    dsn = _news_dsn()
    if not dsn:
        return {}
    try:
        with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=10) as conn:
            conn.read_only = True
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT mentionidentifier, mentiontimedate FROM raw.gdelt_mentions "
                    "WHERE mentionidentifier = ANY(%s)",
                    (urls,),
                )
                rows = cur.fetchall()
    except Exception:
        logger.exception("GDELT mention-time lookup failed; continuing without it")
        return {}
    earliest: dict[str, datetime] = {}
    for row in rows:
        url = row["mentionidentifier"]
        mtd = row["mentiontimedate"]
        if not url or not mtd or len(mtd) < 14 or not mtd[:14].isdigit():
            continue
        # GDELT's stamp is UTC: converted to IST here, before anything compares or shows it.
        dt = _parse_ts(_compact_to_iso(mtd))
        if dt is None:
            continue
        if url not in earliest or dt < earliest[url]:       # earliest mention by instant, not by string
            earliest[url] = dt
    return {url: _to_day_tz_iso(dt) for url, dt in earliest.items()}


def _resolve_hit_time(
    hit: SearchHit, event_times: dict[str, str], mention_times: dict[str, str]
) -> str | None:
    """The 'Published' timestamp shown to a reader for one candidate -- same reliability order
    as _resolve_hit_date (mention > event > published_at), but never date-truncated: unlike
    _resolve_hit_date, this drives no filtering decision, only display, so full precision where
    it exists is strictly better. The wire-style dateline text extraction (_extract_dateline)
    never carries a time-of-day at all, so it's not a candidate here -- a candidate whose only
    signal is that one shows no published time, rather than a fabricated midnight. Trusted-source
    articles have no GDELT mention/event date to look up (those lookups below simply no-op for
    them), but they do carry their own ``published_at`` -- a real publish timestamp from the
    scraper's own extraction, not an ingestion time -- so they fall through to the same check
    below as every other source rather than being short-circuited to None."""
    if hit.sourceurl and hit.sourceurl in mention_times:
        return mention_times[hit.sourceurl]
    gid = (hit.source.get("gdelt") or {}).get("globaleventid")
    if gid and str(gid) in event_times:
        return event_times[str(gid)]
    published = hit.source.get("published_at")
    if not published or len(published) < 10:
        return None
    dt = _parse_ts(published)                           # a full timestamp -> IST; a bare date stays a date
    return _to_day_tz_iso(dt) if dt is not None else published


# See the module docstring's second section for why this exists. Bounded on
# two axes:
# - _DATE_PREFILTER_MAX_DAYS: this bound isn't about the cost of scanning
#   raw.gdelt_events/raw.gdelt_mentions (tens of millions of rows each, indexed on their date
#   columns), it's about keeping the resolved URL/article_id set small enough to
#   stay under OpenSearch's own terms-filter cap (next constant) instead of
#   burning the scan time on a window virtually guaranteed to blow past it.
# - _DATE_PREFILTER_MAX_IDS: OpenSearch's default index.max_terms_count
#   (65536) is a hard ceiling on a single terms-filter clause; measured in
#   practice, a single busy day's article_id set already approaches this
#   (tens of thousands), so a lower, safer cap is used and anything over it
#   falls back to the original unrestricted retrieval rather than risking a
#   rejected query.
_DATE_PREFILTER_MAX_DAYS = 7
# Per terms-filter: OpenSearch's index.max_terms_count (65536) caps ONE clause, so a larger
# date-scoped id set is searched in chunks of this size (see search_and_summarize._run_query).
_DATE_PREFILTER_MAX_IDS = 60_000
# Above this many ids (several busy days) the prefilter gives up and relevance-first retrieval
# is used. One IST day is ~40k ids; this used to be 60k, so ANY window spanning two days -- every
# Daily Digest and every 24 h alert -- silently lost its date filter and came back nearly empty.
_DATE_PREFILTER_HARD_MAX_IDS = int(os.environ.get("SUMMARIZER_PREFILTER_MAX_IDS", "400000"))
# Upper bound on how many copies of one document the search alias can return (the alias spans
# full-articles-000001 and -000002, which overlap) -- every exact-size lookup is sized for it.
_ALIAS_COPIES = int(os.environ.get("SUMMARIZER_ALIAS_COPIES", "4"))


def _lookup_article_ids_by_url(urls: list[str]) -> set[int]:
    """{article_id, ...} for whichever of ``urls`` exist in OpenSearch --
    batched ``terms`` queries against the ``url`` keyword field (this
    deployment's index is article-grain; ``url`` is a keyword field, so
    exact-match terms queries work directly, no analyzer/tokenizing
    concerns)."""
    config = _config()
    auth = (config.user, config.password or "") if config.user else None
    base = f"{config.url.rstrip('/')}/{config.index}"
    ids: set[int] = set()
    batch_size = 1000
    for i in range(0, len(urls), batch_size):
        batch = urls[i : i + batch_size]
        # The full-articles alias spans more than one backing index and the same document can
        # exist in each, so a size of len(batch) silently returned only about half of the
        # matches -- size for the copies, de-dup via the set below.
        body = {"size": len(batch) * _ALIAS_COPIES, "_source": ["article_id"], "query": {"terms": {"url": batch}}}
        response = _session.post(f"{base}/_search", json=body, auth=auth, timeout=30, verify=config.verify_tls)
        response.raise_for_status()
        for hit in response.json()["hits"]["hits"]:
            aid = hit["_source"].get("article_id")
            if isinstance(aid, int) and not isinstance(aid, bool):
                ids.add(aid)
    return ids


_TRUSTED_LOOKUP_PAGE_SIZE = 1000


def _trusted_article_ids_in_range_os(date_from: str, date_to: str,
                                     bounds: tuple[datetime, datetime] | None = None) -> set[int]:
    """article_ids of trusted-source docs (``source_table ==
    "scraped_articles_trusted"``) actually PUBLISHED within [date_from, date_to]
    -- keyed on ``published_at``, never ``ingested_at``/``scraped_at``.

    These never appear in raw.gdelt_events/raw.gdelt_mentions at all -- they're
    discovered via ``trusted_sources_url`` directly, not GDELT event/mention
    extraction -- so they need their own lookup, and ``published_at`` (a real
    publish timestamp the scraper extracts, with its own confidence/precision/
    source metadata) is the correct field for it: ingestion is batched, not
    live, so a single ingestion day's articles can carry publish dates spread
    across many prior weeks (confirmed directly against production: one
    ingestion day's trusted batch had publish dates from three-plus weeks
    earlier). Keying this lookup on ingested_at instead -- as this function
    used to -- silently misdated every trusted article to whatever day it
    happened to be batch-imported on, which is why Report Generator's
    Single Date search and Daily Digest could both report "no articles" for
    a keyword on days that, by actual publish date, had none, and would
    equally have missed keywords that WERE published that day but ingested
    on some other one. A doc with no published_at is excluded by the range
    query itself (same "no date = not a match" rule _resolve_hit_date uses
    for retrieved hits), never counted via a scrape-time fallback.

    Paginated via ``search_after`` rather than a single ``size``-capped
    request: a single busy news day routinely ingests well over 1000 trusted
    articles (confirmed directly against production -- 10,000+ on 2026-09-24
    alone), so an unpaginated `"size": 1000` silently truncated to an
    arbitrary, unsorted slice of that batch. Sorted by article_id so
    search_after pagination is stable across pages; capped at
    _DATE_PREFILTER_MAX_IDS the same way the caller already enforces for the
    combined (GDELT + trusted) id set.
    """
    config = _config()
    auth = (config.user, config.password or "") if config.user else None
    base = f"{config.url.rstrip('/')}/{config.index}"
    next_day = (date.fromisoformat(date_to) + timedelta(days=1)).isoformat()
    ids: set[int] = set()
    search_after: list[Any] | None = None
    published_range: dict[str, Any] = (
        {"gte": bounds[0].isoformat(), "lt": bounds[1].isoformat()} if bounds is not None
        else {"gte": f"{date_from}T00:00:00", "lt": f"{next_day}T00:00:00", "time_zone": _DAY_TZ.key}
    )
    while len(ids) < _DATE_PREFILTER_HARD_MAX_IDS:
        body: dict[str, Any] = {
            "size": _TRUSTED_LOOKUP_PAGE_SIZE,
            "_source": ["article_id"],
            "sort": [{"article_id": "asc"}],
            "query": {
                "bool": {
                    "must": [
                        {"term": {"source_table": "scraped_articles_trusted"}},
                        {"range": {"published_at": published_range}},
                    ]
                }
            },
        }
        if search_after is not None:
            body["search_after"] = search_after
        response = _session.post(f"{base}/_search", json=body, auth=auth, timeout=30, verify=config.verify_tls)
        response.raise_for_status()
        hits = response.json()["hits"]["hits"]
        if not hits:
            break
        for hit in hits:
            aid = hit["_source"].get("article_id")
            if isinstance(aid, int) and not isinstance(aid, bool):
                ids.add(aid)
        if len(hits) < _TRUSTED_LOOKUP_PAGE_SIZE:
            break
        search_after = hits[-1]["sort"]
    return ids


# Trusted-source publish dates are read from Postgres at search time. In the index 87% of trusted documents have no
# ``published_at`` and some batches carry a processing time instead of the article date, while raw.scraped_articles_trusted
# .published_date is filled for almost every recent row (naive, UTC). Placeholders (2015-01-01 00:00) and future dates
# are not dates: anything before _TRUSTED_MIN_DATE or after now + 1 day is ignored. Nothing here writes anywhere.
_TRUSTED_TABLE = "scraped_articles_trusted"
_TRUSTED_MIN_DATE = "2016-01-01"
_TRUSTED_ID_CHUNK = 5000


def _news_pg_connect():
    import psycopg2
    from app.config import NEWS_PG

    # as_dsn_kwargs() already carries connect_timeout (5); passing it again raised TypeError, so override it in the dict
    conn = psycopg2.connect(**{**NEWS_PG.as_dsn_kwargs(), "connect_timeout": 10})
    conn.set_session(readonly=True, autocommit=True)
    return conn


def _trusted_article_ids_in_range_pg(date_from: str, date_to: str,
                                     bounds: tuple[datetime, datetime] | None = None) -> set[int]:
    """ids of raw.scraped_articles_trusted rows whose publish date falls in the window (the day range in _DAY_TZ, or the
    exact bounds), by the indexed ``published_date`` column."""
    start, end = bounds if bounds is not None else _day_bounds_utc(date_from, date_to)
    start_utc = start.astimezone(timezone.utc).replace(tzinfo=None)
    end_utc = end.astimezone(timezone.utc).replace(tzinfo=None)
    conn = _news_pg_connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM raw.scraped_articles_trusted WHERE published_date >= %s AND published_date < %s "
                "AND published_date >= %s AND published_date <= now() + interval '1 day'",
                (start_utc, end_utc, _TRUSTED_MIN_DATE),
            )
            return {int(row[0]) for row in cur.fetchall()}
    finally:
        conn.close()


def _trusted_article_ids_in_range(date_from: str, date_to: str,
                                  bounds: tuple[datetime, datetime] | None = None) -> set[int]:
    """Trusted article ids published in the window: Postgres ``published_date`` first, plus the index's own
    ``published_at`` for documents Postgres has no usable date for. Either lookup failing is not fatal."""
    ids: set[int] = set()
    try:
        ids |= _trusted_article_ids_in_range_pg(date_from, date_to, bounds)
    except Exception:
        logger.exception("trusted date lookup in Postgres failed; using the index's published_at only")
    try:
        ids |= _trusted_article_ids_in_range_os(date_from, date_to, bounds)
    except Exception:
        logger.exception("trusted date lookup in the index failed")
        if not ids:
            raise
    return ids


def _trusted_published_dates(article_ids: set[int]) -> dict[int, datetime]:
    """{article_id: publish time (UTC)} for trusted rows with a usable ``published_date``."""
    out: dict[int, datetime] = {}
    ids = sorted(article_ids)
    conn = _news_pg_connect()
    try:
        with conn.cursor() as cur:
            for i in range(0, len(ids), _TRUSTED_ID_CHUNK):
                cur.execute(
                    "SELECT id, published_date FROM raw.scraped_articles_trusted WHERE id = ANY(%s) "
                    "AND published_date >= %s AND published_date <= now() + interval '1 day'",
                    (ids[i:i + _TRUSTED_ID_CHUNK], _TRUSTED_MIN_DATE),
                )
                for row in cur.fetchall():
                    out[int(row[0])] = row[1].replace(tzinfo=timezone.utc)
    finally:
        conn.close()
    return out


def _apply_trusted_dates(hits: list[SearchHit]) -> None:
    """Overlay Postgres' publish date on trusted hits (``source['published_at']``), so the date decision and the
    'Published' display below read a real date instead of a missing or processing-time one. A hit Postgres has no
    usable date for keeps whatever the index carried."""
    ids = {int(h.article_id) for h in hits
           if h.source_table == _TRUSTED_TABLE and isinstance(h.article_id, int) and not isinstance(h.article_id, bool)}
    if not ids:
        return
    try:
        dates = _trusted_published_dates(ids)
    except Exception:
        logger.exception("trusted publish-date lookup failed; using the index's published_at")
        return
    for h in hits:
        if h.source_table == _TRUSTED_TABLE and isinstance(h.article_id, int) and h.article_id in dates \
                and isinstance(h.source, dict):
            h.source["published_at"] = dates[h.article_id].isoformat()


class _SkipGdelt(Exception):
    """Internal: the GDELT lookup is not wanted for this search."""


def _date_scoped_article_ids(date_from: str, date_to: str,
                             window: tuple[datetime, datetime] | None = None,
                             include_gdelt: bool = True, include_trusted: bool = True) -> list[int] | None:
    """The article_ids whose real date -- GDELT event table, GDELT mention
    table, or (for trusted-source articles, which never appear in GDELT's
    tables at all) their own ingestion time -- falls within
    [date_from, date_to], resolved BEFORE any keyword search runs.

    Passed to bm25_search/vector_search as ``prefilter_article_ids`` so
    relevance ranking only ever competes within this date-qualified set
    instead of the whole historical corpus -- see the module docstring's
    second section for the recall problem this fixes and why it has to be
    resolved before, not after, retrieval.

    Returns:
    - ``None`` -- caller should fall back to the original, unrestricted
      relevance-first retrieval (S2_PG_DSN unconfigured, the requested span
      exceeds _DATE_PREFILTER_MAX_DAYS, a query failed, or the resolved set
      exceeds _DATE_PREFILTER_MAX_IDS). Not a regression: this is exactly
      today's behavior, just without the recall improvement.
    - ``[]`` -- a real, valid answer: nothing genuinely resolves to this
      window. Passed straight through as an empty prefilter (bm25_search
      treats it as "match nothing"), which is the correct outcome, not an
      error.
    - Otherwise, the resolved id list.
    """
    try:
        span_days = (date.fromisoformat(date_to) - date.fromisoformat(date_from)).days
    except ValueError:
        return None
    if not 0 <= span_days <= _DATE_PREFILTER_MAX_DAYS:
        return None

    dsn = _news_dsn()
    if not dsn:
        return None

    # An exact time window (Daily Digest, Alert Sessions) scopes to just that window instead of
    # the whole calendar days it touches -- a 24 h window is about one day's worth of ids.
    start_utc, end_utc = window if window is not None else _day_bounds_utc(date_from, date_to)
    from_compact = _gdelt_compact(start_utc)
    to_compact = _gdelt_compact(end_utc - timedelta(seconds=1))

    urls: set[str] = set()
    try:
        if not include_gdelt:
            raise _SkipGdelt
        with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=10) as conn:
            conn.read_only = True
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT DISTINCT sourceurl FROM raw.gdelt_events "
                    "WHERE dateadded BETWEEN %s AND %s AND sourceurl <> ''",
                    (from_compact, to_compact),
                )
                urls.update(row["sourceurl"] for row in cur.fetchall())
                cur.execute(
                    "SELECT DISTINCT mentionidentifier FROM raw.gdelt_mentions "
                    "WHERE mentiontimedate BETWEEN %s AND %s AND mentionidentifier <> ''",
                    (from_compact, to_compact),
                )
                urls.update(row["mentionidentifier"] for row in cur.fetchall())
    except _SkipGdelt:
        pass                                    # GDELT not selected: no raw.gdelt_events/raw.gdelt_mentions scan
    except Exception:
        logger.exception("date-scoped prefilter: raw.gdelt_events/raw.gdelt_mentions lookup failed; falling back to relevance-first retrieval")
        return None

    article_ids: set[int] = set()
    if urls:
        try:
            article_ids.update(_lookup_article_ids_by_url(list(urls)))
        except Exception:
            logger.exception("date-scoped prefilter: OpenSearch URL lookup failed; falling back to relevance-first retrieval")
            return None

    try:
        if include_trusted:
            article_ids.update(_trusted_article_ids_in_range(date_from, date_to, bounds=window))
    except Exception:
        # Non-fatal: the GDELT-derived ids above are still usable even if
        # this one extra channel failed.
        logger.exception("date-scoped prefilter: trusted-source lookup failed; continuing without it")

    if not article_ids:
        return []
    if len(article_ids) > _DATE_PREFILTER_HARD_MAX_IDS:
        logger.warning(
            "date-scoped prefilter: %d article_ids exceeds cap of %d for %s..%s; falling back to relevance-first retrieval",
            len(article_ids), _DATE_PREFILTER_HARD_MAX_IDS, date_from, date_to,
        )
        return None
    return list(article_ids)


# "Complete data mode" sizing: how many keyword-matched candidates are relevance-checked at most
# (highest BM25 first), and how many reranker requests run in parallel while doing so.
_COMPLETE_MAX_CANDIDATES = int(os.environ.get("SUMMARIZER_COMPLETE_MAX_CANDIDATES", "3000"))
_COMPLETE_RERANK_WORKERS = int(os.environ.get("SUMMARIZER_COMPLETE_RERANK_WORKERS", "4"))
# Parallel BM25 + dense searches per request (one per keyword / selected taxonomy sub-topic).
_QUERY_WORKERS = int(os.environ.get("SUMMARIZER_QUERY_WORKERS", "8"))
# Candidates per taxonomy sub-topic from each of BM25 and dense search. Smaller than a free-text
# keyword's pool: a sub-topic is narrow, and a domain selection means dozens of them.
_TAXONOMY_CANDIDATE_POOL = int(os.environ.get("SUMMARIZER_TAXONOMY_CANDIDATES", "100"))
# Relevance floor for the complete list. Stricter than the curated top-N's _MIN_RELEVANCE_SCORE:
# the curated list is the best N of the pool, so a lenient floor only ever trims its tail, but
# the complete list keeps EVERYTHING above the floor. Measured on a live day ("protest, fight,
# war, saudi arabia, houthis, yemen", 2026-10-06): 0.05-0.2 was mostly off-topic (regional gas
# prices, a council plaque, an anti-fraud task force), 0.2-0.3 mixed, >= 0.3 consistently on-topic.
_COMPLETE_MIN_SCORE = float(os.environ.get("SUMMARIZER_COMPLETE_MIN_SCORE", "0.3"))


def _complete_relevant_sources(
    queries: list[dict[str, Any]],
    article_ids: list[int] | None,
    metadata_filters: dict[str, Any],
    *,
    date_from: str,
    date_to: str,
    time_window: tuple[datetime, datetime] | None = None,
    require_time: bool = False,
    cancel: CancelToken | None = None,
) -> tuple[list[dict[str, Any]], bool, dict[str, SearchHit]]:
    """"Complete data mode": every article in the date-scoped universe (``article_ids``) that is
    actually RELEVANT to a search term -- not capped at the curated report's top N, but held to
    the same relevance bar. Returns (sources, complete, hits_by_url); complete is False when the
    candidate pool had to be capped or relevance couldn't be checked, and hits_by_url gives the
    full article for each listed source (so the summary can be written over all of them).

    This replaced a plain substring scan of title+content that had no relevance check at all:
    "war" matched "award"/"toward"/"software", "fight" matched "Street Fighter", the digest's
    GDELT country/code filters were ignored, and nothing was dated -- one day's "protest, fight,
    war, ..." search returned 26,053 sources, 69% of them matching only inside another word.
    Now, for each candidate:
      1. the term must match as a phrase on word boundaries (OpenSearch match_phrase over the
         title/content fields, so the index analyzer decides word boundaries), and the same
         GDELT metadata filters as the curated search apply;
      2. its resolved date (and publish time, when a time window is given) must fall in range,
         exactly like the curated results;
      3. the reranker must score it at or above _COMPLETE_MIN_SCORE against a term it matched;
      4. syndicated copies of one story (same normalised headline) are listed once.
    Sorted by relevance, highest first."""
    if not article_ids:
        return [], True, {}
    profile = _index_profile()
    config = _config()
    auth = (config.user, config.password or "") if config.user else None
    base = f"{config.url.rstrip('/')}/{config.index}"
    heading_field = profile.field_map["heading"]
    text_field = profile.field_map["text"]
    filter_clauses = build_filter_clauses(metadata_filters, profile=profile) if metadata_filters else []
    # One named clause per query (any of its keyword phrases; with a country focus, also the
    # country's name), so the matching query is known for every hit.
    def _phrase(text: str) -> dict[str, Any]:
        return {"multi_match": {"query": text, "type": "phrase", "fields": [heading_field, text_field]}}

    term_clauses = []
    for i, query in enumerate(queries):
        any_keyword = {"bool": {"should": [_phrase(p) for p in query.get("bm25_terms") or [query["bm25"]]],
                                "minimum_should_match": 1}}
        if query.get("countries"):
            # Country-focused query: the topic AND one of the countries must both appear.
            any_country = {"bool": {"should": [_phrase(c) for c in query["countries"]], "minimum_should_match": 1}}
            term_clauses.append({"bool": {"must": [any_keyword, any_country], "_name": str(i)}})
        else:
            term_clauses.append({**any_keyword, "bool": {**any_keyword["bool"], "_name": str(i)}})
    labels = [q["label"] for q in queries]
    rerank_text_for = {q["label"]: q["dense"] for q in queries}

    candidates: list[tuple[SearchHit, list[str], float]] = []
    seen: set[Any] = set()
    batch_size = 500
    for i in range(0, len(article_ids), batch_size):
        _check_cancel(cancel)
        batch = article_ids[i : i + batch_size]
        body = {
            "size": len(batch) * _ALIAS_COPIES,
            "_source": list(profile.source_fields),
            "query": {
                "bool": {
                    "filter": [{"terms": {"article_id": batch}}, *filter_clauses],
                    "should": term_clauses,
                    "minimum_should_match": 1,
                }
            },
        }
        response = _session.post(f"{base}/_search", json=body, auth=auth, timeout=60, verify=config.verify_tls)
        response.raise_for_status()
        for raw in response.json()["hits"]["hits"]:
            try:
                hit = SearchHit.from_opensearch(raw, profile=profile)
            except Exception:
                continue
            # Same document from another backing index of the alias, or the same URL stored twice.
            if hit.article_id in seen or (hit.sourceurl and hit.sourceurl in seen):
                continue
            seen.add(hit.article_id)
            if hit.sourceurl:
                seen.add(hit.sourceurl)
            matched = []
            for name in raw.get("matched_queries", []):
                idx = str(name).split(".", 1)[0]
                if idx.isdigit() and int(idx) < len(labels) and labels[int(idx)] not in matched:
                    matched.append(labels[int(idx)])
            candidates.append((hit, matched or list(labels), float(raw.get("_score") or 0.0)))

    # Same date decision as the curated results.
    _check_cancel(cancel)
    hits = [hit for hit, _, _ in candidates]
    _apply_trusted_dates(hits)
    event_dates = _resolve_event_dates([g for g in ((h.source.get("gdelt") or {}).get("globaleventid") for h in hits) if g])
    mention_dates = _resolve_mention_dates([h.sourceurl for h in hits])
    in_range = set()
    for hit in hits:
        day = _resolve_hit_date(hit, event_dates, mention_dates)
        if day is not None and date_from <= day <= date_to:
            in_range.add(hit.doc_id)
    candidates = [c for c in candidates if c[0].doc_id in in_range]

    complete = True
    if len(candidates) > _COMPLETE_MAX_CANDIDATES:
        logger.warning("complete mode: %d keyword matches, relevance-checking the top %d by BM25",
                       len(candidates), _COMPLETE_MAX_CANDIDATES)
        candidates = sorted(candidates, key=lambda c: c[2], reverse=True)[:_COMPLETE_MAX_CANDIDATES]
        complete = False

    hits = [hit for hit, _, _ in candidates]
    event_times = _resolve_event_times([g for g in ((h.source.get("gdelt") or {}).get("globaleventid") for h in hits) if g])
    mention_times = _resolve_mention_times([h.sourceurl for h in hits])
    published = {h.doc_id: _resolve_hit_time(h, event_times, mention_times) for h in hits}
    if time_window is not None:
        start, end = time_window

        def _in_window(hit: SearchHit) -> bool:
            ts = _parse_ts(published.get(hit.doc_id))
            return (not require_time) if ts is None else start <= ts < end

        candidates = [c for c in candidates if _in_window(c[0])]

    scores: dict[str, float] = {}
    reranker = _get_reranker()
    if reranker is None:
        logger.warning("complete mode: no reranker configured; sources are keyword matches only")
        complete = False
    else:
        jobs: list[tuple[str, list[SearchHit]]] = []
        by_term: dict[str, list[SearchHit]] = {}
        for hit, matched, _ in candidates:
            if not (hit.document_text or "").strip():
                continue
            for term in matched:
                by_term.setdefault(term, []).append(hit)
        for term, term_hits in by_term.items():
            for j in range(0, len(term_hits), _RERANK_BATCH_SIZE):
                jobs.append((term, term_hits[j : j + _RERANK_BATCH_SIZE]))

        def _score(job: tuple[str, list[SearchHit]]) -> list[tuple[str, float]]:
            _check_cancel(cancel)
            term, batch = job
            values = _rerank_scores(reranker, rerank_text_for.get(term, term),
                                    [_rerank_text(h.document_text) for h in batch])
            return [(h.doc_id, v) for h, v in zip(batch, values)]

        try:
            with ThreadPoolExecutor(max_workers=_COMPLETE_RERANK_WORKERS) as pool:
                for result in pool.map(_score, jobs):
                    for doc_id, value in result:
                        if value > scores.get(doc_id, -1.0):
                            scores[doc_id] = value
        except (RetrievalValidationError, ExternalServiceError):
            # Reranker down: say so rather than presenting unchecked matches as complete.
            logger.exception("complete mode: reranker failed; sources are keyword matches only")
            scores = {}
            complete = False

    if scores or (reranker is not None and complete):
        candidates = [c for c in candidates if scores.get(c[0].doc_id, 0.0) >= _COMPLETE_MIN_SCORE]
        candidates.sort(key=lambda c: scores.get(c[0].doc_id, 0.0), reverse=True)
    else:
        candidates.sort(key=lambda c: c[2], reverse=True)
    kept_hits = {id(h) for h in _dedup_by_headline([c[0] for c in candidates])}
    candidates = [c for c in candidates if id(c[0]) in kept_hits]

    sources = [
        {
            "url": hit.sourceurl or "",
            "headline": (hit.heading or "").strip(),
            "source": hit.source_domain or "",
            "source_table": hit.source_table or "",
            "source_kind": source_filter.source_kind(hit.source_table),
            "scraped_at": hit.source.get("scraped_at") or hit.source.get("ingested_at"),
            "published_time": published.get(hit.doc_id),
            "matched_keywords": matched,
            "score": round(scores[hit.doc_id], 3) if hit.doc_id in scores else None,
        }
        for hit, matched, _ in candidates
    ]
    return sources, complete, {hit.sourceurl: hit for hit, _, _ in candidates if hit.sourceurl}


def _resolve_hit_date(
    hit: SearchHit, event_dates: dict[str, str], mention_dates: dict[str, str]
) -> str | None:
    """One candidate's real date, tried in order of reliability -- see the
    module docstring for why each signal alone is too sparse to rely on.

    Trusted-source articles (``source_table == "scraped_articles_trusted"``)
    come from a curated, directly-scraped source list (``trusted_sources_url``),
    not from GDELT event/mention discovery, so signals 1-2 below simply never
    match for them (no GDELT date exists to look up in the first place) --
    but they carry their own ``published_at``, a real publish timestamp from
    the scraper's own extraction (with its own confidence/precision/source
    metadata alongside it), not their ingestion time. Scrape/ingest time is
    deliberately never used as a date signal for ANY source, trusted or not
    -- see the module docstring's ``scraped_at`` paragraph -- an article
    ingested today can carry a publish date from weeks earlier (confirmed
    directly: trusted articles ingested on a single day spanning publish
    dates from three-plus weeks prior), so ingestion time would silently
    misdate a search scoped to a specific day."""
    if hit.sourceurl and hit.sourceurl in mention_dates:
        return mention_dates[hit.sourceurl]
    gid = (hit.source.get("gdelt") or {}).get("globaleventid")
    if gid and str(gid) in event_dates:
        return event_dates[str(gid)]
    published = hit.source.get("published_at")
    if published and len(published) >= 10:
        return _day_of(published)
    return _extract_dateline(hit.chunk_text)


class SummarizerError(RuntimeError):
    """A bounded failure in the search-and-summarize path."""


def _env_str(name: str) -> str | None:
    import os

    return os.environ.get(name)


def _config() -> OpenSearchRetrievalConfig:
    kwargs: dict[str, Any] = dict(
        # SUMMARIZER_OPENSEARCH_URL/INDEX default to the same literal
        # gdelt-chunks values this module has always used -- override via env
        # to point at a different deployment (e.g. full-articles-v1, T30+)
        # without touching this file. Deliberately NOT the bare
        # RAG_OPENSEARCH_USER/PASSWORD names -- those belong to
        # news_backend/services/env_config.py's app_config_from_env(), a
        # separate reader. Both happening to point at the same physical
        # OpenSearch cluster today doesn't change that they're independent
        # config surfaces; real credentials on one side must not leak into
        # requests built by the other's code path. This index's own
        # credentials get their own SUMMARIZER_-prefixed names instead.
        url=_env_str("SUMMARIZER_OPENSEARCH_URL") or _DEFAULT_OPENSEARCH_URL,
        index=_env_str("SUMMARIZER_OPENSEARCH_INDEX") or _DEFAULT_OPENSEARCH_INDEX,
        user=_env_str("SUMMARIZER_OPENSEARCH_USER"),
        password=_env_str("SUMMARIZER_OPENSEARCH_PASSWORD"),
    )
    verify_tls = _env_str("SUMMARIZER_OPENSEARCH_VERIFY_TLS")
    if verify_tls is not None:
        kwargs["verify_tls"] = verify_tls.strip().lower() not in ("false", "0", "no")
    timeout_s = _env_str("SUMMARIZER_OPENSEARCH_TIMEOUT_S")
    if timeout_s:
        kwargs["timeout_s"] = float(timeout_s)
    return OpenSearchRetrievalConfig(**kwargs)


def _index_profile() -> IndexGrainProfile:
    # Own SUMMARIZER_-prefixed name for the same reason _config() above uses
    # SUMMARIZER_OPENSEARCH_* rather than the bare RAG_OPENSEARCH_* names --
    # an independent config surface from news_backend's own RAG_INDEX_GRAIN.
    return get_index_grain_profile(_env_str("SUMMARIZER_INDEX_GRAIN") or "chunk")


_backend: OpenSearchHTTPBackend | None = None


def _get_backend() -> OpenSearchHTTPBackend:
    global _backend
    if _backend is None:
        _backend = OpenSearchHTTPBackend(_config(), profile=_index_profile())
    return _backend


_EMBED_TIMEOUT_S = 30


def _vector_search_enabled() -> bool:
    """Mirrors rag_pipeline_updated/app_support.py's own RAG_VECTOR_SEARCH_ENABLED
    (same env var, same default-True/opt-out semantics) rather than a
    SUMMARIZER_-prefixed name of its own -- this one genuinely is describing
    the same physical constraint (full-articles-v1's 5.4M-vector index
    exceeding native OpenSearch k-NN cache) that flag already exists for, not
    an independent config surface like the OpenSearch connection settings
    above. Reusing it means a single env change disables vector search
    everywhere it would hit that index, including here."""
    value = _env_str("RAG_VECTOR_SEARCH_ENABLED")
    if value is None:
        return True
    return value.strip().lower() not in ("false", "0", "no")


def _embed_keyword(keyword: str) -> list[float] | None:
    """Embed the search keyword for vector recall, or None if unavailable.

    Reads the bare EMBEDDING_URL/EMBEDDING_MODEL env vars directly rather
    than importing app.config.EMBED -- same reasoning as _get_reranker()
    below and this package's __init__.py docstring: those names are shared
    (app/'s social-media pipeline reads the identical env vars), and this
    package deliberately does not import from app/ or rag_pipeline_updated/,
    which would drag in the whole agentic pipeline for one HTTP call. Fails
    open (returns None) on any error -- a keyword search must still work by
    BM25 alone if the embedding service is unset or unreachable, the same
    optional-degradation convention the reranker already follows."""
    url = _env_str("EMBEDDING_URL")
    if not url:
        return None
    model = _env_str("EMBEDDING_MODEL") or "bge-m3"
    try:
        response = _session.post(
            url, json={"model": model, "input": keyword}, timeout=_EMBED_TIMEOUT_S,
        )
        response.raise_for_status()
        data = response.json()["data"]
        return data[0]["embedding"]
    except Exception:
        logger.exception("keyword embedding failed for keyword=%r; falling back to BM25-only recall", keyword)
        return None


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


def _rerank_text(text: str) -> str:
    """Document text for the reranker, capped to stay inside its 512-token context. The flat
    1000-character cap assumed ~4 chars/token, which only holds for English: 1000 characters of
    Chinese/Japanese/Korean or Devanagari text is ~700 tokens, and ONE such article made the
    reranker reject its entire batch (HTTP 400) -- which silently dropped the whole search back to
    unscored BM25 order with no relevance floor at all (seen live on 7 Oct for an alert run)."""
    text = text[:_RERANK_DOC_CHAR_CAP]
    if text and sum(1 for ch in text if ord(ch) > 0x2E7F) > len(text) // 5:
        text = text[: _RERANK_DOC_CHAR_CAP // 3]
    return text


def _is_context_length_error(exc: Exception) -> bool:
    cause = exc.__cause__
    response = getattr(cause, "response", None)
    return getattr(response, "status_code", None) == 400


def _rerank_scores(reranker: BGERerankerHTTPClient, term: str, texts: list[str]) -> list[float]:
    """reranker.rerank, but a 400 (an over-long document) no longer sinks the batch: the batch is
    split until the offending document is isolated, which is then retried at half length and,
    failing that, scored 0. Any other failure (service down, timeout) is raised unchanged -- the
    caller decides what to do without this retrying a dead service dozens of times."""
    try:
        return reranker.rerank(term, texts)
    except ExternalServiceError as exc:
        if not _is_context_length_error(exc):
            raise
        if len(texts) > 1:
            mid = len(texts) // 2
            return _rerank_scores(reranker, term, texts[:mid]) + _rerank_scores(reranker, term, texts[mid:])
        shorter = texts[0][: len(texts[0]) // 2]
        if len(shorter) >= 100:
            return _rerank_scores(reranker, term, [shorter])
        logger.warning("reranker rejected a document even at %d chars; scoring it 0", len(texts[0]))
        return [0.0]


def _rerank_all(
    reranker: BGERerankerHTTPClient, matched_terms: dict[str, list[str]], hits: list[SearchHit],
    rerank_queries: dict[str, str] | None = None,
    cancel: CancelToken | None = None,
) -> dict[str, float]:
    """Reranks each hit against the individual term(s) that retrieved it
    (``matched_terms``, built in search_and_summarize's per-term search loop)
    rather than one global keyword string -- a hit found via the "India"
    search is scored for relevance to "India", not to a combined
    "india,china,pakistan,bangladesh" string the reranker was never designed
    to read as four independent topics. A hit matched by more than one term
    keeps whichever term scored it highest."""
    scores: dict[str, float] = {}
    hits_by_term: dict[str, list[SearchHit]] = {}
    for hit in hits:
        for term in matched_terms.get(hit.doc_id, []):
            hits_by_term.setdefault(term, []).append(hit)

    jobs: list[tuple[str, list[SearchHit]]] = []
    for term, term_hits in hits_by_term.items():
        # The reranker rejects the whole batch if any document is blank, which silently dropped
        # the call to unscored BM25 order -- blank ones just score 0 instead.
        for hit in term_hits:
            if not (hit.document_text or "").strip():
                scores.setdefault(hit.doc_id, 0.0)
        non_blank = [hit for hit in term_hits if (hit.document_text or "").strip()]
        for start in range(0, len(non_blank), _RERANK_BATCH_SIZE):
            jobs.append((term, non_blank[start : start + _RERANK_BATCH_SIZE]))

    def _score(job: tuple[str, list[SearchHit]]) -> list[tuple[str, float]]:
        _check_cancel(cancel)
        term, batch = job
        # A taxonomy topic is reranked against its full sentence, not its short label.
        values = _rerank_scores(reranker, (rerank_queries or {}).get(term, term),
                                [_rerank_text(hit.document_text) for hit in batch])
        return [(hit.doc_id, value) for hit, value in zip(batch, values)]

    # In parallel: a taxonomy domain means dozens of queries x hundreds of candidates.
    with ThreadPoolExecutor(max_workers=_COMPLETE_RERANK_WORKERS) as pool:
        for result in pool.map(_score, jobs):
            for doc_id, value in result:
                if doc_id not in scores or value > scores[doc_id]:
                    scores[doc_id] = value
    return scores


class _ThreadLocalSession:
    """requests.Session isn't thread-safe, and this module is called from request threads and
    both schedulers at once -- one Session per thread, same .post() surface."""

    _local = threading.local()

    def _get(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = self._local.session = requests.Session()
        return session

    def post(self, *args, **kwargs):
        return self._get().post(*args, **kwargs)


_session = _ThreadLocalSession()


_DATE_BOUNDS_SAMPLE_SIZE = 500


def fetch_date_bounds() -> dict[str, str | None]:
    """{"min_date", "max_date"} (YYYY-MM-DD) computed from real article dates
    extracted from content (_extract_dateline) -- never from scraped_at (see
    module docstring). OpenSearch has no indexed real-date field, so there is
    no way to ask it directly for "the true min/max article date" the way an
    indexed sort could; a `random_score` sample stands in for that,
    deliberately *not* ordered by scraped_at even as a sampling detail, so the
    sample isn't skewed toward whatever happened to be scraped most recently.
    Larger than the search candidate pool because this only has to run once
    per page load, not once per keyword search.

    At chunk grain the sample is restricted to lead chunks (chunk_number=0,
    one per article) so each article is only sampled once; article grain has
    no chunk concept -- every document already is one article -- so the
    restriction is dropped there."""
    config = _config()
    profile = _index_profile()
    text_field = profile.field_map["text"]
    sample_query: dict[str, Any] = (
        {"term": {"chunk_number": 0}} if profile.grain == "chunk" else {"match_all": {}}
    )
    auth = (config.user, config.password or "") if config.user else None
    try:
        response = _session.post(
            f"{config.url.rstrip('/')}/{config.index}/_search",
            json={
                "size": _DATE_BOUNDS_SAMPLE_SIZE,
                "_source": [text_field],
                "query": {
                    "function_score": {
                        "query": sample_query,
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
        if (extracted := _extract_dateline((hit.get("_source") or {}).get(text_field, "")))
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
        if current is None or scores[hit.doc_id] > scores[current.doc_id]:
            best[hit.article_id] = hit
    return sorted(best.values(), key=lambda h: scores[h.doc_id], reverse=True)


_HEADLINE_SUFFIX_RE = re.compile(r"\s+[|\-–—]\s+[^|\-–—]{1,40}$")
_HEADLINE_NOISE_RE = re.compile(r"[^\w\s]")


# LLM relevance check for taxonomy searches (see _llm_verify).
_VERIFY_MAX = int(os.environ.get("SUMMARIZER_VERIFY_MAX", "150"))
_VERIFY_BATCH = 25
_VERIFY_WORKERS = 4
_VERIFY_SYSTEM = (
    "You screen news articles for an intelligence analyst. For each numbered article decide "
    "whether it actually REPORTS an event of at least one of the listed event types{country_rule}. "
    "Sharing a word with an event type is not enough: an article about an airliner hit by "
    "lightning does not report a military accident, an article about a pandemic treaty does not "
    "report an arms-control agreement, a political anniversary is not a military appointment. "
    "Opinion or analysis counts only if its main subject is such an event. "
    'Return ONLY JSON: {{"relevant": [numbers of the relevant articles]}}.'
)


def _llm_verify(hits: list[SearchHit], event_types: list[str], countries: list[str],
                cancel: CancelToken | None = None) -> set[str] | None:
    """doc_ids the LLM confirms report one of `event_types` (in one of `countries`, when given).

    The cross-encoder reranker is a ranking model, not a classifier: against long event-type
    sentences it gave 0.88-0.98 to articles that merely shared a word ("war" vs "nuclear test",
    "crash" vs "military accident", "leadership", "agreement"), so taxonomy searches listed
    clearly off-topic sources. This is the classification step. Batched and parallel; a batch
    whose call fails keeps its articles (fail open), and None means nothing could be checked."""
    if not hits:
        return set()
    topics = list(dict.fromkeys(event_types))
    country_rule = f" and concerns at least one of these countries: {', '.join(countries)}" if countries else ""
    system = _VERIFY_SYSTEM.format(country_rule=country_rule)
    topic_block = "Event types:\n" + "\n".join(f"- {t}" for t in topics)
    batches = [hits[i : i + _VERIFY_BATCH] for i in range(0, len(hits), _VERIFY_BATCH)]

    def _check(batch: list[SearchHit]) -> tuple[set[str], bool]:
        _check_cancel(cancel)  # outside the try: a cancel must not be kept as "unchecked"
        lines = [topic_block, ""]
        if countries:
            lines.append(f"Countries: {', '.join(countries)}")
            lines.append("")
        lines.append("Articles:")
        for n, hit in enumerate(batch, start=1):
            snippet = (hit.chunk_text or "")[:300].replace("\n", " ").strip()
            lines.append(f"{n}. {(hit.heading or '').strip()} -- {snippet}")
        try:
            response = make_llm_client(max_tokens=400).generate([
                {"role": "system", "content": system},
                {"role": "user", "content": "\n".join(lines)},
            ])
            match = re.search(r"\{.*\}", response.content, re.DOTALL)
            numbers = json.loads(match.group(0)).get("relevant", []) if match else None
            if not isinstance(numbers, list):
                raise ValueError("no relevant list in response")
            return {batch[int(n) - 1].doc_id for n in numbers
                    if str(n).isdigit() and 1 <= int(n) <= len(batch)}, True
        except Exception:
            logger.exception("relevance check failed for a batch of %d; keeping it unchecked", len(batch))
            return {h.doc_id for h in batch}, False

    with ThreadPoolExecutor(max_workers=_VERIFY_WORKERS) as pool:
        outcomes = list(pool.map(_check, batches))
    if not any(ok for _, ok in outcomes):
        return None
    return set().union(*(kept for kept, _ in outcomes))


def _about_countries(hit: SearchHit, names: list[str], codes: list[str] | None) -> bool:
    """True when the article names one of the countries (whole word, title or text) or GDELT's
    event location is one of the country codes."""
    action_country = (hit.source.get("gdelt") or {}).get("action_country")
    if codes and action_country in set(codes):
        return True
    text = f"{hit.heading or ''} {hit.document_text or ''}"
    return any(re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.IGNORECASE) for name in names)


def _headline_key(headline: str) -> str:
    """Normalised headline for spotting the same story syndicated on several sites: the
    trailing " | Site" / " - Site" is dropped, punctuation (incl. curly quotes) removed,
    whitespace collapsed, case folded."""
    text = _HEADLINE_SUFFIX_RE.sub("", (headline or "").strip())
    text = _HEADLINE_NOISE_RE.sub(" ", text.casefold())
    return " ".join(text.split())


def _dedup_by_headline(hits: list[SearchHit]) -> list[SearchHit]:
    """Keeps the first (highest-scored) copy of each story; hits are already in score order.
    Headlines too short to be distinctive (< 4 words) are never merged."""
    seen: set[str] = set()
    kept: list[SearchHit] = []
    for hit in hits:
        key = _headline_key(hit.heading or "")
        if len(key.split()) >= 4:
            if key in seen:
                continue
            seen.add(key)
        kept.append(hit)
    return kept


def _build_summary_prompt(
    keyword: str,
    date_from: str,
    date_to: str,
    articles: list[SearchHit],
    matched_terms: dict[str, list[str]],
    *,
    depth: str = "summary",
) -> str:
    articles = articles[:_SUMMARY_MAX_ARTICLES]
    snippet_cap = _REPORT_SNIPPET_CHARS_FOR_LLM if depth == "report" else _SNIPPET_CHARS_FOR_LLM
    # Shrink snippets (never below _MIN_SNIPPET_CHARS) so every article fits the prompt budget.
    headline_chars = sum(len(h.heading or "") + 40 for h in articles)
    if articles:
        per_article = (_SUMMARY_PROMPT_CHAR_BUDGET - headline_chars) // len(articles)
        snippet_cap = max(_MIN_SNIPPET_CHARS, min(snippet_cap, per_article))
    lines = [
        f'Search keyword: "{keyword}"',
        f"Date range: {date_from} to {date_to}",
        "",
        "Articles (numbered, most relevant first; each tagged with which "
        "searched keyword(s) it matched):",
    ]
    for i, hit in enumerate(articles, start=1):
        snippet = hit.chunk_text[:snippet_cap].replace("\n", " ").strip()
        tag = ", ".join(matched_terms.get(hit.doc_id, [])) or keyword
        lines.append(f"{i}. [{tag}] {hit.heading.strip()}\n   {snippet}")
    return "\n".join(lines)


_SUMMARY_SYSTEM_PROMPT = (
    "You are an intelligence analyst writing a situation report for other analysts. "
    "Given a numbered list of news articles, write a concise, well-organized report: "
    "open with a short overview of the overall situation, then group related events into "
    "themes with a paragraph each, referencing specific articles by their number where "
    "relevant (e.g. \"(see #3)\"). Note any trends or escalation you can infer from dates and "
    "recurring actors. Do not invent facts not present in the articles. Do not include a "
    "references/bibliography section -- the article list is shown separately. "
    "The list can be long: cover all of it (group related articles and cite several numbers "
    "together, e.g. \"(see #4, #17, #52)\"), not just the first few."
)

# "report" depth: the same evidence-bounded rules as _SUMMARY_SYSTEM_PROMPT,
# but asks for a longer, formally structured document instead of a few
# paragraphs -- rendered as Markdown on the frontend (react-markdown), so
# real headings/bold/lists come through as actual formatting, not literal
# "##" characters.
_REPORT_SYSTEM_PROMPT = (
    "You are an intelligence analyst producing a formal, presentable situation report for "
    "other analysts. Given a numbered list of news articles, write a well-formatted Markdown "
    "report with this structure:\n"
    "# <a short title for the situation>\n\n"
    "**Overview** -- a short paragraph summarizing the overall situation.\n\n"
    "Then 2-5 thematic sections, each as a `## <Theme Name>` heading followed by one or more "
    "paragraphs, referencing specific articles by number where relevant (e.g. \"(see #3)\"). "
    "Group related events by theme, not by article order. Where the articles support it, add a "
    "short **Timeline** or **Key Facts** section (a Markdown bullet list) capturing dates and "
    "figures precisely. Close with a brief **Inferred Trends** section noting any escalation, "
    "de-escalation, or pattern you can infer from the dates and recurring actors.\n\n"
    "Use **bold** for key facts/figures/names, not for entire sentences. Do not invent facts not "
    "present in the articles. Do not include a references/bibliography section -- the article "
    "list is shown separately."
    " The article list can be long: cover all of it (group related articles and cite several "
    "numbers together), not just the first few."
)


def _split_keywords(keyword: str) -> list[str]:
    """Splits a comma-separated keyword string into individual search terms
    -- "india, china,Pakistan" becomes ["india", "china", "Pakistan"], each
    later searched (BM25 + vector) on its own in search_and_summarize instead
    of the whole string being handed to OpenSearch as one combined phrase.
    Dedupes case-insensitively (first-seen spelling wins) and drops empties
    from stray/trailing commas. A keyword with no comma at all still returns
    a single-item list, so the one-keyword path is just the N=1 case of the
    same loop, not a separate code path."""
    seen: set[str] = set()
    terms: list[str] = []
    for part in keyword.split(","):
        term = part.strip()
        if not term:
            continue
        key = term.lower()
        if key in seen:
            continue
        seen.add(key)
        terms.append(term)
    # Only separators/whitespace (" , ,") is no search at all, not a literal ", ," term.
    return terms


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


def _satp_source_entries(hits: list[SearchHit], scores: dict[str, float], used_reranker: bool,
                         matched_terms: dict[str, list[str]], published_times: dict[str, str | None]) -> list[dict[str, Any]]:
    """The "all sources" rows for SATP hits (the OpenSearch inventory cannot see them): same relevance bar as the
    OpenSearch inventory when a reranker scored them, newest first."""
    rows = []
    for hit in hits:
        if source_filter.source_kind(hit.source_table) != "satp":
            continue
        if used_reranker and scores.get(hit.doc_id, 0.0) < _COMPLETE_MIN_SCORE:
            continue
        rows.append({
            "url": hit.sourceurl, "headline": (hit.heading or "").strip(), "source": hit.source_domain or "",
            "source_table": hit.source_table, "source_kind": "satp",
            "scraped_at": None, "published_time": published_times.get(hit.doc_id),
            "matched_keywords": matched_terms.get(hit.doc_id, []),
            "score": round(scores[hit.doc_id], 3) if used_reranker and hit.doc_id in scores else None,
        })
    return rows


def search_and_summarize(
    keyword: str,
    date_from: str,
    date_to: str,
    limit: int = 20,
    *,
    countries: list[str] | None = None,
    root_codes: list[str] | None = None,
    event_codes: list[str] | None = None,
    depth: str = "summary",
    mode: str | None = None,
    time_window: tuple[datetime, datetime] | None = None,
    require_time: bool = False,
    taxonomy_queries: list[dict[str, Any]] | None = None,
    focus_countries: list[str] | None = None,
    focus_country_codes: list[str] | None = None,
    cancel: CancelToken | None = None,
    strict: bool = False,
    sources: list[str] | None = None,
    exclude_urls: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    # sources: the News "Source" filter (services/sources.py) -- ["all"] or a subset of gdelt / satp / trusted.
    # None (the Daily Digest and other internal callers) keeps the original behaviour: the OpenSearch lane only
    # (GDELT + trusted), no SATP. An explicit ["all"] (what the Report Generator and Alert Sessions send by default)
    # also draws on SATP. exclude_urls: URLs already delivered, dropped from the SATP lane (alert sessions use it so a
    # day-dated SATP record is not repeated in every window of its day).
    # strict: for the scheduled paths (Daily Digest, Alert Sessions). If the LLM call fails, raise SummarizerError
    # instead of returning the "Automatic summarization is unavailable" placeholder as if it were the report: the
    # placeholder was mailed to recipients, recorded as 'sent', and the alert watermark moved past that window, so the
    # outage was neither retried nor visible. The Report Generator (strict=False) keeps its graceful fallback, which a
    # person reads and can re-run.
    # cancel: optional cooperative-cancellation token (services/cancel.py), set by the Report
    # Generator's Cancel button or a client disconnect. Checked at every boundary below (each
    # query, rerank/verify batch, inventory batch, before and after the LLM call); raises
    # SummarizeCancelled. None (the digest scheduler and alert sessions) means never cancelled.
    # focus_countries: country names. When given, they are folded into every query (typed
    # keyword or taxonomy sub-topic) -- BM25 over the keywords plus the country names, dense/ANN
    # and the relevance check over "<topic> in <A, B or C>" -- and a guard keeps only articles
    # about one of them. One search per query whatever the number of countries (searching once
    # per country multiplied the searches and forced large selections to be trimmed).
    # None/empty: no country focus.
    # taxonomy_queries: selected taxonomy sub-topics (taxonomy_v4.search_specs), each searched
    # two ways -- BM25 over its keyword list and dense/ANN over its sentence -- and reranked
    # against its sentence; matching articles are tagged with its label. Free-text `keyword`
    # terms keep working unchanged alongside them.
    # time_window: optional tz-aware [start, end) applied to each candidate's resolved publish
    # time BEFORE reranking and the LLM call, so the narrative only ever describes articles
    # that are actually returned (Alert Sessions' windows, the Daily Digest's last 24 h).
    # A candidate with no resolvable time is kept on its day-level dateline alone unless
    # require_time is set, in which case it is excluded rather than guessed in.
    # `mode` is accepted for older callers/saved settings and ignored: there is one mode. The
    # full relevance-checked inventory of the date window (_complete_relevant_sources) is always
    # built and the summary is written over every relevant article (the separate Limited/
    # Complete Data choice was removed once the summary covered everything relevant anyway).
    _check_cancel(cancel)
    backend = _get_backend()
    metadata_filters = _gdelt_metadata_filters(countries, root_codes, event_codes)
    selected = frozenset({"gdelt", "trusted"}) if sources is None else source_filter.effective_sources(sources)
    use_os = bool(selected & {"gdelt", "trusted"})
    use_satp = "satp" in selected
    only_tables = source_filter.os_source_tables(selected)
    if only_tables:
        metadata_filters = {**metadata_filters, "source_table": only_tables}

    # A comma-separated keyword ("india,china,pakistan,bangladesh") is treated
    # as N independent terms, not one combined phrase: each term below runs
    # its own BM25 + vector search and the pools are unioned, so a doc only
    # has to match one term to surface, and a wide-recall search for
    # "pakistan" can't get diluted by OpenSearch's own multi_match tokenizing
    # the whole comma string together. A plain single-word keyword is just
    # the N=1 case of this same loop.
    terms = _split_keywords(keyword)
    # One query per free-text term (BM25, dense and rerank all use the term itself) plus one per
    # selected taxonomy sub-topic (BM25 over its keywords, dense/ANN + rerank over its sentence).
    queries: list[dict[str, Any]] = [{"label": t, "bm25": t, "dense": t, "bm25_terms": [t]} for t in terms]
    for spec in taxonomy_queries or []:
        queries.append({
            "label": spec["label"],
            "bm25": " ".join(spec.get("bm25") or []) or spec["dense"],
            "dense": spec["dense"],
            "bm25_terms": list(spec.get("bm25") or []) or [spec["dense"]],
            "size": _TAXONOMY_CANDIDATE_POOL,
        })
    if not queries:
        raise SummarizerError("no search terms: enter a keyword or select a taxonomy topic")
    countries = [c.strip() for c in focus_countries or [] if c and c.strip()]
    if countries:
        in_countries = countries[0] if len(countries) == 1 else (
            ", ".join(countries[:-1]) + " or " + countries[-1])
        queries = [
            {
                **q,
                "bm25": f"{q['bm25']} {' '.join(countries)}",
                "dense": f"{q['dense']} in {in_countries}",
                "countries": countries,
            }
            for q in queries
        ]
    # label -> the text candidates matched by that query are reranked against
    rerank_queries = {q["label"]: q["dense"] for q in queries}
    vector_enabled = _vector_search_enabled()
    hits: list[SearchHit] = []
    seen_doc_ids: set[str] = set()
    # {doc_id: [labels of the queries that matched it]} -- carried through to reranking (each
    # hit is scored against its own query, not the combined string) and to the LLM prompt/
    # events below, so results stay traceable to which keyword or taxonomy topic found them.
    matched_terms: dict[str, list[str]] = {}
    failed_terms: list[str] = []
    first_search_error: str | None = None

    # Resolves the date-qualified article universe BEFORE any keyword search
    # runs, for date windows narrow enough to make that tractable (see
    # _date_scoped_article_ids and the module docstring's second section) --
    # without this, BM25/vector's relevance-only ranking against a
    # multi-year corpus makes a single day's articles a vanishingly thin
    # slice of the capped candidate pool, regardless of topical relevance.
    # None means "opt out": too wide a range, S2_PG_DSN unavailable, or the
    # lookup failed -- callers fall through to the original, unrestricted
    # retrieval below exactly as before.
    _check_cancel(cancel)
    # The source switches are passed only when a source is actually switched off, so an unrestricted search calls the
    # prefilter exactly as before.
    prefilter_switches = {} if {"gdelt", "trusted"} <= selected else {
        "include_gdelt": "gdelt" in selected, "include_trusted": "trusted" in selected}
    prefilter_ids = (
        _date_scoped_article_ids(date_from, date_to, window=time_window, **prefilter_switches) if use_os else None
    )
    _check_cancel(cancel)
    if prefilter_ids is not None:
        logger.info(
            "date-scoped prefilter active for %s..%s: %d article_ids",
            date_from, date_to, len(prefilter_ids),
        )

    # The date-scoped id set can exceed what one OpenSearch terms filter accepts; search it in
    # chunks and merge, rather than dropping the date filter.
    id_chunks: list[list[int] | None] = (
        [None] if prefilter_ids is None
        else [prefilter_ids[i : i + _DATE_PREFILTER_MAX_IDS]
              for i in range(0, len(prefilter_ids), _DATE_PREFILTER_MAX_IDS)] or [[]]
    )

    def _chunked(search) -> list[SearchHit]:
        merged: list[SearchHit] = []
        seen: set[str] = set()
        for chunk in id_chunks:
            _check_cancel(cancel)
            for hit in search(chunk):
                if hit.doc_id not in seen:
                    seen.add(hit.doc_id)
                    merged.append(hit)
        return merged

    def _run_query(query: dict[str, Any]) -> tuple[list[SearchHit], str | None]:
        """(hits, error) for one query: BM25 on its keyword text unioned with a dense/ANN search
        on its meaning text. No scraped_at filter on purpose (see module docstring); the
        exact-day date decision happens below against each candidate's own resolved date.
        countries/root_codes/event_codes narrow by GDELT's structured fields."""
        _check_cancel(cancel)  # queries not started yet when Cancel is pressed never run
        if not use_os:                       # SATP only: nothing to search in the OpenSearch index
            return [], None
        error = None
        size = query.get("size", _BM25_CANDIDATE_POOL)
        try:
            found = _chunked(lambda ids: backend.bm25_search(
                query["bm25"], metadata_filters, size=size, prefilter_article_ids=ids))
        except (RetrievalValidationError, ExternalServiceError) as exc:
            logger.exception("BM25 search failed for keyword=%r; skipping this term", query["label"])
            error = f"{type(exc).__name__}: {exc}"[:300]
            found = []
        # Hybrid recall: BM25 only finds articles sharing a literal word with the query, so a
        # relevant article using different phrasing never enters the pool -- the dense search
        # closes that gap. Fails open to BM25-only when embedding is unset/disabled/failing.
        _check_cancel(cancel)  # after BM25, before the embedding + vector call
        vector = _embed_keyword(query["dense"]) if vector_enabled else None
        if vector is not None:
            try:
                vector_hits = _chunked(lambda ids: backend.vector_search(
                    vector, metadata_filters, size=size, prefilter_article_ids=ids))
            except (RetrievalValidationError, ExternalServiceError):
                logger.exception("vector search failed for keyword=%r; continuing with BM25-only recall", query["label"])
                vector_hits = []
            bm25_ids = {hit.doc_id for hit in found}
            found = found + [hit for hit in vector_hits if hit.doc_id not in bm25_ids]
        return found, error

    # In parallel: a whole taxonomy domain is ~60 queries.
    with ThreadPoolExecutor(max_workers=_QUERY_WORKERS) as pool:
        outcomes = list(pool.map(_run_query, queries))
    _check_cancel(cancel)

    for query, (term_hits, error) in zip(queries, outcomes):
        if error is not None:
            failed_terms.append(query["label"])
            if first_search_error is None:
                first_search_error = error
        label = query["label"]
        for hit in term_hits:
            # The search alias can return the same document once per backing index -- record
            # each query once per document (a doubled tag was shown twice and reranked twice).
            doc_terms = matched_terms.setdefault(hit.doc_id, [])
            if label not in doc_terms:
                doc_terms.append(label)
            if hit.doc_id not in seen_doc_ids:
                seen_doc_ids.add(hit.doc_id)
                hits.append(hit)

    # Only fatal if every single term's BM25 search failed -- one bad term
    # among several shouldn't sink an otherwise-working multi-keyword search.
    if failed_terms and len(failed_terms) < len(queries):
        # Not fatal, but not silent either: the report below is built from fewer queries than were asked for.
        logger.warning("search for keyword=%r: %d of %d queries failed (%s); the report covers the rest. First error: %s",
                       keyword, len(failed_terms), len(queries), "; ".join(failed_terms[:5]), first_search_error)
    if failed_terms and len(failed_terms) == len(queries):
        # Keep the underlying cause (e.g. OpenSearch timeout / connection refused) -- it is what
        # tells an analyst whether this is their keywords or an outage.
        raise SummarizerError(f"search failed for keyword={keyword!r}: {first_search_error}")

    # The only date decision in this function: does this candidate's own,
    # resolved article date fall in the requested window? A candidate that
    # resolves to no date at all (none of the signals in _resolve_hit_date
    # had anything, trusted-source hits included) can't be confirmed either
    # way and is excluded rather than guessed in via scraped_at/ingested_at
    # -- see _resolve_hit_date.
    _check_cancel(cancel)  # before the Postgres date lookups
    _apply_trusted_dates(hits)
    event_ids = [(hit.source.get("gdelt") or {}).get("globaleventid") for hit in hits]
    event_dates = _resolve_event_dates([g for g in event_ids if g])
    mention_dates = _resolve_mention_dates([hit.sourceurl for hit in hits])
    datelines = {hit.doc_id: _resolve_hit_date(hit, event_dates, mention_dates) for hit in hits}
    hits = [
        hit for hit in hits
        if datelines[hit.doc_id] is not None and date_from <= datelines[hit.doc_id] <= date_to
    ]

    # Full-precision "Published" timestamp for display (never a filtering decision -- see
    # _resolve_hit_time) -- resolved only for the hits that survived the date filter above, not
    # the whole pre-filter pool, since that's all a reader will ever see a timestamp for.
    _check_cancel(cancel)  # before the time lookups
    surviving_event_ids = [(hit.source.get("gdelt") or {}).get("globaleventid") for hit in hits]
    event_times = _resolve_event_times([g for g in surviving_event_ids if g])
    mention_times = _resolve_mention_times([hit.sourceurl for hit in hits])
    published_times = {hit.doc_id: _resolve_hit_time(hit, event_times, mention_times) for hit in hits}

    if use_satp:
        # SATP lane: dated rows of raw.satp_* in the requested days (their own article date), matched to the same
        # queries. Already date- and window-qualified, timed per satp_lane.published_time.
        _check_cancel(cancel)
        try:
            satp_found = satp_lane.search(
                queries, date_from, date_to, tz=_DAY_TZ, country_codes=focus_country_codes or countries,
                window=time_window, exclude_urls=exclude_urls,
            )
        except Exception:
            logger.exception("SATP lane failed; continuing without SATP")
            satp_found = []
        for hit, labels, day, stamp in satp_found:
            if hit.doc_id in seen_doc_ids:
                continue
            seen_doc_ids.add(hit.doc_id)
            hits.append(hit)
            matched_terms[hit.doc_id] = labels
            datelines[hit.doc_id] = day
            published_times[hit.doc_id] = stamp

    if time_window is not None:
        window_start, window_end = time_window

        def _in_window(hit: SearchHit) -> bool:
            ts = _parse_ts(published_times.get(hit.doc_id))
            if ts is None:
                return not require_time
            return window_start <= ts < window_end

        hits = [hit for hit in hits if _in_window(hit)]

    # BM25 order by default; replaced with true semantic relevance below when
    # the reranker is available (see module docstring for why this matters).
    scores = {hit.doc_id: hit.score for hit in hits}
    used_reranker = False
    _check_cancel(cancel)  # before reranking
    reranker = _get_reranker()
    if reranker and hits:
        try:
            scores = _rerank_all(reranker, matched_terms, hits, rerank_queries, cancel)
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
    # Taxonomy searches are classified by the LLM check below (_llm_verify); there the reranker
    # only orders candidates -- its absolute score is unreliable against long event-type
    # sentences (country-folded ones scored 11 of 2,634 candidates above the floor, cutting
    # relevant articles before they could be checked). The floor still applies to keyword-only
    # searches, and to taxonomy searches if the LLM check is unavailable.
    if used_reranker and not taxonomy_queries:
        hits = [hit for hit in hits if scores[hit.doc_id] >= _MIN_RELEVANCE_SCORE]

    # Country focus guard: "the selected topics in the selected countries" -- an article stays
    # only if it names one of the countries or GDELT places its event there. Folding the country
    # into the queries ranks country news first, but a strong topic match about somewhere else
    # could still clear the relevance floor without this.
    if countries:
        # SATP rows were already narrowed to the countries in SQL (their text often names a district, not the country).
        hits = [hit for hit in hits
                if source_filter.source_kind(hit.source_table) == "satp"
                or _about_countries(hit, countries, focus_country_codes)]

    all_sources: list[dict[str, Any]] = []
    all_sources_complete = False
    complete_hits: dict[str, SearchHit] = {}
    _check_cancel(cancel)  # before the (expensive) full relevance pass
    if prefilter_ids is not None:
        try:
            all_sources, all_sources_complete, complete_hits = _complete_relevant_sources(
                queries, prefilter_ids, metadata_filters, date_from=date_from, date_to=date_to,
                time_window=time_window, require_time=require_time, cancel=cancel,
            )
        except SummarizeCancelled:
            raise
        except Exception:
            # An OpenSearch timeout here must not take the curated report down with it --
            # fall through to the best-effort inventory below, flagged incomplete.
            logger.exception("complete-mode inventory failed for keyword=%r; returning partial sources", keyword)
            prefilter_ids = None
        else:
            all_sources += _satp_source_entries(hits, scores, used_reranker, matched_terms, published_times)
    if prefilter_ids is None:
        # Date range too wide (or S2_PG_DSN unavailable) to resolve a
        # bounded universe to enumerate -- best-effort fallback: dedupe
        # the already-fetched, date-filtered hits pool instead of
        # silently returning nothing. all_sources_complete stays False
        # so callers can tell this apart from a genuine full inventory.
        seen_urls: set[str] = set()
        pool_hits = hits
        if used_reranker:
            # Same relevance bar as the complete inventory, most relevant first.
            pool_hits = sorted(
                (h for h in hits if scores[h.doc_id] >= _COMPLETE_MIN_SCORE),
                key=lambda h: scores[h.doc_id], reverse=True,
            )
        for hit in pool_hits:
            if hit.sourceurl and hit.sourceurl not in seen_urls:
                seen_urls.add(hit.sourceurl)
                all_sources.append({
                    "url": hit.sourceurl,
                    "headline": hit.heading.strip() if hit.heading else "",
                    "source": hit.source_domain or "",
                    "source_table": hit.source_table,
                    "source_kind": source_filter.source_kind(hit.source_table),
                    "scraped_at": hit.source.get("scraped_at") or hit.source.get("ingested_at"),
                    "published_time": published_times.get(hit.doc_id),
                    "matched_keywords": matched_terms.get(hit.doc_id, []),
                    "score": round(scores[hit.doc_id], 3) if used_reranker else None,
                })

    ranked = _dedup_by_headline(_dedup_by_article(hits, scores))
    # Relevant articles from the full inventory that the curated search didn't surface.
    listed_urls = {h.sourceurl for h in ranked}
    complete_extra: list[SearchHit] = []
    for source in all_sources:
        hit = complete_hits.get(source["url"])
        if hit is None or hit.sourceurl in listed_urls:
            continue
        listed_urls.add(hit.sourceurl)
        complete_extra.append(hit)
        # The score that qualified it (reranked against the keyword it actually matches) -- the
        # curated pass may have scored the same article low against a different keyword.
        scores[hit.doc_id] = max(scores.get(hit.doc_id, 0.0), source.get("score") or 0.0)
        matched_terms.setdefault(hit.doc_id, list(source.get("matched_keywords") or []))
        published_times.setdefault(hit.doc_id, source.get("published_time"))
    # Taxonomy searches: the LLM confirms which candidates actually report one of the selected
    # event types (in the selected countries) -- see _llm_verify for why the reranker alone
    # isn't enough. Only confirmed articles are listed and summarized.
    verified = False
    if taxonomy_queries:
        pool = (ranked + sorted(complete_extra, key=lambda h: scores.get(h.doc_id, 0.0), reverse=True))[:_VERIFY_MAX]
        _check_cancel(cancel)
        keep = _llm_verify(pool, [spec["dense"] for spec in taxonomy_queries], countries, cancel)
        if keep is not None:
            logger.info("relevance check kept %d of %d candidates", len(keep & {h.doc_id for h in pool}), len(pool))
            ranked = [h for h in pool if h.doc_id in keep]
            complete_extra = []
            verified = True
        elif used_reranker:
            # LLM unavailable: fall back to the reranker floor.
            ranked = [h for h in ranked if scores[h.doc_id] >= _MIN_RELEVANCE_SCORE]
    articles = ranked[:limit]
    if not articles and complete_extra:
        # The curated search found nothing usable but the full inventory did.
        articles, complete_extra = complete_extra[:limit], complete_extra[limit:]

    if not articles:
        return {
            "summary": (
                "No sufficiently relevant articles were found for this keyword and date range. "
                "Try a broader date range or a different keyword."
            ),
            "count": 0,
            "events": [],
            "summary_sources": [],
            "all_sources": all_sources,
            "all_sources_complete": all_sources_complete,
        }

    # What the summary is written over: the displayed top-`limit` articles first (so they keep
    # numbers #1..#limit), then EVERY other retrieved article that clears the measured relevance
    # threshold (_COMPLETE_MIN_SCORE), and -- in complete mode -- every source of the complete
    # list too. The summary used to see only the first 15 (25 for a report) articles.
    summary_hits = list(articles)
    if verified:
        summary_hits += ranked[limit:]  # every confirmed article
    elif used_reranker:
        summary_hits += [h for h in ranked[limit:] if scores[h.doc_id] >= _COMPLETE_MIN_SCORE]
    summary_hits += complete_extra
    summary_hits = _dedup_by_headline(summary_hits)[:_SUMMARY_MAX_ARTICLES]

    # What the report is about: the typed keywords, or the selected taxonomy topics.
    prompt_keyword = keyword.strip() or "; ".join(q["label"] for q in queries[:8]) + (
        f"; and {len(queries) - 8} more taxonomy topics" if len(queries) > 8 else "")
    if countries:
        prompt_keyword += f" (country focus: {', '.join(countries)})"
    # Outside the try below: its `except Exception` would otherwise swallow the cancellation and
    # return a "summarization unavailable" fallback report.
    _check_cancel(cancel)  # before the LLM call
    try:
        system_prompt = _REPORT_SYSTEM_PROMPT if depth == "report" else _SUMMARY_SYSTEM_PROMPT
        max_tokens = _REPORT_MAX_TOKENS if depth == "report" else _SUMMARY_MAX_TOKENS
        client = make_llm_client(max_tokens=max_tokens)
        response = client.generate(
            [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": _build_summary_prompt(
                        prompt_keyword, date_from, date_to, summary_hits, matched_terms, depth=depth
                    ),
                },
            ]
        )
        summary = response.content
    except SummarizeCancelled:
        raise
    except Exception as exc:
        logger.exception("summarization LLM call failed for keyword=%r", keyword)
        if strict:
            raise SummarizerError(f"summarization LLM call failed for keyword={keyword!r}: {exc}") from exc
        summary = (
            "Automatic summarization is unavailable right now; showing the matching "
            "articles below without a generated report."
        )

    _check_cancel(cancel)  # after the LLM call: never hand back a result for a cancelled run
    summary_sources = [
        {
            "id": hit.doc_id,
            "headline": hit.heading.strip(),
            "snippet": hit.chunk_text[:280].replace("\n", " ").strip(),
            "url": hit.sourceurl,
            "source": hit.source_domain,
            "source_kind": source_filter.source_kind(hit.source_table),
            "scraped_at": hit.source.get("scraped_at") or hit.source.get("ingested_at"),
            "dateline": datelines.get(hit.doc_id) or _day_of(published_times.get(hit.doc_id)),
            "published_time": published_times.get(hit.doc_id),
            "score": round(scores.get(hit.doc_id, 0.0), 3),
            "matched_keywords": matched_terms.get(hit.doc_id, []),
        }
        for hit in summary_hits
    ]
    events = summary_sources[: len(articles)]
    return {
        "summary": summary,
        "count": len(events),
        "events": events,
        # Every article the summary was written over, numbered as the summary cites them
        # (#1..#len(events) are the events above; the rest follow).
        "summary_sources": summary_sources,
        "all_sources": all_sources,
        "all_sources_complete": all_sources_complete,
    }
