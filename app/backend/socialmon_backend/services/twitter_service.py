from sqlalchemy import text
from socialmon_backend.database import engine

# twitter_posts lives on the shared Shakti database (database.engine), same
# as every other platform's own posts table. Unlike reddit_posts, it has a
# richer schema (see twitter_collector/src/postgres_writer.py) — no `url`
# column (it's `post_url`), no `author` column (it's `author_username` /
# `author_name`), and no `title` column (tweets don't have one, so `text`
# is used instead).


def get_overview():
    overview = {}

    with engine.begin() as conn:

        overview["executive"] = dict(
            conn.execute(
                text("""
                    SELECT
                        COUNT(id) AS total_posts,
                        COUNT(id) AS unique_posts,
                        COUNT(DISTINCT keyword) AS total_keywords,
                        COUNT(DISTINCT author_username) AS total_authors,
                        MAX(scraped_at) AS last_collection
                    FROM twitter_posts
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
                        errors,
                        credits_used,
                        COALESCE(
                            credits_balance,
                            (SELECT credits_balance FROM twitter_pipeline_runs WHERE credits_balance IS NOT NULL ORDER BY started_at DESC LIMIT 1)
                        ) AS credits_balance
                    FROM twitter_pipeline_runs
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
                        text AS title,
                        author_username AS author_name,
                        posted_at AS created_at_utc,
                        post_url AS url
                    FROM twitter_posts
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
                        COUNT(id) AS posts
                    FROM twitter_posts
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
                        errors,
                        credits_used,
                        credits_balance,
                        inserted_at AS created_at
                    FROM twitter_pipeline_runs
                    ORDER BY started_at DESC
                """)
            ).mappings()
        ]


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("twitter", get_overview)
