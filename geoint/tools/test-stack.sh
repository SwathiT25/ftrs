#!/usr/bin/env bash
# Run a GeoInt TEST stack next to production without touching it.
#
#   ./tools/test-stack.sh up        # create ./data, seed the DB, start (uses current images)
#   ./tools/test-stack.sh rebuild   # build backend+frontend from THIS working tree, then restart
#   ./tools/test-stack.sh build backend frontend
#   ./tools/test-stack.sh admin     # add/refresh a local test administrator
#   ./tools/test-stack.sh logs [service]
#   ./tools/test-stack.sh ps | stop | restart [service] | down | config
#   ./tools/test-stack.sh seed      # re-copy the seed database (requires `down` first)
#
# Everything is namespaced: project geoint_test, image tag test, ./data.
# Production (project geoint_fortress, .env, ./data) is never referenced.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${GEOINT_TEST_ENV_FILE:-$ROOT/.env}"
PROJECT="geoint_test"
COMPOSE_FILE="$ROOT/docker-compose.yml"
DATA_DIR="$ROOT/data"
BASE_TAG="${GEOINT_TEST_BASE_TAG:-fortress}"
# Seed source: the newest database backup (override with GEOINT_TEST_SEED_DB).
SEED_DB="${GEOINT_TEST_SEED_DB:-}"
[ -n "$SEED_DB" ] || SEED_DB="$(ls -1t "$ROOT"/data/backups/*.duckdb "$ROOT"/data/backups/*.duckdb 2>/dev/null | head -n1 || true)"
SEED_ANCHORS="${GEOINT_TEST_SEED_ANCHORS:-}"
TEST_DB="$DATA_DIR/db/geoint_master.duckdb"

die() { echo "error: $*" >&2; exit 1; }
say() { echo "==> $*"; }

env_get() { sed -n "s/^$1=//p" "$ENV_FILE" | tail -n1; }

[ -f "$ENV_FILE" ] || die "missing $ENV_FILE"
[ -f "$COMPOSE_FILE" ] || die "missing $COMPOSE_FILE"
[ "$(env_get COMPOSE_PROJECT_NAME)" = "$PROJECT" ] \
  || die "refusing to run: $ENV_FILE is not the test stack (COMPOSE_PROJECT_NAME must be $PROJECT)"

compose() { docker compose --env-file "$ENV_FILE" -p "$PROJECT" -f "$COMPOSE_FILE" "$@"; }

build_env() {
  # docker compose reads build secrets from the process environment, not from
  # the env file; export only the two simple build values (never `source` the
  # file: some values contain spaces).
  export GITHUB_USER="$(env_get GITHUB_USER)"
  export GITHUB_TOKEN="$(env_get GITHUB_TOKEN)"
}

ensure_dirs() {
  mkdir -p "$DATA_DIR"/{db,backups,workspace,logs,cache/mosaics,tmp/cd-outputs,tmp/fortress-change-outputs}
}

seed_db() {
  local force="${1:-}"
  if [ -f "$TEST_DB" ] && [ "$force" != "--force" ]; then
    say "test database already present: $TEST_DB"
    return 0
  fi
  [ -n "$SEED_DB" ] && [ -f "$SEED_DB" ] \
    || die "no seed database found; set GEOINT_TEST_SEED_DB to a .duckdb backup"
  say "copying seed database ($(du -h "$SEED_DB" | cut -f1)) -> $TEST_DB"
  cp --reflink=auto "$SEED_DB" "$TEST_DB"
  if [ -n "$SEED_ANCHORS" ] && [ -f "$SEED_ANCHORS" ]; then
    cp --reflink=auto "$SEED_ANCHORS" "$DATA_DIR/db/audit-anchors.log"
  fi
  chmod 664 "$TEST_DB" 2>/dev/null || true
}

ensure_images() {
  local svc
  for svc in backend frontend; do
    if ! docker image inspect "geoint-$svc:test" >/dev/null 2>&1; then
      docker image inspect "geoint-$svc:$BASE_TAG" >/dev/null 2>&1 \
        || die "no geoint-$svc:test and no geoint-$svc:$BASE_TAG to copy; run: $0 build $svc"
      say "seeding geoint-$svc:test from geoint-$svc:$BASE_TAG (no rebuild)"
      docker tag "geoint-$svc:$BASE_TAG" "geoint-$svc:test"
    fi
  done
}

usage() {
  sed -n '2,15p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
  exit 1
}

cmd="${1:-up}"
[ $# -gt 0 ] && shift || true

case "$cmd" in
  init)
    ensure_dirs; seed_db
    ;;
  up)
    ensure_dirs; seed_db; ensure_images
    say "starting test stack on port $(env_get GEOINT_UI_PORT) (project $PROJECT)"
    compose up -d --no-build "$@"
    compose ps
    ;;
  build)
    ensure_dirs; build_env
    compose build "$@"
    ;;
  rebuild)
    ensure_dirs; build_env
    compose build backend frontend
    compose up -d --no-build backend frontend
    compose ps
    ;;
  restart) compose restart "$@" ;;
  stop) compose stop "$@" ;;
  down) compose down "$@" ;;
  ps) compose ps ;;
  logs) compose logs -f --tail=200 "$@" ;;
  exec) compose exec "$@" ;;
  config) compose config ;;
  seed)
    compose ps --status running --quiet 2>/dev/null | grep -q . \
      && die "stop the test stack first: $0 down"
    ensure_dirs; seed_db --force
    ;;
  admin)
    pw="${ACCESS_CLI_PASSWORD:-}"
    if [ -z "$pw" ]; then
      read -rsp "New/replacement test admin password: " pw; echo
    fi
    [ -n "$pw" ] || die "empty password"
    email="${TEST_ADMIN_EMAIL:-test-admin@geoint.local}"
    uid="$(env_get GEOINT_RUNTIME_UID)"; gid="$(env_get GEOINT_RUNTIME_GID)"
    say "stopping the test backend so the CLI can open DuckDB (single writer)"
    compose stop backend
    compose run --rm --no-deps --user "${uid:-1002}:${gid:-1003}" \
      --entrypoint python -e HOME=/home/geoint -e ACCESS_CLI_PASSWORD="$pw" \
      backend -B -m geoint.access.cli add-admin \
      --email "$email" --name "Test Admin"
    compose start backend
    say "sign in at http://$(hostname -I | awk '{print $1}'):$(env_get GEOINT_UI_PORT)/ as $email"
    ;;
  *) usage ;;
esac
