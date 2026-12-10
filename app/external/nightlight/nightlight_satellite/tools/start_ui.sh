#!/usr/bin/env bash
# Starts the NightLight UI/API. It is ALWAYS memory-capped: an uncapped start once grew to ~17 GB.
set -e

PROJECT_DIR="/home/keerthana/thrisha/NightLight_JPSS_Live"
VENV_UVICORN="/home/keerthana/thrisha/common_venv/bin/uvicorn"
LOG_FILE="$PROJECT_DIR/data/logs/server.log"
PORT=8099
HOST="${HOST:-0.0.0.0}"             # use HOST=127.0.0.1 to keep it private to this machine
MEM_MAX="${MEM_MAX:-6G}"

cd "$PROJECT_DIR"

# Same limits as the systemd unit (these are only honoured when set BEFORE python starts)
export PYTHONPATH=service PYTHONUNBUFFERED=1 JPSS_STORE=fotress JPSS_NIGHTLIGHT_ROOT=/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Geoint_Night_Light JPSS_PROCESS_AFTER_DOWNLOAD=1 JPSS_NO_SCHEDULER=0 MALLOC_ARENA_MAX=2 OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=4 \
       POLARS_MAX_THREADS=4 JPSS_HEAVY_CONCURRENCY=1

if systemctl --user is-active --quiet jpss-ui.service; then
    echo "jpss-ui systemd service is already running on port $PORT."
elif lsof -i :$PORT >/dev/null 2>&1; then
    echo "Process is already running on port $PORT (PID: $(lsof -t -i :$PORT | tr '\n' ' '))."
else
    if systemctl --user start jpss-ui.service 2>/dev/null; then
        echo "Started jpss-ui via systemctl --user on port $PORT (capped by the unit: MemoryMax=6G)."
    elif command -v systemd-run >/dev/null 2>&1 && systemd-run --user --scope --quiet -p MemoryMax=$MEM_MAX true 2>/dev/null; then
        echo "systemd service unavailable; starting in a memory-capped scope (MemoryMax=$MEM_MAX) on $HOST:$PORT..."
        nohup systemd-run --user --scope --quiet -p MemoryMax=$MEM_MAX -p MemorySwapMax=0 \
            "$VENV_UVICORN" jpss_live.api:app --host "$HOST" --port $PORT >> "$LOG_FILE" 2>&1 &
        echo "Started (capped)."
    elif [ "${ALLOW_UNCAPPED:-0}" = "1" ]; then
        echo "WARNING: no memory cap available; starting UNCAPPED because ALLOW_UNCAPPED=1." >&2
        nohup "$VENV_UVICORN" jpss_live.api:app --host "$HOST" --port $PORT >> "$LOG_FILE" 2>&1 &
        echo "Started (uncapped). Watch memory with: top -p \$(lsof -t -i :$PORT | head -1)"
    else
        echo "REFUSING to start: neither the systemd service nor a memory-capped scope is available." >&2
        echo "Run from a normal login terminal (systemctl --user needs your session), or set ALLOW_UNCAPPED=1 to override." >&2
        exit 1
    fi
fi

sleep 1
curl -s -I http://127.0.0.1:$PORT/ | head -n 1 || true
