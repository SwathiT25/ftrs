#!/usr/bin/env bash
# Stop the local ShaktiDB ingestor
INGESTOR_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PID_FILE="$INGESTOR_DIR/ingestor.pid"

if [[ ! -f "$PID_FILE" ]]; then
    echo "No PID file found. Ingestor may not be running."
    exit 0
fi

PID=$(cat "$PID_FILE")
if kill -0 "$PID" 2>/dev/null; then
    kill "$PID"
    rm -f "$PID_FILE"
    echo "Ingestor stopped (was PID $PID)"
else
    echo "Ingestor was not running (stale PID $PID). Cleaned up."
    rm -f "$PID_FILE"
fi
