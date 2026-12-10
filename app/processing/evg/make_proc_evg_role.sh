#!/bin/sh
# Creates the processing network fc-processing (internal, 172.32.0.0/24), joins landing-pg to it, creates role proc_evg
# (reads the news lanes, may create its own schema), writes processing/evg/evg.env (600) and lets the app read the
# EVG schema. Idempotent. Run on the host that runs landing-pg, from anywhere. Prints no secret.
set -e
C=${LANDING_PG_CONTAINER:-fc-shadow-landing-pg-1}; U=$(docker exec $C sh -c 'echo $POSTGRES_USER'); P="docker exec -i $C psql -v ON_ERROR_STOP=1 -U $U"
ENVF=$(cd "$(dirname "$0")" && pwd)/evg.env
docker network inspect fc-processing >/dev/null 2>&1 || docker network create --internal --subnet 172.32.0.0/24 fc-processing >/dev/null
docker inspect -f '{{json .NetworkSettings.Networks}}' $C | grep -q fc-processing || docker network connect --ip 172.32.0.2 --alias landing-pg fc-processing $C
if [ ! -f "$ENVF" ]; then
  PW=$(head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32)
  $P -d postgres -q -c "DO \$\$BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='proc_evg') THEN CREATE ROLE proc_evg LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION CONNECTION LIMIT 20; END IF; END\$\$"
  printf "ALTER ROLE proc_evg PASSWORD '%s';\n" "$PW" | $P -d postgres -q
  umask 077; printf 'NEWS_PG_HOST=landing-pg\nNEWS_PG_PORT=5432\nNEWS_PG_DBNAME=landing_news\nNEWS_PG_USER=proc_evg\nNEWS_PG_PASSWORD=%s\nGEMMA_ENDPOINTS=\nGEMMA_API_KEYS=\nGEMMA_MODEL=\n' "$PW" > "$ENVF"
fi
$P -d postgres -q -c "GRANT CONNECT, CREATE ON DATABASE landing_news TO proc_evg"
$P -d landing_news -q -c "GRANT USAGE ON SCHEMA raw TO proc_evg; GRANT SELECT ON raw.gdelt_events, raw.gdelt_gkg, raw.gdelt_mentions, raw.gdelt_translated, raw.satp_incidents, raw.satp_terrorism_updates, raw.satp_second_sight_articles, raw.scraped_articles, raw.scraped_articles_trusted, raw.trustedsource_translated TO proc_evg"
# hba: the processing network (EVG on this host) and the lan network the DB gateway fc-dbgate sits on (EVG on another server, via <host>:15432)
docker exec $C sh -c 'grep -q "proc_evg 172.32.0.0/24" $PGDATA/pg_hba.conf || sed -i "/0.0.0.0\/0 reject/i host  landing_news proc_evg 172.32.0.0/24 scram-sha-256" $PGDATA/pg_hba.conf'
docker exec $C sh -c 'grep -q "proc_evg 172.25.0.0/16" $PGDATA/pg_hba.conf || sed -i "/0.0.0.0\/0 reject/i host  landing_news proc_evg 172.25.0.0/16 scram-sha-256" $PGDATA/pg_hba.conf'
$P -d postgres -tAq -c "select pg_reload_conf()" >/dev/null
# the app (app_service) reads the EVG schema once it exists (after evg-migrate)
$P -d landing_news -q -c "DO \$\$BEGIN IF EXISTS (SELECT 1 FROM pg_namespace WHERE nspname='evg_implementation_testing') THEN GRANT USAGE ON SCHEMA evg_implementation_testing TO app_service; GRANT SELECT ON ALL TABLES IN SCHEMA evg_implementation_testing TO app_service; ALTER DEFAULT PRIVILEGES FOR ROLE proc_evg IN SCHEMA evg_implementation_testing GRANT SELECT ON TABLES TO app_service; END IF; END\$\$"
docker exec $C sh -c 'grep proc_evg $PGDATA/pg_hba.conf'
echo "role, grants, network ok; env file: $(stat -c %a "$ENVF")"
