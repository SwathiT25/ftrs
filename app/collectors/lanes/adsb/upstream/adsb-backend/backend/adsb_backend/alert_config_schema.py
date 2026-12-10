"""Per-user alert configuration tables (idempotent; run by the API and the ingestor).

Identity is the platform's `app_users` row (shaktidb_news); every table here is keyed by that platform user id.

  alert_subscriptions   one row only where a user differs from the default (default = every rule on). `enabled` is the
                        effective value, `pending_enabled` a change waiting for admin approval.
  alert_channel_prefs   email / SMS switches per user, with a pending request.
  alert_extra_emails    extra addresses a user wants alerts sent to: verified by link, then approved by an admin.
  alert_config_audit    who changed what, for whom.
Custom rules gain an owner and an audience (private = that user only, shared = admin-made, everyone).
"""
STATEMENTS = [
    """CREATE TABLE IF NOT EXISTS flight_tracking_adsb.alert_subscriptions (
         user_id         BIGINT NOT NULL,
         rule_code       TEXT NOT NULL,
         enabled         BOOLEAN NOT NULL DEFAULT TRUE,
         pending_enabled BOOLEAN,
         set_by          TEXT NOT NULL DEFAULT 'user',
         requested_at    TIMESTAMPTZ,
         decided_by      TEXT,
         decided_at      TIMESTAMPTZ,
         updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
         PRIMARY KEY (user_id, rule_code)
       )""",
    """CREATE TABLE IF NOT EXISTS flight_tracking_adsb.alert_channel_prefs (
         user_id       BIGINT PRIMARY KEY,
         email_enabled BOOLEAN,
         sms_enabled   BOOLEAN,
         pending_email BOOLEAN,
         pending_sms   BOOLEAN,
         requested_at  TIMESTAMPTZ,
         decided_by    TEXT,
         decided_at    TIMESTAMPTZ,
         updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
       )""",
    """CREATE TABLE IF NOT EXISTS flight_tracking_adsb.alert_extra_emails (
         id                SERIAL PRIMARY KEY,
         user_id           BIGINT NOT NULL,
         email             TEXT NOT NULL,
         status            TEXT NOT NULL DEFAULT 'pending_verify',   -- pending_verify | pending_approval | approved | rejected | removed
         verify_token_hash TEXT,
         verify_expires    TIMESTAMPTZ,
         verified_at       TIMESTAMPTZ,
         decided_by        TEXT,
         decided_at        TIMESTAMPTZ,
         created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
       )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_alert_extra_emails ON flight_tracking_adsb.alert_extra_emails (user_id, lower(email)) WHERE status <> 'removed'",
    "CREATE INDEX IF NOT EXISTS idx_alert_extra_emails_status ON flight_tracking_adsb.alert_extra_emails (status)",
    """CREATE TABLE IF NOT EXISTS flight_tracking_adsb.alert_config_audit (
         id          BIGSERIAL PRIMARY KEY,
         at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
         actor_id    BIGINT,
         actor_email TEXT,
         user_id     BIGINT,
         action      TEXT NOT NULL,
         detail      JSONB
       )""",
    "CREATE INDEX IF NOT EXISTS idx_alert_config_audit_user ON flight_tracking_adsb.alert_config_audit (user_id, at DESC)",
    # custom rules: owner + audience (existing rows stay shared, i.e. admin-made, for everyone)
    """CREATE TABLE IF NOT EXISTS flight_tracking_adsb.custom_user_rules (
         rule_code VARCHAR(32) PRIMARY KEY, name VARCHAR(128) NOT NULL, category VARCHAR(64) NOT NULL DEFAULT 'Custom Rule',
         anomaly_type VARCHAR(64) NOT NULL DEFAULT 'custom_user_anomaly', severity_level VARCHAR(32) NOT NULL DEFAULT 'high',
         enabled BOOLEAN DEFAULT TRUE, send_email BOOLEAN DEFAULT TRUE, send_notification BOOLEAN DEFAULT TRUE, description TEXT,
         logic_operator VARCHAR(8) DEFAULT 'AND', conditions JSONB NOT NULL DEFAULT '[]'::jsonb, created_by VARCHAR(128) DEFAULT 'admin',
         created_at TIMESTAMPTZ DEFAULT NOW(), last_updated_at TIMESTAMPTZ DEFAULT NOW())""",
    "ALTER TABLE flight_tracking_adsb.custom_user_rules ADD COLUMN IF NOT EXISTS owner_user_id BIGINT",
    "ALTER TABLE flight_tracking_adsb.custom_user_rules ADD COLUMN IF NOT EXISTS owner_email TEXT",
    "ALTER TABLE flight_tracking_adsb.custom_user_rules ADD COLUMN IF NOT EXISTS audience TEXT NOT NULL DEFAULT 'shared'",
    "ALTER TABLE IF EXISTS flight_tracking_adsb.sent_alerts_log ADD COLUMN IF NOT EXISTS platform_user_id BIGINT",
    "ALTER TABLE IF EXISTS flight_tracking_adsb.sent_alerts_log ADD COLUMN IF NOT EXISTS anomaly_id BIGINT",
    # Delivery v2 remembers what it has handled here. It must not depend on flight_anomalies.alert_notified: older deployments sharing this
    # database still run the legacy notifier, which sets that flag first and made v2 skip those alerts.
    """CREATE TABLE IF NOT EXISTS flight_tracking_adsb.alert_delivered (
         anomaly_id   BIGINT PRIMARY KEY,
         delivered_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
       )""",
]


def apply_sync(cur):
    for s in STATEMENTS:
        cur.execute(s)


async def apply_async(conn):
    for s in STATEMENTS:
        await conn.execute(s)
