#!/usr/bin/env bash
# Social Analytics offline/batch preprocessing on landing_social:
#   post_enrichment -> comment_enrichment -> metrics_daily/bursts -> cross_platform -> entity_rollup -> entity_risk_profiles
# Runs in the processing zone as role `preproc` (moved out of socialmon_backend so the app zone stays read-only on analytics).
# Usage: bash jobs/social_analytics.sh [--all | --stage <name>]
. "$(dirname "$0")/_common.sh"
IMG="${SOCIAL_ANALYTICS_IMAGE:-fortress/social-analytics:dev}"
if [ $# -eq 0 ]; then set -- --all; fi
exec docker run --rm --network host --user 10002 --cpus "${SOCIAL_ANALYTICS_CPUS:-2}" --memory "${SOCIAL_ANALYTICS_MEM:-2g}" \
  -e PGHOST -e PGPORT -e PGDATABASE=landing_social \
  -e PGUSER="${SOCIAL_PGUSER:-$PGUSER}" -e PGPASSWORD="${SOCIAL_PGPASSWORD:-$PGPASSWORD}" \
  -e PGOPTIONS="${SOCIAL_PGOPTIONS:--c idle_in_transaction_session_timeout=300000 -c lock_timeout=60000}" \
  -e SENTIMENT_SERVICE_URL="${SENTIMENT_SERVICE_URL:-}" \
  -e SOCIAL_ANALYTICS_POST_LIMIT="${SOCIAL_ANALYTICS_POST_LIMIT:-300}" -e SOCIAL_ANALYTICS_SINCE_DAYS="${SOCIAL_ANALYTICS_SINCE_DAYS:-0}" \
  -e SOCIAL_ANALYTICS_COMMENT_LIMIT="${SOCIAL_ANALYTICS_COMMENT_LIMIT:-3000}" \
  "$IMG" "$@"
