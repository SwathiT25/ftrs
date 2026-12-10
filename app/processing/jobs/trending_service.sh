#!/usr/bin/env bash
# Trending (News Engine) ingest service, in its own container and state volume (never `news-ingest` / `news_engine_state` of the other deployment).
# Reads tmc.* labels + OpenSearch full-articles; writes schema news_engine only. Own scheduler: NEWS_INTERVAL_MINUTES.
. "$(dirname "$0")/_common.sh"
NAME="${TRENDING_CONTAINER:-fc-processing-trending}"
docker rm -f "$NAME" >/dev/null 2>&1 || true
[ -d "$REPO_ROOT/processing/trending/data/geo/natural_earth_v5.1.2" ] || "$REPO_ROOT/processing/trending/fetch_data.sh"
# values go through the environment and are passed by NAME only (passwords on the command line are visible in `ps`)
export NEWS_PG_HOST="$PGHOST" NEWS_PG_PORT="$PGPORT" NEWS_PG_DB="$PGDATABASE" NEWS_PG_USER="$PGUSER" NEWS_PG_PASSWORD="$PGPASSWORD"
export NEWS_OS_URL="$OPENSEARCH_URL" NEWS_OS_USER="$OPENSEARCH_USER" NEWS_OS_PASSWORD="$OPENSEARCH_PASSWORD"
exec docker run --rm --name "$NAME" --network host --memory "${TRENDING_MEM:-2g}" \
  -v fc_processing_trending_state:/state -v "$REPO_ROOT/processing/trending/data/geo:/app/data/geo:ro" \
  -e NEWS_PG_HOST -e NEWS_PG_PORT -e NEWS_PG_DB -e NEWS_PG_USER -e NEWS_PG_PASSWORD \
  -e NEWS_OS_URL -e NEWS_OS_USER -e NEWS_OS_PASSWORD -e NEWS_OS_VERIFY_CERTS=false \
  -e NEWS_STORE_SCHEMA_FROM_PATH=1 -e NEWS_STATE_DIR=/state -e NEWS_SCOPE_NAME=all -e NEWS_INTERVAL_MINUTES="${NEWS_INTERVAL_MINUTES:-60}" \
  -e NEWS_V2_CLUSTER_IST_HOURS="${NEWS_V2_CLUSTER_IST_HOURS:-0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23}" \
  -e NEWS_LEGACY_CLUSTERING=0 -e NEWS_CATCHUP_DAYS_PER_CYCLE="${NEWS_CATCHUP_DAYS_PER_CYCLE:-2}" -e NEWS_START_DATE="${NEWS_START_DATE:-$(date -u -d "-4 days" +%F)}" -e NEWS_CLUSTER_DEVICE=cpu \
  fortress/trending:dev python scripts/news_service.py run
