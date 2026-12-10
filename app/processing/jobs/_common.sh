# Sourced by every processing job. The kit puts the secrets in the environment; here we only refuse to run against anything but the test DB.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROC_ROOT="$(cd "$HERE/.." && pwd)"
REPO_ROOT="$(cd "$PROC_ROOT/.." && pwd)"
: "${PGHOST:?PGHOST not set (secrets processing.env)}" "${PROC_ALLOWED_DB_HOSTS:?PROC_ALLOWED_DB_HOSTS not set}"
case ",${PROC_ALLOWED_DB_HOSTS}," in *",${PGHOST},"*) ;; *) echo "REFUSED: database host '${PGHOST}' is not in PROC_ALLOWED_DB_HOSTS" >&2; exit 3;; esac
case "$PGHOST" in 10.10.180.241|10.10.116.215|localhost|127.0.0.1) echo "REFUSED: '$PGHOST' is a production/local database, never a processing target" >&2; exit 3;; esac
APPSIDE_IMAGE="${APPSIDE_IMAGE:-fortress/appside:dev}"
# One fixed container name per job and `docker rm -f` at the start: when the kit kills a timed-out job it only kills the `docker run` CLI, the
# container lives on (08/12/2026: 8 orphaned containers + 33 idle DB sessions). A fixed name means a leftover is replaced, never accumulated.
fresh_container() { docker rm -f "$1" >/dev/null 2>&1 || true; }
# env NAMES passed into docker (values are inherited from the environment, never put on the command line)
DB_ENV=(-e PGHOST -e PGPORT -e PGDATABASE -e PGUSER -e PGPASSWORD -e APPSIDE_ALLOWED_HOSTS)
OS_ENV=(-e OPENSEARCH_URL -e OPENSEARCH_USER -e OPENSEARCH_PASSWORD -e OPENSEARCH_INDEX -e EMBEDDING_URL -e EMBEDDING_MODEL -e TIKTOKEN_CACHE_DIR=/opt/appside/tiktoken)
