#!/usr/bin/env bash
# Always start the unified API with the project venv (avoids system uvicorn).
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -x .venv/bin/uvicorn ]]; then
  echo "Missing backend/.venv — create it first:" >&2
  echo "  python3 -m venv .venv && source .venv/bin/activate" >&2
  echo "  pip install -r requirements.txt && pip install --no-deps -e vendor/yukta" >&2
  exit 1
fi

echo "Using: $(.venv/bin/python -c 'import sys; print(sys.executable)')"
exec .venv/bin/uvicorn unified_api:app --host 0.0.0.0 --port 8300 --reload "$@"
