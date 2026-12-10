-- Feedback email routing, delivery logs, audit trail, and recoverable deletes.
-- Targets shaktidb_news and is safe to run repeatedly.

BEGIN;

ALTER TABLE feedback_items
    ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS deleted_by_id BIGINT REFERENCES app_users(id) ON DELETE SET NULL;

CREATE TABLE IF NOT EXISTS feedback_email_settings (
    id              SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    enabled         BOOLEAN NOT NULL DEFAULT true,
    smtp_host       TEXT NOT NULL DEFAULT 'smtp.office365.com',
    smtp_port       INTEGER NOT NULL DEFAULT 587 CHECK (smtp_port BETWEEN 1 AND 65535),
    smtp_username   TEXT NOT NULL DEFAULT 'fortress_feedback@iitmpravartak.net',
    smtp_password_encrypted BYTEA,
    from_email      TEXT NOT NULL DEFAULT 'fortress_feedback@iitmpravartak.net',
    use_tls         BOOLEAN NOT NULL DEFAULT true,
    updated_by_id   BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO feedback_email_settings (id) VALUES (1)
ON CONFLICT (id) DO NOTHING;

ALTER TABLE feedback_email_settings
    ADD COLUMN IF NOT EXISTS smtp_password_encrypted BYTEA;

CREATE TABLE IF NOT EXISTS feedback_email_routes (
    module_id           BIGINT PRIMARY KEY REFERENCES feedback_modules(id) ON DELETE CASCADE,
    lead_user_id        BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    to_emails           TEXT[] NOT NULL DEFAULT '{}',
    cc_emails           TEXT[] NOT NULL DEFAULT '{}',
    notify_on_new       BOOLEAN NOT NULL DEFAULT true,
    notify_on_status    BOOLEAN NOT NULL DEFAULT true,
    enabled             BOOLEAN NOT NULL DEFAULT true,
    updated_by_id       BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS feedback_email_log (
    id              BIGSERIAL PRIMARY KEY,
    trigger_type    TEXT NOT NULL,
    module_id       BIGINT REFERENCES feedback_modules(id) ON DELETE SET NULL,
    item_id         BIGINT,
    subject         TEXT NOT NULL,
    to_emails       TEXT[] NOT NULL DEFAULT '{}',
    cc_emails       TEXT[] NOT NULL DEFAULT '{}',
    delivery_status TEXT NOT NULL,
    error_message   TEXT,
    triggered_by_id BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at         TIMESTAMPTZ,
    CONSTRAINT ck_feedback_email_delivery_status
        CHECK (delivery_status IN ('sent', 'failed', 'skipped'))
);

CREATE TABLE IF NOT EXISTS feedback_audit_log (
    id              BIGSERIAL PRIMARY KEY,
    actor_user_id   BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    actor_username  TEXT,
    action          TEXT NOT NULL,
    entity_type     TEXT NOT NULL,
    entity_id       BIGINT,
    module_id       BIGINT REFERENCES feedback_modules(id) ON DELETE SET NULL,
    details         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS feedback_items_deleted_at ON feedback_items(deleted_at);
CREATE INDEX IF NOT EXISTS feedback_email_log_created_at ON feedback_email_log(created_at DESC);
CREATE INDEX IF NOT EXISTS feedback_email_log_module ON feedback_email_log(module_id);
CREATE INDEX IF NOT EXISTS feedback_email_log_status ON feedback_email_log(delivery_status);
CREATE INDEX IF NOT EXISTS feedback_audit_log_created_at ON feedback_audit_log(created_at DESC);
CREATE INDEX IF NOT EXISTS feedback_audit_log_action ON feedback_audit_log(action);
CREATE INDEX IF NOT EXISTS feedback_audit_log_module ON feedback_audit_log(module_id);
CREATE INDEX IF NOT EXISTS feedback_audit_log_entity ON feedback_audit_log(entity_type, entity_id);
CREATE INDEX IF NOT EXISTS feedback_email_log_item ON feedback_email_log(item_id);

ALTER TABLE feedback_email_routes
    ADD COLUMN IF NOT EXISTS lead_name TEXT NOT NULL DEFAULT '';

-- Existing routes named their lead from the linked account. Keep that name
-- so Manage Feedback can offer it, and only fill a blank so a later edit wins.
UPDATE feedback_email_routes r
SET lead_name = COALESCE(NULLIF(btrim(u.full_name), ''), NULLIF(btrim(u.username), ''), '')
FROM app_users u
WHERE r.lead_user_id = u.id
  AND btrim(COALESCE(r.lead_name, '')) = '';

COMMIT;
