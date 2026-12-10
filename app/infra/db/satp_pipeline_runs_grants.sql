-- Run as the table owner (landing) on landing_news. Idempotent.
-- Why: the SATP crawler (collector_news) INSERTs into raw.pipeline_runs, whose run_id comes from
-- raw.pipeline_runs_run_id_seq1. collector_news has INSERT on the table but no USAGE on the sequence,
-- so audit_trail.start_run() fails and returns -1: no run row, pipeline_logs.run_id NULL, and
-- News Monitoring shows SATP "Not reporting".
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA raw TO collector_news;
ALTER DEFAULT PRIVILEGES FOR ROLE landing IN SCHEMA raw GRANT USAGE, SELECT ON SEQUENCES TO collector_news;
-- verify: select has_sequence_privilege('collector_news','raw.pipeline_runs_run_id_seq1','USAGE');  -- expect t
