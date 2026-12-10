# LinkedIn Monitoring Pipeline

## Overview

This module is part of the larger **Social Media Monitoring Platform** and is responsible for monitoring LinkedIn content for both **keyword-based discovery** and **predefined company/source monitoring**.

The implementation is designed for **continuous production use**, not as a prototype or one-off scraper.

The LinkedIn module currently consists of two independent pipelines:

* **Keyword Monitor** – discovers recent LinkedIn posts matching monitored keywords.
* **Source Monitor** – monitors predefined LinkedIn company pages for newly published posts.

Both pipelines share the same database, logging infrastructure, duplicate detection, and PostgreSQL schema while operating independently.

---

# Project Structure

```
linkedin/
│
├── linkedin_pipeline_v5.py          # Keyword monitoring pipeline
├── linkedin_cron_runner.py          # Scheduler for keyword monitor
│
├── linkedin_source_monitor_v2.py       # Company/source monitoring pipeline
├── linkedin_source_cron.py          # Scheduler for source monitor
│
├── setup_db.py                      # Database setup
│
├── output/
│   └── *.jsonl                      # JSONL output
│
├── logs/
│   └── *.log                        # Monthly log files
│
├── utils/
│   └── PipelineRunLogger.py         # Shared logging utility
│
└── README.md
```

---

# Database

The LinkedIn module stores data inside the **linkedin** PostgreSQL database.

Primary tables include:

* `linkedin_posts`
* `pipeline_runs`
* `linkedin_sources`
* Supporting tables created by `setup_db.py`

`pipeline_runs` records every execution of both monitors and is used for operational monitoring and future dashboarding.

---

# Pipeline 1 — Keyword Monitor

## Purpose

Continuously discover recent LinkedIn posts related to monitored keywords.

Example:

```
China military

Semiconductor policy

Artificial Intelligence

Energy transition
```

---

## Architecture

The pipeline intentionally separates **search** from **processing**.

```
Load Keywords

↓

Sequential DDGS Search

↓

Collect Candidate URLs

↓

Remove Duplicate URLs

↓

Thread Pool

↓

Fetch LinkedIn Pages

↓

Extract Post

↓

Freshness Filter

↓

Insert into PostgreSQL

↓

Write JSONL
```

---

## Why Sequential Search?

Earlier versions executed DDGS searches from multiple worker threads.

Although faster in theory, this caused:

* TCP connection failures
* Connection refused errors
* Random DDGS failures
* Unstable long-running behaviour

A benchmark of **100 sequential DDGS searches** completed with **100% success**.

Therefore the architecture was redesigned.

Current design:

* Search is sequential.
* Fetching is parallel.
* Parsing is parallel.
* Database inserts remain thread-safe.

This has proven significantly more reliable.

---

## Search Strategy

Current search query:

```
site:linkedin.com/posts "<keyword>" "2026"
```

Only one search is executed per keyword.

Earlier versions searched:

* month
* year
* pulse
* feed

Benchmarking showed these additional searches added runtime without providing meaningful improvements.

The simplified query reduced search time substantially while maintaining comparable discovery rates.

---

## Duplicate Prevention

Duplicate prevention occurs at multiple levels.

### 1. URL Discovery

Duplicate URLs returned by DDGS are removed immediately.

```
seen_urls
```

---

### 2. Current Pipeline Run

Duplicate posts discovered during the same execution are ignored.

```
seen_in_run
```

---

### 3. Database

Posts already stored in PostgreSQL are skipped before insertion.

Unique constraints also protect against race conditions.

---

# Freshness Filtering

Only recent posts are retained.

Older posts are discarded before insertion.

Reasons are logged, for example:

```
too_old_45_days

too_old_120_days
```

This prevents historical LinkedIn posts from polluting the monitoring dataset.

---

# JSONL Output

Each successfully inserted record is written to the output folder as JSONL.

JSONL output is intended for:

* debugging
* auditing
* downstream processing
* data replay if required

---

# Pipeline 2 — Source Monitor

## Purpose

Monitor predefined LinkedIn company pages.

Unlike the keyword monitor, this pipeline does **not** use search engines.

Instead it visits known LinkedIn company pages, discovers recent post URLs, and processes only new posts.

Architecture:

```
Load Sources

↓

Visit Company Page

↓

Extract Post URLs

↓

Remove Duplicates

↓

Fetch New Posts

↓

Extract Data

↓

Freshness Filter

↓

Insert into PostgreSQL
```

This avoids unnecessary searching for known organisations.

---

# Logging

Both pipelines use the shared

```
PipelineRunLogger
```

utility.

Every execution generates:

* Monthly log file
* Console output
* Database entry in `pipeline_runs`

The logging system records:

* Pipeline start
* Pipeline finish
* Runtime
* URLs discovered
* URLs fetched
* Duplicates
* Login pages
* Too old records
* Insert conflicts
* Rows inserted
* Warning count
* Error count

Recoverable issues (for example temporary DDGS failures) are recorded as **warnings**.

Unexpected failures are recorded as **errors**.

---

# Pipeline Metrics

The keyword monitor additionally records:

* Search duration
* Processing duration
* Average fetch time

The source monitor records:

* Processing duration
* Average fetch time

These metrics are intended for long-term operational monitoring and future dashboards.

---

# Schedulers

## Keyword Monitor

```
linkedin_cron_runner.py
```

Runs every **15 minutes**.

Each execution processes:

```
KEYWORDS_PER_RUN
```

keywords.

The scheduler uses a fixed 15-minute cadence rather than sleeping for a fixed duration, preventing schedule drift.

---

## Source Monitor

```
linkedin_source_cron.py
```

Runs once every **24 hours**.

The monitor executes immediately when started, then sleeps until the next scheduled execution.

---

# Running the Pipelines

## Install dependencies

```
pip install -r requirements.txt
```

---

## Configure PostgreSQL

Ensure PostgreSQL is running and execute:

```
python setup_db.py
```

---

## Run Keyword Monitor Once

```
python linkedin_pipeline_v5.py
```

---

## Run Keyword Scheduler

```
python linkedin_cron_runner.py
```

---

## Run Source Monitor Once

```
python linkedin_source_monitor.py
```

---

## Run Source Scheduler

```
python linkedin_source_cron.py
```

---

# Operational Workflow

The intended production workflow is:

```
Keyword Scheduler
        │
        ├── every 15 minutes
        │
        ▼
LinkedIn Keyword Monitor
        │
        ▼
linkedin_posts
        │
        ▼
pipeline_runs
```

and

```
Source Scheduler
        │
        ├── every 24 hours
        │
        ▼
LinkedIn Source Monitor
        │
        ▼
linkedin_posts
        │
        ▼
pipeline_runs
```

Both pipelines populate the same `linkedin_posts` table while maintaining independent operational logs.

---

# Design Principles

This implementation intentionally prioritises **reliability over theoretical speed**.

Several alternative approaches were investigated and intentionally rejected during development.

Rejected approaches include:

* Parallel DDGS searching
* Google searching through Playwright
* Google searching through LightPanda
* Browser-based search automation

Although some approaches initially appeared faster, they consistently resulted in CAPTCHAs, connection failures, or unstable long-running behaviour.

The current sequential DDGS discovery architecture has proven to be significantly more reliable for continuous production monitoring.

---

# Future Enhancements

Planned improvements include:

* Dashboard for pipeline health
* Alerting and notifications
* Keyword management UI
* Source management UI
* Cross-platform analytics
* Narrative intelligence
* Topic modelling
* AI summarisation
* Integration with additional social media platforms

The LinkedIn implementation serves as the production reference for future platform integrations where applicable.
