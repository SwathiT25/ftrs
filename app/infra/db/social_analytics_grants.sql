-- Grants for the social-analytics feed (processing/jobs/social_analytics.sh, role preproc) on OUR landing_social database.
-- Run once as the landing DB owner (never on a production database):
--   psql -d landing_social -v ON_ERROR_STOP=1 -f infra/db/social_analytics_grants.sql
-- Why CREATE on the schema: the job runs CREATE TABLE/INDEX IF NOT EXISTS on every run (processing/social_analytics/schema.py),
-- and PostgreSQL authorises that as CREATE on the schema even when the table exists. It creates only its own derived tables
-- (metrics_daily, post_enrichment, cross_platform_*, entity_*, ...; the list is in processing_grants.sql 3c); the crawlers' tables
-- stay as they are (preproc keeps only SELECT + the enrichment-column UPDATEs on those).
-- The app (role app_service) reads those tables for Social Media > Trending / Sentiment / Viral / Spread / Entity Tracking.
GRANT CONNECT ON DATABASE landing_social TO preproc;
GRANT USAGE, CREATE ON SCHEMA public TO preproc;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO preproc;
ALTER DEFAULT PRIVILEGES FOR ROLE preproc IN SCHEMA public GRANT SELECT ON TABLES TO app_service;
-- tables preproc already created before this ran
DO $$
DECLARE t text;
BEGIN
  FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tableowner = 'preproc' LOOP
    EXECUTE format('GRANT SELECT ON public.%I TO app_service', t);
  END LOOP;
END $$;
