#!/usr/bin/env bash
# =============================================================================
# start_ingestor.sh — Start the local ShaktiDB ADS-B ingestor
# =============================================================================
set -euo pipefail

INGESTOR_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${INGESTOR_PYTHON:-$INGESTOR_DIR/../../.venv/bin/python}"
LOG_FILE="$INGESTOR_DIR/ingestor.log"
PID_FILE="$INGESTOR_DIR/ingestor.pid"

# ShaktiDB connection (local)
export SHAKTI_DB_URL="${SHAKTI_DB_URL:?SHAKTI_DB_URL must be set (no default credentials, G-54)}"
SHAKTI_HOST="${SHAKTI_DB_HOST:-127.0.0.1}"
SHAKTI_PORT="${SHAKTI_DB_PORT:-13388}"
SHAKTI_USER="${SHAKTI_DB_USER:-adsb_admin}"
SHAKTI_DB="${SHAKTI_DB_NAME:-shaktidb_flight}"
SHAKTI_PASS="${SHAKTI_DB_PASSWORD:?SHAKTI_DB_PASSWORD must be set (no default credentials, G-54)}"

# Check if already running
if [[ -f "$PID_FILE" ]]; then
    OLD_PID=$(cat "$PID_FILE")
    if kill -0 "$OLD_PID" 2>/dev/null; then
        echo "Ingestor already running (PID $OLD_PID). Use stop_ingestor.sh to stop it first."
        exit 1
    else
        echo "Stale PID file found. Cleaning up..."
        rm -f "$PID_FILE"
    fi
fi

# Check ShaktiDB is reachable
PGPASSWORD="$SHAKTI_PASS" psql -h "$SHAKTI_HOST" -p "$SHAKTI_PORT" -U "$SHAKTI_USER" -d "$SHAKTI_DB" \
  -c "SELECT 1" -q --tuples-only >/dev/null 2>&1 || {
    echo "ERROR: Cannot connect to ShaktiDB at $SHAKTI_HOST:$SHAKTI_PORT"
    echo "  Start it with: cd $INGESTOR_DIR/../DB/shaktidb-docker && docker compose up -d"
    exit 1
}
echo "ShaktiDB reachable ✓"

# Start ingestor
echo "Starting ShaktiDB ingestor..."
cd "$INGESTOR_DIR"
nohup "$PYTHON" -u ingest_shakti.py >> "$LOG_FILE" 2>&1 &
INGESTOR_PID=$!
echo "$INGESTOR_PID" > "$PID_FILE"

sleep 2
if kill -0 "$INGESTOR_PID" 2>/dev/null; then
    echo "Ingestor started successfully"
    echo "  PID     : $INGESTOR_PID"
    echo "  Log     : $LOG_FILE"
    echo "  DB      : $SHAKTI_HOST:$SHAKTI_PORT/$SHAKTI_DB"
    echo ""
    echo "Tail logs with:  tail -f $LOG_FILE"
    echo "Stop with:       bash $INGESTOR_DIR/stop_ingestor.sh"
else
    echo "ERROR: Ingestor process died immediately. Check log:"
    tail -20 "$LOG_FILE"
    exit 1
fi
