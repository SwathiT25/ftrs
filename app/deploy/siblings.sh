#!/usr/bin/env bash
# Put the crawler / app code that lives OUTSIDE this repo's own folders where deploy/stack.sh expects it.
#
# The stack mounts or builds from sibling folders of the repo (stack.sh: "Layout"):
#     $FORTRESS_ROOT/teamrepo   <- this repo (clone it under exactly this name)
#     $FORTRESS_ROOT/social-live-copy/social_media  news-live-copy  nightlight/nightlight_satellite  weather  tiles  geoint
#     $FORTRESS_ROOT/GDELT_Topic_Metrics_Pipeline   (the same code as processing/gtm)
# Their CODE is committed under external/<name>/ (deploy/export_repo.py builds that list); this script copies it into place.
#
#   bash deploy/siblings.sh sync       # copy external/* and processing/gtm into $FORTRESS_ROOT (never deletes, keeps .env and data)
#   bash deploy/siblings.sh check      # report what is missing
#   FORTRESS_ROOT=/srv/fortress-v2 bash deploy/siblings.sh sync
#
# Re-running is safe: files that exist are updated, nothing is removed, env files / sessions / data / logs are never touched.
# It does not change owners: the crawler containers run as SOCIAL_LIVE_UID / SOCIAL_LIVE_GID (root .env) and must be able to
# WRITE their folders. The last lines print the chown to run (with sudo) when needed.
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
ROOT=${FORTRESS_ROOT:-$(dirname "$REPO")}
EXT=$REPO/external

# source (relative to $REPO)                          destination (relative to $ROOT)
MAP=(
  "external/social-live-copy/social_media|social-live-copy/social_media"
  "external/news-live-copy|news-live-copy"
  "external/nightlight/nightlight_satellite|nightlight/nightlight_satellite"
  "external/weather|weather"
  "external/tiles|tiles"
  "external/geoint|geoint"
  "processing/gtm|GDELT_Topic_Metrics_Pipeline"
)
EXCLUDE=(--exclude '.env' --exclude '.env.*' --exclude '*.env' --exclude '__pycache__' --exclude '.venv' --exclude 'metrics_report'
         --exclude 'logs' --exclude 'state' --exclude 'hf_cache')

copy_tree() {  # src dst
  mkdir -p "$2"
  if command -v rsync >/dev/null 2>&1; then
    rsync -rlpt --no-owner --no-group "${EXCLUDE[@]}" "$1"/ "$2"/
  else
    cp -r --update=older "$1"/. "$2"/        # no rsync: plain copy, still never deletes
  fi
}

case ${1:-help} in
  sync)
    for m in "${MAP[@]}"; do
      src=$REPO/${m%%|*}; dst=$ROOT/${m##*|}
      if [ ! -d "$src" ]; then echo "MISSING in repo: ${m%%|*}"; continue; fi
      copy_tree "$src" "$dst"; echo "synced ${m%%|*} -> $dst ($(find "$dst" -type f | wc -l) files)"
    done
    mkdir -p "$ROOT/geoint-local/data" "$ROOT/nightlight/store"
    echo "created: $ROOT/geoint-local/data  $ROOT/nightlight/store (runtime data, empty)"
    uid=$(sed -n 's/^SOCIAL_LIVE_UID=//p' "$REPO/.env" 2>/dev/null | head -1); gid=$(sed -n 's/^SOCIAL_LIVE_GID=//p' "$REPO/.env" 2>/dev/null | head -1)
    echo
    echo "Next: the crawler containers write into these folders as uid:gid ${uid:-<SOCIAL_LIVE_UID>}:${gid:-<SOCIAL_LIVE_GID>} (root .env). Run:"
    echo "  sudo chown -R ${uid:-<uid>}:${gid:-<gid>} $ROOT/social-live-copy $ROOT/news-live-copy"
    echo "(Night Light: NL_UID in nightlight/nl.env; tiles: TILES_UID; GeoInt: see apps/geoint/README.md.)" ;;
  check)
    bad=0
    for m in "${MAP[@]}"; do
      dst=$ROOT/${m##*|}
      if [ -d "$dst" ] && [ -n "$(ls -A "$dst" 2>/dev/null)" ]; then printf 'ok       %s\n' "$dst"; else printf 'MISSING  %s\n' "$dst"; bad=1; fi
    done
    for f in social-live-copy/social_media/main.py GDELT_Topic_Metrics_Pipeline/gtm.sh geoint/docker-compose.yml tiles/config.json; do
      [ -e "$ROOT/$f" ] && printf 'ok       %s\n' "$f" || { printf 'MISSING  %s\n' "$f"; bad=1; }
    done
    exit $bad ;;
  *) sed -n '2,15p' "$0" ;;
esac
