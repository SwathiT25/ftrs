"""Browse and search the articles the Trusted Source scraper has stored (raw.scraped_articles_trusted).

Read-only. Keyword search looks at the title and summary only: the full article text is ~3 GB and a text
search over it times out. Dates are calendar days in DATA_TZ (the table stores plain IST timestamps).
"""
from __future__ import annotations

import csv
import io
from datetime import date

from . import db_source

TABLE = db_source._TS_ARTICLES
MAX_PAGE_SIZE = 100
CSV_MAX_ROWS = 5000
_SEARCH_FIELDS = "id, article_title AS title, source, sourceurl AS url, published_date, scraped_at, language"


class ArticleSearchError(ValueError):
    """A bad filter value (for example an unreadable date)."""


def _like(text: str) -> str:
    """User text as a LIKE pattern that matches it literally, anywhere in the value."""
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _day(value: str | None, name: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ArticleSearchError(f"{name} must be a date like 2026-11-29.") from exc


def _where(q: str | None, source: str | None, url: str | None, date_from: str | None, date_to: str | None) -> tuple[str, list]:
    conds: list[str] = []
    params: list = []
    if q and q.strip():
        like = _like(q.strip())
        conds.append("(article_title ILIKE %s OR summary ILIKE %s)")
        params += [like, like]
    names = sorted({n.strip().lower() for n in (source or "").split(",") if n.strip()})   # one website, or several separated by commas
    if names:
        conds.append("source = ANY(%s)")
        params.append(names)
    if url and url.strip():
        conds.append("sourceurl ILIKE %s")
        params.append(_like(url.strip()))
    d_from, d_to = _day(date_from, "from"), _day(date_to, "to")
    # A day means a calendar day in DATA_TZ (IST); the table stores plain UTC timestamps.
    if d_from:
        conds.append("scraped_at >= %s")
        params.append(db_source.articles_naive(db_source.ist_day_bounds(d_from)[0]))
    if d_to:
        conds.append("scraped_at < %s")
        params.append(db_source.articles_naive(db_source.ist_day_bounds(d_to)[1]))
    return (" WHERE " + " AND ".join(conds)) if conds else "", params


def _item(r: dict) -> dict:
    return {"id": int(r["id"]), "title": r["title"], "source": r["source"], "url": r["url"],
            "published_at": str(r["published_date"]) if r.get("published_date") else None,
            "scraped_at": db_source.local_iso(r.get("scraped_at")), "language": r.get("language")}


def search_articles(q: str | None = None, source: str | None = None, url: str | None = None,
                    date_from: str | None = None, date_to: str | None = None, page: int = 1, page_size: int = 50) -> dict:
    """One page of matching articles, the total, and counts by source and by day for the same filters."""
    where, params = _where(q, source, url, date_from, date_to)
    size = max(1, min(int(page_size), MAX_PAGE_SIZE))
    page = max(1, int(page))
    local = db_source.articles_local_sql("scraped_at")
    agg = db_source._query(
        f"""WITH f AS MATERIALIZED (SELECT source, scraped_at FROM {TABLE}{where})
            SELECT (SELECT count(*) FROM f) AS total,
                   (SELECT json_agg(x) FROM (SELECT source, count(*) AS n FROM f GROUP BY source ORDER BY n DESC, source LIMIT 15) x) AS by_source,
                   (SELECT json_agg(y) FROM (SELECT {local}::date AS d, count(*) AS n FROM f GROUP BY 1 ORDER BY 1) y) AS by_day""",
        tuple(params))[0]
    items = db_source._query(
        f"SELECT {_SEARCH_FIELDS} FROM {TABLE}{where} ORDER BY scraped_at DESC, id DESC LIMIT %s OFFSET %s",
        (*params, size, (page - 1) * size))
    total = int(agg["total"] or 0)
    return {"total": total, "page": page, "page_size": size, "pages": max(1, -(-total // size)),
            "items": [_item(r) for r in items],
            "by_source": [{"source": r["source"], "count": int(r["n"])} for r in (agg["by_source"] or [])],
            "by_day": [{"day": str(r["d"]), "count": int(r["n"])} for r in (agg["by_day"] or [])],
            "tz": db_source.DATA_TZ}


def get_article(article_id: int) -> dict | None:
    rows = db_source._query(
        f"""SELECT id, article_title AS title, source, sourceurl AS url, author, published_date, scraped_at, created_at,
                   language, country, category, summary, article_content AS content FROM {TABLE} WHERE id = %s""",
        (int(article_id),))
    if not rows:
        return None
    r = rows[0]
    out = _item(r)
    out.update({"author": r.get("author"), "country": r.get("country"), "category": r.get("category"), "summary": r.get("summary"),
                "first_saved_at": db_source.local_iso(r.get("created_at")), "content": r.get("content") or "",
                "content_length": len(r.get("content") or "")})
    return out


def export_csv(q: str | None = None, source: str | None = None, url: str | None = None,
               date_from: str | None = None, date_to: str | None = None) -> tuple[str, bool]:
    """The first CSV_MAX_ROWS matches as CSV text, and whether there were more. UTF-8 with a BOM so Excel reads it."""
    where, params = _where(q, source, url, date_from, date_to)
    rows = db_source._query(
        f"SELECT {_SEARCH_FIELDS} FROM {TABLE}{where} ORDER BY scraped_at DESC, id DESC LIMIT %s", (*params, CSV_MAX_ROWS + 1))
    more = len(rows) > CSV_MAX_ROWS
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["title", "source", "url", "published", "scraped_at", "language"])
    for r in rows[:CSV_MAX_ROWS]:
        i = _item(r)
        w.writerow([i["title"], i["source"], i["url"], i["published_at"], i["scraped_at"], i["language"]])
    return "﻿" + buf.getvalue(), more


def sources_summary() -> list[dict]:
    """Per website: articles stored, articles in the last 24 hours, and when it was last scraped."""
    rows = db_source._query(
        f"""SELECT source, count(*) AS total,
                   count(*) FILTER (WHERE scraped_at >= (now() AT TIME ZONE %s) - interval '24 hours') AS last_24h,
                   max(scraped_at) AS last_at
            FROM {TABLE} WHERE source IS NOT NULL GROUP BY source ORDER BY total DESC""", (db_source.TS_ARTICLES_TZ,))
    return [{"source": r["source"], "total": int(r["total"]), "last_24h": int(r["last_24h"]),
             "last_scraped_at": db_source.local_iso(r["last_at"])} for r in rows]


def site_overview(domain: str, days: int = 14, recent: int = 10) -> dict:
    """One website's stored articles: total, new per day (IST, last `days` days) and the newest few."""
    local = db_source.articles_local_sql("created_at")
    from datetime import timedelta
    today_local = db_source._query("SELECT (now() AT TIME ZONE %s)::date AS d", (db_source.DATA_TZ,))[0]["d"]
    first = db_source.ist_day_bounds(today_local - timedelta(days=days - 1))[0]
    perday = db_source._query(
        f"SELECT {local}::date AS d, count(*) AS n FROM {TABLE} WHERE source = %s AND created_at >= %s GROUP BY 1 ORDER BY 1",
        (domain, db_source.articles_naive(first)))
    counts = {str(r["d"]): int(r["n"]) for r in perday}
    series = [{"day": str(today_local - timedelta(days=k)), "count": counts.get(str(today_local - timedelta(days=k)), 0)} for k in range(days - 1, -1, -1)]
    newest = db_source._query(f"SELECT {_SEARCH_FIELDS} FROM {TABLE} WHERE source = %s ORDER BY scraped_at DESC, id DESC LIMIT %s", (domain, recent))
    total = db_source._query(f"SELECT count(*) AS n, max(scraped_at) AS last_at FROM {TABLE} WHERE source = %s", (domain,))[0]
    return {"total": int(total["n"]), "last_scraped_at": db_source.local_iso(total["last_at"]), "per_day": series, "recent": [_item(r) for r in newest]}
