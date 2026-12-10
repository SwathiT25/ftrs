from sqlalchemy import text
from socialmon_backend.database import engine

from socialmon_backend.services.pipeline_filters import effective_status_sql

# truthsocial_posts / truth_social_pipeline_runs live on the shared
# Social-Media database (database.engine), same shaktidb_social instance
# as twitter_posts/reddit_posts -- no `social_media.` schema prefix and no
# `platform` filter needed, same as reddit_service.py.
#
# Run tracker table: the scraper (TruthSocialPipelineLogger) writes `truthsocial_pipeline_run`, a differently-shaped table
# (items_enabled_total / posts_new ...), NOT the old `truth_social_pipeline_runs` this module used to read (0 rows in the landing
# DB, so Pipelines and the Overview card were empty). TRUTHSOCIAL_RUNS maps the written table onto the column names the
# queries below (and truthsocial_statistics_service.py) already use, under the old table name, so they need no other change:
#   items_loaded = items_enabled_total (keywords enabled), rows_collected = rows_inserted = posts_new, duplicates_skipped = 0.
TRUTHSOCIAL_RUNS = """(
    SELECT run_id, pipeline_name, item_type, started_at, finished_at, duration_seconds, status,
           COALESCE(items_enabled_total, 0) AS items_loaded,
           COALESCE(items_processed, 0)     AS items_processed,
           COALESCE(posts_new, 0)           AS rows_collected,
           COALESCE(posts_new, 0)           AS rows_inserted,
           0                                AS duplicates_skipped,
           COALESCE(warnings, 0)            AS warnings, warning_summary,
           COALESCE(errors, 0)              AS errors, error_summary,
           status_message, created_at
    FROM truthsocial_pipeline_run
) AS truth_social_pipeline_runs"""


def get_overview():
    overview = {}

    with engine.begin() as conn:

        overview["executive"] = dict(
            conn.execute(
                text("""
                    SELECT
                        COUNT(DISTINCT post_id) AS total_posts,
                        COUNT(DISTINCT post_id) AS unique_posts,
                        COUNT(DISTINCT topic) AS total_keywords,
                        COUNT(DISTINCT author_handle) AS total_authors,
                        MAX(collected_at) AS last_collection
                    FROM truthsocial_posts
                """)
            ).mappings().first()
        )

        overview["pipelines"] = [
            dict(row)
            for row in conn.execute(
                text(f"""
                    SELECT DISTINCT ON (pipeline_name)
                        pipeline_name,
                        {effective_status_sql()} AS status,
                        started_at,
                        finished_at,
                        duration_seconds,
                        items_loaded,
                        items_processed,
                        rows_collected,
                        rows_inserted,
                        duplicates_skipped,
                        warnings,
                        errors
                    FROM {TRUTHSOCIAL_RUNS}
                    ORDER BY
                        pipeline_name,
                        started_at DESC
                """)
            ).mappings()
        ]

        overview["recent_posts"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT
                        topic AS keyword,
                        text_plain AS title,
                        author_handle AS author_name,
                        created_at AS created_at_utc,
                        url
                    FROM truthsocial_posts
                    ORDER BY created_at DESC, collected_at DESC
                    LIMIT 10
                """)
            ).mappings()
        ]

        overview["top_keywords"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT
                        topic AS keyword,
                        COUNT(DISTINCT post_id) AS posts
                    FROM truthsocial_posts
                    WHERE topic IS NOT NULL
                    GROUP BY topic
                    ORDER BY posts DESC
                    LIMIT 10
                """)
            ).mappings()
        ]

    return overview


def get_pipeline_runs():
    with engine.begin() as conn:
        return [
            dict(row)
            for row in conn.execute(
                text(f"""
                    SELECT
                        run_id,
                        pipeline_name,
                        item_type,
                        started_at,
                        finished_at,
                        duration_seconds,
                        {effective_status_sql()} AS status,
                        items_loaded,
                        items_processed,
                        rows_collected,
                        rows_inserted,
                        duplicates_skipped,
                        warnings,
                        warning_summary,
                        errors,
                        error_summary,
                        status_message,
                        created_at
                    FROM {TRUTHSOCIAL_RUNS}
                    ORDER BY started_at DESC
                """)
            ).mappings()
        ]


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("truthsocial", get_overview)
