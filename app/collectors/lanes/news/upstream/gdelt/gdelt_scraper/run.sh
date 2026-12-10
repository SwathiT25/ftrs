#!/bin/bash
# Launch the primary scraper in the background with nohup, detached from the
# terminal, so it keeps running after you disconnect SSH.
#
# Usage:
#   ./run.sh                 -> fast Stage 1 plus export for all sheets
#   ./run.sh --all-sheets --all -> all requested stages for all sheets
#   ./run.sh --stage1        -> Stage 1 only
#   ./run.sh --sheet URLs_003 --all   -> one sheet, all stages

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR" || exit 1
source "$SCRIPT_DIR/venv/bin/activate"

if [ "$#" -eq 0 ]; then
    ARGS=(--all-sheets --stage1 --export --http-engine async --workers 1000 --parse-concurrency 32 --domain-concurrency 4)
else
    ARGS=("$@")
fi

echo "Launching: python -u $SCRIPT_DIR/code_safe_resume_fast_export.py ${ARGS[*]}"
nohup python -u "$SCRIPT_DIR/code_safe_resume_fast_export.py" "${ARGS[@]}" > "$SCRIPT_DIR/run.log" 2>&1 &
disown

echo "Started with PID $!"
echo "Watch progress with: tail -f $SCRIPT_DIR/run.log"
