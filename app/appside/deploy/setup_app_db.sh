#!/usr/bin/env bash
# App server, once after app-pg is up (idempotent): create the app-side worker accounts and their grants on the app copy,
# with the passwords from the secrets bundle. Passwords travel on stdin (\set), never on a command line.
# usage: FC_SECRETS_DIR=<collectors/deploy/secrets-landing> bash deploy/setup_app_db.sh [app-pg container]
set -euo pipefail
S=${FC_SECRETS_DIR:?set FC_SECRETS_DIR}; C=${1:-fc-shadow-app-pg-1}
sql=$(cd "$(dirname "$0")/../sql" && pwd)
val() { grep -m1 "^$2=" "$S/$1" | cut -d= -f2- | tr -d '\r'; }
q()   { printf '%s' "$1" | sed "s/'/''/g"; }                      # for a psql \set '...' literal
run() { local db=$1 f=$2 pw=${3:-}
  { [ -n "$pw" ] && printf "\\\\set pw '%s'\n" "$(q "$pw")"; cat "$sql/$f"; } | docker exec -i "$C" psql -q -v ON_ERROR_STOP=1 -U app -d "$db" >/dev/null
  echo "  ok  $db  $f"; }
setpw() { local role=$1 pw=$2
  { printf "\\\\set pw '%s'\n" "$(q "$pw")"; printf "SELECT format('ALTER ROLE %%I PASSWORD %%L', '%s', :'pw') \\\\gexec\n" "$role"; } \
    | docker exec -i "$C" psql -q -v ON_ERROR_STOP=1 -U app -d app_news >/dev/null
  echo "  ok  password set for $role"; }

run app_news    appside_schema.sql
importer_pw=$(python -c "import sys,urllib.parse as u;print(u.unquote(u.urlsplit(sys.argv[1]).password or ''))" "$(val appside.env APP_DSN)")
setpw appside_importer "$importer_pw"
setpw appside_indexer  "$(tr -d '\r\n' < "$S/appside-indexer.pw")"
run app_social  appside_social_grants.sql
run app_social  appside_social_translate.sql "$(val appside-translate.env DB_PASSWORD)"
run app_social  appside_social_embed.sql     "$(val appside-embed.env PG_PASSWORD)"
run app_flight  appside_adsb.sql             "$(val appside-adsb.env PGPASSWORD)"
run app_imagery appside_imagery.sql          "$(val appside-imagery.env PGPASSWORD)"
echo "app-side accounts ready"
