"""The stored text of an article, for the validation drawer's reader panel.

Read-only. An article is found by its URL in the two scrape tables of the news database:

  * ``raw.scraped_articles``          -- articles discovered through GDELT (``source = "gdelt"``)
  * ``raw.scraped_articles_trusted``  -- the trusted-site crawler (``source = "trusted"``)

Both have a UNIQUE index on ``sourceurl``, so the lookup is an index probe. Only title, text and a few facts about the
article leave this module: ``raw_html`` is never selected. The URL the map shows can differ from the stored one by
scheme, ``www.``, a trailing slash or a #fragment, so those variants are tried too.
"""
from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import psycopg2.extras

from . import store

logger = logging.getLogger("backend.validation_article_text")

MAX_TEXT_CHARS = 150_000        # a longer text is cut (and flagged); no real article is near this
_LOOKUP_TIMEOUT_MS = 5000

# (source, table, extra columns). Table names are constants, never user input.
_TABLES = (
    ("trusted", "raw.scraped_articles_trusted", "author, published_date AS published, language, source AS outlet"),
    ("gdelt", "raw.scraped_articles", "NULL::text AS author, NULL::timestamp AS published, NULL::text AS language, NULL::text AS outlet"),
)


def url_variants(url: str) -> list[str]:
    """The URL as given first, then the same article written another way: no #fragment, the other of http/https, with
    and without ``www.``, with and without a trailing slash. Order is stable and duplicates are dropped."""
    url = (url or "").strip()
    if not url:
        return []
    out: list[str] = []

    def add(value: str) -> None:
        if value and value not in out:
            out.append(value)

    add(url)
    try:
        parts = urlsplit(url)
    except ValueError:
        return out
    if not parts.netloc:
        return out
    host = parts.netloc
    bare = host[4:] if host.lower().startswith("www.") else host
    hosts = [host] + [h for h in (bare, f"www.{bare}") if h != host]
    paths = [parts.path]
    if parts.path.endswith("/") and len(parts.path) > 1:
        paths.append(parts.path.rstrip("/"))
    elif parts.path:
        paths.append(parts.path + "/")
    schemes = [parts.scheme] + [s for s in ("https", "http") if s != parts.scheme]
    for with_fragment in (True, False):
        for scheme in schemes:
            for h in hosts:
                for path in paths:
                    add(urlunsplit((scheme, h, path, parts.query, parts.fragment if with_fragment else "")))
    return out[:24]


def _shape(source: str, row: dict[str, Any]) -> dict[str, Any]:
    text = (row.get("article_content") or "").strip()
    truncated = len(text) > MAX_TEXT_CHARS
    if truncated:
        text = text[:MAX_TEXT_CHARS]
    return {
        "found": True,
        "source": source,
        "url": row.get("sourceurl"),
        "title": (row.get("article_title") or "").strip() or None,
        "text": text,
        "chars": len(text),
        "truncated": truncated,
        "author": (row.get("author") or None),
        "outlet": (row.get("outlet") or None),
        "language": (row.get("language") or None),
        "published": row["published"].isoformat() if row.get("published") else None,
        "scraped_at": row["scraped_at"].isoformat() if row.get("scraped_at") else None,
    }


def get_article_text(url: str) -> dict[str, Any]:
    """``{"found": True, ...}`` for the first stored article with text, else ``{"found": False, "tried": n}``."""
    variants = url_variants(url)
    if not variants:
        return {"found": False, "tried": 0}
    best_empty: dict[str, Any] | None = None
    with store.connection() as conn:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(f"SET LOCAL statement_timeout = {int(_LOOKUP_TIMEOUT_MS)}")
            for source, table, extra in _TABLES:
                cur.execute(
                    f"SELECT sourceurl, article_title, article_content, scraped_at, {extra} "
                    f"FROM {table} WHERE sourceurl = ANY(%s) LIMIT 5",
                    (variants,),
                )
                rows = cur.fetchall()
                # An exact URL match wins over a variant; a row with text wins over one without.
                rows.sort(key=lambda r: (r["sourceurl"] != variants[0], not (r.get("article_content") or "").strip()))
                for row in rows:
                    shaped = _shape(source, dict(row))
                    if shaped["text"]:
                        return shaped
                    best_empty = best_empty or shaped
    if best_empty is not None:
        return best_empty       # the article is on file but its text was never captured
    return {"found": False, "tried": len(variants)}
