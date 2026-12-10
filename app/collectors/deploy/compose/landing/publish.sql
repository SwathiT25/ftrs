-- v2 landing: what crosses the air gap. One publication per landing DB; the air-gapped side subscribes (pulls).
-- Only crawl tables are published (publish_tables / publish_exclude regexes); app tables that the v1 crawler code still
-- reads (ADS-B rules, user areas) stay local to landing and are never sent across.
-- Partitioned tables are published through their root, so new monthly partitions are covered without changes.
-- psql -v lane_schema=raw -v publish_tables='.*' -v publish_exclude='^(users|url_cache)$' -f publish.sql   (idempotent)
\set ON_ERROR_STOP on
\if :{?publish_exclude}
\else
  \set publish_exclude '^$'
\endif
SELECT 'CREATE PUBLICATION landing_pub WITH (publish = ''insert, update, delete'', publish_via_partition_root = true)'
WHERE NOT EXISTS (SELECT 1 FROM pg_publication WHERE pubname = 'landing_pub') \gexec
SELECT format('ALTER PUBLICATION landing_pub ADD TABLE %I.%I', n.nspname, c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = :'lane_schema' AND c.relkind IN ('r', 'p') AND NOT c.relispartition
  AND c.relname ~ :'publish_tables' AND c.relname !~ :'publish_exclude'
  AND NOT EXISTS (SELECT 1 FROM pg_publication_tables pt WHERE pt.pubname = 'landing_pub'
                    AND pt.schemaname = n.nspname AND pt.tablename = c.relname)
ORDER BY c.relname \gexec
-- the puller (used only by the app side's subscription) may read the published tables for the initial sync
SELECT format('GRANT USAGE ON SCHEMA %I TO app_puller', :'lane_schema') \gexec
SELECT format('GRANT SELECT ON %I.%I TO app_puller', schemaname, tablename)
FROM pg_publication_tables WHERE pubname = 'landing_pub' \gexec
SELECT count(*) AS published_tables FROM pg_publication_tables WHERE pubname = 'landing_pub';
