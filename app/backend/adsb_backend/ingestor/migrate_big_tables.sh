#!/usr/bin/env bash
# =============================================================================
# migrate_big_tables.sh  v2 — no per-batch COUNT (too slow on 36M+ rows)
# Resumes from RESUME_FROM_ID if set. Migrates in 2M chunks via CSV.
# =============================================================================
set -euo pipefail

WHAT="${1:-both}"          # predictions | history | both
RESUME_FROM="${2:-1}"      # override: start id, e.g. 36540001 to resume

# One-off migration script, run manually -- credentials come from the
# environment only, never hardcoded in source.
SRC_HOST="${SRC_HOST:-10.10.180.241}"; SRC_PORT="${SRC_PORT:-5433}"; SRC_USER="${SRC_USER:?SRC_USER is required}"
SRC_PASS="${SRC_PASS:?SRC_PASS is required}"; SRC_DB="${SRC_DB:-fortress_ntxx_db}"; SRC_SCHEMA="${SRC_SCHEMA:-flight_tracking_adsb}"

DST_HOST="${DST_HOST:-127.0.0.1}"; DST_PORT="${DST_PORT:-13388}"; DST_USER="${DST_USER:?DST_USER is required}"
DST_PASS="${DST_PASS:?DST_PASS is required}"; DST_DB="${DST_DB:-shaktidb_flight}"; DST_SCHEMA="${DST_SCHEMA:-flight_tracking_adsb}"

LOG_FILE="$(dirname "$0")/migrate_big2_$(date +%Y%m%d_%H%M%S).log"
CHUNK=2000000   # 2M rows per batch for speed

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$LOG_FILE"; }
die() { log "ERROR: $*"; exit 1; }

src_psql() { PGPASSWORD="$SRC_PASS" psql -h "$SRC_HOST" -p "$SRC_PORT" -U "$SRC_USER" -d "$SRC_DB" --tuples-only "$@"; }
dst_psql() { PGPASSWORD="$DST_PASS" psql -h "$DST_HOST" -p "$DST_PORT" -U "$DST_USER" -d "$DST_DB" "$@"; }

log "======================================================="
log " Big-table chunked migration v2 — starting"
log "  Source : $SRC_HOST:$SRC_PORT/$SRC_DB"
log "  Dest   : $DST_HOST:$DST_PORT/$DST_DB"
log "  Chunk  : $CHUNK rows per batch (2M)"
log "  Tables : $WHAT   Resume-from: $RESUME_FROM"
log "  Log    : $LOG_FILE"
log "======================================================="

PGPASSWORD="$SRC_PASS" psql -h "$SRC_HOST" -p "$SRC_PORT" -U "$SRC_USER" -d "$SRC_DB" \
  -c "SELECT 1" -q --tuples-only >/dev/null 2>&1 || die "Cannot connect to source"
PGPASSWORD="$DST_PASS" psql -h "$DST_HOST" -p "$DST_PORT" -U "$DST_USER" -d "$DST_DB" \
  -c "SELECT 1" -q --tuples-only >/dev/null 2>&1 || die "Cannot connect to ShaktiDB"
log "✓ Both DBs connected"

copy_chunked() {
    local table="$1"
    local resume_id="${2:-1}"
    local full_src="${SRC_SCHEMA}.${table}"
    local full_dst="${DST_SCHEMA}.${table}"

    log "──────────────────────────────────────────"
    log "Chunked copy: $full_src  (resume from id $resume_id)"

    local max_id
    max_id=$(src_psql -c "SELECT MAX(id) FROM ${full_src};" | tr -d ' \n')
    local total
    total=$(src_psql -c "SELECT COUNT(*) FROM ${full_src};" | tr -d ' \n')
    log "  Total rows: $total  (max_id=$max_id)"

    # Only TRUNCATE if starting from the beginning
    if [[ "$resume_id" -le "1" ]]; then
        dst_psql -c "SET session_replication_role = replica;" \
                 -c "TRUNCATE ${full_dst} RESTART IDENTITY CASCADE;" -q 2>&1 | tee -a "$LOG_FILE"
        log "  Destination truncated (fresh start)"
    else
        log "  RESUMING — NOT truncating (keeping existing rows)"
    fi

    local start_id=$resume_id
    local batch=0

    while [[ $start_id -le $max_id ]]; do
        local end_id=$(( start_id + CHUNK - 1 ))
        batch=$(( batch + 1 ))
        log "  Batch $batch: id $start_id → $end_id"

        # Use CSV — no binary encoding issues; no socket timeout from COUNT
        PGPASSWORD="$SRC_PASS" psql -h "$SRC_HOST" -p "$SRC_PORT" -U "$SRC_USER" -d "$SRC_DB" \
          -c "COPY (SELECT * FROM ${full_src} WHERE id >= ${start_id} AND id <= ${end_id} ORDER BY id) TO STDOUT WITH (FORMAT csv);" \
          2>>"$LOG_FILE" \
        | PGPASSWORD="$DST_PASS" psql -h "$DST_HOST" -p "$DST_PORT" -U "$DST_USER" -d "$DST_DB" \
          -c "COPY ${full_dst} FROM STDIN WITH (FORMAT csv);" \
          2>&1 | tee -a "$LOG_FILE"

        log "  ✓ Batch $batch done (id up to $end_id)"
        start_id=$(( end_id + 1 ))
    done

    # Final count from destination (one count at the end only)
    local dst_count
    dst_count=$(PGPASSWORD="$DST_PASS" psql -h "$DST_HOST" -p "$DST_PORT" -U "$DST_USER" -d "$DST_DB" \
      --tuples-only -c "SELECT COUNT(*) FROM ${full_dst};" | tr -d ' \n')

    if [[ "$dst_count" -eq "$total" ]]; then
        log "  ✅ $table DONE — $dst_count / $total rows matched"
    else
        log "  ⚠ $table DONE — dst=$dst_count src=$total (gap: $(( total - dst_count )))"
    fi
}

START_TIME=$(date +%s)

if [[ "$WHAT" == "predictions" ]] || [[ "$WHAT" == "both" ]]; then
    copy_chunked "tactical_flight_predictions" "$RESUME_FROM"
fi

if [[ "$WHAT" == "history" ]] || [[ "$WHAT" == "both" ]]; then
    # History always from 1 (wasn't started yet)
    copy_chunked "tactical_flight_history" "1"
fi

# Reset sequences once at the end
log "Resetting sequences..."
dst_psql -q <<'EOSQL' 2>&1 | tee -a "$LOG_FILE"
SELECT setval('flight_tracking_adsb.tactical_flight_history_id_seq',
  COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.tactical_flight_history), 1));
SELECT setval('flight_tracking_adsb.tactical_flight_predictions_id_seq',
  COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.tactical_flight_predictions), 1));
EOSQL
log "✓ Sequences reset"

END_TIME=$(date +%s)
ELAPSED=$(( END_TIME - START_TIME ))
log ""
log "======================================================="
log " COMPLETE in $(( ELAPSED / 60 ))m $(( ELAPSED % 60 ))s"
PGPASSWORD="$DST_PASS" psql -h "$DST_HOST" -p "$DST_PORT" -U "$DST_USER" -d "$DST_DB" \
  --tuples-only -c "SELECT relname, n_live_tup FROM pg_stat_user_tables
  WHERE schemaname='$DST_SCHEMA' AND relname IN ('tactical_flight_predictions','tactical_flight_history')
  ORDER BY n_live_tup DESC;" 2>&1 | tee -a "$LOG_FILE"
log "======================================================="
