#!/bin/bash
# Process every completed IST hour, preserving a durable checkpoint so delayed
# cron runs catch up instead of silently skipping windows. A failed window is
# deliberately left uncheckpointed and is retried by the next invocation.

set -uo pipefail

if ! ulimit -Sn 65535; then
    echo "Unable to set the soft open-file limit to 65535; check the process hard limit" >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
LOG_DIR="$PROJECT_DIR/logs"
mkdir -p "$LOG_DIR"

ENV_FILE="${GDELT_PIPELINE_ENV:-$SCRIPT_DIR/.env}"
if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
fi

RUN_DATE="$(TZ=Asia/Kolkata date +%F)"
LOG_FILE="$LOG_DIR/hourly_pipeline_${RUN_DATE}.log"
exec > >(tee -a "$LOG_FILE") 2>&1

DB_LOGGER="$SCRIPT_DIR/pipeline_db_logger.py"
DB_LOG_SPOOL="$LOG_DIR/.db_log_spool"
RUN_ID="$("$PROJECT_DIR/venv/bin/python" -c 'import uuid; print(uuid.uuid4())')"
declare -A DB_STEP_OFFSETS=()

db_log() {
    if [ "${PIPELINE_DB_LOGGING_ENABLED:-1}" != "1" ]; then
        return 0
    fi
    "$PROJECT_DIR/venv/bin/python" "$DB_LOGGER" --spool-dir "$DB_LOG_SPOOL" "$@" || true
}

db_step_start() {
    local step="$1"
    shift
    DB_STEP_OFFSETS["$step"]="$(stat -c '%s' "$LOG_FILE" 2>/dev/null || echo 0)"
    db_log step-start --run-id "$RUN_ID" --step "$step" --log-file "$LOG_FILE" "$@"
}

db_step_end() {
    local step="$1"
    local exit_code="$2"
    local log_offset="${DB_STEP_OFFSETS["$step"]:-0}"
    db_log step-end --run-id "$RUN_ID" --step "$step" --exit-code "$exit_code" \
        --log-file "$LOG_FILE" --log-offset "$log_offset"
}

STATE_FILE="${HOURLY_STATE_FILE:-$LOG_DIR/hourly_pipeline_state.ist}"
LOCK_FILE="${HOURLY_LOCK_FILE:-$LOG_DIR/hourly_pipeline.lock}"
MAX_WINDOWS="${HOURLY_MAX_WINDOWS_PER_RUN:-24}"
case "$MAX_WINDOWS" in
    ''|*[!0-9]*|0)
        echo "HOURLY_MAX_WINDOWS_PER_RUN must be a positive integer" >&2
        exit 2
        ;;
esac

db_log run-start --run-id "$RUN_ID" --pipeline hourly_scheduler \
    --trigger hourly --run-date "$RUN_DATE" --log-file "$LOG_FILE" \
    --detail "max_windows_per_run=$MAX_WINDOWS"

# Do not let two cron invocations read/write the same checkpoint concurrently.
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    echo "Another hourly GDELT pipeline invocation is active; exiting"
    db_log run-end --run-id "$RUN_ID" --exit-code 0 --log-file "$LOG_FILE" \
        --detail 'skipped_reason=lock_busy' --force-flush
    exit 0
fi

# Unix epoch hours are UTC-aligned; derive the boundary from the IST wall
# clock so every window is exactly HH:00-HH+1:00 IST (not HH:30).
CURRENT_IST_DATE="$(TZ=Asia/Kolkata date +%Y-%m-%d)"
CURRENT_IST_HOUR="$(TZ=Asia/Kolkata date +%H)"
CURRENT_HOUR_EPOCH="$(TZ=Asia/Kolkata date -d "${CURRENT_IST_DATE} ${CURRENT_IST_HOUR}:00:00" +%s)"
TARGET_START_EPOCH=$((CURRENT_HOUR_EPOCH - 3600))

if [ -s "$STATE_FILE" ]; then
    LAST_COMPLETED_ISO="$(tr -d '\r\n' < "$STATE_FILE")"
    if ! LAST_COMPLETED_EPOCH="$(TZ=Asia/Kolkata date -d "$LAST_COMPLETED_ISO" +%s 2>/dev/null)"; then
        echo "Invalid hourly checkpoint in $STATE_FILE: $LAST_COMPLETED_ISO" >&2
        db_log run-end --run-id "$RUN_ID" --exit-code 2 --log-file "$LOG_FILE" \
            --detail 'failure=invalid_hourly_checkpoint' --force-flush
        exit 2
    fi
    NEXT_START_EPOCH=$((LAST_COMPLETED_EPOCH + 3600))
else
    # First run starts with the most recently completed hour.
    NEXT_START_EPOCH="$TARGET_START_EPOCH"
fi

if [ "$NEXT_START_EPOCH" -gt "$TARGET_START_EPOCH" ]; then
    echo "No completed IST hourly windows are pending"
    db_log run-end --run-id "$RUN_ID" --exit-code 0 --log-file "$LOG_FILE" \
        --detail 'windows_done=0' --detail 'remaining_windows=0' \
        --detail "checkpoint=${LAST_COMPLETED_ISO:-none}" --force-flush
    exit 0
fi

WINDOWS_DONE=0
LAST_COMPLETED_ISO="${LAST_COMPLETED_ISO:-}"
while [ "$NEXT_START_EPOCH" -le "$TARGET_START_EPOCH" ] && [ "$WINDOWS_DONE" -lt "$MAX_WINDOWS" ]; do
    TARGET_DATE="$(TZ=Asia/Kolkata date -d "@$NEXT_START_EPOCH" +%Y-%m-%d)"
    START_TIME="$(TZ=Asia/Kolkata date -d "@$NEXT_START_EPOCH" +%H:00)"
    END_EPOCH=$((NEXT_START_EPOCH + 3600))
    END_TIME="$(TZ=Asia/Kolkata date -d "@$END_EPOCH" +%H:00)"

    echo "Starting hourly GDELT window: ${TARGET_DATE} ${START_TIME}-${END_TIME} IST"
    WINDOW_STEP="gdelt_window_$(TZ=Asia/Kolkata date -d "@$NEXT_START_EPOCH" +%Y%m%d_%H%M)"
    db_step_start "$WINDOW_STEP" \
        --detail "target_date=$TARGET_DATE" \
        --detail "start_ist=$START_TIME" --detail "end_ist=$END_TIME"
    if GDELT_PIPELINE_TRIGGER=hourly GDELT_PIPELINE_PARENT_RUN_ID="$RUN_ID" \
        "$SCRIPT_DIR/run_daily_pipeline.sh" \
        --date "$TARGET_DATE" \
        --start-time "$START_TIME" \
        --end-time "$END_TIME" \
        --retry-after; then
        WINDOW_EXIT=0
    else
        WINDOW_EXIT=$?
    fi
    db_step_end "$WINDOW_STEP" "$WINDOW_EXIT"

    if [ "$WINDOW_EXIT" -eq 0 ]; then
        COMPLETED_ISO="$(TZ=Asia/Kolkata date -d "@$NEXT_START_EPOCH" --iso-8601=seconds)"
        STATE_TMP="${STATE_FILE}.tmp.$$"
        printf '%s\n' "$COMPLETED_ISO" > "$STATE_TMP"
        mv -f "$STATE_TMP" "$STATE_FILE"
        echo "Completed and checkpointed: ${COMPLETED_ISO}"
        LAST_COMPLETED_ISO="$COMPLETED_ISO"
    else
        echo "Hourly window failed; checkpoint was not advanced and it will be retried: ${TARGET_DATE} ${START_TIME}-${END_TIME} IST" >&2
        db_log run-end --run-id "$RUN_ID" --exit-code "$WINDOW_EXIT" \
            --log-file "$LOG_FILE" --detail "windows_done=$WINDOWS_DONE" \
            --detail "failed_window=${TARGET_DATE}T${START_TIME}:00+05:30" --force-flush
        exit 1
    fi

    WINDOWS_DONE=$((WINDOWS_DONE + 1))
    NEXT_START_EPOCH=$((NEXT_START_EPOCH + 3600))
done

if [ "$NEXT_START_EPOCH" -le "$TARGET_START_EPOCH" ]; then
    REMAINING_WINDOWS=$(( (TARGET_START_EPOCH - NEXT_START_EPOCH) / 3600 + 1 ))
    echo "Hourly catch-up limit reached; remaining IST windows: $REMAINING_WINDOWS"
else
    echo "Hourly pipeline is caught up through: $(TZ=Asia/Kolkata date -d "@$TARGET_START_EPOCH" --iso-8601=seconds)"
    REMAINING_WINDOWS=0
fi

db_log run-end --run-id "$RUN_ID" --exit-code 0 --log-file "$LOG_FILE" \
    --detail "windows_done=$WINDOWS_DONE" \
    --detail "remaining_windows=$REMAINING_WINDOWS" \
    --detail "checkpoint=${LAST_COMPLETED_ISO:-none}" --force-flush
