#!/bin/bash
cd "$(dirname "$0")/.."
while pgrep -f "[r]un_all.sh" >/dev/null || pgrep -f "[b]ackfill_months.py" >/dev/null; do sleep 10; done
echo "$(date +%F\ %T) old job stopped cleanly, restarting with parallel entities worker" >> state/run_all.out
${EVG_PYTHON:-python3} - >> state/run_all.out 2>&1 <<PY
import db
c=db.evg_conn(); cur=c.cursor()
cur.execute("update pipeline_run set status='failed', ended_at=now(), error=coalesce(error,'stopped before any data was written') where status='running'"); c.commit()
PY
rm -f state/pipeline.stop state/backfill.stop
setsid nohup ./run_all.sh >> state/run_all.out 2>&1 < /dev/null &
