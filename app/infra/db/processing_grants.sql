-- Grants for the PROCESSING zone (GPU server) on the Chaisvr test/landing databases. Run by the DB admin on Chaisvr
-- (pg_hba rejects landing_admin from the GPU server on purpose, so this is NOT run from there). Idempotent, additive only:
-- no ownership change, no role altered or dropped, no row written. Rehearse first:  BEGIN; \i this file; ROLLBACK;
--
--   psql -d landing_news   -v ON_ERROR_STOP=1 -v part=news   -f infra/db/processing_grants.sql
--   psql -d landing_social -v ON_ERROR_STOP=1 -v part=social -f infra/db/processing_grants.sql
--   (optional, DBA decision, see section 3)  ... -v part=social -v translation_logs_ddl=1
--
-- Who writes what (all through the existing role `preproc`, one credential for the processing zone, as GTM already uses):
--   landing_news  : raw.article_publication_metadata  (trusted-pubmeta), raw.gdelt_translated + raw.trustedsource_translated (translate-news),
--                   schema news_engine (Trending; preproc already has CREATE on the database, so it creates the schema itself)
--   landing_social: ONLY the enrichment columns language / detected_language / translated_* / embedding (+ translation_logs, section 3)
\set ON_ERROR_STOP on
\if :{?part}
\else
  \echo 'set -v part=news or -v part=social'
  \quit
\endif
SELECT :'part' = 'news' AS is_news, :'part' = 'social' AS is_social \gset

\if :is_news
-- 1. news: the three tables the processing jobs write (SELECT on raw is already granted to preproc)
GRANT INSERT, UPDATE ON raw.article_publication_metadata, raw.gdelt_translated, raw.trustedsource_translated TO preproc;
-- serial/identity sequences behind those tables (a serial insert needs USAGE on its sequence; harmless for identity columns)
SELECT format('GRANT USAGE, SELECT ON SEQUENCE %I.%I TO preproc', sn.nspname, s.relname)
  FROM pg_class s JOIN pg_namespace sn ON sn.oid = s.relnamespace
  JOIN pg_depend d ON d.objid = s.oid AND d.deptype IN ('a', 'i')
 WHERE s.relkind = 'S'
   AND d.refobjid IN ('raw.article_publication_metadata'::regclass, 'raw.gdelt_translated'::regclass, 'raw.trustedsource_translated'::regclass) \gexec
-- 2. the app reads Trending's output: schema news_engine is created by the engine (role preproc), which also grants app_service
--    (processing/trending/bootstrap_grants.sql). Nothing to do here; kept as a note so nobody grants it twice.
\endif

\if :is_social
-- 3a. enrichment columns only. SELECT for reading the rows, column-level UPDATE for what the workers write.
GRANT CONNECT ON DATABASE landing_social TO preproc;
GRANT USAGE ON SCHEMA public TO preproc;
SELECT format('GRANT SELECT ON public.%I TO preproc', c.relname),
       format('GRANT UPDATE (%s) ON public.%I TO preproc', string_agg(quote_ident(a.attname), ', ' ORDER BY a.attnum), c.relname)
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
  JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
 WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition
   AND (a.attname IN ('language', 'detected_language', 'embedding', 'entities', 'topic', 'subtopic') OR a.attname LIKE 'translated\_%')
 GROUP BY c.relname \gexec
-- 3b. the vendored translator logs to translation_logs: INSERT, and it runs CREATE TABLE/INDEX IF NOT EXISTS on every start, which
--     PostgreSQL authorises as CREATE on the SCHEMA even when the table exists. Landing is the crawlers' database, so this widening is
--     opt-in (-v translation_logs_ddl=1); without it the worker's logging step fails and the translator must be run with
--     TRANSLATION_LOG_TO_DB=0 (see processing/README.md).
GRANT SELECT, INSERT ON public.translation_logs TO preproc;
SELECT format('GRANT USAGE, SELECT ON SEQUENCE %s TO preproc', 'public.translation_logs_id_seq') WHERE to_regclass('public.translation_logs_id_seq') IS NOT NULL \gexec
-- 3c. social-analytics derived tables (owned/updated by processing/social_analytics, read-only for app_service).
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY[
    'analytics_pipeline_runs',
    'post_enrichment',
    'comment_enrichment',
    'metrics_daily',
    'audience_metrics_daily',
    'alert_candidates',
    'burst_episodes',
    'cross_platform_stories',
    'cross_platform_posts',
    'cross_platform_url_links',
    'cross_platform_url_posts',
    'cross_platform_semantic_events',
    'cross_platform_semantic_posts',
    'entity_tracking_summary',
    'entity_aggregate_rollup',
    'entity_risk_profiles'
  ] LOOP
    IF to_regclass('public.' || t) IS NOT NULL THEN
      EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON public.%I TO preproc', t);
    END IF;
  END LOOP;
END $$;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO preproc;
\if :{?translation_logs_ddl}
GRANT CREATE ON SCHEMA public TO preproc;
\endif
\endif
