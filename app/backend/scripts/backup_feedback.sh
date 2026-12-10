#!/usr/bin/env bash
# Thin wrapper around backup_feedback.py for cron / daily use.
#
# Usage:
#   ./backend/scripts/backup_feedback.sh
#   RETAIN_DAYS=14 ./backend/scripts/backup_feedback.sh
#
# Cron example (every day at 02:15):
#   15 2 * * * /home/narayan/projects/ntxx/Fotress_SNSF/backend/scripts/backup_feedback.sh \
#     >> /home/narayan/projects/ntxx/Fotress_SNSF/backups/feedback/backup.log 2>&1

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Prefer the project venv if present (has psycopg2); fall back to system python3.
if [[ -x "${BACKEND_DIR}/.venv/bin/python" ]]; then
  PYTHON="${BACKEND_DIR}/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON="$(command -v python3)"
else
  echo "ERROR: python3 not found" >&2
  exit 1
fi

exec "$PYTHON" "${SCRIPT_DIR}/backup_feedback.py" "$@"
