-- OUR landing DB only: an owner group for the news lane's ACLED tables (the ACLED import runs DDL on them),
-- the same owner-group pattern as social_crawl_owner / adsb_crawl_owner.
DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'news_crawl_owner') THEN CREATE ROLE news_crawl_owner NOLOGIN; END IF; END $$;
GRANT news_crawl_owner TO collector_news;
GRANT USAGE, CREATE ON SCHEMA raw TO news_crawl_owner;
SELECT format('ALTER TABLE raw.%I OWNER TO news_crawl_owner', tablename)
  FROM pg_tables WHERE schemaname = 'raw' AND tablename LIKE 'acled%' \gexec
SELECT tablename || ' ' || tableowner FROM pg_tables WHERE schemaname = 'raw' AND tablename LIKE 'acled%';
