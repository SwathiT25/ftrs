-- v2 / G-68: enrichment (language detection, translation, embedding) runs on the APP side, writing the same columns
-- it writes today (language, detected_language, translated_<col>, embedding) in the app copy. Logical replication sends every published
-- column on each UPDATE, so if those columns stayed in the publication a landing-side update of a post would blank the
-- app's translation and embedding. This republishes each table that has them WITH A COLUMN LIST that leaves them out,
-- and stops publishing the enrichment logs that now belong to the app side.
-- psql -v lane_schema=public -v enrich_cols='^(language|detected_language|translated_.*|embedding)$' -v enrich_tables_exclude='^translation_logs$' -f enrichment_columns.sql
-- then on the app side: ALTER SUBSCRIPTION landing_social REFRESH PUBLICATION WITH (copy_data = false);
-- Idempotent. A table whose replica identity is FULL cannot take a column list for updates: it is reported, not changed.
\set ON_ERROR_STOP on
\if :{?enrich_tables_exclude}
\else
  \set enrich_tables_exclude '^$'
\endif

-- logs of the enrichment itself are app-side now
SELECT format('ALTER PUBLICATION landing_pub DROP TABLE %I.%I', schemaname, tablename)
FROM pg_publication_tables WHERE pubname = 'landing_pub' AND schemaname = :'lane_schema' AND tablename ~ :'enrich_tables_exclude' \gexec

-- tables whose published column list still contains an enrichment column, and whose replica identity allows a list
WITH t AS (
  SELECT pt.schemaname, pt.tablename, c.oid, c.relreplident
  FROM pg_publication_tables pt
  JOIN pg_namespace n ON n.nspname = pt.schemaname
  JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = pt.tablename
  WHERE pt.pubname = 'landing_pub' AND pt.schemaname = :'lane_schema'
    AND EXISTS (SELECT 1 FROM unnest(pt.attnames) a WHERE a ~ :'enrich_cols')
)
SELECT format('ALTER PUBLICATION landing_pub DROP TABLE %I.%I', t.schemaname, t.tablename),
       format('ALTER PUBLICATION landing_pub ADD TABLE %I.%I (%s)', t.schemaname, t.tablename,
              (SELECT string_agg(quote_ident(attname), ', ' ORDER BY attnum) FROM pg_attribute
               WHERE attrelid = t.oid AND attnum > 0 AND NOT attisdropped AND attgenerated = '' AND attname !~ :'enrich_cols'))
FROM t WHERE t.relreplident <> 'f' ORDER BY t.tablename \gexec

SELECT tablename AS "not changed (replica identity FULL; enrichment columns still published)"
FROM pg_publication_tables pt JOIN pg_class c ON c.relname = pt.tablename
JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = pt.schemaname
WHERE pt.pubname = 'landing_pub' AND pt.schemaname = :'lane_schema' AND c.relreplident = 'f'
  AND EXISTS (SELECT 1 FROM unnest(pt.attnames) a WHERE a ~ :'enrich_cols');

SELECT count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM unnest(attnames) a WHERE a ~ :'enrich_cols')) AS tables_without_enrichment_columns,
       count(*) AS published_tables
FROM pg_publication_tables WHERE pubname = 'landing_pub' AND schemaname = :'lane_schema';
