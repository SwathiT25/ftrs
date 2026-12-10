# TikTok Keyword Scraper

Collects TikTok posts via the [EnsembleData](https://ensembledata.com) TikTok
API's Keyword Search endpoint, using the official `ensembledata` Python SDK.

## Folder structure

```
.
├── src/
│   ├── scraper.py          # pagination + API calls for a single keyword
│   ├── flatten.py          # raw post JSON -> clean flat row
│   ├── logger_setup.py     # console + rotating file logging
│   ├── config_loader.py    # loads/validates config/keywords.json
│   ├── progress.py         # tracks the batch-rotation cursor (last processed id)
│   ├── main.py             # CLI entrypoint (argparse), orchestrates the run
│   └── run_scheduler.py    # optional: runs main() on a recurring interval (APScheduler)
├── config/
│   └── keywords.json       # list of keywords to scrape
├── logs/                   # log files written here at runtime (gitignored)
├── output/                 # CSV/JSON results written here at runtime (gitignored)
├── requirements.txt
├── .env.example
└── .gitignore
```

## 1. Get an EnsembleData API token

1. Sign up at [ensembledata.com](https://ensembledata.com).
2. Copy your API token from the dashboard.

## 2. Install dependencies

```bash
pip install -r requirements.txt
```

## 3. Set your token

Copy `.env.example` to `.env` and fill in your real token:

```bash
cp .env.example .env
# then edit .env and set ENSEMBLEDATA_TOKEN=<your real token>
```

`src/main.py` calls `load_dotenv()` on startup (via `python-dotenv`), which
loads `.env` into the process environment automatically — no manual
`export`/`$env:` step is required. It still reads the token exclusively via
`os.environ.get("ENSEMBLEDATA_TOKEN")`, so the token is never hardcoded in
source; `load_dotenv()` only populates that same environment variable from
the gitignored `.env` file. If you'd rather set it directly in your shell
instead of using a `.env` file, that still works too (a real env var always
takes precedence over `.env`):

```bash
export ENSEMBLEDATA_TOKEN=your-token-here      # macOS/Linux
$env:ENSEMBLEDATA_TOKEN = "your-token-here"     # Windows PowerShell
```

The `.env` file is gitignored and never committed.

## 4. Configure keywords (`config/keywords.json`)

The config file is a JSON array of keyword entries:

```json
[
  {
    "id": 1,
    "keyword": "catfacts",
    "enabled": true
  },
  {
    "id": 2,
    "keyword": "dogsoftiktok",
    "enabled": true
  },
  {
    "id": 3,
    "keyword": "cookingtips",
    "enabled": false
  }
]
```

- `id`: unique integer used to name output files, so results stay
  traceable back to this config.
- `keyword`: the search term or hashtag to query.
- `enabled`: only entries with `enabled: true` are scraped on a given run;
  `enabled: false` entries are skipped (and logged as skipped).

To add a keyword, append a new object with a unique `id`. To temporarily
stop scraping a keyword, set its `enabled` to `false` rather than deleting
the entry.

Global scrape settings (period, sorting, country, match-exactly,
author-stats, max-posts) are **not** in this file — they're CLI flags in
`main.py`, applied uniformly to every enabled keyword on a given run.

## 5. Run it

```bash
python -m src.main
```

With options:

```bash
python -m src.main \
  --config config/keywords.json \
  --outdir output \
  --period 30 \
  --sorting 0 \
  --country "" \
  --max-posts 50
```

Flags:

| Flag | Default | Description |
|---|---|---|
| `--config` | `config/keywords.json` | Path to the keywords config file |
| `--outdir` | `output` | Where to write CSV/JSON results |
| `--logdir` | `logs` | Where to write log files |
| `--period` | `1` | Lookback window in days: `0,1,7,30,90,180` |
| `--sorting` | `0` | Sorting mode passed to the API |
| `--country` | `""` | Two-letter country filter, empty = no filter |
| `--match-exactly` | off | Exact keyword match (returns up to 10 posts/call instead of 20) |
| `--author-stats` | off | Fetch author stats (see unit cost note below) |
| `--max-posts` | `50` | Max posts to collect per keyword |
| `--batch-size` | `100` | Process this many enabled keywords per run, rotating through all of them by ascending id (`0` = no batching, process all of them every run). See "Batch mode" below |
| `--reset-progress` | off | Clear the saved rotation cursor and start this run from the lowest keyword id |

### Batch mode (large keyword lists) — a continuously rotating queue

If `config/keywords.json` has a lot of enabled keywords, scraping all of
them in a single run can take a long time. `--batch-size` processes only
that many keywords per run, **selected by ascending `id`** (not by their
order in the file):

```bash
python -m src.main --batch-size 20
```

- Each run picks the next `--batch-size` keywords in ascending id order,
  continuing from wherever the last run left off. The cursor (the last
  processed id) is saved in `<logdir>/progress.json` (default
  `logs/progress.json`, gitignored).
- **Once the highest id is passed, the batch wraps back around to the
  lowest id** to stay full-sized. Example: 155 enabled keywords, batch
  size 10, last run ended at id 150 → this run's batch is
  `151, 152, 153, 154, 155, 1, 2, 3, 4, 5` (wrapping to fill out to 10),
  and the cursor becomes `5`, so the *next* run continues from `6`.
- **This rotation never stops on its own** — every run always processes a
  full batch and makes real API calls, cycling through every enabled
  keyword repeatedly, forever. (Existing `post_id` deduplication means
  re-scraping an already-seen keyword just picks up newer posts, not
  duplicate rows — but every run still costs API units, unlike the
  earlier "stop once everything's done" behavior.)
- Pass `--reset-progress` to clear the cursor and start this run from the
  lowest keyword id again.
- Progress is scoped to the `--config` file path — pointing `--batch-size`
  at a different config starts its own independent rotation.
- If `--batch-size` is larger than the number of enabled keywords, all of
  them are processed once per run (a warning is logged) rather than
  erroring.
- Without `--batch-size 0`, behavior is unchanged: every enabled keyword
  is processed in one run, in file order, same as the original design.

### Running it automatically on a schedule

To run the scraper repeatedly without manually re-invoking it each time
(e.g. every 30 minutes), use `src/run_scheduler.py`:

```bash
python -m src.run_scheduler
```

- Uses [APScheduler](https://apscheduler.readthedocs.io/) to call
  `main(["--batch-size", "10"])` immediately when started, then again
  every fixed interval after that (30 minutes by default - edit
  `RUN_INTERVAL_MINUTES` and `BATCH_ARGS` at the top of
  `src/run_scheduler.py` to change either).
- `max_instances=1` prevents a new run from starting if the previous one
  is still in progress (e.g. a slow network call); `coalesce=True` means
  a missed interval (machine asleep/off) triggers one catch-up run
  instead of a backlog of queued runs.
- **This process must keep running** for the schedule to keep firing —
  closing the terminal (or the machine restarting) stops it. To survive
  reboots/logouts, use Windows Task Scheduler to launch
  `python -m src.run_scheduler` once, at startup or logon (no repeat
  interval needed there — `run_scheduler.py` handles the recurring part
  internally). Stop it with Ctrl+C.
- Every fire of the job is a normal call into `main()`, so it logs into
  the same `logs/scraper.log` and advances the same `logs/progress.json`
  rotation cursor as running `python -m src.main` manually would.

## 6. Results and logs

- **Results**: every keyword, from every run, appends into two shared
  combined files instead of writing separate per-keyword files:
  - `output/all_posts.jsonl` — one flattened, structured JSON object per
    line (a [JSON Lines](https://jsonlines.org/) file, not a CSV), with
    `keyword_id` and `keyword` fields on every row so it stays traceable
    back to `config/keywords.json` even though many keywords share the
    file. 34 fields total per line:
    `keyword_id, keyword, post_id, create_time, create_time_local,
    collected_at, desc, author_username, author_nickname,
    author_followers, play_count, digg_count, comment_count,
    share_count, collect_count, music_title, music_author, video_url,
    region, share_url, desc_language, author_uid, author_following_count,
    author_verification_type, author_signature, author_region,
    download_count, forward_count, repost_count, is_delete,
    is_prohibited, private_status, allow_comment, allow_share`.
    - **Why JSONL instead of CSV**: a `.csv` file is a natural target for
      Excel/spreadsheet programs to open, and having it open elsewhere
      is exactly what caused real `PermissionError` failures during live
      scraping (the save would fail and the already-fetched posts for
      that keyword would be lost). A `.jsonl` file isn't associated with
      any spreadsheet program, so it's far less likely to end up locked.
      JSONL also has no fixed header, so adding new fields later (as has
      already happened twice) never requires regenerating the whole
      file - unlike CSV, which needs every row to share one header.
    - `create_time` is the post's original raw Unix timestamp (seconds);
      `create_time_local` is the same moment formatted as
      `YYYY-MM-DD HH:MM:SS` in the machine's local system timezone
      (currently India Standard Time, UTC+5:30), for readability.
    - `collected_at` is when *this scraper* saved the row, also local
      time (`YYYY-MM-DD HH:MM:SS`) — not the post's creation time. It's
      null for rows saved before this field was added (that real save
      moment isn't recoverable after the fact); every row saved from now
      on has a real value.
    - Both `create_time_local` and `collected_at` are computed with
      Python's naive `datetime.now()`/`datetime.fromtimestamp()` (no
      timezone conversion applied) — they reflect whatever timezone the
      machine running the scraper is set to. If the scraper ever runs on
      a machine in a different timezone, values will reflect *that*
      machine's local time, not a fixed zone.
  - `output/all_raw.jsonl` — one JSON object per line
    (`{"keyword_id", "keyword", "post_id", "raw": {...original post...}}`),
    a [JSON Lines](https://jsonlines.org/) file rather than a single JSON
    array, so new posts can be appended cheaply without rewriting the
    whole file as it grows.
  - **Deduplication**: both files are deduplicated by `post_id`. Before
    saving, each keyword's newly fetched posts are checked against every
    `post_id` already saved (by any keyword, in this run or an earlier
    one) — duplicates are skipped and logged, not written twice. This
    means it's safe to re-run a keyword (e.g. via batch mode, or on a
    later day) without creating duplicate rows.
- **Logs**: `logs/scraper.log` — every run appends to this single file
  (DEBUG-level detail on every paginated call, cursor progression, and any
  errors), so history isn't split across per-run files. It rotates
  automatically to `scraper.log.1`, `.2`, etc. once it hits 5MB (keeping the
  5 most recent). INFO-level summary is also printed to the console.

## API unit costs

- A normal `keyword_search` call costs a flat per-call amount.
- Each call returns up to 20 posts (10 if `--match-exactly` is set).
- Passing `--author-stats` changes the cost model to **`1 + posts_returned`
  units per call** — this can get expensive fast on large `--max-posts`
  runs, which is why it's off by default and must be opted into explicitly.
  The scraper logs a warning whenever it's enabled.

## Handling a systemic API failure (e.g. an expired subscription)

If 3 keywords in a row each fail with an `EDError` before fetching any
data at all (checked only on a keyword's very first API call — a keyword
that fetches some pages successfully and then fails later doesn't count),
the run assumes this is a systemic, account-level problem — not bad luck
on a few individual keywords — and stops the rest of the batch
immediately rather than repeating the same failure across every remaining
keyword. This is distinct from a legitimate "0 new posts" result (nothing
new to report for a keyword), which is a normal success and never counts
toward this.

- The log clearly states the abort and includes the actual `status_code`/
  `detail` from the error, so you can see e.g. an expired or invalid
  subscription/token rather than a generic failure.
- **The batch-rotation cursor (`logs/progress.json`) is not advanced**
  when this happens — the next run (manual, or the next
  `run_scheduler.py` tick) automatically retries starting from the exact
  same keywords, once the underlying problem is fixed (e.g. the
  subscription is renewed). No manual "resume" step is needed.
- While the problem persists, every run will keep retrying the same
  first few keywords and stopping there — the rest of the rotation makes
  no progress until it's resolved. This is deliberate: it guarantees
  nothing gets silently skipped for a full rotation cycle, at the cost of
  pausing the whole rotation during an outage.
- `main()` returns exit code `1` in this case (vs `0` for a normal run,
  even one where some individual keywords had errors) — useful if you're
  scripting around it, though `run_scheduler.py` itself doesn't currently
  act on this return code beyond logging.

## Preventing overlapping runs

Only one run can be active at a time per `--logdir`. Each run acquires an
exclusive lock (`<logdir>/.scraper.lock`, via the [`filelock`](https://py-filelock.readthedocs.io/)
package) for its entire duration — not just around individual file
writes — released automatically when the run finishes, whether it
completes normally, is aborted, or crashes.

- If a second run (a manual invocation, or an overlapping
  `run_scheduler.py` tick) starts while another is still in progress, it
  **does not wait** — it logs a clear "another run is already in
  progress" message, makes no API calls, touches no output files, and
  exits immediately (`return 0`, since this is an expected skip, not a
  failure). The next scheduled run will simply pick things up normally.
- This matters more than it might look: the shared in-memory dedup set
  (see above) is built once per run, so two genuinely concurrent runs
  would each be working from their own snapshot and could independently
  decide the same post is "new," writing duplicate rows into
  `all_posts.jsonl`/`all_raw.jsonl`. The lock prevents that scenario
  entirely, rather than just preventing file-write collisions.
- The lock file lives inside `--logdir` (gitignored, like the rest of
  that directory) and is safe to ignore/delete manually if you ever find
  a stale one left behind by an unclean shutdown — the OS releases the
  underlying lock automatically when the process that held it exits, so
  this should not normally be necessary.

## Retrying transient network errors

A single API call to `keyword_search` can fail with a transient,
connection-level error (`httpx.TransportError` - connection timeouts,
DNS hiccups, momentary network congestion) rather than a real API
rejection. These are retried automatically, up to 2 extra attempts (3
total), 3 seconds apart, before being treated as a real failure - the
kind of blip that would very likely succeed if simply tried again a
moment later no longer permanently drops that keyword's data for the
whole run.

- Only network-layer errors are retried. `EDError` (quota exhausted, an
  expired/invalid subscription, a genuine API rejection) is **never**
  retried - those are often not transient, so retrying would just waste
  time hitting the same wall again. See "Handling a systemic API
  failure" above for how those are handled instead.
- If a keyword still fails after all retry attempts, behavior is
  unchanged from before: whatever was already fetched (if this happened
  on a later pagination page, not the first call) is saved normally, and
  the keyword's scrape stops there for this run - the same graceful
  degradation as always, just given a real chance to self-heal first.
- The retry count/delay (`NETWORK_ERROR_RETRY_LIMIT`,
  `NETWORK_ERROR_RETRY_DELAY_SECONDS` in `src/scraper.py`) aren't
  exposed as CLI flags - edit them directly if you want to tune them.
