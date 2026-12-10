from sqlalchemy import text

from socialmon_backend.database import engine
from socialmon_backend.services.pipeline_filters import effective_status_sql

# Same shared backend database as Facebook/Instagram/etc (root .env /
# database.engine) -- same connection MastodonPipelineRunLogger uses to
# write pipeline-run rows. mastodon_posts and mastodon_pipeline_run are
# already Mastodon-only tables, so no platform filter is needed.
#
# Unlike Facebook (two differently-shaped tables UNIONed together), only
# one pipeline and one posts table exist for Mastodon today, so this is
# considerably simpler -- no UNION ALL needed anywhere below. Field names
# below are kept as Mastodon's own native vocabulary (favourites_count,
# reblogs_count, matched_hashtag, ...) rather than forced into Facebook's
# reaction/comment/keyword naming, since Mastodon's engagement model
# (reblogs/favourites/replies) is genuinely different, not just a renamed
# equivalent.


def get_overview():

    overview = {}

    with engine.begin() as conn:

        overview["executive"] = dict(
            conn.execute(
                text("""
                    SELECT

                        COUNT(*) AS total_posts,

                        COUNT(DISTINCT matched_hashtag) AS total_hashtags,

                        COUNT(DISTINCT account_acct) AS total_authors,

                        COUNT(DISTINCT url) AS unique_posts,

                        MAX(collected_at) AS last_collection

                    FROM mastodon_posts
                """)
            ).mappings().first()
        )

        overview["recent_posts"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT

                        matched_hashtag,

                        account_acct,

                        account_display_name,

                        content_text,

                        created_at,

                        favourites_count,

                        reblogs_count,

                        replies_count,

                        url

                    FROM mastodon_posts

                    ORDER BY created_at DESC, collected_at DESC

                    LIMIT 10
                """)
            ).mappings()
        ]

        overview["top_hashtags"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT

                        matched_hashtag,

                        COUNT(*) AS posts

                    FROM mastodon_posts

                    WHERE matched_hashtag IS NOT NULL

                    GROUP BY matched_hashtag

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

                        posts_stored_total,

                        warnings,

                        errors

                    FROM mastodon_pipeline_run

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

                        rate_limit_remaining,

                        rate_limit_reset_at,

                        pagination_cap_hits,

                        posts_new,

                        posts_stored_total,

                        lock_conflict,

                        lock_stale_cleared,

                        config_valid,

                        warnings,

                        warning_summary,

                        errors,

                        error_summary,

                        status_message,

                        created_at

                    FROM mastodon_pipeline_run

                    ORDER BY started_at DESC

                """)

            ).mappings()

        ]


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("mastodon", get_overview)
