# Snapchat Monitoring Pipeline: Architecture

Scope: `collectors/snap_search_scraper.py` (search and orchestration),
`collectors/snap_extractor.py` (page parsing and storage),
`utils/PipelineRunLogger.py`, `run_pipeline.py`, and how `main.py` runs them.
Run-status rules are described in more detail in `pipeline_status_changes.md`.

Written from the code on 2026-10-13. Figures marked *(observed)* come from the
`shaktidb_social` database on that date.

---

## 1. What it is

A scraper for **Snapchat Spotlight** (public short videos) that finds videos by
**keyword search**. It has two stages that use different tools:

1. **Discovery with Playwright.** Snapchat's search is a JavaScript page, so a
   real Chromium browser opens `snapchat.com/explore`, types the keyword into the
   search box, scrolls to load results, and collects every `/spotlight/` link.
2. **Metadata with plain HTTP.** Each Spotlight URL is a server-rendered page
   that embeds a `<script type="application/ld+json">` block. That is fetched with
   `requests` and parsed with BeautifulSoup. No browser is needed for this part.

There is no Snapchat API, and the pipeline never downloads video files. It stores
text and counts: title, caption, creator, hashtags, views, likes, comments,
shares, post date, and up to 20 embedded comments.

---

## 2. Components

| Piece | File | Responsibility |
|---|---|---|
| Orchestrator and search | `collectors/snap_search_scraper.py` | Loads keywords, picks the batch, drives the browser, runs the metadata phase, writes results, sets the run status |
| Page parser and storage | `collectors/snap_extractor.py` | Fetches a Spotlight page, extracts fields, detects language, writes JSONL, inserts into Postgres |
| Run logger | `utils/PipelineRunLogger.py` | Writes the run row to `snapchat_pipeline_runs`, counters, warning and error summaries, log file |
| DB config | `config/db.py` | SQLAlchemy engine (`SNAPCHAT_DB_*` env vars) and the `snapchat_posts` table definition |
| Scheduler (standalone) | `run_pipeline.py` | APScheduler job that launches the scraper as a subprocess |
| Setup | `setup_database.py` | Creates the tables |
| Keywords | `config/snapchat_keywords.json` | 528 keywords |
| Browser profile | `profiles/snapchat_001/` | Persistent Chromium profile (about 960 MB) |

```
                    +------------------------------+
                    | main.py (_snapchat_worker)   |   or   run_pipeline.py
                    +--------------+---------------+
                                   | python -m snapchat.collectors.snap_search_scraper
                                   v
        +------------------------------------------------------------+
        | snap_search_scraper.run_search_scraper()                   |
        |                                                            |
        |  1. load keywords, take batch of 25 (state/search_batch..) |
        |  2. load ALL existing spotlight_url values from Postgres   |
        |                                                            |
        |  SEARCH PHASE  (Playwright, one browser, sequential)       |
        |     for each of the 25 keywords:                           |
        |        open /explore -> type keyword -> Enter              |
        |        scroll 5x -> collect <a href=".../spotlight/...">   |
        |        skip URLs already in DB or seen this run            |
        |                                                            |
        |  METADATA PHASE  (requests, 12 threads)                    |
        |     for each new URL: GET page -> parse JSON-LD            |
        |        -> row (title, caption, creator, counts, comments)  |
        |                                                            |
        |  SAVE:  append JSONL  +  INSERT ... ON CONFLICT DO NOTHING |
        |  STATUS: SUCCESS / PARTIAL_SUCCESS / FAILED                |
        +------------------------------------------------------------+
                                   |
                                   v
      main.py merges output/snapchat_results_*.jsonl -> output/snapchat/snapchat_posts.json
                                   -> ingest.py -> translation -> embeddings
```

---

## 3. Tools and how they are used

| Tool | Role |
|---|---|
| **Playwright** (`sync_playwright`, Chromium) | Discovery only. `chromium.launch_persistent_context(user_data_dir=profiles/snapchat_001, headless=True, locale="en-US")`. The persistent profile keeps cookies and browser state between runs, so each run looks like a returning browser. One browser and one page are reused for all keywords in the run. |
| `requests` (shared `Session`, pool 16) | Fetches each Spotlight page. Chrome-124 User-Agent, `Accept-Language: en-US`, 30 s timeout, `raise_for_status()`. |
| `BeautifulSoup` + `lxml` | Parses the page: JSON-LD, `<title>`, `<meta name="description">`. |
| `langdetect` | Language of title + caption. Devanagari, Tamil, Telugu and Gurmukhi characters are extracted first so mixed English and Indic captions are detected by the Indic part. Returns `unknown` for text under 3 characters. |
| `concurrent.futures.ThreadPoolExecutor` | 12 workers (`MAX_WORKERS = 12`) for the metadata phase. The search phase is strictly sequential. |
| SQLAlchemy + `psycopg2` | Postgres access. Bulk `INSERT ... ON CONFLICT (spotlight_url) DO NOTHING`. |
| `APScheduler` | Standalone scheduling in `run_pipeline.py`. |
| `utils/PipelineRunLogger.py` | Run bookkeeping (see section 7). |

`requirements.txt` also lists `celery`, `redis`, `pandas` and
`lingua-language-detector`; the code paths above do not use them.

---

## 4. Frequency and keyword rotation

**Frequency: 25 keywords per run** (`KEYWORDS_PER_BATCH = 25`,
`snap_search_scraper.py:44`).

- Keywords come from `config/snapchat_keywords.json` (strings or objects with an
  `enabled` flag).
- The state file `state/search_batch_state.json` holds `{"current_batch": N}`.
- A run takes `keywords[N*25 : N*25+25]`, then stores `(N+1) % total_batches`.
- Total batches = `ceil(528 / 25)` = **22**, so one full rotation is 22 runs. The
  last batch holds 3 keywords (528 - 21 x 25).
- If a batch comes back empty, the counter resets to 0 and the first 25 keywords
  are used.

---

## 5. How a run works

### 5.1 Setup
1. Create `PipelineRunLogger("snapchat_keyword_monitor", "SPOTLIGHT")` and insert a
   `RUNNING` row.
2. Load keywords and select the batch. Fail the run if the keyword list is empty.
3. Load **every** `spotlight_url` from `snapchat_posts` into a set (about 15,400
   URLs *(observed)*) for duplicate detection.

### 5.2 Search phase (`scrape_search_term`, per keyword)
1. `page.goto("https://www.snapchat.com/explore", wait_until="commit",
   timeout=30000)`, then wait 4-6 s. If this fails, log
   **"Failed to open Snapchat Explore"** as an **error** and move on.
2. Click the "Search" placeholder box, clear it, **type the keyword
   character by character** (50-100 ms per key), wait 1-2 s, press Enter, wait
   4-6 s. If the search interaction fails, log a **warning** and skip the keyword.
3. **Scroll 5 times** (`mouse.wheel(0, 5000)`, 1-2 s between) to load more results.
4. Read every `<a>` on the page. Keep hrefs containing `/spotlight/`, make
   relative links absolute, and skip any URL already in the DB set or already
   seen this run.
5. New URLs become rows with `crawler_run_id`, `collected_at_utc`, `search_term`,
   `spotlight_url`, `anchor_text`.

The sleeps and typed input are there to look like a person; each keyword takes
roughly 20-30 seconds.

**Fail-fast rule:** if "Failed to open Snapchat Explore" happens for **more than 5
keywords in a row**, the run is marked `FAILED` (`MAX_CONSECUTIVE_OPEN_FAILURES`).
The remaining keywords are still attempted.

### 5.3 Metadata phase (`process_spotlight_url`, 12 threads)
For each new URL:
1. Strip the query string and trailing slash, then `GET` the page. A fetch failure
   is a **warning**; the URL is skipped.
2. `extract_json_ld_data` walks the JSON-LD `@graph`:
   - `SocialMediaPosting` gives the creator URL, `datePublished`, `commentCount`
     and up to **20 comments** (`TOP_COMMENT_LIMIT`).
   - `VideoObject.interactionStatistic` gives views (`WatchAction`), likes
     (`LikeAction`), comments (`CommentAction`) and shares (`ShareAction`).
3. Title comes from `<title>`, caption from `<meta name="description">`. Hashtags
   are `#word` matches in the caption.
4. If the creator is missing from the JSON-LD it is taken from the URL
   (`/@name/spotlight/`) and a **warning** is logged.
5. Language is detected with `langdetect`.
6. Any unexpected exception for a URL is logged as an **error** and that URL is
   skipped; the other URLs are unaffected.

There is **no age filter**: any new Spotlight result is kept (the `too_old`
counter exists in the schema but is never used).

### 5.4 Save
1. Append all rows to `output/snapchat_results_YYYY_MM.jsonl` (one file per
   month, thread-lock protected).
2. Insert in one batch: `INSERT ... ON CONFLICT (spotlight_url) DO NOTHING`.
   `rows_inserted` is the DB row count; duplicates are the difference.
   A failed batch insert is an error and aborts the run to `FAILED`.
3. Advance the batch state, then set the final status.

---

## 6. Run status

| Condition | Status |
|---|---|
| "Failed to open Explore" for more than 5 keywords in a row | `FAILED` |
| Errors recorded and **0 rows inserted** | `FAILED` |
| Errors recorded but **at least 1 row inserted** | `PARTIAL_SUCCESS` ("N rows inserted, M error(s) skipped") |
| Warnings only | `PARTIAL_SUCCESS` |
| Clean run | `SUCCESS` |
| Any unhandled exception in the run (for example a failed batch insert) | `FAILED` |

What counts as what: a failed search interaction, a failed page fetch, a missing
creator and an unparseable post date are **warnings**; failing to open Explore and unexpected
per-URL exceptions are **errors**. The ERROR log lines name the failing URL, and
the run ends with a single "Run marked ..." summary line.

This status logic was changed on 2026-10-13 (previously any error meant `FAILED`,
even with 143 rows inserted). See `pipeline_status_changes.md`.

---

## 7. Data model

**`snapchat_posts`** (`config/db.py`): `id`, `keyword`, `spotlight_url` (unique
conflict key), `platform`, `search_term`, `crawler_run_id`, `collected_at_utc`,
`title`, `caption`, `language`, `creator`, `view_count`, `likes`, `comments`,
`shares`, `comment_count`, `embedded_comments`, `top_comments` (JSONB),
`top_comments_text`, `hashtags`, `posted_at`, `scraped_at`, `scraped_at_utc`.
Embedding, search-vector and entity columns are managed elsewhere. *(observed)*
15,448 rows; 15,246 with a post date; 6,034 with a view count; 5,091 with embedded
comments. View and like counts are only stored when the page's JSON-LD includes
them.

**`snapchat_pipeline_runs`**: one row per run (`pipeline_name =
snapchat_keyword_monitor`). Columns include `status`, `status_message`,
`items_loaded`, `urls_discovered`, `urls_fetched`, `rows_collected`,
`rows_inserted`, `duplicates_skipped`, `login_pages`, `too_old`,
`search_duration_seconds`, `processing_duration_seconds`,
`average_fetch_seconds`, `warnings`, `warning_summary`, `errors`,
`error_summary`. This is what the dashboard and the alert emails read.
*(observed)* typical run: about 455 s average, 10 minutes for a full 25-keyword
batch, 140-370 rows inserted.

**State**: `state/search_batch_state.json` (rotation). **Logs**:
`logs/YYYY/MM/snapchat_keyword_monitor.log`.

---

## 8. Scheduling

| Setting | Value | Where |
|---|---|---|
| Keywords per run | **25** | `snap_search_scraper.py:44` |
| Standalone schedule | every **15 minutes** | `run_pipeline.py` (APScheduler, UTC, `max_instances=1`, `coalesce=True`, `misfire_grace_time=120`) |
| Subprocess time limit, standalone | 45 minutes | `SCRAPER_TIMEOUT_MINUTES` |
| Subprocess time limit, `main.py` | 45 minutes | `SNAPCHAT_SCRIPT_TIMEOUT_SECONDS` |
| Metadata threads | 12 | `MAX_WORKERS` |
| Scrolls per keyword | 5 | `max_scrolls=5` |

Under `main.py`, `_snapchat_worker` runs `python -m
snapchat.collectors.snap_search_scraper` as a subprocess, then merges the
`snapchat_results_*.jsonl` files into `output/snapchat/snapchat_posts.json`,
deduplicating on `spotlight_url` even when the scraper timed out or failed, so
partial batches are not lost.

`main.py` has no scheduler of its own: **the real frequency is how often
`main.py` is launched.** *(observed)* recent runs were roughly once a day around
10:00-12:00 IST, with two runs on 2026-10-13. At one run per day, a full
rotation of 22 batches takes about 22 days. The 15-minute figure applies only to
the standalone `run_pipeline.py`. A run of 25 keywords takes about 10 minutes, so
the 15-minute schedule leaves only a short gap between runs.

---

## 9. Fragility and notes

- **UI-driven discovery.** The search relies on a "Search" placeholder, the
  `/explore` page and `<a>` tags with `/spotlight/`. A Snapchat front-end change
  breaks discovery, usually showing up as "Failed to open Snapchat Explore" or
  zero URLs.
- **Persistent profile.** `profiles/snapchat_001` is 960 MB and holds the browser
  state. If it is deleted or corrupted the browser starts as a new visitor. A
  second profile, `snapchat_002`, exists but nothing in this folder's code uses it.
- **Headless Chromium** (the code comment still says "change back to True after
  testing", but it is already `True`).
- **Sparse counts.** Many pages lack interaction counts in JSON-LD, so about 60%
  of rows have no view count.
- **No recency filter.** Old Spotlight videos that surface in search are stored.
- **Duplicate check loads the whole URL set into memory** each run; this grows
  with the table (15.4k rows now).
- **Blank `<title>` pages** crashed the parser until 2026-10-13; it now stores an
  empty title.
- Page fetches have no retry: a transient failure skips that URL for the run. It
  can be found again on a later search because it was never stored.
