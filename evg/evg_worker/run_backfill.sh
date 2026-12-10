#!/bin/bash
# Runs the 30-day backfill one week at a time, detached from any terminal or Claude session (start it with: setsid nohup ./run_backfill.sh &).
# Continue after a stop with the same script (no --rebuild: it resumes after the last finished slice). Stop cleanly: touch state/backfill.stop
cd "$(dirname "$0")"
PY=${EVG_PYTHON:-python3}
FROM=${FROM:-2026-10-25T19:00}
TO=${TO:-2026-11-24T19:00}
EXTRA="--rebuild"; [ -n "$RESUME" ] && EXTRA=""        # first launch: snapshot + empty the live tables. RESUME=1 ./run_backfill.sh continues after the last finished slice
while true; do
  $PY -u tools/backfill_months.py $EXTRA --from "$FROM" --to "$TO" --cap gdelt=500,trusted=1200 --gemma-conc 12 --skip-disk-guard --stories-daily --pause-after-days 7 >> state/backfill_weeks.log 2>&1
  rc=$?
  EXTRA=""
  echo "$(date +%F\ %T) driver exit code $rc" >> state/backfill_weeks.log
  [ "$rc" -eq 10 ] || break                # 10 = one week done, more to go; anything else (0 complete, 3 disk, 4 stop file, 1 failed slice) ends the loop
done
