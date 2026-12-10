# Runbook

All commands from this folder. `./gtm.sh` = `.venv/bin/python -m gtm`.

## Daily

| Question | Command |
|---|---|
| Is everything healthy? | `./gtm.sh status` (exit 0 OK / 1 WARN / 2 CRIT) |
| Is the supervisor up? | `./gtm.sh supervisor status` |
| Did the last cycle work? | `cat reports/cycle_status.json`; `tail logs/cycle_steps.log` |
| Is raw GDELT fresh? | the `raw_feed` and `masterlist` lines of `./gtm.sh status` |
| Level changes | `tail logs/pipeline_alerts.log` |
| Live logs | `tail -f logs/acquire.log`, `tail -f logs/cycle.log \| grep -v "opensearch: POST"` |
| Preflight | `./gtm.sh doctor` |

## Halted pipeline

`grep -i halt logs/cycle.log | tail`, or the `halt` line of `./gtm.sh status` (it shows the kind: `qa`, `plane`, `failures`). Fix the cause, then `./gtm.sh clear-halt`. A QA halt is refused (exit 3) until the failed run has reached MAPPING_VALIDATED and the regression runs 1474 and 1484 have a passing regression QA. A failures halt clears directly.

## Stop / start

```bash
./gtm.sh supervisor stop        # a running cycle finishes on its own
./gtm.sh supervisor start
```

## Smoke tests and rehearsal

```bash
./gtm.sh smoke                  # 9 checks; reads production, writes only tmc_stage_* schemas; ~1 min
TMC_STAGING_TESTS=1 .venv/bin/python -m pytest -q tests      # whole suite incl. staging tests (a few minutes)
.venv/bin/python - <<'EOF'      # a full cycle against a staging copy of the production state, then compare with production
from config.settings import resolve_dsn; from gtm import rehearsal
print(rehearsal.create(resolve_dsn(), "r1", since_minutes=40)); print(rehearsal.run_cycle("r1", metrics_days=2))
print(rehearsal.compare(resolve_dsn(), "r1")); rehearsal.drop(resolve_dsn(), "r1")
EOF
```

## Cutover (needs a person; nothing here is automatic)

Preconditions, all must hold: `./gtm.sh doctor` has no CRIT; `./gtm.sh smoke` 9/9; `pytest tests` green; `PARITY_MATRIX.md` has no FAIL; open decision D1 (legacy-label policy) answered; the owner of the external feed has agreed a time to stop it (D2).

What keeps running, by decision: the legacy Config C loop and the old GDELT extraction / master-list loops (`Gdelt/EC_Production_Pipeline/`). They write the separate `gdelt` database and feed the legacy classifier; they never touch `shaktidb_news`, so no crontab change is needed. `gtm doctor` does not count them as "the previous pipeline".

1. Wait for a gap between live cycles (the live cycle starts at UTC :35 and runs ~25 min). `./gtm.sh status` and `fuser /tmp/tmc_cycle.lock` show whether one is running.
2. In the OLD folder: `scripts/run_cycle_nohup.sh stop` then `scripts/run_cycle_nohup.sh monitor-stop`. A running cycle finishes on its own; wait for it.
3. The owner stops the external writer on 192.168.200.15 (the hourly `raw.gdelt_*` loader). Confirm: `SELECT max(processed_at) FROM raw.gdelt_processed_files` stops advancing, and no connection from that host runs `INSERT INTO raw.gdelt_*`. (The new acquire claims every file by primary key, so a brief overlap cannot double-load a file, but two writers is not a supported state.)
4. `GTM_PRODUCTION=1` in `.env`. `./gtm.sh doctor` must show the `mode` line OK.
5. `./gtm.sh acquire --dry-run` (what it would load), then `./gtm.sh supervisor start`.
6. Install the watchdog (new lines only): `./gtm.sh watchdog --print-cron`, add the two lines to the crontab.
7. Watch the first acquire (within 15 min) and the first cycle (next UTC :35). `./gtm.sh status` must reach OK/WARN with `acquire`, `raw_feed`, `ingest_watermark`, `last_cycle` green. The new cycle starts from the stored `cycle_ingested_until`, so there is no gap and already-labelled articles are skipped.

## Rollback

`./gtm.sh supervisor stop`; set `GTM_PRODUCTION=0`; remove the two watchdog cron lines; in the OLD folder `scripts/run_cycle_nohup.sh start` then `monitor` (the old monitor reads the address once at startup, so restart it again if the address ever changes); ask the owner to restart the external writer. Shared state (schema `tmc`, locks, watermarks) makes this safe in either direction.

## Weekly policy evaluation

Scheduled Sundays 02:30 by the supervisor (`logs/policy_eval.log`). While trigger T8 has no data it fails closed (`AUDIT FAILED … missing metrics: ['title_edit_rate']`, nothing written) and the monitor shows `legacy_policy` CRIT after 7.5 days. The decision is a person's (`scripts/policy_approve.py approve …`, or an agreed waiver). See `PLAN_TRACKER.md` D1.

## Housekeeping

Daily 03:15: logs over 50 MB are gzip-rotated (copy-truncate, 5 generations); per-run reports older than 30 days and population files older than 14 days are removed; leftover partial downloads older than 6 h are removed. `./gtm.sh housekeeping --dry-run` shows what it would do. Tunables: `GTM_LOG_MAX_MB`, `GTM_LOG_KEEP`, `GTM_RETAIN_REPORT_DAYS`, `GTM_RETAIN_POPULATION_DAYS`.

## Changing the database address

Edit `TMC_PG_DSN` / `TMC_OS_URL` in `.env`. Every job starts fresh and reads it; the monitor re-reads it each pass; the supervisor passes the environment to new job subprocesses. `./gtm.sh doctor` shows the host it connected to.

## Current state after the cutover (2026-11-07 00:44 IST / 2026-11-06 19:14 UTC)

Done: the old TMC supervisor and monitor are stopped; `GTM_PRODUCTION=1`; the new supervisor (cycle, weekly policy job, housekeeping) and the new monitor are running from this folder; the live cycle that was in progress (#2607) was allowed to finish first, and the watermarks were clean when the switch was made (`cycle_ingested_until` = `cycle_final_until` = 2026-11-06T18:30:02Z, no halt, no pending run).

Deliberately NOT done yet:

1. **Acquire is switched off** (`GTM_DISABLE_JOBS=acquire` in `.env`) because the host 192.168.200.15 was still loading `raw.gdelt_*` at 18:40 and 18:45 UTC. `raw.gdelt_*` is therefore still fed by that host (hourly). To switch acquire on, once its loader is stopped: check that `max(processed_at)` in `raw.gdelt_processed_files` has stopped advancing across a full :40/:45 window and that no session from that host runs `INSERT INTO raw.gdelt_*` / `COPY raw.gdelt_*`; then remove the `GTM_DISABLE_JOBS` line from `.env`, `./gtm.sh supervisor stop && ./gtm.sh supervisor start`, and watch `logs/acquire.log` and the `acquire` line of `./gtm.sh status`.
2. **The watchdog cron lines are not installed** (the environment blocked the crontab edit). Until they are, nothing restarts the supervisor after a crash or a reboot. Install them by running `./gtm.sh watchdog --print-cron` and adding the two printed lines to the crontab; or run `./gtm.sh watchdog` by hand (it starts anything that is not running).
3. The legacy-label policy (D1) is still lapsed by decision.
