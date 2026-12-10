from sqlalchemy import text
from socialmon_backend.database import engine

from socialmon_backend.services.pipeline_filters import effective_status_sql

# ChirpWire service: mirrors weibo_service.py's shape (one pipeline, one
# posts table, no UNION ALL needed) -- ChirpWire is hashtag-based like
# Weibo, not account-based like Twitter, so "top_keywords" becomes
# "top_hashtags" and the keyword/hashtag field is named to match ChirpWire's
# own domain vocabulary (hashtag_queried, not keyword).
#
# Posts come from chirpwire_posts -- confirmed to exist with a full
# 16-column schema (post_id, thread_url, author_handle, author_name,
# author_profile_url, post_text, hashtags, media, relative_time_text,
# posted_at, fetched_at, hashtag_queried, comments_count, likes_count,
# reposts_count, raw_html). The collector itself never writes to this
# table (confirmed via grep, no "chirpwire_posts" reference anywhere in
# chirpwire_collector/ -- it only ever writes to output/output.jsonl via
# storage.py and chirpwire_pipeline_runs via run_tracking.py), so
# something external is delivering rows into it -- same open gap as
# weibo_posts, just populated by the time this was written (193 real
# rows, fetched_at spanning 2026-09-24 to 2026-10-27).
#
# chirpwire_posts has no DB-level UNIQUE constraint on post_id (unlike
# weibo_posts' weibo_id), so COUNT(DISTINCT post_id) is used rather than
# COUNT(*) for total_posts/unique_posts -- not just defensive style here,
# an actual difference from weibo_service.py's comment about weibo_id.
#
# chirpwire_pipeline_runs has the same plain run-shape columns as
# weibo_pipeline_runs (no credits_used/credits_balance/api_requests_made/
# lock/token/budget columns -- confirmed via
# scripts/create_chirpwire_pipeline_runs_table.py's DDL), so
# get_pipeline_runs() selects the identical column set.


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
                        COUNT(DISTINCT post_id) AS total_posts,
                        COUNT(DISTINCT post_id) AS unique_posts,
                        COUNT(DISTINCT hashtag_queried) AS total_hashtags,
                        COUNT(DISTINCT author_handle) AS total_authors,
                        MAX(fetched_at) AS last_collection
                    FROM chirpwire_posts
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
                        hashtag_queried AS hashtag,
                        author_name,
                        post_text AS title,
                        posted_at AS created_at_utc,
                        thread_url AS url
                    FROM chirpwire_posts
                    ORDER BY posted_at DESC, fetched_at DESC
                    LIMIT 10
                """)
            ).mappings()
        ]

        # -------------------------------------------------------------------
        # TOP HASHTAGS
        # -------------------------------------------------------------------

        overview["top_hashtags"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT
                        hashtag_queried AS hashtag,
                        COUNT(*) AS posts
                    FROM chirpwire_posts
                    WHERE hashtag_queried IS NOT NULL
                    GROUP BY hashtag_queried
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
                        {effective_status_sql(local_clock=False)} AS status,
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
                    FROM chirpwire_pipeline_runs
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
                        {effective_status_sql(local_clock=False)} AS status,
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
                    FROM chirpwire_pipeline_runs
                    ORDER BY started_at DESC
                """)
            ).mappings()
        ]


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("chirpwire", get_overview)
