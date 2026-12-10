"""Browse and search what the SATP pipelines have stored: incidents, terrorism updates, Second Sight articles, assessments and documents.

Read-only. Each kind has its own table; this maps them to one shape (title, text, country, link, dates) so one screen can show all of them.
A keyword is looked for in the title and the text. "Saved" dates are calendar days in DATA_TZ (IST); SATP stores plain UTC timestamps.
"""
from __future__ import annotations

import csv
import io
from datetime import date, timezone

from . import db_source

MAX_PAGE_SIZE = 100
CSV_MAX_ROWS = 5000

# kind -> table and column roles. "facet" is what the website/country filter works on.
KINDS: dict[str, dict] = {
    "incidents": {"label": "Incidents", "table": "raw.satp_incidents", "id": "incident_id", "title": "left(description, 160)", "text": "description", "url": "source_url",
                  "event": "incident_date", "facet": "country", "saved": "scraped_at"},
    "updates": {"label": "Terrorism updates", "table": "raw.satp_terrorism_updates", "id": "update_id", "title": "headline", "text": "summary", "url": "url",
                "event": "update_date", "facet": "country", "saved": "scraped_at"},
    "second_sight": {"label": "Second Sight", "table": "raw.satp_second_sight_articles", "id": "article_id", "title": "title", "text": "article", "url": "url",
                     "event": "article_date", "facet": "volume", "saved": "scraped_at"},
    "assessments": {"label": "Assessments", "table": "raw.satp_assessment", "id": "assessment_id", "title": "country || ' assessment ' || coalesce(year::text, '')",
                    "text": "content", "url": "url", "event": "NULL::date", "facet": "country", "saved": "scraped_at"},
    "documents": {"label": "Documents", "table": "raw.satp_documents", "id": "document_id", "title": "document_title", "text": "text_content", "url": "document_url",
                  "event": "NULL::date", "facet": "country", "saved": "scraped_at"},
}
FACET_LABEL = {"incidents": "Country", "updates": "Country", "second_sight": "Volume", "assessments": "Country", "documents": "Country"}


class ContentError(ValueError):
    """A bad filter value (unknown kind, unreadable date)."""


def _kind(kind: str | None) -> dict:
    k = KINDS.get(kind or "incidents")
    if not k:
        raise ContentError(f"kind must be one of: {', '.join(KINDS)}.")
    return k


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _day(value: str | None, name: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ContentError(f"{name} must be a date like 2026-11-29.") from exc


def _utc_naive(moment):
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def dated_counts(d: date) -> list[dict]:
    """Per kind: items DATED on calendar day `d` (the date they are about) and items SAVED on it (when SATP stored them).

    The two differ because SATP stores a day's news on the next day's run, and after downtime on whatever run comes next:
    the day screens counted only what a run saved, so a backfilled day looked empty. Kinds with no event date are left out.
    """
    start, end = db_source.ist_day_bounds(d)
    out = []
    for key, k in KINDS.items():
        if k["event"].startswith("NULL"):
            continue
        row = db_source._query(
            f"""SELECT (SELECT count(*) FROM {k['table']} WHERE ({k['event']})::date = %s) AS dated,
                       (SELECT count(*) FROM {k['table']} WHERE {k['saved']} >= %s AND {k['saved']} < %s) AS saved""",
            (d, _utc_naive(start), _utc_naive(end)))[0]
        out.append({"kind": key, "label": k["label"], "dated": int(row["dated"]), "saved": int(row["saved"])})
    return out


def _where(k: dict, q, source, url, date_from, date_to) -> tuple[str, list]:
    conds: list[str] = []
    params: list = []
    if q and q.strip():
        like = _like(q.strip())
        conds.append(f"({k['title']} ILIKE %s OR {k['text']} ILIKE %s)")
        params += [like, like]
    names = sorted({n.strip() for n in (source or "").split("|") if n.strip()})      # "|" because volume names contain commas
    if names:
        conds.append(f"{k['facet']} = ANY(%s)")
        params.append(names)
    if url and url.strip():
        conds.append(f"{k['url']} ILIKE %s")
        params.append(_like(url.strip()))
    d_from, d_to = _day(date_from, "from"), _day(date_to, "to")
    if d_from:
        conds.append(f"{k['saved']} >= %s")
        params.append(_utc_naive(db_source.ist_day_bounds(d_from)[0]))
    if d_to:
        conds.append(f"{k['saved']} < %s")
        params.append(_utc_naive(db_source.ist_day_bounds(d_to)[1]))
    return (" WHERE " + " AND ".join(conds)) if conds else "", params


def _fields(k: dict) -> str:
    return f"{k['id']} AS id, {k['title']} AS title, {k['facet']} AS source, {k['url']} AS url, {k['event']} AS published_date, {k['saved']} AS scraped_at"


def _item(r: dict) -> dict:
    return {"id": int(r["id"]), "title": r["title"], "source": r["source"], "url": r["url"],
            "published_at": str(r["published_date"]) if r.get("published_date") else None,
            "scraped_at": db_source.attach_zone(r.get("scraped_at"), "UTC"), "language": None}


def search(kind=None, q=None, source=None, url=None, date_from=None, date_to=None, page: int = 1, page_size: int = 50) -> dict:
    k = _kind(kind)
    where, params = _where(k, q, source, url, date_from, date_to)
    size = max(1, min(int(page_size), MAX_PAGE_SIZE))
    page = max(1, int(page))
    local = db_source._local_sql(k["saved"], "UTC")
    agg = db_source._query(
        f"""WITH f AS MATERIALIZED (SELECT {k['facet']} AS source, {k['saved']} AS saved FROM {k['table']}{where})
            SELECT (SELECT count(*) FROM f) AS total,
                   (SELECT json_agg(x) FROM (SELECT source, count(*) AS n FROM f GROUP BY source ORDER BY n DESC, source LIMIT 15) x) AS by_source,
                   (SELECT json_agg(y) FROM (SELECT {db_source._local_sql('saved', 'UTC')}::date AS d, count(*) AS n FROM f GROUP BY 1 ORDER BY 1) y) AS by_day""",
        tuple(params))[0]
    items = db_source._query(
        f"SELECT {_fields(k)} FROM {k['table']}{where} ORDER BY {k['saved']} DESC, {k['id']} DESC LIMIT %s OFFSET %s", (*params, size, (page - 1) * size))
    total = int(agg["total"] or 0)
    return {"kind": kind or "incidents", "total": total, "page": page, "page_size": size, "pages": max(1, -(-total // size)), "items": [_item(r) for r in items],
            "by_source": [{"source": r["source"], "count": int(r["n"])} for r in (agg["by_source"] or []) if r["source"]],
            "by_day": [{"day": str(r["d"]), "count": int(r["n"])} for r in (agg["by_day"] or [])], "tz": db_source.DATA_TZ, "facet_label": FACET_LABEL[kind or "incidents"]}


def get_item(kind: str | None, item_id: int) -> dict | None:
    k = _kind(kind)
    rows = db_source._query(f"SELECT {_fields(k)}, {k['text']} AS content FROM {k['table']} WHERE {k['id']} = %s", (int(item_id),))
    if not rows:
        return None
    out = _item(rows[0])
    out.update({"content": rows[0].get("content") or "", "content_length": len(rows[0].get("content") or "")})
    return out


def facets(kind: str | None) -> list[str]:
    """Every country (or volume) of a kind, for the filter's suggestions."""
    k = _kind(kind)
    rows = db_source._query(f"SELECT DISTINCT {k['facet']} AS v FROM {k['table']} WHERE {k['facet']} IS NOT NULL ORDER BY 1 LIMIT 500")
    return [r["v"] for r in rows]


def export_csv(kind=None, q=None, source=None, url=None, date_from=None, date_to=None) -> tuple[str, bool]:
    k = _kind(kind)
    where, params = _where(k, q, source, url, date_from, date_to)
    rows = db_source._query(f"SELECT {_fields(k)} FROM {k['table']}{where} ORDER BY {k['saved']} DESC, {k['id']} DESC LIMIT %s", (*params, CSV_MAX_ROWS + 1))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["title", FACET_LABEL[kind or "incidents"].lower(), "url", "date", "saved_at"])
    for r in rows[:CSV_MAX_ROWS]:
        i = _item(r)
        w.writerow([i["title"], i["source"], i["url"], i["published_at"], i["scraped_at"]])
    return "﻿" + buf.getvalue(), len(rows) > CSV_MAX_ROWS
