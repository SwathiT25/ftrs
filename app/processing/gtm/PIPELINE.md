# Design and data flow

## 1. What runs, and when

| Job | Schedule (host clock, IST) | Command | Log | Lock |
|---|---|---|---|---|
| acquire | every 15 min at :03 :18 :33 :48 | `python -m gtm acquire --refresh` | `logs/acquire.log` | `state/acquire.lock` + advisory (7411, 10) |
| cycle | hourly at minute 5 (UTC :35) | `flock … /tmp/tmc_cycle.lock scripts/run_cycle.py --once` | `logs/cycle.log`, `logs/cycle_steps.log` | `/tmp/tmc_cycle.lock` + advisory (7411, 2) |
| policy_eval | Sundays 02:30 | `scripts/weekly_policy_evaluation.sh` | `logs/policy_eval.log` | `/tmp/tmc_policy_eval.lock` |
| housekeeping | daily 03:15 | `python -m gtm housekeeping` | `logs/housekeeping.log` | — |
| monitor | every 5 min | `scripts/monitor_pipeline.py --watch 300` | `logs/pipeline_monitor.log`, `logs/pipeline_alerts.log` | — |
| watchdog | cron every 5 min + `@reboot` | `scripts/watchdog.sh` | `logs/watchdog.log` | `state/watchdog.lock` |

The supervisor (`gtm supervisor`) runs each job as a subprocess in its own session. Stopping or restarting the supervisor never kills a running cycle. Each job has its own lock, so a slow cycle never blocks acquisition and vice versa. Other advisory locks: (7411, 1) metrics build, (7411, 3) publication. For any schema other than `tmc` the first key is derived from the schema name (`config.settings.advisory_lock`), so staging runs never collide with production.

## 2. Stage 1: acquire (`gtm/acquire/`)

1. **Master list** (`masterlist.py`). `source_reff/masterfilelist.txt` is append-only, so a refresh fetches only the new bytes with a range request and verifies them against the local tail; a mismatch falls back to a full conditional download. A refresh never leaves a half-written or older list (validated, then `os.replace`). Lag is measured by the newest entry's timestamp (GDELT lists a slot up to ~10 min before the clock reaches it, so lag is clamped at 0).
2. **Which files.** No watermark: each cycle reads the list for the last `GTM_LOOKBACK_HOURS` (48) and subtracts the files already recorded in `raw.gdelt_processed_files`. An outage, a skipped file or a late file heals itself on the next cycle.
3. **Download** (`download.py`). md5 and size are verified on the zip before unzipping; the CSV and the manifest are written atomically. A 404 on a slot younger than 60 min is "not published yet" (counted as pending, retried), not an error.
4. **Load** (`ingest.py`). Per batch of ≤ 24 files of one type, in ONE transaction: claim each file by inserting its row in `gdelt_processed_files` (PRIMARY KEY `filename` = the zip name), COPY into a session-local TEMP stage (`FORMAT csv`, quote/escape = `\b`, because GDELT is unquoted TSV), `INSERT … ON CONFLICT DO NOTHING … RETURNING` into `gdelt_events` / `gdelt_mentions` / `gdelt_gkg`, record the true per-file inserted count. A concurrent writer (another host, the external feed) blocks on the claim and then skips: a mentions file can never be loaded twice. Wrong-width rows go to `logs/ingest_rejects.<type>.tsv`.
5. **Per-day summary.** `raw.gdelt_ingest_log` (day = UTC+5:30 day): `rows_inserted` is the sum of that day's per-file counts (verified exactly against 15 live day/type rows); `status` is `done` when every file the list has published for that day and type is loaded, else `partial` (inferred rule; nothing in this repo reads the table).
6. The CSV is deleted after loading (`GTM_KEEP_CSV=0`): the database is the copy, and the disk is tight.

Tables are the ones the classify/map/metrics stages already read (`raw.gdelt_events`, `raw.gdelt_mentions`, `raw.gdelt_gkg`), with the same columns, order and types (test `test_ddl_matches_the_live_raw_tables`). The ingest creates indexes only for a table it just created, so a live 150 GB table never gets a duplicate index.

## 3. Stage 2: the cycle (`scripts/run_cycle.py`, unchanged from the live pipeline)

0. lock · 1. finish a classified-but-unmapped run first (`cycle_pending`) · 2. intake: OpenSearch `search_after` over documents ingested in `(watermark − 60 min, now − 5 min]` and published in the last 3 days (or undated) · 2b. freshness reconcile (xmin digest), plane parity, rewrite-wave gate (may defer the cycle) · 3. classify (`classify_articles.py`: stored embedding → 5-seed ensemble → category / topic / domain, scope gate D00 + confidence; one `run_log` row, one transaction) · 4. QA gate (`analysis/stage2_qa.py`; a FAIL halts) · 5. resolve: reclassify articles whose text changed, refresh affected event labels · 6. map (`map_events.py`: article → mentions / GKG / events by URL, plus OpenSearch `gdelt.globaleventid`; event label = confidence-weighted vote) · 7. advance the watermark · 7b. re-map the last 24 h so late GDELT mentions still link · 8. metrics (`build_metrics.py --days 43`: shadow tables, validated, swapped in atomically).

Failures: transient ones leave the watermark and pending record alone and are retried; 3 consecutive failures or any QA FAIL halts the cycle until `gtm clear-halt` (a QA halt is cleared only once the recovery gates hold).

## 4. State, and why a new scheduler resumes exactly where the old one stopped

All state is in Postgres, not in a folder: `tmc.pipeline_watermark` (`cycle_ingested_until`, `cycle_final_until`, `cycle_halt`, `cycle_pending`, `cycle_metrics_due`, `cycle_consecutive_failures`, `cycle_last_error`, `cycle_last_success_at`), `tmc.run_log`, `tmc.recovery_event`, `tmc.article_label*`, `tmc.m_*`. The raw feed's state is `raw.gdelt_processed_files`. This folder uses the same schema, keys and lock numbers, so a different scheduler picks up the same state; nothing is migrated.

## 4b. Tracking

`tmc.run_log` has one row per stage run: `cycle`, `classify`, `map`, `metrics`, and now `acquire`. `reports/cycle_status.json` is rewritten after every cycle; `state/supervisor.json` is the supervisor heartbeat (job, last result, next due); `reports/<stage>_run<N>.{json,md}` are the per-run reports; `gtm status` joins them all.

## 5. Monitoring (`scripts/monitor_pipeline.py`, `gtm/health.py`)

OK / WARN / CRIT per check, level changes appended to `logs/pipeline_alerts.log` (and sent to `GTM_ALERT_CMD` if set). It re-reads `.env` on every pass (the live monitor read the DB address once at startup and was stuck CRITICAL for days after the host moved). Checks: halt, scope gate, ingest and final watermark lag, metrics build age, last cycle + consecutive failures, rewrite-wave deferral, legacy-label policy age, plane conflicts, stale labels, recovery runs, **raw feed lag (and type skew), disk, master-list age, acquire runs, supervisor heartbeat and per-job failures**. The last three groups are raised only once this folder is active (its supervisor state exists or `GTM_PRODUCTION=1`).

## 6. Known conditions of the live system (not caused by this folder)

- **Legacy-label policy.** `tmc.eligibility_policy` must be re-evaluated within 8 days or the ~34,500 flagged legacy labels leave the label views. It lapsed on 2026-11-03. The weekly evaluation cannot currently pass: trigger T8 (title-only edit rate, old vs current copies of articles) has no data, because `full-articles-000001` no longer holds any `scraped_articles_trusted` documents. A person must decide (see `PLAN_TRACKER.md`, D1). Note also that a policy flip does not refresh `tmc.event_label`.
- **Plane conflicts.** OpenSearch vs `raw.scraped_articles_trusted` disagree for ~680 articles (limit 0.1%): those articles are ineligible until re-synced.
- **Shared GPU.** Classification uses stored embeddings (no GPU needed); a fresh encode is only a fallback, and `tmc/gpu_guard.py` refuses to start it when the shared GPU is tight.
- **Disk** is ~90% used; `raw.gdelt_gkg` is ~150 GB.
