-- RTM management beside customer feedback.
-- Status rows gain two applicability flags. Existing rows stay on feedback.
-- Open, In Progress and Closed are also offered on RTM, once, so a later
-- edit of those checkboxes is not reset on the next process start.
-- Idempotent. Applied on process start after 010_*.

BEGIN;

ALTER TABLE feedback_statuses
  ADD COLUMN IF NOT EXISTS applies_to_feedback BOOLEAN NOT NULL DEFAULT true;

ALTER TABLE feedback_statuses
  ADD COLUMN IF NOT EXISTS applies_to_rtm BOOLEAN NOT NULL DEFAULT false;

UPDATE feedback_statuses
SET applies_to_rtm = true
WHERE lower(btrim(name)) IN ('open', 'in progress', 'closed')
  AND NOT EXISTS (SELECT 1 FROM feedback_statuses WHERE applies_to_rtm);

CREATE TABLE IF NOT EXISTS rtm_phases (
    id            BIGSERIAL PRIMARY KEY,
    code          TEXT NOT NULL,
    name          TEXT NOT NULL DEFAULT '',
    description   TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'active',
    sort_order    INTEGER NOT NULL DEFAULT 0,
    created_by_id BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_rtm_phases_code UNIQUE (code),
    CONSTRAINT ck_rtm_phases_status CHECK (status IN ('active', 'archived'))
);

CREATE INDEX IF NOT EXISTS rtm_phases_status ON rtm_phases(status, sort_order, code);

INSERT INTO rtm_phases (code, name, description, sort_order)
SELECT v.code, v.name, v.description, v.sort_order
FROM (VALUES
    ('M1', 'Milestone 1', 'Requirements whose number appears in the compliance-matrix milestone column.', 10),
    ('M2', 'Milestone 2', '', 20),
    ('M3', 'Milestone 3', '', 30),
    ('M4', 'Milestone 4', '', 40),
    ('M5', 'Milestone 5', '', 50)
) AS v(code, name, description, sort_order)
WHERE NOT EXISTS (SELECT 1 FROM rtm_phases p WHERE p.code = v.code);

CREATE TABLE IF NOT EXISTS rtm_items (
    id                  BIGSERIAL PRIMARY KEY,
    rtm_no              INTEGER NOT NULL,
    rsqr_ref            TEXT NOT NULL DEFAULT '',
    feature             TEXT NOT NULL DEFAULT '',
    category            TEXT NOT NULL DEFAULT '',
    requirement_text    TEXT NOT NULL DEFAULT '',
    delivery_notes      TEXT NOT NULL DEFAULT '',
    phase_id            BIGINT REFERENCES rtm_phases(id) ON DELETE SET NULL,
    development_status  TEXT NOT NULL DEFAULT 'Open',
    status_started_on   DATE,
    opened_on           DATE,
    deadline_date       DATE,
    developer_remarks   TEXT NOT NULL DEFAULT '',
    general_remarks     TEXT NOT NULL DEFAULT '',
    test_cases          TEXT NOT NULL DEFAULT '',
    closed_on           DATE,
    created_by_id       BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_rtm_items_no UNIQUE (rtm_no)
);

CREATE INDEX IF NOT EXISTS rtm_items_phase ON rtm_items(phase_id, rtm_no);
CREATE INDEX IF NOT EXISTS rtm_items_status ON rtm_items(development_status, rtm_no);
CREATE INDEX IF NOT EXISTS rtm_items_category ON rtm_items(category, rtm_no);

ALTER TABLE rtm_items
  ADD COLUMN IF NOT EXISTS test_cases TEXT NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS rtm_status_history (
    id                 BIGSERIAL PRIMARY KEY,
    rtm_item_id        BIGINT NOT NULL REFERENCES rtm_items(id) ON DELETE CASCADE,
    status             TEXT NOT NULL,
    previous_status    TEXT,
    developer_remarks  TEXT NOT NULL DEFAULT '',
    started_on         DATE,
    actor_user_id      BIGINT REFERENCES app_users(id) ON DELETE SET NULL,
    actor_username     TEXT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS rtm_status_history_item
  ON rtm_status_history(rtm_item_id, created_at DESC, id DESC);

COMMIT;
