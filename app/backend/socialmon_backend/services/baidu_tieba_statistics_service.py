from collections import OrderedDict, defaultdict
from datetime import datetime, timedelta

from sqlalchemy import text
from socialmon_backend.services.collection_trend import get_collection_trend
from socialmon_backend.services.ist_clock import now_ist

from socialmon_backend.database import SessionLocal
from socialmon_backend.services.baidu_tieba_config_service import load_keywords


PLATFORM_FILTER = (
    "LOWER(platform) IN "
    "('baidu-tieba', 'baidu_tieba', 'baidu tieba', 'baidutieba')"
)

DEFAULT_PIPELINE = "baidu_tieba_keyword_scraper"


# ============================================================
# DATE HELPERS
# ============================================================

def get_date_filter(date_range: str):
    now = now_ist()
    deltas = {
        "24h": timedelta(hours=24),
        "7d": timedelta(days=7),
        "30d": timedelta(days=30),
        "90d": timedelta(days=90),
    }
    return now - deltas[date_range] if date_range in deltas else None


def get_group_expression(group_by: str):
    mapping = {
        "hour": "DATE_TRUNC('hour', started_at)",
        "day": "DATE(started_at)",
        "week": "DATE_TRUNC('week', started_at)",
        "month": "DATE_TRUNC('month', started_at)",
    }
    return mapping.get(group_by, "DATE(started_at)")


def _bucket_key(value, group_by):
    if isinstance(value, datetime):
        if group_by == "hour":
            return value.replace(minute=0, second=0, microsecond=0, tzinfo=None)
        return value.date()
    return value


def fill_missing_periods(rows, group_by: str, date_filter):
    """Zero-fill empty periods so charts have a continuous x axis."""
    if not date_filter:
        return [dict(r) for r in rows]

    now = now_ist()
    buckets = OrderedDict()
    current = date_filter

    while current <= now:
        if group_by == "hour":
            key = current.replace(minute=0, second=0, microsecond=0)
            current += timedelta(hours=1)
        elif group_by == "day":
            key = current.date()
            current += timedelta(days=1)
        elif group_by == "week":
            key = (current - timedelta(days=current.weekday())).date()
            current += timedelta(weeks=1)
        elif group_by == "month":
            key = current.replace(day=1).date()
            current = (
                current.replace(year=current.year + 1, month=1, day=1)
                if current.month == 12
                else current.replace(month=current.month + 1, day=1)
            )
        else:
            break

        buckets[key] = {
            "run_date": key,
            "runs": 0,
            "items_processed": 0,
            "rows_collected": 0,
            "rows_inserted": 0,
        }

    for row in rows:
        buckets[_bucket_key(row["run_date"], group_by)] = dict(row)

    return list(buckets.values())


# ============================================================
# RUN SOURCE
# ============================================================
# The Baidu Tieba scraper writes its runs to `scraper_runs`
# (filtered by platform) - the same table the Overview page reads.
# The old code queried `baidu_tieba_pipeline_run`, which is not what the
# scraper writes to, so the execution trend was always empty.

def _columns(db, table: str) -> set[str]:
    return set(
        db.execute(
            text(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = :table_name
                """
            ),
            {"table_name": table},
        ).scalars().all()
    )


def _num(cols: set[str], *names: str) -> str:
    present = [n for n in names if n in cols]
    return "COALESCE(" + ", ".join(present + ["0"]) + ")" if present else "0"


def _run_source(db):
    cols = _columns(db, "scraper_runs")

    if cols and "platform" in cols and "started_at" in cols:
        return {
            "table": "scraper_runs",
            "where": PLATFORM_FILTER,
            "name": (
                f"COALESCE(scraper_name, '{DEFAULT_PIPELINE}')"
                if "scraper_name" in cols
                else f"'{DEFAULT_PIPELINE}'"
            ),
            "status": "status" if "status" in cols else "NULL",
            "items": _num(cols, "items_processed"),
            "collected": _num(cols, "rows_collected"),
            "inserted": _num(cols, "rows_inserted", "rows_saved"),
        }

    legacy = _columns(db, "baidu_tieba_pipeline_run")

    if legacy and "started_at" in legacy:
        return {
            "table": "baidu_tieba_pipeline_run",
            "where": "TRUE",
            "name": "pipeline_name" if "pipeline_name" in legacy else f"'{DEFAULT_PIPELINE}'",
            "status": "status" if "status" in legacy else "NULL",
            "items": _num(legacy, "items_processed"),
            "collected": _num(legacy, "rows_collected"),
            "inserted": _num(legacy, "rows_inserted", "rows_saved"),
        }

    return None


# ============================================================
# STATISTICS
# ============================================================

def get_statistics(date_range: str = "7d", pipeline: str = "all", group_by: str = "day"):
    db = SessionLocal()
    date_filter = get_date_filter(date_range)
    group_expression = get_group_expression(group_by)

    all_keywords = load_keywords()
    configured_keywords = [k["keyword"] for k in all_keywords if k.get("enabled", True)]
    category_of = {k["keyword"].strip().lower(): k["category"] for k in all_keywords}
    # Posts may store the group name itself (e.g. "pakistan") as the keyword.
    for k in all_keywords:
        category_of.setdefault(k["category"].strip().lower(), k["category"])

    try:
        statistics = {"executive": {}, "pipeline": {}, "collection": {}}

        # -- pipeline runs over time -----------------------------------
        source = _run_source(db)
        rows = []

        if source:
            conditions = [source["where"]]
            params = {}

            if pipeline and pipeline != "all":
                conditions.append(f"{source['name']} = :pipeline")
                params["pipeline"] = pipeline

            if date_filter:
                conditions.append("started_at >= :date_filter")
                params["date_filter"] = date_filter

            query = f"""
                SELECT
                    {group_expression} AS run_date,
                    COUNT(*) AS runs,
                    COALESCE(SUM({source['items']}), 0)     AS items_processed,
                    COALESCE(SUM({source['collected']}), 0) AS rows_collected,
                    COALESCE(SUM({source['inserted']}), 0)  AS rows_inserted
                FROM {source['table']}
                WHERE {' AND '.join(conditions)}
                GROUP BY {group_expression}
                ORDER BY {group_expression}
            """

            rows = [
                {
                    "run_date": r["run_date"],
                    "runs": int(r["runs"] or 0),
                    "items_processed": int(r["items_processed"] or 0),
                    "rows_collected": int(r["rows_collected"] or 0),
                    "rows_inserted": int(r["rows_inserted"] or 0),
                }
                for r in db.execute(text(query), params).mappings().all()
            ]

        statistics["pipeline"]["runs"] = fill_missing_periods(rows, group_by, date_filter)

        # -- current pipeline health (latest run per pipeline) ---------
        healthy = running = failed = 0

        if source:
            latest = db.execute(
                text(f"""
                    SELECT DISTINCT ON ({source['name']})
                        {source['name']} AS pipeline_name,
                        {source['status']} AS status
                    FROM {source['table']}
                    WHERE {source['where']}
                    ORDER BY {source['name']}, started_at DESC NULLS LAST
                """)
            ).mappings().all()

            for row in latest:
                status = (row["status"] or "").upper()

                if status == "RUNNING":
                    running += 1
                elif status in ("SUCCESS", "PARTIAL", "PARTIAL_SUCCESS"):
                    healthy += 1
                else:
                    failed += 1

        statistics["pipeline"]["health"] = [
            {"status": "Healthy", "total": healthy},
            {"status": "Running", "total": running},
            {"status": "Failed", "total": failed},
        ]

        # ── executive KPIs ────────────────────────────────────────
        posts_query = "SELECT COUNT(DISTINCT post_url) FROM baidu_tieba_posts"
        posts_params = {}

        if date_filter:
            posts_query += " WHERE collected_time >= :date_filter"
            posts_params["date_filter"] = date_filter

        statistics["executive"] = {
            "total_posts": db.execute(
                text(posts_query), posts_params
            ).scalar() or 0,
            "configured_keywords": len(configured_keywords),
            "healthy_pipelines": healthy,
            "running_pipelines": running,
            "failed_pipelines": failed,
            "configured_pipelines": healthy + running + failed,
        }

        # -- collection breakdowns -------------------------------------
        post_cols = _columns(db, "baidu_tieba_posts")

        date_clause = ""
        date_params = {}

        if date_filter and "collected_time" in post_cols:
            date_clause = " AND collected_time >= :date_filter"
            date_params["date_filter"] = date_filter

        def distribution(column, extra_where="", extra_params=None, limit=15):
            """Top values of a posts column. Returns [] if the column is missing."""
            if column not in post_cols:
                return []
            try:
                sql = f"""
                    SELECT {column} AS label, COUNT(DISTINCT post_url) AS posts
                    FROM baidu_tieba_posts
                    WHERE {column} IS NOT NULL
                      AND TRIM(CAST({column} AS TEXT)) <> ''
                      {extra_where}
                      {date_clause}
                    GROUP BY {column}
                    ORDER BY posts DESC
                    LIMIT {int(limit)}
                """
                params = {**date_params, **(extra_params or {})}
                return [dict(r) for r in db.execute(text(sql), params).mappings().all()]
            except Exception:
                db.rollback()
                return []

        # ---- (keyword, post) pairs --------------------------------------
        # Source 1: the keyword_used column written by the scraper.
        # Source 2 (when that column is empty/missing): match the keywords from
        # zh_keywords.json against each post's title/content text.
        keyword_posts = defaultdict(set)      # keyword (as stored) -> {post_url}
        pair_source = "none"

        if "keyword_used" in post_cols and "post_url" in post_cols:
            try:
                for keyword_used, post_url in db.execute(
                    text(f"""
                        SELECT DISTINCT keyword_used, post_url
                        FROM baidu_tieba_posts
                        WHERE keyword_used IS NOT NULL
                          AND TRIM(CAST(keyword_used AS TEXT)) <> ''
                          AND post_url IS NOT NULL
                          {date_clause}
                    """),
                    date_params,
                ).all():
                    keyword_posts[str(keyword_used).strip()].add(post_url)

                if keyword_posts:
                    pair_source = "keyword_used"
            except Exception:
                db.rollback()

        if not keyword_posts and "post_url" in post_cols:
            text_cols = [
                c for c in (
                    "title", "post_title", "content", "post_content",
                    "text", "body", "summary",
                ) if c in post_cols
            ]

            if text_cols:
                try:
                    haystack = " || ' ' || ".join(
                        f"COALESCE(CAST({c} AS TEXT), '')" for c in text_cols
                    )
                    needles = [k["keyword"] for k in all_keywords if k["keyword"]]

                    for post_url, body in db.execute(
                        text(f"""
                            SELECT post_url, {haystack} AS body
                            FROM baidu_tieba_posts
                            WHERE post_url IS NOT NULL
                              {date_clause}
                            LIMIT 50000
                        """),
                        date_params,
                    ).all():
                        lowered = (body or "").lower()
                        for needle in needles:
                            if needle.lower() in lowered:
                                keyword_posts[needle].add(post_url)

                    if keyword_posts:
                        pair_source = "text_match"
                except Exception:
                    db.rollback()

        # ---- Top keywords ------------------------------------------------
        enabled_lower = {k.strip().lower() for k in configured_keywords}

        ranked = sorted(
            (
                {"keyword": kw, "posts": len(urls)}
                for kw, urls in keyword_posts.items()
                if not enabled_lower or kw.strip().lower() in enabled_lower
            ),
            key=lambda r: r["posts"],
            reverse=True,
        )

        if not ranked:  # none of the stored keywords are enabled/configured
            ranked = sorted(
                (
                    {"keyword": kw, "posts": len(urls)}
                    for kw, urls in keyword_posts.items()
                ),
                key=lambda r: r["posts"],
                reverse=True,
            )

        statistics["collection"]["keyword_distribution"] = ranked[:15]

        statistics["collection"]["forum_distribution"] = [
            {"forum": r["label"], "posts": r["posts"]}
            for r in distribution("forum")
        ]

        # ---- Top categories (keyword -> group from zh_keywords.json) ----
        category_posts = defaultdict(set)

        uncategorized = set()

        for kw, urls in keyword_posts.items():
            category = category_of.get(kw.strip().lower())
            if category:
                category_posts[category] |= urls
            else:
                uncategorized |= urls

        # Keywords not found in zh_keywords.json still count, so the card is never blank.
        if uncategorized:
            category_posts["uncategorized"] = uncategorized

        if category_posts:
            category_rows = sorted(
                (
                    {"category": name, "posts": len(urls)}
                    for name, urls in category_posts.items()
                ),
                key=lambda r: r["posts"],
                reverse=True,
            )[:15]
        else:
            category_rows = [
                {"category": r["label"], "posts": r["posts"]}
                for r in distribution("category")
            ]

        statistics["collection"]["category_distribution"] = category_rows

        # Diagnostics - visible in the browser Network tab, ignored by the UI.
        statistics["debug"] = {
            "keywords_in_zh_keywords_json": len(all_keywords),
            "post_columns": sorted(post_cols),
            "pair_source": pair_source,
            "distinct_keywords_found_in_posts": len(keyword_posts),
            "categories_found": len(category_posts),
        }

        statistics["collection"]["posts_trend"] = get_collection_trend(
            db, [("baidu_tieba_posts", "post_url", "collected_time", "ist")], date_filter, group_by, filter_clock="ist")

        return statistics

    finally:
        db.close()


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("baidu-tieba", get_statistics)
