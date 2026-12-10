#!/usr/bin/env bash
# Starts the collector scheduler as a background daemon (nohup), so it
# keeps running after you close your SSH session.
#
# Usage:
#   chmod +x start.sh stop.sh     # once
#   ./start.sh
#
set -euo pipefail
cd "$(dirname "$0")"

PID_FILE="scheduler.pid"
LOG_DIR="logs"
mkdir -p "$LOG_DIR"

if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    echo "Scheduler is already running (PID $(cat "$PID_FILE")). Nothing to do."
    exit 1
fi

# Prefer the venv's python if one exists, otherwise fall back to python3.
PY="python3"
if [ -x "venv/bin/python" ]; then
    PY="venv/bin/python"
fi

nohup "$PY" src/scheduler.py >> "$LOG_DIR/nohup.out" 2>&1 &
echo $! > "$PID_FILE"

echo "Scheduler started in the background. PID: $(cat "$PID_FILE")"
echo "Structured logs : $LOG_DIR/collector.log"
echo "Raw stdout/stderr: $LOG_DIR/nohup.out"
echo "Watch it live with:  tail -f $LOG_DIR/collector.log"
echo "Stop it with:         ./stop.sh"
