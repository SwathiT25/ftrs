from sqlalchemy import text

from socialmon_backend.database import engine
from socialmon_backend.services.pipeline_filters import effective_status_sql

# Same shared backend database as every other platform (root .env /
# database.engine) -- same connection TikTokPipelineRunLogger uses to write
# pipeline-run rows. tiktok_posts and tiktok_pipeline_run are already
# TikTok-only tables, so no platform filter is needed.
#
# Same shape as mastodon_service.py: only one pipeline and one posts table
# exist for TikTok today, so no UNION ALL is needed anywhere below. Field
# names are kept as TikTok's own native vocabulary (play_count, digg_count,
# caption, ...) rather than forced into Facebook's reaction/comment naming,
# same principle as Mastodon's favourites_count/reblogs_count.


def get_overview():

    overview = {}

    with engine.begin() as conn:

        overview["executive"] = dict(
            conn.execute(
                text("""
                    SELECT

                        COUNT(*) AS total_posts,

                        COUNT(DISTINCT keyword) AS total_keywords,

                        COUNT(DISTINCT author_username) AS total_authors,

                        COUNT(DISTINCT video_url) AS unique_posts,

                        MAX(collected_at) AS last_collection

                    FROM tiktok_posts
                """)
            ).mappings().first()
        )

        overview["recent_posts"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT

                        keyword,

                        author_username,

                        author_nickname,

                        -- The real tiktok_posts table this backend is
                        -- actually connected to (per backend/.env) still has
                        -- this column named "desc" (its original, pre-rename
                        -- name) -- quoted since desc is a reserved SQL
                        -- keyword. Aliased back to caption so the JSON
                        -- output key stays what we agreed on; reconciling
                        -- the live table's column name itself is a separate,
                        -- deliberately deferred question.
                        "desc" AS caption,

                        create_time_local,

                        play_count,

                        digg_count,

                        comment_count,

                        share_count,

                        video_url

                    FROM tiktok_posts

                    ORDER BY create_time_local DESC, collected_at DESC

                    LIMIT 10
                """)
            ).mappings()
        ]

        overview["top_keywords"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT

                        keyword,

                        COUNT(*) AS posts

                    FROM tiktok_posts

                    WHERE keyword IS NOT NULL

                    GROUP BY keyword

                    ORDER BY posts DESC

                    LIMIT 10
                """)
            ).mappings()
        ]

        overview["pipelines"] = [
            dict(row)
            for row in conn.execute(
                text(f"""
                    SELECT DISTINCT ON (pipeline_name)

                        pipeline_name,

                        item_type,

                        {effective_status_sql()} AS status,

                        started_at,

                        finished_at,

                        duration_seconds,

                        items_enabled_total,

                        items_in_batch,

                        items_processed,

                        api_requests_made,

                        posts_new,

                        duplicates_skipped,

                        posts_stored_total,

                        warnings,

                        errors

                    FROM tiktok_pipeline_run

                    ORDER BY
                        pipeline_name,
                        started_at DESC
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

                        items_enabled_total,

                        items_in_batch,

                        items_processed,

                        api_requests_made,

                        posts_new,

                        duplicates_skipped,

                        posts_stored_total,

                        lock_conflict,

                        config_valid,

                        token_missing,

                        aborted_due_to_systemic_error,

                        warnings,

                        warning_summary,

                        errors,

                        error_summary,

                        run_settings,

                        status_message,

                        created_at

                    FROM tiktok_pipeline_run

                    ORDER BY started_at DESC

                """)

            ).mappings()

        ]


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("tiktok", get_overview)
