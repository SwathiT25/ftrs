#!/usr/bin/env bash
# Everything that must be green before a release, in one command. Nothing is deployed and no stack is touched.
#
#   tools/ci.sh [--env FILE] [--quick]      --quick skips the slow backend test suites (static checks and unit tests of the tools only)
#
# 1 shell syntax   2 deployment-file guards (compose renders, every variable documented, no credentials)   3 doctor + model-manifest tests
# 4 frontend: type check, lint, unit tests   5 backend suites in the deployed image: geoint, fortress, ingestion
set -uo pipefail
cd "$(dirname "$0")/.."
ENV_FILE="${GEOINT_ENV_FILE:-.env}"; QUICK=0
while [ $# -gt 0 ]; do case "$1" in --env) ENV_FILE="$2"; shift 2;; --quick) QUICK=1; shift;; *) shift;; esac; done
fail=0
step() { printf '\n=== %s\n' "$1"; shift; if "$@"; then printf '    PASS\n'; else printf '    FAIL\n'; fail=1; fi; }

step "shell syntax" bash -c 'for f in tools/*.sh; do bash -n "$f" || exit 1; done'
step "deployment files (compose, .env.example, credentials)" python3 -m unittest tools/test_deploy_files.py
step "doctor and model manifest" python3 -m unittest tools/test_doctor.py
step "frontend type check" bash -c "cd frontend/geoint && npx --no-install tsc --noEmit"
step "frontend lint" npm run lint --silent
step "frontend unit tests" node frontend/run-tests.mjs
if [ "$QUICK" = 0 ]; then step "backend tests (geoint, fortress, ingestion)" tools/run-tests.sh --env "$ENV_FILE" all; fi
printf '\n'; [ "$fail" = 0 ] && echo "ALL CHECKS PASSED" || echo "SOME CHECKS FAILED"
exit $fail
