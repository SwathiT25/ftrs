from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from socialmon_backend.database import engine


def get_overview():
    """
    TEMPORARY: pipeline_runs does not exist yet on the shakti DB.
    Swallow the missing-table error and return an empty list until
    it is created there (same schema as before, per data team).
    """

    sql = text("""
        SELECT DISTINCT ON (pipeline_name)

            pipeline_name,

            finished_at AS last_run,

            status,

            duration_seconds,

            items_loaded,

            items_processed,

            rows_collected,

            rows_inserted,

            duplicates_skipped,

            video_metadata_upserted,

            warnings,

            errors,

            status_message

        FROM pipeline_runs

        ORDER BY
            pipeline_name,
            started_at DESC
    """)

    try:

        with engine.begin() as conn:

            result = conn.execute(sql)

            return [

                dict(row._mapping)

                for row in result

            ]

    except ProgrammingError:

        return []


# Cached for a few minutes and refreshed in the background: the overview recounts the whole table (utils/overview_cache.py).
from socialmon_backend.utils.overview_cache import cache_overview  # noqa: E402
get_overview = cache_overview("youtube", get_overview)
