-- App side (air-gapped) schema for the importer workers. Runs on the APP copy only (app-pg locally), never on landing,
-- never on production. Idempotent. psql -d app_news -f appside_schema.sql
\set ON_ERROR_STOP on
CREATE SCHEMA IF NOT EXISTS appside;   -- worker state
CREATE SCHEMA IF NOT EXISTS clean;     -- what the app (and its LLM prompts) may read

CREATE TABLE IF NOT EXISTS appside.watermarks (
  source_table text PRIMARY KEY,           -- e.g. raw.scraped_articles
  last_seq     bigint NOT NULL DEFAULT 0,  -- highest _ingest_seq imported (the envelope's monotonic id)
  rows_in      bigint NOT NULL DEFAULT 0,
  rows_clean   bigint NOT NULL DEFAULT 0,
  rows_quarantined bigint NOT NULL DEFAULT 0,
  updated_at   timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS appside.quarantine (
  source_table text NOT NULL,
  source_seq   bigint NOT NULL,
  natural_key  text,
  flags        text[] NOT NULL,
  run_id       bigint,                     -- the crawler run that brought it (envelope _run_id)
  feed         text,
  quarantined_at timestamptz NOT NULL DEFAULT now(),
  reviewed     boolean NOT NULL DEFAULT false,
  PRIMARY KEY (source_table, source_seq));

CREATE TABLE IF NOT EXISTS clean.news_articles (
  source_url    text PRIMARY KEY,
  source_table  text NOT NULL,            -- raw.scraped_articles | raw.scraped_articles_trusted | ...
  globaleventid bigint,
  title         text,
  content       text,
  flags         text[] NOT NULL DEFAULT '{}',
  content_hash  text,                     -- envelope _content_hash: same article seen twice = same hash
  collected_at  timestamptz,
  run_id        bigint,
  feed          text,
  source_seq    bigint NOT NULL,
  imported_at   timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS news_articles_collected ON clean.news_articles (collected_at);

-- the importer's own role: reads the replicated raw tables, writes only appside/clean
DO $$BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'appside_importer') THEN
  CREATE ROLE appside_importer LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE; END IF; END$$;
GRANT USAGE ON SCHEMA raw TO appside_importer;
GRANT SELECT ON ALL TABLES IN SCHEMA raw TO appside_importer;
GRANT USAGE ON SCHEMA appside, clean TO appside_importer;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA appside, clean TO appside_importer;

-- the GDELT indexer's role: read-only (raw for GKG/events/mentions joins, clean for the sanitized text);
-- it writes only to OpenSearch, never to this database
DO $$BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'appside_indexer') THEN
  CREATE ROLE appside_indexer LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE; END IF; END$$;
ALTER ROLE appside_indexer SET default_transaction_read_only = on;
GRANT USAGE ON SCHEMA raw, clean TO appside_indexer;
GRANT SELECT ON ALL TABLES IN SCHEMA raw, clean TO appside_indexer;
