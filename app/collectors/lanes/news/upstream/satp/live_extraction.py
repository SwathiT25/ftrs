import time
import logging
from datetime import date, datetime, time as datetime_time

from audit_trail import log_event

from satp_live import (
    # Database setup
    create_tables,
    get_conn,

    # Checkpoint initialization
    initialize_terrorism_checkpoint,
    initialize_incidents_checkpoint,

    # Historical ingestion
    ingest_updates_range,
    ingest_all_incidents,
    ingest_all_documents,
    ingest_second_sight,
    ingest_assessment_range,
    scrape_militant_groups,

    # Live ingestion
    live_terrorism_updates,
    live_assessments,
    live_second_sight,
    live_incidents,
    live_documents,

    # Constants
    SATP_COUNTRIES,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def table_is_empty(table_name):
    """
    Returns True if the table contains no rows.
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT EXISTS (SELECT 1 FROM {table_name} LIMIT 1);")
            return not cur.fetchone()[0]


def bootstrap_pipeline():
    """
    Run historical ingestion only if the corresponding table is empty.
    """

    logger.info("Running bootstrap checks...")

    # ------------------------------------------------------------------
    # Terrorism Updates
    # ------------------------------------------------------------------
    if table_is_empty("satp_terrorism_updates"):
        logger.info("Running historical terrorism updates...")
        ingest_updates_range(
            date(2000, 1, 1),
            date.today(),
        )

    # ------------------------------------------------------------------
    # Incidents
    # ------------------------------------------------------------------
    if table_is_empty("satp_incidents"):
        logger.info("Running historical incidents...")
        ingest_all_incidents()

    # ------------------------------------------------------------------
    # Documents
    # ------------------------------------------------------------------
    if table_is_empty("satp_documents"):
        logger.info("Running historical documents...")
        ingest_all_documents()

    # ------------------------------------------------------------------
    # Second Sight
    # ------------------------------------------------------------------
    if table_is_empty("satp_second_sight_articles"):
        logger.info("Running historical Second Sight...")
        ingest_second_sight()

    # ------------------------------------------------------------------
    # Assessments
    # ------------------------------------------------------------------
    if table_is_empty("satp_assessment"):
        logger.info("Running historical assessments...")

        current_year = date.today().year

        for country in SATP_COUNTRIES:
            ingest_assessment_range(
                country,
                2000,
                current_year,
            )

    # ------------------------------------------------------------------
    # Militant Groups
    # ------------------------------------------------------------------
    if table_is_empty("satp_militant_groups"):
        logger.info("Running historical militant groups...")

        for country in SATP_COUNTRIES:
            scrape_militant_groups(country)

    # ------------------------------------------------------------------
    # Scheduler checkpoints
    # ------------------------------------------------------------------
    logger.info("Initializing scheduler checkpoints...")

    initialize_terrorism_checkpoint()
    initialize_incidents_checkpoint()

    logger.info("Bootstrap completed.")


def run_daily_jobs():
    """
    Execute all daily SATP extraction jobs in sequence:
    1. Terrorism Updates (satp_terrorism_updates)
    2. Incidents (satp_incidents)
    3. Second Sight (satp_second_sight_articles)
    4. Assessments (satp_assessment)
    5. Documents (satp_documents)
    """
    logger.info("Running daily extraction...")
    live_terrorism_updates()
    live_incidents()
    live_second_sight()
    live_assessments()
    live_documents()


def run_scheduler(once: bool = False):
    """
    Main live scheduler.
    Executes all SATP extractions once daily.
    """
    if once:
        logger.info("Running single extraction...")
        run_daily_jobs()
        logger.info("Single execution completed (--once).")
        return

    run_time = datetime_time(hour=6, minute=0)
    # 08/12/2026: the run used to fire only inside 06:00-06:05, so a scheduler (container) that was down or busy at 06:00 skipped
    # the whole day and nothing recorded it. It now fires at any time after 06:00 while today is not done, with a one-hour
    # backoff after a failed attempt so a broken site is not hammered every minute.
    retry_after_failure_s = 3600
    last_failed_at = None
    completed_date = None
    last_heartbeat_hour = None

    while True:
        try:
            now = datetime.now()
            today = now.date()

            heartbeat_hour = now.replace(minute=0, second=0, microsecond=0)
            if heartbeat_hour != last_heartbeat_hour:
                log_event(
                    -1,
                    "SATP",
                    "scheduler",
                    "INFO",
                    f"Scheduler alive — next check for daily extraction at 06:00 IST",
                )
                last_heartbeat_hour = heartbeat_hour

            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT last_processed_date FROM satp_scheduler_state WHERE job_name = %s",
                        ("daily_full_extraction",),
                    )
                    row = cur.fetchone()
                    completed_date = row[0] if row else None

            backoff_ok = last_failed_at is None or (now - last_failed_at).total_seconds() >= retry_after_failure_s
            if now.time() >= run_time and completed_date != today and backoff_ok:
                logger.info("Daily extraction starting (due since 06:00)...")
                try:
                    run_daily_jobs()
                except Exception as run_err:
                    last_failed_at = now
                    log_event(-1, "SATP", "scheduler", "ERROR",
                              f"daily extraction failed ({type(run_err).__name__}: {run_err}); retry in {retry_after_failure_s // 60} min")
                    raise
                with get_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO satp_scheduler_state
                                (job_name, last_processed_date, updated_at)
                            VALUES (%s, %s, NOW())
                            ON CONFLICT (job_name) DO UPDATE SET
                                last_processed_date = EXCLUDED.last_processed_date,
                                updated_at = NOW()
                            """,
                            ("daily_full_extraction", today),
                        )
                logger.info("Today's daily extraction completed.")

        except Exception:
            logger.exception("Live extraction failed.")

        time.sleep(60)


if __name__ == "__main__":
    import sys
    once_mode = "--once" in sys.argv
    create_tables()
    run_scheduler(once=once_mode)
