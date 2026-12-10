-- Customer feedback (modules, batches, observations, images, clarifications).
-- Targets: shaktidb_news (NEWS_PG_*), the same database as app_users.
-- Idempotent: safe to run more than once. Does not touch app_feedback.
--
-- User ids are the platform account from the bearer token (app_users.id).
-- The client never supplies entered_by_id. Deleting an account keeps the
-- feedback row and clears the user pointer (ON DELETE SET NULL).
--
-- The catalogue used to be feedback_projects / project_id. Existing databases
-- are renamed in place; fresh installs create feedback_modules / module_id.

BEGIN;

DO $$
BEGIN
  IF to_regclass('public.feedback_projects') IS NOT NULL
     AND to_regclass('public.feedback_modules') IS NULL THEN
    ALTER TABLE feedback_projects RENAME TO feedback_modules;
  END IF;

  IF to_regclass('public.feedback_modules') IS NOT NULL
     AND EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_feedback_projects_name') THEN
    ALTER TABLE feedback_modules RENAME CONSTRAINT uq_feedback_projects_name TO uq_feedback_modules_name;
  END IF;

  IF to_regclass('public.feedback_modules') IS NOT NULL
     AND EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_feedback_projects_status') THEN
    ALTER TABLE feedback_modules RENAME CONSTRAINT ck_feedback_projects_status TO ck_feedback_modules_status;
  END IF;
END $$;

ALTER INDEX IF EXISTS feedback_projects_status RENAME TO feedback_modules_status;

CREATE TABLE IF NOT EXISTS feedback_modules (
    id            BIGSERIAL PRIMARY KEY,
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'active',
    created_by_id BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_feedback_modules_name UNIQUE (name),
    CONSTRAINT ck_feedback_modules_status CHECK (status IN ('active', 'archived'))
);

CREATE TABLE IF NOT EXISTS feedback_batches (
    id                         BIGSERIAL PRIMARY KEY,
    serial_no                  INTEGER NOT NULL,
    entered_by_id              BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    submitted_at               TIMESTAMPTZ,
    given_by                   TEXT,
    received_date              DATE,
    reviewed_by                TEXT,
    action_by_owner            TEXT,
    developer_remarks          TEXT,
    development_start_date     DATE,
    development_status         TEXT NOT NULL DEFAULT 'Open',
    workflow_stage             TEXT NOT NULL DEFAULT 'submitted_to_vendor',
    status                     TEXT NOT NULL DEFAULT 'Received',
    customer_submitted_at      TIMESTAMPTZ,
    customer_submitted_by_id   BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    vendor_approved_at         TIMESTAMPTZ,
    vendor_approved_by_id      BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    created_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_feedback_batches_serial UNIQUE (serial_no)
);

CREATE TABLE IF NOT EXISTS feedback_items (
    id                     BIGSERIAL PRIMARY KEY,
    batch_id               BIGINT NOT NULL REFERENCES feedback_batches(id) ON DELETE CASCADE,
    serial_no              INTEGER NOT NULL,
    module_id              BIGINT NOT NULL REFERENCES feedback_modules(id) ON DELETE RESTRICT,
    feedback_date          DATE,
    description            TEXT NOT NULL,
    priority               TEXT NOT NULL DEFAULT 'Medium',
    source                 TEXT NOT NULL DEFAULT 'feedback',
    given_by               TEXT,
    entered_by_id          BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    submitted_at           TIMESTAMPTZ,
    received_date          DATE,
    deadline_date          DATE,
    reviewed_by            TEXT,
    action_by_owner        TEXT,
    developer_remarks      TEXT,
    development_status     TEXT NOT NULL DEFAULT 'Open',
    development_status_changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_feedback_items_source CHECK (source IN ('feedback', 'app_survey'))
);

-- Existing installs already have feedback_items.project_id. Rename it once.
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'feedback_items' AND column_name = 'project_id'
  ) AND NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'feedback_items' AND column_name = 'module_id'
  ) THEN
    ALTER TABLE feedback_items RENAME COLUMN project_id TO module_id;
  END IF;

  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'feedback_items_project_id_fkey') THEN
    ALTER TABLE feedback_items RENAME CONSTRAINT feedback_items_project_id_fkey TO feedback_items_module_id_fkey;
  END IF;
END $$;

ALTER INDEX IF EXISTS feedback_items_project_id RENAME TO feedback_items_module_id;

CREATE TABLE IF NOT EXISTS feedback_item_images (
    id                BIGSERIAL PRIMARY KEY,
    item_id           BIGINT NOT NULL REFERENCES feedback_items(id) ON DELETE CASCADE,
    slot              INTEGER NOT NULL,
    original_filename TEXT NOT NULL,
    stored_filename   TEXT NOT NULL,
    content_type      TEXT,
    file_size         INTEGER,
    uploaded_by       BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    uploaded_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_feedback_item_image_slot UNIQUE (item_id, slot),
    CONSTRAINT ck_feedback_item_image_slot CHECK (slot >= 1)
);

-- The picture itself. The filename columns are not enough: the file used to
-- live only on the backend container disk, which a rebuild throws away while
-- this row stays. New uploads keep the bytes here, in the same commit.
ALTER TABLE feedback_item_images ADD COLUMN IF NOT EXISTS content BYTEA;

CREATE TABLE IF NOT EXISTS feedback_clarifications (
    id            BIGSERIAL PRIMARY KEY,
    batch_id      BIGINT NOT NULL REFERENCES feedback_batches(id) ON DELETE CASCADE,
    item_id       BIGINT REFERENCES feedback_items(id) ON DELETE CASCADE,
    note          TEXT NOT NULL,
    meeting_date  DATE,
    kind          TEXT NOT NULL DEFAULT 'meeting',
    response      TEXT,
    created_by_id BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_feedback_clarification_kind CHECK (kind IN ('meeting', 'request'))
);

ALTER TABLE feedback_items ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'feedback';

-- Collapse legacy survey source labels into app_survey, then enforce the two-value check.
UPDATE feedback_items
SET source = 'app_survey'
WHERE lower(btrim(source)) IN ('improvement', 'shortcomings', 'app_survy');

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_feedback_items_source') THEN
    ALTER TABLE feedback_items DROP CONSTRAINT ck_feedback_items_source;
  END IF;
  ALTER TABLE feedback_items
    ADD CONSTRAINT ck_feedback_items_source
    CHECK (source IN ('feedback', 'app_survey'));
END $$;

CREATE INDEX IF NOT EXISTS feedback_items_batch_id ON feedback_items(batch_id);
CREATE INDEX IF NOT EXISTS feedback_items_module_id ON feedback_items(module_id);
CREATE INDEX IF NOT EXISTS feedback_items_entered_by ON feedback_items(entered_by_id);
CREATE INDEX IF NOT EXISTS feedback_items_dev_status ON feedback_items(development_status);
ALTER TABLE feedback_items ADD COLUMN IF NOT EXISTS deadline_date DATE;
CREATE INDEX IF NOT EXISTS feedback_items_deadline_date ON feedback_items(deadline_date);
CREATE INDEX IF NOT EXISTS feedback_clarifications_item ON feedback_clarifications(item_id);
CREATE INDEX IF NOT EXISTS feedback_modules_status ON feedback_modules(status);

INSERT INTO feedback_modules (name)
VALUES
    ('Flight Tracking'),
    ('Satellite Imagery Change Detection'),
    ('Social Media'),
    ('News Media'),
    ('Common Functionality')
ON CONFLICT (name) DO NOTHING;

-- Survey imports stored the question prompt in front of the observation.
UPDATE feedback_items
SET description = btrim(regexp_replace(
    description,
    '^\[What would you improve or add\][[:space:]]*',
    ''
))
WHERE description ~ '^\[What would you improve or add\]';

UPDATE feedback_items
SET description = btrim(regexp_replace(
    description,
    '^Suggested improvements:[[:space:]]*',
    '',
    'i'
))
WHERE description ~* '^Suggested improvements:';

-- Survey answers for a feedback ticket live in feedback_question_answers
-- (item_id). Standalone App Survey rows still use app_feedback. Do not
-- re-add module / has_issue / app_survey_id on feedback_items.

-- Feedback Form and App Survey share one continued serial_no.
-- The screens show this stored serial_no as the ID.
ALTER TABLE feedback_batches DROP CONSTRAINT IF EXISTS uq_feedback_batches_serial;
-- feedback_admin.sql adds deleted_at, but it runs after this file: on a fresh database the check below would fail
-- with 'column deleted_at does not exist' and the whole customer-feedback schema would never be created.
ALTER TABLE feedback_items ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;

-- Swap the per-source unique for one shared serial only when the live
-- rows already have distinct numbers. A database that still has the old
-- overlapping sequences keeps the per-source index until the reload.
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM feedback_items
    WHERE deleted_at IS NULL
    GROUP BY serial_no
    HAVING COUNT(*) > 1
  ) THEN
    DROP INDEX IF EXISTS uq_feedback_items_source_serial;
    CREATE UNIQUE INDEX IF NOT EXISTS uq_feedback_items_serial
      ON feedback_items (serial_no)
      WHERE deleted_at IS NULL;
  ELSIF to_regclass('public.uq_feedback_items_source_serial') IS NULL
        AND to_regclass('public.uq_feedback_items_serial') IS NULL THEN
    CREATE UNIQUE INDEX uq_feedback_items_source_serial
      ON feedback_items (COALESCE(NULLIF(btrim(source), ''), 'feedback'), serial_no)
      WHERE deleted_at IS NULL;
  END IF;
END $$;

-- List pages sort and filter active rows. The entry-date predicate compares
-- the timestamp itself, so this expression index can serve that range.
CREATE INDEX IF NOT EXISTS feedback_items_active_serial
  ON feedback_items (serial_no DESC, id DESC)
  WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS feedback_items_feedback_serial
  ON feedback_items (serial_no DESC, id DESC)
  WHERE deleted_at IS NULL AND source = 'feedback';
CREATE INDEX IF NOT EXISTS feedback_items_active_entry_at
  ON feedback_items ((COALESCE(submitted_at, created_at)))
  WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS feedback_items_active_given_by
  ON feedback_items (lower(btrim(COALESCE(given_by, ''))))
  WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS feedback_items_active_status
  ON feedback_items (development_status, serial_no DESC)
  WHERE deleted_at IS NULL;

-- Development-status catalogue (admin-managed; used by Manage / filters / reports).
CREATE TABLE IF NOT EXISTS feedback_statuses (
    id                   BIGSERIAL PRIMARY KEY,
    name                 TEXT NOT NULL,
    description          TEXT NOT NULL DEFAULT '',
    status               TEXT NOT NULL DEFAULT 'active',
    is_closed            BOOLEAN NOT NULL DEFAULT false,
    counts_toward_aging  BOOLEAN NOT NULL DEFAULT false,
    deadline_mandatory   BOOLEAN NOT NULL DEFAULT false,
    resolution_remarks_required BOOLEAN NOT NULL DEFAULT false,
    auto_after_hours     INTEGER,
    auto_next_status_id  BIGINT REFERENCES feedback_statuses(id) ON DELETE SET NULL,
    auto_developer_remarks TEXT NOT NULL DEFAULT '',
    sort_order           INTEGER NOT NULL DEFAULT 0,
    created_by_id        BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_feedback_statuses_name UNIQUE (name),
    CONSTRAINT ck_feedback_statuses_status CHECK (status IN ('active', 'archived'))
);

CREATE INDEX IF NOT EXISTS feedback_statuses_status ON feedback_statuses(status);
CREATE INDEX IF NOT EXISTS feedback_statuses_sort ON feedback_statuses(sort_order, name);

-- Seed only when the catalogue is empty. Re-running this migration on every
-- process start used to re-insert defaults after an admin renamed them
-- (e.g. "Not Started" → "Open"), so both names showed as active.
-- New feedback / mail use the first active status by sort_order from this master.
INSERT INTO feedback_statuses (name, description, is_closed, counts_toward_aging, sort_order)
SELECT v.name, v.description, v.is_closed, v.counts_toward_aging, v.sort_order
FROM (VALUES
    ('Open', '', false, true, 10),
    ('Clarification Required', '', false, false, 20),
    ('In Progress', '', false, true, 30),
    ('Testing', '', false, true, 40),
    ('Released', '', true, false, 50),
    ('Closed', '', true, false, 60),
    ('On Hold', '', false, false, 70),
    ('Not in Scope', '', true, false, 80)
) AS v(name, description, is_closed, counts_toward_aging, sort_order)
WHERE NOT EXISTS (SELECT 1 FROM feedback_statuses);

COMMIT;
