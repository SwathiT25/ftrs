# Post-content cleaning: setup instructions

This installs automatic text-cleaning for the platform post tables (Facebook,
Instagram, LinkedIn, Pinterest, Reddit, Snapchat, Telegram, Twitter,
Twitter profiles, WhatsApp, YouTube comments, YouTube videos) and cleans up
existing data in one run.

## What it does

1. **Installs a cleaning function + trigger on each of the 13 tables.**
   From that point on, every `INSERT`/`UPDATE` on those tables is
   automatically cleaned before it's saved - no pipeline code changes
   needed, and no need to run anything again for new data.
2. **Backfills existing rows** using a tracked watermark (highest `id` /
   `scraped_at` already processed, per table). First run cleans everything
   that already exists; any later run only processes rows added since the
   last run - it will not reprocess the whole table again.

### Cleaning rules applied (to prose/content columns only - not IDs, URLs,
author names, hashtags, or `translated_*` columns)

- Collapse repeated spaces to a single space
- Trim leading/trailing whitespace
- Strip markdown syntax (`**`, `*`, underscore-emphasis pairs, `#`/`##`
  headers) - emojis and pictographs are never touched
- Strip HTML tags, keeping the inner text; `<a href="url">text</a>`
  becomes `text (url)`; HTML entities (`&amp;`, `&#39;`, etc.) are decoded
- Empty string becomes `NULL`
- A leading bullet dash (`-`, `–`, `—`) at the very start of the content is
  removed (e.g. `"- NEW: ..."` -> `"NEW: ..."`); dashes elsewhere in the
  text are left untouched

De-duplication is intentionally **not** included in this script.

### Failure safety

If the cleaning function ever hits an unexpected error on some input, it
does **not** block or fail the insert, and it does **not** lose or corrupt
the content. It falls back to saving the original raw post text exactly as
scraped, unchanged, for that row only. Every other row and every other
column are unaffected.

## Prerequisites

- Python 3, then install dependencies:
  ```
  pip install -r requirements.txt
  ```
- Database credentials with permission to `CREATE FUNCTION`, `CREATE
  TRIGGER`, `CREATE TABLE`, and `UPDATE` on the target database.

## Setup

1. Open `.env` in this folder and replace the values with the production
   database credentials:
   ```
   DST_HOST=
   DST_PORT=
   DST_DB=
   DST_USER=
   DST_PASSWORD=
   ```
2. Run:
   ```
   python run_all.py
   ```
   (To use a differently named env file: `python run_all.py --env-file .env.prod`)

## Before running against production

- **Run during a low-traffic window.** The first run rewrites every
  existing row across all 13 tables (some have 100k+ rows), which is real
  write load on a live database.
- **Take a backup/snapshot first**, if your setup supports it.

## What to expect

The script logs progress to the terminal and also writes the same log to
`logs/run_all_<timestamp>.log` (a new file each run) - table-by-table, with
row counts and timing for both the trigger install step and the backfill
step. On success it prints `All done. <host>:<port>/<db> is fully cleaned
and future-proofed.` at the end.

If anything fails partway, the backfill step rolls back entirely (nothing
partially applied); re-running the script afterward is safe.

## Files

- `auto_clean_triggers.sql` - the cleaning function + trigger definitions
- `run_all.py` - installs the triggers, then runs the watermark-based backfill
- `requirements.txt` - Python dependencies (`pip install -r requirements.txt`)
- `.env` - database credentials (edit before running; not meant to be shared/committed)
