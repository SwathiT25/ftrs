#!/usr/bin/env bash
# Social embedding (bge-m3, 1024) of rows whose `embedding` is NULL, and the FAISS update. Needs landing_social access like translate_social.sh.
. "$(dirname "$0")/_common.sh"
NAME=fc-job-social-embed; fresh_container "$NAME"
export PG_HOST="$PGHOST" PG_PORT="$PGPORT" PG_DBNAME=landing_social PG_USER="${SOCIAL_PGUSER:-$PGUSER}" PG_PASSWORD="${SOCIAL_PGPASSWORD:-$PGPASSWORD}"
export PGOPTIONS="${SOCIAL_PGOPTIONS:--c idle_in_transaction_session_timeout=300000 -c lock_timeout=60000}" EMBED_MAX_ROWS_PER_TABLE="${EMBED_MAX_ROWS_PER_TABLE:-1500}"
exec docker run --rm --name "$NAME" --network host --user 10002 -v fc-preproc_indexer-state:/state/social-embed \
  -e APPSIDE_ALLOWED_HOSTS -e PG_HOST -e PG_PORT -e PG_DBNAME -e PG_USER -e PG_PASSWORD -e PGOPTIONS \
  -e EMBED_MAX_ROWS_PER_TABLE -e EMBEDDING_URL -e APPSIDE_STATE=/state/social-embed \
  --entrypoint python "$APPSIDE_IMAGE" -m enrich.social_embed --skip-index
