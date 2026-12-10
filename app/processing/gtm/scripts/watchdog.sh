#!/usr/bin/env bash
# Cron entry for the watchdog (install only at cutover; see `gtm watchdog --print-cron`).
#   */5 * * * * <this folder>/scripts/watchdog.sh >/dev/null 2>&1
#   @reboot     <this folder>/scripts/watchdog.sh >/dev/null 2>&1
# One run at a time (flock). Everything it does is logged to logs/watchdog.log.
cd "$(dirname "$0")/.." || exit 1
mkdir -p logs state
exec /usr/bin/flock -n state/watchdog.lock .venv/bin/python -m gtm watchdog >> logs/watchdog.log 2>&1
