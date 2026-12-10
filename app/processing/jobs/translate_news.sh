#!/usr/bin/env bash
# News translation: detect language, then translate non-English rows, for GDELT and trusted articles inside the PROC_SINCE_HOURS window.
. "$(dirname "$0")/_common.sh"
LIMIT="${TRANSLATE_NEWS_LIMIT:-1500}"
# values go through the environment and are passed by NAME only (a password on the command line is visible in `ps`)
export DB_HOST="$PGHOST" DB_PORT="$PGPORT" DB_NAME="$PGDATABASE" DB_USER="$PGUSER" DB_PASSWORD="$PGPASSWORD"
for src in gdelt trusted; do
  fresh_container "fc-job-translate-news-$src"
  docker run --rm --name "fc-job-translate-news-$src" --network host -v "$REPO_ROOT/processing/translate/worker:/app:ro" -w /app \
    -e DB_HOST -e DB_PORT -e DB_NAME -e DB_USER -e DB_PASSWORD \
    -e TRANSLATE_SERVICE_URL -e PROC_SINCE_HOURS -e MAX_WORKERS="${TRANSLATE_MAX_WORKERS:-3}" -e PYTHONDONTWRITEBYTECODE=1 \
    -e TRANSLATE_APP_NAME="processing.translate#translate-news-$src" \
    --entrypoint /opt/venv-translate/bin/python "$APPSIDE_IMAGE" run.py --source "$src" --mode language --limit "$LIMIT"
  fresh_container "fc-job-translate-news-$src"
  docker run --rm --name "fc-job-translate-news-$src" --network host -v "$REPO_ROOT/processing/translate/worker:/app:ro" -w /app \
    -e DB_HOST -e DB_PORT -e DB_NAME -e DB_USER -e DB_PASSWORD \
    -e TRANSLATE_SERVICE_URL -e PROC_SINCE_HOURS -e MAX_WORKERS="${TRANSLATE_MAX_WORKERS:-3}" -e PYTHONDONTWRITEBYTECODE=1 \
    -e TRANSLATE_APP_NAME="processing.translate#translate-news-$src" \
    --entrypoint /opt/venv-translate/bin/python "$APPSIDE_IMAGE" run.py --source "$src" --mode translate --limit "$LIMIT"
done
