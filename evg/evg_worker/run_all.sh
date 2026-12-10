#!/bin/bash
# The whole EVG pipeline as one detached job: backfill from 25 Oct up to the clock, then live (every 30 minutes) for new data.
#   start (fresh or after a stop):   cd evg_worker && setsid nohup ./run_all.sh > state/run_all.out 2>&1 < /dev/null &
#   stop cleanly before the next slice:   touch state/pipeline.stop     (delete it before starting again)
# It never empties the tables; it resumes after the last finished slice. Logs: state/backfill_weeks.log (backfill), state/live.log (live).
cd "$(dirname "$0")"
PY=${EVG_PYTHON:-python3}
set -a; . ./gemma.env; set +a                   # Gemma endpoints, keys and per-endpoint concurrency
FROM=${FROM:-2026-10-25T19:00}
while true; do                                   # phase 1: backfill, one week per driver run, until it has caught up with the clock
  $PY -u tools/backfill_months.py --from "$FROM" --to now --cap gdelt=500,trusted=1200 --gemma-conc 13 --skip-disk-guard --stories-daily --pause-after-days 7 >> state/backfill_weeks.log 2>&1
  rc=$?
  echo "$(date +%F\ %T) backfill driver exit code $rc" >> state/backfill_weeks.log
  [ "$rc" -eq 10 ] || break                      # 10 = a week done, more to go
done
[ "$rc" -eq 0 ] || exit "$rc"                    # a failed slice, a stop file or low disk: stay stopped, the log says which
while [ ! -f state/pipeline.stop ]; do           # phase 2: live. Small slices every 30 minutes; storylines every 6 hours
  EVG_SKIP_DISK_GUARD=1 $PY -u tick.py --live --lanes gdelt,trusted,satp --cap gdelt=42,trusted=100 --gemma-conc 8 --stories-every-h 6 >> state/live.log 2>&1
  rc=$?
  echo "$(date +%F\ %T) live loop exit code $rc" >> state/live.log
  [ "$rc" -eq 0 ] && break                       # a clean stop (the stop file)
  sleep 60
done
