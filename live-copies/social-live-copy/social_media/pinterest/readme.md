# Pinterest Daily Monitoring Scraper

## Overview

This project monitors Pinterest search results for a configurable set of keywords and stores newly discovered Pins in PostgreSQL.

The scraper is designed for long-running scheduled execution and includes:

* Pinterest keyword search monitoring
* Pin metadata extraction
* Relay payload extraction
* Comment extraction
* Duplicate detection
* Avatar/session management
* Scheduler support
* Alerting and logging
* Automatic recovery from stale browser sessions

The scraper runs every 15 minutes and processes a rotating batch of keywords.

---

# Project Structure

```text
pinterest_daily_scraper_v2.py     Main scraper
pinterest_scheduler.py            APScheduler wrapper
avatar_manager.py                 Avatar lifecycle management
alert_manager.py                  Email alerting
db_config.py                      PostgreSQL connection
avatars.json                      Avatar configuration
config/keywords.json              Search keywords
profiles/                         Browser profile directories
logs/                             Runtime logs and screenshots
```

---

# High Level Workflow

```text
keywords.json
      ↓
Pinterest Search
      ↓
Collect Pin URLs
      ↓
Open Pin
      ↓
Relay Metadata Extraction
      ↓
Comments Extraction
      ↓
Date Filtering
      ↓
Duplicate Check
      ↓
PostgreSQL Insert
```

---

# Key Features

## Relay Metadata Extraction

The scraper extracts metadata directly from Pinterest Relay payloads.

Information extracted:

* Title
* Description
* Creator Name
* Creator Username
* Published Date
* Media URLs
* Rich Metadata

Relay extraction is preferred over HTML scraping whenever available because it is significantly more reliable.

---

## Comment Extraction

Comments are extracted using:

```text
UnifiedCommentsResource/get
```

Comment count is stored using:

```python
max(
    len(comments),
    pinterest_comment_count
)
```

This ensures that:

* Actual comment text is preserved
* Total Pinterest comment count is not lost

---

## Duplicate Detection

Before scraping a pin:

```sql
SELECT 1
FROM pinterest_posts
WHERE pin_url = ?
OR pin_id = ?
```

Duplicates are skipped before extraction.

An additional DB-level protection exists:

```sql
ON CONFLICT (pin_id) DO NOTHING
```

---

## Old Pin Filtering

Environment Variable:

```env
PINTEREST_MAX_PIN_AGE_DAYS=2
```

Example:

If a pin is older than 2 days:

```text
Skipping old pin: old_pin_14_days
```

It will not be inserted into the database.

---

# Avatar System

## Why Avatars Exist

Pinterest can:

* Rate limit requests
* Show login overlays
* Trigger anti-bot challenges

Instead of using a fresh browser every run, the scraper uses persistent browser profiles ("avatars").

Each avatar maintains:

* Cookies
* Session state
* Pinterest login state
* Browser storage

---

## Avatar File

File:

```text
avatars.json
```

Example:

```json
{
  "avatar_id": "pinterest_001",
  "platform": "pinterest",
  "profile_path": "profiles/pinterest_001",
  "status": "active"
}
```

---

## Avatar Statuses

### active

Avatar is available.

### in_use

Avatar currently being used by a scraper process.

### cooling_down

Temporary failure occurred.

Avatar unavailable until cooldown expires.

### blocked_or_challenge

Pinterest presented:

* CAPTCHA
* Access denied
* Human verification

Manual investigation required.

### needs_login

Pinterest session expired.

User must manually log into Pinterest using that profile.

---

# Important Operational Note

## Ctrl+C Can Leave Avatars Stuck

If the scraper is terminated using:

```text
Ctrl + C
```

before cleanup finishes, an avatar may remain:

```json
"status": "in_use"
```

If both avatars become stuck as:

```json
"status": "in_use"
```

future runs will fail with:

```text
No active Pinterest avatar available
```

or

```text
no_active_avatar
```

---

## Manual Recovery Procedure

Open:

```text
avatars.json
```

For affected avatars change:

```json
{
  "status": "in_use",
  "cooldown_until": "...",
  "failure_reason": "...",
  "last_selected_at": "..."
}
```

to:

```json
{
  "status": "active",
  "cooldown_until": null,
  "failure_reason": null,
  "last_selected_at": null
}
```

Example:

```json
{
  "avatar_id": "pinterest_001",
  "status": "active",
  "cooldown_until": null,
  "failure_reason": null,
  "last_selected_at": null
}
```

Save the file and rerun the scraper.

---

# Automatic Recovery

The avatar manager automatically releases stale avatars.

Current setting:

```python
STALE_IN_USE_MINUTES = 15
```

If an avatar remains:

```text
in_use
```

for longer than 15 minutes it will usually be released automatically on the next run.

Manual recovery is only needed if this process fails.

---

# Scheduler

File:

```text
pinterest_scheduler.py
```

Runs:

```text
Every 15 minutes
```

Configuration:

```python
minutes=15
max_instances=1
coalesce=True
```

Features:

* Prevents overlapping runs
* Timeout protection
* Avatar recovery on timeout

Run:

```bash
python pinterest_scheduler.py
```

---

# Alerts

Supported alerts:

* DB connection failures
* No active avatars
* Pinterest challenges
* Scheduler failures
* Network failures
* Timeouts

Alerts are controlled using environment variables.

---

# Database

## Table

```sql
pinterest_posts
```

## Main Columns

| Column           | Description           |
| ---------------- | --------------------- |
| platform         | pinterest             |
| keyword          | search keyword        |
| search_url       | search URL            |
| pin_url          | Pinterest pin URL     |
| pin_id           | unique pin ID         |
| title            | extracted title       |
| description      | extracted description |
| hashtags         | extracted hashtags    |
| comment_text     | collected comments    |
| comment_count    | total comment count   |
| creator_name     | creator display name  |
| creator_username | creator username      |
| media_url        | image/video URL       |
| external_link    | outbound website      |
| published_date   | pin publish date      |
| scraped_at       | scraper timestamp     |

---

# Environment Variables

```env
PINTEREST_MAX_PINS_PER_KEYWORD=3
PINTEREST_MAX_PIN_AGE_DAYS=2
PINTEREST_SCROLL_COUNT=2

PINTEREST_KEYWORDS_PER_RUN=8

PIN_SLEEP_MIN=0.5
PIN_SLEEP_MAX=1.5

SEARCH_RETRY_COUNT=2

PINTEREST_KEYWORD_TIMEOUT_SECONDS=120

PINTEREST_DB_HOST=localhost
PINTEREST_DB_PORT=5432
PINTEREST_DB_NAME=Pinterest
PINTEREST_DB_USER=postgres
PINTEREST_DB_PASSWORD=xxxx
```

---

# Running Manually

Run one scraper cycle:

```bash
python pinterest_daily_scraper_v2.py
```

Run scheduler:

```bash
python pinterest_scheduler.py
```

---

# Logs

Important logs:

```text
logs/avatar_events.log
logs/screenshots/
```

Useful indicators:

```text
Inserted good row into DB.
Duplicate skipped by DB.
Skipping old pin.
Comment extraction failed.
blocked_or_challenge
keyword_timeout
```

---

# Known Limitations

1. Pinterest may return very old content for some keywords.

2. Comment extraction is dependent on Pinterest internal APIs and may occasionally timeout.

3. Login overlays can appear intermittently.

4. Pinterest search quality varies by keyword and geography.

5. VPN usage may reduce search quality or cause zero-result pages.

---

# Troubleshooting

## No Pins Found

Check:

* VPN disabled
* Avatar logged in
* Pinterest search page loads normally

---

## No Active Avatar

Check:

```text
avatars.json
```

Ensure at least one avatar is:

```json
"status": "active"
```

---


# Current Status

Production Ready

Features validated:

* Search collection
* Relay extraction
* Creator extraction
* Published date extraction
* Comment extraction
* Duplicate handling
* Avatar management
* Scheduler execution
* PostgreSQL insertion
* Alerting

```
```
