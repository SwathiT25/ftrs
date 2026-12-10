-- App side, app copy of the social DB: the embedding worker's account (enrich/social_embed.py). Reads the crawl tables
-- and writes ONLY their `embedding` column. psql -d app_social -v pw=... -f sql/appside_social_embed.sql   (idempotent)
\set ON_ERROR_STOP on
SELECT format('CREATE ROLE appside_embed LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD %L', :'pw')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'appside_embed') \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO appside_embed', current_database()) \gexec
GRANT USAGE ON SCHEMA public TO appside_embed;
SELECT format('GRANT SELECT ON public.%I TO appside_embed', c.relname),
       format('GRANT UPDATE (embedding) ON public.%I TO appside_embed', c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'embedding' AND NOT a.attisdropped
WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition \gexec
