# Pinterest Monitoring Pipeline
# Production Optimisation & Logging Handover

## Background

The Pinterest monitoring pipeline is already functionally complete and stable.

It currently:

- Rotates keyword batches correctly
- Searches Pinterest successfully
- Extracts Pin metadata
- Filters old Pins
- Prevents duplicate database inserts
- Runs every 15 minutes using APScheduler
- Maintains runtime logs
- Stores data in PostgreSQL

The goal of this task is **NOT** to redesign the scraper or change the business logic.


---

# Objectives

This task has four primary objectives.

1. Improve pipeline throughput
2. Upgrade the logging architecture
3. Remove the avatar architecture completely
4. Produce monthly JSONL output files alongside database inserts

---

# Important

The Pinterest scraper itself is already working.

Do **NOT** redesign:

- Pinterest extraction logic
- Search logic
- Pin parsing
- Duplicate detection logic
- Date filtering logic
- Keyword batching logic
- Scheduler interval

Only improve the overall architecture.

---

# Part 1 — Performance Optimisation

## Current Architecture

The current pipeline processes keywords sequentially.

Current flow:

```
Keyword

↓

Search

↓

Extract Pins

↓

Insert

↓

Next Keyword
```

This limits throughput significantly.

---

## Required Architecture

Refactor the keyword processing architecture to follow the same production approach used in the LinkedIn pipeline.

The desired flow should be:

```
Scheduler

↓

Load keyword batch

↓

Search Pinterest

↓

Collect candidate Pin URLs

↓

ThreadPoolExecutor

↓

Parallel Pin extraction

↓

Collect all extracted records

↓

Batch database insert

↓

Write JSONL

↓

Finish run
```

---

## ThreadPoolExecutor

Replace sequential processing with ThreadPoolExecutor.

Each worker should independently process one Pin (or one unit of work depending on the final implementation).

The main thread should coordinate workers and collect results.

Use proper thread-safe collections where required.

---

## Thread Safety

Protect shared resources using locks where appropriate.

Examples include:

- processed Pins
- JSONL writer
- shared record collection
- counters

Use the LinkedIn implementation as the reference architecture. :contentReference[oaicite:2]{index=2}

---

## Database Writes

Workers should **NOT** insert directly into PostgreSQL.

Instead:

- Collect extracted records
- Return them to the main thread
- Perform batched inserts

Avoid committing after every Pin.

---

## Browser Usage

Reuse Playwright efficiently.

Avoid unnecessary browser launches.

Avoid launching a fresh browser for every keyword.

Follow the same production lifecycle as the LinkedIn pipeline wherever possible.

---

# Part 2 — Production Logging

Replace the existing logging implementation with the production logging framework used by the YouTube/LinkedIn pipelines.

Use the existing `PipelineRunLogger.py` as the starting point and modify it only where Pinterest-specific behaviour requires it. :contentReference[oaicite:3]{index=3}

---

## Logger Responsibilities

The logger should record:

- Pipeline start
- Pipeline finish
- Run ID
- Status
- Status message
- Duration
- Keywords loaded
- Keywords processed
- Rows collected
- Rows inserted
- Duplicate records skipped
- Warning count
- Error count
- Warning summary
- Error summary

---

## Log Files

Maintain the same directory structure used elsewhere in the project.

```
logs/

    YYYY/

        MM/

            pinterest_keyword_monitor.log
```

One log file per month.

---

## pipeline_runs Table

Populate the `pipeline_runs` table with the same information captured by the LinkedIn/YouTube pipelines.

Include fields such as:

- run_id
- pipeline_name
- item_type
- started_at
- finished_at
- duration_seconds
- status
- items_loaded
- items_processed
- rows_collected
- rows_inserted
- duplicates_skipped
- warnings
- errors
- warning_summary
- error_summary
- status_message

The implementation should be consistent with the existing production logger. :contentReference[oaicite:4]{index=4}

---

## Exception Handling

All recoverable exceptions should be recorded through `PipelineRunLogger`.

The pipeline should continue processing remaining work whenever possible.

Only terminate the pipeline for unrecoverable failures.

---

# Part 3 — Remove Avatar Architecture

The current Pinterest implementation contains an avatar management system.

This architecture is **no longer required**.

Please remove it completely.

This includes removing all code related to:

- AvatarManager
- Avatar selection
- Avatar rotation
- Avatar cooldowns
- Avatar blocking
- Avatar recovery
- Avatar persistence
- Avatar configuration
- Avatar alerting
- Browser profile management associated with avatars

The scraper should instead launch and manage Playwright directly without any avatar abstraction.

This will simplify the architecture considerably and reduce unnecessary complexity.

Please also remove any unused configuration, state files, helper classes or imports related to avatars.

---

# Part 4 — JSONL Output

In addition to inserting records into PostgreSQL, the pipeline should also write every successfully extracted record to a JSONL output file.

This should behave similarly to the production logging system.

---

## Output Directory

```
output/

    YYYY/

        MM/

            pinterest_results.jsonl
```

Requirements:

- One JSONL file per month
- Append mode
- Never overwrite existing data
- UTF-8 encoding
- One JSON object per line

This replaces the current approach of generating separate output files for every run/day.

---

## Output Behaviour

For every successfully processed record:

1. Insert into PostgreSQL
2. Append to the monthly JSONL file

Both outputs should remain in sync.

---

# Scheduler

The scheduler should remain unchanged.

Continue using APScheduler.

Continue running every:

- 15 minutes

Maintain:

- `max_instances=1`
- `replace_existing=True`
- `coalesce=True`
- `misfire_grace_time`

Follow the LinkedIn scheduler implementation. :contentReference[oaicite:5]{index=5}

---

# Out of Scope

Do **NOT** change:

- Database schema
- Pinterest extraction logic
- Search logic
- Keyword configuration format
- Duplicate detection rules
- Date filtering rules
- Scheduler interval
- Business logic

---

# Deliverables

The completed implementation should include:

- ✅ ThreadPoolExecutor-based concurrent processing
- ✅ Improved throughput
- ✅ Shared Playwright architecture
- ✅ Batch database inserts
- ✅ Production `PipelineRunLogger`
- ✅ Monthly log files
- ✅ `pipeline_runs` integration
- ✅ Graceful exception handling
- ✅ Monthly JSONL output
- ✅ Database + JSONL dual persistence
- ✅ Complete removal of avatar architecture
- ✅ Removal of all unused avatar-related files and configuration

---

# Validation Checklist

The task is considered complete when all of the following are true:

- [ ] Pipeline still runs every 15 minutes
- [ ] Keyword rotation still works correctly
- [ ] No duplicate database inserts
- [ ] Throughput has improved over the current implementation
- [ ] Work is processed concurrently using ThreadPoolExecutor
- [ ] Database writes are batched
- [ ] Records are inserted into PostgreSQL successfully
- [ ] Records are written to the monthly JSONL file
- [ ] JSONL files are stored under `output/YYYY/MM/`
- [ ] Log files are stored under `logs/YYYY/MM/`
- [ ] `pipeline_runs` is populated correctly
- [ ] Recoverable exceptions are logged without terminating the pipeline
- [ ] Avatar architecture has been completely removed
- [ ] No orphaned avatar code, configuration or state files remain
- [ ] Pipeline behaviour (other than performance/logging) remains unchanged

---

# Expected Outcome

After these changes, the Pinterest monitoring pipeline should follow the same production engineering standards as the LinkedIn pipeline in terms of:

- Playwright architecture
- Concurrency
- Scheduler behaviour
- Operational logging
- Pipeline monitoring
- Error handling
- Output generation
- Maintainability

while preserving the existing Pinterest scraping functionality.