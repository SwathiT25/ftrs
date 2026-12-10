-- Survey subgroups / questions / answers for Feedback Form and App Survey.
-- Idempotent. Answers hang off feedback_items OR app_feedback (exactly one),
-- so a submission keeps the text/score the analyst picked even if the question
-- is later archived. Seeded catalogue matches the former hardcoded form arrays.

BEGIN;

CREATE TABLE IF NOT EXISTS feedback_question_groups (
    id            BIGSERIAL PRIMARY KEY,
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    sort_order    INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'active',
    created_by_id BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_feedback_question_groups_name UNIQUE (name),
    CONSTRAINT ck_feedback_question_groups_status CHECK (status IN ('active', 'archived')),
    CONSTRAINT ck_feedback_question_groups_sort CHECK (sort_order >= 0)
);

CREATE TABLE IF NOT EXISTS feedback_questions (
    id            BIGSERIAL PRIMARY KEY,
    group_id      BIGINT NOT NULL REFERENCES feedback_question_groups(id) ON DELETE RESTRICT,
    code          TEXT,
    title         TEXT NOT NULL DEFAULT '',
    prompt        TEXT NOT NULL,
    question_type TEXT NOT NULL DEFAULT 'choice',
    options       JSONB NOT NULL DEFAULT '[]'::jsonb,
    sort_order    INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'active',
    created_by_id BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_feedback_questions_code UNIQUE (code),
    CONSTRAINT ck_feedback_questions_type CHECK (question_type IN ('choice', 'rating', 'text')),
    CONSTRAINT ck_feedback_questions_status CHECK (status IN ('active', 'archived')),
    CONSTRAINT ck_feedback_questions_sort CHECK (sort_order >= 0)
);

CREATE INDEX IF NOT EXISTS feedback_questions_group ON feedback_questions(group_id, sort_order, id);

CREATE TABLE IF NOT EXISTS feedback_question_answers (
    id              BIGSERIAL PRIMARY KEY,
    item_id         BIGINT REFERENCES feedback_items(id) ON DELETE CASCADE,
    app_feedback_id BIGINT REFERENCES app_feedback(id) ON DELETE CASCADE,
    question_id     BIGINT NOT NULL REFERENCES feedback_questions(id) ON DELETE RESTRICT,
    answer          TEXT NOT NULL,
    score           SMALLINT,
    score_max       SMALLINT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_feedback_question_answers_parent CHECK (
        (item_id IS NOT NULL AND app_feedback_id IS NULL)
        OR (item_id IS NULL AND app_feedback_id IS NOT NULL)
    ),
    CONSTRAINT ck_feedback_question_answers_score CHECK (
        (score IS NULL AND score_max IS NULL)
        OR (score IS NOT NULL AND score_max IS NOT NULL AND score >= 1 AND score <= score_max)
    )
);

-- Upgrade path: older installs created item_id NOT NULL and only choice|text.
ALTER TABLE feedback_questions ADD COLUMN IF NOT EXISTS code TEXT;
ALTER TABLE feedback_questions ADD COLUMN IF NOT EXISTS title TEXT NOT NULL DEFAULT '';

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'uq_feedback_questions_code'
  ) THEN
    ALTER TABLE feedback_questions
      ADD CONSTRAINT uq_feedback_questions_code UNIQUE (code);
  END IF;
END $$;

ALTER TABLE feedback_questions DROP CONSTRAINT IF EXISTS ck_feedback_questions_type;
ALTER TABLE feedback_questions
  ADD CONSTRAINT ck_feedback_questions_type
  CHECK (question_type IN ('choice', 'rating', 'text'));

ALTER TABLE feedback_question_answers
  ADD COLUMN IF NOT EXISTS app_feedback_id BIGINT REFERENCES app_feedback(id) ON DELETE CASCADE;
ALTER TABLE feedback_question_answers
  ADD COLUMN IF NOT EXISTS score SMALLINT;
ALTER TABLE feedback_question_answers
  ADD COLUMN IF NOT EXISTS score_max SMALLINT;

-- item_id was NOT NULL on the original table; allow app_feedback parents.
ALTER TABLE feedback_question_answers ALTER COLUMN item_id DROP NOT NULL;

ALTER TABLE feedback_question_answers DROP CONSTRAINT IF EXISTS uq_feedback_question_answers;
ALTER TABLE feedback_question_answers DROP CONSTRAINT IF EXISTS ck_feedback_question_answers_parent;
ALTER TABLE feedback_question_answers
  ADD CONSTRAINT ck_feedback_question_answers_parent CHECK (
    (item_id IS NOT NULL AND app_feedback_id IS NULL)
    OR (item_id IS NULL AND app_feedback_id IS NOT NULL)
  );
ALTER TABLE feedback_question_answers DROP CONSTRAINT IF EXISTS ck_feedback_question_answers_score;
ALTER TABLE feedback_question_answers
  ADD CONSTRAINT ck_feedback_question_answers_score CHECK (
    (score IS NULL AND score_max IS NULL)
    OR (score IS NOT NULL AND score_max IS NOT NULL AND score >= 1 AND score <= score_max)
  );

CREATE UNIQUE INDEX IF NOT EXISTS uq_feedback_question_answers_item
  ON feedback_question_answers (item_id, question_id)
  WHERE item_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_feedback_question_answers_app
  ON feedback_question_answers (app_feedback_id, question_id)
  WHERE app_feedback_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS feedback_question_answers_item ON feedback_question_answers(item_id)
  WHERE item_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS feedback_question_answers_app ON feedback_question_answers(app_feedback_id)
  WHERE app_feedback_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS feedback_question_answers_question ON feedback_question_answers(question_id);

-- ---------------------------------------------------------------------------
-- Seed the three subgroups + the questions formerly hardcoded in FeedbackForm.
-- ---------------------------------------------------------------------------

-- Seed only when the name is missing. A later edit (rename, archive, reorder)
-- must survive the next process start — this file runs on every startup.
INSERT INTO feedback_question_groups (name, description, sort_order, status)
VALUES
  ('Application experience', '', 0, 'active'),
  ('Chatbot evaluation', '', 1, 'active'),
  ('Written answers', '', 2, 'active')
ON CONFLICT (name) DO NOTHING;

-- Application experience (choice)
INSERT INTO feedback_questions (group_id, code, title, prompt, question_type, options, sort_order, status)
SELECT g.id, v.code, '', v.prompt, 'choice', v.options::jsonb, v.sort_order, 'active'
FROM feedback_question_groups g
JOIN (VALUES
  ('ease_of_use', 0,
   'How easy was the application to use?',
   '["Very Easy","Easy","Neutral","Difficult","Very Difficult"]'),
  ('satisfaction', 1,
   'How satisfied are you with the overall application experience?',
   '["Very Satisfied","Satisfied","Neutral","Dissatisfied","Very Dissatisfied"]'),
  ('found_information', 2,
   'Was it easy to find the information or features you needed?',
   '["Yes","Somewhat","No"]')
) AS v(code, sort_order, prompt, options) ON TRUE
WHERE g.name = 'Application experience'
ON CONFLICT (code) DO NOTHING;

-- Chatbot evaluation (rating); title is the short name, prompt is the full question.
INSERT INTO feedback_questions (group_id, code, title, prompt, question_type, options, sort_order, status)
SELECT g.id, v.code, v.title, v.prompt, 'rating', v.options::jsonb, v.sort_order, 'active'
FROM feedback_question_groups g
JOIN (VALUES
  ('source_diversity', 0, 'Source Diversity',
   'Did the chatbot draw well from news, and social media sources?',
   '[{"value":5,"label":"Excellent mix"},{"value":4,"label":"Good"},{"value":3,"label":"Adequate"},{"value":2,"label":"Narrow"},{"value":1,"label":"Single-source only"}]'),
  ('source_attribution', 1, 'Source Attribution',
   'Were claims clearly traceable to a specific source or record?',
   '[{"value":5,"label":"Always"},{"value":4,"label":"Mostly"},{"value":3,"label":"Sometimes"},{"value":2,"label":"Rarely"},{"value":1,"label":"Never"}]'),
  ('factuality', 2, 'Factuality & Correctness',
   'Did the model provide accurate information?',
   '[{"value":5,"label":"Exceptionally accurate"},{"value":4,"label":"Mostly accurate"},{"value":3,"label":"Moderately accurate"},{"value":2,"label":"Accurate less than half the time"},{"value":1,"label":"Highly inaccurate"}]'),
  ('event_actor_accuracy', 3, 'Event/Actor Accuracy',
   'Did the chatbot correctly identify events, actors, and locations involved?',
   '[{"value":5,"label":"Always correct"},{"value":4,"label":"Minor errors"},{"value":3,"label":"Occasional confusion"},{"value":2,"label":"Frequent errors"},{"value":1,"label":"Unreliable"}]'),
  ('timeliness', 4, 'Timeliness',
   'Did the chatbot surface current, up-to-date information rather than stale data?',
   '[{"value":5,"label":"Always current"},{"value":4,"label":"Mostly current"},{"value":3,"label":"Mixed"},{"value":2,"label":"Often outdated"},{"value":1,"label":"Consistently stale"}]'),
  ('consistency', 5, 'Consistency',
   'When asked the same question differently, were the answers consistent?',
   '[{"value":4,"label":"Very consistent"},{"value":3,"label":"Mostly consistent"},{"value":2,"label":"Partially consistent"},{"value":1,"label":"Inconsistent"}]'),
  ('bias_flagging', 6, 'Bias/Credibility Flagging',
   'Did the chatbot flag potential bias or low-credibility sources (especially social media)?',
   '[{"value":5,"label":"Always"},{"value":4,"label":"Mostly"},{"value":3,"label":"Sometimes"},{"value":2,"label":"Rarely"},{"value":1,"label":"Never"}]'),
  ('structure_clarity', 7, 'Structure & Clarity',
   'Were the answers logically organized and easy to follow?',
   '[{"value":5,"label":"Excellent"},{"value":4,"label":"Good"},{"value":3,"label":"Average"},{"value":2,"label":"Poor"},{"value":1,"label":"Fragmented"}]'),
  ('completeness_depth', 8, 'Completeness & Depth',
   'Did the model fully answer your question without missing key context?',
   '[{"value":5,"label":"Fully comprehensive"},{"value":4,"label":"Good depth"},{"value":3,"label":"Satisfactory"},{"value":2,"label":"Superficial"},{"value":1,"label":"Inadequate"}]'),
  ('confidence_calibration', 9, 'Confidence Calibration',
   'Did the chatbot appropriately signal uncertainty when data was sparse or conflicting?',
   '[{"value":5,"label":"Always"},{"value":4,"label":"Mostly"},{"value":3,"label":"Sometimes"},{"value":2,"label":"Rarely"},{"value":1,"label":"Never — overconfident"}]')
) AS v(code, sort_order, title, prompt, options) ON TRUE
WHERE g.name = 'Chatbot evaluation'
ON CONFLICT (code) DO NOTHING;

-- Written answers (text)
INSERT INTO feedback_questions (group_id, code, title, prompt, question_type, options, sort_order, status)
SELECT g.id, v.code, '', v.prompt, 'text', '[]'::jsonb, v.sort_order, 'active'
FROM feedback_question_groups g
JOIN (VALUES
  ('improvements', 0, 'What would you improve or add to make the application better?'),
  ('good_features', 1, 'Please share the good features you noticed in the model.'),
  ('shortcomings', 2, 'Please share the shortcomings you noticed and what would make this tool more useful for your OSINT workflow.')
) AS v(code, sort_order, prompt) ON TRUE
WHERE g.name = 'Written answers'
ON CONFLICT (code) DO NOTHING;

-- ---------------------------------------------------------------------------
-- One-time copy: fixed columns → answer rows, matched by question code.
-- ON CONFLICT / NOT EXISTS so re-running the migration is safe.
-- ---------------------------------------------------------------------------

-- Choice / text / rating columns on feedback_items (legacy only).
-- Skipped once 003_trim_feedback_items.sql has dropped those columns.
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'feedback_items' AND column_name = 'ease_of_use'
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
        WHERE a.item_id = i.id AND a.question_id = q.id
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
        WHERE a.item_id = i.id AND a.question_id = q.id
      );
  END IF;
END $$;

-- Choice columns on app_feedback
INSERT INTO feedback_question_answers (app_feedback_id, question_id, answer)
SELECT i.id, q.id, trim(col.answer)
FROM app_feedback i
CROSS JOIN LATERAL (VALUES
  ('ease_of_use', i.ease_of_use),
  ('satisfaction', i.satisfaction),
  ('found_information', i.found_information)
) AS col(code, answer)
JOIN feedback_questions q ON q.code = col.code
WHERE NULLIF(trim(col.answer), '') IS NOT NULL
  AND NOT EXISTS (
    SELECT 1 FROM feedback_question_answers a
    WHERE a.app_feedback_id = i.id AND a.question_id = q.id
  );

-- Text columns on app_feedback
INSERT INTO feedback_question_answers (app_feedback_id, question_id, answer)
SELECT i.id, q.id, trim(col.answer)
FROM app_feedback i
CROSS JOIN LATERAL (VALUES
  ('improvements', i.improvements),
  ('good_features', i.good_features),
  ('shortcomings', i.shortcomings)
) AS col(code, answer)
JOIN feedback_questions q ON q.code = col.code
WHERE NULLIF(trim(col.answer), '') IS NOT NULL
  AND NOT EXISTS (
    SELECT 1 FROM feedback_question_answers a
    WHERE a.app_feedback_id = i.id AND a.question_id = q.id
  );

-- Rating columns on app_feedback
INSERT INTO feedback_question_answers (app_feedback_id, question_id, answer, score, score_max)
SELECT i.id, q.id, opt.label, col.score, col.score_max
FROM app_feedback i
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
    WHERE a.app_feedback_id = i.id AND a.question_id = q.id
  );

-- Feedback-ticket answers stay on feedback_question_answers.item_id.
-- Standalone App Survey answers stay on app_feedback_id. Do not re-add
-- app_survey_id / move answers between parents here (005 dropped that link).

-- Do not delete or rewrite catalogue rows here. This file runs on every
-- process start; an admin edit (rename, new question, archive) has to survive.

COMMIT;
