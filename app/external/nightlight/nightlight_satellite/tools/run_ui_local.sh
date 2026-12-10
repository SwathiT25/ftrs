#!/usr/bin/env bash
# Start the NightLight UI by hand (only needed if the jpss-ui systemd service is not running), with the NASA scheduler ON and a 6 GB memory watchdog.
# The normal way to run the server is the systemd service:  systemctl --user restart jpss-ui   (it keeps the daily scheduler on, restarts after a crash and starts at boot).
# Scheduler OFF only on purpose:  NO_SCHEDULER=1 ./run_ui_local.sh
# Usage:  ./run_ui_local.sh          (start)
#         ./run_ui_local.sh stop     (stop)
PROJECT_DIR="/home/keerthana/thrisha/NightLight_JPSS_Live"
UVICORN="/home/keerthana/thrisha/common_venv/bin/uvicorn"
PORT=8099
HOST="${HOST:-0.0.0.0}"       # 0.0.0.0 = listen on 127.0.0.1 AND network IP; set HOST=127.0.0.1 for loopback only
cd "$PROJECT_DIR" || exit 1

# Never fight the systemd service for the port (that is what silently switched the scheduler off before).
if [ "$1" != "stop" ] && systemctl --user is-active --quiet jpss-ui.service 2>/dev/null; then
    echo "The jpss-ui service is already running (daily scheduler ON). Restart it with:  systemctl --user restart jpss-ui"
    exit 0
fi
mkdir -p data/logs

server_pid() { ss -ltnp 2>/dev/null | grep ":$PORT " | grep -o "pid=[0-9]*" | head -1 | cut -d= -f2; }

if [ "$1" = "stop" ]; then
    PIDS=$(pgrep -f "uvicorn jpss_live\.api:app.*--port $PORT" || true)
    if [ -n "$PIDS" ]; then
        kill $PIDS 2>/dev/null || true
        sleep 1
        echo "Stopped server (PIDs: $PIDS)."
    else
        echo "Nothing is running on port $PORT."
    fi
    exit 0
fi

# Clean up any orphaned non-listening uvicorn processes on the same app/port before checking listener
LISTEN_PID=$(server_pid)
ORPHANS=$(pgrep -f "uvicorn jpss_live\.api:app.*--port $PORT" || true)
for op in $ORPHANS; do
    if [ "$op" != "$LISTEN_PID" ]; then
        kill "$op" 2>/dev/null || true
    fi
done

if [ -n "$LISTEN_PID" ]; then
    echo "Already running on port $PORT (PID $LISTEN_PID). Open: http://127.0.0.1:$PORT  (bound to $(ss -ltn 2>/dev/null | grep ":$PORT " | awk '{print $4}' | head -1))"
    exit 0
fi

# JPSS_NO_SCHEDULER is 0 by default (daily NASA download + processing stays ON); NO_SCHEDULER=1 turns it off
# the other variables  -> same thread / memory limits as the systemd unit
env PYTHONPATH=service PYTHONUNBUFFERED=1 JPSS_STORE=fotress JPSS_NIGHTLIGHT_ROOT=/mnt/satellite_nets_2/Medium_Satellite_Image/Common_Team/Geoint_Night_Light JPSS_PROCESS_AFTER_DOWNLOAD=1 JPSS_NO_SCHEDULER="${NO_SCHEDULER:-0}" MALLOC_ARENA_MAX=2 \
    OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=4 POLARS_MAX_THREADS=4 JPSS_HEAVY_CONCURRENCY=1 \
    setsid nohup "$UVICORN" jpss_live.api:app --host "$HOST" --port $PORT > data/logs/ui_local.log 2>&1 &

# wait for the real server process (not the wrapper shell)
for _ in $(seq 1 30); do PID=$(server_pid); [ -n "$PID" ] && break; sleep 1; done
if [ -z "$PID" ]; then echo "Server did not start. See data/logs/ui_local.log"; tail -15 data/logs/ui_local.log; exit 1; fi
echo "$PID" > data/logs/ui_local.pid

# memory watchdog: kill the server if it grows past 6 GB resident
cat > data/logs/ui_watchdog.sh <<'EOF'
#!/usr/bin/env bash
PID=$1; LIMIT_KB=6291456
while kill -0 "$PID" 2>/dev/null; do
  r=$(ps -o rss= -p "$PID" 2>/dev/null | tr -d ' ')
  if [ -n "$r" ] && [ "$r" -gt "$LIMIT_KB" ]; then
    echo "$(date '+%F %T') RSS ${r}KB > 6GB limit, killing $PID" >> /home/keerthana/thrisha/NightLight_JPSS_Live/data/logs/ui_local.log
    kill "$PID"; break
  fi
  sleep 3
done
EOF
chmod +x data/logs/ui_watchdog.sh
setsid nohup data/logs/ui_watchdog.sh "$PID" > /dev/null 2>&1 &

if [ "$HOST" = "0.0.0.0" ] || [ "$HOST" = "::" ]; then
    IP=$(hostname -I | awk '{print $1}')
    echo "Started (PID $PID), bound to $HOST:$PORT (all IPv4 interfaces), scheduler "$([ "${NO_SCHEDULER:-0}" = 1 ] && echo OFF || echo ON)", 6 GB watchdog on."
    echo "Network link:     http://$IP:$PORT"
    echo "On this machine:  http://127.0.0.1:$PORT"
else
    echo "Started (PID $PID), $HOST only, scheduler "$([ "${NO_SCHEDULER:-0}" = 1 ] && echo OFF || echo ON)", 6 GB watchdog on."
    echo "Open:  http://127.0.0.1:$PORT"
fi
echo "Stop:  ./run_ui_local.sh stop"
