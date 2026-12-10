# LinkedIn Monitoring Pipeline: Architecture

Scope: `linkedin_pipeline_v5.py` (keyword monitor), `linkedin_source_monitor_v2.py`
(source monitor), their cron wrappers, and how `main.py` runs them.

Written from the code on 2026-10-13. Figures marked *(observed)* come from the
`shaktidb_social` database on that date.

---

## 1. What it is

A scraper for **public LinkedIn posts and articles** that uses **no LinkedIn
login, no LinkedIn API and no browser**. It works in two steps:

1. **Discover** post URLs by searching **DuckDuckGo** (the `ddgs` library) with a
   `site:linkedin.com/posts ...` query. LinkedIn's own search requires a login,
   DuckDuckGo does not.
2. **Fetch and parse** each URL with plain `requests`. LinkedIn serves a public,
   logged-out version of a post page that includes a `<script
   type="application/ld+json">` block with the post body, author, date,
   engagement counts and some comments. The parser reads that, with `<meta>`
   tags and visible text as fallbacks.

A second pipeline skips the search engine and reads a fixed list of LinkedIn
**company pages** directly.

What it does not do: log in, solve captchas, or scroll feeds. Pages that return
LinkedIn's login wall are counted and skipped.

---

## 2. Components

| # | Pipeline | Script | Input | Discovery method | DB `pipeline_name` |
|---|---|---|---|---|---|
| 1 | Keyword monitor | `linkedin_pipeline_v5.py` | `config/keywords.json` (530 keywords, 529 enabled) | DuckDuckGo search per keyword | `linkedin_keyword_monitor` |
| 2 | Source monitor | `linkedin_source_monitor_v2.py` | `config/linkedin_sources.json` (16 company pages) | Regex over company page HTML | `linkedin_source_monitor` |

Both reuse the same fetch, parse, filter and insert functions from
`linkedin_pipeline_v5.py` (the source monitor imports them), so a post looks the
same in the database whichever way it was found. Posts from the source monitor
carry `keyword = "SOURCE:<company name>"`.

```
                    +------------------------------+
                    | main.py (_linkedin_worker)   |
                    +--------------+---------------+
                                   |
            +----------------------+-----------------------+
            | runs as subprocess (45 min limit)            | runs as subprocess (20 min limit)
            v                                              v
 +---------------------------+                  +---------------------------+
 | 1. linkedin_pipeline_v5   |                  | 2. linkedin_source_monitor|
 |    50 keywords per run    |                  |    16 company pages       |
 +-------------+-------------+                  +-------------+-------------+
               |                                              |
   DuckDuckGo: site:linkedin.com/posts <kw> "<year>"          |  GET company page
   -> candidate post URLs                                     |  -> regex /posts/ URLs (max 10)
               |                                              |
               +----------------------+-----------------------+
                                      v
                     requests GET each post URL (8 threads)
                                      v
                    parse JSON-LD / og: meta / visible text
                                      v
              filters: login wall, relevance, age <= 14 days
                                      v
              INSERT linkedin_posts (ON CONFLICT DO NOTHING)
                           + append to linkedin_results_YYYYMMDD.jsonl
                                      v
                 main.py merges JSONL -> output/linkedin/ -> ingest.py
```

---

## 3. Tools and how they are used

| Tool | Role |
|---|---|
| `ddgs` (`DDGS().text(query, max_results=5)`) | DuckDuckGo metasearch, no API key. Returns title, snippet (`body`) and `href` per result. Used only in the keyword monitor. |
| `requests` (shared `Session`, pool 32) | Fetches every post and company page. Chrome-124 User-Agent, `Accept-Language: en-US`, 25 s timeout (30 s for company pages), follows redirects. |
| `BeautifulSoup` (`html.parser`) | Parses the page. Reads JSON-LD, `og:title`, `og:description`, `og:image`, `description` meta, and strips scripts and styles for the visible-text fallback. |
| `concurrent.futures.ThreadPoolExecutor` | 8 workers (`MAX_WORKERS = 8`) fetch and parse post URLs in parallel. Discovery itself is sequential (one DDG query at a time, 0.5 s pause). |
| `psycopg2` | Direct Postgres access, one connection per URL task. Credentials from `LINKEDIN_DB_*` env vars. |
| `APScheduler` | Only in the standalone wrappers (`linkedin_cron_runner.py`, `linkedin_source_cron.py`). |
| Cross-process file lock (`utils/jsonl_file_lock.py`) | Guards appends to the shared daily JSONL. |
| `utils/PipelineRunLogger.py` | One row per run in `linkedin_pipeline_runs`, counters, warning and error summaries, log file. |

---

## 4. Pipeline 1: keyword monitor

**Frequency: 50 keywords per run** (`LINKEDIN_KEYWORDS_PER_RUN = 50` in
`main.py:708`). The standalone `linkedin_cron_runner.py` uses a different
number: `KEYWORDS_PER_RUN = 10` (see section 7).

### 4.1 Keyword rotation
- Enabled keywords are read from `config/keywords.json` (529 of 530).
- The position is kept in `linkedin_keyword_state.txt` (a single integer).
- Each run takes 50 keywords starting at that index, **wrapping around the end of
  the list** (`(start + i) % len(keywords)`), then stores `start + 50`.
- The 50 keywords are written to `keywords_current_run.txt`, one per line, and
  the pipeline is started with `KEYWORDS_FILE` pointing at that file.
- One full rotation is 11 runs (529 / 50, rounded up).

### 4.2 Stage 1: discovery (`discover_urls`)
For each keyword the query is built by `build_queries`:

```
site:linkedin.com/posts <keyword> "<current year>"        (default strategy "year")
```

Other strategies via `LINKEDIN_SEARCH_STRATEGY`: `dual` (month-year query plus a
plain one) and `posts_only`. The keyword is deliberately **not quoted**, because
an exact-phrase match on a long keyword returns almost nothing.

Per result (max 5 per query, `LINKEDIN_MAX_RESULTS_PER_QUERY`):
1. Normalize the URL (lowercase host, strip query, fragment and trailing slash).
2. Keep only `linkedin.com` hosts.
3. Classify by path: `/posts/` = post, `/pulse/` = article, `/feed/update/` =
   feed_activity. Anything else is dropped.
4. Drop URLs already seen this run.
5. **Snippet relevance gate** (`is_relevant_snippet`): at least 30% of the
   keyword's significant words must appear in the DDG title + snippet.
   DuckDuckGo does not strictly honour `site:`, so loosely related results do
   get through.

Candidate URLs from all 50 keywords are collected before any page is fetched.

### 4.3 Stage 2: fetch, parse, filter, store (`process_url`, 8 threads)

```
candidate URL
  |
  | dedupe key = activity URN (urn:li:activity:NNN) or the URL
  |   - already seen this run?         -> duplicate_run
  |   - URN in DB (last 30 days)?      -> duplicate_db      (loaded once at start)
  v
GET page (requests)
  |
  | page <title> contains "sign up" / "login"?  -> login wall: counted, skipped
  v
extract_record():
  JSON-LD (Article / SocialMediaPosting / VideoObject)
    -> body, author, publish date (date_confidence = "exact"), reactions, comments
  fallbacks: og:title, og:description, <meta description>, visible text,
             author from title or URL, engagement counts from text
  also: title, hashtags, external links, og:image
  |
  v
content relevance gate:  >= 70% of keyword words in title + text + hashtags
  |
  v
age gate: posted within 14 days, date must be known, not in the future
  |
  v
INSERT ... ON CONFLICT DO NOTHING  -> inserted / insert_conflict
  |
  v (only if inserted)
append record to output/linkedin_results_YYYYMMDD.jsonl
```

Two relevance gates are used because the search snippet is cheap but loose (30%),
and the real page content is authoritative but only available after a fetch
(70%).

Keyword tokens keep hyphenated codes whole (`J-20`, `DF-21`) and drop words of
two letters or fewer and common stop words.

### 4.4 Status
The run ends with `finish_success` whenever it did not crash. Unlike the other
platforms, it never chooses `PARTIAL_SUCCESS` or `FAILED` from the error count:
per-URL exceptions are logged and counted in the run's `errors` column, but the
final status call is unconditional, so *(observed)* every recent run shows
`SUCCESS`. Only an unhandled exception in the thread pool ends in `finish_failed`.
DDG search and fetch failures are logged as warnings and do not count as errors.

---

## 5. Pipeline 2: source monitor

**Frequency: all 16 enabled sources on every run**, up to **10 posts per source**
(`MAX_POSTS_PER_SOURCE = 10`).

For each source in `config/linkedin_sources.json` (think tanks and institutes
such as ASPI, BIISS and China Beige Book):

1. `GET` the company page URL with `requests`.
2. Regex out `https://www.linkedin.com/posts/...` URLs from the HTML
   (including JSON-escaped `https:\/\/...` forms), normalize them, sort, keep
   the first 10.
3. For each URL: dedupe by activity URN within the run, skip if `post_url`
   already in the database, fetch the post, parse it with the same
   `extract_record`, apply the **age gate only** (no keyword gate, since there is
   no keyword), insert, and append to the JSONL.
4. 2-4 s random sleep between posts. Sequential, no threads.

The 10-per-source cap applies to URLs found on the page, before the duplicate and
age checks.

*(observed)* the source monitor accounts for about 1,017 of 5,537 stored posts.
Typical run: 90-ish URLs discovered, 12-46 fetched (the rest already in the DB),
8-42 inserted.

---

## 6. Data model

**`linkedin_posts`**

| Column | Notes |
|---|---|
| `id` | identity primary key |
| `post_url` | **unique**, not null |
| `keyword` | search keyword, or `SOURCE:<name>` |
| `content_type` | `post`, `article`, `feed_activity` |
| `title`, `author_page`, `main_text` | |
| `hashtags`, `external_links`, `comments` | JSONB |
| `media_url` | `og:image` |
| `posted_at` | timestamptz; index `ix_linkedin_posts_posted_at` |
| `date_confidence` | `exact` when JSON-LD gave a date, empty otherwise |
| `comment_count`, `reaction_count` | |
| `scraped_at`, `ingested_at` | |

The table is created by `ensure_schema` on startup. *(observed)* 5,537 posts
(4,255 posts, 1,282 articles); 5,166 with exact dates.

**`linkedin_pipeline_runs`**: one row per run of either pipeline. Besides the
common counters it tracks `urls_discovered`, `urls_fetched`, `login_pages`,
`too_old`, `insert_conflicts`, and search vs processing time. Used by the
dashboard and the alert emails. *(observed)* 14-day averages: keyword monitor
about 140 s, source monitor about 78 s.

**State files**: `linkedin_keyword_state.txt` (rotation index),
`keywords_current_run.txt` (this run's batch).

---

## 7. Scheduling and frequency

| Setting | Value | Where |
|---|---|---|
| Keywords per run, under `main.py` | **50** | `main.py:708` |
| Keywords per run, standalone runner | 10 | `linkedin_cron_runner.py:19` |
| Standalone keyword schedule | every **15 minutes** | `linkedin_cron_runner.py` (APScheduler, `max_instances=1`, `coalesce=True`) |
| Standalone source schedule | every 24 hours | `linkedin_source_cron.py` (`RUN_INTERVAL_HOURS = 24`) |
| Keyword monitor time limit under `main.py` | 45 minutes | `LINKEDIN_KEYWORD_TIMEOUT_SECONDS` |
| Source monitor time limit under `main.py` | 20 minutes | `LINKEDIN_SOURCE_TIMEOUT_SECONDS` |
| Max results per DDG query | 5 | `LINKEDIN_MAX_RESULTS_PER_QUERY` |
| Max post age | 14 days | `LINKEDIN_MAX_POST_AGE_DAYS` |
| Skip posts with unknown date | yes | `LINKEDIN_SKIP_UNKNOWN_DATES=1` |
| Snippet / content match ratio | 0.3 / 0.7 | `LINKEDIN_SNIPPET_MIN_MATCH_RATIO`, `LINKEDIN_CONTENT_MIN_MATCH_RATIO` |

**How it actually runs.** The production path is `main.py` (`_linkedin_worker`):
it builds the 50-keyword batch, runs the keyword monitor as a subprocess (killed
after 45 minutes), copies the day's JSONL into `output/linkedin/` (merging by
`post_url`), then runs the source monitor as a second subprocess (20 minutes).
Both pipelines therefore run once per `main.py` run. `main.py` has no scheduler
of its own: **the real frequency is how often `main.py` is launched.**
*(observed)* the last runs were roughly once a day around 10:00-12:00 IST, with
two runs on 2026-10-13 (11:29 and 12:29 IST). At one run per day, a full
rotation of 11 runs takes about 11 days; the standalone 15-minute schedule would
cover it in under 2 hours at 10 keywords per run.

---

## 8. Output and downstream

- Each inserted post is appended to `linkedIn/output/linkedin_results_YYYYMMDD.jsonl`.
- `main.py` merges these into `output/linkedin/` with the same file names,
  deduplicating by `post_url`, only when the keyword monitor exited cleanly.
- `ingest.py` loads the JSONL (linkedin and youtube are the "JSONL directory"
  platforms) into the unified schema, then translation and embedding run on the
  unified rows.
- The source monitor writes straight to Postgres and also appends to the same
  daily JSONL. `main.py` runs it after the merge step, so those lines reach
  `output/linkedin/` on the next run's merge.

---

## 9. Known issues and fragility

1. **Hashtag keywords were silently skipped (fixed 2026-10-13).** 67 of the 529
   enabled keywords begin with `#` (for example `#ChinaMyanmar`, `#BRI`). The
   per-run batch file is plain text, and its loader treated every line starting
   with `#` as a comment, so those keywords were dropped without a warning (this
   is why `items_loaded` was sometimes 46, 33 or 30 instead of 50). The loader in
   `linkedin_pipeline_v5.py` now treats only `# ` (hash plus space) or a bare `#`
   as a comment; `#BRI` is a keyword. Checked over a full 11-run rotation: 550 of
   550 batch slots load, and all 529 keywords are reachable.
1a. **Keywords the relevance gates cannot check.** `_significant_keyword_tokens`
   uses `\w+`, which does not match the combining vowel signs in Burmese and
   Indic scripts, so those keywords reduce to fragments of one or two characters
   and are discarded. With no tokens, both relevance gates accept every result.
   63 enabled keywords are affected (24 Burmese hashtags and 39 Hindi, Bengali
   and other non-Latin keywords). DuckDuckGo returns mostly unrelated English
   posts for them, which are stored if they are under 14 days old. Before the
   hashtag fix the 24 Burmese ones were dropped by accident; they now run.
2. **DuckDuckGo is an unofficial dependency.** `ddgs` scrapes DuckDuckGo; it can
   be rate-limited, return fewer results, or change behaviour. Search failures
   are logged and skipped per query, so a blocked run produces zero URLs while
   still showing `SUCCESS`.
3. **Coverage is limited to what DuckDuckGo has indexed.** Posts that are new,
   or not indexed, are not found. Each query returns at most 5 results.
4. **Login walls.** LinkedIn can serve a login page instead of a post. These are
   counted in `login_pages` and skipped. Heavy fetching from one IP raises the
   rate.
5. **Dates depend on JSON-LD.** Posts without a parseable date are dropped
   (`SKIP_UNKNOWN_DATES=1`), so some valid recent posts are lost.
6. **`SUCCESS` is almost unconditional** for the keyword monitor, so the dashboard
   and alert emails will not flag a run that found nothing.
7. The 14-day window plus a 30-day duplicate lookback assume frequent runs; the
   rotation speed under daily runs means each keyword is revisited only every
   ~11 days.
