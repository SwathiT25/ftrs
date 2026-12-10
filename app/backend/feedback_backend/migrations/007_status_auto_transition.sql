-- Per-status auto-transition: after N hours in this status, move the item to
-- another status and optionally set developer remarks.
-- Also tracks when development_status last changed on each item.
-- Idempotent. Safe to re-run. Applied after 006_* on process start.

BEGIN;

ALTER TABLE feedback_statuses
  ADD COLUMN IF NOT EXISTS auto_after_hours INTEGER;

ALTER TABLE feedback_statuses
  ADD COLUMN IF NOT EXISTS auto_next_status_id BIGINT;

ALTER TABLE feedback_statuses
  ADD COLUMN IF NOT EXISTS auto_developer_remarks TEXT NOT NULL DEFAULT '';

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'fk_feedback_statuses_auto_next'
  ) THEN
    ALTER TABLE feedback_statuses
      ADD CONSTRAINT fk_feedback_statuses_auto_next
      FOREIGN KEY (auto_next_status_id) REFERENCES feedback_statuses(id) ON DELETE SET NULL;
  END IF;
END $$;

ALTER TABLE feedback_items
  ADD COLUMN IF NOT EXISTS development_status_changed_at TIMESTAMPTZ;

UPDATE feedback_items
SET development_status_changed_at = COALESCE(development_status_changed_at, updated_at, created_at, now())
WHERE development_status_changed_at IS NULL;

ALTER TABLE feedback_items
  ALTER COLUMN development_status_changed_at SET DEFAULT now();

UPDATE feedback_items
SET development_status_changed_at = now()
WHERE development_status_changed_at IS NULL;

DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema = 'public'
      AND table_name = 'feedback_items'
      AND column_name = 'development_status_changed_at'
      AND is_nullable = 'YES'
  ) THEN
    ALTER TABLE feedback_items
      ALTER COLUMN development_status_changed_at SET NOT NULL;
  END IF;
END $$;

CREATE INDEX IF NOT EXISTS feedback_items_status_changed_at
  ON feedback_items (development_status, development_status_changed_at)
  WHERE deleted_at IS NULL;

-- Default rule the product asked for: Released → Closed after 72 hours.
-- Only seed when Released has no auto rule yet (admins can clear/change it).
UPDATE feedback_statuses AS src
SET
  auto_after_hours = 72,
  auto_next_status_id = nxt.id,
  auto_developer_remarks = 'automatically closed after 72 hours'
FROM feedback_statuses AS nxt
WHERE src.name = 'Released'
  AND nxt.name = 'Closed'
  AND src.auto_next_status_id IS NULL
  AND COALESCE(src.auto_after_hours, 0) <= 0;

COMMIT;
