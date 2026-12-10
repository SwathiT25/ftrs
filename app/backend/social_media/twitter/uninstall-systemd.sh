#!/usr/bin/env bash
# Removes the systemd service installed by install-systemd.sh.
# Run with sudo: sudo ./uninstall-systemd.sh
set -euo pipefail

if [ "$EUID" -ne 0 ]; then
    echo "Please run this with sudo: sudo ./uninstall-systemd.sh"
    exit 1
fi

systemctl stop twitter-collector 2>/dev/null || true
systemctl disable twitter-collector 2>/dev/null || true
rm -f /etc/systemd/system/twitter-collector.service
systemctl daemon-reload

echo "Removed. The service is stopped and will no longer start on boot."
echo "You can still use ./start.sh / ./stop.sh (nohup) instead if you want."
