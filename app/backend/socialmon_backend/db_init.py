import logging
import os

from sqlalchemy import text

from socialmon_backend.database import engine
from socialmon_backend.services.auth_service import hash_password


logger = logging.getLogger(__name__)


CREATE_USERS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    email VARCHAR(255) NOT NULL UNIQUE,
    name VARCHAR(255) NOT NULL,
    hashed_password VARCHAR(255) NOT NULL,
    role VARCHAR(20) NOT NULL DEFAULT 'user' CHECK (role IN ('admin','user')),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


CREATE_ALERT_EMAILS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS alert_emails (
    id SERIAL PRIMARY KEY,
    email VARCHAR(255) NOT NULL UNIQUE,
    label VARCHAR(255),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


# One row per pipeline-failure `id` (see notification_service.get_pipeline_failures)
# that an alert email has already been sent for — the dedup ledger the poll loop
# checks so the same failure never gets emailed twice.
CREATE_SENT_PIPELINE_ALERTS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS sent_pipeline_alerts (
    id SERIAL PRIMARY KEY,
    failure_id VARCHAR(512) NOT NULL UNIQUE,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


def init_db():
    """
    Idempotently creates this app's own tables (users, alert_emails,
    sent_pipeline_alerts) and seeds a bootstrap admin the first time the
    users table is empty. Safe to call on every app startup.
    """

    with engine.begin() as conn:

        conn.execute(text(CREATE_USERS_TABLE_SQL))

        conn.execute(text(CREATE_ALERT_EMAILS_TABLE_SQL))

        conn.execute(text(CREATE_SENT_PIPELINE_ALERTS_TABLE_SQL))

    _ensure_bootstrap_admin()


def _ensure_bootstrap_admin():

    with engine.begin() as conn:

        user_count = conn.execute(text("SELECT COUNT(*) FROM users")).scalar()

    if user_count:
        return

    email = os.getenv("BOOTSTRAP_ADMIN_EMAIL")
    password = os.getenv("BOOTSTRAP_ADMIN_PASSWORD")
    name = os.getenv("BOOTSTRAP_ADMIN_NAME", "Admin")

    if not email or not password:
        logger.warning(
            "users table is empty but BOOTSTRAP_ADMIN_EMAIL / "
            "BOOTSTRAP_ADMIN_PASSWORD are not set — skipping bootstrap admin "
            "creation. Set both (and optionally BOOTSTRAP_ADMIN_NAME) in the "
            "root .env and restart the app to create the first admin user."
        )
        return

    with engine.begin() as conn:

        conn.execute(
            text("""
                INSERT INTO users (email, name, hashed_password, role, is_active)
                VALUES (:email, :name, :hashed_password, 'admin', TRUE)
            """),
            {
                "email": email,
                "name": name,
                "hashed_password": hash_password(password),
            },
        )

    logger.info("Created bootstrap admin user: %s", email)
