from sqlalchemy import text
from socialmon_backend.database import engine

from socialmon_backend.services.pipeline_filters import effective_status_sql

# Weibo service: posts come from weibo_posts (written directly by the
# scraper's own one-time bulk load into this table -- see weibo_posts'
# real data for how that got there; the scraper's ongoing run itself only
# writes weibo_id-deduplicated rows to output/output.jsonl locally and run
# summaries to weibo_pipeline_runs, same two writes every invocation).
# Only one pipeline ("weibo") and one posts table exist today, so no
# UNION ALL is needed anywhere below, same shape as twitter_service.py.
#
# weibo_id already has its own DB-level UNIQUE constraint (confirmed on
# the real table), so COUNT(*) and COUNT(DISTINCT weibo_id) are always
# equal in practice -- DISTINCT is kept anyway, same defensive style
# twitter_service.py uses for tweet_id, in case that constraint is ever
# relaxed.


def get_overview():
    overview = {}

    with engine.begin() as conn:

        # -------------------------------------------------------------------
        # EXECUTIVE SUMMARY
        # -------------------------------------------------------------------

        overview["executive"] = dict(
            conn.execute(
                text("""
                    SELECT
                        COUNT(DISTINCT weibo_id) AS total_posts,
                        COUNT(DISTINCT weibo_id) AS unique_posts,
                        COUNT(DISTINCT keyword) AS total_keywords,
                        COUNT(DISTINCT author_id) AS total_authors,
                        MAX(scraped_at) AS last_collection
                    FROM weibo_posts
                """)
            ).mappings().first()
        )

        # -------------------------------------------------------------------
        # RECENT POSTS
        # -------------------------------------------------------------------

        overview["recent_posts"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT
                        keyword,
                        author_name,
                        text AS title,
                        posted_at AS created_at_utc,
                        post_url AS url
                    FROM weibo_posts
                    ORDER BY posted_at DESC, scraped_at DESC
                    LIMIT 10
                """)
            ).mappings()
        ]

        # -------------------------------------------------------------------
        # TOP KEYWORDS
        # -------------------------------------------------------------------

        overview["top_keywords"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT
                        keyword,
                        COUNT(*) AS posts
                    FROM weibo_posts
                    WHERE keyword IS NOT NULL
                    GROUP BY keyword
                    ORDER BY posts DESC
                    LIMIT 10
                """)
            ).mappings()
        ]

        # -------------------------------------------------------------------
        # LATEST PIPELINE RUN FOR EACH PIPELINE
        # -------------------------------------------------------------------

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
                        items_loaded,
                        items_processed,
                        rows_collected,
                        rows_inserted,
                        duplicates_skipped,
                        warnings,
                        errors
                    FROM weibo_pipeline_runs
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
                        items_loaded,
                        items_processed,
                        rows_collected,
                        rows_inserted,
                        duplicates_skipped,
                        warnings,
                        errors,
                        error_messages,
                        warning_messages,
                        inserted_at AS created_at
                    FROM weibo_pipeline_runs
                    ORDER BY started_at DESC
                """)
            ).mappings()
        ]


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("weibo", get_overview)
