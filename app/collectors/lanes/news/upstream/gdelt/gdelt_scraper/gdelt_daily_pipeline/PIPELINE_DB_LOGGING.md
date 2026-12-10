# Pipeline run records in Postgres

The daily/hourly GDELT and trusted-source automation now records structured
run and step status in:

- `raw.gdelt_pipeline_runs` — one row per GDELT or trusted pipeline invocation.
- `raw.gdelt_pipeline_steps` — one row per named stage and attempt.

The logger creates these tables idempotently when a pipeline starts. It records
IST-aware `timestamptz` values, the target GDELT date/window, trigger, host,
exit codes, log-file path, archive status, parsed row counts/URL counts when
the step output contains them, and a short redacted error summary on failure.
The parent GDELT run is linked to its trusted sub-run with `parent_run_id`.

Full `.log` and per-URL JSONL files remain on disk and continue to use the
existing remote archive/retention flow. The DB tables are a queryable summary,
not a replacement for those detailed files. The existing
`raw.gdelt_ingest_log` continues to track GDELT file-type loads separately.

DB logging is fail-open. Events are first appended to
`logs/.db_log_spool/`; if Postgres is unavailable or the logger lacks access,
scraping/indexing continues and the events are retried at the end of the run
and by subsequent pipeline runs. Set `PIPELINE_DB_LOGGING_ENABLED=0` to turn
off DB logging, or set `PIPELINE_LOG_DB_CONNECT_TIMEOUT_S` to change the
short connection timeout. DB run/step records older than 60 IST calendar days
are pruned at run start to match the existing log-retention window; the
configured `PIPELINE_DB_LOG_KEEP_DAYS` cannot reduce that minimum.

## Recent runs (rendered in IST)

```sql
SET TIME ZONE 'Asia/Kolkata';

SELECT run_id, pipeline_name, trigger_name, target_date,
       window_start, window_end, status, exit_code,
       log_archive_status, log_file
FROM raw.gdelt_pipeline_runs
ORDER BY started_at DESC
LIMIT 100;
```

## Steps for a run

```sql
SELECT step_name, attempt, started_at, finished_at, status, exit_code,
       rows_affected, metrics, error_summary
FROM raw.gdelt_pipeline_steps
WHERE run_id = 'replace-with-run-uuid'
ORDER BY started_at, step_name, attempt;
```

Postgres stores each timestamp as an absolute instant. The logger sets its
session time zone to `Asia/Kolkata`, and the pipeline’s log output remains in
IST as well.

## Import existing log files once

The historical importer is dry-run by default. It scans completed daily and
trusted log blocks within the 60-day window, preserving the source file path;
historical step durations are left null because the old logs did not timestamp
each step. Run it from the pipeline virtualenv with the pipeline `.env` loaded:

```bash
python backfill_pipeline_logs.py              # inspect counts only
python backfill_pipeline_logs.py --apply      # idempotently insert summaries
```
