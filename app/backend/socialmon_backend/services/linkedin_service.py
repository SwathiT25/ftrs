from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from socialmon_backend.database import engine


def get_overview():

    overview = {}

    with engine.begin() as conn:

        overview["executive"] = dict(
            conn.execute(
                text("""
                    SELECT

                        COUNT(DISTINCT post_url) AS total_posts,

                        COUNT(DISTINCT keyword) AS total_keywords,

                        COUNT(DISTINCT author_page) AS total_authors,

                        COUNT(DISTINCT post_url) AS unique_posts,

                        MAX(scraped_at) AS last_collection

                    FROM linkedin_posts
                """)
            ).mappings().first()
        )

        overview["recent_posts"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT

                        keyword,

                        title,

                        author_page AS author_name,

                        posted_at AS created_at_utc,

                        reaction_count AS reaction_count_hint,

                        comment_count AS comment_count_hint,

                        post_url AS url

                    FROM linkedin_posts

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

                        COUNT(DISTINCT post_url) AS posts

                    FROM linkedin_posts

                    GROUP BY keyword

                    ORDER BY posts DESC

                    LIMIT 10
                """)
            ).mappings()
        ]

    #
    # TEMPORARY: linkedin_pipeline_runs does not exist yet on the shakti DB.
    # Isolated in its own connection so a missing-table error here can't
    # abort the transaction the other three queries above ran in.
    # Swallow the error and return an empty list until the table is
    # created there (same schema as before, per data team).
    #

    try:

        with engine.begin() as conn:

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

                            urls_discovered,

                            urls_fetched,

                            items_loaded,

                            rows_inserted,

                            warnings,

                            errors

                        FROM linkedin_pipeline_runs

                        WHERE pipeline_name IN
                        (
                            'linkedin_keyword_monitor',
                            'linkedin_source_monitor'
                        )

                        ORDER BY
                            pipeline_name,
                            started_at DESC
                    """)
                ).mappings()
            ]

    except ProgrammingError:

        overview["pipelines"] = []

    return overview


def get_pipeline_runs():
    """
    TEMPORARY: linkedin_pipeline_runs does not exist yet on the shakti DB.
    Swallow the missing-table error and return an empty list until
    it is created there (same schema as before, per data team).
    """

    try:

        with engine.begin() as conn:

            return [

                dict(row)

                for row in conn.execute(

                    text("""

                        SELECT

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

                            created_at,

                            urls_discovered,

                            urls_fetched,

                            login_pages,

                            too_old,

                            insert_conflicts

                        FROM linkedin_pipeline_runs

                        WHERE pipeline_name IN
                        (
                            'linkedin_keyword_monitor',
                            'linkedin_source_monitor'
                        )

                        ORDER BY started_at DESC

                    """)

                ).mappings()

            ]

    except ProgrammingError:

        return []


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("linkedin", get_overview)
