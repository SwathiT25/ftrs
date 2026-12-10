"""News Media feed -- the Posts Feed's second data source, alongside Social
Media (posts_service.py). Near-verbatim port of the standalone
Social_Monitoring project's news_api.py/news_db.py/news_config.py, folded
into one module to match this backend's existing posts_service.py
convention (one file owns config + pool + queries, rather than the
standalone's three-file split).

Every query here is READ-ONLY (same `default_transaction_read_only=on`
session guarantee as posts_service.py) against its OWN database
(shaktidb_news, via TD_NEWS_DB_*) through a fully independent connection
pool -- nothing here is shared with or can affect posts_service.py's
Social Media pool/database.

Config is read lazily (TD_NEWS_DB_* via os.environ, populated by
unified_api.py's load_dotenv(backend/.env) at process start), never at
import time, matching posts_service.py's _db_config().

Endpoint shape mirrors posts_service.py's Social Media functions
(list_platforms/get_channels/get_handles/get_keywords/get_posts) so
main.py's /news/* routes and the frontend's existing Posts Feed
components (FilterBar, ComboInput, PostCard, PostList) work against this
unchanged, aside from the small data-mode switch in FilterBar.jsx.
"""

from __future__ import annotations

import os
import re
import time
from contextlib import contextmanager
from typing import Optional

import psycopg2
import psycopg2.extras
from fastapi import HTTPException
from psycopg2 import sql
from psycopg2.pool import ThreadedConnectionPool

from .language_utils import NON_LANGUAGE_LABELS, describe_language, tokens_for_display_name
from .mixed_language_detect import detect_mixed_languages
from .news_site_groups import group_for_source, like_escape
from .news_sources import NEWS_SOURCES

_UNCERTAIN_LABELS = {None, "Unknown", "N/A", "Mixed languages"}
_ALPHA_RE = re.compile(
    r"[A-Za-z"
    r"À-ɏ"
    r"Ͱ-Ͽ"
    r"Ѐ-ӿ"
    r"؀-ۿ"
    r"ऀ-ൿ"
    r"฀-໿"
    r"က-႟"
    r"぀-ヿ"
    r"一-鿿"
    r"가-힣]"
)

# ---------------------------------------------------------------------------
# DB connection pool -- fully independent from posts_service.py's pool/DB.
# ---------------------------------------------------------------------------
_news_pool: Optional[ThreadedConnectionPool] = None
_news_db_available: bool = True
_news_db_retry_after: float = 0.0
_NEWS_DB_RETRY_INTERVAL = 30
_COUNT_CAP = 5000           # the most posts the Posts Feed counts (and pages through); see get_news_posts


def _news_db_config() -> dict:
    try:
        return {
            "host": os.environ["TD_NEWS_DB_HOST"],
            "port": int(os.environ["TD_NEWS_DB_PORT"]),
            "user": os.environ["TD_NEWS_DB_USER"],
            "password": os.environ["TD_NEWS_DB_PASSWORD"],
            "dbname": os.environ["TD_NEWS_DB_NAME"],
        }
    except KeyError as exc:
        raise RuntimeError(
            f"News feed is not configured: missing env var {exc}. "
            "Set TD_NEWS_DB_HOST/PORT/USER/PASSWORD/NAME in backend/.env."
        ) from exc


def _db_error_msg(exc: Exception) -> str:
    msg = str(exc)
    msg = re.sub(
        r'connection to server at "[^"]*",\s*port \d+\s*failed:\s*',
        "",
        msg,
        flags=re.IGNORECASE,
    )
    msg = " ".join(msg.split())
    return f"News database unreachable: connection to server failed: {msg}" if msg else "News database unreachable: connection failed"


def get_news_pool() -> ThreadedConnectionPool:
    global _news_pool
    if _news_pool is None:
        cfg = _news_db_config()
        _news_pool = ThreadedConnectionPool(
            1,
            10,
            host=cfg["host"],
            port=cfg["port"],
            user=cfg["user"],
            password=cfg["password"],
            dbname=cfg["dbname"],
            options="-c default_transaction_read_only=on -c statement_timeout=45000",
            connect_timeout=3,
        )
    return _news_pool


@contextmanager
def get_news_cursor():
    global _news_db_available, _news_db_retry_after
    if not _news_db_available and time.monotonic() < _news_db_retry_after:
        raise psycopg2.OperationalError("News DB marked unavailable; skipping connection attempt")
    try:
        pool = get_news_pool()
    except Exception as e:
        _news_db_available = False
        _news_db_retry_after = time.monotonic() + _NEWS_DB_RETRY_INTERVAL
        raise psycopg2.OperationalError(str(e)) from e

    conn = None
    last_err = None
    for _ in range(pool.maxconn):
        conn = pool.getconn()
        try:
            conn.set_session(readonly=True, autocommit=True)
            break
        except psycopg2.OperationalError as e:
            last_err = e
            pool.putconn(conn, close=True)
            conn = None
    if conn is None:
        _news_db_available = False
        _news_db_retry_after = time.monotonic() + _NEWS_DB_RETRY_INTERVAL
        raise last_err

    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            yield cur
    except psycopg2.OperationalError:
        pool.putconn(conn, close=True)
        conn = None
        raise
    finally:
        if conn is not None:
            pool.putconn(conn)


def _news_cfg(source: str) -> dict:
    cfg = NEWS_SOURCES.get(source)
    if not cfg:
        raise HTTPException(status_code=404, detail=f"Unknown news source '{source}'")
    return cfg


def _qualified(schema: str, table: str):
    return sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(table))


# ---------------------------------------------------------------------------
# Public functions -- called directly by translator_backend/main.py's routes.
# ---------------------------------------------------------------------------

def list_news_sources():
    return [
        {
            "key": key,
            "label": cfg["label"],
            "has_handle": False,
            "has_keyword": False,
            "has_channel": cfg["site_col"] is not None,
            "channel_field_label": cfg["site_field_label"],
            "handle_field_label": None,
            "has_language": True,
            "language_options": cfg["language_options"],
            "has_url": cfg["url_col"] is not None,
            "text_labels": [p["label"] for p in cfg["text_pairs"]],
        }
        for key, cfg in NEWS_SOURCES.items()
    ]


def get_news_handles(platform: str, q: str = "", limit: int = 20):
    # News has no handle/author concept -- present only for API-shape parity
    # with Social Media's /handles; the frontend never calls this since
    # has_handle=False in list_news_sources().
    _news_cfg(platform)
    return []


def get_news_keywords(platform: str, q: str = "", limit: int = 20):
    # News has no tracked-keyword concept. Same reasoning as get_news_handles.
    _news_cfg(platform)
    return []


def _grouped_sites(cfg: dict, source_table, site_col, groups, q: str, limit: int):
    """Sort configured news sites by source-article count."""
    query = sql.SQL(
        """
        SELECT lower(btrim({site})) AS src, COUNT(*) AS source_count
        FROM {table}
        WHERE {site} IS NOT NULL AND btrim({site}) <> ''
        GROUP BY 1
        """
    ).format(site=site_col, table=source_table)

    try:
        with get_news_cursor() as cur:
            cur.execute(query)
            rows = cur.fetchall()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=_db_error_msg(exc))

    # Include every configured website, even if its source count is zero.
    totals = {group: 0 for group in groups}
    for row in rows:
        domain = (row["src"] or "").strip().lower()
        domain = re.sub(r"^www\.", "", domain)
        group = group_for_source(domain, groups)
        if group is not None:
            totals[group] += row["source_count"]

    needle = (q or "").strip().lower()
    items = [(group, count) for group, count in totals.items() if not needle or needle in group.lower()]
    # Highest source count first; alphabetical order breaks ties.
    items.sort(key=lambda item: (-item[1], item[0].lower()))

    return [{"channel": group, "post_count": count} for group, count in items[:limit]]


def get_news_channels(platform: str, q: str = "", limit: int = 20):
    """Distinct site/outlet values from the actual data (never hardcoded).
    Named get_news_channels (not get_news_sites) to match the frontend's
    existing 'channel' filter slot, same as the standalone project's
    /api/news/channels naming."""
    cfg = _news_cfg(platform)
    if cfg["site_col"] is None:
        return []

    limit = max(1, min(limit, 500))
    source_table = _qualified(cfg["source_schema"], cfg["source_table"])
    site_col = sql.Identifier(cfg["site_col"])
    groups = cfg.get("site_groups")
    if groups:
        return _grouped_sites(cfg, source_table, site_col, groups, q, limit)

    query = sql.SQL(
        "SELECT {site} AS channel, COUNT(*) AS post_count "
        "FROM {table} WHERE {site} IS NOT NULL AND {site} <> '' "
    ).format(site=site_col, table=source_table)

    params: list = []
    if q:
        query += sql.SQL(" AND {site} ILIKE %s ").format(site=site_col)
        params.append(f"%{q}%")

    query += sql.SQL(" GROUP BY {site} ORDER BY post_count DESC LIMIT %s").format(site=site_col)
    params.append(limit)

    try:
        with get_news_cursor() as cur:
            cur.execute(query, params)
            rows = cur.fetchall()
    except Exception:
        rows = []  # DB unreachable or table empty -- safe empty result, not an error

    return [{"channel": r["channel"], "post_count": r["post_count"]} for r in rows]


def get_news_languages(platform: str):
    """Distinct languages actually present in the data (never hardcoded),
    same 'read the real data' approach as get_news_channels. Raw values are
    messy (ISO codes, full names, typos -- see language_utils.py), so this
    groups by the same describe_language() display name the UI already shows
    per-post, merging e.g. "ta" and "tamil" into one "Tamil" option."""
    cfg = _news_cfg(platform)
    translated_table = _qualified(cfg["translated_schema"], cfg["translated_table"])
    language_col = sql.Identifier(cfg["language_col"])

    query = sql.SQL(
        "SELECT lower(trim({lang})) AS raw, COUNT(*) AS post_count "
        "FROM {table} WHERE {lang} IS NOT NULL AND trim({lang}) <> '' "
        "AND translation_status = 'translated' "
        "GROUP BY 1"
    ).format(lang=language_col, table=translated_table)

    try:
        with get_news_cursor() as cur:
            cur.execute(query)
            rows = cur.fetchall()
    except Exception:
        rows = []  # DB unreachable or table empty -- safe empty result, not an error

    totals: dict[str, int] = {}
    for row in rows:
        display_name, is_english = describe_language(row["raw"])
        if not display_name or is_english or display_name in NON_LANGUAGE_LABELS:
            continue
        totals[display_name] = totals.get(display_name, 0) + row["post_count"]

    items = sorted(totals.items(), key=lambda item: (-item[1], item[0]))
    return [
        {"value": name.lower(), "label": name, "post_count": count}
        for name, count in items
    ]


def _resolve_language_display(detected_language: Optional[str], combined_raw: str):
    """Mirrors posts_service.py's build_post_from_row language-resolution
    logic exactly (script validation + mixed-language fallback), reusing the
    SAME shared utilities -- no second language-detection system."""
    language_display, is_english = describe_language(detected_language)

    if not is_english and combined_raw:
        has_native_script = bool(re.search(
            r"[Ͱ-ϿЀ-ӿ԰-֏֐-׿؀-ۿ"
            r"ऀ-ൿ฀-໿ༀ-࿿က-႟぀-ヿ"
            r"一-鿿가-힣]",
            combined_raw,
        ))
        if not has_native_script:
            detected = detect_mixed_languages(combined_raw)
            if detected == ["English"]:
                language_display, is_english = "English", True
            elif detected:
                language_display, is_english = " + ".join(detected), False

    if language_display in _UNCERTAIN_LABELS:
        if combined_raw:
            detected = detect_mixed_languages(combined_raw)
            if detected:
                language_display = " + ".join(detected)
                is_english = detected == ["English"]
            else:
                language_display, is_english = "N/A", False
        else:
            language_display, is_english = "N/A", False

    return language_display, is_english


def _build_news_post(cfg: dict, row: dict) -> dict:
    texts = []
    for i, pair in enumerate(cfg["text_pairs"]):
        raw_val = row.get(f"raw_{i}")
        translated_val = row.get(f"translated_{i}")

        # Do not send raw PDF/binary content to the UI.
        if raw_val and str(raw_val).lstrip().startswith("%PDF-"):
            raw_val = None
        if translated_val and str(translated_val).lstrip().startswith("%PDF-"):
            translated_val = None

        if raw_val or translated_val:
            texts.append({
                "label": pair["label"],
                "raw": raw_val,
                "translated": translated_val,
                "resolved_from_original": False,
            })

    combined_raw = " ".join(t["raw"] for t in texts if t.get("raw"))
    has_meaningful_text = bool(_ALPHA_RE.search(combined_raw)) if combined_raw else False
    language_display, is_english = _resolve_language_display(row.get("detected_language"), combined_raw)

    return {
        "id": row["id"],
        # Prefixed with "news_" so ids never collide with Social Media
        # platform keys (e.g. "twitter") in the frontend's post list keys.
        "platform": f"news_{row['_source_key']}",
        "platform_label": cfg["label"],
        "handle": None,
        "handle_label": None,
        "keyword": None,
        "channel": row.get("site"),
        "language": None,
        "detected_language": row.get("detected_language"),
        "language_display": language_display,
        "is_english": is_english,
        "has_meaningful_text": has_meaningful_text,
        "posted_at": row.get("posted_at"),
        "url": row.get("url"),
        "texts": texts,
    }


# Excludes known category/homepage URLs for Daily Amardesh -- these are
# listing pages, not articles, and were confirmed polluting the Trusted
# Source feed. Ported verbatim from the standalone project.
_DAILY_AMARDESH_CATEGORY_RE = (
    r'^https?://(www\.)?dailyamardesh\.com/'
    r'(amar-desh-special|bangladesh|business|capital|corporate|'
    r'court-law|education|emigration|entertainment|feature|job|'
    r'july-revolution|literature|national|nature-environment|'
    r'op-ed|others|pathok-mela|photo|politics|religion-islam|'
    r'sports|video|world)/?$'
)


def get_news_posts(
    platform: str,
    channels: Optional[str] = None,
    search: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    lang: str = "non_english",
    limit: int = 25,
    offset: int = 0,
):
    limit = max(1, min(limit, 100))
    cfg = _news_cfg(platform)

    source_table = _qualified(cfg["source_schema"], cfg["source_table"])
    translated_table = _qualified(cfg["translated_schema"], cfg["translated_table"])

    select_cols = [
        sql.SQL("s.{}::text AS id").format(sql.Identifier(cfg["id_col"])),
        sql.SQL("t.{} AS detected_language").format(sql.Identifier(cfg["language_col"])),
        sql.SQL("s.{} AS posted_at").format(sql.Identifier(cfg["posted_at_col"])),
    ]
    select_cols.append(
        sql.SQL("s.{} AS url").format(sql.Identifier(cfg["url_col"]))
        if cfg["url_col"] else sql.SQL("NULL AS url")
    )
    select_cols.append(
        sql.SQL("s.{} AS site").format(sql.Identifier(cfg["site_col"]))
        if cfg["site_col"] else sql.SQL("NULL AS site")
    )
    for i, pair in enumerate(cfg["text_pairs"]):
        select_cols.append(sql.SQL("s.{} AS raw_{}").format(sql.Identifier(pair["raw"]), sql.Literal(i)))
        select_cols.append(sql.SQL("t.{} AS translated_{}").format(sql.Identifier(pair["translated"]), sql.Literal(i)))

    where_clauses = [sql.SQL("TRUE")]
    params: list = []

    if platform == "trusted":
        where_clauses.append(sql.SQL("NOT (s.sourceurl ~* %s)"))
        params.append(_DAILY_AMARDESH_CATEGORY_RE)

    # Search
    if search:
        search_ors = []
        search_pattern = f"%{search.strip()}%"
        for pair in cfg["text_pairs"]:
            search_ors.append(sql.SQL("s.{} ILIKE %s").format(sql.Identifier(pair["raw"])))
            params.append(search_pattern)
            search_ors.append(sql.SQL("t.{} ILIKE %s").format(sql.Identifier(pair["translated"])))
            params.append(search_pattern)
        where_clauses.append(sql.SQL("(") + sql.SQL(" OR ").join(search_ors) + sql.SQL(")"))

    # Date filter -- same IST-day convention as Social Media's _common_where.
    _IST_OFFSET = "+05:30"
    if date_from:
        val = (
            f"{date_from.strip()} 00:00:00{_IST_OFFSET}"
            if re.match(r"^\d{4}-\d{2}-\d{2}$", date_from.strip())
            else date_from
        )
        where_clauses.append(sql.SQL("s.{} >= %s").format(sql.Identifier(cfg["posted_at_col"])))
        params.append(val)

    if date_to:
        val = (
            f"{date_to.strip()} 23:59:59{_IST_OFFSET}"
            if re.match(r"^\d{4}-\d{2}-\d{2}$", date_to.strip())
            else date_to
        )
        where_clauses.append(sql.SQL("s.{} <= %s").format(sql.Identifier(cfg["posted_at_col"])))
        params.append(val)

    # Channel / News Site filter
    site_list = [c.strip() for c in channels.split(",") if c.strip()] if channels and cfg["site_col"] else []

    if site_list and cfg.get("site_groups"):
        site_expr = sql.SQL("lower(btrim(s.{}))").format(sql.Identifier(cfg["site_col"]))
        ors = []
        for site in site_list:
            value = site.lower()
            ors.append(site_expr + sql.SQL(" = %s"))
            params.append(value)
            # Also match subdomains of that domain.
            ors.append(site_expr + sql.SQL(" LIKE %s"))
            params.append("%." + like_escape(value))
        where_clauses.append(sql.SQL("(") + sql.SQL(" OR ").join(ors) + sql.SQL(")"))
    elif site_list:
        where_clauses.append(sql.SQL("s.{} = ANY(%s)").format(sql.Identifier(cfg["site_col"])))
        params.append(site_list)

    # Language filter
    language_col = sql.Identifier(cfg["language_col"])
    lang_expr = sql.SQL("lower(trim({}))").format(language_col)

    if lang == "english":
        where_clauses.append(lang_expr + sql.SQL(" = ANY(%s)"))
        params.append(["en", "english"])
        where_clauses.append(sql.SQL("t.{} IS FALSE").format(sql.Identifier("translation_required")))
    elif lang == "non_english":
        # 1. detected_language must NOT be NULL, 2. must NOT be English,
        # 3. the translation must be complete.
        where_clauses.append(sql.SQL("{} IS NOT NULL").format(language_col))
        where_clauses.append(lang_expr + sql.SQL(" <> ALL(%s)"))
        params.append(["en", "english"])
        where_clauses.append(sql.SQL("t.{} = %s").format(sql.Identifier("translation_status")))
        params.append("translated")
    elif lang == "all":
        where_clauses.append(
            sql.SQL("(t.{} IS FALSE OR t.{} = %s)").format(
                sql.Identifier("translation_required"), sql.Identifier("translation_status"),
            )
        )
        params.append("translated")
    else:
        # A specific language from get_news_languages()'s dropdown, e.g.
        # "tamil". Match every raw DB spelling describe_language() folds into
        # that display name ("ta", "tamil", ...) -- same ANY(%s) shape as the
        # english/non_english cases above, just with a different token list.
        tokens = tokens_for_display_name(lang)
        if tokens:
            where_clauses.append(lang_expr + sql.SQL(" = ANY(%s)"))
            params.append(tokens)
        else:
            # Not a known language name either -- keep the legacy
            # translated-only behavior rather than matching nothing.
            where_clauses.append(sql.SQL("TRUE"))
        where_clauses.append(sql.SQL("t.{} = %s").format(sql.Identifier("translation_status")))
        params.append("translated")

    # PDF / binary documents are not shown, but they are dropped from the page below, not filtered in SQL: checking the start of every candidate's
    # article text in the WHERE clause reads (detoasts) the whole text of each row it looks at, which made every query over GDELT's 12M rows
    # (64 GB) run for minutes.

    where_sql = sql.SQL(" AND ").join(where_clauses)

    from_sql = sql.SQL("{src} s JOIN {tr} t ON t.{join} = s.{id}").format(
        src=source_table, tr=translated_table,
        join=sql.Identifier(cfg["join_col"]), id=sql.Identifier(cfg["id_col"]),
    )

    # Order newest first. GDELT's table is 12M rows / 64 GB: its `scraped_at` is never NULL and has an index in exactly (scraped_at DESC, id DESC)
    # order, so the page is read straight off that index. `DESC NULLS LAST` is a different order from the index's (DESC NULLS FIRST), so asking
    # for it made Postgres join and sort ALL the rows (over 60 s, over the 20 s statement timeout: "canceling statement due to statement timeout").
    if cfg.get("order_col"):
        order_sql = sql.SQL("s.{col} DESC, s.{id} DESC").format(col=sql.Identifier(cfg["order_col"]), id=sql.Identifier(cfg["id_col"]))
    else:
        order_sql = sql.SQL("s.{col} DESC NULLS LAST").format(col=sql.Identifier(cfg["posted_at_col"]))

    # The total is counted only up to _COUNT_CAP: an exact COUNT(*) here reads every matching row (and its TOASTed article text for the PDF
    # check), which on GDELT never finishes. Past the cap the answer is "5,000+" (total_capped), and the pager still reaches every page up to it.
    count_query = sql.SQL("SELECT COUNT(*) AS total FROM (SELECT 1 FROM {from_} WHERE {where} ORDER BY {order} LIMIT %s) AS capped").format(
        from_=from_sql, where=where_sql, order=order_sql,
    )
    data_query = sql.SQL(
        "SELECT {cols} FROM {from_} WHERE {where} ORDER BY {order} LIMIT %s OFFSET %s"
    ).format(
        cols=sql.SQL(", ").join(select_cols), from_=from_sql, where=where_sql, order=order_sql,
    )

    # The page is "the newest N that pass the filters": a nested loop down the date index finds them in milliseconds, but the planner, expecting
    # millions of matches, picks a merge join over both tables (read, sort, then cut to 25). Steer it for these queries (reset afterwards: the
    # connection goes back to the pool). No parallel workers either: they gather whole article texts and fail with "invalid memory alloc request size".
    steer = lang in ("english", "all")      # a rare filter (one language out of millions of English rows) is found faster from the translation table first: the planner's own choice
    # A text search has no usable count: it has to read the article text of every row it looks at, so counting even 5,000 matches runs for a minute.
    # It asks for one row more than the page instead: that row only says "there is more", and the pager follows it page by page.
    searching = bool(search)
    try:
        with get_news_cursor() as cur:
            if steer:
                cur.execute("SET enable_mergejoin = off")
                cur.execute("SET enable_hashjoin = off")
                cur.execute("SET max_parallel_workers_per_gather = 0")
                cur.execute("SET enable_sort = off")          # the planner under-estimates a language filter and would read + sort every row instead of walking the date index
            try:
                if searching:
                    cur.execute(data_query, params + [limit + 1, offset])
                    rows = cur.fetchall()
                    more = len(rows) > limit
                    rows = rows[:limit]
                    total, total_capped = offset + len(rows) + (1 if more else 0), more
                else:
                    cur.execute(count_query, params + [_COUNT_CAP + 1])
                    counted = cur.fetchone()["total"]
                    total, total_capped = min(counted, _COUNT_CAP), counted > _COUNT_CAP

                    cur.execute(data_query, params + [limit, offset])
                    rows = cur.fetchall()
            finally:
                if steer:
                    cur.execute("RESET enable_mergejoin")
                    cur.execute("RESET enable_hashjoin")
                    cur.execute("RESET max_parallel_workers_per_gather")
                    cur.execute("RESET enable_sort")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=503, detail=_db_error_msg(e))

    def _is_pdf(r: dict) -> bool:
        return any(str(r.get(f"{side}_{i}") or "").lstrip().startswith("%PDF-") for i in range(len(cfg["text_pairs"])) for side in ("raw", "translated"))

    posts = []
    for r in rows:
        r = dict(r)
        if _is_pdf(r):
            continue
        r["_source_key"] = platform
        posts.append(_build_news_post(cfg, r))

    return {"total": total, "total_capped": total_capped, "limit": limit, "offset": offset, "posts": posts}
