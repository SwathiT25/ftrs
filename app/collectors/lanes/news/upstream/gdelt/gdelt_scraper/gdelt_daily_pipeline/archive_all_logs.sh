#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
LOG_DIR="$(cd -- "${SCRIPT_DIR}/../logs" && pwd)"
ENV_FILE="${GDELT_PIPELINE_ENV:-${SCRIPT_DIR}/.env}"

if [[ -f "${ENV_FILE}" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "${ENV_FILE}"
  set +a
fi

ARCHIVE_HOST="${LOG_ARCHIVE_HOST:-10.10.180.68}"
ARCHIVE_USER="${LOG_ARCHIVE_USER:-sherya}"
ARCHIVE_DIR="${LOG_ARCHIVE_REMOTE_DIR:-/home/sherya/Anjali/GDELT_LOGS}"
ARCHIVE_KEY="${LOG_ARCHIVE_SSH_KEY:-/home/pazil/.ssh/chai_tower_gdelt_logs}"
ARCHIVE_PORT="${LOG_ARCHIVE_PORT:-22}"
ARCHIVE_TIMEOUT="${LOG_ARCHIVE_CONNECT_TIMEOUT:-30}"
RUN_DATE="$(TZ=Asia/Kolkata date +%F)"
MANIFEST="${LOG_DIR}/log_archive_all_${RUN_DATE}.log"
REMOTE="${ARCHIVE_USER}@${ARCHIVE_HOST}"
RSYNC_SSH="ssh -i ${ARCHIVE_KEY} -p ${ARCHIVE_PORT} -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=${ARCHIVE_TIMEOUT}"

if [[ "${LOG_ARCHIVE_ALL_QUIET:-0}" == "1" ]]; then
  RSYNC_PROGRESS=(--info=stats2)
else
  RSYNC_PROGRESS=(--info=progress2)
fi

mkdir -p "${LOG_DIR}"
mapfile -d '' FILES < <(
  find "${LOG_DIR}" -maxdepth 1 -type f ! -name "$(basename -- "${MANIFEST}")" -print0 | sort -z
)

{
  printf 'Archive started: %s\n' "$(TZ=Asia/Kolkata date --iso-8601=seconds)"
  printf 'Local directory: %s\n' "${LOG_DIR}"
  printf 'Remote destination: %s:%s\n' "${REMOTE}" "${ARCHIVE_DIR}"
  printf 'Files selected: %s\n' "${#FILES[@]}"
  printf 'Files (name<TAB>bytes):\n'
  total_bytes=0
  for file in "${FILES[@]}"; do
    size="$(stat -c '%s' -- "${file}")"
    total_bytes=$((total_bytes + size))
    printf '%s\t%s\n' "$(basename -- "${file}")" "${size}"
  done
  printf 'Total bytes selected: %s\n' "${total_bytes}"
} > "${MANIFEST}"

set +e
rsync -a --partial --human-readable \
  "${RSYNC_PROGRESS[@]}" \
  --exclude='/.db_log_spool/' \
  --exclude="$(basename -- "${MANIFEST}")" \
  -e "${RSYNC_SSH}" "${LOG_DIR}/" "${REMOTE}:${ARCHIVE_DIR}/"
RSYNC_EXIT=$?
set -e

if [[ "${RSYNC_EXIT}" -eq 0 ]]; then
  printf 'Transfer result: SUCCESS\n' >> "${MANIFEST}"
else
  printf 'Transfer result: FAILED (rsync exit %s)\n' "${RSYNC_EXIT}" >> "${MANIFEST}"
fi
printf 'Archive finished: %s\n' "$(TZ=Asia/Kolkata date --iso-8601=seconds)" >> "${MANIFEST}"

set +e
scp -i "${ARCHIVE_KEY}" -P "${ARCHIVE_PORT}" \
  -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout="${ARCHIVE_TIMEOUT}" \
  "${MANIFEST}" "${REMOTE}:${ARCHIVE_DIR}/"
MANIFEST_EXIT=$?
set -e

if [[ "${MANIFEST_EXIT}" -eq 0 ]]; then
  printf 'Manifest upload: SUCCESS\n' >> "${MANIFEST}"
else
  printf 'Manifest upload: FAILED (scp exit %s)\n' "${MANIFEST_EXIT}" >> "${MANIFEST}"
fi

if [[ "${RSYNC_EXIT}" -ne 0 ]]; then
  exit "${RSYNC_EXIT}"
fi
exit "${MANIFEST_EXIT}"
