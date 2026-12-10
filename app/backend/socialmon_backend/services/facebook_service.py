from sqlalchemy import text

from socialmon_backend.database import engine

# Unlike Instagram (dedicated Postgres instance, social_media/instagram/.env),
# facebook_posts, facebook_profile_posts, and facebook_pipeline_run all live
# on the shared backend database (root .env / database.engine) -- same
# connection FacebookPipelineRunLogger uses to write pipeline-run rows. All
# three tables are plain tables in the public schema and are already
# Facebook-only, so no platform filter is needed.
#
# facebook_posts (facebook_data.py, item_type='KEYWORD') and
# facebook_profile_posts (facebook_profile_data.py, item_type='PROFILE')
# have genuinely different schemas -- unlike Instagram, where hashtag- and
# profile-collected posts share one instagram_posts table distinguished by
# a nullable `keyword` column, Facebook's profile posts have no keyword
# concept at all and carry a richer, actor-native shape (reactions
# breakdown, video/album metadata, etc.). executive/recent_posts below UNION
# ALL the two tables (only for fields that exist meaningfully in both) so
# the Overview page reflects everything collected across both pipelines,
# not just the keyword scraper -- top_keywords stays keyword-only, since
# profile posts have nothing to contribute there.


def get_overview():

    overview = {}

    with engine.begin() as conn:

        overview["executive"] = dict(
            conn.execute(
                text("""
                    SELECT

                        COUNT(DISTINCT url) AS total_posts,

                        COUNT(DISTINCT keyword) AS total_keywords,

                        COUNT(DISTINCT author) AS total_authors,

                        COUNT(DISTINCT url) AS unique_posts,

                        MAX(collected_at) AS last_collection

                    FROM (

                        SELECT
                            url,
                            keywords AS keyword,
                            author_name AS author,
                            scraped_at AS collected_at
                        FROM facebook_posts

                        UNION ALL

                        SELECT
                            url,
                            NULL AS keyword,
                            author_name AS author,
                            collected_time AS collected_at
                        FROM facebook_profile_posts

                    ) combined
                """)
            ).mappings().first()
        )

        overview["recent_posts"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT

                        keyword,

                        author_name,

                        text,

                        created_at_utc,

                        reaction_count_hint,

                        comment_count_hint,

                        url

                    FROM (

                        SELECT
                            keywords AS keyword,
                            author_name,
                            post_text AS text,
                            posted_time AS created_at_utc,
                            reactions_count AS reaction_count_hint,
                            comments_count AS comment_count_hint,
                            url,
                            scraped_at AS sort_time
                        FROM facebook_posts

                        UNION ALL

                        SELECT
                            NULL AS keyword,
                            author_name,
                            message AS text,
                            posted_time AS created_at_utc,
                            reactions_count AS reaction_count_hint,
                            comments_count AS comment_count_hint,
                            url,
                            collected_time AS sort_time
                        FROM facebook_profile_posts

                    ) combined

                    ORDER BY created_at_utc DESC, sort_time DESC

                    LIMIT 10
                """)
            ).mappings()
        ]

        overview["top_keywords"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT

                        keywords AS keyword,

                        COUNT(DISTINCT url) AS posts

                    FROM facebook_posts

                    WHERE keywords IS NOT NULL

                    GROUP BY keywords

                    ORDER BY posts DESC

                    LIMIT 10
                """)
            ).mappings()
        ]

        overview["pipelines"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT DISTINCT ON (pipeline_name)

                        pipeline_name,

                        item_type,

                        status,

                        started_at,

                        finished_at,

                        duration_seconds,

                        items_loaded,

                        items_processed,

                        rows_collected,

                        rows_inserted,

                        duplicates_skipped,

                        rows_filtered,

                        api_limit_hit,

                        warnings,

                        errors

                    FROM facebook_pipeline_run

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

                text("""

                    SELECT

                        run_id,

                        pipeline_name,

                        item_type,

                        started_at,

                        finished_at,

                        duration_seconds,

                        status,

                        items_loaded,

                        items_processed,

                        rows_collected,

                        rows_inserted,

                        duplicates_skipped,

                        rows_filtered,

                        api_limit_hit,

                        warnings,

                        warning_summary,

                        errors,

                        error_summary,

                        status_message,

                        created_at

                    FROM facebook_pipeline_run

                    ORDER BY started_at DESC

                """)

            ).mappings()

        ]


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("facebook", get_overview)
