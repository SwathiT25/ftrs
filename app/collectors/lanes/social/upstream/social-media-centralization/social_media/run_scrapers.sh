#!/usr/bin/env bash
# Run all scrapers (or a subset) with the right venv, folder and a virtual display for the browser scrapers.
#   ./run_scrapers.sh                       # everything
#   RUN_ONLY="Reddit,TikTok" ./run_scrapers.sh
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
export SOCIAL_MEDIA_ROOT="$PWD" SKIP_DEPENDENCY_INSTALL="${SKIP_DEPENDENCY_INSTALL:-1}" PYTHONUNBUFFERED=1
PY=".venv/bin/python"
if [ -z "${DISPLAY:-}" ] && command -v xvfb-run >/dev/null; then
  exec xvfb-run -a "$PY" -u run_all_scrapers.py "$@"
fi
exec "$PY" -u run_all_scrapers.py "$@"
