#!/usr/bin/env bash
# Download the latest aggregated ACLED data (last 4 weeks), then import everything in inbox/.
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
cd "$ROOT"
echo "=== ACLED aggregated weekly job: $(date) ==="
"$PY" scripts/download_aggregated.py --preset month
"$PY" scripts/watch_imports.py
echo "=== finished: $(date) ==="
