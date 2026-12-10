# mainPipeline — how `main.py` runs the whole social-media pipeline

Written 2026-10-31 from a line-by-line read of `social_media/main.py` (6,524 lines), `main12.py`,
`ingest.py`, `run_translation.py`, `embed_and_index.py`, `db_scripts/run_all.py` and
`backend/log_pipeline_step.py`. Every number (timeouts, batch sizes, file names) is taken from the
code as it stands today.

---

## 1. The 30-second picture

`main.py` is **not a scraper**. It is an **orchestrator**. One run does five things, in this order:

```
 ┌──────────────────────────────────────────────────────────────────────────────┐
 │ python main.py                                                               │
 │                                                                              │
 │ 0. single-instance lock (main.lock) + PipelineLogger row (pipeline_process_logs)
 │                                                                              │
 │ 1. SCRAPE  — 17 worker processes started in parallel, one per platform       │
 │      Facebook Instagram Reddit LinkedIn YouTube Pinterest Snapchat Telegram  │
 │      WhatsApp Twitter Mastodon TruthSocial TikTok BaiduVideo BaiduImage      │
 │      BaiduTieba X_Crawler                                                    │
 │      each worker = run that platform's own scraper (subprocess or import)    │
 │                    → merge its result into  output/<platform>/…             │
 │      main.py waits (join) for ALL 17 to exit                                 │
 │                                                                              │
 │ 2. DB CLEANING  — db_scripts/run_all.py   (text-cleaning triggers + backfill)│
 │ 3. INGEST       — ingest.py               (output/ + mapping/ → Postgres)    │
 │ 4. TRANSLATION  — run_translation.py      (language detect → translate)      │
 │ 5. EMBEDDING    — embed_and_index.py      (bge-m3 vectors → FAISS index)     │
 │                                                                              │
 │ release lock                                                                 │
 └──────────────────────────────────────────────────────────────────────────────┘
```

Key design rules that explain almost every line of the file:

* **Isolation** — every platform lives in its own `multiprocessing.Process` with its own log file. A crash,
  hang or missing folder in one platform never stops the other 16.
* **Self-contained platform projects** — each platform has its own folder (own scraper, own `config/`, own
  `.env`, own rotation state). `main.py` does **not** reimplement any scraping; it only launches the
  project's entry point and then collects its output.
* **Everything funnels through `output/`** — whatever the platform scraper writes in its own folder is
  merged (deduplicated) into `social_media/output/<platform>/…`. `ingest.py` reads only from there.
* **Best-effort everywhere** — a failed scraper is logged and skipped; the later stages (clean → ingest →
  translate → embed) still run, each in its own `try/except`, so one failing stage never blocks the next.

### Two entry points exist

| File | What it does | Who runs it |
|---|---|---|
| `main.py` | One full pass (scrape → clean → ingest → translate → embed), then exits. | Manual / cron |
| `main12.py` | Imports `main.py` as module `m` and **loops it every 60 minutes**, with a hard 50-minute cap on the scraping phase. Re-uses all of `main.py`'s workers and stages. | **This is what actually runs on the server** (`bash -c 'while true; do python3 main12.py; sleep 3600; done'`) |

Both take the same `main.lock`, so they can never run at the same time. See §11 for `main12.py`.

---

## 2. Start-up of `main.py` (module level, lines 616–975)

1. **Imports** stdlib (`multiprocessing`, `subprocess`, `threading`, `queue`, `importlib`, …) and `python-dotenv`.
2. **`BASE_DIR`** = the folder containing `main.py` (`social_media/`). Every path below is built from it, so the
   script works from any current directory (cron/nohup safe).
3. **`backend.log_pipeline_step.PipelineLogger`** is imported from the sibling `backend/` project. `main.py`
   prepends `BASE_DIR.parent` to `sys.path` so `from backend.log_pipeline_step import PipelineLogger` resolves.
4. **`OUTPUT` dict** — the 17 destination folders under `output/`:
   `facebook, instagram, reddit, linkedin, youtube, pinterest, snapchat, telegram, whatsapp, twitter, mastodon,
   truth_social, tiktok, baidu_video, baidu_image (→ output/BaiduImage), baidu_tieba (→ output/BaiduTieba),
   x_crawler (→ output/x-crawler)`.
5. **Switches** for the post-scrape stages — all `True`: `RUN_INGEST_AUTOMATICALLY`,
   `RUN_DB_CLEANING_AUTOMATICALLY`, `RUN_TRANSLATION_AUTOMATICALLY`, `RUN_EMBEDDING_AUTOMATICALLY`.
6. **Per-platform constants** — project folder, script name, timeout, output filename, dedupe key (§5).
7. **`create_folders()`** creates every `output/<platform>/` folder, `logs/`, and `telegram/`.
8. **`setup_logger(name, file)`** builds one logger per platform: INFO level, writes to `logs/<name>.log` **and**
   stdout, format `time | LEVEL | name | message`. `propagate=False` on purpose — `video_enricher_v4.py`
   calls `logging.basicConfig()` at import time, and without this every platform's lines would leak into
   `YOUTUBE1/logs/video_metadata_enricher.log`.

Special CLI mode: `python main.py --pinterest-login` opens Pinterest's persistent browser profile in a
**visible** browser so a human can log in by hand. It does not run any platform and does not take the lock.

---

## 3. The orchestrator: `main()` step by step (line 6207)

```
main()
 ├─ if argv[1] == "--pinterest-login": _pinterest_manual_login(); return
 ├─ create_folders()
 ├─ log = setup_logger("main", logs/main.log)
 ├─ lock_fp = _acquire_lock()                     ← non-blocking flock on main.lock
 │     └─ None?  log "Another main.py run is already in progress" and EXIT (no run, no overlap)
 ├─ log a startup banner: one long line per platform (project folder, #enabled keywords/profiles,
 │   output file, timeouts)
 ├─ sys.path.insert(0, BASE_DIR)
 ├─ run_id = "run-" + 8 hex chars ;  PipelineLogger(run_id, platform="all")   ← INSERTs the DB row
 ├─ workers = [("Facebook", _facebook_worker, out_dir), … 17 entries …]
 ├─ pipeline_logger.start_scraping()
 ├─ for each worker: multiprocessing.Process(target=worker, args=(out_dir,), daemon=False).start()
 ├─ for each process: proc.join()                 ← waits for ALL (no timeout in main.py itself)
 │     exitcode 0 → "finished cleanly";  else → scraping_had_failure = True
 ├─ pipeline_logger.finish_scraping(status = PARTIAL_SUCCESS if any failure else SUCCESS,
 │                                   items_collected = _count_scraped_items())
 ├─ _run_db_cleaning_stage(log)
 ├─ _run_ingest_stage(log)
 ├─ pipeline_logger.start_translation();  _run_translation_stage(log);  pipeline_logger.finish_translation(...)
 ├─ pipeline_logger.start_embedding();    _run_embedding_stage(log);    pipeline_logger.finish_embedding(...)
 │        (finish_embedding also closes the overall row: finished_at, total duration, overall_status)
 ├─ log "Full run complete in N minutes"
 └─ finally: _release_lock(lock_fp)
```

### 3.1 The single-instance lock

* `main.lock` is opened and locked with `fcntl.flock(LOCK_EX | LOCK_NB)` (`msvcrt.locking` on Windows).
* If another run holds it, the new run **exits immediately** instead of overlapping. This exists because
  overlapping runs used to starve YouTube Pipeline 3 and the channel monitor.
* The lock file contains the PID and an IST timestamp. On clean exit it is unlocked and deleted.
  If a crashed run left a stale file the OS lock is already gone, so the next run simply acquires it.

### 3.2 Start method and workers

Workers are plain `multiprocessing.Process` objects (`daemon=False`) started back-to-back, so **all 17 begin
at the same moment**. On Linux the default start method is `fork`, so each child inherits `main.py`'s module
globals (this matters for `main12.py`, which patches the timeout globals before forking — §11).

### 3.3 `PipelineLogger` — the dashboard's run record

`backend/log_pipeline_step.py` writes **one row per run** into Postgres table `pipeline_process_logs`
(`run_id` unique). The row is created when the logger is constructed (`overall_status='RUNNING'`) and updated at
each stage:

| Call | Columns set |
|---|---|
| `start_scraping / finish_scraping(status, items_collected)` | `scraping_started_at / finished_at / duration / status / items_collected` |
| `start_translation / finish_translation(status, items_processed)` | `translation_*` |
| `start_embedding / finish_embedding(status, vectors_generated)` | `embedding_*` **and** the overall row (`finished_at`, `total_duration_seconds`, `overall_status`) |

`overall_status` = `FAILED` if any stage failed, `PARTIAL_SUCCESS` if any stage was skipped/missing, else
`SUCCESS`. All DB writes are best-effort (failure is printed and swallowed). The backend's "process pipeline"
dashboard card reads this table. A run that dies mid-way leaves its row `RUNNING` forever.

`items_collected` is `_count_scraped_items()`: it counts every record in every `*.json` / `*.jsonl` directly
inside each `output/<platform>/` folder (top-level files only). That is why nothing that must *not* be counted
(e.g. the X-Crawler cursor state) is stored under `output/`.

---

## 4. Four ways a worker integrates a platform

Every worker has the same shape:

```
_<platform>_worker(output_folder):
    log = setup_logger("<platform>", logs/<platform>.log)
    1. find the project folder          → missing? log error, return (exit 0, platform skipped)
    2. check required config / session  → missing? log error, return
    3. preload/force the platform's .env into the environment
    4. RUN the platform's scraper       → returns True/False (never raises)
    5. MERGE the scraper's output into output/<platform>/   (even after a failed run, so partial
                                                             progress is not stranded)
    6. log success / warning, return
```

What differs is step 4. There are four patterns:

### Pattern A — standalone subprocess (most platforms)

```python
proc = subprocess.Popen([sys.executable, "-u", script], cwd=<project>, stdout=PIPE, stderr=STDOUT,
                        text=True, env={**os.environ, "PYTHONUNBUFFERED": "1"})
for line in proc.stdout:
    log.info("[Platform] %s", line)          # child's output is mirrored into logs/<platform>.log
    if timeout exceeded: proc.kill(); break  # hard timeout
```

* `-u` + `PYTHONUNBUFFERED=1` so output streams live.
* Child's stdout and stderr are merged and copied line by line into `logs/<platform>.log`.
* A non-zero exit or a timeout returns `False`; the worker logs a warning and still runs the merge step.
* Used by: Facebook (×2), Instagram (×2), LinkedIn (×2), Pinterest, Snapchat, Mastodon, Truth Social, TikTok,
  Twitter (old path), Baidu Video, Baidu Image (×2), Baidu Tieba, X-Crawler (×N chunks).
* Note: the timeout check runs when a *new line arrives*; a child that prints nothing for hours is only caught
  by `main12.py`'s outer kill (WhatsApp and X-Crawler use their own timer/queue to avoid this).

### Pattern B — in-process import in a bounded daemon thread (Reddit, Telegram)

```python
sys.path.insert(0, <project>); os.chdir(<project>)   # Reddit only
import reddit_data                                    # / telegram_pipeline
thread = Thread(target=lambda: module.run(output_folder, logger=log), daemon=True); thread.start()
while waited < timeout: done.wait(heartbeat)         # heartbeat log every 15 min (Reddit) / 5 min (Telegram)
```

* The scraper's `run(output_folder, logger)` function is called directly, sharing the worker's logger.
* If the timeout expires the thread is abandoned (daemon) and the worker moves on.
* **Reddit** needs extra glue (`_reddit_prepare_env`, `_reddit_run_module`): it loads `reddit/.env` then root
  `.env`; if `ENSEMBLEDATA_TOKEN` is missing it borrows it from `twitter/.env` or `tiktok/.env` (same
  EnsembleData account); it fills `DB_*` from `PG_*`/`PG*`; it sets `REDDIT_TABLE=reddit_ensembledata_seen`
  so the scraper's own dedupe table does not collide with the real `reddit_posts` table; and it
  **monkey-patches `reddit_data._load_config`** to inject every enabled keyword from
  `reddit/config/keywords.json` (grouped by `group`) because `reddit/config.json` has no `ensembledata` block.
* **Telegram** (`_telegram_run_module`): sets `POSTGRES_SCHEMA` (default `public`; the vendored module uses it
  but never defines it), evicts any stale cached copy of `telegram_pipeline`, imports it and calls `run()`.
  It writes `output/telegram/telegram_posts.json` itself, so there is **no merge step**.

### Pattern C — several pipelines inside one worker (YouTube)

`_youtube_worker` imports three modules from the `YOUTUBE1` package and calls their `main()`:

```
Pipeline 1 keywordScraper_v4  ─┐ run CONCURRENTLY (two threads, I/O bound)
Pipeline 2 channel_monitor_v4 ─┘
         │ both finished (join)
         ▼
Pipeline 3 video_enricher_v4   runs AFTER 1 and 2 (daemon thread, 5-min heartbeat, 60-min cap)
```

Glue (`_yt_alias_package`, `_yt_run_pipeline`, `_yt_make_jsonl_saver`):

* `_yt_alias_package` loads `YOUTUBE1/.env`, evicts stale module copies, imports package `YOUTUBE1` and
  registers it in `sys.modules["youtube"]` too, because some vendored files still import `youtube.*`.
* `_yt_run_pipeline` imports the module, applies **patches** (`setattr` on the module) and calls `main()`;
  it logs a warning if a patch target did not already exist (patch may have no effect).
* Patches: `OUTPUT_DIR → output/youtube/`; `save_results_jsonl → _yt_make_jsonl_saver(...)`, which appends to
  `output/youtube/<prefix>_YYYYMMDD.jsonl` dated in **IST** (Asia/Kolkata) instead of the module's UTC date
  (prefix `youtube_comments` for P1, `youtubeChannel_results` for P2).
* **Not patched on purpose:** `insert_comments` (writes `youtube_comments`, `ON CONFLICT DO NOTHING`) and
  `upsert_video_metadata` (writes `youtube_videos`). Pipeline 3 *needs* those DB rows: it `SELECT`s
  `youtube_videos WHERE transcript_fetch_status IS NULL`, fetches transcript/duration/score, `UPDATE`s the
  rows and merges them back into `youtube_videos_YYYYMMDD.jsonl`. Running it concurrently with 1/2 could find
  0 rows and exit at once.
* `strip_argv=True` for Pipeline 3 only: `video_enricher_v4` calls `argparse.parse_args()` at import time and
  would choke on `main.py`'s own argv. It must stay opt-in (P1/P2 share `sys.argv` as threads).
* Output files in `output/youtube/`: `youtube_comments_*.jsonl`, `youtube_videos_*.jsonl`,
  `youtubeChannel_results_*.jsonl`. Because the scrapers also write straight to Postgres and `ingest.py`
  later re-reads the JSONL with `ON CONFLICT … DO NOTHING`, nothing is double counted.
* After P1+P2 the worker logs, per file prefix, whether today's file exists and how many lines it has.

### Pattern D — platforms with special process control

* **WhatsApp** (`_whatsapp_run_script`) — Selenium/WhatsApp Web. The scraper normally loops forever on its own
  schedule, so `main.py` reads its stdout on a **background reader thread + queue** (timeout re-checked every
  1 s even if the child is silent), waits for the text **`CRAWL COMPLETED`**, then sends **SIGINT** and waits 30 s
  for a clean exit (scheduler shutdown + `driver.quit`), else kills the whole process tree.
  After the child exits it sweeps for any Chrome/chromedriver still holding `chrome_profile/`
  (`_whatsapp_kill_chrome_profile`). Hard timeout 130 min. It starts the child in its own session
  (`start_new_session=True`) so it can be killed as a tree. Detects "startup crash in <10 s with no output" and
  "first run, headless, no `chrome_profile/` → QR login will time out" and logs actionable errors.
* **Baidu Image** — two subprocesses in sequence: `run.py` (scrape, never touches the DB), then
  `push_to_db.py` (24 h dedup, DB insert, writes the run row). Step 2 runs even if step 1 failed (it retries
  older pending files). The set of pending summary files is captured **before** the push (the push renames
  pushed files to `*.done`).
* **X-Crawler** — the targets (keywords/usernames/URLs from `x-crawler/config/keywords.json`) are crawled in
  **chunks of 25** with a round-robin cursor kept in `logs/x_crawler_state.json`; each chunk gets its own
  generated config (`logs/x_crawler_chunk_config.json`) so the project's own `config/` is never edited. No new
  chunk starts with <5 min of the 45-min budget left; a crashed chunk stops the loop and the cursor stays on it.
* **Pinterest** — if no `DISPLAY` is set, the scraper is launched under **`xvfb-run -a`** so it can run headed
  (headless Chromium was being distrusted by Pinterest right after a valid login).

---

## 5. Platform-by-platform reference

Timeouts are the values in `main.py`. `main12.py` lowers them (§11). "Dedupe" is the key used when merging
into `output/`; `ingest.py` then upserts into the DB table shown.

| # | Worker | Project folder | What is run | Pattern | main.py timeout | Input / rotation | Output merged into `output/…` | Dedupe | DB table (via ingest) |
|---|---|---|---|---|---|---|---|---|---|
| 1 | Facebook | `facebook/` | P1 `src/facebook_data.py` (Apify keyword search) then P2 `src/facebook_profile_data.py` (Apify per-profile) | A ×2, sequential | 30 + 30 min | `config/config.json` (rotates `KEYWORDS_PER_RUN`), `config/facebook_profile.json` (rotates `PROFILES_PER_RUN`) | `facebook/facebook_trending_posts.json`, `facebook_profile_posts.json` (copied from `facebook/data/`) | `url` | `facebook_posts`, `facebook_profile_posts` |
| 2 | Instagram | `Instagram/` or `instagram/` | P1 `src/instagram.py` (hashtags, 5/run) then P2 `src/monitor_profiles.py` (profiles, 2/run) | A ×2, sequential | 45 min **each** | needs `data/sessions/session.json` (made by `src/save_session.py`); state in `data/states/` | `instagram/instagram_posts.json`, `profile_posts.json` (from `data/output/`) | `post_url` | `instagram_posts` |
| 3 | Reddit | `reddit/` | `reddit_data.run()` (EnsembleData keyword search, last 24 h, top 500/run) | B (thread) | 7 h (heartbeat 15 min) | `config/keywords.json` (all enabled keywords, every run) | `reddit/reddit_posts.json` written directly by the scraper | `id` via DB table `reddit_ensembledata_seen` | `reddit_posts` |
| 4 | LinkedIn | `linkedin/` or `linkedIn/` | P1 `linkedin_pipeline_v5.py` (keywords) then P2 `linkedin_source_monitor_v2.py` (sources, DB-only) | A ×2, sequential | 45 + 20 min | `config/keywords.json`; **50 keywords/run**, cursor in `linkedin_keyword_state.txt`; batch written to `keywords_current_run.txt` and passed as env `KEYWORDS_FILE` | `linkedin/linkedin_results_*.jsonl` (each file merged in place) — P2 has no JSONL | `post_url` | `linkedin_posts` |
| 5 | YouTube | `YOUTUBE1/` | P1 `keywordScraper_v4`, P2 `channel_monitor_v4` (parallel), then P3 `video_enricher_v4` | C | P3: 60 min; P1/P2: none | `config/youtube_keywords.json`, `config/youtube_channels.json` | `youtube/youtube_comments_*.jsonl`, `youtube_videos_*.jsonl`, `youtubeChannel_results_*.jsonl` (IST dates) | DB `ON CONFLICT` | `youtube_videos`, `youtube_comments` |
| 6 | Pinterest | `pinterest/` | `pinterest_daily_scraper_v2.py` (Playwright, one shared persistent profile) | A (+xvfb) | 30 min | `config/keywords.json`, rotation in `pinterest_keyword_state.txt` | `pinterest/pinterest_posts.json` (from `pinterest_results_*.jsonl`) | `pin_id` | `pinterest_posts` |
| 7 | Snapchat | `snapchat/` | `python -m snapchat.collectors.snap_search_scraper` (cwd = `social_media/`) | A | 45 min | `config/snapchat_keywords.json`, 1 batch/run, `state/search_batch_state.json` | `snapchat/snapchat_posts.json` (from `output/snapchat_results_*.jsonl`) | `spotlight_url` | `snapchat_posts` |
| 8 | Telegram | `telegram/` | `telegram_pipeline.run()` (Telethon) | B (thread) | 2 h (heartbeat 5 min) | `config/config.json`, needs `session.session`; batch cursor `batch_state.json` | `telegram/telegram_posts.json` written directly (accumulated) | DB `(channel_id, message_id)` | `telegram_posts` |
| 9 | WhatsApp | `Whatsapp/` or `whatsapp/` | `whatsapp_scraper.py` (Selenium) | D | 130 min hard | `config/whatsapp_channels.json` (fallback `config.json`) | `whatsapp/whatsapp_posts.json` (scraper's own file is `whatsapp/output/whatsapp-data.json`, renamed on merge) | `message_id` | `whatsapp_posts` |
| 10 | Twitter | `twitter/` (old) / `Official_Twitter/` (new, `main12.py`) | `src/main.py` of `twitter/` (EnsembleData) in `main.py`; `Official_Twitter` `src.run_daily` in `main12.py` | A | 45 min | `usernames.json` (old) / `monitor_targets` table (new) | `twitter/tweets.json`, `profiles.json` (copy, old path only) | n/a (full dataset copy) | `twitter_posts`, `twitter_profiles` |
| 11 | Mastodon | `Mastodon_Social/` | `src/mastodon.py` (public hashtag timelines) | A | 20 min | `config/hashtag.json`, cursor `log/batch_cursor.json` | `mastodon/mastodon_posts.json` (from `output/output.jsonl`) | `id` | `mastodon_posts` |
| 12 | TruthSocial | `truth_social/` | `collector.py --mode live --no-warp` | A | 60 min | `config/keywords.json` (every topic every run) | `truth_social/truthsocial_posts.json` (all `output/<topic>/posts.json`) | `post_id` | `truthsocial_posts` |
| 13 | TikTok | `tiktok/` | `python -u -m src.main` (cwd `tiktok/`) | A | 45 min | `config/keywords.json`, batch cursor `progress.json` | `tiktok/tiktok_posts.json` (from `output/all_posts.jsonl`, `keyword_id` dropped) | `post_id` | `tiktok_posts` |
| 14 | BaiduVideo | `BaiduVideo/` | `python src/baidu_video_data.py` (Playwright / Haokan, via WARP proxy) | A | 90 min | `keywords/*.json`; exit 0 ok / 1 failed / 3 partial | `BaiduVideo/baidu_video_posts.json` (last 7 days of `data/baidu_video_posts.jsonl`) | `url` (falls back `videoUrl`, `link`) | `baidu_video_posts` |
| 15 | BaiduImage | `BaiduImage/` | `run.py` then `push_to_db.py` | D (two steps) | 25 + 15 min | `config/keywords.json` (translated to Chinese) | `BaiduImage/baidu_images.json` — **replaced** each cycle | `(run_id, image_hash)` | `baidu_images` |
| 16 | BaiduTieba | `BaiduTieba/` | `python src/baidu_tieba_data.py` (aiotieba; WARP SOCKS5 via a runtime shim, framework DB pinned, crawl stops itself 5 min before the cap) | A | 65 min (48 under main12) | `config/zh_keywords.json` (forums + keywords), `config/config.json` | `output/BaiduTieba/baidu_tieba_posts.json` — **replaced**, last 7 days of `data/YYYY-MM/…` | `url` | `baidu_tieba_posts` |
| 17 | X_Crawler | `x-crawler/` | `python main.py --config <chunk>` (Playwright, x.com) | D (chunks) | 45 min budget | `config/keywords.json` (usernames/keywords/urls), cookies `X_AUTH_TOKEN`/`X_CT0` or `config/storage_state.json` | `x-crawler/x_posts.json` — merged from new `tweets_*.jsonl` exports, last 7 days | tweet `id` (newest wins) | `x_posts` |
| 18 | KashmirFight | `kashmirfight/` | none — data-drop: the Windows-only Element Desktop collector is not launched; the operator copies its `all_data.json` into `kashmirfight/` | — | seconds | `kashmirfight/config/rooms.json` (rooms; used by the collector) | `output/kashmirfight/kashmirfight_posts.json` — **replaced**, one record per `dedupe_key` (whole archive) | `dedupe_key` | `kashmirfight_posts` |
| 19 | RocketChat | `RocketChat_Research_Collection_Final/` | `python scrape_other_channels.py` (Rocket.Chat REST API, full history of `channels.py`; launched only with `ROCKET_AUTH_TOKEN`/`ROCKET_USER_ID` in the project `.env` and when its data file is > 6 h old) | A | 45 min (48 under main12) | `channels.py` | `output/RocketChat_Research_Collection_Final/rocketchat_messages.json` — **accumulated** (one record per `message_id`), replaced each cycle | `message_id` | `rocketchat_messages` |

Notes per platform (things the code does that the table can't show):

* **Facebook** — `_facebook_load_env` preloads `facebook/.env` (`override=False`) before launching either script,
  because `FacebookPipelineRunLogger` computes its root `.env` path one `.parent` too far and would otherwise
  silently write nothing to `facebook_pipeline_run`. The two pipelines are independent: if P1 fails, P2 still runs.
* **Instagram** — scripts are self-locating (paths resolved from `__file__`), `cwd` is only for consistency.
* **LinkedIn** — the "next batch" logic wraps around the list with modulo and writes the new cursor *before*
  the run, so a failed run still advances the rotation. P2 (source monitor) writes straight to Postgres.
* **Mastodon** — same logger-path bug shape as Facebook (and the file is named `env`, no dot), fixed by
  preloading `Mastodon_Social/env`. The scraper has its own lock file (`log/collector.lock`).
* **Truth Social** — no proxy and no RSS leg (`--no-warp`); the scraper already upserts to `truthsocial_posts`
  itself, so the merge + ingest is an idempotent re-upsert.
* **Baidu Video / Image / Tieba / X-Crawler** — `_…_env()` copies `os.environ` and then **forces every non-empty
  value from the project's own `.env` on top**, so another platform's `DB_*`/token can never shadow it.
  The workers also refuse to launch the scraper (with one clear log line) if `APIFY_TOKEN`/`DB_*`/`PG_*` or the
  X login are missing. Baidu Image/Tieba filter ~100–1,700 per-request INFO lines out of `logs/*.log` (full logs
  stay in the project's own `logs/YYYY-MM/`).
* **X-Crawler** — test hook `X_CRAWLER_TARGET_LIMIT=3` crawls only the first 3 targets and leaves the cursor alone.

### Merge step — what "merge" means

All merge helpers follow the same safe pattern:

1. read the scraper's output (JSON array, JSONL, or many files);
2. read the existing `output/<platform>/<file>` (if any) and build the set of dedupe keys;
3. append only unseen records;
4. write to `<file>.tmp` and **atomically `replace()`** the destination (a crash never leaves half a file);
5. log `merged N new / M total`.

Two variants **replace** instead of accumulate (Baidu Image, Baidu Tieba) because an accumulating file would grow
without bound; Twitter (old path) does a straight atomic copy because the scraper already re-exports the whole
deduped dataset each run.

---

## 6. Stage 2 — DB cleaning (`_run_db_cleaning_stage`)

* Runs **after all scrapers have exited and before ingest**: `python -u db_scripts/run_all.py` (cwd
  `db_scripts/`), output mirrored into the log with prefix `[DBClean]`. Timeout 90 min (kills the child).
* `run_all.py` (own `db_scripts/.env`, `DST_*` creds):
  1. runs `auto_clean_triggers.sql` — creates `clean_text_content()` and a `BEFORE INSERT/UPDATE`
     "clean_before_write" trigger on each platform table (idempotent `CREATE OR REPLACE`);
  2. also applies the Baidu Images and X Posts schema SQL files;
  3. **watermark backfill** — cleans rows that existed before the triggers, tracking a per-table watermark in
     `backfill_watermark`, so reruns only touch new rows. `BACKFILL_CONFIG` maps each table to its text columns
     (e.g. `facebook_posts.post_text`, `instagram_posts.caption`, `reddit_posts.title/body`, `youtube_comments.comment_text` …).
* Why first: with the triggers installed, the rows ingest inserts in step 3 are cleaned **at insert time**, so
  translation and embedding read cleaned text.
* A failure is logged (`DB cleaning exited with code N`) and **swallowed** — ingest/translation/embedding still run.

## 7. Stage 3 — Ingest (`_run_ingest_stage` → `ingest.run_ingest(logger=log)`)

`ingest.py` turns the merged files in `output/` into rows in Postgres (`shaktidb_social`). `main.py` just imports
it and calls `run_ingest`; the logic lives in `ingest.py` (3,781 lines).

Inputs: `output/<platform>/…` (file names in `PLATFORM_FILENAMES`), `mapping/<platform>.json` (field mapping per
platform), `unified_social_media_schema_v1_3.json` (validation).

Per platform in `PLATFORMS` (19 entries: the 17 plus `facebook_profile` and `twitter_profile`, which read the same
folders as `facebook` and `twitter`):

```
load mapping/<platform>.json   (no file → [SKIP])
records = load_records(platform)      ← bare JSON list / {"tweets":[…]} envelope / glob of *.jsonl for youtube+linkedin
                                        / reddit nested-record flattening / Baidu Image: drop images already in baidu_images
for each record:
    norm = normalize(record, mapping)                 ← field mapping, type coercion, hashtags/links, IST conversion
    validate_against_schema(norm)                     ← warnings only
    row = TABLE_SCHEMAS[table]["row_fn"](norm, rec)   ← one row-builder per table (_fb_row, _ig_row, _tw_row …)
    rows_by_table[table][dedupe_key] = row            ← in-batch dedupe
    (YouTube: ONE record yields a youtube_videos row AND a youtube_comments row)
insert tables in TABLE_INSERT_PRIORITY order (youtube_videos before youtube_comments because of the FK)
    batches of 500 → INSERT … ON CONFLICT (…) DO UPDATE / DO NOTHING → commit per batch
    a failing batch is rolled back, logged "Batch insert into <table> failed", and the run goes on
```

Conflict handling per table (`TABLE_SCHEMAS[...]["conflict_columns"]`):

* **Upsert (`DO UPDATE`)**: `facebook_profile_posts(url)`, `linkedin_posts(post_url)`, `pinterest_posts(pin_id)`,
  `youtube_videos(video_id)`, `youtube_comments(comment_id)`, `twitter_posts(tweet_id)`, `twitter_profiles(username)`,
  `mastodon_posts(id)`, `truthsocial_posts(post_id)`, `tiktok_posts(post_id)`.
* **`ON CONFLICT DO NOTHING` (no target)**: `facebook_posts`, `instagram_posts`, `snapchat_posts`, `telegram_posts`,
  `whatsapp_posts`, `reddit_posts`, `baidu_video_posts`, `baidu_images`, `baidu_tieba_posts`, `x_posts`. A bare
  `DO NOTHING` is used so any existing unique constraint silently skips the row instead of rolling back the batch.

Because ingest takes whatever is in `output/`, it is deliberately **idempotent**: re-running over the same files
inserts nothing new. It returns `{inserted, errors, schema_warnings}`; `main.py` logs them. If the DB is
unreachable `psycopg2` raises, `_run_ingest_stage` logs `Automatic ingestion failed: …` and the pipeline continues.

DB connection comes from `ingest.DB_CONFIG`: environment variables `PGHOST/PGPORT/PGDATABASE/PGUSER/PGPASSWORD`
with hard-coded defaults. **`ingest.py` does not load any `.env`**, so the DB host must be present in the process environment (`PGHOST` …) or be changed in `ingest.py`'s defaults.

## 8. Stage 4 — Translation (`_run_translation_stage` → `run_translation.run_translation_pipeline`)

Two subprocesses, strictly in order, both with `cwd=translation/` (its modules do bare `import config` / `import db`
and use `translation/.env`):

1. `language_detector.py` — tags every row's `language` column (fastText `lid.176.bin`). If this fails, step 2 is
   **skipped** (`run.py` filters on `language`, so stale tags would give wrong results) and the stage reports `FAILED`.
2. `run.py` — multi-threaded: tables in parallel, a shared worker pool for row translation (bounded by
   `MAX_WORKERS`), calls the translate service (`TRANSLATE_SERVICE_URL`, target language `TARGET_LANG`, default
   English), writes `translated_<column>` columns. Rows already in the target language are copied in SQL without
   an API call. Retries with backoff. Tracks tables/progress in `translation_progress.json`.

`main.py` sums the `: translated N/M row(s)` lines to get `rows_translated` for `finish_translation`. Status is
`SUCCESS`, `FAILED` or `SKIPPED` (switch off).

## 9. Stage 5 — Embedding + FAISS (`_run_embedding_stage` → `embed_and_index.run_embedding_pipeline`)

Two module runs with `cwd=social_media/` (they do `from app.config import …`, so they must be run with `-m`):

1. `python -m app.ingestion.embed_ingest` — embeds every row still missing its `embedding` vector, preferring the
   `translated_<col>` text over the raw text (this is why translation runs first). Uses the vLLM
   OpenAI-compatible embeddings server (`EMBEDDING_URL`, model `bge-m3`, 1024-dim) configured in the root
   `.env` through `app/config.py`. The count comes from the line `Total newly embedded rows: N`.
2. `python -m app.ingestion.update_faiss_index` — incrementally adds the newly embedded rows to the FAISS index
   under `data/faiss_index/` (`id_map.json` etc.). If stage 1 failed it still runs, so rows embedded before the
   failure get indexed.

Status is `SUCCESS` unless `embed_ok` or `index_ok` is `False`.

---

## 10. Data flow end to end

```
 platform scraper (own folder, own .env, own rotation state)
        │  writes its own raw files  (e.g. facebook/data/*.json, tiktok/output/all_posts.jsonl, …)
        │  and, for many platforms, ALSO upserts straight into Postgres (DB-first scrapers)
        ▼
 main.py worker: *_merge_output()   →   social_media/output/<platform>/<file>      (deduped, atomic write)
        ▼
 db_scripts/run_all.py              →   clean_text_content() triggers + watermark backfill
        ▼
 ingest.py (mapping/ + schema)      →   per-platform tables in shaktidb_social   (batches of 500, ON CONFLICT)
        ▼
 translation/ (detect → translate)  →   language + translated_<col> columns
        ▼
 app/ingestion/embed_ingest.py      →   embedding vector(1024) column
        ▼
 app/ingestion/update_faiss_index   →   data/faiss_index/
        ▼
 backend (FastAPI) + frontend dashboard + RAG app read the DB / index
```

Run bookkeeping: `pipeline_process_logs` (one row per run, written by `PipelineLogger`), per-platform run tables
written by each scraper (`facebook_pipeline_run`, `instagram_pipeline_run`, `telegram_pipeline_runs`,
`twitter_pipeline_runs`, `mastodon_pipeline_run`, `tiktok_pipeline_run`, `baidu_*_pipeline_run`, …), and the
log files below.

### Logs (`social_media/logs/`)

`main.log` (this orchestrator, `main.py`), `main12.log` (the hourly runner — also contains the mirrored output of
the clean/translate/embed stages), one file per platform (`facebook.log`, `instagram.log`, `reddit.log`,
`linkedin.log`, `youtube.log`, `pinterest.log`, `snapchat.log`, `telegram.log`, `whatsapp.log`, `twitter.log`,
`mastodon.log`, `truth_social.log`, `tiktok.log`, `baidu_video.log`, `baidu_image.log`, `baidu_tieba.log`,
`x_crawler.log`), plus `ingest.log`, `translation.log`, `embed_and_index.log`. Every scraper also keeps its own
log inside its project folder.

---

## 11. `main12.py` — the hourly runner that actually runs in production

`main12.py` does `import main as m` and re-uses `m`'s workers, stages, lock and `PipelineLogger`.

* **Loop**: one cycle = scrape → clean → ingest → translate → embed, then wait until 60 minutes after the cycle
  *started* (start-to-start). If a cycle ran longer than the interval, the next starts immediately; cycles never
  overlap (`main.lock`). `--once` runs a single cycle. SIGINT/SIGTERM once = finish the current cycle then exit;
  twice = abort now. Options: `--interval-minutes 60`, `--platform-timeout-minutes 50`, `--whatsapp-timeout-minutes 45`.
* **Timeout patching** (`_apply_timeouts`, before forking): graceful = 50 − 2 = **48 min**. Single-script platforms
  (Reddit, Pinterest, Snapchat, Telegram, Twitter, Mastodon, TruthSocial, TikTok, BaiduVideo, YouTube Pipeline 3,
  BaiduTieba, X-Crawler) get `min(own timeout, 48 min)`; two-stage platforms (Facebook ×2, Instagram, LinkedIn ×2,
  Baidu Image ×2) get `min(own, 24 min)` per stage; WhatsApp hard timeout `min(45 min, 48 min)`. Timeouts are only
  ever lowered, never raised.
* **Hard cap**: all 17 processes share one deadline (`now + 50 min`). `proc.join(timeout=remaining)`; any worker
  still alive at the deadline is **SIGKILLed with all its descendants** (`_kill_worker` walks `/proc` or psutil), and
  WhatsApp's `chrome_profile` Chrome is swept. A killed worker counts as a scraping failure (`PARTIAL_SUCCESS`) and
  — because the kill skips the worker's merge step — that platform's data is merged on a later cycle.
* **Twitter override**: `main.py`'s Twitter worker targets the old `twitter/` folder. `main12.py` swaps in
  `_twitter_official_worker`, which runs `python -m src.run_daily` with cwd `Official_Twitter/` using that project's
  own venv (`Official_Twitter/myenv/bin/python`). The new scraper writes straight to Postgres (`twitter_posts`,
  `twitter_profiles`, `twitter_pipeline_runs`; accounts come from the `monitor_targets` table) and stops itself at
  its own `run_time_limit_minutes`, so there is no merge step.
* Everything after scraping is identical to `main.py` (`m._run_db_cleaning_stage`, `m._run_ingest_stage`,
  `m._run_translation_stage`, `m._run_embedding_stage`) and a new `PipelineLogger` row is written per cycle.
* A crashing cycle is logged and the loop continues with the next one.

---

## 12. Failure behaviour — what happens when something breaks

| Situation | Result |
|---|---|
| Project folder / config / session missing | Worker logs an error and returns (exit 0). Platform is skipped, others unaffected. |
| Scraper exits non-zero or times out | Worker logs a warning, **still merges** whatever the scraper already produced. |
| Worker process crashes (exit ≠ 0) | `scraping_had_failure=True` → run status `PARTIAL_SUCCESS`; rest of the pipeline continues. |
| Required token / DB creds missing (Baidu, X-Crawler, Reddit) | One actionable log line, scraper not launched. |
| Another run holds `main.lock` | New run exits immediately. |
| Reddit/Telegram thread exceeds its timeout | Thread abandoned; worker moves on; Reddit writes its JSON only at the end, so that cycle's file isn't updated (next run re-fetches the same posts). |
| YouTube Pipeline 3 exceeds 60 min | Daemon thread abandoned; resumes next run from `transcript_fetch_status IS NULL`. |
| DB cleaning / ingest / translation / embedding fail | Logged, swallowed; the next stage still runs; the failure shows in `pipeline_process_logs` as `FAILED`. |
| Language detection fails | `run.py` is skipped and translation is `FAILED`. |
| `main.py` killed mid-run | The `finally` releases the lock (OS lock vanishes with the process regardless); the `pipeline_process_logs` row stays `RUNNING`; a scraper killed before its own `finish_*()` leaves its per-platform run row stuck `running` (the dashboard shows these as `timeout` after 6 h). |

---

## 13. Quick commands

```bash
cd /home/sherya/rakshitha/social_media

python main.py                       # one full pass, then exit (needs main.lock free)
python main12.py --once              # one hourly-style cycle (50-min scrape cap), then exit
python main12.py                     # hourly loop (what production runs)
python main.py --pinterest-login     # one-off visible-browser Pinterest login

tail -f logs/main12.log              # orchestrator + clean/translate/embed output
tail -f logs/<platform>.log          # one platform
cat main.lock                        # PID + start time of the run holding the lock
```

To stop the hourly loop cleanly: send SIGTERM/SIGINT once to the `main12.py` process (it finishes the cycle, then
exits); send it twice to abort immediately.

## 14. How to add another platform (checklist derived from `main.py`)

1. Put the self-contained project in `social_media/<Platform>/` (own `config/`, `.env`, state, logs, entry point).
2. In `main.py`: add the folder/script/timeout constants, an entry in `OUTPUT`, a `_<platform>_run_script`,
   a `_<platform>_merge_output` (atomic write, dedupe key) and a `_<platform>_worker(output_folder)`; append it to the
   `workers` list in `main()` (and to `_build_workers()` in `main12.py`, plus its timeout constant to
   `_SINGLE_STAGE_TIMEOUTS` / `_TWO_STAGE_TIMEOUTS`).
3. In `ingest.py`: add to `PLATFORMS`, `PLATFORM_FILENAMES`, `TABLE_MAP`, `DISPLAY_NAMES`, `TABLE_SCHEMAS` (+ row builder);
   add `mapping/<platform>.json`.
4. Add the table to `db_scripts` (`BACKFILL_CONFIG` + trigger SQL), the translation config, and
   `app/ingestion/embed_ingest.py` / FAISS table specs so cleaning, translation and embedding cover it.
