# Snapchat pipeline: status and logging changes (2026-10-13)

## Why

Run id 202 (2026-10-13, `snapchat_keyword_monitor`) inserted 143 rows but was
marked `FAILED` on the dashboard, and an alert email went out. The log looked
like it was all INFO.

Cause: one of ~144 Spotlight pages had an empty `<title>` tag.
`soup.title.string` is `None` for an empty tag, so `.strip()` raised
`AttributeError` (`snap_extractor.py`, `scrape_spotlight_page`).
`process_spotlight_url` caught it and skipped that one URL, but every handled
per-page exception counts toward `error_count`, and the end-of-run check was
`error_count > 0` -> `FAILED`. The traceback was one ERROR block among ~7,000
INFO lines, and nothing said which URL failed.

## Changes

### 1. Empty `<title>` crash (`collectors/snap_extractor.py`)

`soup.title.string.strip()` -> `(soup.title.string or "").strip()`.
A page with an empty or missing title now gets `title = ""` and is saved like
any other page.

### 2. Status rules (`collectors/snap_search_scraper.py`, end of `run`)

Evaluated in this order:

| Condition | Status |
|---|---|
| Explore failed to open for **more than 5 keywords in a row** | `FAILED` |
| `error_count > 0` and `rows_inserted == 0` | `FAILED` |
| `error_count > 0` and `rows_inserted > 0` | `PARTIAL_SUCCESS` |
| `warning_count > 0` | `PARTIAL_SUCCESS` (unchanged) |
| otherwise | `SUCCESS` (unchanged) |

- An unhandled exception in the run (e.g. batch insert failure) still goes
  through the outer `except` and ends as `FAILED` (unchanged).
- The consecutive-failure check counts a keyword as a failure when the
  `"Failed to open Snapchat Explore"` count in `error_summary` goes up while
  that keyword is processed. A successful open resets the streak. The limit is
  the constant `MAX_CONSECUTIVE_OPEN_FAILURES = 5` at the top of the file.
- The scraper does not stop early on the streak. It finishes the remaining
  keywords, then marks the run `FAILED`.
- Known edge: a run whose collected rows are all duplicates (0 inserted) with
  an error still shows `FAILED`, because the rule uses `rows_inserted`.

### 3. Log clarity

- A skipped page now logs `Failed to process Spotlight URL: <url>` at ERROR
  level (`process_spotlight_url`).
- The run ends with one summary line:
  - ERROR `Run marked FAILED: ...` (with the error summary, or the
    consecutive-open-failure count)
  - WARNING `Run marked PARTIAL_SUCCESS: N error(s) skipped, X rows inserted. Errors: {...}`
- These use `PIPELINE_LOGGER.logger` directly, so `error_count`,
  `warning_count` and the DB summary columns are not affected.
- `status_message` for a partial run is now
  `Processed 25 keywords; X rows inserted, N error(s) skipped.`
  Nothing in `backend/`, `frontend/` or `main.py` parses this text.

## Deploy notes

- Only the two scraper files changed. No frontend/backend redeploy needed: the
  dashboard and alert service just read `snapchat_pipeline_runs`.
- No restart needed. `main.py` and `run_pipeline.py` start the scraper as a
  fresh subprocess each run, so the next run uses the new code. A run already
  in progress keeps the old logic.
- Old rows (including run 202) were not modified.
- Both files keep CRLF line endings.

## Alert emails

The backend alerts on any status other than `SUCCESS` / `RUNNING`, so
`PARTIAL_SUCCESS` still sends an email. Changing that is a backend change
(`backend/services/notification_service.py`, `get_pipeline_failures`) and would
need a backend redeploy.
