#!/usr/bin/env bash
# Move the EXACT images that run today to another server (no rebuild, no internet needed on the new server).
#
#   bash deploy/images.sh list                 # images used by our running containers (+ the EVG/appside ones if present)
#   bash deploy/images.sh save /data/fv2-images   # on the OLD server: one .tar.gz per image + SHA256SUMS (~15-20 GB)
#   bash deploy/images.sh load /data/fv2-images   # on the NEW server: checks SHA256SUMS, then docker load
#   bash deploy/images.sh pull user@oldhost      # on the NEW server: copy images straight over ssh (remote-DB set by default)
#   bash deploy/images.sh build                # alternative: build from source on the new server (needs internet + the
#                                              #   yukta GitHub token in the root .env; slower; tested piece by piece only)
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd); ROOT=${FORTRESS_ROOT:-$(dirname "$REPO")}
EXTRA=(fortress/appside:dev fortress/evg-worker:dev fortress/collector-base-http:dev fortress/collector-base-browser:dev
       fortress/collector-social:dev)

list() {
  { docker ps --format '{{.Label "com.docker.compose.project"}} {{.Names}}' | awk '$1 ~ /^(fc-|fortress-egress)/ || $2 ~ /^fc-preproc-/ {print $2}' |
      grep -v keshav | xargs -r docker inspect -f '{{.Config.Image}}'
    for i in "${EXTRA[@]}"; do docker image inspect "$i" >/dev/null 2>&1 && echo "$i"; done; } | sort -u
}

REMOTE_SET=(fortress-app-backend:v1 fortress-app-frontend:v1 nginx:1.28-alpine opensearchproject/opensearch:2.19.1 fortress/appside:dev fortress/factcheck-api:v1 fortress/factcheck-semantic:v1)

case ${1:-help} in
  list) list ;;
  pull)   # on the NEW server, straight from the old one over ssh (no files in between):
          #   bash deploy/images.sh pull <login>@192.168.200.15 [image ...]   (default: the 5 a remote-DB server needs, ~5 GB)
    src=${2:?ssh target, e.g. user@192.168.200.15}; shift 2 || true
    imgs=("$@"); [ ${#imgs[@]} = 0 ] && imgs=("${REMOTE_SET[@]}")
    for try in 1 2; do
      for img in "${imgs[@]}"; do
        docker image inspect "$img" >/dev/null 2>&1 && { echo "have $img"; continue; }
        echo "pull $img (try $try)"; ssh -C -n -o ServerAliveInterval=30 "$src" "docker save $img" | docker load | tail -1 || echo "  failed: $img"
      done
    done
    miss=0; for img in "${imgs[@]}"; do docker image inspect "$img" >/dev/null 2>&1 || { echo "MISSING: $img"; miss=1; }; done
    [ $miss = 0 ] && echo "all ${#imgs[@]} images present" || { echo "some images are missing - run again"; exit 1; } ;;
  save)
    out=${2:?output folder}; mkdir -p "$out"
    list | while read -r img; do
      f="$out/$(echo "$img" | tr '/:@' '___').tar.gz"
      [ -s "$f" ] && { echo "have $f"; continue; }
      echo "save $img"; docker save "$img" | gzip -1 > "$f.part" && mv "$f.part" "$f"
    done
    (cd "$out" && sha256sum ./*.tar.gz > SHA256SUMS && du -sh . | cut -f1 | sed 's/^/total: /') ;;
  load)
    in=${2:?input folder}; (cd "$in" && sha256sum -c --quiet SHA256SUMS) || { echo "checksum mismatch - copy again"; exit 1; }
    for f in "$in"/*.tar.gz; do echo "load $(basename "$f")"; gunzip -c "$f" | docker load | tail -1; done ;;
  build)
    cd "$REPO"; set -x
    docker build -f collectors/images/base-http.Dockerfile    -t fortress/collector-base-http:dev    collectors
    docker build -f collectors/images/base-browser.Dockerfile -t fortress/collector-base-browser:dev collectors
    docker compose --profile crawler --profile crawler-browsers build
    docker build -f collectors/lanes/social/Dockerfile -t fortress/collector-social:dev collectors
    docker build -f collectors/deploy/server/social-live/Dockerfile --build-context site=collectors/deploy/server/social-live -t fortress/collector-social-live:dev "$ROOT/social-live-copy/social_media"
    docker build -f collectors/deploy/server/news-live/Dockerfile -t fortress/news-live:dev collectors/deploy/server/news-live
    docker compose -p fortress-egress -f infra/egress/docker-compose.yml build
    docker compose --profile app build            # backend needs GITHUB_USER/GITHUB_TOKEN (yukta) in the root .env
    docker build -t fortress/appside:dev appside
    docker build -t fortress/imagery-relay:dev collectors/lanes/imagery/landing_relay
    docker build -t fortress/collector-imagery:dev collectors/lanes/imagery/upstream/sicd-ingestion/services/ingestion_service
    docker compose -p fc-weather -f collectors/deploy/server/weather/weather.yml build
    docker build -t fortress/nightlight-backend:dev "$ROOT/nightlight/nightlight_satellite"
    docker build -t fortress/nightlight-frontend:dev "$ROOT/nightlight/nightlight_satellite/frontend"
    docker compose -p fc-evg -f processing/evg/evg.yml --profile gpu build ;;
  *) sed -n '2,9p' "$0" ;;
esac
