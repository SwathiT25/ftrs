#!/bin/bash
# Give ShaktiDB and PostGIS IDENTICAL server settings (ShaktiDB ships tuned, the PostGIS image ships with PostgreSQL defaults: comparing them as shipped would measure the configuration, not the engines).
# usage: pg_settings.sh [on|off]   (synchronous_commit; default on = every commit is flushed to disk before it is acknowledged, like DuckDB's commit)
SYNC=${1:-on}
for spec in "geoint-bench-shakti shakti" "geoint-bench-postgis postgres"; do
  set -- $spec
  docker exec $1 psql -U $2 -d bench -q -c "ALTER SYSTEM SET shared_buffers='2GB'" -c "ALTER SYSTEM SET effective_cache_size='6GB'" -c "ALTER SYSTEM SET work_mem='16MB'" \
    -c "ALTER SYSTEM SET maintenance_work_mem='512MB'" -c "ALTER SYSTEM SET random_page_cost=1.1" -c "ALTER SYSTEM SET max_wal_size='4GB'" -c "ALTER SYSTEM SET checkpoint_timeout='15min'" \
    -c "ALTER SYSTEM SET synchronous_commit=$SYNC" -c "ALTER SYSTEM SET max_parallel_workers_per_gather=2" -c "ALTER SYSTEM SET jit=on"
done
