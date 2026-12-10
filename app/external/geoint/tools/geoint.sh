#!/usr/bin/env bash
# GeoInt operator CLI: one safe way to check, build, start, verify, back up, update and roll back a stack on ANY machine.
#
#   tools/geoint.sh [--env FILE] <command>
#
#   doctor      check this machine and the env file (python3 tools/doctor.py); nothing is changed
#   fix         doctor --fix: create the missing data folders with the right owner
#   config      render the final compose configuration (secrets hidden) to see what would run
#   build       doctor, then build the images (the current ones are kept as ':<tag>-previous' for rollback)
#   up          doctor, build when an image is missing, start, wait until every container is healthy, then run the smoke test
#   down        stop and remove the containers (data, networks' names and volumes stay)
#   status      containers, health, image revision, and the smoke test
#   logs [svc]  follow a service's log (default: backend)
#   smoke       the post-start check over HTTP (tools/smoke.py)
#   backup      take a verified database backup now (uses the backend's own backup code; the nightly backup is unchanged)
#   update      backup -> build -> up -> smoke; if the new version does not come up healthy, roll back to the previous images by itself
#   rollback    put the ':<tag>-previous' images back and start them (restore the database separately: docs/DEPLOY.md)
#
# --env FILE  the env file (default: .env, or $GEOINT_ENV_FILE). Everything that differs between machines lives there; see docs/DEPLOY.md.
# Standard tools only: bash, docker compose v2, python3, git (git only to stamp the images with the commit).
set -euo pipefail
cd "$(dirname "$0")/.."

ENV_FILE="${GEOINT_ENV_FILE:-.env}"
while [ "${1:-}" = "--env" ]; do ENV_FILE="${2:?--env needs a file}"; shift 2; done
CMD="${1:-help}"; [ $# -gt 0 ] && shift || true

envval() { [ -f "$ENV_FILE" ] && sed -n "s/^$1=//p" "$ENV_FILE" | tail -1 | sed 's/[[:space:]]#.*$//; s/^["'\'']//; s/["'\'']$//' || true; }
say() { printf '==> %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

PROJECT="$(envval COMPOSE_PROJECT_NAME)"; PROJECT="${PROJECT:-geoint}"
TAG="$(envval GEOINT_IMAGE_TAG)"; TAG="${TAG:-local}"
MODULES="${GEOINT_MODULES:-$(envval GEOINT_MODULES)}"; MODULES="${MODULES:-mrs,osm}"
has_module() { case ",$MODULES," in *",$1,"*) return 0 ;; *) return 1 ;; esac; }

IMAGES=("geoint-backend-mrs" "geoint-frontend" "geoint-ingest")
BUILD_SERVICES=(backend frontend ingest)
# keep deterministic order: backend, nl?, osm?, frontend, ingest
SERVICES=(backend)
has_module nl || has_module nightlight && { IMAGES+=("geoint-backend-nl"); SERVICES+=(backend-nl); }
has_module osm && { IMAGES+=("geoint-backend-osm"); SERVICES+=(backend-osm); }
SERVICES+=(frontend ingest)

# Docker Compose profiles for optional modules (services without profiles always start).
COMPOSE_PROFILES_LIST=()
has_module nl || has_module nightlight && COMPOSE_PROFILES_LIST+=(nl)
has_module osm && COMPOSE_PROFILES_LIST+=(osm)
export COMPOSE_PROFILES="${COMPOSE_PROFILES:-$(IFS=,; echo "${COMPOSE_PROFILES_LIST[*]}")}"

# The private Yukta package comes from a local copy (YUKTA_SRC_DIR) or GitHub (GITHUB_TOKEN). The build needs the secret to EXIST either way.
if [ -z "${GITHUB_TOKEN:-}" ] && [ -n "$(envval YUKTA_SRC_DIR)" ]; then export GITHUB_TOKEN="unused-with-a-local-YUKTA_SRC_DIR"; fi
[ -n "$(git rev-parse --short HEAD 2>/dev/null || true)" ] && export GEOINT_CUSTOMER_REV="${GEOINT_CUSTOMER_REV:-$(git rev-parse --short HEAD)}"
export GEOINT_ENV_FILE="$ENV_FILE"

compose() { docker compose --env-file "$ENV_FILE" -p "$PROJECT" "$@"; }
need_env() { [ -f "$ENV_FILE" ] || die "$ENV_FILE does not exist. Create it: cp .env.example .env  (docs/DEPLOY.md)"; }
doctor() { python3 tools/doctor.py --env "$ENV_FILE" "$@"; }
confirm() { if [ -t 0 ] && [ "${GEOINT_YES:-}" != 1 ]; then read -r -p "$1 [y/N] " a; [ "$a" = y ] || [ "$a" = Y ] || die "cancelled"; fi; }

image_exists() { docker image inspect "$1:$TAG" >/dev/null 2>&1; }

wait_healthy() {
  local timeout="${1:-300}" t=0 bad
  say "waiting for the containers to be healthy (up to ${timeout}s)"
  while [ "$t" -lt "$timeout" ]; do
    bad=""
    for s in "${SERVICES[@]}"; do
      cid="$(compose ps -q "$s" 2>/dev/null || true)"
      [ -n "$cid" ] || { bad="$s (not running)"; break; }
      st="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$cid")"
      case "$st" in healthy|running) ;; *) bad="$s ($st)"; break;; esac
    done
    [ -z "$bad" ] && { say "all containers are healthy"; return 0; }
    sleep 5; t=$((t + 5))
  done
  printf 'not healthy after %ss: %s\n' "$timeout" "$bad" >&2
  compose ps >&2 || true
  return 1
}

keep_previous() {
  for i in "${IMAGES[@]}"; do
    if image_exists "$i"; then docker tag "$i:$TAG" "$i:$TAG-previous"; fi
  done
}

do_build() { doctor || die "fix the blocking problems above first (or run: tools/geoint.sh fix)"; keep_previous; say "building (revision ${GEOINT_CUSTOMER_REV:-unknown})"; compose build "${BUILD_SERVICES[@]}"; docker tag "geoint-backend-mrs:$TAG" "geoint-backend-nl:$TAG"; docker tag "geoint-backend-mrs:$TAG" "geoint-backend-osm:$TAG"; docker tag "geoint-backend-mrs:$TAG" "geoint-backend:$TAG"; }

# The weather database runs as its own container (not part of this compose project). Join it to this stack's network under its own name so the backend can reach it
# (FORTRESS_WEATHER_DB_DSN host "weather"). Safe to repeat; set GEOINT_WEATHER_CONTAINER= (empty) to skip.
attach_weather() {
  local w net cid
  if grep -q "^GEOINT_WEATHER_CONTAINER=" "$ENV_FILE" 2>/dev/null; then w="$(envval GEOINT_WEATHER_CONTAINER)"; else w=weather; fi; [ -n "$w" ] || return 0
  docker inspect "$w" >/dev/null 2>&1 || { say "weather database container '$w' not found: weather layers stay off until it runs"; return 0; }
  cid="$(compose ps -q backend-mrs 2>/dev/null | head -1)"; [ -n "$cid" ] || cid="$(compose ps -q backend 2>/dev/null | head -1)"; [ -n "$cid" ] || return 0
  net="$(docker inspect -f '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$cid" | tr ' ' '\n' | grep -v ingest | head -1)"; [ -n "$net" ] || return 0
  if docker inspect -f '{{json .NetworkSettings.Networks}}' "$w" | grep -q "\"$net\""; then return 0; fi
  docker network connect --alias "$w" "$net" "$w" && say "joined '$w' to network $net"
}

do_up() {
  need_env; doctor || die "fix the blocking problems above first (or run: tools/geoint.sh fix)"
  for i in "${IMAGES[@]}"; do image_exists "$i" || { do_build; break; }; done
  say "starting project '$PROJECT' (tag '$TAG')"
  compose up -d --no-build "${SERVICES[@]}" phoenix
  attach_weather
  wait_healthy "${GEOINT_START_TIMEOUT:-300}"
}

do_smoke() { python3 tools/smoke.py --env "$ENV_FILE" --wait "${GEOINT_SMOKE_WAIT:-60}" "$@"; }

do_rollback() {
  for i in "${IMAGES[@]}"; do docker image inspect "$i:$TAG-previous" >/dev/null 2>&1 || die "no ':$TAG-previous' image for $i: nothing to roll back to"; done
  for i in "${IMAGES[@]}"; do docker tag "$i:$TAG-previous" "$i:$TAG"; done
  say "previous images restored; starting them"
  compose up -d --no-build --force-recreate "${SERVICES[@]}" phoenix
  wait_healthy "${GEOINT_START_TIMEOUT:-300}"
}

case "$CMD" in
  doctor) doctor "$@" ;;
  fix) doctor --fix ;;
  config) need_env; compose config | sed -E 's/((PASSWORD|SECRET|TOKEN|PEPPER|API_KEY)[A-Z_]*: ).*/\1<hidden>/' ;;
  build) need_env; do_build ;;
  up) do_up; do_smoke ;;
  down) need_env; confirm "stop project '$PROJECT'?"; compose down ;;
  status)
    need_env; compose ps
    for i in "${IMAGES[@]}"; do printf '%-18s revision %s\n' "$i:$TAG" "$(docker image inspect -f '{{index .Config.Labels "geoint.customer.rev"}}{{index .Config.Labels "geoint.rev"}}' "$i:$TAG" 2>/dev/null || echo '(not built)')"; done
    do_smoke --wait 0 ;;
  logs) need_env; compose logs -f --tail 100 "${1:-backend}" ;;
  smoke) need_env; do_smoke "$@" ;;
  backup)
    need_env
    say "asking the backend to take a verified backup (it runs inside the application, the only process that may open the database)"
    compose exec -T -e "WAIT_S=${GEOINT_BACKUP_TIMEOUT:-900}" backend python - <<'PY'
import os, sys, time
from geoint.platform.backup import TRIGGER_FILE, backup_root, read_status

root = backup_root()
root.mkdir(parents=True, exist_ok=True)
key = lambda s: (s.get("last_ok"), s.get("last_failed"))
before = key(read_status(root))
(root / TRIGGER_FILE).write_text("")
deadline = time.time() + int(os.environ.get("WAIT_S", "900"))
while time.time() < deadline:
    time.sleep(3)
    s = read_status(root)
    if key(s) != before:
        if s.get("last_ok") != before[0]:
            print(f"backup done: {s.get('last_backup')} ({s.get('last_size_mb')} MB, {s.get('last_seconds')} s)")
            sys.exit(0)
        print(f"backup FAILED: {s.get('last_error')}")
        sys.exit(1)
print("no backup finished in time (is the backend running with background jobs? GEOINT_ROLE must be all or worker)")
sys.exit(2)
PY
    ;;
  update)
    need_env
    "$0" --env "$ENV_FILE" backup || die "the backup failed: nothing was changed"
    do_build
    if do_up && do_smoke; then say "update complete: revision ${GEOINT_CUSTOMER_REV:-unknown} is serving"; else
      printf '\nthe new version did not come up healthy: rolling back to the previous images\n' >&2
      do_rollback && do_smoke --wait 0 && die "rolled back; the previous version is serving. Read the logs: tools/geoint.sh logs"
      die "ROLLBACK ALSO FAILED: see docs/DEPLOY.md (restore the database backup and start the previous images by hand)"
    fi ;;
  rollback) need_env; confirm "roll project '$PROJECT' back to the previous images?"; do_rollback; do_smoke --wait 0 ;;
  help|-h|--help) sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//' ;;
  *) die "unknown command '$CMD' (try: tools/geoint.sh help)" ;;
esac
