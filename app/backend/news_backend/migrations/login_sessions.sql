-- Login session tracking migration
-- Targets: shaktidb_news (NEWS_PG_* connection), same database as app_users.
-- Idempotent: safe to run multiple times (IF NOT EXISTS, no DROP/TRUNCATE)
--
-- One row per issued access token (identified by its JWT `jti` claim -- see
-- auth/security.py). Rows are never deleted: closed sessions (logged_out_at
-- set) double as the login/logout history feed the live-user dashboard reads
-- via GET /api/auth/sessions/history. "Active right now" is not "token not
-- yet expired" -- see auth/session_store.py's queries, which additionally
-- require last_seen_at to be within AUTH_ACTIVE_WINDOW_SECONDS.

BEGIN;

CREATE TABLE IF NOT EXISTS login_sessions (
    id            BIGSERIAL PRIMARY KEY,
    user_id       BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    jti           TEXT NOT NULL,
    ip_address    TEXT NOT NULL DEFAULT '',
    user_agent    TEXT NOT NULL DEFAULT '',
    login_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    logged_out_at TIMESTAMPTZ,
    expires_at    TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_login_sessions_jti UNIQUE (jti)
);

-- Serves "does this user have any open session" / the concurrency-count
-- query, which both filter on logged_out_at IS NULL first.
CREATE INDEX IF NOT EXISTS login_sessions_user_open
    ON login_sessions(user_id) WHERE logged_out_at IS NULL;

-- Serves the "seen within the active window" freshness filter.
CREATE INDEX IF NOT EXISTS login_sessions_last_seen ON login_sessions(last_seen_at);

-- Serves GET /api/auth/sessions/history (newest first, capped).
CREATE INDEX IF NOT EXISTS login_sessions_login_at ON login_sessions(login_at DESC);

-- Which module/page this session's browser last reported itself on, and
-- when -- see POST /api/auth/sessions/activity. DEFAULT '' (not NULL) so a
-- session that hasn't reported yet (e.g. an older token minted before this
-- feature existed) reads as "nothing reported" rather than a null-handling
-- special case throughout the query layer.
-- ADD COLUMN IF NOT EXISTS rather than part of the CREATE TABLE above,
-- same reasoning as app_users.sql's `email` column: this table already had
-- rows in some deployments by the time this feature was added.
ALTER TABLE login_sessions ADD COLUMN IF NOT EXISTS current_module TEXT NOT NULL DEFAULT '';
ALTER TABLE login_sessions ADD COLUMN IF NOT EXISTS current_path TEXT NOT NULL DEFAULT '';
ALTER TABLE login_sessions ADD COLUMN IF NOT EXISTS module_updated_at TIMESTAMPTZ;

-- One row per navigation -- the history feed "which module they used and
-- navigated" reads, distinct from the two columns above (which only ever
-- hold the *current* module per session). Never deleted, same as
-- login_sessions itself; ON DELETE CASCADE on both FKs so a purged account
-- or an eventually-purged session doesn't strand orphaned rows.
CREATE TABLE IF NOT EXISTS module_activity (
    id         BIGSERIAL PRIMARY KEY,
    session_id BIGINT NOT NULL REFERENCES login_sessions(id) ON DELETE CASCADE,
    user_id    BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    module     TEXT NOT NULL,
    path       TEXT NOT NULL DEFAULT '',
    visited_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Serves GET /api/auth/sessions/module-activity (newest first, capped).
CREATE INDEX IF NOT EXISTS module_activity_visited_at ON module_activity(visited_at DESC);

-- One row per question asked through News Media's or Social Media's embedded
-- chatbot (ChatbotPanel.jsx) -- distinct from module_activity above, which
-- only ever records page navigation, not what a user actually asked the AI
-- once there. `chatbot` is a free-text label ("News Media", "Social Media",
-- whatever module.name resolves to), not an enum, so a new module's chatbot
-- needs no migration to start showing up here. Same ON DELETE CASCADE
-- reasoning as module_activity: a purged account or session shouldn't strand
-- orphaned rows.
CREATE TABLE IF NOT EXISTS chat_activity (
    id         BIGSERIAL PRIMARY KEY,
    session_id BIGINT NOT NULL REFERENCES login_sessions(id) ON DELETE CASCADE,
    user_id    BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    chatbot    TEXT NOT NULL,
    question   TEXT NOT NULL,
    asked_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Serves GET /api/auth/sessions/chat-activity (newest first, capped).
CREATE INDEX IF NOT EXISTS chat_activity_asked_at ON chat_activity(asked_at DESC);

-- Serves the per-chatbot distinct-user/question-count summary query.
CREATE INDEX IF NOT EXISTS chat_activity_chatbot ON chat_activity(chatbot);

-- NULL while the RAG pipeline is still working on this question, set the
-- moment ChatbotPanel.jsx's request settles (success or failure -- "still
-- processing" is what's live, not "got a good answer"). Backs the "N people
-- live on this chatbot right now" count: rows with answered_at IS NULL and a
-- recent asked_at. ADD COLUMN IF NOT EXISTS, same reasoning as the other
-- additive columns in this file.
ALTER TABLE chat_activity ADD COLUMN IF NOT EXISTS answered_at TIMESTAMPTZ;

-- Serves the live-count query's "still open" filter.
CREATE INDEX IF NOT EXISTS chat_activity_unanswered
    ON chat_activity(chatbot) WHERE answered_at IS NULL;

COMMIT;
