#!/usr/bin/env bash
# One entry point for the whole pipeline.   ./fortress.sh help
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; cd "$ROOT"
KITPY="${KITPY:-$ROOT/processing/.venv-kit/bin/python}"
export FC_SECRETS_DIR="${FC_SECRETS_DIR:-$ROOT/processing/secrets}" FC_LEDGER="${FC_LEDGER:-$ROOT/processing/state/ledger.sqlite}" FC_PORT="${FC_PORT:-8780}"
APP_DIR="${FORTRESS_APP_DIR:-$HOME/Sharan/Fotress_07122026}"
PREPROC=(docker compose -p fc-preproc -f collectors/deploy/server/preproc.yml -f processing/compose/app-os-small.yml)
export APPSIDE_DIR="${APPSIDE_DIR:-$ROOT/appside}"

kit() {   # the scheduler, from a venv holding only pyyaml + the kit
  [ -x "$KITPY" ] || { python3 -m venv "$ROOT/processing/.venv-kit" && "$ROOT/processing/.venv-kit/bin/pip" -q install pyyaml -e collectors/kit; }
  mkdir -p processing/state; "$KITPY" -m fortress_collect "$@"; }

case "${1:-help}" in
  crawler)    # runs on the crawler host (Chaisvr): see collectors/deploy/server/README.md. Here: validate the lane files only.
              for l in news social adsb imagery; do [ -f "collectors/lanes/$l/feeds.yaml" ] && FC_SECRETS_DIR=/nonexistent kit validate "collectors/lanes/$l/feeds.yaml" | tail -1; done ;;
  processing)
    case "${2:-status}" in
      env)      python3 processing/tools/make_processing_env.py ;;
      images)   docker build -q -t fortress/appside:dev appside; docker build -q -t fortress/trending:dev processing/trending
                docker build -q -f processing/translate/Dockerfile -t fortress/translate:dev .
                docker build -q -t fortress/ner:dev appside/vendor/social_ner
                docker build -q -f appside/vendor/social_ner/Dockerfile.gpu -t fortress/ner:gpu appside/vendor/social_ner
                docker build -q -t fortress/social-analytics:dev processing/social_analytics ;;   # feed social-analytics (Trending, Sentiment, Viral, Spread, Entities)
      up)       "${PREPROC[@]}" up -d app-os
                docker rm -f fc-processing-translate >/dev/null 2>&1 || true
                docker run -d --name fc-processing-translate --restart unless-stopped --network host --memory 1g \
                  -e TRANSLATE_GEMMA_BASE_URL="${TRANSLATE_GEMMA_BASE_URL:-http://10.10.180.241:30004/v1}" -e TRANSLATE_INDICTRANS_SERVICE_URL="${TRANSLATE_INDICTRANS_SERVICE_URL:-http://127.0.0.1:8200}" \
                  -e TRANSLATE_GEMMA_CLIENT_TIMEOUT_S="${TRANSLATE_GEMMA_CLIENT_TIMEOUT_S:-25}" -e TRANSLATE_CACHE_ENABLED=false \
                  fortress/translate:dev uvicorn app:app --host 127.0.0.1 --port 18048 >/dev/null
                nohup "$KITPY" -m fortress_collect run processing/feeds.yaml > processing/state/scheduler.log 2>&1 &
                echo "scheduler started (log processing/state/scheduler.log, API :$FC_PORT)" ;;
      down)     pkill -f "fortress_collect run processing/feeds.yaml" || true; docker rm -f fc-processing-translate fc-processing-trending 2>/dev/null || true
                "${PREPROC[@]}" stop app-os ;;
      run-once) shift 2; kit run-once processing/feeds.yaml "$@" ;;
      validate) kit validate processing/feeds.yaml ;;
      status)   docker ps --format 'table {{.Names}}\t{{.Status}}' | grep -E "NAMES|fc-processing|fc-preproc" || true
                curl -fsS "localhost:$FC_PORT/runs" 2>/dev/null | head -c 1500 || echo "(scheduler API not answering)" ;;
      *) echo "processing {env|images|up|down|run-once [--feeds a,b]|validate|status}"; exit 2 ;;
    esac ;;
  app)
    case "${2:-status}" in
      env)    python3 deploy/app-fortress/make_backend_env.py ;;
      build)  docker build -f deploy/app-fortress/Dockerfile.backend -t fortress-app-backend:fotress-07122026 "$APP_DIR/backend"
              docker build -f "$APP_DIR/Dockerfile.frontend" -t fortress-app-frontend:fotress-07122026 "$APP_DIR" ;;
      up)     docker compose -p fc-app -f deploy/app-fortress/compose.yml up -d ;;
      down)   docker compose -p fc-app -f deploy/app-fortress/compose.yml down ;;
      status) docker compose -p fc-app -f deploy/app-fortress/compose.yml ps; curl -fsS localhost:8310/health 2>/dev/null | head -c 600 || true ;;
      *) echo "app {env|build|up|down|status}"; exit 2 ;;
    esac ;;
  cutover)
    case "${2:-}" in
      evg) echo "Stop the OLD EVG tick first (Complete_pipeline_test/evg_worker: touch state/supervisor.off state/pipeline.stop; kill its supervisor.sh/run_all.sh/tick.py), then it is the evg-live feed that runs."
           pgrep -af "tick.py --live" | grep -v pgrep || echo "no other EVG tick running: ok" ;;
      gtm) echo "ONE gtm supervisor per database. On the host that runs the old one: ./gtm.sh supervisor stop. Then set enabled: true for the gtm feed in processing/feeds.yaml and restart the scheduler."
           kit validate processing/feeds.yaml | grep gtm || true ;;
      *) echo "cutover {evg|gtm}"; exit 2 ;;
    esac ;;
  test)   shift; exec bash tests/run.sh "$@" ;;
  help|*) cat <<'H'
./fortress.sh crawler                     validate the crawler lane files (the crawler itself runs on Chaisvr: collectors/deploy/server)
./fortress.sh processing env|images|up|down|run-once|validate|status
./fortress.sh app env|build|up|down|status
./fortress.sh cutover evg|gtm
./fortress.sh test [l0|l1|...|all]
H
  ;;
esac
