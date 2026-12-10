#!/usr/bin/env bash
# Start the model server (foreground). Settings come from serving/server.env (MODEL_SERVER_KEY, MODEL_SERVER_PORT, optional MODEL_SERVER_PRELOAD).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
set -a; . "$ROOT/serving/server.env"; set +a
exec "$ROOT/.venv/bin/python" -m uvicorn serving.server:app --host "${MODEL_SERVER_HOST:-0.0.0.0}" --port "${MODEL_SERVER_PORT:-8400}" --workers 1 --log-level info
