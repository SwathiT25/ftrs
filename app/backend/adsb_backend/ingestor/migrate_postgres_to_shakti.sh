#!/usr/bin/env bash
# =============================================================================
# migrate_postgres_to_shakti.sh
# Copies all ADSB data from production fortress_ntxx_db → local ShaktiDB.
# Safe to run: never writes to or modifies production DB.
# Idempotent: tables are TRUNCATED before each copy to avoid duplicates on re-run.
# =============================================================================
set -euo pipefail

# One-off migration script, run manually -- credentials come from the
# environment only, never hardcoded in source.
# ─── Source (production — READ ONLY) ─────────────────────────────────────────
SRC_HOST="${SRC_HOST:-10.10.180.241}"
SRC_PORT="${SRC_PORT:-5433}"
SRC_USER="${SRC_USER:?SRC_USER is required}"
SRC_PASS="${SRC_PASS:?SRC_PASS is required}"
SRC_DB="${SRC_DB:-fortress_ntxx_db}"
SRC_SCHEMA="${SRC_SCHEMA:-flight_tracking_adsb}"
export PGPASSWORD="$SRC_PASS"
SRC_DSN="postgresql://${SRC_USER}:${SRC_PASS}@${SRC_HOST}:${SRC_PORT}/${SRC_DB}"

# ─── Destination (ShaktiDB — local) ──────────────────────────────────────────
DST_HOST="${DST_HOST:-127.0.0.1}"
DST_PORT="${DST_PORT:-13388}"
DST_USER="${DST_USER:?DST_USER is required}"
DST_PASS="${DST_PASS:?DST_PASS is required}"
DST_DB="${DST_DB:-shaktidb_flight}"
DST_SCHEMA="${DST_SCHEMA:-flight_tracking_adsb}"
DST_DSN="postgresql://${DST_USER}:${DST_PASS}@${DST_HOST}:${DST_PORT}/${DST_DB}"

LOG_FILE="$(dirname "$0")/migration_$(date +%Y%m%d_%H%M%S).log"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$LOG_FILE"; }
die() { log "ERROR: $*"; exit 1; }

log "======================================================="
log " ShaktiDB Migration — starting"
log "  Source : $SRC_HOST:$SRC_PORT/$SRC_DB"
log "  Dest   : $DST_HOST:$DST_PORT/$DST_DB"
log "  Log    : $LOG_FILE"
log "======================================================="

# ─── Pre-flight checks ────────────────────────────────────────────────────────
log "Checking source DB connectivity..."
PGPASSWORD="$SRC_PASS" psql -h "$SRC_HOST" -p "$SRC_PORT" -U "$SRC_USER" -d "$SRC_DB" \
  -c "SELECT 1" -q --tuples-only >/dev/null 2>&1 || die "Cannot connect to source DB at $SRC_HOST:$SRC_PORT"
log "  ✓ Source DB connected"

log "Checking ShaktiDB connectivity..."
PGPASSWORD="$DST_PASS" psql -h "$DST_HOST" -p "$DST_PORT" -U "$DST_USER" -d "$DST_DB" \
  -c "SELECT 1" -q --tuples-only >/dev/null 2>&1 || die "Cannot connect to ShaktiDB at $DST_HOST:$DST_PORT — is it running? Run: cd DB/shaktidb-docker && docker compose up -d"
log "  ✓ ShaktiDB connected"

log "Checking ShaktiDB schema exists..."
TABLE_COUNT=$(PGPASSWORD="$DST_PASS" psql -h "$DST_HOST" -p "$DST_PORT" -U "$DST_USER" -d "$DST_DB" \
  --tuples-only -c "SELECT count(*) FROM information_schema.tables WHERE table_schema='$DST_SCHEMA';" | tr -d ' \n')
[[ "$TABLE_COUNT" -ge "20" ]] || die "ShaktiDB schema has only $TABLE_COUNT tables, expected ≥20. Did 01-schema.sql run on first boot?"
log "  ✓ ShaktiDB schema OK ($TABLE_COUNT tables)"

# ─── Helper: copy one table via streaming COPY ───────────────────────────────
copy_table() {
    local table="$1"
    local fk_safe="${2:-false}"   # if true, skip TRUNCATE (has FK dependencies)

    log "──────────────────────────────────────────"
    log "Migrating: $SRC_SCHEMA.$table"

    # Count source rows
    local src_count
    src_count=$(PGPASSWORD="$SRC_PASS" psql -h "$SRC_HOST" -p "$SRC_PORT" -U "$SRC_USER" -d "$SRC_DB" \
      --tuples-only -c "SELECT COUNT(*) FROM $SRC_SCHEMA.$table;" 2>/dev/null | tr -d ' \n')
    log "  Source rows: $src_count"

    if [[ "$src_count" -eq "0" ]]; then
        log "  Skipping (empty table)"
        return 0
    fi

    # Disable FK checks + truncate destination, then stream copy
    PGPASSWORD="$DST_PASS" psql -h "$DST_HOST" -p "$DST_PORT" -U "$DST_USER" -d "$DST_DB" \
      -c "SET session_replication_role = replica;" \
      -c "TRUNCATE $DST_SCHEMA.$table RESTART IDENTITY CASCADE;" \
      -q 2>&1 | tee -a "$LOG_FILE"

    # Stream: source COPY TO stdout → destination COPY FROM stdin
    PGPASSWORD="$SRC_PASS" psql -h "$SRC_HOST" -p "$SRC_PORT" -U "$SRC_USER" -d "$SRC_DB" \
      -c "COPY $SRC_SCHEMA.$table TO STDOUT WITH (FORMAT binary);" 2>>"$LOG_FILE" \
    | PGPASSWORD="$DST_PASS" psql -h "$DST_HOST" -p "$DST_PORT" -U "$DST_USER" -d "$DST_DB" \
      -c "COPY $DST_SCHEMA.$table FROM STDIN WITH (FORMAT binary);" 2>&1 | tee -a "$LOG_FILE"

    # Verify destination count
    local dst_count
    dst_count=$(PGPASSWORD="$DST_PASS" psql -h "$DST_HOST" -p "$DST_PORT" -U "$DST_USER" -d "$DST_DB" \
      --tuples-only -c "SELECT COUNT(*) FROM $DST_SCHEMA.$table;" 2>/dev/null | tr -d ' \n')
    log "  Dest rows after copy: $dst_count"

    if [[ "$dst_count" -ne "$src_count" ]]; then
        log "  ⚠ Row count mismatch! src=$src_count dst=$dst_count"
    else
        log "  ✓ $table — $dst_count rows"
    fi
}

# ─── Reset FK checks helper ──────────────────────────────────────────────────
reset_session_role() {
    PGPASSWORD="$DST_PASS" psql -h "$DST_HOST" -p "$DST_PORT" -U "$DST_USER" -d "$DST_DB" \
      -c "SET session_replication_role = DEFAULT;" -q 2>&1 | tee -a "$LOG_FILE"
}

# =============================================================================
# MIGRATION ORDER
# Reference/lookup tables first → dependent tables last
# Skip: tactical_flights (live, repopulated by ingestor immediately)
# =============================================================================

log ""
log "=== Phase 1: Reference/lookup tables ==="
copy_table "master_countries"
copy_table "master_airport_locations"
copy_table "classification_master_aircraft_registry"

log ""
log "=== Phase 2: Configuration tables ==="
copy_table "rules_config"
copy_table "custom_rules"
copy_table "custom_user_rules"
copy_table "alert_settings"
copy_table "role_menu_permissions"

log ""
log "=== Phase 3: User tables ==="
copy_table "users"
copy_table "alert_recipients"
copy_table "user_alert_preferences"
copy_table "user_sessions"
copy_table "password_reset_requests"
copy_table "user_change_requests"

log ""
log "=== Phase 4: Operational tables ==="
copy_table "adsb_watchlist"
copy_table "pol_aircraft_profiles"
copy_table "registry_sync_log"
copy_table "chat_sessions"
copy_table "sent_alerts_log"
copy_table "border_zone_events"
copy_table "dedup_cache"
copy_table "flight_anomalies"

log ""
log "=== Phase 5: Large historical tables (may take 15-25 minutes) ==="
log "Starting tactical_flight_predictions (53M rows)..."
copy_table "tactical_flight_predictions"

log "Starting tactical_flight_history (13.7M rows / 3.3 GB)..."
copy_table "tactical_flight_history"

log ""
log "=== NOTE: tactical_flights (live) skipped — ingestor will populate it ==="

# ─── Reset sequences to correct values ───────────────────────────────────────
log ""
log "=== Resetting sequences to correct max values ==="
PGPASSWORD="$DST_PASS" psql -h "$DST_HOST" -p "$DST_PORT" -U "$DST_USER" -d "$DST_DB" -q <<'EOSQL' 2>&1 | tee -a "$LOG_FILE"
SELECT setval('flight_tracking_adsb.adsb_watchlist_id_seq',          COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.adsb_watchlist), 1));
SELECT setval('flight_tracking_adsb.alert_recipients_id_seq',         COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.alert_recipients), 1));
SELECT setval('flight_tracking_adsb.border_zone_events_id_seq',       COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.border_zone_events), 1));
SELECT setval('flight_tracking_adsb.chat_sessions_id_seq',            COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.chat_sessions), 1));
SELECT setval('flight_tracking_adsb.custom_rules_id_seq',             COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.custom_rules), 1));
SELECT setval('flight_tracking_adsb.dedup_cache_id_seq',              COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.dedup_cache), 1));
SELECT setval('flight_tracking_adsb.flight_anomalies_id_seq',         COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.flight_anomalies), 1));
SELECT setval('flight_tracking_adsb.password_reset_requests_id_seq',  COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.password_reset_requests), 1));
SELECT setval('flight_tracking_adsb.registry_sync_log_id_seq',        COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.registry_sync_log), 1));
SELECT setval('flight_tracking_adsb.sent_alerts_log_id_seq',          COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.sent_alerts_log), 1));
SELECT setval('flight_tracking_adsb.tactical_flight_history_id_seq',  COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.tactical_flight_history), 1));
SELECT setval('flight_tracking_adsb.tactical_flight_predictions_id_seq', COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.tactical_flight_predictions), 1));
SELECT setval('flight_tracking_adsb.user_change_requests_id_seq',     COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.user_change_requests), 1));
SELECT setval('flight_tracking_adsb.users_id_seq',                    COALESCE((SELECT MAX(id) FROM flight_tracking_adsb.users), 1));
EOSQL
log "  ✓ All sequences updated"

# ─── Final row count summary ─────────────────────────────────────────────────
log ""
log "=== Final row count summary in ShaktiDB ==="
PGPASSWORD="$DST_PASS" psql -h "$DST_HOST" -p "$DST_PORT" -U "$DST_USER" -d "$DST_DB" \
  --tuples-only -c "
SELECT relname AS table_name, n_live_tup AS rows
FROM pg_stat_user_tables
WHERE schemaname = '$DST_SCHEMA'
ORDER BY n_live_tup DESC;" 2>&1 | tee -a "$LOG_FILE"

log ""
log "======================================================="
log " Migration COMPLETE — see log at: $LOG_FILE"
log " Next steps:"
log "   1. Start local ingestor:  bash ingestor/start_ingestor.sh"
log "   2. Update backend .env:   add ADSB_DATABASE_URL line"
log "   3. Restart unified_api"
log "======================================================="
