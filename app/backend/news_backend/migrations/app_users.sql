-- Application user accounts + roles migration
-- Targets: shaktidb_news (NEWS_PG_* connection); does NOT touch fortress_ntxx_db
-- Idempotent: safe to run multiple times (IF NOT EXISTS, no DROP/TRUNCATE)
--
-- Exactly two roles exist: 'admin' (full access, including user management)
-- and 'user' (everything except user management). The CHECK constraint is the
-- database-level guarantee; auth/user_store.py validates the same set in
-- Python first so the error text is presentable to an operator.
--
-- Usernames are stored already stripped and lower-cased by UserStore, so the
-- plain UNIQUE constraint is genuinely case-insensitive without needing a
-- functional index. Every read path lower-cases its lookup key to match.
--
-- password_hash holds a PBKDF2-HMAC-SHA256 digest in the format
-- 'pbkdf2_sha256$<iterations>$<salt_hex>$<dk_hex>' (see auth/security.py).
-- There is deliberately no plaintext password column.

BEGIN;

CREATE TABLE IF NOT EXISTS app_users (
    id             BIGSERIAL PRIMARY KEY,
    username       TEXT NOT NULL,
    full_name      TEXT NOT NULL DEFAULT '',
    password_hash  TEXT NOT NULL,
    role           TEXT NOT NULL DEFAULT 'user',
    is_active      BOOLEAN NOT NULL DEFAULT true,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_app_users_username UNIQUE (username),
    CONSTRAINT ck_app_users_role CHECK (role IN ('admin', 'user'))
);

-- Serves the "is there still an active admin?" guard that blocks an admin from
-- demoting, disabling or deleting the last one and locking everybody out.
CREATE INDEX IF NOT EXISTS app_users_role_active ON app_users(role, is_active);

-- Added after the table already had rows in some deployments, hence
-- ADD COLUMN IF NOT EXISTS rather than being part of the CREATE TABLE above.
-- DEFAULT '' so existing accounts read back as "no email on file" instead of
-- failing the migration. Optional at the application layer -- user_store.py
-- does not require it -- but it is what a future feature (e.g. emailing an
-- admin about new feedback) reads to find an address to send to.
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS email TEXT NOT NULL DEFAULT '';

-- Forgot-password codes. otp_hash is a PBKDF2 hash (auth/security.py's
-- hash_password/verify_password, the same primitive password_hash above
-- uses) -- there is deliberately no plaintext code column, same reasoning
-- as passwords. attempts caps brute-forcing a 6-digit code before expiry;
-- used_at makes each code one-time. ON DELETE CASCADE so deleting a user
-- doesn't strand rows referencing it.
CREATE TABLE IF NOT EXISTS password_reset_otps (
    id          BIGSERIAL PRIMARY KEY,
    user_id     BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    otp_hash    TEXT NOT NULL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    expires_at  TIMESTAMPTZ NOT NULL,
    used_at     TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Serves both the "find this user's newest live code" lookup in
-- verify_and_consume_password_reset_otp and the resend-cooldown check in
-- create_password_reset_otp.
CREATE INDEX IF NOT EXISTS password_reset_otps_user_created
    ON password_reset_otps(user_id, created_at DESC);

COMMIT;
