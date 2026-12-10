#!/bin/sh
# Runs docker compose for OUR GeoInt: Kavin's compose file (in $SRC, unchanged apart from patches/) + fc-v2.yml.
#   SRC=~/fortress-v2/geoint LOCAL=~/fortress-v2/geoint-local sh gi.sh <compose args>   e.g.  build | up -d | ps | logs backend
#   sh gi.sh patch        apply patches/*.patch to $SRC once (idempotent)
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=${SRC:-$HOME/fortress-v2/geoint}; LOCAL=${LOCAL:-$HOME/fortress-v2/geoint-local}
export GEOINT_ENV_FILE="$LOCAL/geoint.env"
[ -f "$GEOINT_ENV_FILE" ] || { echo "no $GEOINT_ENV_FILE: run make_geoint_env.sh first"; exit 2; }
if [ "${1:-}" = patch ]; then
  for p in "$HERE"/patches/*.patch; do
    if (cd "$SRC" && patch -p1 -R --dry-run -s -f < "$p" >/dev/null 2>&1); then echo "already applied: $(basename "$p")"
    else (cd "$SRC" && patch -p1 -s -f < "$p") && echo "applied: $(basename "$p")" && echo "patched: $(basename "$p")" >> "$SRC/UPSTREAM_COMMIT"; fi
  done
  exit 0
fi
cd "$SRC"
docker compose --env-file "$GEOINT_ENV_FILE" -f docker-compose.yml -f "$HERE/fc-v2.yml" "$@"
# after up/restart: the GeoInt backend reaches our Fortress backend (sign-in) and links (LLM) on fc-shadow_app-internal, registered there
# under its container name ONLY (never `backend`, which is Fortress's name on that network)
case "${1:-}" in up|restart|start)
  B=$(docker ps --format '{{.Names}}' | grep -E '^geoint-.*-backend-mrs$' | head -1)
  if [ -n "$B" ] && ! docker inspect "$B" -f '{{json .NetworkSettings.Networks}}' | grep -q '"fc-shadow_app-internal"'; then
    docker network connect fc-shadow_app-internal "$B" && echo "$B joined fc-shadow_app-internal (container name only)"
  fi ;;
esac
