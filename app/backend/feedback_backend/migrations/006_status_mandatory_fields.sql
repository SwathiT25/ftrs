-- Per-status rules for Manage Feedback saves: when a development status is
-- selected that has these flags, deadline_date / developer_remarks must be set.
-- Idempotent. Safe to re-run. Applied after 005_* on process start.

BEGIN;

ALTER TABLE feedback_statuses
  ADD COLUMN IF NOT EXISTS deadline_mandatory BOOLEAN NOT NULL DEFAULT false;

ALTER TABLE feedback_statuses
  ADD COLUMN IF NOT EXISTS resolution_remarks_required BOOLEAN NOT NULL DEFAULT false;

COMMIT;
