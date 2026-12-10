#!/usr/bin/env bash
# Runs pinterest_daily_scraper_v2.py enough times to cover one full lap of
# the 224-keyword list (8 keywords/run -> 28 runs), spaced 15 minutes apart
# to match the existing pinterest_scheduler.py cadence instead of hammering
# Pinterest back-to-back. Stops early if a run reports a signed-out or
# account-locked abort, rather than continuing to burn through laps against
# a dead/locked session.

set -u
cd "$(dirname "$0")"

RUNS=28
INTERVAL_SECONDS=900
OUT_LOG="run_full_batch_today.out"

: > "$OUT_LOG"

for i in $(seq 1 "$RUNS"); do
    echo "=== Lap $i/$RUNS started at $(date) ===" | tee -a "$OUT_LOG"

    RUN_OUTPUT=$(python pinterest_daily_scraper_v2.py 2>&1)
    echo "$RUN_OUTPUT" >> "$OUT_LOG"

    if echo "$RUN_OUTPUT" | grep -qE "Signed-out aborts\s*:\s*[1-9]|Account-locked aborts\s*:\s*[1-9]"; then
        echo "=== Stopping early after lap $i: signed-out or account-locked abort detected. Re-authenticate or clear the security hold before running again. ===" | tee -a "$OUT_LOG"
        exit 1
    fi

    echo "=== Lap $i/$RUNS finished at $(date) ===" | tee -a "$OUT_LOG"

    if [ "$i" -lt "$RUNS" ]; then
        sleep "$INTERVAL_SECONDS"
    fi
done

echo "=== Full batch complete: all $RUNS laps finished at $(date) ===" | tee -a "$OUT_LOG"
