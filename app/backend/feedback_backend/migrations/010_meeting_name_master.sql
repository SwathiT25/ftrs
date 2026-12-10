-- Meeting name master for Meeting Notes.
-- Notes may reference a master row; saving a new typed name inserts into the master.
-- Idempotent.

BEGIN;

CREATE TABLE IF NOT EXISTS feedback_meeting_names (
    id             BIGSERIAL PRIMARY KEY,
    name           TEXT NOT NULL,
    created_by_id  BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_feedback_meeting_names_name
      CHECK (btrim(name) <> '')
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_feedback_meeting_names_lower
  ON feedback_meeting_names (lower(btrim(name)));

CREATE INDEX IF NOT EXISTS feedback_meeting_names_name
  ON feedback_meeting_names (name);

ALTER TABLE feedback_meeting_notes
  ADD COLUMN IF NOT EXISTS meeting_name_id BIGINT
  REFERENCES feedback_meeting_names(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS feedback_meeting_notes_meeting_name
  ON feedback_meeting_notes (meeting_name_id);

COMMIT;
