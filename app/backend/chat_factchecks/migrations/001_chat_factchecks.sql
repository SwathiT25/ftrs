-- Fact-check cards saved under chat answers (Fake News & Propaganda "Apply fact-check" switch).
-- Applied automatically on first use by chat_factchecks/store.py (idempotent); running it by hand is also safe.
-- Lives in the database that holds app_users and the chat history tables.
CREATE TABLE IF NOT EXISTS chat_factchecks (
    owner_id    BIGINT      NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    session_id  TEXT        NOT NULL,
    answer_key  TEXT        NOT NULL,
    data        JSONB       NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, session_id, answer_key)
);
CREATE INDEX IF NOT EXISTS ix_chat_factchecks_owner_session
    ON chat_factchecks (owner_id, session_id);
