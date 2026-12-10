"""SATP (South Asia Terrorism Portal) lane of the News search -- the "SATP" source.

Reads the dated SATP tables of shaktidb_news directly (``raw.satp_incidents``, ``raw.satp_terrorism_updates``,
``raw.satp_second_sight_articles``) and filters by the record's OWN date (``incident_date`` / ``update_date`` /
``article_date``), never by scrape time. Records with no date are never read: ``raw.satp_documents``,
``raw.satp_assessment`` and ``raw.satp_militant_groups`` have no article date at all, and a NULL-dated row of the three
tables above is excluded by the query. The tables are tiny per day (~30-60 rows) and the date columns are indexed, so a
date-scoped candidate set is small; keywords/taxonomy terms are then matched in Python and the rows become the same
``SearchHit`` shape the OpenSearch lane produces, so rerank, the LLM prompt and the result lists need no changes.

Read-only: nothing here writes to any database.
"""
from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from typing import Any, Iterable, Mapping

from .._vendor.retrieval import SearchHit
from .sources import satp_country_patterns

logger = logging.getLogger(__name__)

SATP_DOMAIN = "www.satp.org"
_MAX_ROWS_PER_TABLE = 4000     # newest first; a date window wider than this is truncated (logged)
_MAX_HITS = 400
_TEXT_CAP = 4000
_FALLBACK_URL = "https://www.satp.org/"
SATP_URL_PREFIX = "https://www.satp.org/"   # every SATP record URL starts with this (satp_lane._row_url)


@dataclass(frozen=True)
class _Table:
    name: str          # source_table value and raw.<name>
    kind: str          # anchor prefix / doc_type
    id_col: str
    date_col: str
    title_col: str | None
    text_col: str
    url_col: str
    country_col: str | None = "country"     # satp_second_sight_articles has no country column


TABLES: tuple[_Table, ...] = (
    _Table("satp_incidents", "incident", "incident_id", "incident_date", None, "description", "source_url"),
    _Table("satp_terrorism_updates", "update", "update_id", "update_date", "headline", "summary", "url"),
    _Table("satp_second_sight_articles", "article", "article_id", "article_date", "title", "article", "url", None),
)

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _heading(title: str | None, text: str) -> str:
    """The row's title, or for an incident (which has none) its first sentence, capped."""
    if title and title.strip():
        return title.strip()[:200]
    first = _SENTENCE_END.split(text.strip(), maxsplit=1)[0] if text.strip() else ""
    return (first or text.strip())[:160]


def _row_url(table: _Table, row: Mapping[str, Any]) -> str:
    """Unique per record: SATP rows share their page URL (29 URLs for ~2,900 incidents), so the record id is
    appended as an anchor. The link still opens the SATP page."""
    base = (row.get("url") or "").strip() or _FALLBACK_URL
    return f"{base.split('#', 1)[0]}#{table.kind}-{row['id']}"


def _day_ts(day: date, tz: tzinfo) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=tz)


def published_time(day: date, tz: tzinfo, window: tuple[datetime, datetime] | None) -> str | None:
    """SATP carries a date, not a time. Without a window the record is timed at its day start. Inside an alert
    window it is timed at the later of its day start and the window start, and dropped (None) when its day does not
    overlap the window -- so the exact [start, end) cut the alert code makes still admits it."""
    start = _day_ts(day, tz)
    end = start + timedelta(days=1)
    if window is None:
        return start.isoformat()
    w0, w1 = window
    if end <= w0 or start >= w1:
        return None
    return max(start, w0).isoformat()


def rows_to_hits(
    table: _Table,
    rows: Iterable[Mapping[str, Any]],
    queries: list[Mapping[str, Any]],
    *,
    tz: tzinfo,
    window: tuple[datetime, datetime] | None = None,
    exclude_urls: frozenset[str] = frozenset(),
) -> list[tuple[SearchHit, list[str], str, str]]:
    """[(hit, matched query labels, YYYY-MM-DD, published_time)] for the rows that match at least one query.

    A query matches a row when any of its ``bm25_terms`` occurs (case-insensitive substring) in the title or text.
    Rows already delivered (``exclude_urls``) and rows with no date are skipped."""
    terms_by_label: list[tuple[str, list[str]]] = []
    for q in queries:
        terms = [t.strip().casefold() for t in (q.get("bm25_terms") or [q.get("label") or ""]) if t and t.strip()]
        if terms:
            terms_by_label.append((q["label"], terms))
    out: list[tuple[SearchHit, list[str], str, str]] = []
    for row in rows:
        day = row.get("date")
        if not isinstance(day, date):
            continue
        text = (row.get("text") or "").strip()
        title = (row.get("title") or "").strip() or None
        if not text and not title:
            continue
        haystack = f"{title or ''}\n{text}".casefold()
        matched = [label for label, terms in terms_by_label if any(t in haystack for t in terms)]
        if not matched:
            continue
        url = _row_url(table, row)
        if url in exclude_urls:
            continue
        stamp = published_time(day, tz, window)
        if stamp is None:
            continue
        doc_id = f"{table.name}-{row['id']}"
        hit = SearchHit(
            doc_id=doc_id,
            article_id=doc_id,
            sourceurl=url,
            content_hash=hashlib.md5(f"{title or ''}\n{text}".encode("utf-8")).hexdigest(),
            source_domain=SATP_DOMAIN,
            heading=_heading(title, text),
            chunk_text=text[:_TEXT_CAP],
            score=0.0,
            source={"source_table": table.name, "doc_type": table.kind, "country": row.get("country"),
                    "event_date": day.isoformat(), "satp_id": row["id"], "source_domain": SATP_DOMAIN},
            source_table=table.name,
        )
        out.append((hit, matched, day.isoformat(), stamp))
    return out


def _fetch_rows(table: _Table, date_from: str, date_to: str, country_codes: list[str] | None) -> list[dict[str, Any]]:
    """Dated rows of one SATP table inside [date_from, date_to] (inclusive), newest first."""
    import psycopg2
    import psycopg2.extras
    from app.config import NEWS_PG

    where = [f"{table.date_col} IS NOT NULL", f"{table.date_col} BETWEEN %s AND %s"]
    params: list[Any] = [date_from, date_to]
    patterns = satp_country_patterns(country_codes)
    if patterns is not None:
        names, likes = patterns
        if not names or table.country_col is None:   # a country SATP does not cover, or a table with no country: no match
            return []
        where.append(f"({table.country_col} = ANY(%s) OR {table.country_col} LIKE ANY(%s))")
        params += [names, likes]
    title_sql = f"{table.title_col}" if table.title_col else "NULL"
    country_sql = table.country_col if table.country_col else "NULL"
    sql = (f"SELECT {table.id_col} AS id, {table.date_col} AS date, {country_sql} AS country, {title_sql} AS title, "
           f"{table.text_col} AS text, {table.url_col} AS url FROM raw.{table.name} "
           f"WHERE {' AND '.join(where)} ORDER BY {table.date_col} DESC, {table.id_col} DESC LIMIT {_MAX_ROWS_PER_TABLE}")
    conn = psycopg2.connect(connect_timeout=10, **NEWS_PG.as_dsn_kwargs())
    try:
        conn.set_session(readonly=True, autocommit=True)
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            rows = [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()
    if len(rows) >= _MAX_ROWS_PER_TABLE:
        logger.warning("SATP lane: %s hit the %d-row cap for %s..%s; older rows were not read",
                       table.name, _MAX_ROWS_PER_TABLE, date_from, date_to)
    return rows


def search(
    queries: list[Mapping[str, Any]],
    date_from: str,
    date_to: str,
    *,
    tz: tzinfo,
    country_codes: list[str] | None = None,
    window: tuple[datetime, datetime] | None = None,
    exclude_urls: frozenset[str] = frozenset(),
) -> list[tuple[SearchHit, list[str], str, str]]:
    """SATP candidates for the request: dated rows in [date_from, date_to] (IST days), optionally narrowed to the
    countries, matching at least one query. Newest first, capped. Never raises for one table failing: that table is
    skipped and logged (a SATP outage must not fail the whole report)."""
    found: list[tuple[SearchHit, list[str], str, str]] = []
    for table in TABLES:
        try:
            rows = _fetch_rows(table, date_from, date_to, country_codes)
        except Exception:  # noqa: BLE001 -- one failing table must not sink the report
            logger.exception("SATP lane: reading raw.%s failed; skipped", table.name)
            continue
        found += rows_to_hits(table, rows, queries, tz=tz, window=window, exclude_urls=exclude_urls)
    found.sort(key=lambda item: (item[2], item[0].doc_id), reverse=True)
    return found[:_MAX_HITS]
