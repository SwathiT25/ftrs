-- App side, app copy of the social DB: the translation worker's account (enrich/social_translate.py).
-- It may read the crawl tables and write ONLY their enrichment columns (language, detected_language, translated_*); it owns
-- translation_logs (the vendored code ALTERs it and creates its indexes), which is no longer replicated from landing.
-- psql -d app_social -v pw=... -f sql/appside_social_translate.sql            (idempotent)
\set ON_ERROR_STOP on
SELECT format('CREATE ROLE appside_translate LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD %L', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'appside_translate') \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO appside_translate', current_database()) \gexec
GRANT USAGE ON SCHEMA public TO appside_translate;
-- the vendored code runs CREATE TABLE/INDEX IF NOT EXISTS for translation_logs on every run; PostgreSQL checks CREATE on
-- the schema even when the table exists. App copy only (never on landing, never on production).
GRANT CREATE ON SCHEMA public TO appside_translate;
ALTER TABLE public.translation_logs OWNER TO appside_translate;
-- the catalog DDL creates its id sequence separately, so the table's owner change does not carry it
SELECT format('ALTER SEQUENCE %s OWNER TO appside_translate', 'public.translation_logs_id_seq')
WHERE to_regclass('public.translation_logs_id_seq') IS NOT NULL \gexec
SELECT format('GRANT SELECT ON public.%I TO appside_translate', c.relname),
       format('GRANT UPDATE (%s) ON public.%I TO appside_translate',
              string_agg(quote_ident(a.attname), ', ' ORDER BY a.attnum), c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition AND (a.attname IN ('language', 'detected_language') OR a.attname LIKE 'translated\_%')
GROUP BY c.relname \gexec
