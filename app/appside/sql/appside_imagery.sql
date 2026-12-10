-- App side, app_imagery DB: the imagery forwarder's account (importer/imagery_forward.py). Reads the replicated units,
-- keeps its own "what was forwarded" table in schema appside. No other rights.
-- psql -d app_imagery -v pw=... -f sql/appside_imagery.sql
\set ON_ERROR_STOP on
SELECT format('CREATE ROLE appside_imagery LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD %L', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'appside_imagery') \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO appside_imagery', current_database()) \gexec
GRANT USAGE ON SCHEMA imagery_in TO appside_imagery;
GRANT SELECT ON imagery_in.units TO appside_imagery;
CREATE SCHEMA IF NOT EXISTS appside AUTHORIZATION appside_imagery;
