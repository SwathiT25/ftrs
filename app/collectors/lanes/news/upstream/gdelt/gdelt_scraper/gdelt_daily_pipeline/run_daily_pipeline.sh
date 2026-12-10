#!/bin/bash
# Runs the full daily GDELT pipeline for "yesterday" (IST calendar day):
#   1. Download + load yesterday's GDELT events/mentions/gkg files.
#   2. Collect unique URLs from those 3 tables, scrape and ingest articles.
#   3. Ensure the full-article OpenSearch index exists and has GDELT mappings.
#   4. Embed and index that IST-day GDELT article set into OpenSearch.
#
# Intended for cron at 00:00 IST. Pass --date YYYY-MM-DD to backfill a day.
# Optional environment file: set GDELT_PIPELINE_ENV or create .env beside this
# script. It must provide OPENSEARCH_PASSWORD and either PGPASSWORD or a
# readable PGPASSFILE for the OpenSearch article reader.

set -uo pipefail

if ! ulimit -Sn 65535; then
    echo "Unable to set the soft open-file limit to 65535; check the process hard limit" >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
REPO_DIR="$(dirname "$PROJECT_DIR")"
OPENSEARCH_SCRIPT="$REPO_DIR/opensearch_ingestion.py"
CREATE_INDEX_SCRIPT="$REPO_DIR/10-create-full-article-index.sh"
TRUSTED_PIPELINE_SCRIPT="$SCRIPT_DIR/run_trusted_pipeline.sh"
LOG_DIR="$PROJECT_DIR/logs"
mkdir -p "$LOG_DIR"

ENV_FILE="${GDELT_PIPELINE_ENV:-$SCRIPT_DIR/.env}"
if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
fi

DATE_ARG=()
WINDOW_ARG=()
OS_WINDOW_ARG=()
START_TIME=""
END_TIME=""
RETRY_AFTER=0
while [ "$#" -gt 0 ]; do
    case "$1" in
        --date)
            [ "$#" -ge 2 ] || { echo "--date requires YYYY-MM-DD" >&2; exit 2; }
            DATE_ARG=(--date "$2"); shift 2 ;;
        --start-time)
            [ "$#" -ge 2 ] || { echo "--start-time requires HH:MM" >&2; exit 2; }
            START_TIME="$2"; shift 2 ;;
        --end-time)
            [ "$#" -ge 2 ] || { echo "--end-time requires HH:MM" >&2; exit 2; }
            END_TIME="$2"; shift 2 ;;
        --retry-after)
            RETRY_AFTER=1; shift ;;
        -h|--help)
            echo "Usage: $0 [--date YYYY-MM-DD] [--start-time HH:MM --end-time HH:MM] [--retry-after]"; exit 0 ;;
        *)
            echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
done
if [ -n "$START_TIME" ] || [ -n "$END_TIME" ]; then
    if [ -z "$START_TIME" ] || [ -z "$END_TIME" ]; then
        echo "--start-time and --end-time must be supplied together" >&2
        exit 2
    fi
    WINDOW_ARG=(--start-time "$START_TIME" --end-time "$END_TIME")
    OS_WINDOW_ARG=(--gdelt-start-time "$START_TIME" --gdelt-end-time "$END_TIME")
fi

if [ ! -x "$PROJECT_DIR/venv/bin/python" ]; then
    echo "Pipeline Python interpreter is missing: $PROJECT_DIR/venv/bin/python" >&2
    exit 2
fi
if [ ! -x "$CREATE_INDEX_SCRIPT" ]; then
    echo "OpenSearch index bootstrap is missing or not executable: $CREATE_INDEX_SCRIPT" >&2
    exit 2
fi
if [ ! -x "$TRUSTED_PIPELINE_SCRIPT" ]; then
    echo "Trusted pipeline is missing or not executable: $TRUSTED_PIPELINE_SCRIPT" >&2
    exit 2
fi

source "$PROJECT_DIR/venv/bin/activate"

RUN_DATE=$(TZ=Asia/Kolkata date +%Y-%m-%d)
TARGET_DATE=$(TZ=Asia/Kolkata date -d "yesterday" +%Y-%m-%d)
if [ "${#DATE_ARG[@]}" -eq 2 ]; then
    TARGET_DATE="${DATE_ARG[1]}"
fi
if ! date -d "$TARGET_DATE" +%Y-%m-%d >/dev/null 2>&1; then
    echo "Invalid target date: $TARGET_DATE" >&2
    exit 2
fi

if [ -n "$START_TIME" ]; then
    if ! date -d "1970-01-01 $START_TIME" +%H:%M >/dev/null 2>&1 \
       || ! date -d "1970-01-01 $END_TIME" +%H:%M >/dev/null 2>&1; then
        echo "Invalid time window; use HH:MM" >&2
        exit 2
    fi
    START_TAG="${START_TIME//:/}"
    END_TAG="${END_TIME//:/}"
    WINDOW_DESCRIPTION="Target IST window: $TARGET_DATE $START_TIME-$END_TIME"
    OPENSEARCH_CHECKPOINT="$LOG_DIR/gdelt_opensearch_${TARGET_DATE}_${START_TAG}_to_${END_TAG}.checkpoint.json"
else
    WINDOW_DESCRIPTION="Target IST date: $TARGET_DATE"
    OPENSEARCH_CHECKPOINT="$LOG_DIR/gdelt_opensearch_${TARGET_DATE}.checkpoint.json"
fi

OPENSEARCH_URL_VALUE="${OPENSEARCH_URL:-https://10.10.180.241:9200}"
OPENSEARCH_INDEX_VALUE="${OPENSEARCH_INDEX:-full-articles}"
OPENSEARCH_ALIAS_VALUE="${OPENSEARCH_ALIAS:-full-articles}"
OPENSEARCH_BOOTSTRAP_INDEX_VALUE="${OPENSEARCH_BOOTSTRAP_INDEX:-full-articles-000001}"
VECTOR_DIMENSION_VALUE="${VECTOR_DIMENSION:-1024}"
INDEX_SHARDS_VALUE="${INDEX_SHARDS:-1}"
INDEX_REPLICAS_VALUE="${INDEX_REPLICAS:-0}"
LOG_FILE="$LOG_DIR/gdelt_daily_pipeline_${RUN_DATE}.log"
DB_LOGGER="$SCRIPT_DIR/pipeline_db_logger.py"
DB_LOG_SPOOL="$LOG_DIR/.db_log_spool"
DB_LOG_DIAGNOSTIC="$LOG_DIR/pipeline_db_logger_${RUN_DATE}.log"
RUN_ID="$(python -c 'import uuid; print(uuid.uuid4())')"
declare -A DB_STEP_OFFSETS=()

db_log() {
    if [ "${PIPELINE_DB_LOGGING_ENABLED:-1}" != "1" ]; then
        return 0
    fi
    "$PROJECT_DIR/venv/bin/python" "$DB_LOGGER" --spool-dir "$DB_LOG_SPOOL" "$@" \
        >> "$DB_LOG_DIAGNOSTIC" 2>&1 || true
}

db_step_start() {
    local step="$1"
    shift
    local attempt=1
    if [ "$#" -gt 0 ] && [[ "$1" != --* ]]; then
        attempt="$1"
        shift
    fi
    DB_STEP_OFFSETS["$step:$attempt"]="$(stat -c '%s' "$LOG_FILE" 2>/dev/null || echo 0)"
    db_log step-start --run-id "$RUN_ID" --step "$step" --attempt "$attempt" \
        --log-file "$LOG_FILE" "$@"
}

db_step_end() {
    local step="$1"
    local exit_code="$2"
    local attempt="${3:-1}"
    local retry_pass="${4:-0}"
    local log_offset="${DB_STEP_OFFSETS["$step:$attempt"]:-0}"
    local retry_args=()
    if [ "$retry_pass" = "1" ]; then
        retry_args+=(--retry-pass)
    fi
    db_log step-end --run-id "$RUN_ID" --step "$step" --attempt "$attempt" \
        --exit-code "$exit_code" --log-file "$LOG_FILE" --log-offset "$log_offset" \
        "${retry_args[@]}"
}

WINDOW_START_ISO="${TARGET_DATE}T00:00:00+05:30"
WINDOW_END_DATE="$(TZ=Asia/Kolkata date -d "$TARGET_DATE +1 day" +%F)"
WINDOW_END_ISO="${WINDOW_END_DATE}T00:00:00+05:30"
if [ -n "$START_TIME" ]; then
    WINDOW_START_ISO="${TARGET_DATE}T${START_TIME}:00+05:30"
    WINDOW_END_DATE="$TARGET_DATE"
    if [ "$END_TIME" = "00:00" ] && [ "$START_TIME" != "00:00" ]; then
        WINDOW_END_DATE="$(TZ=Asia/Kolkata date -d "$TARGET_DATE +1 day" +%F)"
    fi
    WINDOW_END_ISO="${WINDOW_END_DATE}T${END_TIME}:00+05:30"
fi
db_log run-start --run-id "$RUN_ID" --pipeline gdelt_daily \
    --trigger "${GDELT_PIPELINE_TRIGGER:-scheduled_or_manual}" \
    --run-date "$RUN_DATE" --target-date "$TARGET_DATE" \
    --window-start "$WINDOW_START_ISO" --window-end "$WINDOW_END_ISO" \
    --parent-run-id "${GDELT_PIPELINE_PARENT_RUN_ID:-}" \
    --log-file "$LOG_FILE" --detail "retry_after=$RETRY_AFTER"

{
    echo "===== GDELT daily pipeline started at $(TZ=Asia/Kolkata date -Iseconds) ====="
    echo "$WINDOW_DESCRIPTION"

    echo "--- Step 1: GDELT events/mentions/gkg ingestion ---"
    db_step_start gdelt_download_load
    python -u "$SCRIPT_DIR/gdelt_ingest_daily.py" "${DATE_ARG[@]}" "${WINDOW_ARG[@]}"
    INGEST_EXIT=$?
    db_step_end gdelt_download_load "$INGEST_EXIT" 1 0

    echo "--- Step 2: unique-URL scrape + ingest into scraped_articles ---"
    db_step_start scrape_gdelt_urls 1 --detail max_url_retries=2
    python -u "$SCRIPT_DIR/scrape_daily_urls.py" "${DATE_ARG[@]}" "${WINDOW_ARG[@]}" --max-retries 2
    SCRAPE_EXIT=$?
    db_step_end scrape_gdelt_urls "$SCRAPE_EXIT" 1 0

    echo "--- Step 3: publication metadata persisted inline during scrape ---"
    db_step_start publication_metadata_inline
    PUBLICATION_EXIT=0
    db_step_end publication_metadata_inline "$PUBLICATION_EXIT"

    echo "--- Step 4: ensure full-article OpenSearch index and mappings ---"
    db_step_start opensearch_gdelt
    INDEX_BOOTSTRAP_EXIT=1
    OPENSEARCH_EXIT=1
    if [ "$PUBLICATION_EXIT" -ne 0 ]; then
        echo "OpenSearch stage blocked: publication metadata stage failed"
    elif [ "${GDELT_OPENSEARCH_STAGE:-1}" = "0" ]; then
        # sep v2: GDELT_OPENSEARCH_STAGE=0 = embedding/indexing is done on the app side from the pulled tables (landing mode)
        echo "OpenSearch stage handed to the app side (GDELT_OPENSEARCH_STAGE=0)"
        INDEX_BOOTSTRAP_EXIT=0; OPENSEARCH_EXIT=0
    elif [ -z "${OPENSEARCH_PASSWORD:-}" ]; then
        echo "OpenSearch stage blocked: OPENSEARCH_PASSWORD is not set"
    else
        OS_URL="$OPENSEARCH_URL_VALUE" \
        OS_ADMIN_PASSWORD="REDACTED" \
        OS_INDEX="$OPENSEARCH_BOOTSTRAP_INDEX_VALUE" \
        OS_ALIAS="$OPENSEARCH_ALIAS_VALUE" \
        VECTOR_DIMENSION="$VECTOR_DIMENSION_VALUE" \
        INDEX_SHARDS="$INDEX_SHARDS_VALUE" \
        INDEX_REPLICAS="$INDEX_REPLICAS_VALUE" \
        "$CREATE_INDEX_SCRIPT"
        INDEX_BOOTSTRAP_EXIT=$?

        if [ "$INDEX_BOOTSTRAP_EXIT" -ne 0 ]; then
            echo "OpenSearch stage blocked: index bootstrap failed"
        else
            echo "--- Step 5: embed + ingest GDELT articles into OpenSearch ---"
            PGPASSFILE_VALUE="${PGPASSFILE:-${HOME:-}/.pgpass}"
            if [ -z "${PGPASSWORD:-}" ] && [ ! -r "$PGPASSFILE_VALUE" ]; then
                echo "OpenSearch stage blocked: set PGPASSWORD or provide readable PGPASSFILE ($PGPASSFILE_VALUE)"
            else
                OPENSEARCH_URL="$OPENSEARCH_URL_VALUE" \
                OPENSEARCH_INDEX="$OPENSEARCH_INDEX_VALUE" \
                VECTOR_DIMENSION="$VECTOR_DIMENSION_VALUE" \
                python -u "$OPENSEARCH_SCRIPT" \
                    --gdelt-date "$TARGET_DATE" \
                    "${OS_WINDOW_ARG[@]}" \
                    --limit 1000000000 \
                    --checkpoint-file "$OPENSEARCH_CHECKPOINT" \
                    --resume
                OPENSEARCH_EXIT=$?
            fi
        fi
    fi
    db_step_end opensearch_gdelt "$OPENSEARCH_EXIT" 1 0

    echo "--- Step 6: scrape and index trusted articles ---"
    db_step_start trusted_subpipeline
    GDELT_PIPELINE_PARENT_RUN_ID="$RUN_ID" "$TRUSTED_PIPELINE_SCRIPT"
    TRUSTED_PIPELINE_EXIT=$?
    db_step_end trusted_subpipeline "$TRUSTED_PIPELINE_EXIT" 1 0

    RETRY_SCRAPE_EXIT=0
    RETRY_OPENSEARCH_EXIT=0
    if [ "$RETRY_AFTER" -eq 1 ]; then
        echo "--- Step 7: retry failed/pending GDELT URLs for this completed window ---"
        db_step_start retry_scrape_gdelt 1 --detail max_url_retries=2
        python -u "$SCRIPT_DIR/scrape_daily_urls.py" \
            "${DATE_ARG[@]}" "${WINDOW_ARG[@]}" \
            --max-retries 2 --result-suffix _retry
        RETRY_SCRAPE_EXIT=$?
        db_step_end retry_scrape_gdelt "$RETRY_SCRAPE_EXIT" 1 1

        if [ "$RETRY_SCRAPE_EXIT" -ne 0 ]; then
            echo "Retry OpenSearch stage blocked: retry scraping failed"
            RETRY_OPENSEARCH_EXIT=1
        elif [ "${GDELT_OPENSEARCH_STAGE:-1}" = "0" ]; then
            echo "Retry OpenSearch stage handed to the app side (GDELT_OPENSEARCH_STAGE=0)"
        elif [ -z "${OPENSEARCH_PASSWORD:-}" ]; then
            echo "Retry OpenSearch stage blocked: OPENSEARCH_PASSWORD is not set"
            RETRY_OPENSEARCH_EXIT=1
        else
            PGPASSFILE_VALUE="${PGPASSFILE:-${HOME:-}/.pgpass}"
            if [ -z "${PGPASSWORD:-}" ] && [ ! -r "$PGPASSFILE_VALUE" ]; then
                echo "Retry OpenSearch stage blocked: set PGPASSWORD or provide readable PGPASSFILE ($PGPASSFILE_VALUE)"
                RETRY_OPENSEARCH_EXIT=1
            else
                db_step_start retry_opensearch_gdelt 2
                echo "--- Step 8: embed + index newly recovered GDELT articles ---"
                OPENSEARCH_URL="$OPENSEARCH_URL_VALUE" \
                OPENSEARCH_INDEX="$OPENSEARCH_INDEX_VALUE" \
                VECTOR_DIMENSION="$VECTOR_DIMENSION_VALUE" \
                python -u "$OPENSEARCH_SCRIPT" \
                    --gdelt-date "$TARGET_DATE" \
                    "${OS_WINDOW_ARG[@]}" \
                    --limit 1000000000 \
                    --checkpoint-file "$OPENSEARCH_CHECKPOINT" \
                    --resume
                RETRY_OPENSEARCH_EXIT=$?
                db_step_end retry_opensearch_gdelt "$RETRY_OPENSEARCH_EXIT" 2 1
            fi
        fi
    fi

    PIPELINE_EXIT=0
    if [ "$INGEST_EXIT" -ne 0 ] || [ "$SCRAPE_EXIT" -ne 0 ] || [ "$PUBLICATION_EXIT" -ne 0 ] || [ "$INDEX_BOOTSTRAP_EXIT" -ne 0 ] || [ "$OPENSEARCH_EXIT" -ne 0 ] || [ "$TRUSTED_PIPELINE_EXIT" -ne 0 ] || [ "$RETRY_SCRAPE_EXIT" -ne 0 ] || [ "$RETRY_OPENSEARCH_EXIT" -ne 0 ]; then
        PIPELINE_EXIT=1
    fi
    echo "===== GDELT daily pipeline finished at $(TZ=Asia/Kolkata date -Iseconds) " \
         "(ingest_exit=$INGEST_EXIT, scrape_exit=$SCRAPE_EXIT, " \
         "publication_exit=$PUBLICATION_EXIT, " \
         "index_bootstrap_exit=$INDEX_BOOTSTRAP_EXIT, " \
         "opensearch_exit=$OPENSEARCH_EXIT, " \
         "trusted_pipeline_exit=$TRUSTED_PIPELINE_EXIT, " \
         "retry_scrape_exit=$RETRY_SCRAPE_EXIT, " \
         "retry_opensearch_exit=$RETRY_OPENSEARCH_EXIT) ====="
} >> "$LOG_FILE" 2>&1

LOG_ARCHIVE_EXIT=0
db_step_start log_archive
if [ "${LOG_ARCHIVE_ENABLED:-1}" = "1" ]; then
    "$SCRIPT_DIR/archive_daily_logs.sh" \
        --run-date "$RUN_DATE" \
        --target-date "$TARGET_DATE" \
        "${WINDOW_ARG[@]}"
    LOG_ARCHIVE_EXIT=$?
else
    echo "Log archive disabled (LOG_ARCHIVE_ENABLED=${LOG_ARCHIVE_ENABLED:-0})" >> "$LOG_FILE"
fi
db_step_end log_archive "$LOG_ARCHIVE_EXIT" 1 0

echo "Log archive exit: $LOG_ARCHIVE_EXIT" >> "$LOG_FILE"
if [ "$LOG_ARCHIVE_EXIT" -ne 0 ]; then
    # Log archival is best-effort. An unavailable archive host must never
    # make a successful data window fail or prevent the hourly checkpoint
    # from advancing. The next hourly invocation retries the upload.
    echo "WARNING: log archive unavailable (exit=$LOG_ARCHIVE_EXIT); continuing data pipeline and will retry next run" >> "$LOG_FILE"
fi

db_log run-end --run-id "$RUN_ID" --exit-code "$PIPELINE_EXIT" \
    --log-file "$LOG_FILE" \
    --detail "ingest_exit=$INGEST_EXIT" \
    --detail "scrape_exit=$SCRAPE_EXIT" \
    --detail "index_bootstrap_exit=$INDEX_BOOTSTRAP_EXIT" \
    --detail "opensearch_exit=$OPENSEARCH_EXIT" \
    --detail "trusted_pipeline_exit=$TRUSTED_PIPELINE_EXIT" \
    --detail "retry_scrape_exit=$RETRY_SCRAPE_EXIT" \
    --detail "retry_opensearch_exit=$RETRY_OPENSEARCH_EXIT" \
    --detail "log_archive_exit=$LOG_ARCHIVE_EXIT" --force-flush
exit "$PIPELINE_EXIT"
