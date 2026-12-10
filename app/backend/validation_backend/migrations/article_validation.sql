-- Analyst validation of one article shown in the S2 cell popup.
--
-- One row per (article_url, user): each step of the wizard upserts only its own
-- columns, so saving the taxonomy step never blanks the location step. The row
-- stores the analyst's OPINION; it never changes tmc labels, `w` or any grid colour.
--
-- Idempotent: safe to run on every start. Same conventions as app_feedback.sql --
-- no foreign key to app_users (a deleted account must not delete its reviews), the
-- username is kept next to the id, closed sets are CHECK constraints mirrored by the
-- Pydantic Literals in schemas.py.

BEGIN;

CREATE TABLE IF NOT EXISTS article_validation (
    id                    BIGSERIAL PRIMARY KEY,
    article_url           TEXT        NOT NULL,
    user_id               BIGINT      NOT NULL,
    username              TEXT        NOT NULL DEFAULT '',

    -- Context captured when the review started, so a later re-label does not hide what the analyst saw.
    globaleventid         BIGINT,
    category_id_at_review TEXT        NOT NULL DEFAULT '',
    hybrid_w_at_review    REAL,
    hybrid_band_at_review TEXT        NOT NULL DEFAULT '',

    -- Step 1: relevance
    relevance             TEXT        NOT NULL DEFAULT '',
    relevance_reason      TEXT        NOT NULL DEFAULT '',

    -- Step 2: location
    location_ok           BOOLEAN,
    location_corrected    JSONB,

    -- Step 3: taxonomy
    taxonomy_is_correct   BOOLEAN,
    taxonomy_suggested    TEXT        NOT NULL DEFAULT '',

    -- Step 4: severity inputs and expected colour
    metrics_original      JSONB,
    metrics_edited        JSONB,
    expected_colour       TEXT        NOT NULL DEFAULT '',
    preview_w             REAL,
    preview_band          TEXT        NOT NULL DEFAULT '',

    notes                 TEXT        NOT NULL DEFAULT '',
    completed_step        INTEGER     NOT NULL DEFAULT 0,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT article_validation_one_per_user UNIQUE (article_url, user_id)
);

-- Added after the first release: the analyst's expected colour for the EVENT (expected_colour is the grid cell's),
-- and the colour of the grid cell the popup was opened from, as the map drew it.
ALTER TABLE article_validation ADD COLUMN IF NOT EXISTS expected_event_colour TEXT NOT NULL DEFAULT '';
ALTER TABLE article_validation ADD COLUMN IF NOT EXISTS grid_band_at_review   TEXT NOT NULL DEFAULT '';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'article_validation_event_colour_chk') THEN
        ALTER TABLE article_validation ADD CONSTRAINT article_validation_event_colour_chk
            CHECK (expected_event_colour IN ('', 'green', 'yellow', 'red'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'article_validation_grid_band_chk') THEN
        ALTER TABLE article_validation ADD CONSTRAINT article_validation_grid_band_chk
            CHECK (grid_band_at_review IN ('', 'green', 'yellow', 'red'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'article_validation_relevance_chk') THEN
        ALTER TABLE article_validation ADD CONSTRAINT article_validation_relevance_chk
            CHECK (relevance IN ('', 'relevant', 'not_relevant'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'article_validation_colour_chk') THEN
        ALTER TABLE article_validation ADD CONSTRAINT article_validation_colour_chk
            CHECK (expected_colour IN ('', 'green', 'yellow', 'red'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'article_validation_step_chk') THEN
        ALTER TABLE article_validation ADD CONSTRAINT article_validation_step_chk
            CHECK (completed_step BETWEEN 0 AND 5);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS article_validation_url_idx     ON article_validation (article_url);
CREATE INDEX IF NOT EXISTS article_validation_updated_idx ON article_validation (updated_at DESC);

COMMIT;
