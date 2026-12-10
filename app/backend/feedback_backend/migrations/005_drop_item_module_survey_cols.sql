-- Drop leftover denormalized columns from feedback_items:
--   module          — duplicate of module_id → feedback_modules.name
--   has_issue       — derived from description
--   app_survey_id   — survey answers hang off feedback_question_answers.item_id
-- Does NOT alter app_feedback. Idempotent.

BEGIN;

-- Move linked survey answers onto the feedback item so Manage/Form keep working
-- after app_survey_id is dropped. Skip when the item already has that answer.
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'feedback_items' AND column_name = 'app_survey_id'
  ) THEN
    INSERT INTO feedback_question_answers (item_id, question_id, answer, score, score_max)
    SELECT i.id, a.question_id, a.answer, a.score, a.score_max
    FROM feedback_items i
    JOIN feedback_question_answers a ON a.app_feedback_id = i.app_survey_id
    WHERE i.app_survey_id IS NOT NULL
      AND NOT EXISTS (
        SELECT 1 FROM feedback_question_answers x
        WHERE x.item_id = i.id AND x.question_id = a.question_id
      );
  END IF;
END $$;

DROP INDEX IF EXISTS feedback_items_app_survey;

ALTER TABLE feedback_items
  DROP COLUMN IF EXISTS module,
  DROP COLUMN IF EXISTS has_issue,
  DROP COLUMN IF EXISTS app_survey_id;

COMMIT;
