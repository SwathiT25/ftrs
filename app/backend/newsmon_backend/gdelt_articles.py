"""Browse and search the articles GDELT's scraper has stored (raw.scraped_articles, about 12 million rows).

Read-only. A keyword is looked for in the title and in the full text (both have trigram indexes, so a one-week window
answers in about a second; searching all time for a common word can take ~10 s). The table has no "website" column, so a
website is the host of the article link, without a leading www. Times in the table are plain DATA_TZ (IST) values.
"""
from __future__ import annotations

import csv
import io
from datetime import date

from . import db_source

TABLE = "raw.scraped_articles"
MAX_PAGE_SIZE = 100
CSV_MAX_ROWS = 5000
# the website of an article: the host of its link, without a leading www.
HOST = r"substring(sourceurl from '://(?:www\.)?([^/:?#]+)')"
_FIELDS = f"id, article_title AS title, sourceurl AS url, {HOST} AS source, scraped_at, globaleventid"


class ArticleSearchError(ValueError):
    """A bad filter value (for example an unreadable date)."""


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _day(value: str | None, name: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ArticleSearchError(f"{name} must be a date like 2026-11-29.") from exc


def _naive(moment):
    """The table's clock is DATA_TZ, so a calendar day's bounds are just its local midnight values."""
    return moment.replace(tzinfo=None)


def _where(q, source, url, date_from, date_to) -> tuple[str, list]:
    conds: list[str] = []
    params: list = []
    if q and q.strip():
        like = _like(q.strip())
        conds.append("(article_title ILIKE %s OR article_content ILIKE %s)")
        params += [like, like]
    names = sorted({n.strip().lower().removeprefix("www.") for n in (source or "").split(",") if n.strip()})
    if names:
        conds.append(f"{HOST} = ANY(%s)")
        params.append(names)
    if url and url.strip():
        conds.append("sourceurl ILIKE %s")
        params.append(_like(url.strip()))
    d_from, d_to = _day(date_from, "from"), _day(date_to, "to")
    if d_from:
        conds.append("scraped_at >= %s")
        params.append(_naive(db_source.ist_day_bounds(d_from)[0]))
    if d_to:
        conds.append("scraped_at < %s")
        params.append(_naive(db_source.ist_day_bounds(d_to)[1]))
    return (" WHERE " + " AND ".join(conds)) if conds else "", params


def _item(r: dict) -> dict:
    return {"id": int(r["id"]), "title": r["title"], "source": r["source"], "url": r["url"], "published_at": None,
            "scraped_at": db_source.attach_zone(r.get("scraped_at"), db_source.DATA_TZ), "event_id": r.get("globaleventid"), "language": None}


def search_articles(q=None, source=None, url=None, date_from=None, date_to=None, page: int = 1, page_size: int = 50) -> dict:
    where, params = _where(q, source, url, date_from, date_to)
    size = max(1, min(int(page_size), MAX_PAGE_SIZE))
    page = max(1, int(page))
    agg = db_source._query(
        f"""WITH f AS MATERIALIZED (SELECT {HOST} AS source, scraped_at FROM {TABLE}{where})
            SELECT (SELECT count(*) FROM f) AS total,
                   (SELECT json_agg(x) FROM (SELECT source, count(*) AS n FROM f GROUP BY source ORDER BY n DESC, source LIMIT 15) x) AS by_source,
                   (SELECT json_agg(y) FROM (SELECT scraped_at::date AS d, count(*) AS n FROM f GROUP BY 1 ORDER BY 1) y) AS by_day""",
        tuple(params))[0]
    items = db_source._query(
        f"SELECT {_FIELDS} FROM {TABLE}{where} ORDER BY scraped_at DESC, id DESC LIMIT %s OFFSET %s", (*params, size, (page - 1) * size))
    total = int(agg["total"] or 0)
    return {"total": total, "page": page, "page_size": size, "pages": max(1, -(-total // size)), "items": [_item(r) for r in items],
            "by_source": [{"source": r["source"], "count": int(r["n"])} for r in (agg["by_source"] or [])],
            "by_day": [{"day": str(r["d"]), "count": int(r["n"])} for r in (agg["by_day"] or [])], "tz": db_source.DATA_TZ}


def get_article(article_id: int) -> dict | None:
    rows = db_source._query(f"SELECT {_FIELDS}, article_content AS content FROM {TABLE} WHERE id = %s", (int(article_id),))
    if not rows:
        return None
    out = _item(rows[0])
    out.update({"content": rows[0].get("content") or "", "content_length": len(rows[0].get("content") or "")})
    return out


def export_csv(q=None, source=None, url=None, date_from=None, date_to=None) -> tuple[str, bool]:
    where, params = _where(q, source, url, date_from, date_to)
    rows = db_source._query(f"SELECT {_FIELDS} FROM {TABLE}{where} ORDER BY scraped_at DESC, id DESC LIMIT %s", (*params, CSV_MAX_ROWS + 1))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["title", "website", "url", "scraped_at", "gdelt_event_id"])
    for r in rows[:CSV_MAX_ROWS]:
        i = _item(r)
        w.writerow([i["title"], i["source"], i["url"], i["scraped_at"], i["event_id"]])
    return "﻿" + buf.getvalue(), len(rows) > CSV_MAX_ROWS
