#!/usr/bin/env bash
# Local demo only: a read-only monitoring account (pg_monitor) on OUR landing-pg and app-pg, then the sql_exporter
# and Alertmanager settings. Never run against a production database. Password: random, kept in secrets/ (gitignored).
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p secrets
PW_FILE=secrets/monitor.pw
[ -s "$PW_FILE" ] || python -c "import secrets; print(secrets.token_urlsafe(24))" > "$PW_FILE"
PW=$(cat "$PW_FILE")
role_sql="DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fortress_monitor') THEN CREATE ROLE fortress_monitor LOGIN; END IF;
END \$\$;
ALTER ROLE fortress_monitor PASSWORD '$PW';
ALTER ROLE fortress_monitor SET default_transaction_read_only = on;
ALTER ROLE fortress_monitor SET statement_timeout = '10s';
GRANT pg_monitor TO fortress_monitor;"
docker exec -i fc-shadow-landing-pg-1 psql -q -U landing -d postgres -v ON_ERROR_STOP=1 <<<"$role_sql"
docker exec -i fc-shadow-app-pg-1 psql -q -U app -d postgres -v ON_ERROR_STOP=1 <<<"$role_sql"
dsn() { echo "postgres://fortress_monitor:${PW}@$1:5432/$2?sslmode=disable"; }
cat > secrets/sql_exporter.yml <<YML
global: {scrape_timeout: 10s, scrape_timeout_offset: 500ms, min_interval: 0s, max_connections: 2, max_idle_connections: 1}
collector_files: ["/etc/sql_exporter/collectors/*.collector.yml"]
jobs:
  - job_name: landing
    collectors: [writes]
    static_configs:
      - targets:
          landing_news: "$(dsn landing-pg landing_news)"
          landing_flight: "$(dsn landing-pg landing_flight)"
          landing_social: "$(dsn landing-pg landing_social)"
          landing_imagery: "$(dsn landing-pg landing_imagery)"
  - job_name: app_copy
    collectors: [writes, replication]
    static_configs:
      - targets:
          app_news: "$(dsn app-pg app_news)"
          app_flight: "$(dsn app-pg app_flight)"
          app_social: "$(dsn app-pg app_social)"
          app_imagery: "$(dsn app-pg app_imagery)"
YML
chmod 600 secrets/sql_exporter.yml "$PW_FILE"
if ! grep -qs "^GF_SECURITY_ADMIN_PASSWORD=..*" .env; then
  GPW=$(python -c "import secrets; print(secrets.token_urlsafe(18))")
  printf 'OPS_ALERT_EMAIL=ops@demo.local\nMAIL_DOMAIN=demo.local\nSMARTHOST=shadow-mail:1025\nLOKI_HOST=loki\nGF_SECURITY_ADMIN_PASSWORD=%s\n' "$GPW" > .env
  chmod 600 .env
fi
echo "monitor role ready on landing-pg + app-pg; secrets/sql_exporter.yml and .env written (values not shown)"
