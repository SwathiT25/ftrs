# Weibo Bulk Scraper

Bulk-scrapes Weibo (Sina Weibo) posts by keyword using the [Weibo Scraper](https://apify.com/sian.agency/weibo-scraper)
Apify actor's "Search Weibo" operation, driven by a list of keywords in
the `monitor_targets` database table. All results across all keywords are
appended into a single deduplicated `output/output.jsonl`.

See [plan.md](plan.md) for the full design rationale and decisions.

## Setup

### 1. Create and activate a virtual environment

Windows (PowerShell):
```powershell
python -m venv venv
venv\Scripts\Activate.ps1
```

Windows (cmd.exe):
```cmd
python -m venv venv
venv\Scripts\activate.bat
```

macOS/Linux:
```bash
python3 -m venv venv
source venv/bin/activate
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure your Apify API token and database connection

Copy `.env.example` to `.env` and fill in your token and DB credentials:

```bash
cp .env.example .env
```

```
APIFY_API_TOKEN=your_apify_api_token_here
MAX_PAGES=5
BATCH_SIZE=0
SCHEDULE_INTERVAL_MINUTES=30
DB_NAME=your_db_name_here
DB_USER=your_db_user_here
DB_PASSWORD=your_db_password_here
DB_HOST=your_db_host_here
DB_PORT=5432
```

- `APIFY_API_TOKEN` — found in the Apify Console under Settings → Integrations.
- `MAX_PAGES` — how many result pages to fetch per keyword per run (~14 posts/page).
  Applies globally to every keyword. Must be between **1 and 50** (the actor's own
  documented range) — anything outside that fails startup with a clear error
  rather than being sent to the actor.
- `BATCH_SIZE` — how many keywords to process per run. `0` runs every enabled
  keyword in one go; a positive number processes that many per run, rotating
  through the list across runs. See **Batch mode** below.
- `SCHEDULE_INTERVAL_MINUTES` — only used by `src/scheduler.py` (see
  **Scheduling** below); how often it triggers a run.
- `DB_NAME` / `DB_USER` / `DB_PASSWORD` / `DB_HOST` / `DB_PORT` — Postgres
  connection used to read keywords from the `monitor_targets` table. See
  **Configuring keywords** below.

`.env` is gitignored and never committed.

## Configuring keywords

Keywords are read from the `monitor_targets` database table (`platform =
'weibo'`, `target_type = 'keyword'`) — a table shared with other platforms
(e.g. `twitter`, `chirpwire`) on the same database. Edit keywords by
updating rows in that table directly:

- `value` — the Weibo search query (Chinese, English, or mixed). Maps to
  `keyword` everywhere else in this document.
- `enabled` — a real boolean column; controls whether this row runs in a
  full batch (`python main.py` with no flags). Disabled rows are skipped
  in full batch runs.
- `id` — the table's own auto-incrementing primary key. Used with
  `--keyword` for single-keyword test runs, and as the resume point for
  batch mode (see below).
- `sort_order` — determines run order (`ORDER BY sort_order`).
- `extra` (jsonb) — optional per-keyword date range override, as
  `{"startDate": "2025-01-01", "endDate": "2025-06-30"}`. If either key is
  absent, that side falls back to the default date range described below.
  Both are validated at load time, the same as before — an invalid format
  (or a real calendar impossibility like `2025-02-30`), or a `startDate`
  after `endDate`, fails loading with a clear error rather than being
  silently passed through to the actor.

`config/keywords.json` still exists as the one-time import source
(`scripts/import_keywords_to_db.py`, see below) and as a backup, but the
app no longer reads it at runtime.

### One-time import into the database

`scripts/import_keywords_to_db.py` reads `config/keywords.json` and
inserts matching rows into `monitor_targets`. It's not part of the
runtime app — run it manually, once:

```bash
python scripts/import_keywords_to_db.py            # dry run: prints what would be inserted, writes nothing
python scripts/import_keywords_to_db.py --execute   # actually inserts
```

It's idempotent (relies on the table's existing unique constraint on
`(platform, target_type, value, group_name)` and skips anything already
present via `ON CONFLICT DO NOTHING`), so running it more than once is
safe. It does **not** try to preserve `keywords.json`'s own numeric ids —
the table assigns its own via its id sequence, shared with every other
platform's rows. If a `batch_state.json` cursor from before this
migration still exists, delete it after switching over — its id refers
to the old JSON-based numbering and won't correspond to anything in the
new DB-assigned ids.

## Default date range

Unless a keyword sets its own `startDate`/`endDate`, every search run
defaults to **yesterday through today, in China Standard Time** — a
day-granularity approximation of "posts from the last 24 hours." This is
computed fresh on every run (e.g. if today is 2026-09-17, `startDay` is
2026-09-16 and `endDay` is 2026-09-17), not a fixed date stored anywhere.

This is deliberately a superset of the true last 24 hours rather than an
exact match: the actor only supports whole-day filtering (no hour/minute),
so covering all of "yesterday" plus all of "today so far" guarantees nothing
recent is missed, at the cost of sometimes including a few extra hours from
early yesterday. China Standard Time is used because that's the timezone
Weibo's own post timestamps are in, confirmed from real scraped data,
regardless of what timezone the machine running this script is in.

Narrowing the date range this way also reduces cost: the actor bills per
post actually extracted, so restricting the search window means fewer old,
irrelevant posts get extracted and billed for in the first place — see
[plan.md](plan.md) for the full reasoning. `MAX_PAGES` still matters on top
of this: it caps how many of the posts *within* that (now narrower) window
get fetched, so a busy keyword with many posts in the last day can still be
truncated if `MAX_PAGES` is too low.

## Running

Run all enabled keywords:

```bash
python main.py
```

Test a single keyword by `id` or exact `keyword` text — this ignores `enabled`
**and** batch mode entirely, so you can try out a keyword without disturbing
anything:

```bash
python main.py --keyword 1
python main.py --keyword "中国战斗机演习"
```

Keywords are processed sequentially, one actor run at a time.

## Batch mode

If `BATCH_SIZE=0` (the default), every `python main.py` run processes all
enabled keywords — nothing else in this section applies.

If `BATCH_SIZE` is set to a positive number, each run instead processes only
that many keywords, picking up where the *previous* run left off — e.g. with
`BATCH_SIZE=10` and keyword ids 1–174, run 1 covers ids 1–10, run 2 covers
11–20, and so on. Once the end of the (enabled) list is reached, the next run
wraps back around to the beginning. This is meant to be combined with a
scheduler (e.g. Windows Task Scheduler) running `python main.py` on an
interval, so the full keyword list gets cycled through gradually rather than
all at once — see [plan.md](plan.md) for why running everything on a short
interval isn't practical (both in time and in Apify billing).

**How it resumes across runs**: a small file, `output/batch_state.json`
(gitignored, created automatically), stores the `id` of the last keyword
processed:
```json
{"last_processed_id": 20}
```
The next run finds that `id` in the current enabled-keyword list and starts
right after it. This is anchored to the keyword's `id`, not its position in
the table, so editing `monitor_targets` between runs (adding, removing,
reordering, or toggling `enabled` on rows) doesn't throw off the
rotation — if `last_processed_id` no longer matches anything (e.g. that
keyword was removed or disabled), the cycle just restarts from the beginning
rather than guessing.

The cursor advances after a batch regardless of whether individual keywords
in it succeeded or failed, so one persistently-failing keyword doesn't get
retried every single run forever — it comes back around on the next full
cycle like everything else. `--keyword` runs never read or write this file.

To reset the rotation back to the start, delete `output/batch_state.json`.

## Scheduling

`src/scheduler.py` runs the scraper repeatedly on a fixed interval, using
[APScheduler](https://apscheduler.readthedocs.io/), instead of relying on an
external OS-level scheduler. It lives in `src/` alongside the modules it
depends on and uses the same relative-import style, so run it as a module
(from the project root) rather than as a standalone script:

```bash
python -m src.scheduler
```

It fires one run immediately on startup, then every `SCHEDULE_INTERVAL_MINUTES`
after that, forever, until stopped with Ctrl+C. Each triggered run is a
normal call into the same logic as `python main.py` — same config loading,
same `logs/scraper.log` entries, same batch cursor behavior.

**This is a long-running process** — unlike Task Scheduler or cron, nothing
else keeps it running. If the terminal is closed, the process is killed, or
the machine restarts, scheduling stops until it's started again manually.
There's no supervision or auto-restart built in.

**What can change without restarting it, and what can't:**
- `BATCH_SIZE` and `MAX_PAGES` in `.env` take effect on the **next** scheduled
  run automatically — no restart needed.
- `SCHEDULE_INTERVAL_MINUTES` only takes effect if you **restart**
  `src/scheduler.py` — APScheduler doesn't re-read it on the fly, since the
  timer is set up once when the job is registered at startup.

**Overlap safety**: if one run is still going when the next interval hits
(e.g. `BATCH_SIZE=0` with a large keyword list can take well over an hour —
see [plan.md](plan.md)), that tick is skipped rather than starting a second
run concurrently. This is enforced two ways: APScheduler's own
`max_instances=1` for the scheduler's own ticks, and a process-wide lock
(`output/scraper.lock`) in `main()` itself that also protects against a
*different* process overlapping — e.g. a manual `python main.py` run started
while a scheduled run is in progress, or two scheduler processes started by
mistake. Whichever invocation loses the race exits immediately with a clear
"another instance is already running" message rather than corrupting
`output.jsonl`/`batch_state.json` by writing to them at the same time. Pick a
`BATCH_SIZE` that comfortably finishes within your interval so ticks aren't
being skipped.

**A run that fails to even start (e.g. a missing token, bad `.env` value) will
not crash the scheduler** — `main()`'s `sys.exit(1)` on startup errors is
caught inside `src/scheduler.py`'s job wrapper and logged, and the scheduler
continues to the next scheduled run regardless. The failure itself is still
recorded normally in `logs/scraper.log` (an `[EXECUTION] ... aborted` entry).

## Output

Results accumulate in `output/output.jsonl` (one scraped post per line, as
returned by the actor). The file is:

- **Append-only** — every run adds new lines; it's never overwritten or
  truncated. Safe to re-run at any time (e.g. on a schedule) to pick up new
  posts for the same keywords.
- **Deduplicated** — before writing, each post's `weiboId` is checked against
  every `weiboId` already present in the file (loaded into memory at startup),
  across *all* keywords. A post that matches more than one keyword is only
  written once.
- **Validated** — a row is only written if it's a JSON object with an ID
  (`weiboId` or `id`), a `postedAt`, and non-empty `text`. Anything else
  (a malformed or incomplete row) is rejected — logged with the specific
  reason, counted, and skipped, rather than being written as-is or crashing
  the rest of that keyword's results.

`output/run_summary.jsonl` holds one JSON object per invocation — a
structured, machine-readable summary (not meant for human reading the way
`logs/scraper.log` is), in the same schema used by other pipelines on this
system (e.g. `chirpwire`), for a shared monitoring/dashboard tool to read
across all of them. The same record is also inserted into the shared
`weibo_pipeline_runs` DB table (matching `chirpwire_pipeline_runs`'s exact
schema) — both writes happen from the same underlying values, every
invocation, so the file and the table never drift apart. The DB write is
best-effort: if it fails (DB unreachable, etc.), that's logged as a
warning and the run is unaffected — only the local JSONL write is
guaranteed.

```json
{"run_id": "20261026T062055Z-12f469", "pipeline_name": "weibo", "item_type": "posts", "started_at": "2026-10-26T06:20:55.010728+00:00", "finished_at": "2026-10-26T06:20:55.021066+00:00", "duration_seconds": 0.01, "status": "failure", "items_loaded": 0, "items_processed": 0, "rows_collected": 0, "rows_inserted": 0, "duplicates_skipped": 0, "warnings": 0, "errors": 0, "error_messages": [], "warning_messages": []}
```

- `run_id` — shared with `logs/scraper.log`'s own run id for the same
  invocation (the `[...]`-bracketed tag on every line in that file), so a
  summary row and its detailed log entries are directly correlatable.
- `status` — `success` (no failed keywords), `partial` (some keywords
  failed, or the daily budget cut the run short), or `failure` (the run
  never got past startup, or crashed outright).
- `items_loaded` / `items_processed` — number of keywords this run
  attempted (`KeywordsRun`).
- `rows_collected` / `rows_inserted` / `duplicates_skipped` — this run's
  `Fetched` / `Appended` / `SkippedDuplicates` totals.
- `warnings` — total rejected rows + write failures across the run.
- `errors` — number of keywords that exhausted all retries.
- `error_messages` / `warning_messages` — one entry per failed keyword
  (`"<keyword>: <error>"`) / per keyword that had any rejected or
  write-failed rows (`"<keyword>: N rejected, M write failures"`). A
  startup-level abort (bad config, auth failure, lock contention) still
  produces a row — `status="failure"`, `items_loaded=0` — but leaves
  `error_messages` empty, since no *keyword* ever ran to generate one;
  the row itself, via `status`, is what signals the failure.

**The `weibo_pipeline_runs` table must already exist before running this
project** — the app only ever `INSERT`s into it, it never creates it.
If it's missing, that `INSERT` fails every run, but the failure is
swallowed (logged as a warning only) so the run itself still completes
normally; nothing will ever land in the table until it's created. Run
this once against the database named in `.env`:

```sql
CREATE TABLE weibo_pipeline_runs (
    id                  bigserial PRIMARY KEY,
    run_id              text NOT NULL,
    pipeline_name       text NOT NULL,
    item_type           text,
    started_at          timestamptz NOT NULL,
    finished_at         timestamptz,
    duration_seconds    numeric,
    status              text,
    items_loaded        integer,
    items_processed     integer,
    rows_collected      integer,
    rows_inserted       integer,
    duplicates_skipped  integer,
    warnings            integer,
    errors              integer,
    inserted_at         timestamptz NOT NULL DEFAULT now(),
    error_messages      jsonb,
    warning_messages    jsonb
);
```

`output/` is gitignored.

### `weibo_posts` (DB table)

A shared DB table for the same post data as `output/output.jsonl`,
modeled on `chirpwire_posts`/`twitter_posts`'s existing column
conventions on the same database. **Not yet wired into the live
pipeline** — currently only populated by running
`scripts/backfill_posts_to_db.py` (defaults to a dry run; `--execute` to
actually insert), which reads `output/output.jsonl` and inserts whatever
isn't already there (`ON CONFLICT (weibo_id) DO NOTHING`, so it's safe to
re-run any time, not just once).

```sql
CREATE TABLE weibo_posts (
    id                  bigserial PRIMARY KEY,
    weibo_id            text NOT NULL UNIQUE,
    bid                 text,
    keyword             text,
    author_id           text,
    author_name         text,
    author_profile_url  text,
    post_url            text,
    text                text,
    posted_at           timestamptz,
    source              text,
    forwarded           boolean,
    video_url           text,
    pics                jsonb DEFAULT '[]'::jsonb,
    topics              jsonb DEFAULT '[]'::jsonb,
    at_users            jsonb DEFAULT '[]'::jsonb,
    retweet_id          text,
    reposts_count       integer,
    comments_count      integer,
    attitudes_count     integer,
    location            text,
    scraped_at          timestamptz,
    inserted_at         timestamptz NOT NULL DEFAULT now(),
    raw_json            jsonb
);
```

Field mapping, from `output.jsonl`'s own field names (see **Output**
above) to this table's columns:

| `weibo_posts` column | Source field(s) in `output.jsonl` | Transformation |
|---|---|---|
| `weibo_id` | `id` / `weiboId` (identical) | none |
| `bid` | `bid` | none |
| `keyword` | `_sourceKeyword` | none |
| `author_id` | `user_id` / `userId` (identical) | none |
| `author_name` | `screen_name` / `screenName` / `userName` (identical) | none |
| `author_profile_url` | `userPageUrl` | none |
| `post_url` | `weiboPageUrl` | none |
| `text` | `text` | none |
| `posted_at` | `postedAt` / `created_at` (e.g. `"2026-09-13 21:14"`) | parsed as China Standard Time — the string carries no timezone marker |
| `source` | `source` | none (absent in some rows — stays `NULL`) |
| `forwarded` | `forwarded` | none — already a real boolean |
| `video_url` | `video_url` / `videoUrl` (identical) | none (absent on non-video posts) |
| `pics` | `pics` | none — already a list, inserted as jsonb |
| `topics` | `topics` | none — already a list, inserted as jsonb |
| `at_users` | `atUsers` | none — stored as-is, even though `atUsers` is sometimes empty when `at_users` (a separate string field) has real names |
| `retweet_id` | `retweet_id` / `retweetId` (identical) | none (present only on reposts) |
| `reposts_count` | `reposts_count` / `repostCount` (identical) | cast string → integer |
| `comments_count` | `comments_count` / `commentCount` (identical) | cast string → integer |
| `attitudes_count` | `attitudes_count` / `attitudeCount` (identical) | cast string → integer |
| `location` | `location` | none (present only on geo-tagged posts) |
| `scraped_at` | `_fetchedAt` / `processedAt` (ISO timestamps) | parsed as a timestamp |
| `inserted_at` | — | DB column default (`now()`), not derived from the row |
| `raw_json` | the entire original row | stored whole, as-is |

Not mapped to any column (captured only inside `raw_json`):
`text_hidden`/`textHidden` (confirmed to disagree with each other in
every row collected so far, so neither is treated as reliable),
`_operation`, `status`, `_page`, whichever of `_fetchedAt`/`processedAt`
isn't used for `scraped_at`, and `scrapingDate`.

## Logs

**Console** (real-time, unchanged): reports per keyword — run start, actor
run status, items fetched, items appended, items skipped as duplicates, and
any errors (a failed keyword is logged and skipped — it does not stop the
rest of the batch). A final summary line reports totals across the whole
run.

**File** (`logs/scraper.log`, gitignored): a single active file that every
invocation appends to — never overwritten, never split into per-run files.
Unlike the console, this is **flat**: one self-contained line per event,
each tagged with this invocation's run id and a category, fields joined as
`Key=value | Key2=value2`. No indentation, no wrapping block — every line
stands alone and is independently greppable:

```
2026-09-19 14:54:50 | INFO | [RUN-20260919-145450] [EXECUTION] Weibo scraper started
2026-09-19 14:54:50 | INFO | [RUN-20260919-145450] [CONFIG] MaxPages=2 | BatchSize=2 | DateRange=2026-09-18..2026-09-19
2026-09-19 14:54:50 | INFO | [RUN-20260919-145450] [ACCOUNT] ConcurrentJobs=0/32 | MonthlyUsage=$2.47/$29.00
2026-09-19 14:54:50 | INFO | [RUN-20260919-145450] [MODE] Type=batch | ResumeAfterId=None | Keywords=2 | Ids=[1, 2]
2026-09-19 14:54:51 | INFO | [RUN-20260919-145450] [API] Action=Calling Weibo Scraper | Keyword='中国海军基地'
2026-09-19 14:54:58 | INFO | [RUN-20260919-145450] [API] RunId=uQUmN4UGvZl4KczJb | DatasetId=2cSHNlUEOwsW6JHMt
2026-09-19 14:54:58 | INFO | [RUN-20260919-145450] [COLLECTION] Keyword='中国海军基地' | Fetched=7
2026-09-19 14:54:58 | INFO | [RUN-20260919-145450] [FILTER] Keyword='中国海军基地' | SkippedDuplicates=0 | Rejected=0
2026-09-19 14:54:58 | INFO | [RUN-20260919-145450] [OUTPUT] Keyword='中国海军基地' | NewPosts=7 | Attempts=1
2026-09-19 14:54:59 | WARNING | [RUN-20260919-145450] [RETRY] Keyword='中国海军演习' | Attempt=1/3 | Error=timeout
2026-09-19 14:55:10 | ERROR | [RUN-20260919-145450] [FAILURE] Keyword='中国海军演习' | Attempts=3 | Error=Actor run failed after 3 attempts for keyword '中国海军演习'
2026-09-19 14:55:10 | INFO | [RUN-20260919-145450] [SUMMARY] KeywordsRun=2 | KeywordsFailed=1 | Fetched=7 | Appended=7 | SkippedDuplicates=0 | Rejected=0 | DurationSeconds=20.15
2026-09-19 14:55:10 | INFO | [RUN-20260919-145450] [EXECUTION] Weibo scraper completed with errors
```

- **`[RUN-<timestamp>]`** — a unique id for this specific script invocation,
  tagged on every line it produced (not to be confused with Apify's own
  `RunId`, which is per-keyword — see `[API]` below). Generated fresh each
  time `python main.py` runs, from the local machine's clock.
- **`[EXECUTION]`** — `started` at the beginning; `completed successfully`,
  `completed with errors`, `aborted` (a startup/config problem, e.g. a
  missing token — nothing ran), or `crashed` (an unexpected exception) at
  the end, so you can tell at a glance how a given run actually ended.
- **`[CONFIG]`** — the resolved settings this run actually used (`MaxPages`,
  `BatchSize`, the computed default date range), so the log is self-contained
  even if `.env` changes later.
- **`[ACCOUNT]`** — a snapshot of your Apify account's concurrency and
  monthly-spend usage vs. its caps at the moment this run started (a cheap,
  read-only API call). If that check itself fails, `Status` tells you why
  rather than breaking the run: `auth_error`, `rate_limited`,
  `apify_server_error`, or `unavailable` as a generic fallback for anything
  else.
- **`[BUDGET]`** — only appears when `DAILY_BUDGET_USD` is set: today's
  real spend so far (from Apify's own records) vs. the configured cap, once
  at the start of the run, and again (at WARNING level) if the cap is
  reached and the run stops early — see **Daily spend cap** above.
- **`[MODE]`** — full run, batch-mode slice (and what cursor it resumed
  from), or a single `--keyword` test — plus exactly which keyword `id`s
  were included.
- **`[API]`** — before and after each keyword's actor call, including
  Apify's own `RunId`/`DatasetId` for that specific execution (so you can
  look it up directly in the Apify Console if something looks off).
- **`[COLLECTION]` / `[FILTER]` / `[OUTPUT]`** — per keyword: how many posts
  were fetched, how many were skipped as duplicates, how many were rejected
  as malformed/incomplete (see **Output**'s validation rules above), how
  many failed to *write* to disk (`WriteFailed` — distinct from rejected: a
  disk/permissions problem, not a data problem), and how many were actually
  new and appended (plus how many attempts it took).
- **`[REJECTED]`** (WARNING level) — one line per rejected row, with the
  specific reason and a safe summary of the row, logged as it happens.
- **`[WRITE_FAILURE]`** (ERROR level) — one line per row that failed to
  write to `output.jsonl` (e.g. disk full, permissions), with the post's
  `weiboId`, the path, and the underlying error.
- **`[RETRY]`** (WARNING level) — logged on each failed attempt, in place,
  as it happens — not collected separately.
- **`[FAILURE]`** (ERROR level) — a keyword that exhausted all retries, or an
  unexpected crash (which also includes the **full traceback**, via Python's
  standard exception logging).
- **`[STARTUP]`** (ERROR level) — a problem that stopped the run before any
  keyword was even attempted (missing token, bad `.env` value, bad config
  file).
- **`[SUMMARY]`** — run-wide totals, same numbers as the console's final
  summary line, plus **`DurationSeconds`** — how long this whole invocation
  took, from just after startup to just before exit (measured with a
  monotonic clock, so it's unaffected by system clock changes).

This is written incrementally as things actually happen (not buffered and
dumped at the end), and the closing `[SUMMARY]` + `[EXECUTION]` outcome line
are guaranteed to be written before the process exits — even if the run
finds nothing to do, hits a startup error, or crashes unexpectedly partway
through — using whatever partial data was gathered up to that point.

**Log rotation**: `logs/scraper.log` rotates monthly. At the start of a run,
if the file's last write was in a previous calendar month, it's renamed to
`scraper.log.YYYY-MM` and a fresh `scraper.log` is created — the active
filename and path never change, only old content moves out of it. Archived
files are kept indefinitely (never auto-deleted). If another invocation
happens to have the file open at that exact moment, rotation is simply
skipped and retried on the next run — nothing is lost.

## Retry behavior

If an actor run fails or times out, it's retried up to 3 times with
exponential backoff (5s / 15s / 45s) before that keyword is logged as failed
and the batch moves on to the next keyword.

**Exception: an invalid/expired `APIFY_API_TOKEN`.** This is detected once,
up front (the same account-limits check behind the `[ACCOUNT]` log line),
and the entire run aborts immediately with a clear `[STARTUP]` error —
*before* any keyword is attempted — rather than letting every keyword
independently discover and retry the same unfixable auth failure. A bad
token can't become valid by waiting, so retrying it per keyword would only
waste the full backoff cycle (~65s) for every single keyword in the batch.

## Daily spend cap

If `APIFY_API_TOKEN` is shared with other projects/platforms, set
`DAILY_BUDGET_USD` in `.env` to stop this project from spending more than
that many USD per day on actor calls. Unset (the default), this has no
effect — behavior is unchanged.

- **The "day" boundary is local machine time**, midnight to midnight —
  not UTC and not the China Standard Time used for Weibo's own
  content date range (which is a content-relevance choice, unrelated to
  billing). If this project is ever moved to run on a server in a
  different timezone, the day boundary moves with it.
- **The number is real, not estimated**: at the start of each run, today's
  spend so far is computed by summing `usage_total_usd` directly from
  Apify's own run records for this actor (not account-wide — other
  platforms sharing the token don't count against this cap, and this cap
  can't protect against them separately exhausting the shared account's
  own monthly limit). That running total is then updated after every
  keyword with that keyword's own real cost — including a keyword that
  fails every retry attempt, since each attempt is still charged at least
  a one-time "Actor Start" event regardless of outcome.
- **The cap is checked before each keyword**, not reserved in advance: a
  run can slightly exceed the configured amount by up to one keyword's
  cost before stopping, but never continues indefinitely past it.
- **If the cap is reached mid-run**, the remaining keywords are left for
  another day — `[SUMMARY]` shows `BudgetStopped=true` and the run's
  outcome reads `stopped (daily budget reached)`. In batch mode, the
  resume cursor only advances to the last keyword actually attempted, so
  the keywords the budget cut off are retried next time, not skipped.
- **`--keyword` test mode is bound by the cap too** — there's no bypass,
  so a test run can't silently exceed it either.

## Architecture

### Data flow

```
monitor_targets (DB, platform='weibo')  →  load_keywords_from_db()
                                                    │
                                                    ▼
                                    main() selects which keywords to run
                                    (single --keyword / full run / batch slice)
                                                    │
                                                    ▼
                              apify_runner.run_search_weibo() per keyword
                              (retries 3x w/ backoff; tracks real $ cost)
                                                    │
                                                    ▼
                                    storage.OutputStore.record() per row
                                    (validate → dedup → append)
                                                    │
                        ┌───────────────────────────┴───────────────────────────┐
                        ▼                                                       ▼
              output/output.jsonl                                   logs/scraper.log
           (append-only, source of truth)                      (structured, per-event, debugging)
                                                                           │
                                                                           ▼
                                                      output/run_summary.jsonl + weibo_pipeline_runs (DB)
                                                           (one record per invocation, both destinations)
```

`output/output.jsonl` is the only *guaranteed* destination. Posts are not
also written to the DB by the live pipeline — `weibo_posts` exists
(matching `chirpwire_posts`/`twitter_posts`'s convention, see **Output**
above) but is only populated by manually running
`scripts/backfill_posts_to_db.py`.

### Module breakdown (`src/`)

- **`main.py`** (the orchestrator) — CLI entrypoint, env/config
  validation, mode selection, the per-keyword loop, daily-budget
  enforcement, final summary/outcome.
- **`apify_runner.py`** — wraps `ApifyClient`: builds the actor's search
  input, retries failed calls (3x, 5/15/45s backoff), computes the
  default date range (China Standard Time), classifies account-limit
  failures (`auth_error`/`rate_limited`/`apify_server_error`/`unavailable`),
  and sums real per-run cost for the budget cap.
- **`db_loader.py`** — reads keywords from `monitor_targets` (shared with
  other platforms' pipelines), validates dates/ordering, same
  `ConfigError` contract as the JSON loader it replaced.
- **`config_loader.py`** — the original JSON-based keyword loader; no
  longer used at runtime, kept because `scripts/import_keywords_to_db.py`
  still reads `config/keywords.json` through it.
- **`storage.py`** — `OutputStore`: validates each row, dedups by
  `weiboId` (loaded into memory from the existing file at startup),
  appends to `output.jsonl`, distinguishes a rejected (bad data) row from
  a write failure (I/O problem) as separate outcomes.
- **`batching.py`** — selects which keyword slice to run for
  `BATCH_SIZE`-based rotation, and the resume-cursor read/write.
- **`run_log.py`** — the structured per-event logger behind
  `logs/scraper.log`, plus `new_run_id()` (shared format with
  `run_summary`).
- **`run_summary.py`** — writes one record per invocation to both
  `output/run_summary.jsonl` and the `weibo_pipeline_runs` DB table
  (best-effort on the DB side — a failure there never breaks the run).
- **`lockfile.py`** — `ProcessLock`, preventing two invocations from
  racing on the same output files.
- **`scheduler.py`** — optional long-running process that triggers
  `main()` on a fixed interval (`SCHEDULE_INTERVAL_MINUTES`), as an
  alternative to an OS-level cron/Task Scheduler entry.

### `scripts/` (standalone, not imported by the live app)

- **`import_keywords_to_db.py`** — one-time: `config/keywords.json` →
  `monitor_targets` rows.
- **`backfill_posts_to_db.py`** — re-runnable: `output/output.jsonl` →
  `weibo_posts` rows.

Both default to a dry run; both are idempotent via `ON CONFLICT DO
NOTHING`.

### External dependencies

- **Apify** (`apify-client`) — the actor itself, Pay-Per-Event priced
  (per-result + a one-time per-run charge), shared account/token across
  other platforms too.
- **Postgres** (`psycopg2-binary`) — a database shared with other
  platforms' own pipelines:
  - `monitor_targets` — read: this project's keywords
    (`platform='weibo'`), alongside `twitter`/`chirpwire` rows.
  - `weibo_pipeline_runs` — write: one row per invocation (matches
    `chirpwire_pipeline_runs`/`twitter_pipeline_runs`'s schema).
  - `weibo_posts` — exists, matches `chirpwire_posts`/`twitter_posts`'s
    schema, not yet populated by the live pipeline.

### Resilience features

- Retries only make sense where retrying could change the outcome:
  keyword-level actor failures retry 3x, but an account-wide auth
  failure short-circuits the *entire run* before any keyword is
  attempted (confirmed to otherwise waste ~65s per keyword, every
  keyword, independently).
- A bad/incomplete row is rejected (counted, logged) rather than
  crashing the rest of that keyword's results; a write failure (disk,
  permissions) is tracked as a *distinct* outcome from a rejected row,
  since one is a data problem and the other an infrastructure one.
- The daily budget cap checks real cost (summed from Apify's own run
  records, not estimated) before every keyword, and the batch cursor
  only advances past keywords actually attempted — not the full
  originally-selected slice — so a budget-cut-off run doesn't silently
  skip keywords next time.
