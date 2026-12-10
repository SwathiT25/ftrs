#!/usr/bin/env bash
# EVG live service: preflight the hosted-model server (fails fast on a rejected key), then the self-scheduling tick (:00/:30, stories every 6 h).
# Runs from this repo's copy of the pipeline against landing_news (role proc_evg -> schema evg_implementation_testing only).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; EVG="$(cd "$HERE/../evg" && pwd)"
: "${NEWS_PG_HOST:?}" "${PROC_ALLOWED_DB_HOSTS:?}"
case ",${PROC_ALLOWED_DB_HOSTS}," in *",${NEWS_PG_HOST},"*) ;; *) echo "REFUSED: ${NEWS_PG_HOST} is not an allowed processing database" >&2; exit 3;; esac
eval "$("$EVG/fetch_data.sh" --env)"
export EVG_PYTHON="${EVG_PYTHON:-$HOME/Sharan/Topic_Modelling_Event_Grouping/.venv/bin/python}"
export EVG_ENV_FILE=/nonexistent EVG_SKIP_DISK_GUARD=1 PYTHONUNBUFFERED=1
mkdir -p "$EVG/evg_worker/state"
"$EVG_PYTHON" "$EVG/preflight_models.py"
cd "$EVG/evg_worker"
exec "$EVG_PYTHON" -u tick.py --live --lanes gdelt,trusted,satp --cap gdelt=42,trusted=100 --gemma-conc 8 --stories-every-h 6
