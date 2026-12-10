"""
log_pipeline_step.py
=====================
Persists one row per social_media/main.py run into the shaktidb_social
Postgres table `pipeline_process_logs` (already created — see the CREATE
TABLE statement below, issued idempotently by _ensure_table_exists() so a
fresh database is still self-provisioning):

    CREATE TABLE IF NOT EXISTS pipeline_process_logs (
        id                          BIGSERIAL PRIMARY KEY,
        run_id                      VARCHAR(100) NOT NULL UNIQUE,
        platform                    VARCHAR(50) DEFAULT 'all',
        started_at                  TIMESTAMPTZ NOT NULL DEFAULT now(),
        finished_at                 TIMESTAMPTZ,
        total_duration_seconds      INTEGER,
        overall_status              VARCHAR(20) DEFAULT 'RUNNING',
        scraping_started_at         TIMESTAMPTZ,
        scraping_finished_at        TIMESTAMPTZ,
        scraping_duration_seconds   INTEGER,
        scraping_status             VARCHAR(20) DEFAULT 'PENDING',
        scraping_items_collected    INTEGER DEFAULT 0,
        translation_started_at      TIMESTAMPTZ,
        translation_finished_at     TIMESTAMPTZ,
        translation_duration_seconds INTEGER,
        translation_status          VARCHAR(20) DEFAULT 'PENDING',
        translation_items_processed INTEGER DEFAULT 0,
        embedding_started_at        TIMESTAMPTZ,
        embedding_finished_at       TIMESTAMPTZ,
        embedding_duration_seconds  INTEGER,
        embedding_status            VARCHAR(20) DEFAULT 'PENDING',
        embedding_vectors_generated INTEGER DEFAULT 0
    );

Row lifecycle
-------------
PipelineLogger(run_id, platform) INSERTs the row (started_at = now(),
overall_status='RUNNING') as soon as it's constructed. Each stage then has a
start_*()/finish_*() pair:

    logger = PipelineLogger(run_id=run_id, platform="all")

    logger.start_scraping()
    ...
    logger.finish_scraping(status="SUCCESS", items_collected=count_scraped)

    logger.start_translation()
    ...
    logger.finish_translation(status="SUCCESS", items_processed=count_translated)

    logger.start_embedding()
    ...
    logger.finish_embedding(status="SUCCESS", vectors_generated=count_vectors)

finish_embedding() is the last stage in the pipeline, so it ALSO finalizes
the overall row (finished_at, total_duration_seconds, overall_status) — no
separate "logger.finish()" call is needed. overall_status is derived from
the three stage statuses: 'FAILED' if any stage failed, 'PARTIAL_SUCCESS' if
any stage was skipped/missing, else 'SUCCESS'.

Reads DB credentials from backend/.env (DB_HOST/DB_PORT/DB_NAME/DB_USER/
DB_PASSWORD) — the same shaktidb_social credentials backend/database.py
already uses, not a separate .env.

All database writes are best-effort: if Postgres is unreachable, the
failure is printed and swallowed so the pipeline run itself never fails
because of a logging problem.
"""

import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus

from dotenv import load_dotenv
from sqlalchemy import create_engine, text

# ==========================================================
# DATABASE CONFIGURATION — backend/.env (shared shaktidb_social creds)
# ==========================================================
BACKEND_DIR = Path(__file__).resolve().parent
load_dotenv(BACKEND_DIR / ".env")

DB_HOST = os.getenv("DB_HOST") or os.getenv("PGHOST")
DB_PORT = os.getenv("DB_PORT") or os.getenv("PGPORT") or "5432"
DB_NAME = os.getenv("DB_NAME") or os.getenv("PGDATABASE")
DB_USER = os.getenv("DB_USER") or os.getenv("PGUSER")
DB_PASSWORD = os.getenv("DB_PASSWORD") or os.getenv("PGPASSWORD")

_DB_USER_ENC = quote_plus(DB_USER) if DB_USER else DB_USER
_DB_PASSWORD_ENC = quote_plus(DB_PASSWORD) if DB_PASSWORD else DB_PASSWORD

DATABASE_URL = (
    f"postgresql+psycopg2://{_DB_USER_ENC}:{_DB_PASSWORD_ENC}"
    f"@{DB_HOST}:{DB_PORT}/{DB_NAME}"
)

ENGINE = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=3600,
    connect_args={"connect_timeout": 10},
)

VALID_STATUSES = {"RUNNING", "SUCCESS", "PARTIAL_SUCCESS", "FAILED", "SKIPPED", "PENDING"}

# ==========================================================
# TABLE DDL (idempotent — matches the schema documented above exactly)
# ==========================================================
_CREATE_TABLE_SQL = text("""
CREATE TABLE IF NOT EXISTS pipeline_process_logs (
    id                          BIGSERIAL PRIMARY KEY,
    run_id                      VARCHAR(100) NOT NULL UNIQUE,
    platform                    VARCHAR(50) DEFAULT 'all',
    started_at                  TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at                 TIMESTAMPTZ,
    total_duration_seconds      INTEGER,
    overall_status               VARCHAR(20) DEFAULT 'RUNNING',
    scraping_started_at         TIMESTAMPTZ,
    scraping_finished_at        TIMESTAMPTZ,
    scraping_duration_seconds   INTEGER,
    scraping_status             VARCHAR(20) DEFAULT 'PENDING',
    scraping_items_collected    INTEGER DEFAULT 0,
    translation_started_at      TIMESTAMPTZ,
    translation_finished_at     TIMESTAMPTZ,
    translation_duration_seconds INTEGER,
    translation_status          VARCHAR(20) DEFAULT 'PENDING',
    translation_items_processed INTEGER DEFAULT 0,
    embedding_started_at        TIMESTAMPTZ,
    embedding_finished_at       TIMESTAMPTZ,
    embedding_duration_seconds  INTEGER,
    embedding_status            VARCHAR(20) DEFAULT 'PENDING',
    embedding_vectors_generated INTEGER DEFAULT 0
)
""")


class PipelineLogger:
    """One instance per social_media/main.py run. Construct it with a fresh
    run_id right at the top of the run, then drive it through
    start_scraping()/finish_scraping(), start_translation()/
    finish_translation(), start_embedding()/finish_embedding() as each stage
    of the pipeline actually runs.
    """

    def __init__(self, run_id: str, platform: str = "all"):
        self.run_id = run_id
        self.platform = platform

        self.run_started_at = datetime.now(timezone.utc)

        self._scraping_start = None
        self._translation_start = None
        self._embedding_start = None

        self.scraping_status = "PENDING"
        self.translation_status = "PENDING"
        self.embedding_status = "PENDING"

        self._ensure_table_exists()
        self._insert_run()

    # ==========================================================
    # SCRAPING
    # ==========================================================

    def start_scraping(self):
        self._scraping_start = datetime.now(timezone.utc)
        self.scraping_status = "RUNNING"
        self._update({
            "scraping_started_at": self._scraping_start,
            "scraping_status": self.scraping_status,
        })

    def finish_scraping(self, status: str = "SUCCESS", items_collected: int = 0):
        finished_at = datetime.now(timezone.utc)
        duration = self._duration_seconds(self._scraping_start, finished_at)
        self.scraping_status = status
        self._update({
            "scraping_finished_at": finished_at,
            "scraping_duration_seconds": duration,
            "scraping_status": status,
            "scraping_items_collected": items_collected,
        })

    # ==========================================================
    # TRANSLATION
    # ==========================================================

    def start_translation(self):
        self._translation_start = datetime.now(timezone.utc)
        self.translation_status = "RUNNING"
        self._update({
            "translation_started_at": self._translation_start,
            "translation_status": self.translation_status,
        })

    def finish_translation(self, status: str = "SUCCESS", items_processed: int = 0):
        finished_at = datetime.now(timezone.utc)
        duration = self._duration_seconds(self._translation_start, finished_at)
        self.translation_status = status
        self._update({
            "translation_finished_at": finished_at,
            "translation_duration_seconds": duration,
            "translation_status": status,
            "translation_items_processed": items_processed,
        })

    # ==========================================================
    # EMBEDDING
    # ==========================================================

    def start_embedding(self):
        self._embedding_start = datetime.now(timezone.utc)
        self.embedding_status = "RUNNING"
        self._update({
            "embedding_started_at": self._embedding_start,
            "embedding_status": self.embedding_status,
        })

    def finish_embedding(self, status: str = "SUCCESS", vectors_generated: int = 0):
        """Last stage of the pipeline — also finalizes the overall row
        (finished_at / total_duration_seconds / overall_status)."""

        finished_at = datetime.now(timezone.utc)
        duration = self._duration_seconds(self._embedding_start, finished_at)
        self.embedding_status = status
        self._update({
            "embedding_finished_at": finished_at,
            "embedding_duration_seconds": duration,
            "embedding_status": status,
            "embedding_vectors_generated": vectors_generated,
        })

        self._finish_run(finished_at)

    # ==========================================================
    # OVERALL RUN FINALIZATION
    # ==========================================================

    def _finish_run(self, finished_at: datetime):
        stage_statuses = [self.scraping_status, self.translation_status, self.embedding_status]

        if any(s == "FAILED" for s in stage_statuses):
            overall_status = "FAILED"
        elif any(s in ("PENDING", "SKIPPED") for s in stage_statuses):
            overall_status = "PARTIAL_SUCCESS"
        else:
            overall_status = "SUCCESS"

        total_duration = self._duration_seconds(self.run_started_at, finished_at)

        self._update({
            "finished_at": finished_at,
            "total_duration_seconds": total_duration,
            "overall_status": overall_status,
        })

    @staticmethod
    def _duration_seconds(start, end):
        if start is None or end is None:
            return None
        return int((end - start).total_seconds())

    # ==========================================================
    # SAFE DATABASE OPERATIONS
    # ==========================================================

    def _safe_db_operation(self, operation_name, operation):
        try:
            operation()
        except Exception as e:
            print(
                f"[PipelineLogger] {operation_name} failed "
                f"({type(e).__name__}: {e}) — continuing without it."
            )

    def _ensure_table_exists(self):
        def operation():
            with ENGINE.begin() as conn:
                conn.execute(_CREATE_TABLE_SQL)

        self._safe_db_operation("CREATE TABLE IF NOT EXISTS", operation)

    def _insert_run(self):
        sql = text("""
        INSERT INTO pipeline_process_logs (run_id, platform, started_at, overall_status)
        VALUES (:run_id, :platform, :started_at, 'RUNNING')
        ON CONFLICT (run_id) DO NOTHING
        """)

        def operation():
            with ENGINE.begin() as conn:
                conn.execute(sql, {
                    "run_id": self.run_id,
                    "platform": self.platform,
                    "started_at": self.run_started_at,
                })

        self._safe_db_operation("INSERT RUN", operation)

    def _update(self, fields: dict):
        set_clause = ", ".join(f"{col} = :{col}" for col in fields)
        sql = text(f"UPDATE pipeline_process_logs SET {set_clause} WHERE run_id = :run_id")

        params = dict(fields)
        params["run_id"] = self.run_id

        def operation():
            with ENGINE.begin() as conn:
                conn.execute(sql, params)

        self._safe_db_operation("UPDATE RUN", operation)
