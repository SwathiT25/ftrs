from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from socialmon_backend.database import engine


# Flat list of (platform, pipeline_run_table) pairs. Adding a 4th
# dashboard-integrated platform is a one-line addition here — nothing else
# in this module needs to change.
PIPELINE_RUN_TABLES = [
    ("youtube", "pipeline_runs"),
    ("linkedin", "linkedin_pipeline_runs"),
    ("snapchat", "snapchat_pipeline_runs"),
    ("instagram", "instagram_pipeline_run"),
    ("facebook", "facebook_pipeline_run"),
    ("telegram", "telegram_pipeline_runs"),
    ("whatsapp", "whatsapp_pipeline_runs"),
    ("reddit", "reddit_pipeline_runs"),
    ("pinterest", "pinterest_pipeline_runs"),
    ("twitter", "twitter_pipeline_runs"),
]


def get_pipeline_failures(hours: int = 48) -> list[dict]:
    """
    Returns pipeline runs from the last `hours` hours whose status is not
    SUCCESS/RUNNING, across every platform's pipeline-run table — matching
    the "anything not success/running counts" logic already used by
    statistics_service.py's health summary. Unlike that summary, the raw
    status (e.g. PARTIAL_SUCCESS) is passed through unchanged so the
    frontend can color it distinctly.

    Each per-platform table lookup is wrapped in try/except ProgrammingError,
    mirroring the same graceful-degradation pattern already used in
    youtube_service.py / linkedin_service.py — a given environment may not
    have every platform's pipeline-run table yet, and that must stay a
    non-error.
    """

    since = datetime.now(timezone.utc) - timedelta(hours=hours)

    failures: list[dict] = []

    for platform, table_name in PIPELINE_RUN_TABLES:

        try:

            with engine.begin() as conn:

                rows = conn.execute(
                    text(f"""
                        SELECT
                            pipeline_name,
                            status,
                            started_at,
                            finished_at,
                            status_message
                        FROM {table_name}
                        WHERE UPPER(status) NOT IN ('SUCCESS', 'RUNNING')
                          AND started_at >= :since
                        ORDER BY started_at DESC
                    """),
                    {"since": since},
                ).mappings()

                for row in rows:

                    row = dict(row)

                    # Some platforms' pipeline-run tables store started_at/
                    # finished_at as timezone-naive TIMESTAMP columns, others
                    # as TIMESTAMPTZ — normalize to aware UTC so every
                    # platform's rows can be sorted/compared together below.
                    started_at = row["started_at"]
                    if started_at is not None and started_at.tzinfo is None:
                        started_at = started_at.replace(tzinfo=timezone.utc)

                    finished_at = row["finished_at"]
                    if finished_at is not None and finished_at.tzinfo is None:
                        finished_at = finished_at.replace(tzinfo=timezone.utc)

                    failures.append({
                        "id": f"{platform}:{row['pipeline_name']}:{started_at.isoformat()}",
                        "platform": platform,
                        "pipeline_name": row["pipeline_name"],
                        "status": row["status"],
                        "started_at": started_at,
                        "finished_at": finished_at,
                        "status_message": row["status_message"],
                    })

        except ProgrammingError:

            continue

    failures.sort(key=lambda f: f["started_at"], reverse=True)

    return failures
