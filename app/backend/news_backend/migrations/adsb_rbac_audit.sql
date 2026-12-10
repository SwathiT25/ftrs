-- Module-level RBAC, per-user change requests, login/activity audit, and the
-- app_users.phone column -- all added together for the ADS-B / Social
-- Monitoring / User Management / User Profile module integration.
-- Target: shaktidb_news (NEWS_PG_* connection), same database as app_users.sql.
-- Idempotent: safe to run multiple times (IF NOT EXISTS, no DROP/TRUNCATE).
--
-- Runs after app_users.sql (FK-references app_users.id everywhere below).
--
-- Previously the phone column and the two CHECK constraints below were
-- applied at process startup from inline DDL in user_store.ensure_user_schema()
-- rather than from a tracked migration, and that inline code widened
-- ck_user_request_status to allow 'disabled'/'stopped' beyond what an earlier
-- version of this file declared -- the migration and the runtime schema had
-- drifted. Both are consolidated here as the single source of truth.

BEGIN;

-- Added after app_users already had rows in some deployments, same reasoning
-- as email in app_users.sql. A contact/notification field, not a login
-- credential.
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS phone TEXT NOT NULL DEFAULT '';

-- 1. Module access permissions per user. A user with no row for a given
-- module_key is allowed by default (see UserStore.get_user_allowed_modules) --
-- this table only records exceptions/approvals, not a full allowlist.
CREATE TABLE IF NOT EXISTS user_module_permissions (
    id             BIGSERIAL PRIMARY KEY,
    user_id        BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    module_key     TEXT NOT NULL,
    is_enabled     BOOLEAN NOT NULL DEFAULT true,
    status         TEXT NOT NULL DEFAULT 'approved',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_user_module UNIQUE (user_id, module_key),
    CONSTRAINT ck_module_permission_status CHECK (status IN ('approved', 'pending_enable', 'pending_disable'))
);

CREATE INDEX IF NOT EXISTS idx_user_module_permissions_user ON user_module_permissions(user_id);

-- 2. Self-service requests awaiting admin approval: profile edits, module
-- access, and ADS-B alert subscriptions. status additionally allows
-- 'disabled'/'stopped' beyond the usual pending/approved/rejected set --
-- UserStore.toggle_change_request_alerts() moves an approved adsb_alerts
-- request to 'disabled' when an admin turns its alerts back off, rather than
-- deleting the request row and losing the approval history.
CREATE TABLE IF NOT EXISTS user_change_requests (
    id             BIGSERIAL PRIMARY KEY,
    user_id        BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    request_type   TEXT NOT NULL,
    payload        JSONB NOT NULL DEFAULT '{}'::jsonb,
    status         TEXT NOT NULL DEFAULT 'pending',
    admin_notes    TEXT NOT NULL DEFAULT '',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_user_request_type CHECK (request_type IN ('profile_update', 'module_access', 'adsb_alerts')),
    CONSTRAINT ck_user_request_status CHECK (status IN ('pending', 'approved', 'rejected', 'disabled', 'stopped'))
);

CREATE INDEX IF NOT EXISTS idx_user_change_requests_status ON user_change_requests(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_user_change_requests_user ON user_change_requests(user_id);

-- 3. Login/logout audit trail, one row per session. logout_at/
-- session_duration_seconds are filled in by record_logout() and stay NULL for
-- a session that never explicitly logged out (token just expired).
CREATE TABLE IF NOT EXISTS user_login_logs (
    id                       BIGSERIAL PRIMARY KEY,
    user_id                  BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    username                 TEXT NOT NULL,
    login_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    logout_at                TIMESTAMPTZ,
    session_duration_seconds INTEGER,
    ip_address               TEXT NOT NULL DEFAULT '',
    user_agent               TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_user_login_logs_user ON user_login_logs(user_id, login_at DESC);
CREATE INDEX IF NOT EXISTS idx_user_login_logs_login ON user_login_logs(login_at DESC);

-- 4. Per-module kill switch, admin-controlled, independent of any one user's
-- permissions row. UserStore.get_user_allowed_modules() intersects this with
-- a user's own permissions, so disabling a module here hides it for everyone
-- including admins.
CREATE TABLE IF NOT EXISTS global_module_settings (
    module_key  TEXT PRIMARY KEY,
    is_enabled  BOOLEAN NOT NULL DEFAULT true,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMIT;
