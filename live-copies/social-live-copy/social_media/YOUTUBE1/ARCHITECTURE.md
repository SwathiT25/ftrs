# YouTube Monitoring Pipeline: Architecture

Scope: the **v4** scripts in `YOUTUBE1/scripts/` as they run today
(`keywordScraper_v4.py`, `channel_monitor_v4.py`, `video_enricher_v4.py`).
The `*_v2.py` scripts, `oneoff_geopolitical_backfill.py` and the older
`readme.md` describe earlier iterations and are not covered here.

Written from the code on 2026-10-13. Figures marked *(observed)* come from the
`shaktidb_social` database on that date.

---

## 1. What it is

A scraper for YouTube that **does not use the YouTube Data API** (no key, no
quota). It talks to YouTube the way a browser does:

- it fetches ordinary web pages (`/results`, `/watch`, channel `/videos`) and
  reads the JSON blobs YouTube embeds in them (`ytInitialData`,
  `ytInitialPlayerResponse`);
- it calls YouTube's internal **Innertube** endpoint
  (`/youtubei/v1/next`) to page through comments and replies;
- it downloads transcripts from the **timedtext** endpoint, using a
  **PO token** from a local provider so YouTube accepts the request.

Everything is plain HTTP (`requests`). There is **no browser automation** in the
v4 path.

For each video it collects:

| Level | What |
|---|---|
| Video | title, description, channel, publish date, views, likes, comment count, duration, verified flag |
| Comment | text, author, likes, reply count, timestamps, whether it is a reply or from the creator |
| Transcript | full caption text, language, word and character counts |
| Derived | `importance_score` (0-100) and `importance_bucket` (HIGH / MEDIUM / LOW) |

---

## 2. Components

Three independent pipelines share one Postgres database and one set of output
files.

| # | Pipeline | Script | Input | Unit of work | DB `pipeline_name` |
|---|---|---|---|---|---|
| 1 | Keyword monitor | `keywordScraper_v4.py` | `config/youtube_keywords.json` (523 keywords) | one keyword | `keyword_monitor` |
| 2 | Channel monitor | `channel_monitor_v4.py` | `config/youtube_channels.json` (21 channels, all enabled) | one channel | `channel_monitor` |
| 3 | Video enricher | `video_enricher_v4.py` | `youtube_videos` rows with no transcript status | one video | `video_metadata_enricher` |

Pipelines 1 and 2 **discover** videos and collect comments. Pipeline 3
**enriches** the videos they stored (transcript, duration, importance).

```
                      +-----------------------------+
                      |   main.py  (_youtube_worker) |
                      +--------------+--------------+
                                     |
              +----------------------+----------------------+
              | (parallel threads)                          |
              v                                             v
   +----------------------+                     +----------------------+
   | 1. keywordScraper_v4 |                     | 2. channel_monitor_v4|
   |    70 keywords/run   |                     |    21 channels/run   |
   +----------+-----------+                     +----------+-----------+
              |                                            |
              |  upsert videos, then insert comments       |
              +----------------------+---------------------+
                                     v
                +--------------------------------------+
                | PostgreSQL: youtube_videos           |
                |             youtube_comments (FK)    |
                +------------------+-------------------+
                                   | rows where transcript_fetch_status IS NULL
                                   v
                     +---------------------------+      +--------------------+
                     | 3. video_enricher_v4      |<---->| PO-token provider  |
                     |    25 videos per batch    |      | 127.0.0.1:4416     |
                     +-------------+-------------+      +--------------------+
                                   | UPDATE youtube_videos
                                   | + merge into videos JSONL
                                   v
             output/youtube/*.jsonl  ->  ingest.py -> unified schema
```

---

## 3. Tools and how they are used

| Tool | Role |
|---|---|
| `requests` (one shared `Session` per script) | All HTTP. Chrome-137 User-Agent, `Accept-Language: en-US`. Connection pool sized `KEYWORD_WORKERS * 4` (32). The session first hits `youtube.com` to pick up cookies. |
| Page-embedded JSON | `extract_json()` finds `ytInitialData` / `ytInitialPlayerResponse` in the HTML and walks the braces to parse the object. `find_key()` searches the nested JSON for renderers (`videoRenderer`, `richItemRenderer`, `continuationItemRenderer`). |
| **Innertube** `POST /youtubei/v1/next?key=<INNERTUBE_API_KEY>` | Comment and reply paging. The API key and client version are read from the watch page HTML (`INNERTUBE_API_KEY`, `INNERTUBE_CLIENT_VERSION`); client is `WEB`. |
| **timedtext** (JSON3) | Transcript download. The caption track `baseUrl` is rebuilt with `fmt=json3`, `pot=<token>`, `potc=1`, `c=<clientName>`. |
| **PO-token provider** (`brainicism/bgutil-ytdlp-pot-provider`, Docker container `pot-provider`, port 4416) | `POST http://127.0.0.1:4416/get_pot` with the video id and Innertube context, returns a `poToken`. Cached per video within a run. Without it, timedtext requests are rejected. |
| `concurrent.futures.ThreadPoolExecutor` | Pipeline 1 runs 8 keyword workers (`KEYWORD_WORKERS = 8`). Pipelines 2 and 3 are sequential. |
| SQLAlchemy + `psycopg2` | Postgres access, `pool_pre_ping=True`. Batched inserts of 500 rows. |
| `python-dateutil` | Converts relative times ("3 days ago") to absolute dates for videos and comments. |
| `APScheduler` | Used only by the standalone cron wrappers (see section 7). |
| Cross-process file lock (`utils/jsonl_file_lock.py`) | Exclusive-create lock file so the three pipelines can append to or rewrite the same day's JSONL without clobbering each other. Steals locks older than 300 seconds. |
| `utils/PipelineRunLogger.py` | Writes one row per run to `pipeline_runs`, plus counters, warning and error summaries, and a log file. |

`requirements.txt` also lists `google-api-python-client`, `playwright`,
`googlesearch-python` and `ddgs`. The v4 scripts import none of them. They are
leftovers from earlier versions.

---

## 4. Pipeline 1: keyword monitor

**Frequency: 70 keywords per run** (`KEYWORDS_PER_RUN = 70`,
`keywordScraper_v4.py:68`).

### 4.1 Keyword rotation
- Keywords come from `config/youtube_keywords.json` (strings, or objects with an
  `enabled` flag). 523 keywords at the time of writing.
- The position is stored in `logs/hybrid_youtube_batch_state.json`
  (`{"start_index": N}`).
- Each run takes `keywords[start : start+70]`, then saves the next start, or `0`
  if it reached the end of the list.
- **The batch does not wrap around inside one run.** 523 = 7 x 70 + 33, so every
  eighth run processes only the last 33 keywords (this shows in the run
  history: `items_loaded` is 70 on most runs and 32 or 33 on some).
- One full rotation is 8 runs.

### 4.2 Per-keyword flow (`process_keyword`)

```
keyword
  |
  | 1. search_youtube(): GET /results?search_query=...  -> ytInitialData
  |      collect videoRenderer entries, dedupe, keep first 10
  v
10 candidate videos
  |
  | 2. skip any video_id already in logs/processed_keyword_videos.json
  |      (rolling 24h window, shared across threads under a lock)
  v
unseen videos
  |
  | 3. fetch_watch_metadata(): GET /watch?v=ID, sleep 2-6s between videos
  |      -> ytInitialPlayerResponse + ytInitialData: title, description, tags,
  |         channel, publish date, views, likes, comment count, verified
  v
videos with metadata
  |
  | 4. filter_recent_videos(): keep publish date within LOOKBACK_DAYS = 1
  |      (videos with an unparseable date are kept, not dropped)
  | 5. rank_videos(): score = 2*freshness + relevance + min(log10(views+1), 6)
  | 6. drop relevance < 1;  keep top 5 (MAX_VIDEOS_PER_KEYWORD_TO_COMMENT)
  v
up to 5 videos per keyword
  |
  | 7. fetch_comments(): Innertube /youtubei/v1/next, up to 100 top-level
  |      comments per video, up to 10 replies per comment; sleep 1-3s
  v
comment rows + video rows
```

**Scoring detail**
- *Relevance* (`relevance_score`): counts occurrences of the full keyword (each
  worth 3, if it has a space) and of each word longer than 3 characters (each
  worth 1) in title + description + tags.
- *Freshness* (`freshness_score`): 30 if under 1 hour old, 26 under 3 hours, 22
  under 6, 16 under 12, 10 under 24, 4 under 48, else 0. Publish dates are often
  date-only, so most kept videos fall in the 24-hour bands.
- The ranking is deliberately **recency-dominant**.

**Comment paging**: the first continuation token comes from the watch page's
`ytInitialData`. Each `/youtubei/v1/next` response is read from
`frameworkUpdates.entityBatchUpdate.mutations[].payload.commentEntityPayload`;
the next-page token comes from `continuationItemRenderer`. A set of seen tokens
guards against loops. Replies use a second token per comment
(`fetch_replies`). Comment dates are estimated from relative text
(`estimate_comment_date`).

### 4.3 Concurrency and writes
- 8 threads each run `process_keyword`. Shared structures (`processed_videos`,
  result lists) are guarded by locks.
- After all keywords finish, the main thread writes, in this order:
  1. `youtube_comments_YYYYMMDD.jsonl` (`save_results_jsonl`)
  2. `youtube_videos_YYYYMMDD.jsonl` (`save_videos_jsonl`)
  3. **videos upserted into `youtube_videos` first**
  4. **comments inserted into `youtube_comments` second**
- The order matters: `youtube_comments.video_id` has a foreign key to
  `youtube_videos(video_id)` (`ON DELETE CASCADE`).
- Comment inserts use `ON CONFLICT (comment_id) DO NOTHING`, so reruns are
  idempotent.

### 4.4 Status
`finish_failed` if no keyword completed; `finish_partial_success` if any
recoverable errors were logged; otherwise `finish_success`.

---

## 5. Pipeline 2: channel monitor

**Frequency: all 21 enabled channels on every run.** No rotation.

For each channel in `config/youtube_channels.json`:

1. `GET <channel>/videos` and parse `ytInitialData`. Take the 11-character
   `videoId` values from `richItemRenderer` entries, **latest 15**
   (`VIDEOS_PER_CHANNEL`).
2. Compare to `channel_history.json` (`{channel_id: [seen video ids]}`).
   - First time a channel is seen: **bootstrap**, all 15 are treated as new.
   - Afterwards: only ids not in the history are new.
3. For each new video: `fetch_watch_metadata`, skip if older than 1 day
   (`LOOKBACK_DAYS`), then `fetch_comments` (same Innertube paging as Pipeline 1).
   2-6 s sleeps between requests.
4. Videos that were skipped for age are still added to the history so they are
   not rechecked.
5. The history file is saved once at the end.

The theme filter (`THEME_FILTER_ENABLED`) is **off**: every recent video from a
monitored channel is kept, with `keyword_group` set to the channel name.

Writes follow the same order as Pipeline 1 (videos, then comments). Under `main.py`, comments go to `youtubeChannel_results_*.jsonl` (run
standalone, this script writes `youtube_comments_YYYYMMDD.jsonl` like Pipeline 1);
videos go to the shared `youtube_videos_YYYYMMDD.jsonl`.

---

## 6. Pipeline 3: video enricher

**Frequency: 25 videos per batch** (`BATCH_SIZE = 25`). `main()` loops over
batches until a batch loads zero rows, so one run drains the whole backlog (under
`main.py`, bounded by the 60-minute limit).

Selects `youtube_videos` rows `WHERE transcript_fetch_status IS NULL`. For each:

1. `fetch_watch_metadata`: duration, `captionTracks`, `INNERTUBE_CONTEXT`.
2. Choose the caption track: English if present, otherwise the first track.
3. `get_po_token`: ask the local POT provider for a token.
4. Download `timedtext` as JSON3 and flatten it to text (`parse_transcript_json3`).
   The **full transcript is stored**, no character cap.
5. Compute the importance score (below) and `UPDATE` the row. The enriched
   columns are also merged back into the day's `youtube_videos_YYYYMMDD.jsonl`
   under the file lock.

Requests use exponential backoff (1 s, 2 s, 4 s, 3 attempts) for timeouts,
connection errors and HTTP errors. 2-5 s sleep between videos.

**`transcript_fetch_status` values**

| Status | Meaning |
|---|---|
| `SUCCESS` | Transcript downloaded and stored |
| `NO_TRANSCRIPT` | No caption tracks, track without `baseUrl`, or empty transcript |
| `IP_BLOCKED` | HTTP 401, 403 or 429 on the timedtext request |
| `VIDEO_UNAVAILABLE` | HTTP 404, or the error text says the video is unavailable |
| `NETWORK_ERROR` | Connection reset or aborted, timeouts, DNS failures |
| `PROCESSING` | YouTube says the video is still being processed |
| `PRIVATE_VIDEO`, `VIDEO_REMOVED`, `COPYRIGHT_BLOCKED`, `AGE_RESTRICTED`, `COUNTRY_BLOCKED`, `GOVERNMENT_BLOCKED` | Permanent failures, classified from the error text |
| `ERROR` | Anything else |

Run with `--retry-ip-blocked` to reprocess only the retryable statuses
(`IP_BLOCKED`, `NETWORK_ERROR`, `PROCESSING`, `ERROR`); it reuses the stored duration and score and only
refetches the transcript.

**Importance score** (max 100):

```
relevance  = min(10 * occurrences of keyword words in title+description, 50)
engagement = min(3 * (log10(views+1) + log10(likes+1) + log10(comments+1)), 30)
duration   = min(duration_minutes / 3, 20)
score = relevance + engagement + duration
bucket = HIGH if score >= 80, MEDIUM if >= 50, else LOW
```

*(observed)* of 7,855 videos: 6,388 `SUCCESS`, 1,300 `NO_TRANSCRIPT`, 164
`NETWORK_ERROR`, 3 `ERROR`; buckets 1,146 HIGH / 4,756 MEDIUM / 1,953 LOW.

---

## 7. Scheduling and frequency

| Setting | Value | Where |
|---|---|---|
| Keywords per run | **70** | `keywordScraper_v4.py:68` |
| Channels per run | 21 (all) | `config/youtube_channels.json` |
| Videos per enrichment batch | 25 | `video_enricher_v4.py` |
| Standalone keyword schedule | every **15 minutes** | `hybrid_youtube_cron.py` (APScheduler, `max_instances=1`) |
| Standalone enricher schedule | every 15 minutes | `video_metadata_enricher_cron.py` |
| Standalone channel schedule | every 24 hours | `youtube_channel_cron.py` |
| Enricher time limit under `main.py` | 60 minutes | `YOUTUBE_PIPELINE3_TIMEOUT_SECONDS` |

`youtube_channel_cron.py` still points at `channel_monitor_v2` and the old
`youtube` package name, so it would not run the v4 monitor as written.

**How it actually runs.** The production path is `main.py`
(`_youtube_worker`), not the standalone cron wrappers:

1. Pipelines 1 and 2 start in **parallel threads**.
2. When both finish, Pipeline 3 starts in a daemon thread with a 60-minute
   limit and a 5-minute heartbeat log. If it times out it is abandoned and
   resumes from `transcript_fetch_status IS NULL` on the next run.
3. `main.py` redirects output into `output/youtube/` and dates the files in IST.

Because the unit of scheduling under `main.py` is "one full framework run",
**the real frequency is how often `main.py` is launched.** *(observed)* the
last runs were roughly once a day around 10:00-12:00 IST, with two runs on
2026-10-13 (11:29 and 12:29 IST). The 15-minute figure applies only to the
standalone wrapper scripts. At one run per day, one full keyword rotation of 8
runs takes about 8 days.

Videos older than 1 day are dropped and keyword results are deduplicated over a
rolling 24-hour window, so the pipeline is designed for frequent runs. With
daily runs, a video published and then pushed out of search results between runs
can be missed.

---

## 8. Data model

**`youtube_videos`** (`video_id` primary key): `keyword`, `channel_name`,
`channel_id`, `video_title`, `video_url`, `video_description`,
`video_published_at`, `published_time_text`, view/like/comment counts,
`video_duration_seconds`, `video_duration_minutes`, `is_verified`,
`scraped_at`, `ingested_at`, and the enrichment columns `transcript_available`,
`transcript_language`, `transcript_word_count`, `transcript_length_chars`,
`transcript_text`, `importance_score`, `importance_bucket`,
`transcript_fetch_status`, `transcript_error`, `last_transcript_attempt`,
`last_enrichment_attempt`, `updated_at`.

**`youtube_comments`** (`comment_id` primary key): `video_id` (FK to
`youtube_videos`), `parent_comment_id`, `is_reply`, `author_display_name`,
`author_channel_id`, `comment_text`, `like_count`, `published_at`, `updated_at`,
`is_edited`, `is_verified`, `is_creator`, `reply_count`, `scraped_at`,
`ingested_at`. *(observed)* about 218,600 comments.

**`pipeline_runs`**: one row per run of any of the three pipelines, with
counters, durations, warning and error summaries and a status message. This is
what the dashboard and alert emails read. *(observed)* averages over 14 days:
keyword monitor about 336 s, channel monitor about 581 s, enricher about 368 s.

**State files** (in `logs/` unless noted)

| File | Purpose |
|---|---|
| `hybrid_youtube_batch_state.json` | keyword rotation position |
| `processed_keyword_videos.json` | video ids seen in the last 24 hours (dedupe) |
| `../channel_history.json` | video ids seen per channel |
| `hybrid_youtube_monitor.log`, `video_metadata_enricher.log`, ... | text logs |

---

## 9. Output files

Under `YOUTUBE1/output/` standalone, or `output/youtube/` when run by `main.py`:

| File | Content |
|---|---|
| `youtube_comments_YYYYMMDD.jsonl` | comments from the keyword monitor |
| `youtubeChannel_results_*.jsonl` | comments from the channel monitor |
| `youtube_videos_YYYYMMDD.jsonl` | videos from both monitors, later rewritten with enrichment fields |

`ingest.py` reads the JSONL files (youtube and linkedin are the two "JSONL
directory" platforms) and loads them into the unified schema; comments and
replies go to `youtube_comments`, everything else to `youtube_videos`.

---

## 10. Error handling and fragility

- Every network call is wrapped; failures are logged to `PipelineRunLogger` as
  recoverable errors, and the run continues. A run only fails outright when
  nothing could be processed.
- Detection of blocks: the watch-page fetch prints `BLOCKED: unusual traffic` /
  `BLOCKED: captcha` if YouTube serves a challenge page, but does not stop.
- **The scraper depends on YouTube's page structure.** Renderer names,
  `ytInitialData` layout, the `commentEntityPayload` mutation format and the
  `INNERTUBE_*` strings can change without notice and silently produce zero
  results.
- The PO-token provider is a hard dependency for transcripts. If the container
  is down, transcript fetches fail (and get retried with `--retry-ip-blocked`).
- Publish dates from the watch page are often date-only, so the 1-day lookback is
  coarse.
- Comment dates are estimates derived from relative text.
