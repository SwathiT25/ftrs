from datetime import datetime, timedelta

from sqlalchemy import text

from socialmon_backend.database import SessionLocal
from socialmon_backend.services.collection_trend import (
    collected_since_sql,
    get_collection_trend,
    ist_start,
)
from socialmon_backend.services.discord_keyword_service import list_keywords
from socialmon_backend.services.pipeline_filters import effective_status_sql

# Discord statistics, same shape as the other platforms: headline totals,
# a "collection" block (posts_trend + distributions) that all follow the
# selected date range, and the latest status per pipeline.
#
# "Collected at" for a message is COALESCE(collected_time, message time):
# discord_posts.collected_time is only filled for part of the rows, while the
# message `timestamp` (Discord's own time, UTC, naive) is always present.
# collected_time is naive IST wall-clock (scraper host); `timestamp` + 5h30
# puts the message time on the same IST wall-clock, so the expression below
# is read with clock="ist".
COLLECTED_AT = "COALESCE(collected_time, \"timestamp\" + INTERVAL '5 hours 30 minutes')"
COLLECTED_AT_P = COLLECTED_AT.replace("collected_time", "p.collected_time").replace(
    '"timestamp"', 'p."timestamp"'
)


def get_date_filter(date_range: str):
    """Lower bound (naive server-local, like every statistics service)."""
    now = datetime.now()
    deltas = {
        "24h": timedelta(hours=24),
        "7d": timedelta(days=7),
        "30d": timedelta(days=30),
        "90d": timedelta(days=90),
    }
    return now - deltas[date_range] if date_range in deltas else None


def _distribution(rows, label_key):
    """Return both {label_key, messages} and {name, value} so any chart works."""
    return [
        {
            label_key: row[label_key],
            "name": row[label_key],
            "messages": int(row["messages"] or 0),
            "value": int(row["messages"] or 0),
        }
        for row in rows
    ]


def get_statistics(
    date_range: str = "7d",
    pipeline: str = "all",
    group_by: str = "day",
):
    db = SessionLocal()

    try:
        date_filter = get_date_filter(date_range)

        # AND-able fragment + bind params that restrict discord_posts to the range
        since_sql = (
            f" AND {collected_since_sql(COLLECTED_AT, 'ist')}" if date_filter else ""
        )
        # same fragment for queries that alias discord_posts as "p"
        since_p_sql = (
            f" AND {collected_since_sql(COLLECTED_AT_P, 'ist')}" if date_filter else ""
        )
        params = {"date_filter": ist_start(date_filter)} if date_filter else {}

        keyword_groups = {k["keyword"].strip().lower(): k["group"]
                          for k in _safe_keywords()}
        configured_keywords = len(keyword_groups)

        statistics = {
            "executive": {},
            "pipeline": {},
            "collection": {},
        }

        # ---------------------------------------------------------
        # 1. LATEST PIPELINE STATUS (stuck RUNNING shows as TIMEOUT)
        # ---------------------------------------------------------
        latest_rows = db.execute(
            text(f"""
                SELECT DISTINCT ON (pipeline_name)
                    pipeline_name,
                    {effective_status_sql()} AS status
                FROM discord_pipeline_run
                ORDER BY pipeline_name, started_at DESC
            """)
        ).mappings().all()

        healthy = 0
        running = 0
        failed = 0

        for row in latest_rows:
            status = str(row.get("status") or "").strip().upper()
            status = status.replace("-", "_").replace(" ", "_")

            if status == "RUNNING":
                running += 1
            elif status in {
                "SUCCESS",
                "SUCCEEDED",
                "PARTIAL",
                "PARTIAL_SUCCESS",
                "PARTIAL_SUCCESSFUL",
            }:
                healthy += 1
            else:
                failed += 1

        statistics["pipeline"]["health"] = [
            {"status": "Healthy", "total": healthy},
            {"status": "Running", "total": running},
            {"status": "Failed", "total": failed},
        ]

        # ---------------------------------------------------------
        # 2. EXECUTIVE KPIs (follow the selected date range)
        # ---------------------------------------------------------
        total_messages = db.execute(
            text(f"""
                SELECT COUNT(DISTINCT message_id)
                FROM discord_posts
                WHERE message_id IS NOT NULL{since_sql}
            """),
            params,
        ).scalar() or 0

        matched_messages = db.execute(
            text(f"""
                SELECT COUNT(DISTINCT message_id)
                FROM discord_posts
                WHERE is_matched{since_sql}
            """),
            params,
        ).scalar() or 0

        statistics["executive"] = {
            "total_messages": int(total_messages),
            "total_posts": int(total_messages),  # alias
            "matched_messages": int(matched_messages),
            "configured_keywords": configured_keywords,
            "healthy_pipelines": healthy,
            "running_pipelines": running,
            "failed_pipelines": failed,
            "configured_pipelines": len(latest_rows),
        }

        # ---------------------------------------------------------
        # 3. COLLECTION ANALYTICS (same date range as the totals)
        # ---------------------------------------------------------
        def breakdown(column, alias):
            rows = db.execute(
                text(f"""
                    SELECT
                        TRIM({column}) AS {alias},
                        COUNT(DISTINCT message_id) AS messages
                    FROM discord_posts
                    WHERE {column} IS NOT NULL
                      AND TRIM({column}) <> ''{since_sql}
                    GROUP BY TRIM({column})
                    ORDER BY messages DESC, {alias} ASC
                    LIMIT 15
                """),
                params,
            ).mappings().all()
            return _distribution(rows, alias)

        def keyword_counts(limit):
            # keyword_used is comma separated, so split before counting
            return db.execute(
                text(f"""
                    SELECT TRIM(k) AS keyword,
                           COUNT(DISTINCT p.message_id) AS messages
                    FROM discord_posts p,
                         unnest(string_to_array(p.keyword_used, ',')) AS k
                    WHERE p.keyword_used IS NOT NULL
                      AND TRIM(k) <> ''{since_p_sql}
                    GROUP BY TRIM(k)
                    ORDER BY messages DESC, keyword ASC
                    LIMIT :limit
                """),
                {**params, "limit": limit},
            ).mappings().all()

        def category_counts():
            """Keyword groups: from the configured keywords, else the keys of the matched JSONB."""
            totals = {}
            for row in keyword_counts(100000):
                group = keyword_groups.get(row["keyword"].strip().lower())
                if group:
                    totals[group] = totals.get(group, 0) + int(row["messages"] or 0)

            if totals:
                rows = [
                    {"category": g, "messages": n}
                    for g, n in sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))[:15]
                ]
                return _distribution(rows, "category")

            rows = db.execute(
                text(f"""
                    SELECT g AS category,
                           COUNT(DISTINCT p.message_id) AS messages
                    FROM discord_posts p,
                         jsonb_object_keys(
                             CASE WHEN jsonb_typeof(p.matched) = 'object'
                                  THEN p.matched ELSE '{{}}'::jsonb END
                         ) AS g
                    WHERE TRUE{since_p_sql}
                    GROUP BY g
                    ORDER BY messages DESC, category ASC
                    LIMIT 15
                """),
                params,
            ).mappings().all()
            return _distribution(rows, "category")

        keywords = _distribution(keyword_counts(15), "keyword")
        servers = breakdown("server_name", "server")
        channels = breakdown("channel_name", "channel")
        categories = category_counts()

        statistics["collection"] = {
            "posts_trend": get_collection_trend(
                db,
                [("discord_posts", "message_id", COLLECTED_AT, "ist")],
                date_filter,
                group_by,
            ),
            "keyword_distribution": keywords,
            "server_distribution": servers,
            "channel_distribution": channels,
            "category_distribution": categories,
        }

        return statistics

    finally:
        db.close()


def _safe_keywords():
    """Enabled configured keywords; analytics must not fail without them."""
    try:
        return [k for k in list_keywords() if k.get("enabled", True) and k.get("keyword")]
    except Exception:
        return []


# Cached for a few minutes and refreshed in the background: statistics recount whole tables (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_statistics  # noqa: E402
get_statistics = cache_statistics("discord", get_statistics)
