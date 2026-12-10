-- T57: session evidence reuse -- durable audit/reuse schema (source doc §14.1).
-- Targets: shaktidb_news
-- Idempotent: safe to run multiple times (IF NOT EXISTS, no DROP/TRUNCATE).
--
-- NOT part of the automatic startup migration path. news_backend/services/
-- session_store.py only ever reads news_history.sql (see its _SCHEMA_PATH
-- constant) -- this file is a separate, unapplied artifact until Keshav
-- explicitly approves running it against the live shaktidb_news database,
-- same class of action as T44's stage_metrics live migration. The offline
-- reuse implementation (rag_pipeline_updated/session_evidence.py) does not
-- require this table to exist: RAG_SESSION_EVIDENCE_REUSE_ENABLED defaults
-- to False, and even when enabled, a missing table fails open to a null
-- store (never breaks a turn -- see session_evidence.py's
-- PostgresSessionEvidenceStore docstring).

BEGIN;

CREATE TABLE IF NOT EXISTS news_session_evidence (
    session_id          TEXT NOT NULL,
    topic_key           TEXT NOT NULL,
    evidence_version     INTEGER NOT NULL DEFAULT 1,
    resolved_topic       TEXT NOT NULL,
    doc_ids              TEXT[] NOT NULL DEFAULT '{}',
    covered_dimensions   TEXT[] NOT NULL DEFAULT '{}',
    evidence_summary     JSONB NOT NULL DEFAULT '{}'::jsonb,
    fingerprint           TEXT NOT NULL DEFAULT '',
    retrieved_at          TIMESTAMPTZ NOT NULL,
    expires_at            TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (session_id, topic_key),
    CONSTRAINT fk_news_session_evidence_session
        FOREIGN KEY (session_id)
        REFERENCES news_sessions(session_id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS news_session_evidence_expires
    ON news_session_evidence(expires_at);

COMMIT;
