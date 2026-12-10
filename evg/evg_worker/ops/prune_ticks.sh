#!/bin/bash
# Keeps tower 2's disk from filling with old per-slice work folders while the backfill (which runs older code) is going. Exits when run_all.sh is gone.
cd "$(dirname "$0")/.."
while pgrep -f "[r]un_all.sh" > /dev/null; do
  ls -d state/ticks/run_* 2>/dev/null | sort -t_ -k2 -n | head -n -5 | xargs -r rm -rf
  sleep 600
done
