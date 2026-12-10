#!/bin/bash
# Watchdog for the EVG pipeline: keeps run_all.sh running (backfill, then live). Restarts it when it stops or hangs.
# Respects a deliberate stop: if state/pipeline.stop exists it does nothing.   Log: state/supervisor.log   Stop it: touch state/supervisor.off
cd "$(dirname "$0")/.."
exec 9>state/supervisor.lock; flock -n 9 || exit 0
PY=${EVG_PYTHON:-python3}
LOG=state/supervisor.log
say() { echo "$(date '+%F %T') $*" >> $LOG; }
fails=0; last_start=0
say "supervisor started (pid $$)"
while [ ! -f state/supervisor.off ]; do
  if pgrep -f "[r]un_all.sh" >/dev/null; then
    # hang check: nothing written to the log or progress file for 60 minutes while the job is alive
    now=$(date +%s); m1=$(stat -c %Y state/backfill_weeks.log state/live.log state/progress.json 2>/dev/null | sort -n | tail -1)
    if [ -n "$m1" ] && [ $((now - m1)) -gt 3600 ]; then
      say "HANG: no output for $(( (now-m1)/60 )) min -> killing run_all.sh and its children"
      pkill -f "[r]un_all.sh"; pkill -f "[b]ackfill_months.py"; pkill -f "tick.py --live"; sleep 15
    fi
    # a job that has run for 30+ minutes counts as healthy again
    [ $((now - last_start)) -gt 1800 ] && fails=0
    sleep 60; continue
  fi
  if [ -f state/pipeline.stop ]; then sleep 60; continue; fi          # deliberate stop: leave it
  free_gb=$(df --output=avail -BG / | tail -1 | tr -dc 0-9); ram_gb=$(awk '/MemAvailable/{printf "%d",$2/1048576}' /proc/meminfo)
  if [ "${free_gb:-0}" -lt 3 ] || [ "${ram_gb:-0}" -lt 2 ]; then say "WAIT: disk free ${free_gb}GB, RAM available ${ram_gb}GB (too low to restart safely)"; sleep 120; continue; fi
  fails=$((fails+1)); wait_s=$(( fails>1 ? (fails-1)*60 : 0 )); [ $wait_s -gt 600 ] && wait_s=600
  err=$(grep -E "run failed|backfill stopped|exit code" state/backfill_weeks.log state/live.log 2>/dev/null | tail -1 | cut -c1-200)
  say "STOPPED (restart #$fails, wait ${wait_s}s). last: $err"
  sleep $wait_s
  [ -f state/pipeline.stop ] && continue
  $PY - >> $LOG 2>&1 <<PYEOF
import db
c=db.evg_conn(); cur=c.cursor()
cur.execute("update pipeline_run set status='failed', ended_at=now(), error=coalesce(error,'stopped before any data was written (supervisor)') where status='running'"); print("marked", cur.rowcount, "dangling run(s) failed"); c.commit()
PYEOF
  rm -f state/backfill.stop
  setsid nohup ./run_all.sh >> state/run_all.out 2>&1 < /dev/null &
  last_start=$(date +%s); say "restarted run_all.sh"; sleep 90
done
say "supervisor.off found: exiting"
