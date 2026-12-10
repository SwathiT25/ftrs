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

                        COUNT(DISTINCT message_id) AS total_messages,

                        COUNT(DISTINCT channel_id) AS total_channels,

                        COUNT(DISTINCT message_id) AS unique_messages,

                        MAX(scraped_at) AS last_collection

                    FROM whatsapp_posts
                """)
            ).mappings().first()
        )

        overview["recent_messages"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT

                        channel_id AS channel,

                        text,

                        language,

                        scraped_at,

                        posted_at AS created_at_utc,

                        message_id AS url

                    FROM whatsapp_posts

                    ORDER BY scraped_at DESC

                    LIMIT 10
                """)
            ).mappings()
        ]

        overview["top_channels"] = [
            dict(row)
            for row in conn.execute(
                text("""
                    SELECT

                        channel_id AS keyword,

                        COUNT(DISTINCT message_id) AS posts

                    FROM whatsapp_posts

                    GROUP BY channel_id

                    ORDER BY posts DESC

                    LIMIT 10
                """)
            ).mappings()
        ]

    #
    # NOTE: whatsapp_pipeline_runs does not exist on the shared DB yet
    # (same situation LinkedIn/Snapchat were in before their pipeline
    # tables were created by the data team). Isolated in its own
    # connection so a missing-table error here can't abort the
    # transaction the queries above ran in. Swallow the error and
    # return an empty list until the table is created there.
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

                            items_loaded,

                            rows_inserted,

                            warnings,

                            errors

                        FROM whatsapp_pipeline_runs

                        WHERE pipeline_name = 'whatsapp_channel_monitor'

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
    NOTE: whatsapp_pipeline_runs does not exist on the shared DB yet.
    Swallow the missing-table error and return an empty list until it
    is created there (same schema as LinkedIn/Snapchat pipeline runs).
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

                            channels_attempted,

                            channels_succeeded,

                            channels_failed

                        FROM whatsapp_pipeline_runs

                        WHERE pipeline_name = 'whatsapp_channel_monitor'

                        ORDER BY started_at DESC

                    """)

                ).mappings()

            ]

    except ProgrammingError:

        return []


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("whatsapp", get_overview)
