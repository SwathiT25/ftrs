-- News conversation-history migration (Review 003 revision)
-- Targets: shaktidb_news
-- Idempotent: safe to run multiple times (IF NOT EXISTS, no DROP/TRUNCATE)
-- Persists: sessions, full turn capsules, per-turn citations, request outcomes.
-- Every request (success or failure) produces a logical turn with an outcome.
-- Only successful turns with answers are included in model context.

BEGIN;

-- Session metadata
CREATE TABLE IF NOT EXISTS news_sessions (
    session_id  TEXT PRIMARY KEY,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Full conversation turns: one row per logical request turn.
-- PRIMARY KEY (session_id, turn_id) is the authoritative FK target for
-- outcomes and citations; child tables use composite FK
-- (session_id, turn_id) -> news_turns(session_id, turn_id).  source_refs uses JSONB instead of TEXT[] so
-- dictionary values persist without JSON-round-tripping.
CREATE TABLE IF NOT EXISTS news_turns (
    turn_id                     TEXT NOT NULL,
    session_id                  TEXT NOT NULL,
    sequence                    BIGINT NOT NULL,
    submitted_query             TEXT NOT NULL,
    resolved_query              TEXT NOT NULL,
    as_of                       TEXT DEFAULT '',
    topic                       TEXT DEFAULT '',
    entities                    TEXT[] DEFAULT '{}',
    query_intent                TEXT[] DEFAULT '{}',
    dimensions                  TEXT[] DEFAULT '{}',
    answer_outline              TEXT[] DEFAULT '{}',
    follow_up_hooks             TEXT[] DEFAULT '{}',
    source_refs_conversation_reference_only JSONB NOT NULL DEFAULT '[]'::jsonb,
    answer_markdown             TEXT,               -- NULL on failure
    ok                          BOOLEAN NOT NULL DEFAULT false,
    failed_stage                TEXT,               -- which stage failed
    error_text                  TEXT,               -- user-safe error text
    error_id                    TEXT,               -- correlates to server log
    elapsed_ms                  NUMERIC,
    created_at                  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (session_id, turn_id),
    CONSTRAINT uq_news_turns_session_seq UNIQUE (session_id, sequence),
    CONSTRAINT fk_news_turns_session
        FOREIGN KEY (session_id)
        REFERENCES news_sessions(session_id)
        ON DELETE CASCADE
);

-- Per-turn citations (separate table, survives restarts).
CREATE TABLE IF NOT EXISTS news_citations (
    id              BIGSERIAL PRIMARY KEY,
    session_id      TEXT NOT NULL,
    turn_id         TEXT NOT NULL,
    citation_id     TEXT NOT NULL,
    url             TEXT,
    title           TEXT,
    snippet         TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_news_citations_session
        FOREIGN KEY (session_id)
        REFERENCES news_sessions(session_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_news_citations_turn
        FOREIGN KEY (session_id, turn_id)
        REFERENCES news_turns(session_id, turn_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS news_citations_turn ON news_citations(session_id, turn_id);

-- Audit of every request outcome (success + failure).
CREATE TABLE IF NOT EXISTS news_turn_outcomes (
    id              BIGSERIAL PRIMARY KEY,
    session_id      TEXT NOT NULL,
    turn_id         TEXT NOT NULL,
    success         BOOLEAN NOT NULL,
    answer          TEXT,
    error           TEXT,
    error_id        TEXT,
    elapsed_ms      NUMERIC,
    failed_stage    TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_news_outcomes_session
        FOREIGN KEY (session_id)
        REFERENCES news_sessions(session_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_news_outcomes_turn
        FOREIGN KEY (session_id, turn_id)
        REFERENCES news_turns(session_id, turn_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS news_turn_outcomes_session ON news_turn_outcomes(session_id);

-- Useful indexes
CREATE INDEX IF NOT EXISTS news_turns_session_seq ON news_turns(session_id, sequence);
CREATE INDEX IF NOT EXISTS news_turns_session_ok  ON news_turns(session_id, ok);

COMMIT;