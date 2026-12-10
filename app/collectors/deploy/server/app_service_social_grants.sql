-- landing_social: the app account (app_service) keeps full rights on ITS OWN tables (users, social_* chat history, sm_*)
-- but on crawler tables it may only READ, except the few the app really writes (control of what the crawler collects
-- = monitor_targets, plus app-side bookkeeping tables that were created on the crawler side). Before this it was a member
-- of social_crawl_owner, so it could alter or drop any crawler table.
-- Run as the landing superuser:  psql -d landing_social -f app_service_social_grants.sql   (idempotent)
-- Rollback:  GRANT social_crawl_owner TO app_service;
\set ON_ERROR_STOP on
BEGIN;
REVOKE social_crawl_owner FROM app_service;
DO $$
DECLARE t record;
BEGIN
  FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tableowner <> 'app_service' LOOP
    EXECUTE format('REVOKE INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON public.%I FROM app_service', t.tablename);
    EXECUTE format('GRANT SELECT ON public.%I TO app_service', t.tablename);
  END LOOP;
  FOR t IN SELECT unnest(ARRAY['monitor_targets', 'alert_emails', 'sent_pipeline_alerts', 'translation_logs',
                               'scraper_runs', 'weibo_pipeline_runs',
                               'user_entity_watchlist', 'entity_corrections_audit', 'entity_risk_profiles',
                               'target_metadata']) AS tablename LOOP
    IF to_regclass('public.' || t.tablename) IS NOT NULL THEN
      EXECUTE format('GRANT INSERT, UPDATE, DELETE ON public.%I TO app_service', t.tablename);
    END IF;
  END LOOP;
END $$;
GRANT USAGE, CREATE ON SCHEMA public TO app_service;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO app_service;
ALTER DEFAULT PRIVILEGES FOR ROLE social_crawl_owner IN SCHEMA public GRANT SELECT ON TABLES TO app_service;
ALTER DEFAULT PRIVILEGES FOR ROLE collector_social IN SCHEMA public GRANT SELECT ON TABLES TO app_service;
COMMIT;
SELECT 'app_service can write crawler tables: ' || string_agg(tablename, ', ' ORDER BY tablename)
FROM (SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tableowner <> 'app_service' OFFSET 0) t
WHERE has_table_privilege('app_service', format('public.%I', tablename), 'INSERT');
