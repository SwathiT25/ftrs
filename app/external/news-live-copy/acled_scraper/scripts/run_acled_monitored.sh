#!/usr/bin/env bash

set -u

PROJECT_DIR="/home/sherya/anjali/news_media/acled_scraper"
LOG_DIR="$PROJECT_DIR/logs"
TIMESTAMP="$(date '+%Y%m%d_%H%M%S')"
LOG_FILE="$LOG_DIR/acled_pipeline_${TIMESTAMP}.log"

mkdir -p "$LOG_DIR"

log() {
    printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S %Z')" "$*" \
        | tee -a "$LOG_FILE"
}

log "ACLED pipeline started"
log "Pipeline: incremental ingestion followed by deletion synchronization"
log "Log file: $LOG_FILE"

START_EPOCH="$(date +%s)"

bash "$PROJECT_DIR/scripts/run_hourly_sync.sh" 2>&1 | tee -a "$LOG_FILE"
PIPELINE_STATUS=${PIPESTATUS[0]}

END_EPOCH="$(date +%s)"
DURATION=$((END_EPOCH - START_EPOCH))

if [ "$PIPELINE_STATUS" -eq 0 ]; then
    log "Final status: COMPLETED"
else
    log "Final status: FAILED"
fi

log "Exit code: $PIPELINE_STATUS"
log "Duration seconds: $DURATION"
log "ACLED pipeline finished"

exit "$PIPELINE_STATUS"
