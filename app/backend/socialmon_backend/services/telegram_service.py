from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from socialmon_backend.database import engine
from socialmon_backend.services.telegram_config_service import load_channels


def get_overview():
    overview = {
        "executive": {
            "total_posts": 0,
            "total_channels": 0,
            "total_views": 0,
            "total_forwards": 0,
            "last_collection": None,
        },
        "recent_posts": [],
        "top_channels": [],
        "pipelines": [],
    }

    # "Active Channels" reflects channels currently enabled in config.json,
    # not a count derived from historical post data -- kept consistent with
    # telegram_statistics_service.get_statistics().
    configured_channels = load_channels().get("channels", [])
    active_channels = sum(1 for c in configured_channels if c.get("enabled", True))

    try:
        with engine.begin() as conn:
            # Executive KPIs
            exec_row = conn.execute(
                text("""
                    SELECT
                        COUNT(DISTINCT post_url) AS total_posts,
                        COALESCE(SUM(views), 0) AS total_views,
                        COALESCE(SUM(forwards), 0) AS total_forwards,
                        MAX(scraped_at) AS last_collection
                    FROM telegram_posts
                """)
            ).mappings().first()

            if exec_row:
                overview["executive"] = dict(exec_row)
            overview["executive"]["total_channels"] = active_channels

            # Recent Posts
            overview["recent_posts"] = [
                dict(row)
                for row in conn.execute(
                    text("""
                        SELECT
                            channel_name,
                            channel_id,
                            message_id,
                            text,
                            LEFT(COALESCE(text, 'Message ' || message_id), 120) AS title,
                            posted_at AS created_at_utc,
                            scraped_at,
                            views AS reaction_count_hint,
                            forwards AS comment_count_hint,
                            post_url AS url
                        FROM telegram_posts
                        ORDER BY posted_at DESC NULLS LAST, scraped_at DESC
                        LIMIT 10
                    """)
                ).mappings()
            ]

            # Top Channels
            overview["top_channels"] = [
                dict(row)
                for row in conn.execute(
                    text("""
                        SELECT
                            channel_name,
                            COUNT(DISTINCT post_url) AS posts,
                            COALESCE(SUM(views), 0) AS views,
                            COALESCE(SUM(forwards), 0) AS forwards
                        FROM telegram_posts
                        GROUP BY channel_name
                        ORDER BY posts DESC
                        LIMIT 10
                    """)
                ).mappings()
            ]
    except ProgrammingError:
        pass

    # Pipelines query with safe fallback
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
                            items_loaded,
                            items_processed,
                            rows_inserted,
                            duplicates_skipped,
                            warnings,
                            errors
                        FROM telegram_pipeline_runs
                        ORDER BY
                            pipeline_name,
                            started_at DESC
                    """)
                ).mappings()
            ]
        # If legacy runs logged message count as items_processed (e.g. 454),
        # normalize items_processed to active_channels (e.g. 34) for channel count.
        for p in overview["pipelines"]:
            if not p.get("items_processed") or p.get("items_processed") == p.get("rows_inserted"):
                p["items_processed"] = active_channels

    except ProgrammingError:
        # Fallback pipeline summary when pipeline_runs table is not initialized yet
        overview["pipelines"] = [
            {
                "pipeline_name": "telegram_pipeline",
                "status": "SUCCESS" if overview["executive"]["total_posts"] > 0 else "IDLE",
                "started_at": overview["executive"]["last_collection"],
                "finished_at": overview["executive"]["last_collection"],
                "duration_seconds": 0,
                "items_loaded": overview["executive"]["total_posts"],
                "items_processed": active_channels,
                "rows_inserted": overview["executive"]["total_posts"],
                "duplicates_skipped": 0,
                "warnings": 0,
                "errors": 0,
            }
        ]

    return overview


def get_pipeline_runs():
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
                            created_at
                        FROM telegram_pipeline_runs
                        ORDER BY started_at DESC
                    """)
                ).mappings()
            ]
    except ProgrammingError:
        return []


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("telegram", get_overview)
