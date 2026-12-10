-- Persistent Daily News Alert Session system.
-- Targets: shaktidb_news (NEWS_PG_* connection), same database as app_users -- so
-- alert_sessions.created_by can be a real FK, unlike the S2 Grid alert system's alerts.users
-- (a cross-database mirror, since gdelt and shaktidb_news are separate servers/databases).
-- Idempotent: safe to run multiple times (IF NOT EXISTS, no DROP/TRUNCATE).
--
-- Flat public-schema tables with a descriptive prefix, matching this database's own convention
-- (login_sessions, module_activity -- not a custom Postgres schema namespace like the S2 Grid
-- alerts system's `alerts.*`).

BEGIN;

-- ---------------------------------------------------------------------------------------------
-- Taxonomy: Level 1 Domain -> Level 2 Category -> Level 3 Topic. Loaded from
-- backend/summarizer_backend/data/taxonomy/terrorism_militancy_taxonomy.md by
-- services/taxonomy_store.py -- never hardcoded in application logic (see that module).
-- ---------------------------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS taxonomy_domains (
    code       TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS taxonomy_categories (
    code        TEXT PRIMARY KEY,
    domain_code TEXT NOT NULL REFERENCES taxonomy_domains(code) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS taxonomy_categories_domain ON taxonomy_categories(domain_code);

-- keywords: auto-derived from this topic's own name + description when the taxonomy MD is
-- loaded (tokenized), and editable later without any code change -- this is what turns
-- "a session selected this topic code" into an actual search query (see alert_session_runner.py
-- -- there is no article-level topic classifier anywhere in this codebase, so a topic's own
-- keyword set IS how it participates in retrieval).
CREATE TABLE IF NOT EXISTS taxonomy_topics (
    code          TEXT PRIMARY KEY,
    category_code TEXT NOT NULL REFERENCES taxonomy_categories(code) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    keywords      TEXT[] NOT NULL DEFAULT '{}',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS taxonomy_topics_category ON taxonomy_topics(category_code);

-- ---------------------------------------------------------------------------------------------
-- Alert sessions.
-- ---------------------------------------------------------------------------------------------

-- interval_hours is one of exactly 4 presets (6/8/12/24 -> 4x/3x/2x/1x per day), each dividing
-- 24 evenly, so the daily grid is always uniform -- see alert_session_runner.py's
-- _grid_boundary_at_or_before. Windows are always anchored at LOCAL MIDNIGHT in `timezone`, not
-- a user-chosen time-of-day, per the fixed-grid requirement (interval_hours=6 is exactly
-- 00:00/06:00/12:00/18:00).
--
-- last_window_end is the processing watermark: NULL until the session's first successful run,
-- advanced only on a non-failed outcome (see the runner) -- this is what lets a retry after a
-- failure reprocess the exact same missed window instead of skipping past it.
--
-- created_by is NOT NULL / ON DELETE RESTRICT: a session's audit trail (who created it) must
-- never silently go missing, and deleting an account out from under a session's history would
-- do exactly that -- the account has to be handled first.
CREATE TABLE IF NOT EXISTS alert_sessions (
    id              BIGSERIAL PRIMARY KEY,
    name            TEXT NOT NULL,
    keywords        TEXT NOT NULL DEFAULT '',
    mode            TEXT NOT NULL DEFAULT 'current' CHECK (mode IN ('current', 'complete')),
    interval_hours  INTEGER NOT NULL DEFAULT 12 CHECK (interval_hours IN (6, 8, 12, 24)),
    timezone        TEXT NOT NULL DEFAULT 'Asia/Kolkata',
    status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused', 'deleted')),
    last_window_end TIMESTAMPTZ,
    created_by      BIGINT NOT NULL REFERENCES app_users(id) ON DELETE RESTRICT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS alert_sessions_status ON alert_sessions(status);
CREATE INDEX IF NOT EXISTS alert_sessions_created_by ON alert_sessions(created_by);

-- custom_times: an alternative to interval_hours -- a session is in exactly one of two schedule
-- modes: preset (interval_hours set, evenly-spaced from local midnight, as above) or custom
-- (custom_times set, an arbitrary sorted list of "HH:MM" times of day). Both alert_session_runner
-- and alert_session_scheduler expand whichever is set into the same times-of-day representation
-- (see session_times_minutes()), so the rest of the grid/watermark machinery doesn't care which
-- mode produced it.
-- keyword_logic (the old per-session AND/OR choice between keyword-side and topic-side
-- searches) is removed: every session now always considers the full union of both, one real
-- LLM report over the combined pool -- see alert_session_runner.py's module docstring. Dropped
-- rather than left unused so a stale column can never silently reappear in a query built by
-- listing `alert_sessions`' columns.
ALTER TABLE alert_sessions DROP COLUMN IF EXISTS keyword_logic;
ALTER TABLE alert_sessions ADD COLUMN IF NOT EXISTS custom_times TEXT[];
ALTER TABLE alert_sessions ALTER COLUMN interval_hours DROP NOT NULL;
ALTER TABLE alert_sessions DROP CONSTRAINT IF EXISTS alert_sessions_interval_hours_check;
ALTER TABLE alert_sessions ADD CONSTRAINT alert_sessions_interval_hours_check
    CHECK (interval_hours IS NULL OR interval_hours IN (6, 8, 12, 24));
ALTER TABLE alert_sessions DROP CONSTRAINT IF EXISTS alert_sessions_schedule_mode_check;
ALTER TABLE alert_sessions ADD CONSTRAINT alert_sessions_schedule_mode_check CHECK (
    (interval_hours IS NOT NULL AND custom_times IS NULL)
    OR (interval_hours IS NULL AND custom_times IS NOT NULL AND array_length(custom_times, 1) >= 1)
);

-- Many-to-many taxonomy selections. A session can tick any mix of domains, categories, and
-- individual topics -- domain/category selections expand to their child topics at run time
-- (taxonomy_store.expand_to_topic_codes), never flattened at write time, so the UI can still
-- show exactly what was ticked (requirement: display selected domain/category/topic codes).
CREATE TABLE IF NOT EXISTS alert_session_domains (
    session_id  BIGINT NOT NULL REFERENCES alert_sessions(id) ON DELETE CASCADE,
    domain_code TEXT NOT NULL REFERENCES taxonomy_domains(code) ON DELETE CASCADE,
    PRIMARY KEY (session_id, domain_code)
);

CREATE TABLE IF NOT EXISTS alert_session_categories (
    session_id    BIGINT NOT NULL REFERENCES alert_sessions(id) ON DELETE CASCADE,
    category_code TEXT NOT NULL REFERENCES taxonomy_categories(code) ON DELETE CASCADE,
    PRIMARY KEY (session_id, category_code)
);

CREATE TABLE IF NOT EXISTS alert_session_topics (
    session_id BIGINT NOT NULL REFERENCES alert_sessions(id) ON DELETE CASCADE,
    topic_code TEXT NOT NULL REFERENCES taxonomy_topics(code) ON DELETE CASCADE,
    PRIMARY KEY (session_id, topic_code)
);

-- BERT v4 taxonomy selections (services/taxonomy_v4.py): any Domain/Topic/Category/Sub-Topic
-- code, expanded to its sub-topics at run time. No FK -- that taxonomy is file-based, and codes
-- are validated by the API. The three tables above stay for sessions created before v4.
CREATE TABLE IF NOT EXISTS alert_session_taxonomy_v4 (
    session_id BIGINT NOT NULL REFERENCES alert_sessions(id) ON DELETE CASCADE,
    code       TEXT NOT NULL,
    PRIMARY KEY (session_id, code)
);

-- Country focus (GDELT country codes, see gdelt_filters.get_country_options): folded into every
-- search query of the session. No rows = no country focus.
CREATE TABLE IF NOT EXISTS alert_session_countries (
    session_id   BIGINT NOT NULL REFERENCES alert_sessions(id) ON DELETE CASCADE,
    country_code TEXT NOT NULL,
    PRIMARY KEY (session_id, country_code)
);

-- News "Source" filter (services/sources.py): one row per picked source -- 'all' (no restriction) or any of
-- gdelt / satp / trusted. A session with no rows (created before the filter) reads as all sources.
CREATE TABLE IF NOT EXISTS alert_session_sources (
    session_id BIGINT NOT NULL REFERENCES alert_sessions(id) ON DELETE CASCADE,
    source     TEXT NOT NULL CHECK (source IN ('all', 'gdelt', 'satp', 'trusted')),
    PRIMARY KEY (session_id, source)
);

-- Many-to-many recipients -- plain email addresses (validated at the API layer), not
-- comma-separated, not a single fixed list. A session's recipients can include any mix of real
-- platform accounts and ad-hoc addresses; this table doesn't distinguish the two, matching the
-- plain "multiple recipient email IDs" requirement.
CREATE TABLE IF NOT EXISTS alert_session_recipients (
    session_id BIGINT NOT NULL REFERENCES alert_sessions(id) ON DELETE CASCADE,
    email      TEXT NOT NULL,
    PRIMARY KEY (session_id, email)
);

-- ---------------------------------------------------------------------------------------------
-- Alert runs: one row per successfully-or-not-processed time window. Historical/audit record --
-- see requirement #5/#6 and the config_snapshot column below.
-- ---------------------------------------------------------------------------------------------

-- ON DELETE RESTRICT (not CASCADE): the API layer only ever soft-deletes a session
-- (status='deleted'); this is a second line of defense so a hard DELETE FROM alert_sessions
-- literally cannot succeed while runs still reference it -- historical alert records can never
-- be lost even by a bug that attempts one.
CREATE TABLE IF NOT EXISTS alert_session_runs (
    id                 BIGSERIAL PRIMARY KEY,
    session_id         BIGINT NOT NULL REFERENCES alert_sessions(id) ON DELETE RESTRICT,
    run_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    window_start       TIMESTAMPTZ NOT NULL,
    window_end         TIMESTAMPTZ NOT NULL,
    status             TEXT NOT NULL CHECK (status IN ('sent', 'partial', 'failed', 'no_results')),
    article_count      INTEGER NOT NULL DEFAULT 0,
    summary            TEXT,
    error              TEXT,
    matched_topic_codes TEXT[] NOT NULL DEFAULT '{}',
    -- Run Configuration Snapshot: {name, keywords, mode, domain_codes,
    -- category_codes, topic_codes (the expanded effective set), topic_keywords (each topic's
    -- own keywords AT RUN TIME), recipients, interval_hours, timezone} -- captured once at run
    -- start, before any article-selection step. A later edit to the session (recipients
    -- changed, a topic unticked, interval changed, keywords reworded, even a topic's own
    -- keyword list edited later) must never alter how a past run reads -- the run detail
    -- endpoint renders from this column, never by re-joining today's live session/join-table/
    -- taxonomy rows.
    config_snapshot    JSONB NOT NULL
);

CREATE INDEX IF NOT EXISTS alert_session_runs_session_run_at
    ON alert_session_runs(session_id, run_at DESC);

-- Duplicate-processing guard: at most one non-failed run may exist per (session, window) -- a
-- failed attempt does NOT occupy this slot, so a retry can freely insert a new row for the exact
-- same window. A race between two concurrent attempts for the same window (a scheduler tick and
-- a manual "run now" landing at the same moment) is caught here as a unique-violation on INSERT,
-- not just an application-level pre-check.
CREATE UNIQUE INDEX IF NOT EXISTS alert_session_runs_window_unique
    ON alert_session_runs(session_id, window_start, window_end)
    WHERE status <> 'failed';

CREATE TABLE IF NOT EXISTS alert_session_run_articles (
    id                 BIGSERIAL PRIMARY KEY,
    run_id             BIGINT NOT NULL REFERENCES alert_session_runs(id) ON DELETE CASCADE,
    article_url        TEXT NOT NULL,
    headline           TEXT NOT NULL DEFAULT '',
    source             TEXT NOT NULL DEFAULT '',
    published_at       TIMESTAMPTZ,
    matched_topic_code TEXT REFERENCES taxonomy_topics(code) ON DELETE SET NULL,
    ordinal            INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS alert_session_run_articles_run ON alert_session_run_articles(run_id);

CREATE TABLE IF NOT EXISTS alert_session_run_deliveries (
    run_id  BIGINT NOT NULL REFERENCES alert_session_runs(id) ON DELETE CASCADE,
    email   TEXT NOT NULL,
    status  TEXT NOT NULL CHECK (status IN ('sent', 'failed')),
    error   TEXT,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, email)
);

COMMIT;
