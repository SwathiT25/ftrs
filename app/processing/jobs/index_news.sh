#!/usr/bin/env bash
# Embed (bge-m3) and index new articles of one raw table into OpenSearch full-articles. $1 = scraped_articles | scraped_articles_trusted
# Resumable by checkpoint (/state/<table>.rewamp.json). The first run starts at the first row scraped inside the PROC_INDEX_HOURS window
# (default 72 h) instead of embedding the whole backlog; later runs continue from the checkpoint.
. "$(dirname "$0")/_common.sh"
T="${1:?source table}"; LIMIT="${INDEX_LIMIT:-100000000}"; CK="/state/$T.rewamp.json"
NAME="fc-job-index-news-$T"; fresh_container "$NAME"   # the calls below run one after the other, each removed on exit
RUN=(docker run --rm --name "$NAME" --network host --user 10002 -v fc-preproc_indexer-state:/state "${DB_ENV[@]}" "${OS_ENV[@]}")
START=()
if ! "${RUN[@]}" --entrypoint test "$APPSIDE_IMAGE" -f "$CK"; then
  SID=$("${RUN[@]}" --entrypoint python "$APPSIDE_IMAGE" -c "
import psycopg2; c=psycopg2.connect(); cur=c.cursor()
cur.execute(\"select coalesce(min(id),1) from raw.$T where scraped_at >= now() - interval '${PROC_INDEX_HOURS:-72} hours'\"); print(cur.fetchone()[0])")
  echo "first run for $T: starting at id $SID (window ${PROC_INDEX_HOURS:-72} h)"
  START=(--start-id "$SID")
fi
exec "${RUN[@]}" --entrypoint python "$APPSIDE_IMAGE" -m vendor.opensearch_ingestion --source-table "$T" --limit "$LIMIT" --checkpoint-file "$CK" --resume "${START[@]}"
