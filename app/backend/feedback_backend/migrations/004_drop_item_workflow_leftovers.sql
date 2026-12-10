-- Drop leftover pipeline columns from feedback_items only.
-- Product status is development_status (feedback_statuses catalogue).
-- workflow_stage / status were an old vendor-pipe duplicate never shown in the UI.
-- Does NOT alter app_feedback. Idempotent.

BEGIN;

ALTER TABLE feedback_items
  DROP COLUMN IF EXISTS workflow_stage,
  DROP COLUMN IF EXISTS status;

COMMIT;
