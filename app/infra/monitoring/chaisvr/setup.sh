#!/bin/sh
# Chaisvr only: a read-only monitoring account (fortress_monitor, pg_monitor) on OUR landing-pg, then the sql_exporter
# and Alertmanager/Grafana settings. Idempotent. Never run against a production database. Prints no secret.
# The account reads statistics views only (pg_stat_user_tables, pg_stat_subscription), never table rows.
set -eu
cd "$(dirname "$0")/.."
C=${LANDING_PG_CONTAINER:-fc-shadow-landing-pg-1}; U=$(docker exec $C sh -c 'echo $POSTGRES_USER')
P="docker exec -i $C psql -q -v ON_ERROR_STOP=1 -U $U -d postgres"
rnd() { head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c "$1"; }
umask 077; mkdir -p secrets
PW_FILE=secrets/monitor.pw
[ -s "$PW_FILE" ] || rnd 32 > "$PW_FILE"
PW=$(cat "$PW_FILE")
$P -c "DO \$\$BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='fortress_monitor') THEN CREATE ROLE fortress_monitor LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 12; END IF; END\$\$"
printf "ALTER ROLE fortress_monitor PASSWORD '%s';\n" "$PW" | $P
$P -c "ALTER ROLE fortress_monitor SET default_transaction_read_only = on; ALTER ROLE fortress_monitor SET statement_timeout = '10s'; GRANT pg_monitor TO fortress_monitor"
DBS=$($P -tA -c "SELECT string_agg(datname, ',' ORDER BY datname) FROM pg_database WHERE datname LIKE 'landing\_%'")
# only from the sql_exporter's fixed crawler-network address (chaisvr.yml), before the final reject line
docker exec $C sh -c "grep -q 'fortress_monitor 172.30.0.41/32' \$PGDATA/pg_hba.conf || sed -i '/0.0.0.0\/0 reject/i host  $DBS fortress_monitor 172.30.0.41/32 scram-sha-256' \$PGDATA/pg_hba.conf"
$P -tA -c "select pg_reload_conf()" >/dev/null
{ echo 'global: {scrape_timeout: 10s, scrape_timeout_offset: 500ms, min_interval: 0s, max_connections: 2, max_idle_connections: 1}'
  echo 'collector_files: ["/etc/sql_exporter/collectors/*.collector.yml"]'
  echo 'jobs:'
  echo '  - job_name: landing'
  echo '    collectors: [writes]'
  echo '    static_configs:'
  echo '      - targets:'
  for d in $(echo "$DBS" | tr ',' ' '); do
    printf '          %s: "postgres://fortress_monitor:%s@fc-shadow-landing-pg-1:5432/%s?sslmode=disable"\n' "$d" "$PW" "$d"
  done
} > secrets/sql_exporter.yml
chmod 600 secrets/sql_exporter.yml "$PW_FILE"
if ! grep -qs '^GF_SECURITY_ADMIN_PASSWORD=..*' .env; then
  { echo "OPS_ALERT_EMAIL=ops@fortress.local"; echo "MAIL_DOMAIN=fortress.local"; echo "SMARTHOST=fc-shadow-shadow-mail-1:1025"
    echo "LOKI_HOST=loki"; echo "GRAFANA_BIND=0.0.0.0"; echo "GF_SECURITY_ADMIN_PASSWORD=$(rnd 20)"; } > .env
  chmod 600 .env
fi
grep -qs "^MONITOR_UID=" .env || echo "MONITOR_UID=$(id -u)" >> .env
echo "fortress_monitor ready on $C for: $DBS"
echo "secrets/sql_exporter.yml and .env written (values not shown)"
