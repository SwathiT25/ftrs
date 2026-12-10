-- The ONLY tables this service owns: its run ledger, delivery idempotency keys, dead letters and operator controls.
-- No business data lives here; delivered data belongs to the receiving package.
CREATE TABLE IF NOT EXISTS runs (
  run_id        INTEGER PRIMARY KEY AUTOINCREMENT,
  feed          TEXT NOT NULL,
  window_start  TEXT,
  window_end    TEXT,
  status        TEXT NOT NULL,            -- running | ok | partial | failed
  started_at    TEXT NOT NULL,
  finished_at   TEXT,
  rows_in       INTEGER NOT NULL DEFAULT 0,
  rows_out      INTEGER NOT NULL DEFAULT 0,
  error         TEXT,
  stages_json   TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS runs_feed_started ON runs(feed, started_at);
CREATE TABLE IF NOT EXISTS delivered_units (
  feed         TEXT NOT NULL,
  unit_key     TEXT NOT NULL,
  run_id       INTEGER NOT NULL,
  delivered_at TEXT NOT NULL,
  PRIMARY KEY (feed, unit_key)
);
CREATE TABLE IF NOT EXISTS dead_letters (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  feed         TEXT NOT NULL,
  unit_key     TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  error        TEXT NOT NULL,
  attempts     INTEGER NOT NULL,
  created_at   TEXT NOT NULL,
  resolved_at  TEXT
);
CREATE TABLE IF NOT EXISTS controls (
  feed   TEXT PRIMARY KEY,
  paused INTEGER NOT NULL DEFAULT 0,
  run_now INTEGER NOT NULL DEFAULT 0
);

-- Trigger requests: one row per "run this feed now" (API, operator or the owner). The id is what a caller polls.
CREATE TABLE IF NOT EXISTS requests (
  request_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  feed         TEXT NOT NULL,
  options_json TEXT NOT NULL DEFAULT '{}',
  status       TEXT NOT NULL,            -- queued | running | done | cancelled
  requested_at TEXT NOT NULL,
  requested_by TEXT,
  taken_at     TEXT,
  run_id       INTEGER
);
CREATE INDEX IF NOT EXISTS requests_feed_status ON requests(feed, status);
