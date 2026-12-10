-- Run on the app copy's SOCIAL database (app_social locally). The indexer reads the replicated social crawl tables;
-- the roles themselves are created by appside_schema.sql (roles are per cluster, grants are per database).
\set ON_ERROR_STOP on
GRANT USAGE ON SCHEMA public TO appside_indexer;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO appside_indexer;
