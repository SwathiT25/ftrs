from socialmon_backend.models import Platform
from socialmon_backend.database import SessionLocal
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from socialmon_backend.services.pipeline_filters import effective_status_sql


def get_platforms():

    return [

        Platform(
            id="youtube",
            name="YouTube",
            enabled=True
        )

    ]

def get_pipeline_summary():
    """
    TEMPORARY: pipeline_runs does not exist yet on the shakti DB.
    Swallow the missing-table error and return an empty list until
    it is created there (same schema as before, per data team).
    """

    db = SessionLocal()

    try:

        result = db.execute(

            text(f"""

                SELECT DISTINCT ON (pipeline_name)

                    pipeline_name,

                    finished_at AS last_run,

                    {effective_status_sql()} AS status,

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

                WHERE finished_at IS NOT NULL

                ORDER BY pipeline_name, finished_at DESC

            """)

        )

        return [

            dict(row._mapping)

            for row in result

        ]

    except ProgrammingError:

        return []

    finally:

        db.close()


def get_pipeline_runs():
    """
    TEMPORARY: pipeline_runs does not exist yet on the shakti DB.
    Swallow the missing-table error and return an empty list until
    it is created there (same schema as before, per data team).
    """

    db = SessionLocal()

    try:

        result = db.execute(

            text(f"""

                SELECT

                    pipeline_name,

                    started_at,

                    finished_at,

                    duration_seconds,

                    {effective_status_sql()} AS status,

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

                ORDER BY started_at DESC

            """)

        )

        rows = [

            dict(row._mapping)

            for row in result

        ]

        return rows

    except ProgrammingError:

        return []

    finally:

        db.close()