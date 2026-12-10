-- New feedback defaults to the first active status in feedback_statuses
-- (typically "Open"). Align column DEFAULTs and fix leftover "Not Started"
-- strings only when the master no longer has that name.
BEGIN;

ALTER TABLE feedback_batches
  ALTER COLUMN development_status SET DEFAULT 'Open';

ALTER TABLE feedback_items
  ALTER COLUMN development_status SET DEFAULT 'Open';

-- Seed rename for installs that still have the old catalogue name and no Open.
UPDATE feedback_statuses
SET name = 'Open', updated_at = now()
WHERE name = 'Not Started'
  AND NOT EXISTS (SELECT 1 FROM feedback_statuses WHERE name = 'Open');

-- Orphaned item/batch values written by the old hardcoded insert path.
UPDATE feedback_items
SET development_status = 'Open', updated_at = now()
WHERE development_status = 'Not Started'
  AND EXISTS (SELECT 1 FROM feedback_statuses WHERE name = 'Open')
  AND NOT EXISTS (SELECT 1 FROM feedback_statuses WHERE name = 'Not Started');

UPDATE feedback_batches
SET development_status = 'Open', updated_at = now()
WHERE development_status = 'Not Started'
  AND EXISTS (SELECT 1 FROM feedback_statuses WHERE name = 'Open')
  AND NOT EXISTS (SELECT 1 FROM feedback_statuses WHERE name = 'Not Started');

COMMIT;
