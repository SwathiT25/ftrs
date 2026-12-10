#!/bin/bash
# Upload the completed daily GDELT/trusted logs to the configured archive host.
# Authentication uses a dedicated SSH key; no password is passed to cron/SCP.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
LOG_DIR="$PROJECT_DIR/logs"

ENV_FILE="${GDELT_PIPELINE_ENV:-$SCRIPT_DIR/.env}"
if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
fi

RUN_DATE="$(TZ=Asia/Kolkata date +%Y-%m-%d)"
TARGET_DATE="$(TZ=Asia/Kolkata date -d yesterday +%Y-%m-%d)"
START_TIME=""
END_TIME=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --run-date)
            RUN_DATE="$2"; shift 2 ;;
        --target-date)
            TARGET_DATE="$2"; shift 2 ;;
        --start-time)
            START_TIME="$2"; shift 2 ;;
        --end-time)
            END_TIME="$2"; shift 2 ;;
        *)
            echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
done
if [ -n "$START_TIME" ] || [ -n "$END_TIME" ]; then
    if [ -z "$START_TIME" ] || [ -z "$END_TIME" ]; then
        echo "--start-time and --end-time must be supplied together" >&2
        exit 2
    fi
    START_TAG="${START_TIME//:/}"
    END_TAG="${END_TIME//:/}"
fi

ARCHIVE_LOG="$LOG_DIR/log_archive_${RUN_DATE}.log"
mkdir -p "$LOG_DIR"
exec >> "$ARCHIVE_LOG" 2>&1

echo "===== log archive started at $(TZ=Asia/Kolkata date -Iseconds) ====="

ARCHIVE_ENABLED="${LOG_ARCHIVE_ENABLED:-1}"
if [ "$ARCHIVE_ENABLED" != "1" ]; then
    echo "Log archive disabled (LOG_ARCHIVE_ENABLED=$ARCHIVE_ENABLED)"
    echo "===== log archive finished at $(TZ=Asia/Kolkata date -Iseconds) (archive_exit=0, disabled=1) ====="
    exit 0
fi

ARCHIVE_HOST="${LOG_ARCHIVE_HOST:-10.10.180.68}"
ARCHIVE_USER="${LOG_ARCHIVE_USER:-sherya}"
REMOTE_DIR="${LOG_ARCHIVE_REMOTE_DIR:-/home/sherya/Anjali/GDELT_LOGS}"
SSH_KEY="${LOG_ARCHIVE_SSH_KEY:-/home/pazil/.ssh/chai_tower_gdelt_logs}"
SSH_PORT="${LOG_ARCHIVE_PORT:-22}"
SSH_TIMEOUT="${LOG_ARCHIVE_CONNECT_TIMEOUT:-30}"
BACKLOG_SYNC_ENABLED="${LOG_ARCHIVE_BACKLOG_SYNC_ENABLED:-1}"
REMOTE="$ARCHIVE_USER@$ARCHIVE_HOST"

if [ ! -r "$SSH_KEY" ]; then
    echo "Archive SSH key is missing or unreadable: $SSH_KEY"
    echo "===== log archive finished at $(TZ=Asia/Kolkata date -Iseconds) (archive_exit=2) ====="
    exit 2
fi

SSH_OPTS=(
    -i "$SSH_KEY"
    -p "$SSH_PORT"
    -o BatchMode=yes
    -o StrictHostKeyChecking=accept-new
    -o ConnectTimeout="$SSH_TIMEOUT"
)
SCP_OPTS=(
    -i "$SSH_KEY"
    -P "$SSH_PORT"
    -o BatchMode=yes
    -o StrictHostKeyChecking=accept-new
    -o ConnectTimeout="$SSH_TIMEOUT"
)

REMOTE_DIR_Q="$(printf '%q' "$REMOTE_DIR")"
if ! ssh "${SSH_OPTS[@]}" "$REMOTE" "mkdir -p -- $REMOTE_DIR_Q"; then
    echo "Archive host unavailable; could not create/check remote archive directory: $REMOTE_DIR"
    echo "Data pipeline is fail-open for archive errors; a later hourly run will retry this upload"
    echo "===== log archive finished at $(TZ=Asia/Kolkata date -Iseconds) (archive_exit=1) ====="
    exit 1
fi

echo "Remote: $REMOTE:$REMOTE_DIR"
echo "Run date: $RUN_DATE; target GDELT date: $TARGET_DATE"
if [ -n "$START_TIME" ]; then
    echo "Target window: $START_TIME-$END_TIME IST"
fi

FILES=()
add_file() {
    local path="$1"
    local existing
    if [ -f "$path" ]; then
        for existing in "${FILES[@]}"; do
            if [ "$existing" = "$path" ]; then
                echo "Already queued: $(basename "$path")"
                return
            fi
        done
        FILES+=("$path")
        echo "Queued: $(basename "$path")"
    else
        echo "Not present, skipping: $(basename "$path")"
    fi
}

# Pipeline-level logs are named by the IST run date; per-target result/checkpoint
# files are named by the GDELT target IST date.
add_file "$LOG_DIR/gdelt_daily_pipeline_${RUN_DATE}.log"
add_file "$LOG_DIR/trusted_pipeline_${RUN_DATE}.log"
if [ -n "$START_TIME" ]; then
    add_file "$LOG_DIR/gdelt_daily_scrape_${TARGET_DATE}_${START_TAG}_to_${END_TAG}.jsonl"
    add_file "$LOG_DIR/gdelt_daily_scrape_${TARGET_DATE}_${START_TAG}_to_${END_TAG}_retry.jsonl"
    add_file "$LOG_DIR/gdelt_opensearch_${TARGET_DATE}_${START_TAG}_to_${END_TAG}.checkpoint.json"
else
    add_file "$LOG_DIR/gdelt_daily_scrape_${TARGET_DATE}.jsonl"
    add_file "$LOG_DIR/gdelt_daily_scrape_${TARGET_DATE}_retry.jsonl"
    add_file "$LOG_DIR/gdelt_opensearch_${TARGET_DATE}.checkpoint.json"
fi
# The trusted scraper names its result file by IST date.
add_file "$LOG_DIR/trusted_urls_scrape_${TARGET_DATE}.jsonl"
add_file "$LOG_DIR/trusted_urls_scrape_$(TZ=Asia/Kolkata date +%Y-%m-%d).jsonl"

if [ "${#FILES[@]}" -eq 0 ]; then
    echo "No date-specific logs found to upload"
    echo "===== log archive finished at $(TZ=Asia/Kolkata date -Iseconds) (archive_exit=1) ====="
    exit 1
fi

if scp "${SCP_OPTS[@]}" "${FILES[@]}" "$REMOTE:$REMOTE_DIR/"; then
    echo "SCP upload succeeded for ${#FILES[@]} file(s)"
    for path in "${FILES[@]}"; do
        echo "UPLOADED $(basename "$path")"
    done
    ARCHIVE_EXIT=0
else
    echo "SCP upload failed"
    ARCHIVE_EXIT=1
fi

# When the archive host returns after an outage, incrementally synchronize
# every local log so files missed during the outage are recovered as well.
# archive_all_logs.sh uses rsync, so unchanged files are not retransmitted.
if [ "$ARCHIVE_EXIT" -eq 0 ] && [ "$BACKLOG_SYNC_ENABLED" = "1" ]; then
    echo "Starting incremental backlog log sync"
    if LOG_ARCHIVE_ALL_QUIET=1 "$SCRIPT_DIR/archive_all_logs.sh"; then
        echo "Incremental backlog log sync succeeded"
    else
        echo "Incremental backlog log sync failed; current upload succeeded and a later run will retry"
        ARCHIVE_EXIT=1
    fi
elif [ "$BACKLOG_SYNC_ENABLED" != "1" ]; then
    echo "Incremental backlog log sync disabled (LOG_ARCHIVE_BACKLOG_SYNC_ENABLED=$BACKLOG_SYNC_ENABLED)"
fi

# Daily retention is applied after a successful upload. Date-stamped files are
# retained for the configured number of days; files without a date use mtime.
RETENTION_ENABLED="${LOG_ARCHIVE_RETENTION_ENABLED:-1}"
if [ "$ARCHIVE_EXIT" -eq 0 ] && [ "$RETENTION_ENABLED" = "1" ]; then
        KEEP_DAYS="${LOG_ARCHIVE_KEEP_DAYS:-60}"
        if ! [[ "$KEEP_DAYS" =~ ^[1-9][0-9]*$ ]]; then
            echo "Invalid LOG_ARCHIVE_KEEP_DAYS: $KEEP_DAYS"
            ARCHIVE_EXIT=1
        else
            if [ "$KEEP_DAYS" -lt 60 ]; then
                echo "Configured LOG_ARCHIVE_KEEP_DAYS=$KEEP_DAYS is below the required 60-day window; using 60"
                KEEP_DAYS=60
            fi

            KEEP_OFFSET=$((KEEP_DAYS - 1))
            CUTOFF_DATE="$(TZ=Asia/Kolkata date -d "$RUN_DATE - ${KEEP_OFFSET} days" +%Y-%m-%d 2>/dev/null || true)"
            if [ -z "$CUTOFF_DATE" ]; then
                echo "Could not calculate remote retention cutoff from run date: $RUN_DATE"
                ARCHIVE_EXIT=1
            else
                echo "Daily remote retention: keeping files from $CUTOFF_DATE through $RUN_DATE (${KEEP_DAYS} days)"
                REMOTE_DIR_Q="$(printf '%q' "$REMOTE_DIR")"
                CUTOFF_DATE_Q="$(printf '%q' "$CUTOFF_DATE")"
                if ssh "${SSH_OPTS[@]}" "$REMOTE" "bash -s -- $REMOTE_DIR_Q $CUTOFF_DATE_Q" <<'REMOTE_RETENTION'
set -u
remote_dir="$1"
cutoff_date="$2"
cutoff_epoch="$(date -d "$cutoff_date 00:00:00" +%s)"
deleted=0
kept=0
failures=0
while IFS= read -r -d '' file; do
    base="${file##*/}"
    date_part="$(printf '%s\n' "$base" | grep -oE '[0-9]{4}-[0-9]{2}-[0-9]{2}' | tail -n 1 || true)"
    remove=0
    reason="mtime"
    if [ -n "$date_part" ] && date -d "$date_part" +%Y-%m-%d >/dev/null 2>&1; then
        reason="filename date $date_part"
        if [[ "$date_part" < "$cutoff_date" ]]; then
            remove=1
        fi
    else
        mtime="$(stat -c '%Y' -- "$file")"
        if [ "$mtime" -lt "$cutoff_epoch" ]; then
            remove=1
        fi
    fi
    if [ "$remove" -eq 1 ]; then
        if rm -- "$file"; then
            printf 'DELETED %s (%s)\n' "$base" "$reason"
            deleted=$((deleted + 1))
        else
            printf 'FAILED_DELETE %s\n' "$base"
            failures=$((failures + 1))
        fi
    else
        printf 'KEPT %s\n' "$base"
        kept=$((kept + 1))
    fi
done < <(find "$remote_dir" -maxdepth 1 -type f -print0 | sort -z)
printf 'Remote retention summary: deleted=%s kept=%s failures=%s cutoff=%s\n' \
    "$deleted" "$kept" "$failures" "$cutoff_date"
if [ "$failures" -ne 0 ]; then
    exit 1
fi
REMOTE_RETENTION
                then
                    echo "Daily remote retention completed"
                    LOCAL_CUTOFF_EPOCH="$(TZ=Asia/Kolkata date -d "$CUTOFF_DATE 00:00:00" +%s)"
                    LOCAL_DELETED=0
                    LOCAL_FAILURES=0
                    while IFS= read -r -d '' LOCAL_FILE; do
                        LOCAL_BASE="${LOCAL_FILE##*/}"
                        LOCAL_DATE_PART="$(printf '%s\n' "$LOCAL_BASE" | grep -oE '[0-9]{4}-[0-9]{2}-[0-9]{2}' | tail -n 1 || true)"
                        LOCAL_REMOVE=0
                        if [ -n "$LOCAL_DATE_PART" ] && TZ=Asia/Kolkata date -d "$LOCAL_DATE_PART" +%Y-%m-%d >/dev/null 2>&1; then
                            if [[ "$LOCAL_DATE_PART" < "$CUTOFF_DATE" ]]; then
                                LOCAL_REMOVE=1
                            fi
                        else
                            LOCAL_MTIME="$(stat -c '%Y' -- "$LOCAL_FILE")"
                            if [ "$LOCAL_MTIME" -lt "$LOCAL_CUTOFF_EPOCH" ]; then
                                LOCAL_REMOVE=1
                            fi
                        fi
                        if [ "$LOCAL_REMOVE" -eq 1 ]; then
                            if rm -- "$LOCAL_FILE"; then
                                echo "LOCAL_DELETED $LOCAL_BASE"
                                LOCAL_DELETED=$((LOCAL_DELETED + 1))
                            else
                                echo "LOCAL_FAILED_DELETE $LOCAL_BASE"
                                LOCAL_FAILURES=$((LOCAL_FAILURES + 1))
                            fi
                        fi
                    done < <(find "$LOG_DIR" -maxdepth 1 -type f -print0 | sort -z)
                    echo "Local retention summary: deleted=$LOCAL_DELETED failures=$LOCAL_FAILURES cutoff=$CUTOFF_DATE"
                    if [ "$LOCAL_FAILURES" -ne 0 ]; then
                        ARCHIVE_EXIT=1
                    fi
                else
                    echo "Daily remote retention failed"
                    ARCHIVE_EXIT=1
                fi
            fi
        fi
elif [ "$ARCHIVE_EXIT" -ne 0 ]; then
    echo "Remote retention skipped because archive upload failed"
else
    echo "Remote retention disabled (LOG_ARCHIVE_RETENTION_ENABLED=$RETENTION_ENABLED)"
fi

echo "===== log archive finished at $(TZ=Asia/Kolkata date -Iseconds) (archive_exit=$ARCHIVE_EXIT) ====="
exit "$ARCHIVE_EXIT"
