#!/usr/bin/env bash
# Run the automated tests inside the deployed backend image (same Python, same libraries as production). The source is mounted READ-ONLY and no real
# database, share or secret is touched: every test makes its own temporary files.
#
#   tools/run-tests.sh [--env FILE] <geoint|fortress|ingestion|all> [pytest paths...]
#
# Uses the image geoint-backend:<GEOINT_IMAGE_TAG> from the env file (build it first: tools/geoint.sh build).
# Speed: tests run on TEST_WORKERS parallel workers (default 12, `--dist loadfile` keeps a file's tests together; TEST_WORKERS=1 = the old one-by-one run), and `all`
# runs the three suites at the same time. Nothing is skipped: the same tests run, only side by side.
set -euo pipefail
cd "$(dirname "$0")/.."
ENV_FILE="${GEOINT_ENV_FILE:-.env}"
while [ "${1:-}" = "--env" ]; do ENV_FILE="${2:?}"; shift 2; done
which="${1:-all}"; [ $# -gt 0 ] && shift || true
extra="$*"
envval() { [ -f "$ENV_FILE" ] && sed -n "s/^$1=//p" "$ENV_FILE" | tail -1 | sed 's/[[:space:]]#.*$//' || true; }
TAG="$(envval GEOINT_IMAGE_TAG)"; TAG="${TAG:-local}"
BASE="geoint-backend-mrs:$TAG"
docker image inspect "$BASE" >/dev/null 2>&1 || BASE="geoint-backend:$TAG"
docker image inspect "$BASE" >/dev/null 2>&1 || { echo "error: $BASE is not built (tools/geoint.sh build)" >&2; exit 1; }
TESTIMG="geoint-backend-test:$TAG"
[ -n "${TESTS_IMAGE_BUILT:-}" ] || docker build -q -t "$TESTIMG" --build-arg "BASE=$BASE" -f tools/Dockerfile.test tools >/dev/null
WORKERS="${TEST_WORKERS:-12}"
XD=""; [ "$WORKERS" -gt 1 ] 2>/dev/null && XD="-n $WORKERS --dist loadfile"
# one thread per math library per worker: with N workers on a many-core machine every library would otherwise start one thread per core and the workers would fight over the CPU (tests got 10x slower)
THREADS="-e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 -e MKL_NUM_THREADS=1 -e NUMEXPR_NUM_THREADS=1 -e GDAL_NUM_THREADS=1 -e TORCH_NUM_THREADS=1"
OUT="$(mktemp)"; trap 'rm -f "$OUT"' EXIT

SVC="$PWD/services/satellite_imagery_service"; ING="$PWD/services/ingestion_service"
run() {  # run <dir> <paths>
  local dir="$1" paths="$2"
  docker run --rm --tmpfs /tmp:exec $THREADS -v "$SVC:/svc:ro" -v "$ING:/ingest:ro" -e HOME=/tmp -e GEOINT_ACCESS_MODE=off -e GEOINT_MASTER_DB_PATH=/tmp/m.duckdb \
    -e GEOINT_MOSAIC_DB_PATH=/tmp/m.duckdb -e FORTRESS_PUBLIC_BASE_URL=http://x -e GEOINT_CUSTOMER_DATA_DIR=/tmp/cust -e PYTHONPATH=/svc/geoint/src:/svc/fortress/src:/ingest/src \
    --entrypoint sh "$TESTIMG" -c "pip uninstall -y fortress-sicd >/dev/null 2>&1; rm -rf /tmp/fort_inst && cp -r /svc/fortress /tmp/fort_inst && pip install --no-deps --no-build-isolation -q /tmp/fort_inst >/dev/null 2>&1; cd $dir && python -B -m pytest $paths $XD -q -p no:cacheprovider 2>&1 | tail -${TAILN:-25}"
}
ing() {
  docker run --rm --tmpfs /tmp:exec $THREADS -v "$ING:/svc:ro" -e HOME=/tmp -e PYTHONPATH=/svc/src --entrypoint sh "$TESTIMG" -c "cd /svc && python -B -m pytest ${extra:-tests} $XD -q -p no:cacheprovider 2>&1 | tail -8"
}
rc=0
case "$which" in
  geoint) run /svc/geoint "${extra:-tests/unit tests/integration tests/access tests/contract}" | tee "$OUT" ;;
  fortress) run /svc/fortress "${extra:-tests}" | tee "$OUT" ;;
  ingestion) ing | tee "$OUT" ;;
  all) export TESTS_IMAGE_BUILT=1; d="$(mktemp -d)"
       for w in geoint fortress ingestion; do ( "$0" --env "$ENV_FILE" "$w" > "$d/$w.out" 2>&1; echo $? > "$d/$w.rc" ) & done; wait
       for w in geoint fortress ingestion; do echo "=== $w"; cat "$d/$w.out"; [ "$(cat "$d/$w.rc")" = 0 ] || rc=1; done; rm -rf "$d"; exit $rc ;;
  *) echo "usage: tools/run-tests.sh [--env FILE] <geoint|fortress|ingestion|all> [paths]" >&2; exit 2 ;;
esac
grep -qE "[0-9]+ passed" "$OUT" && ! grep -qE "[0-9]+ (failed|error)" "$OUT"
