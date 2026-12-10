#!/bin/bash
# Waits for the standalone web_enrich run (classification, then translation, in one process) to finish, then re-enables the paused cron lines.
# If web_enrich stops early with work left (Gemma down, crash), it is restarted (max 6 times, 5 min apart).
# Safe to run once, detached:  setsid nohup ./auto_resume.sh >/dev/null 2>&1 &
cd "$(dirname "$0")" || exit 1
LOG=logs/auto_resume.log
log() { echo "$(date '+%m-%d %H:%M:%S') $*" >> "$LOG"; }

pending() {  # rows still to classify + non-English rows still without an English title
  ../fortress_env/bin/python - <<'PY'
import db
c = db.connect(); cur = c.cursor()
cur.execute("""select count(*) from fact_checks where platform='web' and body is not null and length(body)>80
  and COALESCE(claim_basis,'') not like 'llm:%' and COALESCE(verdict_basis,'') not like 'llm:%'
  and (COALESCE(verdict_basis,'')<>'claimreview' or claim_basis='title'
       or (verdict_std='UNVERIFIED' and site<>'snopes' and verdict_raw is not null) or length(verdict_raw)>35)""")
a = cur.fetchone()[0]
cur.execute("select count(*) from fact_checks where title is not null and lang is not null and lang<>'en' and title_en is null")
print(a + cur.fetchone()[0])
PY
}

log "watcher started (pid $$); pending now: $(pending 2>&1 | tail -1)"
restarts=0; dberr=0
while true; do
  if pgrep -f "web_enric[h].py" > /dev/null; then sleep 120; continue; fi
  n=$(pending 2>>"$LOG" | tail -1)
  if ! [[ "$n" =~ ^[0-9]+$ ]]; then
    dberr=$((dberr + 1)); log "pending check failed ($dberr/20), db down?"
    [ "$dberr" -ge 20 ] && { log "giving up: DB unreachable, cron NOT re-enabled"; exit 1; }
    sleep 300; continue
  fi
  log "enrichment not running; pending=$n restarts=$restarts"
  if [ "$n" -gt 50 ] && [ "$restarts" -lt 6 ]; then
    restarts=$((restarts + 1)); sleep 300
    nice -n 10 ../fortress_env/bin/python -u web_enrich.py --workers 8 >> "logs/enrich_auto_$restarts.log" 2>&1 &
    log "restarted web_enrich ($restarts/6)"; sleep 60; continue
  fi
  break
done

if crontab -l | grep -q '^#PAUSED(db down) '; then
  crontab -l > "$HOME/crontab.pre-resume.$(date +%Y%m%d%H%M)"
  crontab -l | sed 's/^#PAUSED(db down) //' | crontab -
  log "cron re-enabled (pending=$n, restarts=$restarts)"
  echo "- $(date +%F): enrichment + translation finished (pending=$n); cron re-enabled automatically by auto_resume.sh. The hourly job enriches and translates its own new rows (web_enrich.run limit=400 after each scrape)." >> CLAUDE.md
else
  log "no paused cron lines found; nothing to do"
fi
crontab -l | grep -E "run_articles|run_social" >> "$LOG"
log "done"
