#!/usr/bin/env bash
# ./fortress.sh test [env|crawl|proc|api|fnp|all]   Read-only checks against the Chaisvr test DB (role app_service), the app OpenSearch and the running app.
# Needs: processing/.venv-kit (pytest, psycopg2, requests). Results: tests/report.txt (one line per ID: PASS/FAIL/SKIP + reason).
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; cd "$ROOT"
PY="${TEST_PYTHON:-$ROOT/processing/.venv-kit/bin/python}"
"$PY" -c "import pytest, psycopg2, requests" 2>/dev/null || "$PY" -m pip install -q pytest psycopg2-binary requests || exit 2
case "${1:-all}" in
  env)   T=(tests/contracts/test_env.py) ;;
  crawl) T=(tests/contracts/test_crawl.py) ;;
  proc)  T=(tests/contracts/test_processing.py) ;;
  api)   T=(tests/e2e/test_api.py) ;;
  fnp)   T=(tests/e2e/test_fnp.py) ;;
  all|*) T=(tests/contracts tests/e2e) ;;
esac
exec "$PY" -m pytest "${T[@]}" -p no:cacheprovider -rA -q --tb=short "${@:2}" 2>&1 | tee tests/report.txt
