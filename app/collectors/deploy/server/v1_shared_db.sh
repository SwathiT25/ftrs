#!/usr/bin/env bash
# v1.0 on two servers ("two stacks, same DB"): the crawlers write the databases on the crawler host as their lane roles,
# and the REAL Fortress app (its own stack, own host) reads and writes the SAME databases as `app_service`.
# These databases are ones WE create (landing-pg, structure from production); production is not touched.
# Run once on the crawler host after `landing-pg` is up (idempotent). Creates deploy/secrets-landing/app-service.env
# (random password) if it is missing; the app host needs that file for its .env. Passwords go on stdin, never argv.
# usage: bash deploy/server/v1_shared_db.sh [landing-pg container]
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); C=${1:-fc-shadow-landing-pg-1}
S=${FC_SECRETS_DIR:-$here/../secrets-landing}; f=$S/app-service.env
if [ ! -s "$f" ]; then
  pw=$(python3 -c "import secrets;print(secrets.token_urlsafe(24))")
  printf 'APP_SERVICE_USER=app_service\nAPP_SERVICE_PASSWORD=%s\n' "$pw" > "$f"; chmod 600 "$f" 2>/dev/null || true
  echo "  wrote $f"
fi
pw=$(grep -m1 '^APP_SERVICE_PASSWORD=' "$f" | cut -d= -f2- | tr -d '\r')
q=$(printf '%s' "$pw" | sed "s/'/''/g")
for db in landing_news landing_social landing_flight; do
  docker exec -i "$C" psql -q -v ON_ERROR_STOP=1 -U landing -d "$db" >/dev/null <<SQL
\\set pw '$q'
SELECT format('CREATE ROLE app_service LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD %L', :'pw')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_service') \\gexec
SELECT format('ALTER ROLE app_service PASSWORD %L', :'pw') \\gexec
SELECT format('GRANT CONNECT, TEMP ON DATABASE %I TO app_service', current_database()) \\gexec
-- every schema the crawlers use: the app reads and writes there today (same-DB model of v1.0)
SELECT format('GRANT USAGE, CREATE ON SCHEMA %I TO app_service', nspname) FROM pg_namespace
 WHERE nspname NOT LIKE 'pg\\_%' AND nspname NOT IN ('information_schema', 'control') \\gexec
SELECT format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA %I TO app_service', nspname) FROM pg_namespace
 WHERE nspname NOT LIKE 'pg\\_%' AND nspname NOT IN ('information_schema', 'control') \\gexec
SELECT format('GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA %I TO app_service', nspname) FROM pg_namespace
 WHERE nspname NOT LIKE 'pg\\_%' AND nspname NOT IN ('information_schema', 'control') \\gexec
-- tables the crawlers create later (start-up DDL) are readable by the app too
SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I GRANT SELECT ON TABLES TO app_service', rolname) FROM pg_roles
 WHERE rolname LIKE 'collector\\_%' \\gexec
-- the app also changes its own tables at start-up (ALTER TABLE: ADS-B alert settings, verification tables ...), which needs
-- ownership: like the old app account in the cutover plan, app_service joins the crawl tables' owner group
SELECT format('GRANT %I TO app_service', rolname) FROM pg_roles WHERE rolname LIKE '%\_crawl\_owner' AND NOT rolsuper \gexec
-- pgcrypto / pg_trgm: the app's own migrations expect them (prod has them)
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
SQL
  echo "  ok  $db: app_service can read/write (crawler roles unchanged)"
done
