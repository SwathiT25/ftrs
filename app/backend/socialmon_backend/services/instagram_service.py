from sqlalchemy import text

from socialmon_backend.database import engine

# Both post content (`instagram_posts`) and pipeline-run health
# (`instagram_pipeline_run`) live on the shared Shakti database
# (database.engine), same as every other platform — plain tables in the
# `public` schema, already Instagram-only, so no `platform = 'instagram'`
# filter is needed.


def get_overview():

    overview = {}

    with engine.begin() as conn:

        overview["executive"] = dict(
            conn.execute(
                text("""
                    SELECT

                        COUNT(DISTINCT post_url) AS total_posts,

                        COUNT(DISTINCT keyword) AS total_hashtags,

                        COUNT(DISTINCT user_name) AS total_authors,

                        COUNT(DISTINCT post_url) AS unique_posts,

                        MAX(scraped_at) AS last_collection

                    FROM instagram_posts
                """)
            ).mappings().first()
        )

        overview["recent_posts"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT

                        keyword,

                        user_name AS author_name,

                        caption AS text,

                        posted_at AS created_at_utc,

                        likes_count AS reaction_count_hint,

                        comment_count AS comment_count_hint,

                        post_url AS url

                    FROM instagram_posts

                    ORDER BY posted_at DESC, scraped_at DESC

                    LIMIT 10
                """)
            ).mappings()
        ]

        overview["top_hashtags"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT

                        keyword,

                        COUNT(DISTINCT post_url) AS posts

                    FROM instagram_posts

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

                        comments_scraped,

                        replies_scraped,

                        warnings,

                        errors

                    FROM instagram_pipeline_run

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

                        comments_scraped,

                        replies_scraped,

                        warnings,

                        warning_summary,

                        errors,

                        error_summary,

                        status_message,

                        created_at

                    FROM instagram_pipeline_run

                    ORDER BY started_at DESC

                """)

            ).mappings()

        ]


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("instagram", get_overview)
