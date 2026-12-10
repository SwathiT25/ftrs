#!/usr/bin/env bash
# GTM (topic metrics -> tmc.*) supervisor: cycle hourly, weekly policy evaluation, daily housekeeping. The crawler lane owns the raw.gdelt_* feed, so
# the GDELT acquire job is disabled here. Role preproc owns schema tmc on the test DB. ONE supervisor may run per database: cut over explicitly.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; GTM="$(cd "$HERE/../gtm" && pwd)"
: "${PGHOST:?}" "${PROC_ALLOWED_DB_HOSTS:?}"
case ",${PROC_ALLOWED_DB_HOSTS}," in *",${PGHOST},"*) ;; *) echo "REFUSED: ${PGHOST} is not an allowed processing database" >&2; exit 3;; esac
export TMC_PG_DSN="host=$PGHOST port=$PGPORT dbname=$PGDATABASE user=$PGUSER password=$PGPASSWORD"
export TMC_SCHEMA=tmc TMC_OS_URL="$OPENSEARCH_URL" TMC_OS_USER="$OPENSEARCH_USER" TMC_OS_PASSWORD="$OPENSEARCH_PASSWORD" TMC_OS_INDEX=full-articles TMC_OS_VERIFY_TLS=false
export TMC_EMBED_API_URL="$EMBEDDING_URL" GTM_PRODUCTION=1 GTM_DISABLE_JOBS=acquire
cd "$GTM"
exec .venv/bin/python -m gtm supervisor run
