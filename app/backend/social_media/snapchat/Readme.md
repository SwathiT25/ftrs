# Snapchat Monitoring Pipeline

## Overview

This project monitors Snapchat Spotlight content based on a configurable keyword list.

The pipeline consists of two independent stages:

### Stage 1 - Search Collection

Searches Snapchat Explore using configured keywords and collects Spotlight URLs.

Output table:

```text
snap_search_results
```

### Stage 2 - Metadata Extraction

Processes collected Spotlight URLs and extracts metadata such as:

* Title
* Caption
* Language
* Hashtags
* Likes
* Comments
* Shares
* Posted Date

Output table:

```text
snap_spotlight_metadata
```

---

# Architecture

```text
keywords.txt
      |
      v
snap_search_scraper.py
      |
      v
snap_search_results
      |
      v
snap_spotlight_extractor.py
      |
      v
snap_spotlight_metadata
```

---

# Features

* Persistent browser profiles
* Avatar failover system
* Avatar cooldown management
* Stale avatar recovery
* Scheduler overlap protection
* Scheduler timeout protection
* Email alerting
* Keyword batching
* PostgreSQL storage
* Metadata extraction pipeline

---

# Project Structure

```text
snapchat_pipeline/

├── collectors/
│   ├── snap_search_scraper.py
│   └── snap_spotlight_extractor.py
│
├── config/
│   ├── db.py
│   └── keywords.txt
│
├── profiles/
│   ├── snapchat_001/
│   └── snapchat_002/
│
├── logs/
│
├── state/
│   └── search_batch_state.json
│
├── avatars.json
│
├── alert_manager.py
├── avatar_manager.py
│
├── run_pipeline.py
├── run_metadata_scheduler.py
│
├── setup_database.py
│
└── .env
```

---

# Requirements

## Python

Recommended:

```text
Python 3.11+
```

---

## PostgreSQL

Recommended:

```text
PostgreSQL 15+
```

---

# Installation

Create virtual environment:

```bash
python -m venv venv
```

Activate:

Windows:

```bash
venv\Scripts\activate
```

Install dependencies:

```bash
pip install -r requirements.txt
```

Install Playwright browser:

```bash
playwright install chromium
```

---

# Environment Variables

Create:

```text
.env
```

Example:

```env
DB_HOST=localhost
DB_PORT=5432
DB_NAME=Snapchat
DB_USER=postgres
DB_PASSWORD=password

ALERT_EMAIL_ENABLED=true

SMTP_HOST=smtp.gmail.com
SMTP_PORT=587

SMTP_USER=your_email@gmail.com
SMTP_PASSWORD=your_app_password

ALERT_FROM_EMAIL=your_email@gmail.com
ALERT_TO_EMAIL=your_email@gmail.com

ALERT_COOLDOWN_MINUTES=30
```

---

# Database Setup

Run:

```bash
python setup_database.py
```

Creates:

```text
snap_search_results

snap_spotlight_metadata
```

---

# Avatar Setup

Create browser profile folders:

```text
profiles/

profiles/snapchat_001
profiles/snapchat_002
```

Create:

```text
avatars.json
```

Example:

```json
{
  "avatars": [
    {
      "avatar_id": "snapchat_001",
      "platform": "snapchat",
      "profile_path": "profiles/snapchat_001",
      "proxy": null,
      "status": "active",
      "cooldown_until": null,
      "failure_reason": null,
      "last_success_at": null,
      "last_failed_at": null,
      "last_selected_at": null
    }
  ]
}
```

---

# Creating Browser Profiles

Launch Playwright using:

```python
from playwright.sync_api import sync_playwright

with sync_playwright() as p:

    context = p.chromium.launch_persistent_context(
        user_data_dir="profiles/snapchat_001",
        headless=False
    )

    page = context.new_page()

    page.goto(
        "https://www.snapchat.com"
    )

    input("Press Enter after login")

    context.close()
```

Login manually.

Profile session will be reused by the scraper.

---

# Keywords

Keywords are stored in:

```text
config/keywords.txt
```

Example:

```text
border tension
terror attack india
security alert
defence news
```

---

# Keyword Batching

The scraper processes:

```text
8 keywords per run
```

Current batch state is stored in:

```text
state/search_batch_state.json
```

Example:

```json
{
  "current_batch": 3
}
```

Adding more keywords requires no code changes.

The pipeline automatically adjusts batch counts.

---

# Running Search Collection

Manual run:

```bash
python -m collectors.snap_search_scraper
```

Scheduler:

```bash
python run_pipeline.py
```

Runs every:

```text
30 minutes
```

---

# Running Metadata Extraction

Manual run:

```bash
python -m collectors.snap_spotlight_extractor
```

Scheduler:

```bash
python run_metadata_scheduler.py
```

Runs every:

```text
30 minutes
```

---

# Avatar Selection Logic

Avatars are NOT round-robin.

Behavior:

```text
snapchat_001

use forever

unless unavailable

then

snapchat_002
```

Examples of unavailable:

* Login required
* Captcha
* Rate limit
* Cooldown

---

# Avatar Recovery

If an avatar becomes stuck:

```text
status = in_use
```

for more than:

```text
45 minutes
```

it is automatically released.

Event:

```text
stale_in_use_released
```

---

# Alerts

Supported alerts:

```text
database_error
browser_crash
network_error
timeout
job_failed
scheduler_overlap
scheduler_missed
no_active_avatar
```

Alerts are sent via email.

---

# Logs

Avatar events:

```text
logs/avatar_events.log
```

Alert state:

```text
logs/alert_state.json
```

---

# Common Commands

Create tables:

```bash
python setup_database.py
```

Run search scraper:

```bash
python -m collectors.snap_search_scraper
```

Run metadata extractor:

```bash
python -m collectors.snap_spotlight_extractor
```

Run search scheduler:

```bash
python run_pipeline.py
```

Run metadata scheduler:

```bash
python run_metadata_scheduler.py
```

---

# Output Tables

## snap_search_results

Stores discovered Spotlight URLs.

Primary fields:

```text
spotlight_url
search_term
crawler_run_id
collected_at_utc
```

---

## snap_spotlight_metadata

Final curated dataset.

Primary key:

```text
id
```

Unique key:

```text
spotlight_url
```

Contains:

```text
title
caption
language
creator
posted_at
hashtags
view_count
likes
comments
shares
scraped_at_utc
```
