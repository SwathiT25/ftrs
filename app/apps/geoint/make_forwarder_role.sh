#!/bin/sh
# The landing-DB account of the imagery forwarder (app_imagery_fwd) and its settings file
# collectors/deploy/secrets-landing/imagery-forward.env (mode 600). Idempotent. Run on the host with landing-pg. Prints no secret.
#
# What app_imagery_fwd may do in landing_imagery (nothing else, no other database):
#   imagery_in.units     SELECT                      what the crawler delivered (through the relay)
#   control.reference    SELECT, INSERT, UPDATE(body, updated_by, updated_at)
#                                                    the owner's documents the relay serves to the crawler (watch areas, known pictures)
#   schema appside       owner                       its own progress table appside.imagery_forwarded
#   pg_hba               only from the app network 172.25.0.0/16 (through links)
# The GeoInt ingest token is copied from GEOINT_ENV (default ~/fortress-v2/geoint-local/geoint.env).
set -e
C=${LANDING_PG_CONTAINER:-fc-shadow-landing-pg-1}; U=$(docker exec $C sh -c 'echo $POSTGRES_USER'); P="docker exec -i $C psql -q -v ON_ERROR_STOP=1 -U $U"
HERE=$(cd "$(dirname "$0")" && pwd); ENVF=$HERE/../../collectors/deploy/secrets-landing/imagery-forward.env
GEOINT_ENV=${GEOINT_ENV:-$HOME/fortress-v2/geoint-local/geoint.env}
TOKEN=$(grep '^GEOINT_INGEST_TOKEN=' "$GEOINT_ENV" | cut -d= -f2-)
[ -n "$TOKEN" ] || { echo "no GEOINT_INGEST_TOKEN in $GEOINT_ENV"; exit 2; }
if [ ! -f "$ENVF" ]; then
  PW=$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32)
  $P -d postgres -c "DO \$\$BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='app_imagery_fwd') THEN CREATE ROLE app_imagery_fwd LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION CONNECTION LIMIT 4; END IF; END\$\$"
  printf "ALTER ROLE app_imagery_fwd PASSWORD '%s';\n" "$PW" | $P -d postgres
  umask 077
  { echo "# imagery forwarder: OUR landing_imagery through links -> OUR GeoInt. Written by make_forwarder_role.sh."
    printf 'PGHOST=links\nPGPORT=5432\nPGDATABASE=landing_imagery\nPGUSER=app_imagery_fwd\nPGPASSWORD=%s\n' "$PW"
    printf 'CONTROL_HOST=links\nCONTROL_PORT=5432\nCONTROL_DB=landing_imagery\nCONTROL_USER=app_imagery_fwd\nCONTROL_PASSWORD=%s\n' "$PW"
    printf 'OWNER_TOKEN=%s\n' "$TOKEN"
  } > "$ENVF"
  chmod 600 "$ENVF"
else   # keep the token in step with GeoInt's settings
  sed -i "s|^OWNER_TOKEN=.*|OWNER_TOKEN=$TOKEN|" "$ENVF"
fi
$P -d postgres -c "GRANT CONNECT ON DATABASE landing_imagery TO app_imagery_fwd"
$P -d landing_imagery -c "GRANT USAGE ON SCHEMA imagery_in, control TO app_imagery_fwd; GRANT SELECT ON imagery_in.units TO app_imagery_fwd;
  GRANT SELECT, INSERT ON control.reference TO app_imagery_fwd; GRANT UPDATE (body, updated_by, updated_at) ON control.reference TO app_imagery_fwd;
  CREATE SCHEMA IF NOT EXISTS appside AUTHORIZATION app_imagery_fwd"
docker exec $C sh -c 'grep -q "app_imagery_fwd 172.25.0.0/16" $PGDATA/pg_hba.conf || sed -i "/0.0.0.0\/0 reject/i host  landing_imagery app_imagery_fwd 172.25.0.0/16 scram-sha-256" $PGDATA/pg_hba.conf'
$P -d postgres -tA -c "select pg_reload_conf()" >/dev/null
docker exec $C sh -c 'grep app_imagery_fwd $PGDATA/pg_hba.conf'
echo "imagery-forward.env: $(grep -c '=' "$ENVF") settings (values not shown)"
