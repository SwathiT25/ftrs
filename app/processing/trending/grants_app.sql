-- Run ONCE as `preproc` (the processing role; it owns schema news_engine because the engine creates it) after the first engine cycle,
-- or any time: idempotent. Lets the Fortress app role read the engine's tables, and own-write the one table the app itself writes.
--   psql "host=... dbname=landing_news user=preproc" -f processing/trending/grants_app.sql
CREATE SCHEMA IF NOT EXISTS news_engine;
GRANT USAGE ON SCHEMA news_engine TO app_service;
GRANT SELECT ON ALL TABLES IN SCHEMA news_engine TO app_service;
ALTER DEFAULT PRIVILEGES FOR ROLE preproc IN SCHEMA news_engine GRANT SELECT ON TABLES TO app_service;

-- bell_feedback: the Trending bell's thumbs up/down. The app (trending_backend/lib/news_feedback.py) runs CREATE TABLE IF NOT EXISTS on first
-- vote, which app_service cannot do in a schema it does not own, so create it here and grant DML.
CREATE TABLE IF NOT EXISTS news_engine.bell_feedback (
  user_key text NOT NULL, story_id text NOT NULL, day date NOT NULL,
  vote smallint NOT NULL, reasons text,
  country text, tax text, keyword text, period text, rank integer,
  title text, phase text, n_articles integer, n_publishers integer, latest_activity timestamptz, summary_by text, sources text,
  snap text, created_at timestamptz, updated_at timestamptz, comment text,
  PRIMARY KEY (user_key, story_id, day));
CREATE INDEX IF NOT EXISTS bell_feedback_day ON news_engine.bell_feedback (day);
GRANT INSERT, UPDATE, DELETE ON news_engine.bell_feedback TO app_service;
