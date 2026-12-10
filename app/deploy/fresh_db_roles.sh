#!/usr/bin/env bash
# Create the processing role `preproc` on a FRESH landing DB (a new server). Nothing in the repo created it before: on
# Chaisvr it came from a database dump. Idempotent and safe on a server that already has it: a role that exists is left
# exactly as it is (no ALTER, so its password and grants are never touched). Prints no secret.
#
#   bash deploy/fresh_db_roles.sh              # after `stack.sh up net landing`, before `stack.sh up wire`
#   DRY_RUN=1 bash deploy/fresh_db_roles.sh    # say what it would do, change nothing
#
# Reads PREPROC_USER / PREPROC_PASSWORD from collectors/deploy/secrets-landing/preproc.env (written by env_split.py from the
# hand-over zip). The password reaches Postgres through a 600 file inside the landing container that is removed right away
# (never on a command line, so `ps` never shows it). Grants on the landing DBs are NOT given here: processing_open.sh
# (run at the end, and again by `stack.sh up wire`) grants and sets pg_hba for the processing roles that exist.
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
C=${LANDING_CONTAINER:-fc-shadow-landing-pg-1}
ENVF=${PREPROC_ENV:-$REPO/collectors/deploy/secrets-landing/preproc.env}
DRY=${DRY_RUN:-0}

[ -f "$ENVF" ] || { echo "fresh_db_roles: $ENVF not found (run deploy/env_split.py first)"; exit 1; }
user=$(sed -n 's/^PREPROC_USER=//p' "$ENVF" | tail -1 | tr -d "\"' \r")
pass=$(sed -n 's/^PREPROC_PASSWORD=//p' "$ENVF" | tail -1 | tr -d "\"'\r")
[ -n "$user" ] && [ -n "$pass" ] || { echo "fresh_db_roles: PREPROC_USER / PREPROC_PASSWORD are empty in $ENVF"; exit 1; }
[[ "$user" =~ ^[a-z_][a-z0-9_]*$ ]] || { echo "fresh_db_roles: PREPROC_USER must be a plain lower-case identifier"; exit 1; }
docker inspect "$C" >/dev/null 2>&1 || { echo "fresh_db_roles: container $C is not running (stack.sh up net landing first)"; exit 1; }

PGDATA=$(docker exec "$C" printenv PGDATA)
for _ in $(seq 1 30); do docker exec "$C" test -e "$PGDATA/landing-ready" 2>/dev/null && break; sleep 2; done
SU=$(docker exec "$C" printenv POSTGRES_USER)

if [ "$(docker exec "$C" psql -U "$SU" -d postgres -Atc "select 1 from pg_roles where rolname='$user'")" = 1 ]; then
  echo "fresh_db_roles: role $user already exists - left untouched"
elif [ "$DRY" = 1 ]; then
  echo "+ CREATE ROLE $user LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION  (password from $ENVF)"
else
  PWF=/tmp/.preproc_pw.$$
  trap 'docker exec "$C" rm -f "$PWF" >/dev/null 2>&1 || true' EXIT
  printf '%s' "$pass" | docker exec -i "$C" sh -c "umask 077; cat > $PWF"
  # unquoted heredoc: only $PWF (a path, not a secret) is expanded; psql reads the password from that file itself
  docker exec -i "$C" psql -U "$SU" -d postgres -v ON_ERROR_STOP=1 -q -At -v "u=$user" >/dev/null <<SQL
\\set pw \`cat $PWF\`
SELECT format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD %L', :'u', :'pw') \\gexec
SQL
  echo "fresh_db_roles: created role $user"
fi
unset pass
if [ "$DRY" = 1 ]; then echo "+ bash collectors/deploy/compose/landing/processing_open.sh"; else (cd "$REPO" && bash collectors/deploy/compose/landing/processing_open.sh); fi
