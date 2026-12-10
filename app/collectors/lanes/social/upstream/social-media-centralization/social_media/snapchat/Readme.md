# Snapchat Spotlight Monitoring Pipeline

> Production-grade Snapchat Spotlight monitoring pipeline for continuous keyword-based content discovery, metadata extraction, auditing, and storage.

---

# Table of Contents

- Overview
- Features
- Technology Stack
- Project Architecture
- Folder Structure
- Pipeline Workflow
- Project Components
- Database
- Logging
- Scheduler
- Configuration
- Running the Project
- Output
- Error Handling
- Design Decisions
- Performance Optimizations
- Important Files
- Troubleshooting
- Future Improvements

---

# Overview

This project is a production-grade monitoring pipeline built to continuously monitor **Snapchat Spotlight** for configurable keywords.

The pipeline periodically searches Snapchat Spotlight, discovers new Spotlight posts matching configured keywords, extracts detailed metadata from each post, stores the data inside PostgreSQL, archives the results as monthly JSONL files, and records detailed operational metrics for every pipeline run.

The pipeline has been engineered for production reliability with:

- Hybrid scraping architecture
- Multi-threaded metadata extraction
- Centralized logging
- Pipeline auditing
- Duplicate prevention
- Scheduled execution
- Batch database insertion
- Graceful error recovery

Unlike many browser automation pipelines, Playwright is **only used for discovering Spotlight URLs**. Metadata extraction is performed using lightweight HTTP requests, dramatically improving performance while reducing browser overhead.

---

# Features

- Keyword-based Snapchat Spotlight monitoring
- Configurable keyword list
- Hybrid Playwright + Requests architecture
- Multi-threaded metadata extraction
- PostgreSQL integration
- Monthly JSONL archival
- Pipeline run auditing
- Production logging
- Duplicate detection
- Automatic scheduler
- Thread-safe JSONL writing
- Batch database insertion
- Exception handling
- Search performance metrics
- Processing performance metrics

---

# Technology Stack

| Component | Technology |
|------------|------------|
| Browser Automation | Playwright |
| HTML Requests | requests |
| HTML Parsing | BeautifulSoup |
| Metadata Extraction | JSON-LD |
| Database | PostgreSQL |
| ORM | SQLAlchemy |
| Scheduler | APScheduler |
| Logging | Custom PipelineRunLogger |
| Language Detection | langdetect |
| Output Format | JSONL |

---

# Project Architecture

```
                 APScheduler
                      │
                      ▼
             run_pipeline.py
                      │
                      ▼
         snap_search_scraper.py
                      │
          Playwright Discovery
                      │
                      ▼
         Spotlight URLs Collected
                      │
                      ▼
      ThreadPoolExecutor (12 workers)
                      │
                      ▼
          snap_extractor.py
                      │
              requests.Session
                      │
                      ▼
        BeautifulSoup + JSON-LD
                      │
              Metadata Rows
                      │
         ┌────────────┴────────────┐
         ▼                         ▼
   Monthly JSONL            PostgreSQL
```

---

# Folder Structure

```
snapchat/

│
├── collectors/
│   ├── __init__.py
│   ├── snap_search_scraper.py
│   ├── snap_extractor.py
│
├── config/
│   ├── __init__.py
│   ├── db.py
│   ├── snapchat_keywords.json
│
├── logs/
│   └── YYYY/
│       └── MM/
│           └── snapchat_keyword_monitor.log
│
├── output/
│   └── snapchat_results_YYYY_MM.jsonl
│
├── profiles/
│   └── Playwright persistent browser profile
│
├── screenshots/
│
├── state/
│   └── search_batch_state.json
│
├── utils/
│   ├── __init__.py
│   └── PipelineRunLogger.py
│
├── .env
├── requirements.txt
├── setup_database.py
├── run_pipeline.py
└── README.md
```

---

# Pipeline Workflow

The pipeline executes in two completely separate phases.

---

## Phase 1 — Discovery

Responsible file:

```
collectors/snap_search_scraper.py
```

Workflow:

```
Keyword

↓

Open Snapchat Explore

↓

Search keyword

↓

Scroll page

↓

Extract Spotlight URLs

↓

Remove duplicates

↓

Return URL list
```

During this phase **no metadata is extracted**.

Playwright is only responsible for discovering Spotlight URLs.

Once all URLs are collected, the browser is closed.

---

## Phase 2 — Metadata Extraction

Responsible file:

```
collectors/snap_extractor.py
```

Each discovered Spotlight URL is processed independently.

```
Spotlight URL

↓

requests.Session

↓

Download HTML

↓

BeautifulSoup

↓

JSON-LD Extraction

↓

Metadata Object

↓

Return Row
```

The main thread collects every row.

Only after all workers finish:

- JSONL is written once
- PostgreSQL is written once

---

# Multi-threading

Metadata extraction is parallelized.

```
ThreadPoolExecutor
```

Current configuration:

```
12 worker threads
```

Each worker:

- downloads HTML
- extracts JSON-LD
- builds metadata row

Workers never write to disk or database.

Only the main thread performs writes.

This avoids:

- race conditions
- database contention
- JSON corruption

---

# Database

The pipeline stores data in PostgreSQL.

---

## Metadata Table

```
snap_spotlight_metadata
```

Stores:

- Spotlight URL
- title
- caption
- creator
- language
- hashtags
- views
- likes
- comments
- shares
- published date
- embedded comments
- crawler run id
- timestamps

---

## Pipeline Runs

```
pipeline_runs
```

Stores operational information.

Important columns:

| Column | Description |
|---------|-------------|
| run_id | Unique pipeline execution ID |
| status | SUCCESS / PARTIAL_SUCCESS / FAILED |
| started_at | Pipeline start |
| finished_at | Pipeline finish |
| duration_seconds | Total runtime |
| items_loaded | Keywords loaded |
| items_processed | Spotlight URLs processed |
| rows_collected | Metadata rows produced |
| rows_inserted | Database rows inserted |
| duplicates_skipped | Duplicate database rows |
| urls_discovered | Spotlight URLs found |
| urls_fetched | Metadata pages fetched |
| search_duration_seconds | Discovery phase duration |
| processing_duration_seconds | Metadata phase duration |
| warnings | Warning count |
| errors | Error count |
| warning_summary | Warning summary |
| error_summary | Error summary |
| status_message | Final pipeline message |

---

# Logging

Logging is handled by:

```
utils/PipelineRunLogger.py
```

Each pipeline run creates:

```
logs/

YYYY/

MM/

snapchat_keyword_monitor.log
```

Logs include:

- Pipeline configuration
- Search phase
- Metadata phase
- Exceptions
- Database activity
- Timing
- Pipeline completion

Example:

```
Pipeline Configuration

Search Phase

Metadata Phase

Pipeline Finished
```

---

# Scheduler

Responsible file:

```
run_pipeline.py
```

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

Purpose:

### max_instances=1

Prevents overlapping pipeline runs.

---

### coalesce=True

If multiple runs are missed while the scheduler is offline, APScheduler combines them into one execution instead of running every missed job.

---

### misfire_grace_time

Allows delayed jobs to execute if the delay is within 120 seconds.

---

# Configuration

## Database

Database connection is configured in

```
config/db.py
```

Credentials are loaded from

```
.env
```

---

## Keywords

Keywords are configured in

```
config/snapchat_keywords.json
```

Example:

```json
{
  "keywords": [
    {
      "id": 1,
      "keyword": "tesla",
      "enabled": true
    },
    {
      "id": 2,
      "keyword": "electric vehicles",
      "enabled": true
    }
  ]
}
```

Only enabled keywords are processed.

---

# Running the Project

## 1. Install dependencies

```
pip install -r requirements.txt
```

---

## 2. Configure environment

Create

```
.env
```

Configure PostgreSQL credentials.

---

## 3. Create database tables

```
python setup_database.py
```

---

## 4. Run scraper once

```
python -m snapchat.collectors.snap_search_scraper
```

---

## 5. Run scheduler

```
python -m snapchat.run_pipeline
```

Scheduler automatically runs every 15 minutes.

---

# Output

## JSONL

```
output/

snapchat_results_YYYY_MM.jsonl
```

Each line contains one Spotlight record.

---

## PostgreSQL

All metadata is inserted into

```
snap_spotlight_metadata
```

---

## Logs

```
logs/YYYY/MM/
```

Contains monthly log files.

---

# Error Handling

The pipeline is designed to continue processing whenever possible.

Examples:

Search failure

↓

Skip keyword

↓

Continue

---

Metadata failure

↓

Skip Spotlight URL

↓

Continue

---

JSON parsing failure

↓

Warning

↓

Continue

---

Database insert failure

↓

Pipeline fails

---

Scheduler timeout

↓

Current run terminates

↓

Next scheduled run continues normally

---

# Design Decisions

## Playwright only for discovery

Browser automation is expensive.

Playwright is therefore limited to discovering Spotlight URLs.

Once discovery completes, the browser is immediately closed.

---

## Requests for metadata

Metadata pages are downloaded using

```
requests.Session
```

instead of Playwright.

Benefits:

- faster
- lower memory usage
- higher concurrency

---

## JSON-LD preferred

Whenever available, metadata is extracted from JSON-LD rather than HTML.

Benefits:

- structured data
- fewer parsing rules
- more reliable

---

## Batch database insert

Workers do not write directly to PostgreSQL.

Rows are collected first.

One batch insert is executed.

Benefits:

- fewer transactions
- higher throughput
- lower database overhead

---

## Monthly JSONL

Output files are organized monthly.

Example:

```
snapchat_results_2026_07.jsonl
```

Benefits:

- manageable file sizes
- easy archival
- easier recovery

---

## Pipeline auditing

Every pipeline execution creates one row inside

```
pipeline_runs
```

This provides complete operational visibility.

---

# Performance Optimizations

Current optimizations include:

- Shared requests.Session
- HTTP connection pooling
- Multi-threaded extraction
- Batch database writes
- Thread-safe JSONL writes
- Duplicate filtering before extraction
- Duplicate filtering during database insert
- Browser used only for discovery
- Connection reuse
- Lightweight HTML parsing

---

# Important Files

| File | Purpose |
|------|----------|
| run_pipeline.py | APScheduler entry point |
| setup_database.py | Creates required PostgreSQL tables |
| collectors/snap_search_scraper.py | Search & discovery pipeline |
| collectors/snap_extractor.py | Metadata extraction |
| config/db.py | Database configuration |
| config/snapchat_keywords.json | Keyword configuration |
| utils/PipelineRunLogger.py | Logging & pipeline auditing |

---

# Troubleshooting

## No keywords processed

Check

```
config/snapchat_keywords.json
```

Ensure keywords are enabled.

---

## No database rows inserted

Verify

- PostgreSQL is running
- `.env` credentials are correct
- `setup_database.py` has been executed

---

## Scheduler not running

Run:

```
python -m snapchat.run_pipeline
```

Do **not** execute `run_pipeline.py` directly.

---

## Playwright profile issues

Delete the persistent browser profile inside

```
profiles/
```

to create a fresh profile on the next run.

---

# Future Improvements

Potential future enhancements include:

- Topic modelling
- Sentiment analysis
- Media downloading
- OCR
- Image classification
- Video classification
- Cross-platform analytics
- Narrative intelligence
- Dashboard integration
- Real-time alerting
- AI-powered summaries

---

# License

Internal project.

Not intended for public distribution.