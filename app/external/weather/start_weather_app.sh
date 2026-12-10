#!/usr/bin/env bash
# ========================================================
# GeoCast Weather Platform - Linux Server Startup Script
# ========================================================

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

BACKEND_PID_FILE="$ROOT_DIR/.backend.pid"
FRONTEND_PID_FILE="$ROOT_DIR/.frontend.pid"
BACKEND_LOG="$ROOT_DIR/backend.log"
FRONTEND_LOG="$ROOT_DIR/frontend/frontend.log"

DEFAULT_BACKEND_PORT=8082
DEFAULT_FRONTEND_PORT=5173

SERVER_IP=$(hostname -I 2>/dev/null | awk '{print $1}')
[ -z "$SERVER_IP" ] && SERVER_IP="127.0.0.1"

# --- Helper: Check if a TCP port is in use ---
is_port_in_use() {
    local port=$1
    (echo > /dev/tcp/127.0.0.1/"$port") >/dev/null 2>&1
    return $?
}

# --- Helper: Find first available port starting from a base ---
find_free_port() {
    local start_port=$1
    local max_port=$((start_port + 20))
    local p
    for ((p=start_port; p<=max_port; p++)); do
        if ! is_port_in_use "$p"; then
            echo "$p"
            return 0
        fi
    done
    echo "$start_port"
}

# --- Action: Stop Services ---
stop_services() {
    echo "========================================================"
    echo "Stopping GeoCast Weather Platform Services..."
    echo "========================================================"
    local stopped=0

    if [ -f "$BACKEND_PID_FILE" ]; then
        local bpid
        bpid=$(cat "$BACKEND_PID_FILE" 2>/dev/null)
        if [ -n "$bpid" ] && kill -0 "$bpid" 2>/dev/null; then
            echo "Stopping Backend (PID: $bpid)..."
            kill "$bpid" 2>/dev/null || true
            sleep 1
            if kill -0 "$bpid" 2>/dev/null; then
                kill -9 "$bpid" 2>/dev/null || true
            fi
            stopped=1
        fi
        rm -f "$BACKEND_PID_FILE"
    fi

    if [ -f "$FRONTEND_PID_FILE" ]; then
        local fpid
        fpid=$(cat "$FRONTEND_PID_FILE" 2>/dev/null)
        if [ -n "$fpid" ] && kill -0 "$fpid" 2>/dev/null; then
            echo "Stopping Frontend (PID: $fpid)..."
            kill "$fpid" 2>/dev/null || true
            sleep 1
            if kill -0 "$fpid" 2>/dev/null; then
                kill -9 "$fpid" 2>/dev/null || true
            fi
            stopped=1
        fi
        rm -f "$FRONTEND_PID_FILE"
    fi

    if [ $stopped -eq 1 ]; then
        echo "GeoCast services successfully stopped."
    else
        echo "No running GeoCast processes found in PID files."
    fi
}

# --- Action: Status ---
status_services() {
    echo "========================================================"
    echo "GeoCast Weather Platform Service Status"
    echo "========================================================"

    local b_running=0
    local f_running=0

    if [ -f "$BACKEND_PID_FILE" ]; then
        local bpid
        bpid=$(cat "$BACKEND_PID_FILE" 2>/dev/null)
        if [ -n "$bpid" ] && kill -0 "$bpid" 2>/dev/null; then
            echo "Backend  : RUNNING (PID: $bpid)"
            b_running=1
        fi
    fi
    [ $b_running -eq 0 ] && echo "Backend  : STOPPED"

    if [ -f "$FRONTEND_PID_FILE" ]; then
        local fpid
        fpid=$(cat "$FRONTEND_PID_FILE" 2>/dev/null)
        if [ -n "$fpid" ] && kill -0 "$fpid" 2>/dev/null; then
            echo "Frontend : RUNNING (PID: $fpid)"
            f_running=1
        fi
    fi
    [ $f_running -eq 0 ] && echo "Frontend : STOPPED"

    echo "========================================================"
}

# --- Action: Start Services ---
start_services() {
    echo "========================================================"
    echo "Starting GeoCast Weather Platform on Linux Server"
    echo "Working Directory: $ROOT_DIR"
    echo "Server Host IP   : $SERVER_IP"
    echo "========================================================"

    # 1. Resolve Python Environment
    PYTHON_CMD=""
    if [ -d "$ROOT_DIR/venv" ] && [ -f "$ROOT_DIR/venv/bin/python" ]; then
        echo "[1/4] Using dedicated virtualenv: $ROOT_DIR/venv"
        source "$ROOT_DIR/venv/bin/activate"
        PYTHON_CMD="$ROOT_DIR/venv/bin/python"
    elif [ -d "$ROOT_DIR/../.venv" ] && [ -f "$ROOT_DIR/../.venv/bin/python" ]; then
        echo "[1/4] Using workspace virtualenv: $ROOT_DIR/../.venv"
        source "$ROOT_DIR/../.venv/bin/activate"
        PYTHON_CMD="$ROOT_DIR/../.venv/bin/python"
    elif command -v python3 >/dev/null 2>&1; then
        echo "[1/4] Using system python3: $(which python3)"
        PYTHON_CMD="python3"
    else
        echo "Error: Python3 interpreter not found."
        exit 1
    fi

    # Verify FastAPI & Uvicorn availability
    if ! $PYTHON_CMD -c "import fastapi, uvicorn" 2>/dev/null; then
        echo "Warning: fastapi or uvicorn not detected in current Python environment."
        echo "Attempting to run with system python3..."
        PYTHON_CMD="python3"
        if ! $PYTHON_CMD -c "import fastapi, uvicorn" 2>/dev/null; then
            echo "Error: fastapi and uvicorn are required. Please run:"
            echo "  pip install -r requirements.txt"
            exit 1
        fi
    fi

    # 2. Port Availability Checks
    # Notice: Port 8081 is occupied by docker container (cadvisor_auth), so default is 8082
    BACKEND_PORT="${BACKEND_PORT:-$DEFAULT_BACKEND_PORT}"
    if is_port_in_use "$BACKEND_PORT"; then
        echo "[!] Port $BACKEND_PORT is currently occupied on the host."
        FREE_BACKEND_PORT=$(find_free_port "$DEFAULT_BACKEND_PORT")
        echo "    Auto-selected free backend port: $FREE_BACKEND_PORT"
        BACKEND_PORT="$FREE_BACKEND_PORT"
    else
        echo "[2/4] Backend Port $BACKEND_PORT is FREE and available."
    fi

    FRONTEND_PORT="${FRONTEND_PORT:-$DEFAULT_FRONTEND_PORT}"
    if is_port_in_use "$FRONTEND_PORT"; then
        echo "[!] Port $FRONTEND_PORT is currently occupied on the host."
        FREE_FRONTEND_PORT=$(find_free_port "$DEFAULT_FRONTEND_PORT")
        echo "    Auto-selected free frontend port: $FREE_FRONTEND_PORT"
        FRONTEND_PORT="$FREE_FRONTEND_PORT"
    else
        echo "[2/4] Frontend Port $FRONTEND_PORT is FREE and available."
    fi

    # 3. Start Backend Server
    export PYTHONPATH="$ROOT_DIR"
    echo "[3/4] Launching FastAPI Backend on 0.0.0.0:$BACKEND_PORT..."
    nohup $PYTHON_CMD -m uvicorn server.api_server:app --host 0.0.0.0 --port "$BACKEND_PORT" > "$BACKEND_LOG" 2>&1 &
    BACKEND_PID=$!
    disown "$BACKEND_PID" 2>/dev/null || true
    echo "$BACKEND_PID" > "$BACKEND_PID_FILE"
    sleep 1

    if ! kill -0 "$BACKEND_PID" 2>/dev/null; then
        echo "Error: Backend failed to start. Last log lines:"
        tail -n 10 "$BACKEND_LOG"
        exit 1
    fi
    echo "      Backend successfully running (PID: $BACKEND_PID)"

    # 4. Start Frontend
    echo "[4/4] Launching Frontend on 0.0.0.0:$FRONTEND_PORT..."
    cd "$ROOT_DIR/frontend"

    if [ ! -d "node_modules" ]; then
        echo "      'node_modules' not found in frontend/. Running npm install..."
        npm install --prefer-offline --no-audit >/dev/null 2>&1 || npm install
    fi

    if [ -d "dist" ]; then
        echo "      Running production preview from dist/..."
        nohup npm run preview -- --host 0.0.0.0 --port "$FRONTEND_PORT" > "$FRONTEND_LOG" 2>&1 &
        FRONTEND_PID=$!
    else
        echo "      Running Vite development server..."
        nohup npm run dev -- --host 0.0.0.0 --port "$FRONTEND_PORT" > "$FRONTEND_LOG" 2>&1 &
        FRONTEND_PID=$!
    fi
    disown "$FRONTEND_PID" 2>/dev/null || true
    echo "$FRONTEND_PID" > "$FRONTEND_PID_FILE"
    sleep 1

    if ! kill -0 "$FRONTEND_PID" 2>/dev/null; then
        echo "Warning: Frontend startup check reported an issue. Check log at: $FRONTEND_LOG"
    else
        echo "      Frontend successfully running (PID: $FRONTEND_PID)"
    fi

    cd "$ROOT_DIR"

    echo "========================================================"
    echo " GeoCast Weather Platform is Ready!"
    echo "========================================================"
    echo " Backend API  : http://$SERVER_IP:$BACKEND_PORT"
    echo " Frontend UI   : http://$SERVER_IP:$FRONTEND_PORT"
    echo " Local URL     : http://localhost:$FRONTEND_PORT"
    echo ""
    echo " Backend Log   : $BACKEND_LOG"
    echo " Frontend Log  : $FRONTEND_LOG"
    echo ""
    echo " To stop services: $0 stop"
    echo " To check status : $0 status"
    echo "========================================================"
}

# --- CLI Dispatcher ---
case "${1:-start}" in
    start)
        start_services
        ;;
    stop)
        stop_services
        ;;
    restart)
        stop_services
        sleep 1
        start_services
        ;;
    status)
        status_services
        ;;
    *)
        echo "Usage: $0 {start|stop|restart|status}"
        exit 1
        ;;
esac
