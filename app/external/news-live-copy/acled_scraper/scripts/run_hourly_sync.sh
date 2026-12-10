#!/usr/bin/env bash
# Runs incremental sync, then deletion sync. Paths are resolved relative to this
# script, so it works on any machine. Override PYTHON=/path/to/python if needed.
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -z "${PYTHON:-}" ]; then
    if [ -x "$PROJECT_ROOT/.venv/bin/python" ]; then
        PYTHON="$PROJECT_ROOT/.venv/bin/python"
    else
        PYTHON="/home/sherya/anjali/news_media/venv/bin/python"
    fi
fi
LOG="$PROJECT_ROOT/logs/hourly_sync_cron.log"
LOCK_FILE="${TMPDIR:-/tmp}/acled_hourly_sync.lock"

mkdir -p "$PROJECT_ROOT/logs"
cd "$PROJECT_ROOT"
exec >> "$LOG" 2>&1

echo "==============================="
echo "ACLED sync started: $(date)"

export PYTHON
flock -n "$LOCK_FILE" bash -c '
    "$PYTHON" scripts/run_incremental_ingestion.py
    "$PYTHON" scripts/run_deleted_sync.py
    echo "ACLED sync finished: $(date)"
' || echo "SKIPPED or FAILED (lock held or a step errored): $(date)"
