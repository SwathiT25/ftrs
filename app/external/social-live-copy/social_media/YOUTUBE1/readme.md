# YouTube Monitoring Pipeline

## Overview

The YouTube Monitoring Pipeline is a production-grade data collection and enrichment system designed to continuously monitor YouTube without relying on the official YouTube Data API.

Instead of using API quotas, the pipeline directly interacts with YouTube's publicly available web pages and Innertube endpoints to discover videos, extract metadata, collect comments, and retrieve transcripts.

The collected data is stored in PostgreSQL and enriched with additional information such as:

* Video metadata
* Video duration
* View, like and comment counts
* Transcript availability
* Transcript language
* Full transcript
* Transcript statistics
* Importance score
* Importance bucket

The pipeline is designed to operate continuously through scheduled jobs and consists of three independent components:

1. **Keyword Monitor**
2. **Channel Monitor**
3. **Video Metadata Enricher**

Each component is responsible for a different stage of the monitoring pipeline while sharing the same PostgreSQL database.

---

# Design Goals

The project was built around the following principles:

* No dependency on the YouTube Data API.
* No API quota limitations.
* Modular architecture.
* Database-first design.
* Idempotent processing.
* Safe restart capability.
* Incremental data collection.
* High-throughput keyword processing.
* Easy integration with downstream analytics and machine learning pipelines.

---

# High-Level Architecture

```
                    +----------------------+
                    |  Keyword Scheduler   |
                    +----------+-----------+
                               |
                               v
                     Keyword Monitor
                               |
                               |
             +-----------------+-----------------+
             |                                   |
             v                                   v
youtube_monitoring_data              youtube_video_metadata
(comment-level table)                 (video-level table)
             |                                   ^
             |                                   |
             |                         +----------+
             |                         |
             |                  Channel Monitor
             |                         |
             +-------------------------+
                                       |
                                       v
                          Video Metadata Enricher
                                       |
                                       |
                                       v
                           Transcript Extraction
                           Duration Extraction
                           Language Detection
                           Transcript Statistics
                           Importance Scoring
```

---

# Complete Data Flow

The complete workflow is shown below.

```
                   KEYWORD MONITOR

Keyword
    │
    ▼
YouTube Search
    │
    ▼
Video Discovery
    │
    ▼
Watch Page Metadata
    │
    ▼
Recent Video Filter
    │
    ▼
Relevance Ranking
    │
    ▼
Comment Extraction
    │
    ▼
Database Insert

────────────────────────────────────────────

                   CHANNEL MONITOR

Configured Channel
    │
    ▼
Channel Videos Page
    │
    ▼
New Video Detection
    │
    ▼
Watch Page Metadata
    │
    ▼
Comment Extraction
    │
    ▼
Database Insert

────────────────────────────────────────────

               METADATA ENRICHER

youtube_video_metadata
        │
        ▼
Retrieve Transcript
        │
        ▼
Calculate Duration
        │
        ▼
Calculate Transcript Statistics
        │
        ▼
Generate Importance Score
        │
        ▼
Update Database
```

---

# Database Architecture

The project intentionally separates data into two database tables.

## 1. youtube_monitoring_data

This is the **comment-level table**.

Each row represents either:

* a top-level comment, or
* a reply.

Because a single video can contain hundreds or even thousands of comments, storing video-level metadata here would introduce significant duplication.

This table is therefore optimized for comment collection and downstream text analysis.

---

## 2. youtube_video_metadata

This is the **video-level table**.

Each video appears only once.

It stores information that belongs to the video itself rather than individual comments.

Examples include:

* Video title
* Channel
* Video description
* View count
* Like count
* Comment count
* Video duration
* Transcript
* Transcript language
* Transcript statistics
* Importance score
* Enrichment status

This separation dramatically reduces data duplication while allowing comments and video metadata to evolve independently.

---

# Pipeline Components

The project consists of three independent production pipelines.

## Keyword Monitor

Responsible for discovering videos from search keywords.

Responsibilities:

* Search YouTube using configured keywords.
* Rank discovered videos.
* Filter old or irrelevant videos.
* Extract comments.
* Store comment-level data.
* UPSERT video-level metadata.

---

## Channel Monitor

Responsible for monitoring specific YouTube channels.

Responsibilities:

* Detect newly uploaded videos.
* Avoid reprocessing previously seen uploads.
* Extract metadata.
* Extract comments.
* Store comment-level data.
* UPSERT video-level metadata.

---

## Video Metadata Enricher

Responsible for enriching videos already stored inside `youtube_video_metadata`.

Responsibilities:

* Retrieve transcript.
* Retrieve transcript language.
* Retrieve transcript statistics.
* Retrieve video duration.
* Calculate importance score.
* Update enrichment status.
* Retry failed enrichments where appropriate.

The enricher never inserts new videos.

It only updates existing rows in `youtube_video_metadata`.

---

# Independent Scheduling

Each pipeline operates independently.

```
Keyword Scheduler
        │
        ▼
Keyword Monitor

────────────────────

Channel Scheduler
        │
        ▼
Channel Monitor

────────────────────

Metadata Scheduler
        │
        ▼
Video Metadata Enricher
```

This separation ensures that failures in one component do not stop the others from continuing to collect or enrich data.

---

# Current Performance

The keyword monitoring pipeline has been redesigned to support safe parallel processing using a thread pool.

Current architecture:

* ThreadPoolExecutor
* 8 concurrent keyword workers
* Shared HTTP session with connection pooling
* Thread-safe aggregation
* Batched database writes
* Single JSONL writer

Compared to the original sequential implementation, the complete keyword monitoring cycle has been reduced from approximately **5–6 hours** to approximately **60minutes**, depending on the number of newly discovered videos and the amount of comment extraction required.

# Project Structure

The project is organised into independent modules so that each stage of the pipeline can be developed, tested and scheduled separately.

```text
youtube/
│
├── config/
│   ├── youtube_keywords.json
│   ├── youtube_channels.json
│   ├── setup_db.py
│   └── setup_video_metadata_table.py
│
├── logs/
│   ├── processed_keyword_videos.json
│   ├── channel_history.json
│   ├── hybrid_youtube_batch_state.json
│   ├── hybrid_youtube_monitor.log
│   ├── hybrid_channel_monitor.log
│   └── video_metadata_enricher.log
│
├── output/
│   └── youtube_results_YYYYMMDD.jsonl
│
├── scripts/
│   ├── keyword_scraper.py
│   ├── keyword_scraper_cron.py
│   ├── channel_monitor.py
│   ├── channel_monitor_cron.py
│   ├── video_metadata_enricher.py
│   ├── video_metadata_enricher_cron.py
│   └── backfill_video_table.py
│
└── README.md
```

---

# Configuration Files

## youtube_keywords.json

Contains all keywords monitored by the keyword scraper.

Example:

```json
{
    "keywords":
    [
        "Pakistan Navy",
        "China military",
        "India border tension"
    ]
}
```

The keyword monitor processes these keywords in batches.

Current production configuration:

```python
KEYWORDS_PER_RUN = 70
```

The scheduler runs every 15 minutes.

The scraper automatically continues from the previous batch until all keywords have been processed.

---

## youtube_channels.json

Contains all monitored YouTube channels.

Example:

```json
{
    "channels":
    [
        {
            "name":"Pakistan Navy",
            "url":"https://www.youtube.com/@PakistanNavy"
        }
    ]
}
```

Each configured channel is checked once every scheduler cycle.

---

# Log Files

## processed_keyword_videos.json

Purpose:

Prevents the keyword monitor from repeatedly processing the same video.

Each processed video ID is stored together with the processing timestamp.

Videos automatically expire after the configured lookback period.

---

## hybrid_youtube_batch_state.json

Tracks which keyword batch should be processed next.

Example:

```json
{
    "start_index":70
}
```

If the scheduler stops unexpectedly, the next execution resumes from the correct keyword rather than starting from the beginning.

When the final keyword has been processed, the batch state automatically resets to zero.

---

## channel_history.json

Maintains a history of videos already processed by the Channel Monitor.

This ensures that only newly uploaded videos are processed during subsequent scheduler runs.

---

## Log Files

The project maintains separate log files for each pipeline.

Keyword Monitor

```text
logs/hybrid_youtube_monitor.log
```

Channel Monitor

```text
logs/hybrid_channel_monitor.log
```

Metadata Enricher

```text
logs/video_metadata_enricher.log
```

Keeping the logs separate makes production debugging significantly easier.

---

# JSONL Output

All collected comments are appended into a daily JSONL file.

Output directory

```text
youtube/output/
```

Example

```text
youtube_results_20260627.jsonl
```

Characteristics:

* One JSON object per line.
* One file per day.
* Append-only.
* Safe for repeated scheduler runs.
* Can be imported into PostgreSQL if required.

The JSONL output acts as both:

* an archive of collected data
* a recovery mechanism should database ingestion ever need to be replayed.

---

# Database Tables

The pipeline writes to two PostgreSQL tables.

## youtube_monitoring_data

Granularity:

One row per comment or reply.

Contains:

* Video metadata
* Comment metadata
* Reply metadata
* Author information
* Comment timestamps
* Engagement metrics

This table is optimised for:

* Topic modelling
* Sentiment analysis
* Comment analytics
* NLP pipelines

---

## youtube_video_metadata

Granularity:

One row per video.

Contains:

* Video metadata
* Duration
* Transcript
* Transcript language
* Transcript statistics
* Importance score
* Importance bucket
* Enrichment status

The table is continuously updated using UPSERT operations.

Videos discovered by either the Keyword Monitor or the Channel Monitor are inserted into this table.

The Video Metadata Enricher subsequently updates the same rows with transcript-related information.

---

# Project Scripts

The system consists of six primary production scripts.

---

## keyword_scraper.py

Purpose

Searches YouTube using configured keywords.

Responsibilities

* Search YouTube.
* Extract watch page metadata.
* Rank videos.
* Filter recent videos.
* Fetch comments.
* Fetch replies.
* Write JSONL.
* Insert comment records.
* UPSERT video metadata.

This script uses parallel keyword processing to significantly reduce collection time.

Current implementation:

* ThreadPoolExecutor
* 8 concurrent workers
* Shared HTTP session
* Connection pooling
* Thread-safe aggregation
* Batched database inserts

---

## keyword_scraper_cron.py

Runs the Keyword Monitor every 15 minutes.

Automatically rotates through all configured keywords.

Uses batch state tracking to resume where the previous run finished.

---

## channel_monitor.py

Monitors configured YouTube channels.

Responsibilities

* Discover newly uploaded videos.
* Skip previously processed uploads.
* Extract metadata.
* Extract comments.
* Insert comment records.
* UPSERT video metadata.

---

## channel_monitor_cron.py

Runs the Channel Monitor automatically every 24 hours.

Only newly uploaded videos are processed.

---

## video_metadata_enricher.py

Responsible for enriching videos already stored in the database.

Responsibilities

* Retrieve transcript.
* Detect transcript language.
* Calculate transcript statistics.
* Calculate video duration.
* Generate importance score.
* Update enrichment status.

The enricher never inserts videos.

It only updates existing rows inside `youtube_video_metadata`.

---

## video_metadata_enricher_cron.py

Runs the metadata enrichment pipeline automatically.

The scheduler continuously looks for videos that still require enrichment and updates them until the backlog has been cleared.

The enrichment process is fully resumable and can safely be restarted at any time.

# Installation & First-Time Setup

This section describes how to deploy the YouTube Monitoring Pipeline on a new machine.

---

# Prerequisites

The following software must already be installed.

## Python

Python 3.11+ is recommended.

Verify installation:

```bash
python --version
```

---

## PostgreSQL

The project uses PostgreSQL as its primary database.

Verify installation:

```bash
psql --version
```

---

## Docker Desktop

Docker is required for running the YouTube PoToken provider used during transcript extraction.

Verify installation:

```bash
docker --version
```

---

# Create a Virtual Environment

From the project root:

```bash
python -m venv venv
```

Activate the environment.

Windows

```bash
venv\Scripts\activate
```

Linux / macOS

```bash
source venv/bin/activate
```

---

# Install Dependencies

Install all required Python packages.

```bash
pip install -r requirements.txt
```

---

# Configure PostgreSQL

Create the project database.

Example:

```sql
CREATE DATABASE youtube_monitoring;
```

Update the database connection settings inside the project configuration if necessary.

---

# Create Database Tables

Run both setup scripts once.

```bash
python youtube/config/setup_db.py
```

Creates:

```text
youtube_monitoring_data
```

Next run:

```bash
python youtube/config/setup_video_metadata_table.py
```

Creates:

```text
youtube_video_metadata
```

These scripts only need to be executed once for a new database.

---

# Configure Keywords

Edit:

```text
youtube/config/youtube_keywords.json
```

Example:

```json
{
    "keywords":
    [
        "Pakistan Navy",
        "China Military",
        "India Border"
    ]
}
```

---

# Configure Channels

Edit:

```text
youtube/config/youtube_channels.json
```

Example:

```json
{
    "channels":
    [
        {
            "name":"Pakistan Navy",
            "url":"https://www.youtube.com/@PakistanNavy"
        }
    ]
}
```

---

# Install the PoToken Provider

Transcript extraction requires YouTube PoTokens.

These are generated locally using the Brainicism PoToken Provider running inside Docker.

Without this service, transcript retrieval will fail for many videos.

The PoToken server only needs to be started once before running the Video Metadata Enricher.

---

## Pull the Docker image

Run once:

```bash
docker pull brainicism/bgutil-ytdlp-pot-provider
```

---

## Start the PoToken server

Windows

```bash
docker run --rm -it -p 4416:4416 --name pot-provider brainicism/bgutil-ytdlp-pot-provider
```

Expected output:

```text
Started POT server (v1.3.1) on address [::]:4416
No content binding provided, generating visitor data via Innertube...
Using challenge from /att/get
Generated IntegrityToken...
```

Leave this terminal running.

Do **not** close it while the Metadata Enricher is running.

---

# Startup Order

For normal operation, start the components in the following order.

Step 1

Start PostgreSQL.

↓

Step 2

Start the PoToken provider.

```bash
docker run --rm -it -p 4416:4416 --name pot-provider brainicism/bgutil-ytdlp-pot-provider
```

↓

Step 3

Start the Keyword Scheduler.

```bash
python youtube/scripts/keyword_scraper_cron.py
```

↓

Step 4

Start the Channel Scheduler.

```bash
python youtube/scripts/channel_monitor_cron.py
```

↓

Step 5

Start the Metadata Enricher Scheduler.

```bash
python youtube/scripts/video_metadata_enricher_cron.py
```

The three schedulers are completely independent.

If one scheduler stops unexpectedly, the others continue operating normally.

---

# Running Individual Components

Run the Keyword Monitor once

```bash
python youtube/scripts/keyword_scraper.py
```

---

Run the Channel Monitor once

```bash
python youtube/scripts/channel_monitor.py
```

---

Run the Metadata Enricher once

```bash
python youtube/scripts/video_metadata_enricher.py
```

---

# Metadata Enricher Retry Mode

The Metadata Enricher supports a retry mode.

Retry mode is intended for reprocessing videos that previously failed due to temporary issues such as:

* IP blocking
* Temporary YouTube failures
* PoToken generation failures
* Network interruptions

Rather than attempting to enrich every video again, retry mode processes only eligible failed records.

The exact command depends on the retry interface implemented in `video_metadata_enricher.py` (for example, a command-line flag or a configuration switch). Replace the example below with the production command used by your script.

Example:

```bash
python youtube/scripts/video_metadata_enricher.py --retry-ip-blocked
```


Retry mode should **not** be used for routine daily enrichment. It is intended as a recovery mechanism after transient failures.

---

# Verify Installation

Run the Keyword Monitor.

```bash
python youtube/scripts/keyword_scraper.py
```

Verify that:

* videos are discovered,
* comments are collected,
* `youtube_monitoring_data` receives new rows,
* `youtube_video_metadata` receives new video records.

Next, start the Metadata Enricher.

Verify that:

* transcripts are retrieved,
* durations are populated,
* transcript language is populated,
* importance scores are generated,
* enrichment status is updated.

If all of the above complete successfully, the installation is complete and the pipeline is ready for production use.

# Pipeline Internals

This section explains exactly how data flows through the system after a scheduler starts.

Understanding this workflow makes debugging significantly easier.

---

# Keyword Monitoring Pipeline

The Keyword Monitor is responsible for discovering videos from search queries.

The scheduler launches the scraper every 15 minutes.

The scraper does **not** process every configured keyword during every execution.

Instead, it processes a configurable batch.

Current production configuration:

```python
KEYWORDS_PER_RUN = 70
```

After each execution, the current keyword position is saved.

The next scheduler execution resumes from the next keyword.

Once the final keyword has been processed, the batch position automatically resets back to the beginning.

---

## Keyword Processing Flow

Each keyword passes through the following stages.

```text
Keyword
    │
    ▼
Search YouTube
    │
    ▼
Collect Search Results
    │
    ▼
Extract Watch Page Metadata
    │
    ▼
Remove Previously Processed Videos
    │
    ▼
Filter Recent Videos
    │
    ▼
Calculate Relevance Score
    │
    ▼
Select Best Videos
    │
    ▼
Extract Comments
    │
    ▼
Extract Replies
    │
    ▼
Database Insert
    │
    ▼
UPSERT Video Metadata
```

---

## Parallel Processing

Earlier versions of the scraper processed keywords sequentially.

The production implementation now processes keywords concurrently.

Architecture:

* ThreadPoolExecutor
* 8 worker threads
* Shared HTTP session
* HTTP connection pooling
* Thread-safe aggregation
* Batched PostgreSQL inserts
* Single JSONL writer

This significantly reduces the overall collection time while preserving exactly the same output.

---

## Duplicate Protection

The keyword monitor maintains a history of processed videos.

```text
processed_keyword_videos.json
```

Before processing begins, every discovered video is checked against this history.

If the video has already been processed within the configured lookback period, it is skipped.

This prevents:

* duplicate comment collection
* duplicate metadata extraction
* unnecessary network requests

The history automatically expires older entries.

---

## Relevance Ranking

Not every discovered video is processed.

Each candidate video receives a relevance score.

The score considers factors such as:

* keyword relevance
* military terms
* defence terms
* geopolitical terms
* freshness
* engagement

Only videos above the configured threshold proceed to comment extraction.

This dramatically reduces unnecessary scraping.

---

# Channel Monitoring Pipeline

Unlike the Keyword Monitor, the Channel Monitor does not perform YouTube searches.

Instead, it visits each configured channel directly.

Workflow:

```text
Configured Channel
        │
        ▼
Channel Videos Page
        │
        ▼
Newest Uploads
        │
        ▼
Already Processed?
       / \
     Yes  No
      │    │
      │    ▼
      │ Metadata Extraction
      │    │
      │    ▼
      │ Comment Extraction
      │    │
      └────┴────► Database
```

Only newly uploaded videos are processed.

Previously processed uploads are skipped automatically.

---

# Database Insert Process

After comments are collected:

Every comment becomes one row inside

```text
youtube_monitoring_data
```

Simultaneously,

every unique video is UPSERTED into

```text
youtube_video_metadata
```

This ensures there is always exactly one metadata record per video regardless of how many comments exist.

---

# Why Two Tables?

Separating comment data from video data avoids massive duplication.

Example:

One video

↓

850 comments

Without separation:

```text
Video metadata repeated 850 times
```

Current design:

```text
youtube_video_metadata

1 row

+

youtube_monitoring_data

850 rows
```

This dramatically reduces storage requirements while making future analytics much easier.

---

# Video Metadata Enrichment

The Metadata Enricher continuously scans

```text
youtube_video_metadata
```

for videos that still require enrichment.

Typical workflow:

```text
Video
    │
    ▼
Duration
    │
    ▼
Transcript
    │
    ▼
Transcript Language
    │
    ▼
Transcript Statistics
    │
    ▼
Importance Score
    │
    ▼
Update Database
```

No additional comment collection occurs during enrichment.

Only the existing metadata row is updated.

---

# Transcript Extraction

The transcript pipeline retrieves captions directly from YouTube.

When successful, the following fields are populated.

* transcript_available
* transcript_language
* transcript_word_count
* transcript_length_chars
* transcript_text

If no transcript exists, the video is marked accordingly.

This prevents repeated attempts against videos that genuinely do not provide captions.

---

# Importance Score

Once transcript extraction is complete, an importance score is calculated.

The score combines multiple signals including:

* transcript availability
* transcript length
* video duration
* engagement
* relevance

The resulting value is stored in

```text
importance_score
```

and categorised into

```text
importance_bucket
```

Typical buckets include:

* LOW
* MEDIUM
* HIGH

This score allows downstream analytics systems to prioritise videos that are likely to contain more useful information.

---

# Automatic UPSERT Behaviour

Both the Keyword Monitor and Channel Monitor perform UPSERT operations into

```text
youtube_video_metadata
```

This guarantees:

* one row per video
* no duplicate metadata
* existing videos are updated rather than inserted again

The Metadata Enricher later updates the same row with transcript-related information.

The complete lifecycle therefore becomes:

```text
Keyword Monitor
        │
        ├────────────┐
        ▼            │
youtube_video_metadata
        ▲            │
        │            │
Channel Monitor      │
        │            │
        └────────────┘
             │
             ▼
Video Metadata Enricher
             │
             ▼
Transcript
Duration
Importance Score
Language
Statistics
```

---

# Production Characteristics

The current implementation has been designed for long-running production deployments.

Features include:

* Safe restart capability.
* Thread-safe processing.
* Incremental collection.
* Automatic duplicate prevention.
* Automatic resume after interruption.
* Continuous metadata enrichment.
* Independent schedulers.
* UPSERT-based database updates.
* Append-only JSONL archival.
* Recovery support through retry mode.

# Operations & Maintenance

This section describes how to operate and monitor the pipeline in production.

The YouTube Monitoring Pipeline is designed to run continuously.

Once started, the three schedulers operate independently while continuously collecting and enriching data.

---

# Daily Startup Procedure

After a system reboot or deployment, always start the components in the following order.

## Step 1

Start PostgreSQL.

Verify the database is running.

---

## Step 2

Start the PoToken Provider.

This service is required for transcript retrieval.

```bash
docker run --rm -it -p 4416:4416 --name pot-provider brainicism/bgutil-ytdlp-pot-provider
```

Expected output:

```text
Started POT server (v1.3.1) on address [::]:4416
No content binding provided, generating visitor data via Innertube...
Using challenge from /att/get
Generated IntegrityToken...
```

Leave this terminal running.

Do not close it.

The Metadata Enricher depends on this service.

---

## Step 3

Start the Keyword Scheduler.

```bash
python youtube/scripts/keyword_scraper_cron.py
```

---

## Step 4

Start the Channel Scheduler.

```bash
python youtube/scripts/channel_monitor_cron.py
```

---

## Step 5

Start the Metadata Enricher Scheduler.

```bash
python youtube/scripts/video_metadata_enricher_cron.py
```

At this point the complete pipeline is operational.

---

# Daily Health Check

The easiest way to verify that enrichment is progressing correctly is to run the following query.

```sql
SELECT
    COUNT(*) AS total_videos,

    COUNT(*) FILTER (
        WHERE transcript_fetch_status IS NULL
           OR video_duration_seconds IS NULL
    ) AS pending,

    COUNT(*) FILTER (
        WHERE transcript_fetch_status = 'SUCCESS'
    ) AS success,

    COUNT(*) FILTER (
        WHERE transcript_fetch_status = 'NO_TRANSCRIPT'
    ) AS no_transcript,

    COUNT(*) FILTER (
        WHERE transcript_fetch_status = 'ERROR'
    ) AS error,

    COUNT(*) FILTER (
        WHERE transcript_fetch_status = 'VIDEO_UNAVAILABLE'
    ) AS unavailable

FROM youtube_video_metadata;
```

Example:

```text
 total_videos | pending | success | no_transcript | error | unavailable
-----------------------------------------------------------------------
      4218    |   132   |   3465  |      501      |   83  |      37
```

---

# Understanding the Results

## total_videos

Total number of videos currently stored.

This number should steadily increase as the Keyword Monitor and Channel Monitor discover new videos.

---

## pending

Videos that still require enrichment.

These are videos where:

* transcript has not yet been attempted, or
* duration has not yet been retrieved.

The Metadata Enricher continuously works through this backlog.

---

## success

Videos successfully enriched.

These videos typically contain:

* duration
* transcript
* transcript language
* transcript statistics
* importance score
* importance bucket

---

## no_transcript

The video exists but YouTube does not provide captions.

This is not an error.

These videos will normally not be retried.

---

## error

Unexpected enrichment failures.

Examples include:

* temporary YouTube failures
* network issues
* parsing failures
* temporary PoToken failures

These videos can usually be retried.

---

## unavailable

The video is no longer accessible.

Examples include:

* deleted
* private
* region restricted

These are generally considered permanent failures.

---

# Checking Pipeline Progress

The following query shows how many videos still need enrichment.

```sql
SELECT COUNT(*)
FROM youtube_video_metadata
WHERE transcript_fetch_status IS NULL
   OR video_duration_seconds IS NULL;
```

When this value approaches zero, the enrichment backlog has been processed.

---

# Checking Recent Enrichment Activity

```sql
SELECT
    video_id,
    channel_name,
    transcript_fetch_status,
    last_enrichment_attempt,
    updated_at
FROM youtube_video_metadata
ORDER BY updated_at DESC
LIMIT 20;
```

This is useful for confirming that the scheduler is actively processing videos.

---

# Checking Recently Inserted Videos

```sql
SELECT
    video_id,
    keyword_group,
    created_at
FROM youtube_video_metadata
ORDER BY created_at DESC
LIMIT 20;
```

Useful for confirming that the Keyword Monitor and Channel Monitor are inserting new videos.

---

# Retry Mode

Occasionally enrichment may fail because of temporary issues such as:

* temporary YouTube failures
* IP blocking
* PoToken generation failures
* network interruptions

Instead of attempting to enrich every video again, retry mode selectively retries eligible failures.

Production command:

```bash
python youtube/scripts/video_metadata_enricher.py --retry-ip-blocked
```

Retry mode should be used only after the underlying issue has been resolved.

For example:

* restarting the PoToken provider,
* waiting after temporary IP throttling,
* restoring internet connectivity.

It is not intended for routine daily enrichment.

---

# How the Metadata Enricher Updates Records

When a new video is discovered, the Keyword Monitor or Channel Monitor inserts a row into:

```text
youtube_video_metadata
```

Initially, many enrichment-related columns will be empty.

Example:

```text
transcript_available      NULL
video_duration_seconds    NULL
importance_score          NULL
transcript_fetch_status   NULL
```

The Metadata Enricher then updates the same row.

Typical sequence:

```text
Video Inserted
        │
        ▼
Duration Retrieved
        │
        ▼
Transcript Retrieved
        │
        ▼
Language Detected
        │
        ▼
Transcript Statistics Calculated
        │
        ▼
Importance Score Calculated
        │
        ▼
Database Updated
```

No additional rows are created.

The existing metadata row is simply updated.

---

# Importance Score

The Metadata Enricher calculates an overall importance score for every successfully processed video.

The score considers multiple signals including:

* transcript availability,
* transcript length,
* video duration,
* engagement metrics,
* relevance.

The calculated value is stored in:

```text
importance_score
```

The score is then converted into an easily interpretable category:

```text
importance_bucket
```

Current buckets include:

* LOW
* MEDIUM
* HIGH

These values are intended to help downstream analytics prioritise which videos should be analysed first.

---

# Recommended Daily Checks

At least once per day verify:

✓ Keyword Scheduler is running.

✓ Channel Scheduler is running.

✓ Metadata Enricher Scheduler is running.

✓ PoToken provider is still running.

✓ New rows are appearing in:

* youtube_monitoring_data
* youtube_video_metadata

✓ The pending enrichment count is decreasing.

✓ Errors are not increasing unexpectedly.

✓ Scheduler log files show no repeated failures.

If all of the above checks pass, the pipeline is operating normally.

# Troubleshooting & FAQ

## No new rows in `youtube_monitoring_data`

Check:

* Keyword Scheduler is running.
* Channel Scheduler is running.
* Keywords/channels are correctly configured.
* The logs contain no errors.

---

## No new rows in `youtube_video_metadata`

Check:

* The Keyword Monitor or Channel Monitor completed successfully.
* The video was not already present in the table.
* UPSERT completed without database errors.

---

## Transcript enrichment is not working

Verify:

* The PoToken provider is running.

```bash
docker run --rm -it -p 4416:4416 --name pot-provider brainicism/bgutil-ytdlp-pot-provider
```

Then restart the Metadata Enricher.

---

## Many videos remain in `PENDING`

Run:

```sql
SELECT COUNT(*)
FROM youtube_video_metadata
WHERE transcript_fetch_status IS NULL
   OR video_duration_seconds IS NULL;
```

If the number continues decreasing over time, the enricher is operating normally.

---

## Large number of `ERROR` records

Possible causes:

* Temporary YouTube issues.
* Network interruption.
* PoToken provider stopped.
* Temporary IP blocking.

After resolving the issue, run:

```bash
python youtube/scripts/video_metadata_enricher.py --retry-ip-blocked
```

---

## Scheduler appears stuck

Check:

* Scheduler terminal is still open.
* PostgreSQL is running.
* Internet connection is available.
* `max_instances=1` has not caused a previous long-running job to block the next run.

---

## Performance

Current production performance:

| Component             |                 Current Performance |
| --------------------- | ----------------------------------: |
| Keyword Monitor       |       ~70 keywords every 15 minutes |
| Full keyword coverage |                      ~20–30 minutes |
| Channel Monitor       |                      Every 24 hours |
| Metadata Enricher     | Continuous until backlog is cleared |

Performance will vary depending on:

* Number of new videos.
* Number of comments.
* Network latency.
* YouTube response times.

---

# Future Improvements

Potential future enhancements include:

* Multi-machine/distributed scraping.
* GPU-accelerated transcript summarisation.
* Topic modelling pipeline.
* Stance detection.
* Credibility scoring.
* Bias detection.
* LLM-generated video summaries.
* Dashboard for pipeline monitoring.
* Automatic alerting for failed schedulers.

---

# License

This project is intended for internal research and monitoring purposes.

Ensure that usage complies with YouTube's Terms of Service and all applicable laws and regulations.

---

# Maintainer Notes

This project has been designed as a modular, production-ready YouTube monitoring system.

The architecture intentionally separates:

* Comment collection
* Video metadata
* Transcript enrichment
* Importance scoring

allowing each component to evolve independently while sharing a common PostgreSQL backend.

The system is designed to be fault-tolerant, restartable, and extensible for future analytics such as topic modelling, summarisation, and other NLP pipelines.
