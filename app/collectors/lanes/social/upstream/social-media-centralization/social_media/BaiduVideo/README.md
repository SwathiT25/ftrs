# Baidu Video Scraper (Haokan + Baidu video tab)

Keyword monitor built on Playwright. For every keyword in `keywords/*.json` it searches
**Haokan** (and optionally the **Baidu video tab**), keeps only videos published in the last
24 hours, and stores them in Postgres (`baidu_video_posts`) with a per-run audit row in
`baidu_video_pipeline_run`. It replaces the earlier Apify-based collector; **the database
tables, columns, exit codes and scheduler are unchanged**, so anything reading those tables
(backend routes, frontend pages) keeps working.

## Setup

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium
copy .env.example .env        # then fill in DB_PASSWORD
python create_tables.py       # fresh DB;  `--migrate` for an existing one (idempotent)
```

`.env` holds only the `DB_*` values (never commit it). Tables are unchanged from schema v2, so an
existing database needs no migration.

## Running

```powershell
python src/baidu_video_data.py --dry-run                      # list keywords, touch nothing
python src/baidu_video_data.py --lang zh --max-queries 5 --headed --debug   # first try / solve a captcha
python src/baidu_video_data.py                                # full run (all keywords, 3 headless workers)
python src/baidu_video_scheduler.py                           # every 6 hours, logs/baidu_video_scheduler.log
python -m pytest
```

Options: `--lang zh|en|both`, `--group TEXT`, `--max-queries N`, `--workers N`,
`--sources haokan,baidu`, `--hours H`, `--keep-unknown`, `--headed`, `--debug`, `--dry-run`.
Defaults live in `config/config.json` (`BAIDU_VIDEO` block).

Exit codes: `0` success - `1` failed - `3` partial (a worker was stopped by Baidu captchas or
crashed, keywords were not fully searched, or rows failed to store). The DB row is `partial_success`.

## What a run does

1. Loads keywords (Chinese first). The group name becomes the video's `category`.
2. N workers (one persistent Chromium each) search every keyword. Per result the publish time is read
   from the page's own JSON and the card text, **only** from the `发布时间：` line (or a line that is
   entirely a time such as `5分钟前`), by the anchored parser in `utils/date_parser.py`.
   Older than `RECENCY_WINDOW_HOURS`, or no readable time (policy `drop`), means it is discarded.
3. Kept videos are spooled to `data/pending/<run_id>_w<k>.jsonl`. After the crawl the main process merges
   them (same video from several keywords becomes one row with all `keywords_matched`), drops same-title
   reposts, drops URLs already in Postgres, upserts the rest, archives what the DB accepted to
   `data/baidu_video_posts.jsonl`, and queues rejected rows in `data/db_failed.jsonl` (retried next run).
   A spool left behind by a crashed run is picked up by the next run.

Run counters in `baidu_video_pipeline_run`: `items_loaded/processed` = keywords in/finished,
`rows_collected` = videos found, `rows_filtered` = stale or undated, `duplicates_skipped` = already
stored or reposts, `rows_inserted` = new videos, `api_limit_hit` = a worker was stopped by captchas.

## Captchas

If Baidu shows a verification page, run once with `--workers 1 --headed` and solve it; the cookie
is kept in `data/browser_profile/`. Headless workers stop after `MAX_CONSECUTIVE_CAPTCHAS` in a row
and the run is reported `partial`. If a source suddenly returns 0 results, Baidu changed its markup:
run with `--debug`, open `debug/`, and adjust `JS_HAOKAN` / `JS_BAIDU` in `scraper/browser.py`.

## Layout

```
src/baidu_video_data.py        runner (workers, spool, DB, audit row)
src/baidu_video_scheduler.py   APScheduler wrapper (6 h)
scraper/                       settings, keywords, parsing (JSON + card text), posts (filter/dedupe), browser
utils/                         db, db_insert (upsert), run logger, date_parser, common, storage, logging
keywords/*.json                keyword groups (add more files in the same format)
sql/ + create_tables.py        schema (single source of truth)
tests/                         unit tests; DB tests need TEST_DATABASE_URL (scratch DB only)
```

Be polite to Baidu: keep `DELAY_RANGE` and respect its terms of service.
