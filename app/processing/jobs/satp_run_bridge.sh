#!/usr/bin/env bash
# SATP run bridge: raw.pipeline_logs "Starting/Finished" lines -> raw.pipeline_runs (negative run_id), so News Monitoring shows SATP.
# Stopgap until the DBA applies infra/db/satp_pipeline_runs_grants.sql; goes quiet by itself once the crawler records real runs.
# Credentials come from the gitignored env file processing/secrets/satp_bridge.env (BRIDGE_ names). The python script refuses production/local hosts itself.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROC_ROOT="$(cd "$HERE/.." && pwd)"
PY="${KIT_PYTHON:-$PROC_ROOT/.venv-kit/bin/python}"
: "${BRIDGE_PGHOST:?BRIDGE_PGHOST not set (secrets satp_bridge.env)}"
exec "$PY" "$PROC_ROOT/enrich/satp_run_bridge.py" "$@"
