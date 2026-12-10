# ACLED ingestion pipeline v2 (historical continuation + hourly sync)

This bundle adds **new scripts only**. It does not replace `src/acled_pipeline.py`, `scripts/import_historical_batches.py`, existing batch files, or historical tracking records. It does not modify SATP or the Monitoring UI.

## Project facts used

- Project: `/home/sherya/anjali/news_media/acled_scraper`
- Python: `/home/sherya/anjali/news_media/venv/bin/python`
- PostgreSQL: `acled_db`
- Existing active table: `acled_events`
- Existing run table: `acled_ingestion_runs`
- Existing batch tracking: `acled_imported_files`
- Verified active event count supplied by user: 1,780,000
- Recovered historical batch 356: 5,000 rows imported; API returned next cursor `1781049`
- Old downloader checkpoint remains at cursor `1775920`; do not reset or overwrite it.

## Important sequence

**Do not schedule hourly sync until the historical cursor backfill has finished and a manual incremental/deletion dry run succeeds.** During historical backfill, older API pages may contain event versions that would overwrite more recent updates. Finish history first, then run incremental and deletion catch-up, then enable the hourly job.

## 1. Install the new scripts

Copy these four files into the matching remote locations:

- `scripts/acled_common.py`
- `scripts/resume_historical_ingestion.py`
- `scripts/run_incremental_ingestion.py`
- `scripts/run_deleted_sync.py`
- `scripts/run_hourly_sync.sh`

Target directory:

`/home/sherya/anjali/news_media/acled_scraper/scripts/`

Make the shell wrapper executable:

```bash
cd /home/sherya/anjali/news_media/acled_scraper
chmod +x scripts/run_hourly_sync.sh
```

No existing file should be overwritten. Keep `.env` on the server; do not include it in uploads or terminal output.

## 2. Syntax check (safe)

```bash
cd /home/sherya/anjali/news_media/acled_scraper
/home/sherya/anjali/news_media/venv/bin/python -m py_compile \
  scripts/acled_common.py \
  scripts/resume_historical_ingestion.py \
  scripts/run_incremental_ingestion.py \
  scripts/run_deleted_sync.py
```

No output means compilation passed. This is not a live API/database test.

## 3. Historical continuation dry run

The recovered batch's verified next cursor is `1781049`. The script uses this only if its own database checkpoint does not exist. Once the script commits a page, the next cursor is stored in `acled_pipeline_checkpoints` in the same PostgreSQL transaction as the event upserts and page tracking row.

Run one page in dry-run mode:

```bash
/home/sherya/anjali/news_media/venv/bin/python \
  scripts/resume_historical_ingestion.py --start-cursor 1781049 --max-pages 1 --dry-run
```

This fetches and validates one API page but does not insert events or advance the checkpoint. The API call itself uses your existing ACLED authorization.

## 4. Begin historical continuation in controlled chunks

After the dry run succeeds, commit a single page first:

```bash
/home/sherya/anjali/news_media/venv/bin/python \
  scripts/resume_historical_ingestion.py --start-cursor 1781049 --max-pages 1
```

This creates the new checkpoint table and checkpoint row, upserts the page, and adds a synthetic `api://historical/cursor/...` row to `acled_imported_files`. It does not create a JSON file. If successful, continue in chunks:

```bash
/home/sherya/anjali/news_media/venv/bin/python \
  scripts/resume_historical_ingestion.py --max-pages 20
```

Repeat that command to continue. It resumes from the saved database cursor, not the old JSON checkpoint. Each page commits event rows, batch tracking, run counters, and cursor progress atomically. If the process stops, rerun the same command. Do not run two historical continuation processes simultaneously.

Check progress:

```bash
psql -d acled_db -X -c "
SELECT pipeline_name, cursor_value, status, updated_at, last_error
FROM acled_pipeline_checkpoints
ORDER BY pipeline_name;
"

psql -d acled_db -X -c "
SELECT COUNT(*) AS event_rows, MIN(event_date), MAX(event_date)
FROM acled_events;
"
```

When `historical_cursor.status = 'completed'`, the cursor traversal ended because the API returned no further cursor. This means the API traversal completed for the current query/access scope; it does not override ACLED access restrictions. Inspect any `data_query_restrictions` warnings in the log/output.

## 5. Incremental dry run (after historical continuation is complete)

The first incremental run uses the known historical interruption timestamp, October 4, 2026 13:50:14 India time, with a 24-hour overlap. It uses ACLED's `timestamp` filter, which represents when an event was uploaded/updated—not `event_date`.

```bash
/home/sherya/anjali/news_media/venv/bin/python \
  scripts/run_incremental_ingestion.py --dry-run
```

This validates pages without writing event rows, run records, or the checkpoint. If the API rejects the timestamp filter, stop and share the exact error; do not schedule it.

## 6. Incremental manual run

Only after the dry run succeeds:

```bash
/home/sherya/anjali/news_media/venv/bin/python scripts/run_incremental_ingestion.py
```

The checkpoint is advanced only after the complete timestamp-filtered cursor traversal succeeds. If any page fails, the checkpoint stays unchanged. Event upserts already committed from earlier pages are safe to replay because they use `event_id_cnty`.

## 7. Deletion dry run and manual run

ACLED has a separate Deletions endpoint. This script keeps an audit table `acled_deleted_events` and removes those event IDs from the active `acled_events` table. The audit and active-table deletion are committed together page by page; the timestamp checkpoint is saved only after the entire deletion traversal succeeds.

Dry run:

```bash
/home/sherya/anjali/news_media/venv/bin/python scripts/run_deleted_sync.py --dry-run
```

Manual run, only after dry run succeeds:

```bash
/home/sherya/anjali/news_media/venv/bin/python scripts/run_deleted_sync.py
```

The first deletion sync starts from the same historical interruption time with a 24-hour overlap. ACLED's Deletions endpoint covers deletions from July 9, 2021 onward; an older deletion list may be required if a complete reconciliation of earlier deletions is part of your authorized use case.

## 8. Verify run tracking

```bash
psql -d acled_db -X -c "
SELECT run_id, pipeline_type, status, started_at, finished_at,
       fetched_count, inserted_count, updated_count, skipped_count,
       failed_count, error_message
FROM acled_ingestion_runs
ORDER BY run_id DESC
LIMIT 15;
"
```

Logs:

```bash
tail -n 80 logs/historical_db_ingestion.log
tail -n 80 logs/incremental_ingestion.log
tail -n 80 logs/deleted_sync.log
```

## 9. Schedule hourly only after successful manual runs

First inspect existing cron entries so we don't create a duplicate:

```bash
crontab -l
```

Once historical continuation is complete and both manual syncs succeed, edit the crontab:

```bash
crontab -e
```

Add one line only if no equivalent job exists:

```cron
0 * * * * cd /home/sherya/anjali/news_media/acled_scraper && /usr/bin/flock -n /tmp/acled_hourly_sync.lock /home/sherya/anjali/news_media/acled_scraper/scripts/run_hourly_sync.sh >> /home/sherya/anjali/news_media/acled_scraper/logs/hourly_sync_cron.log 2>&1
```

The wrapper runs incremental sync first and deletion sync second. `flock` prevents overlapping hourly wrapper runs. Do not add this cron line before the manual validation steps pass, and do not add it twice.

## 10. Known constraints and cautions

- These scripts are syntax-checked locally only. They have not been executed against your live server, PostgreSQL database, or ACLED account.
- API limits/access restrictions may constrain the historical data available. The pipeline logs ACLED's `data_query_restrictions` when provided.
- Historical continuation uses the cursor after recovered batch 356 (`1781049`) and does not delete or reset existing historical records.
- Historical batch tracking uses synthetic `api://...` file paths to represent direct-API pages. It adds no JSON files and preserves the original failed-file audit row.
- The incremental and deletion scripts use separate file checkpoints. If a process fails after some pages are committed, it replays the overlapping timestamp window; upserts/deletions are idempotent.
- Deletion synchronization is part of maintaining a current mirror. Do not claim a fully reconciled dataset until it has completed successfully and the required historical deletion source has been considered.
- Do not expose `.env`, OAuth tokens, or passwords in terminal output, chat, or the ZIP.
