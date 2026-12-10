#!/usr/bin/env bash
PORT=8099

echo "Stopping jpss-ui service..."
systemctl --user stop jpss-ui.service 2>/dev/null || true

PID=$(lsof -t -i :$PORT 2>/dev/null || true)
if [ -n "$PID" ]; then
    echo "Stopping leftover process on port $PORT (PID: $PID)..."
    kill -15 $PID 2>/dev/null || true
    sleep 1
    kill -9 $PID 2>/dev/null || true
fi

echo "Service stopped."
