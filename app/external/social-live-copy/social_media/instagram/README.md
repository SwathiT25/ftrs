# Instagram Pipeline — Update Notes

This document describes what changed in this folder: the restructure, the config
files, the scraper scripts, and the new database logging. It also lists what
needs to be set up on the **new DB** (this folder currently points at a local
Postgres instance for development — see [Database Setup](#database-setup) to
switch it over).

## 1. Folder restructure

The Instagram pipeline moved from a flat layout into a structured one:

```
instagram/
├── .env                          # DB connection config (see below)
├── config/
│   ├── hashtags.json             # monitored hashtags
│   └── profiles.json             # monitored profiles
├── data/
│   ├── output/                   # scraped JSON output
│   ├── sessions/                 # saved login session
│   └── states/                   # scraper resume/checkpoint state
├── debug_screens/                # debug screenshots on scrape failures
├── logs/
│   ├── instagram_audit.log       # hashtag scraper log
│   └── profile_audit.log         # profile scraper log
├── src/
│   ├── instagram.py              # hashtag scraper (main entry point)
│   ├── monitor_profiles.py       # profile scraper (main entry point)
│   ├── monitor_scheduler.py
│   ├── save_session.py
│   └── scheduler.py
└── utils/
    └── InstagramPipelineRunLogger.py   # new — see below
```

The old flat-layout files (`instagram.py`, `config.json`, `session.json`,
`generate_session.py` at the folder root) have been removed and replaced by the
structure above.

## 2. Config files

`config/hashtags.json` and `config/profiles.json` replace the old single
`config.json`. Both are simple, flat lists — no nested schema:

```json
// hashtags.json
{
    "hashtags": [
        { "id": 144, "keyword": "76GA", "enabled": true }
    ],
    "OUTPUT_FILE1": "instagram_posts.json",
    "MAX_POSTS1": 30
}
```

```json
// profiles.json
{
    "profiles": [
        { "id": 1, "profile": "randcorporation", "enabled": true }
    ],
    "OUTPUT_FILE2": "profile_posts.json",
    "MAX_POSTS2": 30
}
```

Currently: 269 hashtags, 37 profiles configured.

## 3. Scraper scripts updated for the new schema

`src/instagram.py` (hashtag scraper) and `src/monitor_profiles.py` (profile
scraper) were updated to read from the new `config/hashtags.json` /
`config/profiles.json` files and write output in the current flat post schema
(`shortcode`, `username`, `is_verified`, `created_time`, `post_url`, `caption`,
`comments_data`, etc.) to `data/output/`.

## 4. New: `InstagramPipelineRunLogger.py`

A new module, `utils/InstagramPipelineRunLogger.py`, was added and wired into
both `src/instagram.py` and `src/monitor_profiles.py` alongside their existing
audit logging. It records one row per scraper run into a new Postgres table,
**`instagram_pipeline_run`**:

- `start()` inserts a `running` row when a run begins.
- `finish_success()` / `finish_partial_success()` / `finish_failed()` updates
  that same row with final counts once the run ends.
- All database writes are best-effort — if the DB is unreachable, the failure
  is printed and the scrape continues unaffected.

This gives the dashboard backend real pipeline-run history and health data
for Instagram (items loaded/processed, posts collected/inserted, duplicates
skipped, comments/replies scraped, errors) — the same kind of data YouTube
and LinkedIn already track for their own pipelines.

## 5. Database setup

### Create the table

Run this on whichever Postgres database this pipeline should log to:

```sql
CREATE TABLE instagram_pipeline_run (
    id                  BIGSERIAL PRIMARY KEY,
    run_id              UUID NOT NULL,
    pipeline_name       VARCHAR(100) NOT NULL,
    started_at          TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    finished_at         TIMESTAMP WITHOUT TIME ZONE,
    duration_seconds    INTEGER,
    status              VARCHAR(20) NOT NULL DEFAULT 'running'
                            CHECK (status IN ('running', 'success', 'partial_success', 'failed')),
    item_type           VARCHAR(30) NOT NULL
                            CHECK (item_type IN ('HASHTAG', 'PROFILE')),
    items_loaded        INTEGER DEFAULT 0,
    items_processed     INTEGER DEFAULT 0,
    rows_collected      INTEGER DEFAULT 0,
    rows_inserted       INTEGER DEFAULT 0,
    duplicates_skipped  INTEGER DEFAULT 0,
    comments_scraped    INTEGER DEFAULT 0,
    replies_scraped     INTEGER DEFAULT 0,
    warnings            INTEGER DEFAULT 0,
    warning_summary     JSONB,
    errors              INTEGER DEFAULT 0,
    error_summary       JSONB,
    status_message      TEXT,
    created_at          TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_instagram_pipeline_run_run_id UNIQUE (run_id)
);
```

### Point this folder's `.env` at that database

`utils/InstagramPipelineRunLogger.py` reads its connection details from
`instagram/.env` (this folder — separate from the shared root `.env`). It
currently points at a **local** Postgres instance used for development:

```
INSTAGRAM_DB_HOST=localhost
INSTAGRAM_DB_PORT=5432
INSTAGRAM_DB_NAME=postgres
INSTAGRAM_DB_USER=postgres
INSTAGRAM_DB_PASSWORD=******
```

To switch to the new database, update these five values to the new DB's
host, port, database name, user, and password. Nothing else needs to
change — the connection URL is built from these variables at runtime, and
the password is URL-encoded automatically so special characters (`@`, `:`,
etc.) are handled safely.

Also update the equivalent `INSTAGRAM_DB_*` values used by the backend
services (`backend/services/instagram_service.py` and
`backend/services/instagram_statistics_service.py`), which read from this
same `.env` file to serve the dashboard's Instagram Overview, Pipelines, and
Statistics pages.
