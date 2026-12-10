-- Per-lane database roles for the crawler service (plan 15 D6, gap G-51). ADDITIVE ONLY:
-- creates new NON-superuser roles; does NOT alter, rotate or drop any existing account, so today's jobs keep working.
-- Passwords are NOT in this file: set them afterwards with \password <role> (psql prompts, nothing in history),
-- store them only in the deploy secrets (SOPS). Run as the DBA, per database, after the user's explicit "yes".
--   psql -d shaktidb_news   -v lane_schema=raw    -v lane_role=collector_news   -f lane_roles.sql
--   psql -d shaktidb_social -v lane_schema=public -v lane_role=collector_social -f lane_roles.sql \
--        -v lane_tables="$(cat social_tables.regex)" -v lane_exclude="$(cat social_exclude.regex)" -v lane_owner_group=social_crawl_owner -v lane_functions='^(clean_text_content|trg_clean_.*)$'
--   psql -d shaktidb_flight -v lane_schema=flight_tracking_adsb -v lane_role=collector_adsb -f lane_roles.sql \
--        -v lane_owner_group=adsb_crawl_owner -v 'lane_extra_views=^public\.tactical_flights$'
-- Options (all optional):
--   lane_search_path   default "<lane_schema>, public": SATP uses unqualified names and today gets raw,public from its
--                      DSN (G-62); without it a new role would write into public.
--   lane_tables        regex of the tables the lane may write (default: every table in the schema). Social shares
--                      `public` with app tables (users, chat sessions, summarizer): restrict it to the crawler's tables.
--   lane_exclude       regex of tables never granted even if lane_tables matches (default: none).
--   lane_owner_group   G-65: the crawlers run DDL on every start (CREATE TABLE/INDEX IF NOT EXISTS, ALTER TABLE ADD
--                      COLUMN IF NOT EXISTS, CREATE OR REPLACE FUNCTION/TRIGGER), and Postgres demands OWNERSHIP before
--                      it looks at IF NOT EXISTS. With this option the lane's tables (and lane_functions) are handed to
--                      a NOLOGIN group role and the lane role is made a member, so that start-up DDL keeps working.
--                      ALTER ... OWNER takes a brief ACCESS EXCLUSIVE lock per table: run in a quiet window
--                      (lock_timeout below makes it fail fast instead of queueing behind a long query; re-run).
--                      The previous owner stays able to do DDL (it is made a member too, unless it is a superuser).
-- Dry run: wrap in BEGIN; ... ROLLBACK; (lane_roles_dryrun.sh does that).
\set ON_ERROR_STOP on
\if :{?lane_role}
\else
  \set lane_role collector_:lane_schema
\endif
\if :{?lane_search_path}
\else
  \set lane_search_path :lane_schema', public'
\endif
\if :{?lane_tables}
\else
  \set lane_tables '.*'
\endif
\if :{?lane_exclude}
\else
  \set lane_exclude '^$'
\endif
SET lock_timeout = '5s';
SELECT format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 60', :'lane_role')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'lane_role') \gexec
SELECT format('ALTER ROLE %I SET statement_timeout = %L', :'lane_role', '30min') \gexec
SELECT format('ALTER ROLE %I SET search_path = %s', :'lane_role', :'lane_search_path') \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), :'lane_role') \gexec
SELECT format('GRANT USAGE ON SCHEMA %I TO %I', :'lane_schema', :'lane_role') \gexec
-- the lane's tables only (partitioned parents and their partitions included)
SELECT format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE %I.%I TO %I', n.nspname, c.relname, :'lane_role')
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = :'lane_schema' AND c.relkind IN ('r', 'p') AND c.relname ~ :'lane_tables' AND c.relname !~ :'lane_exclude'
ORDER BY c.relname \gexec
SELECT format('GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA %I TO %I', :'lane_schema', :'lane_role') \gexec
-- CREATE on the schema: the crawlers create monthly log partitions and their own new tables; remove in v1.1
SELECT format('GRANT CREATE ON SCHEMA %I TO %I', :'lane_schema', :'lane_role') \gexec
\if :{?lane_owner_group}
  SELECT format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'lane_owner_group')
  WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'lane_owner_group') \gexec
  SELECT format('GRANT USAGE, CREATE ON SCHEMA %I TO %I', :'lane_schema', :'lane_owner_group') \gexec
  -- previous owners keep their DDL rights through membership (superusers need nothing)
  SELECT DISTINCT format('GRANT %I TO %I', :'lane_owner_group', r.rolname)
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_roles r ON r.oid = c.relowner
  WHERE n.nspname = :'lane_schema' AND c.relkind IN ('r', 'p') AND c.relname ~ :'lane_tables' AND c.relname !~ :'lane_exclude'
    AND NOT r.rolsuper AND r.rolname <> :'lane_owner_group' \gexec
  SELECT format('GRANT %I TO %I', :'lane_owner_group', :'lane_role') \gexec
  SELECT format('ALTER TABLE %I.%I OWNER TO %I', n.nspname, c.relname, :'lane_owner_group')
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname = :'lane_schema' AND c.relkind IN ('r', 'p') AND c.relname ~ :'lane_tables' AND c.relname !~ :'lane_exclude'
  ORDER BY c.relname \gexec
  \if :{?lane_extra_views}
    -- views OUTSIDE the lane schema that the crawler re-creates at start (ADS-B: public.tactical_flights), as a regex
    -- over "schema.view"; the group gets CREATE on those schemas, nothing else there
    SELECT DISTINCT format('GRANT USAGE, CREATE ON SCHEMA %I TO %I', n.nspname, :'lane_owner_group')
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind = 'v' AND (n.nspname || '.' || c.relname) ~ :'lane_extra_views' \gexec
    SELECT format('ALTER VIEW %I.%I OWNER TO %I', n.nspname, c.relname, :'lane_owner_group')
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind = 'v' AND (n.nspname || '.' || c.relname) ~ :'lane_extra_views' \gexec
  \endif
  \if :{?lane_functions}
    SELECT format('ALTER FUNCTION %s OWNER TO %I', p.oid::regprocedure, :'lane_owner_group')
    FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname = :'lane_schema' AND p.proname ~ :'lane_functions' \gexec
  \endif
\else
  -- without an owner group: tables the crawlers create later need the same rights
  SELECT format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I', :'lane_schema', :'lane_role') \gexec
\endif
-- deliberately NOT granted: other schemas (tmc, news_engine, app tables), superuser, COPY ... PROGRAM, pg_read_server_files
