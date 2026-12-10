#!/usr/bin/env bash
# Social Topic & Theme Labelling on landing_social:
# Calls hosted Gemma (gemma-4-26b-a4b-it) and writes `topic` / `subtopic` columns on 23 platform tables as role `preproc`.
# Requires GEMMA_URL and GEMMA_MODEL in processing.env (kept disabled in feeds.yaml until configured).
. "$(dirname "$0")/_common.sh"
: "${GEMMA_URL:?GEMMA_URL not set (secrets processing.env)}"
IMG="${SOCIAL_TOPICS_IMAGE:-fortress/social-topics:dev}"
if [ $# -eq 0 ]; then set -- --confirm-run; fi
exec docker run --rm --network host --user 10002 --cpus "${SOCIAL_TOPICS_CPUS:-2}" --memory "${SOCIAL_TOPICS_MEM:-2g}" \
  -e SHAKTI_PG_HOST="$PGHOST" -e SHAKTI_PG_PORT="$PGPORT" -e SHAKTI_PG_DB=landing_social \
  -e SHAKTI_PG_USER="${SOCIAL_PGUSER:-$PGUSER}" -e SHAKTI_PG_PASSWORD="${SOCIAL_PGPASSWORD:-$PGPASSWORD}" \
  -e PGOPTIONS="${SOCIAL_PGOPTIONS:--c idle_in_transaction_session_timeout=300000 -c lock_timeout=60000}" \
  -e GEMMA_URL -e GEMMA_MODEL="${GEMMA_MODEL:-gemma-4-26b-a4b-it}" -e GEMMA_API_KEY="${GEMMA_API_KEY:-}" \
  -e GEMMA_TIMEOUT="${GEMMA_TIMEOUT:-240}" -e GEMMA_MAX_CONCURRENCY="${GEMMA_MAX_CONCURRENCY:-16}" \
  -e LABEL_TABLES="${LABEL_TABLES:-all}" -e WRITE_DB="${WRITE_DB:-true}" \
  "$IMG" "$@"
