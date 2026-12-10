# ChirpWire Hashtag Collector

A small CLI tool that polls [chirpwire.net](https://chirpwire.net)'s internal
`explore` search API for a configured list of hashtags and stores matching
posts locally, for OSINT/research monitoring. See [plan.md](plan.md) for the
full investigation writeup this was built from.

## ⚠️ Before you use this

- ChirpWire has no public API; this replays its internal, undocumented
  `native_api/explore/*` endpoints. There is no terms-of-service review here
  — that's on you to check for your jurisdiction and use case.
- This platform is known to host extremist-affiliated content. Legality of
  collecting and storing it **varies by jurisdiction**.
- Run this on an **isolated machine or VM**, under a **dedicated research
  account**, not your personal device or account.
- The collector only stores post metadata and media **links** — it never
  downloads media files.
- Keep request volume low (defaults: one request every ~4 seconds,
  sequential only, no concurrency). Don't lower the delay without a reason.

## How it works

Verified in `plan.md`: ChirpWire's "Chirps" hashtag search is a plain,
unauthenticated JSON GET API (`native_api/explore/search` +
`native_api/explore/load_more`, offset-paginated, 30 results/page). No
headless browser is needed. Each page's response is a pre-rendered HTML
fragment, which is parsed with BeautifulSoup into structured post records.

ChirpWire never exposes an absolute timestamp — posts only carry relative
text like `"3 hours ago"`. The collector anchors that to fetch time to get an
**approximate** UTC timestamp (accepted trade-off — see plan.md), and adds a
1-hour safety margin to each hashtag's lookback window to compensate for the
rounding.

## Setup

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env   # fill in DB_* (required) and CHIRPWIRE_COOKIE (optional, see below)
```

Requires Python 3.10+. `DB_HOST`/`DB_PORT`/`DB_NAME`/`DB_USER`/`DB_PASSWORD`
point at the PostgreSQL database holding the `monitor_targets` table —
required, since hashtags are loaded from there (see Configuration below).

**Before running `run_once.py` for the first time**, run this one-time setup
step so the pipeline-run summary table exists:
```bash
python scripts/create_chirpwire_pipeline_runs_table.py
```
This creates `chirpwire_pipeline_runs` in your DB if it doesn't already
exist (safe to re-run). Without it, `run_once.py` still works and still
collects posts into `output/output.jsonl` as normal, but every run's
summary insert into `chirpwire_pipeline_runs` will fail (logged, not fatal)
until this is run. Once the table exists, `run_once.py` will start
inserting the per-run pipeline summary into it automatically on every run.

### Getting a session cookie (optional)

The core search feature works **without** logging in. Only bother with this
if you suspect a hashtag surfaces content restricted to logged-in accounts:

1. Log into chirpwire.net in your browser, using a dedicated research
   account.
2. Open DevTools (F12) → **Network** tab → reload any page.
3. Click a request to chirpwire.net → **Headers** → under **Request
   Headers**, find the `cookie:` line → copy its full value.
4. Paste it as `CHIRPWIRE_COOKIE=...` in your `.env` file.

**Rotating it**: session cookies expire. If runs start failing with
`BlockedOrUnexpectedResponseError` in the logs and it wasn't failing before,
log in again and repeat the steps above to get a fresh value.

`.env` is gitignored — never commit it.

## Configuration

Hashtags are stored in a **PostgreSQL** table, `monitor_targets`, shared with
other platforms' collectors in the same system (`platform`/`target_type`
columns distinguish them). ChirpWire's rows use `platform='chirpwire'`,
`target_type='hashtag'`.

```sql
SELECT value, enabled, sort_order, extra FROM monitor_targets
WHERE platform = 'chirpwire' AND target_type = 'hashtag';
```

- `value` — the hashtag text (matched without a leading `#`).
- `enabled` — `false` skips that row entirely for a run.
- The table's own `id` is a single auto-increment sequence **shared across
  every platform** in the table, so it isn't a stable per-hashtag label for
  us. Instead, ChirpWire's own numbering (what shows up in logs as `(id=N)`)
  lives in `extra->>'src_id'`, matching the same convention other platforms
  in this table already use. `sort_order` mirrors `src_id` so ordering can
  use a fast native integer column instead of unpacking `jsonb` every time.
- `lookback_hours` (24) and `max_pages` (20) apply to **every** hashtag the
  same way — set once in `chirpwire_collector/config.py`
  (`DEFAULT_LOOKBACK_HOURS`/`DEFAULT_MAX_PAGES`), not per-row in the DB.

Connection details come from `.env` (`DB_HOST`, `DB_PORT`, `DB_NAME`,
`DB_USER`, `DB_PASSWORD`) — see `.env.example`.

**Adding/editing hashtags**: insert/update rows in `monitor_targets` directly
(SQL client, admin tool, etc.) with `platform='chirpwire'`,
`target_type='hashtag'`, and `extra` containing a unique `src_id` (used only
for logging/tracking — pick the next unused integer).

[config/hashtags.json](config/hashtags.json) is **no longer read at
runtime** — it was a one-time migration source (see
`scripts/migrate_hashtags_to_db.py`) and is kept only as a historical
snapshot of what existed before the DB migration.

## Running

```bash
python run_once.py
```

Each run:
- Searches every configured hashtag, paginating until a post falls outside
  the lookback window, a page returns fewer than 30 results, or `max_pages`
  is hit.
- Appends newly-seen posts to **one shared file**, `output/output.jsonl`
  (one JSON object per line, every hashtag and every run combined). A
  `(post_id, hashtag_queried)` pair that's already on file is skipped, so
  overlapping hourly runs never duplicate a post — but a post matching two
  different tracked hashtags gets one line per hashtag it matched.
- Writes a summary + any warnings/errors to `logs/collector.log` and the
  console.
- After all hashtags finish, writes **one run-level summary row** to the
  `chirpwire_pipeline_runs` DB table (mirrors the existing
  `twitter_pipeline_runs` table in the same shared DB) and appends the same
  summary as one line to `output/pipeline_runs.jsonl`. Covers: `status`
  (`success` / `partial_success` / `failed`), `items_loaded`/`items_processed`
  (hashtag count), `rows_collected`/`rows_inserted`/`duplicates_skipped`
  (summed across all hashtags), and `warnings`/`errors` counts plus
  structured `warning_messages`/`error_messages` (each with a timestamp, the
  hashtag involved if known, and the message) — collected live during the
  run via `RunSummaryHandler`, not reconstructed from log text afterward.
  The DB write is best-effort (a failure there is logged, not fatal — your
  actual collected posts in `output/output.jsonl` are unaffected either way).
- Uses a lock file (`logs/run_once.lock`) so a scheduled run that's still
  in progress won't overlap with the next one — it just logs a warning and
  exits.

### Dry run (no network requests)

```bash
python run_once.py --dry-run
```

Replays the saved fixtures in `tests/fixtures/` through the real
parsing/storage/pagination logic. Writes to `output/_dry_run/output.jsonl`,
`output/_dry_run/pipeline_runs.jsonl`, and `logs/_dry_run/collector.log`
instead of the real files — fully isolated from real data/history, so dry
runs can't ever mix test output into real records. The `chirpwire_pipeline_runs`
DB insert is skipped entirely for `--dry-run` (not even redirected — a dry
run never writes to the real DB at all). Still reads the real hashtag list
from the DB.

### Tests

```bash
python -m unittest discover -s tests -t .
```

Covers relative-time parsing, HTML-fragment parsing, JSONL dedup across
overlapping runs, and pagination stopping at the lookback boundary — all
against the saved fixtures, no live requests.

## Scheduling hourly runs

**Windows Task Scheduler**: create a Basic Task, trigger "Daily" repeating
every 1 hour, action "Start a program":
- Program: `<path to>\.venv\Scripts\python.exe`
- Arguments: `run_once.py`
- Start in: `D:\ChirpWire` (this project's folder)

**cron** (Linux/macOS):
```cron
0 * * * * cd /path/to/ChirpWire && .venv/bin/python run_once.py >> logs/cron.out 2>&1
```

**systemd timer**: a `run_once.service` (`ExecStart=.../python run_once.py`,
`WorkingDirectory=...`) paired with a `run_once.timer`
(`OnCalendar=hourly`) works too.

The lock file means it's safe if these overlap occasionally.

## Data format

`output/output.jsonl` — one JSON object per line, every hashtag and every
run appended to this single file:

```json
{
    "post_id": "1099074",
    "thread_url": "https://chirpwire.net/thread/1099074",
    "author_handle": "...",
    "author_name": "...",
    "text": "...",
    "hashtags": ["tag1", "tag2"],
    "media": [{"url": "...", "kind": "publication-image"}],
    "relative_time_text": "1 hour ago",
    "estimated_time_utc": "2026-09-24T05:20:00+00:00",
    "seconds_ago": 3600,
    "raw_html": "<div class=\"post-list-item\" ...>...</div>",
    "hashtag_queried": "example_tag",
    "fetched_at": "2026-09-24T06:20:00+00:00"
}
```

`raw_html` is kept per post specifically so parsing logic can be
reprocessed/re-extracted later without re-fetching, if `parser.py` changes.

## chirpwire_posts (post-level DB mirror)

Individual posts are also mirrored into a `chirpwire_posts` table in the
same PostgreSQL database — the same pattern already used for other
platforms in this system (`twitter_posts`, `facebook_posts`, etc.). This
table already exists; nothing here creates it. For reference, its schema
is:

```sql
CREATE TABLE IF NOT EXISTS chirpwire_posts (
    id                  BIGSERIAL PRIMARY KEY,
    post_id             TEXT NOT NULL UNIQUE,
    thread_url          TEXT,
    author_handle       TEXT,
    author_name         TEXT,
    author_profile_url  TEXT,
    post_text           TEXT,
    hashtags            JSONB DEFAULT '[]'::jsonb,
    media               JSONB DEFAULT '[]'::jsonb,
    relative_time_text  TEXT,
    posted_at           TIMESTAMPTZ,
    fetched_at          TIMESTAMPTZ DEFAULT now(),
    hashtag_queried     TEXT,
    comments_count      INTEGER,
    likes_count         INTEGER,
    reposts_count       INTEGER,
    raw_html            TEXT
);
```

`comments_count`/`likes_count`/`reposts_count` exist for parity with other
platforms' tables but are always `NULL` for ChirpWire rows — that data is
never available from the site (see the field mapping below).

```sql
SELECT post_id, author_handle, author_name, author_profile_url, post_text,
       hashtags, media, relative_time_text, posted_at, fetched_at,
       hashtag_queried, raw_html
FROM chirpwire_posts
WHERE hashtag_queried = 'example_tag'
ORDER BY posted_at DESC;
```

`post_id` is `UNIQUE` on this table — a post matching more than one tracked
hashtag gets only **one** row here (unlike `output/output.jsonl`, which
stores one line per matching hashtag). `hashtag_queried` records whichever
tracked hashtag discovered that post first.

### Field mapping (output.jsonl → chirpwire_posts)

| `output.jsonl` field | `chirpwire_posts` column | Notes |
|---|---|---|
| `post_id` | `post_id` | `UNIQUE` — see above |
| `thread_url` | `thread_url` | |
| `author_handle` | `author_handle` | |
| `author_name` | `author_name` | |
| *(not in output.jsonl)* | `author_profile_url` | recovered from `raw_html` when backfilling, not stored as its own field in output.jsonl |
| `text` | `post_text` | |
| `hashtags` | `hashtags` (`jsonb`) | |
| `media` | `media` (`jsonb`) | |
| `relative_time_text` | `relative_time_text` | |
| `estimated_time_utc` | `posted_at` | still only approximate — see "How it works" above |
| `fetched_at` | `fetched_at` | |
| `hashtag_queried` | `hashtag_queried` | first-discovering hashtag wins on conflict |
| `raw_html` | `raw_html` | |
| `seconds_ago` | *(no column)* | derivable from `relative_time_text`/`posted_at`, not stored separately |
| *(never available from ChirpWire)* | `comments_count` / `likes_count` / `reposts_count` | always `NULL` — these columns exist for other platforms' tables, but ChirpWire's HTML never exposes engagement counts |
| *(DB-generated)* | `id` | auto (`BIGSERIAL`), never supplied |

**Populating it**: one-time only, via
```bash
python scripts/backfill_posts_to_db.py
```
Reads `output/output.jsonl` and inserts into `chirpwire_posts`, skipping
already-inserted `post_id`s (`ON CONFLICT (post_id) DO NOTHING`) — safe to
re-run any time to pick up rows added to `output.jsonl` since the last
backfill. **Not wired into `run_once.py`**: each real run still only writes
to `output/output.jsonl` and `chirpwire_pipeline_runs` — `chirpwire_posts`
only gets new rows when this script is run manually.

## Project layout

```
chirpwire_collector/
    client.py         # rate-limited HTTP client for the two explore endpoints
    parser.py          # HTML fragment -> structured post records
    storage.py          # JSONL append + dedup
    collector.py          # per-hashtag pagination/lookback orchestration
    config.py               # .env loading + load_hashtags() entrypoint
    hashtag_db.py             # monitor_targets DB query -> HashtagConfig list
    run_tracking.py            # per-run summary -> chirpwire_pipeline_runs + JSONL
    logging_setup.py             # logs/collector.log + console, run id tagging,
                                    # RunSummaryHandler (collects warnings/errors)
config/hashtags.json    # historical snapshot only - not read at runtime
scripts/migrate_hashtags_to_db.py             # one-time JSON -> DB migration (already run)
scripts/create_chirpwire_pipeline_runs_table.py # one-time DDL (already run)
scripts/backfill_posts_to_db.py                 # one-time output.jsonl -> chirpwire_posts backfill
run_once.py              # entrypoint (cron/Task Scheduler), --dry-run flag
output/output.jsonl        # single combined output file, gitignored
output/pipeline_runs.jsonl   # one line per run (summary), gitignored
logs/                       # collector.log + run_once.lock, gitignored
                              # (logs/_dry_run/ and output/_dry_run/ hold
                              # --dry-run's isolated output)
tests/                        # unit tests + saved fixtures (synthetic sample
                                 # HTML matching the verified real markup —
                                 # not live-captured content)
```

## Architecture Overview

### Purpose

A CLI tool that scrapes chirpwire.net's internal, undocumented AJAX
"explore" API for a configured list of hashtags, parses the returned HTML
into structured post records, and persists them — for OSINT/research
monitoring, not via any official ChirpWire API (none exists).

### End-to-end data flow

```
monitor_targets (DB)                     .env
      |                                    |
      v                                    v
 load_hashtags()  <---- config.py ----  load_env()
      |
      v
 ChirpWireClient  <-- HTTP GET -->  chirpwire.net /native_api/explore/{search,load_more}
 (client.py)          (JSON envelope wrapping an HTML fragment)
      |
      v
 parse_search_html()  (parser.py, BeautifulSoup)
      |
      v
 collect_hashtag()  (collector.py) -- pagination, lookback cutoff, per-hashtag error isolation
      |
      +--> storage.append_posts()  --> output/output.jsonl   (durable source of truth)
      |
      +--> (manual, one-time) scripts/backfill_posts_to_db.py --> chirpwire_posts (DB mirror)
      |
 run_all() loops this per hashtag, sharing one in-memory dedup set per run
      |
      v
 run_once.py main()
      |
      +--> run_tracking.build_summary()
      |         |
      |         +--> write_summary_to_jsonl()  --> output/pipeline_runs.jsonl
      |         +--> write_summary_to_db()     --> chirpwire_pipeline_runs (DB)
      |
      +--> logging_setup  --> logs/collector.log + console
```

### Module responsibilities

| Module | Responsibility |
|---|---|
| `client.py` | `ChirpWireClient` — rate-limited (4s between requests), retrying (3 attempts, exponential backoff) HTTP client wrapping the two internal endpoints. Mimics a browser XHR (headers, optional session cookie). All retry-exhausted failures surface as `ChirpWireError` / `BlockedOrUnexpectedResponseError`. |
| `parser.py` | Pure function `parse_search_html()` — BeautifulSoup parsing of one page's HTML fragment into `ParsedPost` dataclasses. Also `parse_relative_time()` — converts ChirpWire's only-ever-relative timestamps ("3 hours ago") into an approximate UTC datetime, anchored to fetch time. |
| `collector.py` | `collect_hashtag()` — orchestrates one hashtag: pagination loop, lookback-cutoff/short-page/max-pages stop conditions, per-hashtag error isolation (catches both `ChirpWireError` and any other exception, so one hashtag's failure/bug never takes down the batch), logs an unparseable-timestamp warning once per run. `run_all()` — loops this across all hashtags, loading the JSONL dedup key set **once per run** (not once per hashtag) and threading it through. |
| `storage.py` | JSONL persistence for `output/output.jsonl`. `append_posts()` writes new posts (deduped on `(post_id, hashtag_queried)`); `has_prior_data()` checks per-tag history — both now operate on an in-memory `existing_keys` set passed in, not a fresh file scan each call. |
| `config.py` | `.env` loading (`load_env()` → cookie), `load_hashtags()` (DB-backed, lazy-imports `hashtag_db` to avoid a circular import), shared constants (`PAGE_SIZE`, `DEFAULT_LOOKBACK_HOURS`, `DEFAULT_MAX_PAGES`), `HashtagConfig` dataclass. |
| `hashtag_db.py` | `get_connection()` — psycopg3 connection to Postgres, validates all required `.env` vars up front (raises a clear `ChirpWireError` instead of a bare `KeyError`), wraps connection failures too. `load_hashtags_from_db()` — queries `monitor_targets` (shared cross-platform table, filtered to `platform='chirpwire'`), maps rows to `HashtagConfig`, skipping/warning on rows missing `extra.src_id`. |
| `run_tracking.py` | `build_summary()` — aggregates one run's per-hashtag results into a single summary dict, classifying `status` as `success`/`partial_success`/`failed`. `write_summary_to_db()`/`write_summary_to_jsonl()` — best-effort persistence of that summary (DB failure is logged, never fatal). |
| `logging_setup.py` | `setup_logging()` — configures the `"chirpwire"` logger: size-rotating file handler (50MB × 10 backups) + console, both tagged with a per-run id via `_RunIdFilter`. `RunSummaryHandler` — a custom handler that collects every WARNING+/ERROR record emitted during a run into structured lists, feeding `build_summary()`'s `warning_messages`/`error_messages` live, rather than re-parsing log text afterward. |
| `run_once.py` | Entrypoint. Acquires a `FileLock` (prevents overlapping scheduled runs), loads hashtags (failure here is caught and still produces a `status="failed"` summary rather than crashing unhandled), runs the real client or a fixture-replaying `FixtureClient` (`--dry-run`), builds/writes the summary, returns an exit code derived from `summary["status"]`. |

### Persistence — three tiers, three different purposes

1. **`output/output.jsonl`** — the durable source of truth. One JSON line per post per matching tracked hashtag (same post under two tracked hashtags = two lines), append-only, never pruned, deduped by `(post_id, hashtag_queried)`.
2. **`chirpwire_pipeline_runs`** (DB) + **`output/pipeline_runs.jsonl`** — one row/line per *run* (not per post): status, counts, structured warning/error messages. Written in parallel to both, DB write is best-effort.
3. **`chirpwire_posts`** (DB) — a post-level mirror of `output.jsonl`, but collapsed: `UNIQUE(post_id)` means one row per post regardless of how many tracked hashtags matched it (first-discovering hashtag wins `hashtag_queried`). Currently populated **only** via a manual one-time script (`scripts/backfill_posts_to_db.py`) — **not** written to automatically by `run_once.py` yet; that's an explicitly deferred next step.

Hashtag *configuration* (what to track) is separate again: the **`monitor_targets`** table, shared across every platform's collector in this system (`platform`/`target_type` columns distinguish rows), with ChirpWire's own per-hashtag numbering tucked into `extra->>'src_id'` since the table's own `id` is a single sequence shared across all platforms.

### Resilience / error-handling design

- **Per-hashtag isolation**: `collect_hashtag()` catches both `ChirpWireError` (expected API/network failures — including wrapped transport errors) and any other `Exception` (unanticipated bugs), so no single hashtag — however it fails — can take down the other hashtags in the same run.
- **Run-level isolation**: a failure loading hashtags (bad `.env`, DB unreachable) is caught in `run_once.py`, logged clearly, and still produces a `status="failed"` summary row rather than an unhandled crash with zero record of the attempt.
- **Exit code reflects recorded status**: `main()` returns non-zero whenever `summary["status"] != "success"`, not just when individual hashtags errored — so a monitoring wrapper watching exit codes can't miss a "couldn't even start" failure.
- **Clear config errors**: missing/incomplete `.env` DB vars raise a message naming exactly which variables are missing, not a bare `KeyError`.
- **Data-quality visibility**: an unparseable relative-timestamp is logged (once per hashtag per run, not spammed) rather than silently bypassing the lookback filter with no trace; a media element's `kind` is read by checking known class names explicitly, not by trusting DOM class order.

### Scheduling & operational model

Designed to run as a **fresh OS process per invocation** (cron / systemd timer / Windows Task Scheduler, hourly), not a long-running daemon — several module-level globals (`_current_run_id`, `config.OUTPUT_DIR`, the logger-already-configured guard) rely on that one-call-per-process assumption. A `FileLock` guards against two scheduled runs overlapping; the loser just logs a warning and exits 0 rather than queuing or erroring.

### Testing

Unit tests (`unittest`, no live network calls) cover: relative-time
parsing, HTML-fragment parsing (including a media-`kind` regression test),
JSONL dedup across overlapping runs, pagination stop conditions,
per-hashtag error isolation (both `ChirpWireError` and generic-exception
paths), the unparseable-timestamp warning, and `.env` validation in
`hashtag_db.py`. `run_once.py`'s `main()` itself, and
`write_summary_to_db`/`write_summary_to_jsonl`, remain untested by the
automated suite (verified manually instead) — a known, documented gap.
