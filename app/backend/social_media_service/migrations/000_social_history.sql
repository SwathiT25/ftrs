-- Social conversation-history migration (Review 003 revision)
-- Targets: shaktidb_social
-- Idempotent: safe to run multiple times (IF NOT EXISTS, no DROP/TRUNCATE)
-- All sessions, turns (one row per logical request), outcomes, and notable_quotes
-- persist across restarts.  Only successful turns with assistant answers are
-- included in model context.
--
-- schema-design rationale:
--   - social_turns is ONE ROW PER LOGICAL REQUEST (not user/assistant per row).
--     user_message and assistant_message are columns on that single row.
--   - This makes turn_id part of a composite PK; child tables use composite
--     FK (session_id, turn_id) -> social_turns(session_id, turn_id).
--   - sequence is monotonic per session and stored on the same row so
--     record_turn allocates it once.

BEGIN;

-- Session metadata
CREATE TABLE IF NOT EXISTS social_sessions (
    session_id  TEXT PRIMARY KEY,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One row per logical request turn.  user_message is always set;
-- assistant_message is NULL on failure.  outcome columns track whether the
-- pipeline run succeeded.  PRIMARY KEY (session_id, turn_id) makes this the
-- authoritative parent for FK references.
CREATE TABLE IF NOT EXISTS social_turns (
    turn_id           TEXT NOT NULL,
    session_id        TEXT NOT NULL,
    sequence          BIGINT NOT NULL,          -- monotonic per session
    user_message      TEXT NOT NULL,
    assistant_message TEXT,                     -- NULL on failure
    success           BOOLEAN NOT NULL DEFAULT false,
    failed_stage      TEXT,                     -- which pipeline stage failed
    error_text        TEXT,                     -- user-safe error text
    error_id          TEXT,                     -- correlates to server log
    run_stats         JSONB,                    -- full debug blob (only when debug=True)
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, turn_id),
    UNIQUE (session_id, sequence),
    CONSTRAINT fk_social_turns_session
        FOREIGN KEY (session_id)
        REFERENCES social_sessions(session_id)
        ON DELETE CASCADE
);

-- Per-turn request outcome metadata (for audit / debugging).
-- FK references the logical request turn's turn_id in social_turns.
-- Stored for *every* request, including failures.
CREATE TABLE IF NOT EXISTS social_turn_outcomes (
    id              BIGSERIAL PRIMARY KEY,
    session_id      TEXT NOT NULL,
    turn_id         TEXT NOT NULL,
    success         BOOLEAN NOT NULL,
    answer          TEXT,
    error           TEXT,
    error_id        TEXT,
    elapsed_seconds NUMERIC,
    stage           TEXT,
    run_stats       JSONB,
    volume_trend    JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_social_outcomes_session
        FOREIGN KEY (session_id)
        REFERENCES social_sessions(session_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_social_outcomes_turn
        FOREIGN KEY (session_id, turn_id)
        REFERENCES social_turns(session_id, turn_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS social_turn_outcomes_session ON social_turn_outcomes(session_id);

-- Response-level citations (flat list from the response, per-turn).
CREATE TABLE IF NOT EXISTS social_citations (
    id              BIGSERIAL PRIMARY KEY,
    session_id      TEXT NOT NULL,
    turn_id         TEXT NOT NULL,
    citation_id     TEXT NOT NULL,
    url             TEXT,
    title           TEXT,
    snippet         TEXT,
    platform        TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_social_citations_session
        FOREIGN KEY (session_id)
        REFERENCES social_sessions(session_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_social_citations_turn
        FOREIGN KEY (session_id, turn_id)
        REFERENCES social_turns(session_id, turn_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS social_citations_turn ON social_citations(session_id, turn_id);

-- Response-level notable quotes.
CREATE TABLE IF NOT EXISTS social_notable_quotes (
    id              BIGSERIAL PRIMARY KEY,
    session_id      TEXT NOT NULL,
    turn_id         TEXT NOT NULL,
    quote           TEXT NOT NULL,
    reason          TEXT,
    platform        TEXT,
    author          TEXT,
    url             TEXT,
    timestamp       TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_social_quotes_session
        FOREIGN KEY (session_id)
        REFERENCES social_sessions(session_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_social_quotes_turn
        FOREIGN KEY (session_id, turn_id)
        REFERENCES social_turns(session_id, turn_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS social_notable_quotes_turn ON social_notable_quotes(session_id, turn_id);

-- Useful indexes on social_turns
CREATE INDEX IF NOT EXISTS social_turns_session_seq ON social_turns(session_id, sequence);
CREATE INDEX IF NOT EXISTS social_turns_session_ok   ON social_turns(session_id, success);

COMMIT;