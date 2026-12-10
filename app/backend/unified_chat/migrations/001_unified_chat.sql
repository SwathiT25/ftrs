-- Unified chat persistence, additive and isolated from legacy News/Social history.
-- Target: the existing NEWS_PG_* database containing app_users.
-- Manual deployment only: application startup and requests never execute this file.
-- Safe to re-run; no legacy table, data, or permission rows are changed.

BEGIN;

CREATE TABLE IF NOT EXISTS unified_chat_sessions (
    session_id UUID PRIMARY KEY,
    owner_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    next_sequence BIGINT NOT NULL DEFAULT 1 CHECK (next_sequence > 0),
    active_request_id UUID,
    active_claim_token UUID,
    active_claim_version BIGINT,
    active_lease_until TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_unified_chat_session_owner UNIQUE (session_id, owner_id)
);

CREATE INDEX IF NOT EXISTS ix_unified_chat_sessions_owner_updated
    ON unified_chat_sessions(owner_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS unified_chat_turns (
    turn_id UUID PRIMARY KEY,
    session_id UUID NOT NULL,
    owner_id BIGINT NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    sequence_no BIGINT NOT NULL CHECK (sequence_no > 0),
    request_id UUID NOT NULL,
    payload_hash CHAR(64) NOT NULL,
    submitted_query TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('news', 'social', 'hybrid')),
    status TEXT NOT NULL CHECK (status IN ('pending', 'complete', 'partial', 'failed', 'cancelled')),
    claim_token UUID NOT NULL,
    claim_version BIGINT NOT NULL DEFAULT 1 CHECK (claim_version > 0),
    lease_until TIMESTAMPTZ,
    response_json JSONB,
    answer_markdown TEXT NOT NULL DEFAULT '',
    citations_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    coverage_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    timings_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ,
    CONSTRAINT fk_unified_chat_turn_session_owner
        FOREIGN KEY (session_id, owner_id)
        REFERENCES unified_chat_sessions(session_id, owner_id) ON DELETE CASCADE,
    CONSTRAINT uq_unified_chat_turn_owner_request UNIQUE (owner_id, request_id),
    CONSTRAINT uq_unified_chat_turn_session_sequence UNIQUE (session_id, sequence_no)
);

CREATE INDEX IF NOT EXISTS ix_unified_chat_turns_session_status_sequence
    ON unified_chat_turns(session_id, owner_id, status, sequence_no);

CREATE INDEX IF NOT EXISTS ix_unified_chat_turns_pending_lease
    ON unified_chat_turns(owner_id, lease_until) WHERE status = 'pending';

COMMIT;
