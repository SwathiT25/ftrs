#!/usr/bin/env bash
# Gracefully stops the background scheduler started by start.sh.
# Sends SIGTERM, which scheduler.py catches -- it finishes the current
# cycle (if any) instead of being killed mid-write, then exits.
set -euo pipefail
cd "$(dirname "$0")"

PID_FILE="scheduler.pid"

if [ ! -f "$PID_FILE" ]; then
    echo "No PID file found ($PID_FILE). Is the scheduler running? (check: ps aux | grep scheduler.py)"
    exit 1
fi

PID="$(cat "$PID_FILE")"

if kill -0 "$PID" 2>/dev/null; then
    echo "Stopping scheduler (PID $PID)... it will finish its current cycle first."
    kill -TERM "$PID"
    rm -f "$PID_FILE"
    echo "Stop signal sent. Check logs/collector.log to confirm it shut down."
else
    echo "No process with PID $PID is running. Removing stale PID file."
    rm -f "$PID_FILE"
fi
