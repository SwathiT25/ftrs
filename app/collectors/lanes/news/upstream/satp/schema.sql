-- ============================================================================
-- Audit Trail Schema — shared by GDELT, SATP, and the 60-site Website Scraper
-- ============================================================================
-- Run this once against your Postgres database (the same one your scrapers
-- already write into). These 3 tables are what the monitoring UI will read.

-- ----------------------------------------------------------------------------
-- 1. pipeline_runs
--    One row per execution of a named "pipeline" (e.g. SATP's "incidents" job,
--    or GDELT's daily load, or the website scraper's nightly crawl).
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id          BIGSERIAL PRIMARY KEY,
    pipeline_source VARCHAR(30)  NOT NULL,   -- 'GDELT' | 'SATP' | 'WEBSITE_SCRAPER'
    pipeline_name   VARCHAR(100) NOT NULL,   -- e.g. 'terrorism_updates', 'incidents'
    status          VARCHAR(20)  NOT NULL DEFAULT 'RUNNING', -- RUNNING | SUCCESS | FAILED | PARTIAL
    started_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    finished_at     TIMESTAMPTZ,
    rows_collected  INTEGER      DEFAULT 0,
    error_message   TEXT
);

CREATE INDEX IF NOT EXISTS idx_pipeline_runs_source ON pipeline_runs (pipeline_source);
CREATE INDEX IF NOT EXISTS idx_pipeline_runs_started ON pipeline_runs (started_at DESC);

-- ----------------------------------------------------------------------------
-- 2. pipeline_logs
--    Line-by-line events during a run. Linked to pipeline_runs via run_id.
--    This feeds the "Logs" page (like YouTube's INFO/ERROR cards).
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pipeline_logs (
    log_id          BIGSERIAL PRIMARY KEY,
    run_id          BIGINT REFERENCES pipeline_runs(run_id) ON DELETE CASCADE,
    pipeline_source VARCHAR(30)  NOT NULL,
    pipeline_name   VARCHAR(100) NOT NULL,
    level           VARCHAR(10)  NOT NULL DEFAULT 'INFO',  -- INFO | WARNING | ERROR
    message         TEXT         NOT NULL,
    logged_at       TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_pipeline_logs_run ON pipeline_logs (run_id);
CREATE INDEX IF NOT EXISTS idx_pipeline_logs_source ON pipeline_logs (pipeline_source);
CREATE INDEX IF NOT EXISTS idx_pipeline_logs_time ON pipeline_logs (logged_at DESC);

-- ----------------------------------------------------------------------------
-- 3. pipeline_keywords
--    User-managed keyword list per pipeline (Keywords tab). Only the
--    Website Scraper actually matches content against these right now;
--    GDELT/SATP just store the list for later use.
-- ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pipeline_keywords (
    keyword_id      BIGSERIAL PRIMARY KEY,
    pipeline_source VARCHAR(30) NOT NULL,   -- 'GDELT' | 'SATP' | 'WEBSITE_SCRAPER'
    keyword         TEXT        NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (pipeline_source, keyword)
);