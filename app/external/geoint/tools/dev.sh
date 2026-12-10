#!/usr/bin/env bash
# The DEV stack of GeoInt (http://<server>:8196). It is a separate Docker project (geoint_test) with its own containers, network, ports, data folder and
# pictures, built from this source tree. It can NEVER touch production (project geoint_fortress, http://<server>:8096): every command goes through this
# script, which always names the dev project and the dev env file, and refuses to run if the rendered configuration would use a production name or port.
#
#   tools/dev.sh up            build the dev images from the current source and (re)start the dev containers
#   tools/dev.sh up frontend   build and restart ONLY the named parts (backend, frontend, ingest, phoenix); the rest keeps running
#   tools/dev.sh down          stop the dev containers (data stays)
#   tools/dev.sh status        dev and production containers side by side (read-only)
#   tools/dev.sh logs [svc]    follow a dev container's log
#   tools/dev.sh refresh-db    replace the dev database by the newest verified nightly backup of production (dev is stopped meanwhile)
#   tools/dev.sh refresh-pictures   add pictures production has gained to the dev copy (never removes anything)
#   tools/dev.sh guard         only run the safety check
#
# NEVER run a plain `docker compose up` in this folder to "deploy dev": without these options it is PRODUCTION.
set -euo pipefail
cd "$(dirname "$0")/.."
PROJECT=geoint_test
ENVF="${GEOINT_ENV_FILE:-.env}"
# The NAS location comes from the env file (GEOINT_NAS_ROOT), never from this script.
envval() { sed -n "s/^$1=//p" "$ENVF" | tail -1; }
[ -f "$ENVF" ] || { echo "REFUSED: $ENVF is missing"; exit 2; }
NAS="$(envval GEOINT_NAS_ROOT)"
: "${NAS:?set GEOINT_NAS_ROOT in $ENVF (the NAS folder that holds GeoInt/ and GeoInt_dev/)}"
PROD_PICTURES="$NAS/GeoInt/locations"
DEV_PICTURES="$NAS/GeoInt_dev/locations"
PROD_BACKUPS="$NAS/GeoInt/db_backups"

# The backend build needs the GITHUB_TOKEN secret to exist. With YUKTA_SRC_DIR set (a local copy of the Yukta package) the token is never read.
if [ -z "${GITHUB_TOKEN:-}" ] && [ -n "$(envval YUKTA_SRC_DIR)" ]; then export GITHUB_TOKEN="unused-with-a-local-YUKTA_SRC_DIR"; fi
compose() { docker compose -p "$PROJECT" --env-file "$ENVF" "$@"; }

guard() {
  [ -f "$ENVF" ] || { echo "REFUSED: $ENVF is missing"; exit 2; }
  compose config --format json | python3 -c '
import json, sys
cfg = json.load(sys.stdin)
bad = []
if cfg.get("name") != "geoint_test":
    bad.append("project is %r, not geoint_test" % cfg.get("name"))
for name, svc in (cfg.get("services") or {}).items():
    cn = svc.get("container_name", "")
    if cn and not cn.startswith("geoint-test-"):
        bad.append("%s: container %s is not a dev name" % (name, cn))
    img = svc.get("image", "")
    if "geoint-" in img and not img.endswith(":test") and "arize" not in img:
        bad.append("%s: image %s is not a :test image" % (name, img))
    for p in svc.get("ports") or []:
        if str(p.get("published")) in ("8096", "8443", "6096"):
            bad.append("%s: publishes production port %s" % (name, p.get("published")))
    for v in svc.get("volumes") or []:
        src = str(v.get("source", ""))
        if src.rstrip("/").endswith("/geoint/data") or src.endswith("/geoint/data/db") or "/GeoInt/db_backups" in src or src.rstrip("/").endswith("/GeoInt/locations"):
            bad.append("%s: mounts production data %s" % (name, src))
if bad:
    print("REFUSED - the dev configuration would touch production:"); [print("  -", b) for b in bad]; sys.exit(2)
print("guard ok: project geoint_test, dev names and ports only, no production data mounted")
'
}

case "${1:-}" in
  guard) guard ;;
  build) guard; compose build backend frontend ingest ;;
  up)
    guard; shift
    # `up` alone: build and (re)start the whole dev stack. `up frontend` / `up backend ingest`: build ONLY those and restart ONLY those (--no-deps), so a change to one part does
    # not rebuild or restart the others (a backend restart takes about a minute and ends a running OSM check). Unchanged parts come from the layer cache in seconds.
    svcs=("$@")
    for s in "${svcs[@]}"; do case "$s" in backend|frontend|ingest|phoenix) ;; *) echo "unknown service '$s' (backend, frontend, ingest, phoenix)"; exit 2 ;; esac; done
    if [ ${#svcs[@]} -eq 0 ]; then
      compose build backend frontend ingest; compose up -d backend frontend ingest phoenix
    else
      building=(); for s in "${svcs[@]}"; do [ "$s" = phoenix ] || building+=("$s"); done
      [ ${#building[@]} -eq 0 ] || compose build "${building[@]}"
      compose up -d --no-deps "${svcs[@]}"
    fi
    compose ps ;;
  # Start from images that are ALREADY built (no build, so no private-model token needed): tag them :test first. Used for the SNSF revamp copy.
  up-prebuilt) guard; compose up -d --no-build backend frontend ingest phoenix; compose ps ;;
  down) guard; compose down ;;
  logs) guard; shift; compose logs -f --tail 100 "${@:-backend}" ;;
  status)
    echo "== DEV (geoint_test, :8196)"; docker ps -a --filter name=geoint-test --format '  {{.Names}}  {{.Status}}  {{.Ports}}'
    echo "== PRODUCTION (:8096) - read only"; docker ps -a --filter name=geoint-fortress --format '  {{.Names}}  {{.Status}}  {{.Ports}}' ;;
  refresh-db)
    guard
    ls -d "$PROD_BACKUPS"/geoint-* >/dev/null 2>&1 || { echo "no production backup found in $PROD_BACKUPS"; exit 1; }
    compose stop backend frontend || true
    stamp=$(date +%Y%m%d-%H%M%S)
    [ -f data/db/geoint_master.duckdb ] && mkdir -p data/db-old && mv data/db/geoint_master.duckdb* "data/db-old/" 2>/dev/null || true
    [ -d data/db-old ] && ls data/db-old | sed 's/^/  kept old dev database file: /' || true
    # production's backup folder stays read-only: the newest backup is copied to a scratch folder (the restore checks a backup by writing a scratch file beside it)
    newest=$(ls -d "$PROD_BACKUPS"/geoint-* | sort | tail -1)
    rm -rf data/restore-src && mkdir -p data/restore-src && cp -r "$newest" data/restore-src/
    docker run --rm --user "$(id -u):$(id -g)" --tmpfs /tmp:exec -e USER=dev --entrypoint python \
      -v "$PWD/data/db:/app/db" -v "$PWD/data/restore-src:/data/backups" -e PYTHONPATH=/app/src geoint-backend-mrs:test -c \
      "from pathlib import Path; from geoint.platform.backup import restore_latest; print(restore_latest(Path('/app/db/geoint_master.duckdb'), Path('/data/backups')))"
    rm -rf data/restore-src
    cp -p data/db/audit-anchors.log data/db/audit-anchors.log 2>/dev/null || true
    echo "dev database restored from the newest verified production backup ($stamp). Start it with: tools/dev.sh up" ;;
  refresh-pictures)
    guard
    mkdir -p "$DEV_PICTURES"
    rsync -rt --omit-dir-times --no-perms --ignore-existing --info=stats1 "$PROD_PICTURES/" "$DEV_PICTURES/" ;;
  *) sed -n '2,16p' "$0"; exit 1 ;;
esac
