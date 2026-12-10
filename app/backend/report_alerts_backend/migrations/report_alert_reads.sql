-- Which Report Generator alerts (alert-session runs, News and Social) each account has SEEN. One row per
-- (account, source, run); an alert is unseen until its owner opens it or marks it. Kept in the news database next to
-- app_users. Idempotent: safe to run on every start. The one-time seeding (everything that existed before counts as
-- seen) is done by store.ensure_schema, tracked in report_alert_meta.
BEGIN;
CREATE TABLE IF NOT EXISTS report_alert_reads (
    user_id  BIGINT      NOT NULL,
    source   TEXT        NOT NULL CHECK (source IN ('news', 'social')),
    run_id   TEXT        NOT NULL,      -- News run ids are numbers, Social run ids are hex strings: kept as text
    seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, source, run_id)
);
-- A first version of this table used BIGINT for run_id (Social ids are not numbers): convert it in place, idempotent.
ALTER TABLE report_alert_reads ALTER COLUMN run_id TYPE TEXT USING run_id::text;
CREATE TABLE IF NOT EXISTS report_alert_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
COMMIT;
