# Developer Notes

**Project:** Snapchat Spotlight Monitoring Pipeline  
**Version:** **1.0.0**  
**Release Type:** Initial Production Release  
**Status:** Ready for QA / Testing  
**Last Updated:** July 2026

---

# Overview

This release introduces the first production version of the Snapchat Spotlight Monitoring Pipeline.

The pipeline continuously monitors Snapchat Spotlight for configurable keywords, extracts metadata from newly discovered Spotlight posts, archives results, stores metadata in PostgreSQL, and records detailed operational metrics for every execution.

The system has been designed with production stability, fault tolerance, and maintainability in mind.

---

# What's Included

Version **1.0.0** includes:

- Keyword-based Spotlight monitoring
- Configurable keyword management
- Hybrid Playwright + Requests scraping architecture
- Multi-threaded metadata extraction
- PostgreSQL integration
- Monthly JSONL archival
- Pipeline run auditing
- Production logging
- APScheduler integration
- Duplicate detection
- Exception handling
- Batch database insertion
- Search and processing performance metrics

---

# Architecture

The pipeline is divided into two independent stages.

## Stage 1

Discovery

Uses Playwright to:

- Open Snapchat Explore
- Search configured keywords
- Scroll results
- Collect Spotlight URLs

No metadata extraction occurs during this stage.

---

## Stage 2

Metadata Extraction

Uses:

- requests
- BeautifulSoup
- JSON-LD

to extract metadata from each Spotlight URL.

This stage is fully parallelized using a ThreadPoolExecutor.

---

# Scheduler

Scheduler:

```
APScheduler
```

Current schedule:

```
Every 15 minutes
```

Configuration:

```
trigger="interval"

minutes=15

max_instances=1

coalesce=True

misfire_grace_time=120
```

---

# Logging

Pipeline logging is handled through the custom:

```
PipelineRunLogger
```

Each execution records:

- pipeline start
- pipeline finish
- timings
- warnings
- errors
- database metrics
- search metrics
- processing metrics

Logs are stored monthly under:

```
logs/YYYY/MM/
```

---

# Database

Version 1.0 creates and uses:

```
snap_spotlight_metadata
```

Stores all extracted Spotlight metadata.

---

```
pipeline_runs
```

Stores operational information including:

- run status
- timings
- rows processed
- rows inserted
- duplicate count
- search duration
- processing duration
- warnings
- errors

---

# Output

Each successful run produces:

### JSONL

```
output/snapchat_results_YYYY_MM.jsonl
```

and

### PostgreSQL records

inside

```
snap_spotlight_metadata
```

---

# Duplicate Handling

Duplicate protection exists at two levels.

### Discovery

Duplicate Spotlight URLs discovered during the same run are ignored.

### Database

Duplicate Spotlight URLs already present in PostgreSQL are skipped using:

```
ON CONFLICT DO NOTHING
```

---

# Error Handling

The pipeline is designed to continue processing whenever possible.

Examples:

- Keyword search failure
- Metadata extraction failure
- JSON parsing failure
- Individual URL failure

These do **not** terminate the pipeline.

Database failures or unrecoverable initialization failures terminate the run and are recorded in `pipeline_runs`.

---

# Known Limitations

- Only public Snapchat Spotlight pages are processed.
- Metadata availability depends on Snapchat's JSON-LD implementation.
- Comments are limited to those exposed through JSON-LD.

---

# Testing Checklist

Please verify:

- Scheduler starts correctly
- Keywords are loaded correctly
- New Spotlight URLs are discovered
- Metadata is extracted correctly
- JSONL output is generated
- PostgreSQL records are inserted
- Duplicate URLs are skipped
- Logs are generated
- `pipeline_runs` is updated correctly
- Scheduler executes every 15 minutes

---

# Expected Pipeline Status Values

The following pipeline statuses are expected:

| Status | Description |
|---------|-------------|
| SUCCESS | Completed without warnings or errors |
| PARTIAL_SUCCESS | Completed with recoverable warnings |
| FAILED | Pipeline terminated due to unrecoverable error |

---

# Version History

## Version 1.0.0

Initial production release.

Features:

- Snapchat Spotlight monitoring
- Playwright discovery
- Parallel metadata extraction
- PostgreSQL storage
- JSONL archival
- Pipeline logging
- Pipeline auditing
- Scheduler integration
- Duplicate prevention
- Performance metrics

---

# Notes for QA Team

The pipeline is intended to run continuously under the scheduler.

For validation purposes, it may also be executed manually:

```
python -m snapchat.collectors.snap_search_scraper
```

Scheduler:

```
python -m snapchat.run_pipeline
```

Expected behavior:

- No duplicate records inserted
- Monthly JSONL files updated
- Monthly log files updated
- One `pipeline_runs` record created per execution
- Pipeline continues processing despite recoverable errors

---

**Version:** 1.0.0

**Release Status:** Production Candidate / QA Testing