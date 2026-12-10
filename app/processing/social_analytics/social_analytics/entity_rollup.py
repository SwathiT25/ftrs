"""
Entity Tracking Summary & Aggregate Rollup Stage (Direct PostgreSQL).

Replaces standalone ``populate_entities.py`` (which had hardcoded DB creds and
dropped the table) and adds the previously missing ``entity_aggregate_rollup``
refresh while preserving manual ``is_verified`` / ``verified_by`` / ``verified_at``.
"""
from __future__ import annotations

import logging
import time
from datetime import date, timedelta
from typing import Any, Dict

from sqlalchemy import text
from social_analytics.db import engine

logger = logging.getLogger(__name__)

PLATFORM_DATE_COLS: Dict[str, str] = {
    "twitter_posts": "posted_at",
    "x_posts": "posted_at",
    "instagram_posts": "posted_at",
    "facebook_posts": "posted_time",
    "facebook_profile_posts": "posted_time",
    "tiktok_posts": "create_time_local",
    "youtube_videos": "video_published_at",
    "youtube_comments": "published_at",
    "reddit_posts": "posted_at",
    "baidu_tieba_posts": "posted_time",
    "baidu_video_posts": "posted_time",
    "baidu_images": "collected_time",
    "mastodon_posts": "created_at",
    "truthsocial_posts": "created_at",
    "whatsapp_posts": "posted_at",
    "telegram_posts": "posted_at",
    "linkedin_posts": "posted_at",
    "pinterest_posts": "posted_at",
    "snapchat_posts": "posted_at",
    "snap_spotlight_metadata": "posted_at",
    "weibo_posts": "posted_at",
    "chirpwire_posts": "posted_at",
    "kashmirfight_posts": "posted_at",
    "rocketchat_messages": "posted_at",
    "discord_posts": "timestamp",
    "wechat_posts": "published_at",
}

_CATEGORY_CASE = """
CASE
    WHEN e->>'entity_type' IN ('political_leader', 'civilian', 'military_personnel', 'journalist_analyst', 'legal_actor') THEN 'PERSON'
    WHEN e->>'entity_type' IN ('country', 'geographic_location', 'conflict_zone', 'disputed_border', 'military_installation', 'naval_base_port', 'strategic_corridor', 'restricted_operational_zone', 'territorial_waters', 'refugee_camp_displacement_zone') THEN 'LOCATION'
    WHEN e->>'entity_type' IN ('government_body', 'political_party', 'commercial_company', 'military_branch_coalition', 'militant_group_non_state', 'ngo', 'military_hardware', 'naval_vessel') THEN 'ORGANIZATION'
    WHEN e->>'entity_type' IN ('military_exercise', 'protest_demonstration') THEN 'EVENT'
    ELSE 'OTHER'
END
"""


def run_entity_rollup(incremental_days: int = 14, full_rebuild: bool = False) -> Dict[str, Any]:
    """Refresh ``entity_tracking_summary`` and ``entity_aggregate_rollup`` in PostgreSQL.

    In incremental mode (default), refreshes the trailing ``incremental_days`` window
    per platform so live dashboards stay fast and never see an empty table.
    """
    t0 = time.time()
    cutoff = date.today() - timedelta(days=incremental_days)
    summary_inserted = 0
    platforms_updated = 0

    with engine.begin() as conn:
        schema_rows = conn.execute(
            text("SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public'")
        ).fetchall()
        schema_cols: Dict[str, set] = {}
        for tbl, col in schema_rows:
            schema_cols.setdefault(tbl, set()).add(col)

        if full_rebuild:
            conn.execute(text("TRUNCATE TABLE public.entity_tracking_summary"))

        for table, time_col in PLATFORM_DATE_COLS.items():
            cols = schema_cols.get(table)
            if not cols or "entities" not in cols:
                continue
            has_time = time_col in cols
            time_expr = f'DATE("{time_col}")' if has_time else "NULL::date"

            if not full_rebuild:
                if has_time:
                    conn.execute(
                        text(
                            "DELETE FROM public.entity_tracking_summary "
                            "WHERE platform = :plat AND post_date >= :cutoff"
                        ),
                        {"plat": table, "cutoff": cutoff},
                    )
                    date_filter = f'AND "{time_col}" >= :cutoff_ts'
                else:
                    conn.execute(
                        text("DELETE FROM public.entity_tracking_summary WHERE platform = :plat"),
                        {"plat": table},
                    )
                    date_filter = ""
            else:
                date_filter = ""

            insert_sql = f"""
                INSERT INTO public.entity_tracking_summary
                    (platform, entity_name, category, subcategory, post_date, mention_count, avg_score)
                SELECT
                    :plat AS platform,
                    LOWER(TRIM(e->>'entity')) AS entity_name,
                    {_CATEGORY_CASE} AS category,
                    COALESCE(e->>'entity_type', 'unknown') AS subcategory,
                    {time_expr} AS post_date,
                    SUM(COALESCE((e->>'count')::int, 1)) AS mention_count,
                    AVG(COALESCE((e->>'score')::float, 0.5)) AS avg_score
                FROM public."{table}",
                     LATERAL jsonb_array_elements(entities->'entities') AS e
                WHERE entities IS NOT NULL
                  AND jsonb_typeof(entities) = 'object'
                  AND jsonb_typeof(entities->'entities') = 'array'
                  AND LENGTH(TRIM(COALESCE(e->>'entity', ''))) >= 3
                  AND COALESCE((e->>'score')::float, 0.0) >= 0.40
                  {date_filter}
                GROUP BY 1, 2, 3, 4, 5
            """
            params: Dict[str, Any] = {"plat": table}
            if date_filter:
                params["cutoff_ts"] = cutoff
            res = conn.execute(text(insert_sql), params)
            cnt = int(res.rowcount or 0)
            summary_inserted += cnt
            if cnt > 0:
                platforms_updated += 1

        # Rebuild entity_aggregate_rollup atomically while preserving manual verification metadata
        conn.execute(
            text(
                """
                CREATE TEMP TABLE _tmp_verified_entities ON COMMIT DROP AS
                SELECT entity_name, category, subcategory, is_verified, verified_by, verified_at
                FROM public.entity_aggregate_rollup
                WHERE is_verified = TRUE OR verified_by IS NOT NULL
                """
            )
        )
        conn.execute(text("TRUNCATE TABLE public.entity_aggregate_rollup"))
        rollup_res = conn.execute(
            text(
                """
                INSERT INTO public.entity_aggregate_rollup (
                    entity_name, category, subcategory, total_mentions, confidence,
                    source_platforms, is_verified, verified_by, verified_at, min_date, max_date
                )
                SELECT
                    s.entity_name,
                    s.category,
                    s.subcategory,
                    SUM(s.mention_count)::bigint AS total_mentions,
                    ROUND(AVG(s.avg_score)::numeric, 3) AS confidence,
                    ARRAY_AGG(DISTINCT s.platform ORDER BY s.platform) AS source_platforms,
                    COALESCE(v.is_verified, FALSE) AS is_verified,
                    v.verified_by,
                    v.verified_at,
                    MIN(s.post_date) AS min_date,
                    MAX(s.post_date) AS max_date
                FROM public.entity_tracking_summary s
                LEFT JOIN _tmp_verified_entities v
                    ON v.entity_name = s.entity_name
                   AND v.category = s.category
                   AND v.subcategory = s.subcategory
                GROUP BY
                    s.entity_name, s.category, s.subcategory,
                    v.is_verified, v.verified_by, v.verified_at
                """
            )
        )
        rollup_rows = int(rollup_res.rowcount or 0)

    elapsed = round(time.time() - t0, 2)
    logger.info(
        "entity_rollup completed: %d summary rows (%d platforms), %d aggregate rollup rows in %.2fs",
        summary_inserted, platforms_updated, rollup_rows, elapsed,
    )
    return {
        "rows_affected": summary_inserted + rollup_rows,
        "summary_rows_written": summary_inserted,
        "platforms_updated": platforms_updated,
        "rollup_rows": rollup_rows,
        "duration_sec": elapsed,
    }
