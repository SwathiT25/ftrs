from sqlalchemy import text
from socialmon_backend.database import engine

# reddit_posts lives on the shared Shakti database (database.engine), same
# as every other platform's own posts table — no `social_media.` schema
# prefix and no `platform` filter needed. It has no subreddit/channel
# column (RSS/Apify sources don't carry that field), so there's no
# "top subreddits" breakdown available here.


def get_overview():
    overview = {}

    with engine.begin() as conn:

        overview["executive"] = dict(
            conn.execute(
                text("""
                    SELECT
                        COUNT(DISTINCT url) AS total_posts,
                        COUNT(DISTINCT url) AS unique_posts,
                        COUNT(DISTINCT keyword) AS total_keywords,
                        COUNT(DISTINCT author) AS total_authors,
                        MAX(scraped_at) AS last_collection
                    FROM reddit_posts
                """)
            ).mappings().first()
        )

        overview["pipelines"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT DISTINCT ON (pipeline_name)
                        pipeline_name,
                        status,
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
                    FROM reddit_pipeline_runs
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
                        keyword,
                        title,
                        author AS author_name,
                        posted_at AS created_at_utc,
                        url
                    FROM reddit_posts
                    ORDER BY posted_at DESC, scraped_at DESC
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
                        COUNT(DISTINCT url) AS posts
                    FROM reddit_posts
                    WHERE keyword IS NOT NULL
                    GROUP BY keyword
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
                        warnings,
                        warning_summary,
                        errors,
                        error_summary,
                        status_message,
                        created_at
                    FROM reddit_pipeline_runs
                    ORDER BY started_at DESC
                """)
            ).mappings()
        ]


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("reddit", get_overview)
