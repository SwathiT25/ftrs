-- Meeting Notes staging table + shared feedback serial bifurcation.
-- Idempotent. Does not modify existing feedback_items rows beyond widening
-- the source CHECK so pushed notes can land as source='meeting_notes'.

BEGIN;

CREATE TABLE IF NOT EXISTS feedback_meeting_notes (
    id                BIGSERIAL PRIMARY KEY,
    note_date         DATE,
    description       TEXT NOT NULL,
    given_by          TEXT,
    deadline_date     DATE,
    action_by_owner   TEXT,
    module_id         BIGINT REFERENCES feedback_modules(id) ON DELETE SET NULL,
    status            TEXT NOT NULL DEFAULT 'pending',
    feedback_item_id  BIGINT REFERENCES feedback_items(id) ON DELETE SET NULL,
    feedback_serial_no INTEGER,
    entered_by_id     BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_feedback_meeting_notes_status
      CHECK (status IN ('pending', 'pushed')),
    CONSTRAINT ck_feedback_meeting_notes_description
      CHECK (btrim(description) <> '')
);

CREATE TABLE IF NOT EXISTS feedback_meeting_note_images (
    id                BIGSERIAL PRIMARY KEY,
    note_id           BIGINT NOT NULL REFERENCES feedback_meeting_notes(id) ON DELETE CASCADE,
    slot              INTEGER NOT NULL,
    original_filename TEXT NOT NULL,
    stored_filename   TEXT NOT NULL,
    content_type      TEXT,
    file_size         INTEGER,
    content           BYTEA,
    uploaded_by       BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    uploaded_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_feedback_meeting_note_image_slot UNIQUE (note_id, slot),
    CONSTRAINT ck_feedback_meeting_note_image_slot CHECK (slot >= 1)
);

CREATE INDEX IF NOT EXISTS feedback_meeting_notes_status
  ON feedback_meeting_notes (status, id DESC);
CREATE INDEX IF NOT EXISTS feedback_meeting_notes_entered_by
  ON feedback_meeting_notes (entered_by_id);
CREATE INDEX IF NOT EXISTS feedback_meeting_notes_module
  ON feedback_meeting_notes (module_id);
CREATE INDEX IF NOT EXISTS feedback_meeting_notes_feedback_item
  ON feedback_meeting_notes (feedback_item_id)
  WHERE feedback_item_id IS NOT NULL;

-- Track which feedback observation came from a meeting note.
ALTER TABLE feedback_items
  ADD COLUMN IF NOT EXISTS meeting_note_id BIGINT
  REFERENCES feedback_meeting_notes(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS feedback_items_meeting_note_id
  ON feedback_items (meeting_note_id)
  WHERE meeting_note_id IS NOT NULL;

-- Allow source='meeting_notes' on the shared serial continuum.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_feedback_items_source') THEN
    ALTER TABLE feedback_items DROP CONSTRAINT ck_feedback_items_source;
  END IF;
  ALTER TABLE feedback_items
    ADD CONSTRAINT ck_feedback_items_source
    CHECK (source IN ('feedback', 'app_survey', 'meeting_notes'));
END $$;

CREATE INDEX IF NOT EXISTS feedback_items_meeting_notes_serial
  ON feedback_items (serial_no DESC, id DESC)
  WHERE deleted_at IS NULL AND source = 'meeting_notes';

COMMIT;
