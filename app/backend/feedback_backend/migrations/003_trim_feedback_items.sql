-- Trim denormalized / unused columns from feedback_items only.
-- Does NOT alter app_feedback.
--
-- Survey answers already live in feedback_question_answers (via app_survey_id
-- or item_id). The flat survey columns on feedback_items were a temporary
-- denormalization; vendor_approved_*, development_start_date, and lead_user_id
-- were never populated in production.
--
-- Idempotent. Safe to re-run. Applied after customer_feedback.sql /
-- feedback_admin.sql / feedback_questions.sql on process start.

BEGIN;

-- Safety: copy any leftover flat survey values into answer rows hanging off
-- the item (NOT app_feedback), only when no answer for that question exists yet
-- for this item or its linked survey.
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'feedback_items' AND column_name = 'ease_of_use'
  ) THEN
    -- app_survey_id may already be gone (005 drops it) while an older backend re-added the flat columns
    -- (26/10/2026: the whole startup migration failed on "column i.app_survey_id does not exist").
    IF EXISTS (
      SELECT 1 FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'feedback_items' AND column_name = 'app_survey_id'
    ) THEN
      INSERT INTO feedback_question_answers (item_id, question_id, answer)
      SELECT i.id, q.id, trim(col.answer)
      FROM feedback_items i
      CROSS JOIN LATERAL (VALUES
        ('ease_of_use', i.ease_of_use),
        ('satisfaction', i.satisfaction),
        ('found_information', i.found_information),
        ('improvements', i.improvements),
        ('good_features', i.good_features),
        ('shortcomings', i.shortcomings)
      ) AS col(code, answer)
      JOIN feedback_questions q ON q.code = col.code
      WHERE NULLIF(trim(col.answer), '') IS NOT NULL
        AND NOT EXISTS (
          SELECT 1 FROM feedback_question_answers a
          WHERE a.question_id = q.id
            AND (
              a.item_id = i.id
              OR (i.app_survey_id IS NOT NULL AND a.app_feedback_id = i.app_survey_id)
            )
        );

      INSERT INTO feedback_question_answers (item_id, question_id, answer, score, score_max)
      SELECT i.id, q.id, opt.label, col.score, col.score_max
      FROM feedback_items i
      CROSS JOIN LATERAL (VALUES
        ('source_diversity', i.source_diversity, 5),
        ('source_attribution', i.source_attribution, 5),
        ('factuality', i.factuality, 5),
        ('event_actor_accuracy', i.event_actor_accuracy, 5),
        ('timeliness', i.timeliness, 5),
        ('consistency', i.consistency, 4),
        ('bias_flagging', i.bias_flagging, 5),
        ('structure_clarity', i.structure_clarity, 5),
        ('completeness_depth', i.completeness_depth, 5),
        ('confidence_calibration', i.confidence_calibration, 5)
      ) AS col(code, score, score_max)
      JOIN feedback_questions q ON q.code = col.code
      JOIN LATERAL (
        SELECT e->>'label' AS label
        FROM jsonb_array_elements(q.options) e
        WHERE (e->>'value')::int = col.score
        LIMIT 1
      ) opt ON TRUE
      WHERE col.score IS NOT NULL
        AND NOT EXISTS (
          SELECT 1 FROM feedback_question_answers a
          WHERE a.question_id = q.id
            AND (
              a.item_id = i.id
              OR (i.app_survey_id IS NOT NULL AND a.app_feedback_id = i.app_survey_id)
            )
        );
    ELSE
      INSERT INTO feedback_question_answers (item_id, question_id, answer)
      SELECT i.id, q.id, trim(col.answer)
      FROM feedback_items i
      CROSS JOIN LATERAL (VALUES
        ('ease_of_use', i.ease_of_use),
        ('satisfaction', i.satisfaction),
        ('found_information', i.found_information),
        ('improvements', i.improvements),
        ('good_features', i.good_features),
        ('shortcomings', i.shortcomings)
      ) AS col(code, answer)
      JOIN feedback_questions q ON q.code = col.code
      WHERE NULLIF(trim(col.answer), '') IS NOT NULL
        AND NOT EXISTS (
          SELECT 1 FROM feedback_question_answers a
          WHERE a.question_id = q.id
            AND (
              a.item_id = i.id
            )
        );

      INSERT INTO feedback_question_answers (item_id, question_id, answer, score, score_max)
      SELECT i.id, q.id, opt.label, col.score, col.score_max
      FROM feedback_items i
      CROSS JOIN LATERAL (VALUES
        ('source_diversity', i.source_diversity, 5),
        ('source_attribution', i.source_attribution, 5),
        ('factuality', i.factuality, 5),
        ('event_actor_accuracy', i.event_actor_accuracy, 5),
        ('timeliness', i.timeliness, 5),
        ('consistency', i.consistency, 4),
        ('bias_flagging', i.bias_flagging, 5),
        ('structure_clarity', i.structure_clarity, 5),
        ('completeness_depth', i.completeness_depth, 5),
        ('confidence_calibration', i.confidence_calibration, 5)
      ) AS col(code, score, score_max)
      JOIN feedback_questions q ON q.code = col.code
      JOIN LATERAL (
        SELECT e->>'label' AS label
        FROM jsonb_array_elements(q.options) e
        WHERE (e->>'value')::int = col.score
        LIMIT 1
      ) opt ON TRUE
      WHERE col.score IS NOT NULL
        AND NOT EXISTS (
          SELECT 1 FROM feedback_question_answers a
          WHERE a.question_id = q.id
            AND (
              a.item_id = i.id
            )
        );
    END IF;
  END IF;
END $$;

-- Drop CHECK constraints that reference the columns we are removing.
ALTER TABLE feedback_items DROP CONSTRAINT IF EXISTS ck_feedback_items_ease;
ALTER TABLE feedback_items DROP CONSTRAINT IF EXISTS ck_feedback_items_satisfaction;
ALTER TABLE feedback_items DROP CONSTRAINT IF EXISTS ck_feedback_items_found;
ALTER TABLE feedback_items DROP CONSTRAINT IF EXISTS ck_feedback_items_source_diversity;
ALTER TABLE feedback_items DROP CONSTRAINT IF EXISTS ck_feedback_items_source_attribution;
ALTER TABLE feedback_items DROP CONSTRAINT IF EXISTS ck_feedback_items_factuality;
ALTER TABLE feedback_items DROP CONSTRAINT IF EXISTS ck_feedback_items_event_actor_accuracy;
ALTER TABLE feedback_items DROP CONSTRAINT IF EXISTS ck_feedback_items_timeliness;
ALTER TABLE feedback_items DROP CONSTRAINT IF EXISTS ck_feedback_items_consistency;
ALTER TABLE feedback_items DROP CONSTRAINT IF EXISTS ck_feedback_items_bias_flagging;
ALTER TABLE feedback_items DROP CONSTRAINT IF EXISTS ck_feedback_items_structure_clarity;
ALTER TABLE feedback_items DROP CONSTRAINT IF EXISTS ck_feedback_items_completeness_depth;
ALTER TABLE feedback_items DROP CONSTRAINT IF EXISTS ck_feedback_items_confidence_calibration;

DROP INDEX IF EXISTS feedback_items_lead_user_id;

ALTER TABLE feedback_items
  DROP COLUMN IF EXISTS ease_of_use,
  DROP COLUMN IF EXISTS satisfaction,
  DROP COLUMN IF EXISTS found_information,
  DROP COLUMN IF EXISTS improvements,
  DROP COLUMN IF EXISTS source_diversity,
  DROP COLUMN IF EXISTS source_attribution,
  DROP COLUMN IF EXISTS factuality,
  DROP COLUMN IF EXISTS event_actor_accuracy,
  DROP COLUMN IF EXISTS timeliness,
  DROP COLUMN IF EXISTS consistency,
  DROP COLUMN IF EXISTS bias_flagging,
  DROP COLUMN IF EXISTS structure_clarity,
  DROP COLUMN IF EXISTS completeness_depth,
  DROP COLUMN IF EXISTS confidence_calibration,
  DROP COLUMN IF EXISTS good_features,
  DROP COLUMN IF EXISTS shortcomings,
  DROP COLUMN IF EXISTS vendor_approved_at,
  DROP COLUMN IF EXISTS vendor_approved_by_id,
  DROP COLUMN IF EXISTS development_start_date,
  DROP COLUMN IF EXISTS lead_user_id;

COMMIT;
