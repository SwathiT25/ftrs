-- Analyst feedback submissions migration
-- Targets: shaktidb_news (NEWS_PG_* connection), alongside app_users
-- Idempotent: safe to run multiple times (IF NOT EXISTS, no DROP/TRUNCATE)
--
-- One row per submission from the Feedback page. The form has three fields:
-- a name, whether the analyst is facing an issue (with a description when they
-- are), and a 1-5 rating.
--
-- name is what the analyst typed, not their account name -- the two are stored
-- separately on purpose. submitted_by_user_id/submitted_by_username record who
-- was signed in, which is the attribution that can be trusted; name is free text
-- they may fill in on someone else's behalf.
--
-- The user reference is deliberately NOT a foreign key to app_users. Feedback
-- outlives accounts: deleting a user must not cascade away what they reported,
-- and ON DELETE SET NULL would still couple the two tables' lifecycles for no
-- benefit here.
--
-- issue is NOT NULL DEFAULT '' rather than nullable: "no issue" is the empty
-- string, so every read path handles one shape instead of two.

BEGIN;

CREATE TABLE IF NOT EXISTS app_feedback (
    id                    BIGSERIAL PRIMARY KEY,
    name                  TEXT NOT NULL,
    has_issue             BOOLEAN NOT NULL DEFAULT false,
    issue                 TEXT NOT NULL DEFAULT '',
    rating                SMALLINT NOT NULL,
    submitted_by_user_id  BIGINT,
    submitted_by_username TEXT NOT NULL DEFAULT '',
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_app_feedback_rating CHECK (rating BETWEEN 1 AND 5),
    -- Mirrors the Pydantic rule in schemas.py: saying "yes, I have an issue"
    -- without describing it produces a row nobody can act on.
    CONSTRAINT ck_app_feedback_issue_present CHECK (
        NOT has_issue OR length(btrim(issue)) > 0
    )
);

-- The admin list is "newest first, capped" and nothing else, so one descending
-- index on created_at serves every read this table has.
CREATE INDEX IF NOT EXISTS app_feedback_created_at_desc ON app_feedback(created_at DESC);

-- ---------------------------------------------------------------------------
-- Survey answers (added when the form was reduced to five fixed questions)
--
-- Added as columns rather than replacing the original three, so rows written by
-- the old form stay readable. They are NOT NULL DEFAULT '' for the same reason
-- `issue` is: '' means "this row predates the question", and every read path
-- handles one shape instead of two.
--
-- rating and has_issue/issue are still written: rating is derived from the
-- satisfaction answer (Very Satisfied = 5 ... Very Dissatisfied = 1) so the
-- existing CHECK and the admin list keep working, and the problem description
-- goes to issue where it always was.
-- ---------------------------------------------------------------------------

ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS ease_of_use       TEXT NOT NULL DEFAULT '';
ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS satisfaction      TEXT NOT NULL DEFAULT '';
ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS found_information TEXT NOT NULL DEFAULT '';
ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS improvements      TEXT NOT NULL DEFAULT '';

-- The allowed values, mirroring schemas.py. '' is permitted so the pre-existing
-- rows above satisfy the constraint; the API never writes it.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_app_feedback_ease') THEN
        ALTER TABLE app_feedback ADD CONSTRAINT ck_app_feedback_ease CHECK (
            ease_of_use IN ('', 'Very Easy', 'Easy', 'Neutral', 'Difficult', 'Very Difficult')
        );
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_app_feedback_satisfaction') THEN
        ALTER TABLE app_feedback ADD CONSTRAINT ck_app_feedback_satisfaction CHECK (
            satisfaction IN ('', 'Very Satisfied', 'Satisfied', 'Neutral', 'Dissatisfied', 'Very Dissatisfied')
        );
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_app_feedback_found') THEN
        ALTER TABLE app_feedback ADD CONSTRAINT ck_app_feedback_found CHECK (
            found_information IN ('', 'Yes', 'Somewhat', 'No')
        );
    END IF;
END $$;

-- ---------------------------------------------------------------------------
-- Chatbot evaluation survey (replaces the five-question UX survey above as
-- the form's current content). Columns are additive and nullable, so rows
-- written under either the original three-field form or the five-question UX
-- survey still read back: NULL means "this row predates this question", the
-- same convention '' carries for the older TEXT columns. New submissions
-- leave `ease_of_use` / `satisfaction` / `found_information` / `improvements`
-- at their '' default rather than removing those columns.
--
-- `rating` (the legacy NOT NULL 1-5 column) is still written for every new
-- submission -- the API derives it as the rounded mean of the ten scores
-- below, so the existing CHECK and anything already reading `rating` keep
-- working unchanged.
-- ---------------------------------------------------------------------------

ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS source_diversity       SMALLINT;
ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS source_attribution     SMALLINT;
ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS factuality             SMALLINT;
ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS event_actor_accuracy   SMALLINT;
ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS timeliness             SMALLINT;
ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS consistency            SMALLINT;
ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS bias_flagging          SMALLINT;
ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS structure_clarity      SMALLINT;
ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS completeness_depth     SMALLINT;
ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS confidence_calibration SMALLINT;
ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS good_features          TEXT NOT NULL DEFAULT '';
ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS shortcomings           TEXT NOT NULL DEFAULT '';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_app_feedback_source_diversity') THEN
        ALTER TABLE app_feedback ADD CONSTRAINT ck_app_feedback_source_diversity CHECK (source_diversity IS NULL OR source_diversity BETWEEN 1 AND 5);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_app_feedback_source_attribution') THEN
        ALTER TABLE app_feedback ADD CONSTRAINT ck_app_feedback_source_attribution CHECK (source_attribution IS NULL OR source_attribution BETWEEN 1 AND 5);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_app_feedback_factuality') THEN
        ALTER TABLE app_feedback ADD CONSTRAINT ck_app_feedback_factuality CHECK (factuality IS NULL OR factuality BETWEEN 1 AND 5);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_app_feedback_event_actor_accuracy') THEN
        ALTER TABLE app_feedback ADD CONSTRAINT ck_app_feedback_event_actor_accuracy CHECK (event_actor_accuracy IS NULL OR event_actor_accuracy BETWEEN 1 AND 5);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_app_feedback_timeliness') THEN
        ALTER TABLE app_feedback ADD CONSTRAINT ck_app_feedback_timeliness CHECK (timeliness IS NULL OR timeliness BETWEEN 1 AND 5);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_app_feedback_consistency') THEN
        -- Four levels, not five: this question has no "5" option in the survey.
        ALTER TABLE app_feedback ADD CONSTRAINT ck_app_feedback_consistency CHECK (consistency IS NULL OR consistency BETWEEN 1 AND 4);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_app_feedback_bias_flagging') THEN
        ALTER TABLE app_feedback ADD CONSTRAINT ck_app_feedback_bias_flagging CHECK (bias_flagging IS NULL OR bias_flagging BETWEEN 1 AND 5);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_app_feedback_structure_clarity') THEN
        ALTER TABLE app_feedback ADD CONSTRAINT ck_app_feedback_structure_clarity CHECK (structure_clarity IS NULL OR structure_clarity BETWEEN 1 AND 5);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_app_feedback_completeness_depth') THEN
        ALTER TABLE app_feedback ADD CONSTRAINT ck_app_feedback_completeness_depth CHECK (completeness_depth IS NULL OR completeness_depth BETWEEN 1 AND 5);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_app_feedback_confidence_calibration') THEN
        ALTER TABLE app_feedback ADD CONSTRAINT ck_app_feedback_confidence_calibration CHECK (confidence_calibration IS NULL OR confidence_calibration BETWEEN 1 AND 5);
    END IF;
END $$;

-- ---------------------------------------------------------------------------
-- "Which page is this about?" selector + optional screenshot upload, and
-- every survey question (this pair included) becoming optional rather than
-- mandatory. `page`/`screenshot` are additive TEXT columns following the same
-- '' == "not answered" convention as the other TEXT columns above.
--
-- Making every question optional means `satisfaction` -- the only source of
-- the legacy `rating` column -- can now be blank too, so `rating` itself has
-- to become nullable. Its CHECK is redefined (not just re-added) to allow
-- NULL, the same relaxation already applied to the ten chatbot-eval scores.
-- ---------------------------------------------------------------------------

ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS page       TEXT NOT NULL DEFAULT '';
ALTER TABLE app_feedback ADD COLUMN IF NOT EXISTS screenshot TEXT NOT NULL DEFAULT '';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_app_feedback_page') THEN
        ALTER TABLE app_feedback ADD CONSTRAINT ck_app_feedback_page CHECK (
            page IN ('', 'News Media', 'Social Media', 'ADS-B Data', 'Satellite Imagery')
        );
    END IF;
END $$;

ALTER TABLE app_feedback ALTER COLUMN rating DROP NOT NULL;
ALTER TABLE app_feedback DROP CONSTRAINT IF EXISTS ck_app_feedback_rating;
ALTER TABLE app_feedback ADD CONSTRAINT ck_app_feedback_rating CHECK (rating IS NULL OR rating BETWEEN 1 AND 5);

COMMIT;
