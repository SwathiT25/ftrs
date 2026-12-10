-- Where does ShaktiGIS spend its time? Each statement is one full scan of the 113,581 polygons on ONE core (no index, no parallel workers), so the engines
-- are compared on the work per polygon only. Run on both servers:  psql -f pg_cost_probe.sql
\timing on
SET max_parallel_workers_per_gather = 0; SET enable_indexscan = off; SET enable_bitmapscan = off; SET jit = off;
\echo '1 read the rows only (count)'
SELECT count(*) FROM change_features;
\echo '2 read + decode every geometry (count of non-null)'
SELECT count(geom) FROM change_features;
\echo '3 decode + area of every polygon'
SELECT sum(ST_Area(geom)) FROM change_features;
\echo '4 bounding-box test only (&&) on every polygon, ~40 km window'
SELECT count(*) FROM change_features WHERE geom && 'SRID=4326;POLYGON((88 27.5, 88.2 27.5, 88.2 27.7, 88 27.7, 88 27.5))'::geometry;
\echo '5 exact test (ST_Intersects) on every polygon, same window'
SELECT count(*) FROM change_features WHERE ST_Intersects(geom, 'SRID=4326;POLYGON((88 27.5, 88.2 27.5, 88.2 27.7, 88 27.7, 88 27.5))'::geometry);
\echo '6 exact test on every polygon, a window that matches many (~400 km)'
SELECT count(*) FROM change_features WHERE ST_Intersects(geom, 'SRID=4326;POLYGON((86 26, 90 26, 90 30, 86 30, 86 26))'::geometry);
\echo '7 build GeoJSON text for 20,000 polygons'
SELECT sum(length(ST_AsGeoJSON(geom))) FROM (SELECT geom FROM change_features LIMIT 20000) t;
\echo '8 validity check of 20,000 polygons'
SELECT count(*) FILTER (WHERE ST_IsValid(geom)) FROM (SELECT geom FROM change_features LIMIT 20000) t;
\echo '9 average stored size per polygon (bytes)'
SELECT avg(pg_column_size(geom))::int FROM change_features;
