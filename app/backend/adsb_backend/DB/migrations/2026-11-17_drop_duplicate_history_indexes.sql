-- Drop three tactical_flight_history indexes that duplicated idx_tfh_* indexes (same definition).
-- The idx_tfh_* copies were created by hand on the live DB and the planner used only those;
-- the idx_fh_* copies (from 01-schema.sql) had 0 scans since August. Freed ~9.6 GB.
-- Live DB only: a fresh build from 01-schema.sql creates just the idx_fh_* set, so no duplicates there.
-- Run each statement on its own (CONCURRENTLY cannot run inside a transaction block). Safe to re-run.
DROP INDEX CONCURRENTLY IF EXISTS flight_tracking_adsb.idx_fh_hex_ts;    -- dup of idx_tfh_hex_ts
DROP INDEX CONCURRENTLY IF EXISTS flight_tracking_adsb.idx_fh_callsign;  -- dup of idx_tfh_callsign_ts
DROP INDEX CONCURRENTLY IF EXISTS flight_tracking_adsb.idx_fh_ts;        -- dup of idx_tfh_timestamp
