#!/usr/bin/env bash
# Installs the collector as a systemd service -- true "set it and forget it"
# automation: it starts automatically when the server boots, and restarts
# itself automatically if it ever crashes. This replaces start.sh/stop.sh
# (nohup), which does NOT survive a server reboot.
#
# Run this ONCE, with sudo, from inside the twitter_collector folder:
#   sudo ./install-systemd.sh
#
# Do not also use start.sh with this -- pick ONE method, not both, or
# you'll end up with two schedulers running and duplicate API calls.
set -euo pipefail

if [ "$EUID" -ne 0 ]; then
    echo "Please run this with sudo: sudo ./install-systemd.sh"
    exit 1
fi

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_AS_USER="${SUDO_USER:-$(whoami)}"
PYTHON_BIN="$(command -v python3)"
SERVICE_FILE="/etc/systemd/system/twitter-collector.service"

if [ ! -f "$APP_DIR/src/scheduler.py" ]; then
    echo "Error: src/scheduler.py not found in $APP_DIR."
    echo "Run this script from inside the twitter_collector folder."
    exit 1
fi

if [ ! -f "$APP_DIR/.env" ]; then
    echo "Warning: no .env file found in $APP_DIR yet."
    echo "The service will start, but every cycle will fail until you create"
    echo "one (cp .env.example .env, then add your ENSEMBLEDATA_TOKEN)."
    echo ""
fi

echo "Installing systemd service..."
echo "  App directory : $APP_DIR"
echo "  Runs as user  : $RUN_AS_USER"
echo "  Python binary : $PYTHON_BIN"
echo ""

cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=Twitter/X collector scheduler (runs the pipeline every RUN_INTERVAL_HOURS, forever)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$RUN_AS_USER
WorkingDirectory=$APP_DIR
ExecStart=$PYTHON_BIN $APP_DIR/src/scheduler.py
Restart=on-failure
RestartSec=30
# Gives an in-progress cycle time to finish gracefully instead of being killed mid-write
TimeoutStopSec=90
KillSignal=SIGTERM

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable twitter-collector
systemctl restart twitter-collector

echo ""
echo "Done. The collector now:"
echo "  - starts automatically every time the server boots"
echo "  - restarts itself automatically if it ever crashes"
echo "  - keeps running every RUN_INTERVAL_HOURS, every day, with no manual action"
echo ""
echo "Useful commands:"
echo "  sudo systemctl status twitter-collector     # is it running right now?"
echo "  journalctl -u twitter-collector -f           # live systemd-level logs"
echo "  tail -f logs/collector.log                     # structured app logs (same as before)"
echo "  sudo systemctl stop twitter-collector         # stop it"
echo "  sudo systemctl restart twitter-collector      # restart (e.g. after editing .env)"
echo "  sudo ./uninstall-systemd.sh                    # remove the service entirely"
