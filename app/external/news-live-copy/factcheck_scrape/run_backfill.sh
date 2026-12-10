#!/bin/bash
# Detached, low-priority 3-year backfill of the new fact-checker sites into articles/out/*.jsonl (resumable; re-run to continue).
cd "$(dirname "$0")" || exit 1
mkdir -p logs articles/out
exec nice -n 15 ionice -c3 /usr/bin/flock -n /tmp/fc_backfill_${BF_TAG:-main}.lock ../fortress_env/bin/python -u articles/backfill_new_sites.py "$@" >> logs/backfill.log 2>&1
