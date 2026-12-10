from sqlalchemy import text
from socialmon_backend.database import engine

# Pinterest does not reuse the shared social_media.social_posts table.
# pinterest_keyword_monitor.py inserts directly into its own
# pinterest_posts table (see social_media/pinterest/sql/02_create_tables.sql),
# so every query here targets pinterest_posts / pinterest_pipeline_runs
# instead of social_media.social_posts / reddit_pipeline_runs.


def get_overview():
    overview = {}

    with engine.begin() as conn:

        overview["executive"] = dict(
            conn.execute(
                text("""
                    SELECT
                        COUNT(DISTINCT pin_id) AS total_pins,
                        COUNT(DISTINCT pin_id) AS unique_pins,
                        COUNT(DISTINCT keyword) AS total_keywords,
                        MAX(scraped_at) AS last_collection
                    FROM pinterest_posts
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
                    FROM pinterest_pipeline_runs
                    ORDER BY
                        pipeline_name,
                        started_at DESC
                """)
            ).mappings()
        ]

        overview["recent_pins"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT
                        keyword,
                        title,
                        media_url,
                        comment_count,
                        pin_url AS url,
                        scraped_at
                    FROM pinterest_posts
                    ORDER BY scraped_at DESC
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
                        COUNT(DISTINCT pin_id) AS posts
                    FROM pinterest_posts
                    WHERE keyword IS NOT NULL
                    GROUP BY keyword
                    ORDER BY posts DESC
                    LIMIT 10
                """)
            ).mappings()
        ]

        overview["top_hashtags"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT
                        tag AS hashtag,
                        COUNT(DISTINCT pin_id) AS posts
                    FROM pinterest_posts,
                        jsonb_array_elements_text(hashtags) AS tag
                    GROUP BY tag
                    ORDER BY posts DESC
                    LIMIT 10
                """)
            ).mappings()
        ]

    return overview


def get_hashtags():

    with engine.begin() as conn:

        return [

            dict(row)

            for row in conn.execute(

                text("""
                    SELECT
                        tag AS hashtag,
                        COUNT(DISTINCT pin_id) AS posts,
                        MAX(scraped_at) AS last_seen
                    FROM pinterest_posts,
                        jsonb_array_elements_text(hashtags) AS tag
                    GROUP BY tag
                    ORDER BY posts DESC
                """)

            ).mappings()

        ]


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
                        urls_discovered,
                        urls_fetched,
                        login_pages,
                        too_old,
                        insert_conflicts,
                        search_time_seconds,
                        processing_time_seconds,
                        avg_fetch_seconds,
                        warnings,
                        warning_summary,
                        errors,
                        error_summary,
                        status_message,
                        created_at
                    FROM pinterest_pipeline_runs
                    ORDER BY started_at DESC
                """)
            ).mappings()
        ]


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("pinterest", get_overview)
