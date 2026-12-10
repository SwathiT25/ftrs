#!/bin/sh
# Role proc_adsb for the ADS-B consumer (processing zone): the same rights as the lane role collector_adsb on
# landing_flight (lane_roles.sql, member of adsb_crawl_owner, so the tables it creates belong to the group), allowed in
# only from fc-processing (172.32.0.0/24). Writes processing/adsb/adsb-consumer.env (600): the lane's own settings from
# its landing secret adsb-db.env WITHOUT its DB URLs, mail hosts or SMS keys, plus proc_adsb's URLs and the mail sink.
# Idempotent; re-run to refresh the env file from the lane secret (the password is kept). Prints no secret.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd); ROOT=$(cd "$HERE/../.." && pwd)
C=${LANDING_PG_CONTAINER:-fc-shadow-landing-pg-1}; U=$(docker exec $C sh -c 'echo $POSTGRES_USER')
P="docker exec -i $C psql -v ON_ERROR_STOP=1 -U $U"
LANE_ENV=${ADSB_LANE_ENV:-$ROOT/collectors/deploy/secrets-landing/adsb-db.env}
ENVF=$HERE/adsb-consumer.env; PWF=$HERE/.proc_adsb.pw
MAIL=${CONSUMER_MAIL_CONTAINER:-fc-shadow-shadow-mail-1}   # Chaisvr: the Mailpit sink; production: the mail relay
[ -f "$LANE_ENV" ] || { echo "lane secret not found: $LANE_ENV (set ADSB_LANE_ENV)"; exit 1; }
docker network inspect fc-processing >/dev/null 2>&1 || docker network create --internal --subnet 172.32.0.0/24 fc-processing >/dev/null
docker inspect -f '{{json .NetworkSettings.Networks}}' $C | grep -q fc-processing || docker network connect --ip 172.32.0.2 --alias landing-pg fc-processing $C
if docker inspect $MAIL >/dev/null 2>&1; then
  docker inspect -f '{{json .NetworkSettings.Networks}}' $MAIL | grep -q fc-processing || docker network connect --alias shadow-mail fc-processing $MAIL
fi
umask 077
if [ ! -s "$PWF" ]; then head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32 > "$PWF"; fi
PW=$(cat "$PWF")
$P -d landing_flight -q -v lane_schema=flight_tracking_adsb -v lane_role=proc_adsb -v lane_owner_group=adsb_crawl_owner \
   -v 'lane_extra_views=^public\.tactical_flights$' -f - < "$ROOT/collectors/deploy/compose/lane_roles.sql" >/dev/null
echo "SELECT format('ALTER ROLE proc_adsb PASSWORD %L', :'pw') \gexec" | $P -d postgres -q -v pw="$PW" >/dev/null
# acts as itself, exactly like collector_adsb (its sequence grants are its own; the owner group has none)
$P -d postgres -q -c "ALTER ROLE proc_adsb RESET role"
docker exec $C sh -c 'grep -q "proc_adsb" $PGDATA/pg_hba.conf || sed -i "/0.0.0.0\/0 reject/i host  landing_flight proc_adsb 172.32.0.0/24 scram-sha-256" $PGDATA/pg_hba.conf'
$P -d postgres -tAq -c "select pg_reload_conf()" >/dev/null
URL="postgresql://proc_adsb:$PW@landing-pg:5432/landing_flight"
{
  grep -Ev '^[[:space:]]*(export[[:space:]]+)?([A-Z0-9_]*DATABASE_URL|[A-Z0-9_]*_DB_URL|[A-Z0-9_]*DSN|PG(HOST|PORT|USER|PASSWORD|DATABASE)|[A-Z0-9_]*(SMTP|MAIL)_(HOST|PORT)|TWILIO_[A-Z0-9_]*|SMS_API_[A-Z0-9_]*)=' "$LANE_ENV" || true
  printf 'SHAKTI_DB_URL=%s\nDATABASE_URL=%s\nADSB_DATABASE_URL=%s\n' "$URL" "$URL" "$URL"
  printf 'SMTP_HOST=%s\nSMTP_PORT=%s\nALERT_SMTP_HOST=%s\nALERT_SMTP_PORT=%s\n' shadow-mail 1025 shadow-mail 1025
} > "$ENVF.tmp"
mv "$ENVF.tmp" "$ENVF"
docker exec $C sh -c 'grep proc_adsb $PGDATA/pg_hba.conf'
echo "role, grants, network ok; env file $(stat -c %a "$ENVF"), keys: $(grep -c = "$ENVF")"
