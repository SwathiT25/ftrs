#!/bin/bash
# Scrapes manually registered trusted URLs, then indexes trusted articles.
# This can run standalone or immediately after run_daily_pipeline.sh.

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
REPO_DIR="$(dirname "$PROJECT_DIR")"
SCRAPER_SCRIPT="$SCRIPT_DIR/scrape_trusted_urls.py"
OPENSEARCH_SCRIPT="$REPO_DIR/opensearch_ingestion.py"
CREATE_INDEX_SCRIPT="$REPO_DIR/10-create-full-article-index.sh"
LOG_DIR="$PROJECT_DIR/logs"
mkdir -p "$LOG_DIR"

ENV_FILE="${GDELT_PIPELINE_ENV:-$SCRIPT_DIR/.env}"
if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
fi

if [ ! -x "$PROJECT_DIR/venv/bin/python" ]; then
    echo "Pipeline Python interpreter is missing: $PROJECT_DIR/venv/bin/python" >&2
    exit 2
fi
if [ ! -f "$SCRAPER_SCRIPT" ] || [ ! -x "$CREATE_INDEX_SCRIPT" ]; then
    echo "Trusted pipeline scripts are missing or not executable" >&2
    exit 2
fi

source "$PROJECT_DIR/venv/bin/activate"

RUN_DATE=$(TZ=Asia/Kolkata date +%Y-%m-%d)
LOG_FILE="$LOG_DIR/trusted_pipeline_${RUN_DATE}.log"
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
    local log_offset="${DB_STEP_OFFSETS["$step:$attempt"]:-0}"
    db_log step-end --run-id "$RUN_ID" --step "$step" --attempt "$attempt" \
        --exit-code "$exit_code" --log-file "$LOG_FILE" --log-offset "$log_offset"
}

db_log run-start --run-id "$RUN_ID" --pipeline trusted_articles \
    --trigger "${GDELT_PIPELINE_TRIGGER:-scheduled_or_manual}" \
    --run-date "$RUN_DATE" --parent-run-id "${GDELT_PIPELINE_PARENT_RUN_ID:-}" \
    --log-file "$LOG_FILE" --detail "max_url_retries=2"

OPENSEARCH_URL_VALUE="${OPENSEARCH_URL:-https://10.10.180.241:9200}"
OPENSEARCH_INDEX_VALUE="${OPENSEARCH_INDEX:-full-articles}"
OPENSEARCH_ALIAS_VALUE="${OPENSEARCH_ALIAS:-full-articles}"
OPENSEARCH_BOOTSTRAP_INDEX_VALUE="${OPENSEARCH_BOOTSTRAP_INDEX:-full-articles-000001}"
VECTOR_DIMENSION_VALUE="${VECTOR_DIMENSION:-1024}"
INDEX_SHARDS_VALUE="${INDEX_SHARDS:-1}"
INDEX_REPLICAS_VALUE="${INDEX_REPLICAS:-0}"

{
    echo "===== trusted article pipeline started at $(TZ=Asia/Kolkata date -Iseconds) ====="

    TRUSTED_SCRAPE_EXIT=1
    TRUSTED_OS_EXIT=1
    echo "--- Trusted step 1: scrape trusted URLs into scraped_articles_trusted ---"
    db_step_start trusted_scrape 1 --detail max_url_retries=2
    python -u "$SCRAPER_SCRIPT" --max-retries 2
    TRUSTED_SCRAPE_EXIT=$?
    db_step_end trusted_scrape "$TRUSTED_SCRAPE_EXIT"

    TRUSTED_PUBLICATION_EXIT=1
    db_step_start trusted_opensearch
    if [ "$TRUSTED_SCRAPE_EXIT" -ne 0 ]; then
        echo "Trusted OpenSearch stage blocked: trusted scraping failed"
    else
        echo "--- Trusted step 2: publication metadata persisted inline during scrape ---"
        TRUSTED_PUBLICATION_EXIT=0

        if [ "$TRUSTED_PUBLICATION_EXIT" -ne 0 ]; then
            echo "Trusted OpenSearch stage blocked: publication metadata stage failed"
        elif [ "${GDELT_OPENSEARCH_STAGE:-1}" = "0" ]; then
            # sep v2: GDELT_OPENSEARCH_STAGE=0 = embedding/indexing is done on the app side from the pulled tables (landing mode)
            echo "Trusted OpenSearch stage handed to the app side (GDELT_OPENSEARCH_STAGE=0)"
            TRUSTED_OS_EXIT=0
        elif [ -z "${OPENSEARCH_PASSWORD:-}" ]; then
            echo "Trusted OpenSearch stage blocked: OPENSEARCH_PASSWORD is not set"
        else
            if [ "${TRUSTED_SKIP_INDEX_BOOTSTRAP:-0}" = "1" ]; then
                INDEX_BOOTSTRAP_EXIT=0
                echo "--- Trusted step 3: reusing parent pipeline's OpenSearch index bootstrap ---"
            else
                echo "--- Trusted step 3: ensure full-article OpenSearch index and mappings ---"
                OS_URL="$OPENSEARCH_URL_VALUE" \
                OS_ADMIN_PASSWORD="REDACTED" \
                OS_INDEX="$OPENSEARCH_BOOTSTRAP_INDEX_VALUE" \
                OS_ALIAS="$OPENSEARCH_ALIAS_VALUE" \
                VECTOR_DIMENSION="$VECTOR_DIMENSION_VALUE" \
                INDEX_SHARDS="$INDEX_SHARDS_VALUE" \
                INDEX_REPLICAS="$INDEX_REPLICAS_VALUE" \
                "$CREATE_INDEX_SCRIPT"
                INDEX_BOOTSTRAP_EXIT=$?
            fi

            if [ "$INDEX_BOOTSTRAP_EXIT" -ne 0 ]; then
                echo "Trusted OpenSearch stage blocked: index bootstrap failed"
            else
                PGPASSFILE_VALUE="${PGPASSFILE:-}"
                if [ -z "$PGPASSFILE_VALUE" ]; then PGPASSFILE_VALUE="$HOME/.pgpass"; fi
                if [ -z "${PGPASSWORD:-}" ] && [ ! -r "$PGPASSFILE_VALUE" ]; then
                    echo "Trusted OpenSearch stage blocked: set PGPASSWORD or provide readable PGPASSFILE ($PGPASSFILE_VALUE)"
                else
                    echo "--- Trusted step 4: index trusted articles into OpenSearch ---"
                    OPENSEARCH_URL="$OPENSEARCH_URL_VALUE" \
                    OPENSEARCH_INDEX="$OPENSEARCH_INDEX_VALUE" \
                    VECTOR_DIMENSION="$VECTOR_DIMENSION_VALUE" \
                    python -u "$OPENSEARCH_SCRIPT" \
                        --source-table scraped_articles_trusted \
                        --limit 1000000000 \
                        --reconcile-missing
                    TRUSTED_OS_EXIT=$?
                fi
            fi
        fi
    fi
    db_step_end trusted_opensearch "$TRUSTED_OS_EXIT"

    PIPELINE_EXIT=0
    if [ "$TRUSTED_SCRAPE_EXIT" -ne 0 ] || [ "$TRUSTED_PUBLICATION_EXIT" -ne 0 ] || [ "$TRUSTED_OS_EXIT" -ne 0 ]; then
        PIPELINE_EXIT=1
    fi
    echo "===== trusted article pipeline finished at $(TZ=Asia/Kolkata date -Iseconds) " \
         "(scrape_exit=$TRUSTED_SCRAPE_EXIT, publication_exit=$TRUSTED_PUBLICATION_EXIT, " \
         "opensearch_exit=$TRUSTED_OS_EXIT) ====="
} >> "$LOG_FILE" 2>&1

db_log run-end --run-id "$RUN_ID" --exit-code "$PIPELINE_EXIT" \
    --log-file "$LOG_FILE" \
    --detail "scrape_exit=$TRUSTED_SCRAPE_EXIT" \
    --detail "publication_exit=$TRUSTED_PUBLICATION_EXIT" \
    --detail "opensearch_exit=$TRUSTED_OS_EXIT" --force-flush
exit "$PIPELINE_EXIT"
