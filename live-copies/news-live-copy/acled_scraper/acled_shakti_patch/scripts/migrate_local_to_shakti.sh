#!/usr/bin/env bash
# Copy the ACLED tables from the LOCAL acled_db (schema public) into ShaktiDB (schema raw).
#  - streams straight between the two databases: no temp files, no extra disk on this server
#  - READ-ONLY on the local database; it never changes or deletes anything locally
#  - safe to re-run: a table that already has rows in ShaktiDB is skipped, and each table
#    is copied in ONE transaction, so a failure leaves that table empty (never half-copied)
# Needs PGHOST PGDATABASE PGUSER (PGPASSWORD or ~/.pgpass) in <project>/.env. Quote values
# containing special characters in single quotes.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; cd "$ROOT"
set -a; . ./.env; set +a
for v in PGHOST PGDATABASE PGUSER; do [ -n "${!v:-}" ] || { echo "ERROR: $v missing in .env"; exit 1; }; done
SRC_DB="${SRC_DB:-acled_db}"
SCHEMA="${ACLED_DB_SCHEMA:-raw}"
src() { env -u PGHOST -u PGPORT -u PGUSER -u PGPASSWORD -u PGDATABASE psql -X -q -At -d "$SRC_DB" "$@"; }
dst() { psql -X -q -At -v ON_ERROR_STOP=1 "$@"; }

echo "SOURCE (read-only): local database '$SRC_DB'"
echo "TARGET            : $(dst -c "SELECT current_database()||' on '||COALESCE(inet_server_addr()::text,'local socket')||' as '||current_user") -> schema $SCHEMA"
echo "Source size       : $(src -c "SELECT pg_size_pretty(pg_total_relation_size('public.acled_events'))") (acled_events). Make sure the target has this much free space."
if [ "${ASSUME_YES:-}" != "yes" ]; then read -r -p "Type 'yes' to copy into the TARGET above: " a; [ "$a" = "yes" ] || { echo "Cancelled, nothing changed."; exit 1; }; fi

echo "== creating tables (IF NOT EXISTS) =="
dst -f sql/01_acled_raw_ddl.sql >/dev/null

copy_table() {  # table  column-list  order-by
  local t="$1" cols="$2"
  local have; have=$(dst -c "SELECT count(*) FROM $SCHEMA.$t")
  if [ "$have" != "0" ]; then echo "SKIP $t: target already has $have rows"; return; fi
  echo "COPY $t ..."
  src -c "COPY (SELECT $cols FROM public.$t) TO STDOUT" | dst -c "COPY $SCHEMA.$t ($cols) FROM STDIN"
}
copy_table acled_events "event_id_cnty,event_date,year,time_precision,disorder_type,event_type,sub_event_type,actor1,assoc_actor_1,inter1,actor2,assoc_actor_2,inter2,interaction,civilian_targeting,iso,region,country,admin1,admin2,admin3,location,latitude,longitude,geo_precision,source,source_scale,notes,fatalities,tags,source_timestamp,raw_record,first_ingested_at,last_ingested_at"
copy_table acled_imported_files "file_path,batch_number,cursor_value,retrieved_at,record_count,inserted_count,updated_count,file_size_bytes,file_mtime,status,started_at,completed_at,error_message"
copy_table acled_ingestion_runs "run_id,pipeline_type,started_at,finished_at,status,fetched_count,inserted_count,updated_count,skipped_count,failed_count,retry_count,cursor_start,cursor_end,error_message,metadata"
copy_table acled_pipeline_checkpoints "pipeline_name,cursor_value,timestamp_value,status,updated_at,last_error"
dst -c "SELECT setval(pg_get_serial_sequence('$SCHEMA.acled_ingestion_runs','run_id'), COALESCE(MAX(run_id),1), MAX(run_id) IS NOT NULL) FROM $SCHEMA.acled_ingestion_runs" >/dev/null

echo "== verification (source vs target) =="
CHK="count(*)||' rows, '||count(DISTINCT event_id_cnty)||' ids, dates '||COALESCE(min(event_date)::text,'-')||'..'||COALESCE(max(event_date)::text,'-')||', md5 '||md5(COALESCE(string_agg(event_id_cnty||':'||COALESCE(source_timestamp::text,''),',' ORDER BY event_id_cnty),''))"
S=$(src -c "SELECT $CHK FROM public.acled_events"); T=$(dst -c "SELECT $CHK FROM $SCHEMA.acled_events")
echo "source events: $S"; echo "target events: $T"
bad=0; [ "$S" = "$T" ] && echo "acled_events: MATCH" || { echo "acled_events: MISMATCH"; bad=1; }
for t in acled_imported_files acled_ingestion_runs acled_pipeline_checkpoints; do
  a=$(src -c "SELECT count(*) FROM public.$t"); b=$(dst -c "SELECT count(*) FROM $SCHEMA.$t")
  [ "$a" = "$b" ] && echo "$t: $a = $b MATCH" || { echo "$t: source $a vs target $b MISMATCH"; bad=1; }
done
[ $bad = 0 ] && echo "ALL MATCH. Keep the local acled_db until you have also run the pipeline once on ShaktiDB." || { echo "PROBLEM: do not switch over."; exit 2; }
