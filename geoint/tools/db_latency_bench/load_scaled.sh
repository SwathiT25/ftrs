#!/bin/bash
# Load a scaled change_features export into a copy of the benchmark database on ShaktiDB and PostGIS (database bench<K>), timing every step.
# usage: load_scaled.sh <K> <export dir with change_features.csv>
set -eu
K=${1:?K}; CSV=${2:?export dir}/change_features.csv
for spec in "geoint-bench-shakti shakti" "geoint-bench-postgis postgres"; do
  set -- $spec; C=$1; U=$2
  echo "### $C  K=$K"
  docker exec $C psql -U $U -d postgres -q -c "DROP DATABASE IF EXISTS bench$K" -c "CREATE DATABASE bench$K TEMPLATE bench"
  P="docker exec -i $C psql -U $U -d bench$K -q -v ON_ERROR_STOP=1"
  $P -c "DROP TABLE change_features" -c "CREATE TABLE cf_raw(src text, run_key text, location_id int, feature_index int, feature_class text, area_sq_m float8, after_date date, geometry_wkt text)"
  s=$(date +%s.%N); $P -c "\copy cf_raw FROM STDIN CSV HEADER" < $CSV; echo "copy  $(echo "$(date +%s.%N) - $s" | bc) s"
  $P -c "CREATE TABLE change_features (src text, run_key text, location_id int, feature_index int, feature_class text, area_sq_m float8, after_date date, id bigserial PRIMARY KEY, geom geometry)"
  s=$(date +%s.%N); $P -c "INSERT INTO change_features (src, run_key, location_id, feature_index, feature_class, area_sq_m, after_date, geom) SELECT src, run_key, location_id, feature_index, feature_class, area_sq_m, after_date, ('SRID=4326;' || geometry_wkt)::geometry FROM cf_raw"; echo "convert WKT -> geometry $(echo "$(date +%s.%N) - $s" | bc) s"
  s=$(date +%s.%N); $P -c "CREATE INDEX cf_geom ON change_features USING gist (geom)"; echo "gist index $(echo "$(date +%s.%N) - $s" | bc) s"
  s=$(date +%s.%N); $P -c "CREATE INDEX cf_loc ON change_features (location_id)" -c "CREATE INDEX cf_run ON change_features (run_key, feature_index)"; echo "btree indexes $(echo "$(date +%s.%N) - $s" | bc) s"
  $P -c "DROP TABLE cf_raw" -c "ANALYZE"
  docker exec $C psql -U $U -d bench$K -At -c "SELECT count(*) FROM change_features" -c "SELECT pg_size_pretty(pg_database_size('bench$K'))" -c "SELECT pg_size_pretty(pg_relation_size('cf_geom'))"
done
