"""
main.py — SM Automation Framework
===================================
Launches Facebook, Instagram, Reddit, LinkedIn, YouTube, Pinterest, Snapchat,
Telegram, WhatsApp, Twitter, Mastodon, Truth Social, TikTok, Baidu Video, Baidu Image, Baidu Tieba, X-Crawler, Weibo, ChirpWire, KashmirFight, Rocket.Chat, and Discord in parallel. Each platform runs in its own
isolated child process with its own log file. If one platform crashes the
others keep running.

Once every scraper process has exited, main.py automatically calls into
ingest.py to load everything from output/ + mapping/ + the unified schema
into the `social_posts` Postgres table — no manual step required between
scraping and ingestion.

YouTube runs THREE pipelines inside ONE child process — Pipeline 1 and
Pipeline 2 run CONCURRENTLY (as threads, since they're I/O-bound HTTP
scraping), then Pipeline 3 runs once both finish:
  ┌─ Pipeline 1: keywordScraper_v4  (YOUTUBE1/scripts/keywordScraper_v4.py)
  │    - Reads YOUTUBE1/config/youtube_keywords.json
  │    - Rotates KEYWORDS_PER_RUN keywords per run (8 parallel worker threads)
  │    - State persisted in YOUTUBE1/logs/hybrid_youtube_batch_state.json
  │    - Dedup via YOUTUBE1/logs/processed_keyword_videos.json
  │    - Writes comments → output/youtube/youtube_comments_YYYYMMDD.jsonl
  │    - Writes video metadata → output/youtube/youtube_videos_YYYYMMDD.jsonl
  │    - Comment DB inserts LEFT ON → youtube_comments (ON CONFLICT DO NOTHING);
  │      also written to JSONL, which ingest.py later re-loads idempotently
  │    - Video-metadata DB upsert LEFT ON (Pipeline 3 needs these rows)
  │
  ├─ Pipeline 2: channel_monitor_v4  (YOUTUBE1/scripts/channel_monitor_v4.py)
  │    - Reads YOUTUBE1/config/youtube_channels.json
  │    - History persisted in YOUTUBE1/channel_history.json
  │    - Appends comments → output/youtube/youtubeChannel_results_YYYYMMDD.jsonl
  │    - Appends videos   → output/youtube/youtube_videos_YYYYMMDD.jsonl (shared)
  │    - Same comment/video-metadata patching as Pipeline 1; writes videos to
  │      the unified youtube_videos table in shaktidb_social (PG_*)
  │
  └─ Pipeline 3: video_enricher_v4 (YOUTUBE1/scripts/video_enricher_v4.py)
       - Runs AFTER 1 and 2 finish (not concurrently with them)
       - Has NO separate JSONL output of its own. SELECTs every row in
         Postgres youtube_videos table where transcript_fetch_status IS NULL
         (rows Pipelines 1/2 just upserted), fetches transcript/duration/
         importance score for each, UPDATEs those rows back into Postgres,
         and merges enriched rows back into the day's
         youtube_videos_YYYYMMDD.jsonl via its own upsert_videos_jsonl().
       - Its own file log goes to YOUTUBE1/logs/video_metadata_enricher.log
         (that's the vendored script's own logging.basicConfig() call,
         separate from this framework's logs/youtube.log).
       - Bounded by YOUTUBE_PIPELINE3_TIMEOUT_SECONDS (see settings below)
         so a stuck enrichment run can never block the whole framework.
       - video_enricher_v4.py calls argparse.parse_args() at module-import
         time (for --retry-ip-blocked), so _yt_run_pipeline() is called with
         strip_argv=True for Pipeline 3 only.

    IMPORTANT — Pipeline 3 depends on Pipeline 1/2's Postgres writes.
    Both upsert_video_metadata (→ youtube_videos) and insert_comments
    (→ youtube_comments) are left UNPATCHED for Pipelines 1 & 2 — the v4
    scripts write to the same unified shaktidb_social tables ingest.py uses,
    with ON CONFLICT dedup, so a later ingest.py pass over the JSONL is a
    harmless no-op rather than a double count. If you want Pipeline 3 fully
    disabled and zero DB writes from YouTube at all, remove its call in
    _youtube_worker() and re-add no-op patches for both functions.

    Pipeline 3 is NOT run concurrently with 1/2: if it started at the
    same time, it could easily find 0 pending rows and exit immediately
    while 1/2 are still running — defeating the purpose.

    Pipelines 1 and 2 write to SEPARATE files:
      - Pipeline 1 (keywordScraper_v4): manages its own filenames internally
          youtube_comments_YYYYMMDD.jsonl  (via save_results_jsonl, repointed to
                                            output/youtube/ + IST date; comments
                                            are ALSO inserted straight to Postgres)
          youtube_videos_YYYYMMDD.jsonl    (via save_videos_jsonl, NOT patched)
      - Pipeline 2 (channel_monitor_v4): its own save_results_jsonl() writes
          youtube_comments_{date}.jsonl dated by UTC, so _youtube_worker()
          patches save_results_jsonl() via _yt_make_jsonl_saver() to write
          youtubeChannel_results_YYYYMMDD.jsonl dated by IST instead (keeps the
          channel comments in a distinctly-named file). Its save_videos_jsonl()
          is left UNPATCHED and, with OUTPUT_DIR redirected, appends into the
          same youtube_videos_YYYYMMDD.jsonl Pipeline 1 uses.

    DATE USED IN FILENAMES — IST, not UTC. channel_monitor_v4's own
    save_results_jsonl() dates files using utc_now(), i.e. UTC. Since this
    deployment runs from India (IST = UTC+5:30), any run that starts before
    ~05:30 IST lands on the PREVIOUS UTC calendar day. _yt_make_jsonl_saver()
    below dates its output files using Asia/Kolkata local time instead.

    IMPORTANT: keywordScraper_v4.py and channel_monitor_v4.py import
    YOUTUBE1.utils.* directly (not youtube.utils.*). The sys.modules["youtube"]
    alias registered by _yt_alias_package() is still kept for any other internal
    YOUTUBE1 modules that use hardcoded "youtube.*" import paths, and
    _yt_alias_package() also pre-loads YOUTUBE1/.env and fixes sys.path — do not
    remove it.

Facebook runs TWO independent pipelines out of a self-contained facebook/
project (own config/, own data/, own logs/, and its own .env — a copy of
the shared root DB_HOST/PORT/NAME/USER/PASSWORD creds, since
facebook_pipeline_run lives on the SAME shared Postgres database this
framework's own `social_posts` table lives in, not a dedicated
Facebook-only instance the way Pinterest/Snapchat/LinkedIn/YouTube each
have) — one after another, each its own standalone subprocess:
  ┌─ Pipeline 1: src/facebook_data.py (Apify-backed keyword search scraper)
  │    - Reads facebook/config/config.json (Apify token/actor id, trend
  │      keywords, MAX_POSTS, KEYWORDS_PER_RUN)
  │    - Rotates FACEBOOK.KEYWORDS_PER_RUN keyword(s) per run (config-
  │      driven, currently 2 — state in facebook/data/facebook_state.json,
  │      config key STATE_FILE)
  │    - Calls the configured Apify actor (scraper_one/facebook-posts-search)
  │      once per selected keyword, iterates its dataset, filters posts to
  │      those whose text contains every word of the keyword, dedupes by
  │      "url", and writes/accumulates → facebook/data/<OUTPUT_FILE>
  │      (config key FACEBOOK.OUTPUT_FILE, "facebook_trending_posts.json"
  │      by default)
  │    - Its own audit log goes to facebook/logs/facebook_audit.log,
  │      separate from this framework's logs/facebook.log
  │    - Logs pipeline runs as pipeline_name='facebook_keyword_scraper',
  │      item_type='KEYWORD' (FacebookPipelineRunLogger's defaults)
  │
  └─ Pipeline 2: src/facebook_profile_data.py (Apify-backed per-profile
       post scraper — NEW)
       - Reads facebook/config/facebook_profile.json (own Apify token/
         actor id, PROFILES list of {id, name, url, enabled}, MAX_POSTS,
         PROFILES_PER_RUN)
       - Rotates PROFILE.PROFILES_PER_RUN profile(s) per run (state in
         facebook/data/facebook_profile_state.json, config key
         PROFILE.STATE_FILE)
       - Calls the configured Apify actor (danek/facebook-pages-posts-ppr)
         once per selected profile (page_url if the config value looks
         like a URL, else page_id), no keyword-relevance filtering (every
         post already belongs to that profile), dedupes by "url", and
         writes/accumulates → facebook/data/<OUTPUT_FILE> (config key
         PROFILE.OUTPUT_FILE, "facebook_profile_posts.json" by default)
       - Its own audit log goes to facebook/logs/facebook_profile_audit.log
       - Logs pipeline runs as pipeline_name='facebook_profile_scraper',
         item_type='PROFILE' (both explicit constructor args to the SAME
         FacebookPipelineRunLogger class Pipeline 1 uses)

  Both pipelines share the same facebook/utils/FacebookPipelineRunLogger.py,
  writing one row per run into the `facebook_pipeline_run` Postgres table
  on the SHARED root DB (best-effort — see the env-file bug note below;
  never fails the scrape over a logging problem, same contract as
  Instagram/Pinterest/Snapchat's PipelineRunLogger).

  CONFIRMED RESTRUCTURE (this framework's own copy was stale before this
  update): facebook_data.py moved from facebook/facebook_data.py to
  facebook/src/facebook_data.py, config.json moved from
  facebook/config.json to facebook/config/config.json, and both the
  state file and OUTPUT_FILE moved from directly inside facebook/ to
  facebook/data/ (facebook/data/facebook_state.json,
  facebook/data/facebook_trending_posts.json by default). facebook/ is
  now also a real Python package (facebook/__init__.py,
  facebook/utils/__init__.py) so its own FacebookPipelineRunLogger can
  be imported as `facebook.utils.FacebookPipelineRunLogger`. On top of
  that restructure, Pipeline 2 (src/facebook_profile_data.py,
  config/facebook_profile.json) is a NEW addition — this framework
  previously only knew about the keyword-search pipeline.

  UNLIKE the pre-restructure version, both src/facebook_data.py and
  src/facebook_profile_data.py are self-locating rather than
  cwd-dependent: each computes BASE_DIR = Path(__file__).resolve()
  .parent.parent (→ facebook/ itself) and resolves config/, data/, and
  logs/ against that, and each inserts facebook/'s own parent (this
  framework's BASE_DIR) onto sys.path itself before importing
  FacebookPipelineRunLogger — so, like Instagram's src/ scripts, either
  would actually still work regardless of cwd. _facebook_run_script()
  below nonetheless still runs both with cwd=facebook/ (the project
  root, not src/) for consistency with every other subprocess worker in
  this file, and because that's exactly how the project's own
  facebook_scheduler.py / facebook_profile_scheduler.py already invoke
  them: subprocess.run(["python", str(script_path)], cwd=str(BASE_DIR))
  where script_path is BASE_DIR / "src" / "facebook_data.py" (or
  "facebook_profile_data.py") and BASE_DIR is facebook/ itself.

  CONFIRMED BUG in facebook/utils/FacebookPipelineRunLogger.py: it
  intends to load this framework's own shared root .env (per its own
  docstring — facebook_pipeline_run lives on the same DB `social_posts`
  does), but computes that path with one ".parent" too many —
  FACEBOOK_DIR = Path(__file__).resolve().parent.parent already equals
  facebook/ itself (utils/'s grandparent), so PROJECT_ROOT =
  FACEBOOK_DIR.parent.parent lands ONE LEVEL ABOVE this framework's own
  BASE_DIR entirely, where no .env exists. Left alone, DB_HOST/PORT/
  NAME/USER/PASSWORD all resolve to None, every facebook_pipeline_run
  insert/update is caught and swallowed by the logger's own
  _safe_db_operation (so the scrape itself never breaks), and Postgres
  silently never receives a single row for the new table — the exact
  same shape of bug as LinkedIn's BASE_DIR.parent mismatch (see
  _linkedin_load_env()'s docstring). This bug affects BOTH pipelines
  since they share the same logger module. facebook/.env now ships its
  own copy of DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD pointed at that
  same shared database, so _facebook_load_env() below preloads it once
  into this worker's own environment (override=False) — before either
  subprocess launches — exactly like _linkedin_load_env() — so the
  variables are already present by the time the vendored logger's own
  (wrongly pathed) load_dotenv() call runs and simply no-ops.

  After each subprocess exits, this worker merges whatever it just wrote
  (facebook/data/<OUTPUT_FILE>, itself already deduped/accumulated by
  the script) into output/facebook/ — deduped again by "url" — so
  ingest.py finds Facebook data in the same place every other
  platform's output lands, same accumulate-and-merge shape as the
  Instagram / Pinterest / Snapchat / Telegram workers. Pipeline 1 and
  Pipeline 2 write to DIFFERENT filenames (facebook_trending_posts.json
  vs facebook_profile_posts.json) so they never collide in output/facebook/,
  and one pipeline failing (missing config, subprocess error, timeout)
  does not block the other from still running and merging its own output.

Instagram runs TWO independent pipelines out of a self-contained
Instagram/ project — own src/ scripts, own config/ (split into two
files), own data/ (sessions/states/output), own logs/, own
debug_screens/, and its own .env with INSTAGRAM_DB_* creds (own
"instagram_pipeline_run" Postgres table, written best-effort — see
InstagramPipelineRunLogger.py, same "never fails the scrape over a
logging problem" contract as Pinterest/Snapchat's PipelineRunLogger) —
one after another in the same child process:
  ┌─ Pipeline 1: src/instagram.py (hashtag scraper)
  │    - Reads Instagram/config/hashtags.json "hashtags"
  │      (OUTPUT_FILE1 / MAX_POSTS1 keys also live in this file now,
  │      not a shared config.json)
  │    - Rotates 5 hashtags per run (state in
  │      Instagram/data/states/instagram_hashtag_state.json)
  │    - Writes/accumulates → Instagram/data/output/instagram_posts.json
  │      (config key OUTPUT_FILE1), deduped by post_url internally
  │
  └─ Pipeline 2: src/monitor_profiles.py (profile monitor)
       - Reads Instagram/config/profiles.json "profiles"
         (OUTPUT_FILE2 / MAX_POSTS2 keys live in this file)
       - Rotates 2 profiles per run (state in
         Instagram/data/states/monitor_state.json)
       - Writes/accumulates → Instagram/data/output/profile_posts.json
         (config key OUTPUT_FILE2), deduped by post_url internally

  Unlike the other platforms' vendored code, src/instagram.py and
  src/monitor_profiles.py are standalone CLI scripts, not importable
  modules with a run(output_folder=..., logger=...) entry point — but
  UNLIKE Facebook/Reddit/Pinterest/LinkedIn, they do NOT depend on cwd at
  all: every relative path (config/*.json, data/sessions/session.json,
  data/states/*.json, data/output/*.json, logs/, debug_screens/) is
  resolved against os.path.dirname(__file__) — the script's OWN
  directory — not the process's cwd. This is exactly how the project's
  own src/scheduler.py / src/monitor_scheduler.py already run them:
  subprocess.run([sys.executable, script_path]) with no explicit cwd at
  all. _instagram_worker() below runs each one as its own subprocess
  (cwd=Instagram/ kept only for consistency with every other worker in
  this file, not because either script needs it), rather than importing
  and reimplementing their internals. After each subprocess exits, this
  worker merges whatever it just wrote (Instagram/data/output/
  instagram_posts.json or Instagram/data/output/profile_posts.json,
  themselves already deduped/accumulated by the script) into
  output/instagram/ — deduped again by post_url — so ingest.py finds
  Instagram data in the same place every other platform's output lands,
  same accumulate-and-merge shape as the Pinterest / Snapchat / Telegram
  workers. Their own audit logs (instagram_audit.log / profile_audit.log)
  land in Instagram/logs/, separate from this framework's
  logs/instagram.log.

  CONFIRMED BUG in an earlier version of this file: it assumed the
  pre-restructure layout — instagram_dir / "instagram.py" (no src/),
  a single Instagram/config.json with both "hashtags" and "profiles"
  keys, Instagram/session.json (no data/ nesting), and
  Instagram/instagram_posts.json / Instagram/profile_posts.json as
  output. None of those paths exist any more. Since
  _instagram_run_script()'s own script_path.exists() check failed
  immediately, Instagram silently never ran at all — not a scraping
  failure, not a DB failure, just a "file not found, skip" every single
  run. See _instagram_worker()'s docstring for the corrected paths.

Reddit runs a single self-contained reddit/ project (reddit_data.py — an
EnsembleData keyword-search scraper) — but UNLIKE most other platforms in
this file, it is NOT run as a subprocess; _reddit_worker() imports it and
calls reddit_data.run(output_folder, logger) in-process, in a bounded
daemon thread (see REDDIT_SCRIPT_TIMEOUT_SECONDS / _reddit_run_module()).
  ┌─ reddit_data.py
  │    - Calls EnsembleData's /apis/reddit/keyword/search once per keyword
  │      (sort=top, period=day), keeps only posts from the last 24h, ranks
  │      by score + 2*comments and caps the run at max_posts_per_run (500)
  │    - Needs ENSEMBLEDATA_TOKEN and DB_HOST/PORT/NAME/USER/PASSWORD in the
  │      environment. reddit/.env is optional: _reddit_prepare_env() loads
  │      reddit/.env if present, then falls back to the token in
  │      twitter/.env / tiktok/.env (same EnsembleData account) and the DB
  │      creds from DB_HOST.. / PG_HOST.. / ingest.py's DB_CONFIG.
  │    - Its keyword list is read from config.json["ensembledata"]["keywords"],
  │      which reddit/config.json does not define (it has legacy apify/rss
  │      keys). _reddit_run_module() therefore wraps reddit_data._load_config
  │      to inject every enabled keyword from reddit/config/keywords.json
  │      (grouped by their "group") — nothing in reddit/ is edited.
  │    - It de-duplicates against a table in Postgres. By default that table
  │      is named reddit_posts, which is the REAL ingest.py table with a
  │      different schema (bigint id / scraped_at / posted_at), so
  │      _reddit_prepare_env() points REDDIT_TABLE at a separate dedupe
  │      table (REDDIT_DEDUPE_TABLE) that reddit_data auto-creates. The real
  │      reddit_posts table is written only by ingest.py.
  │    - Newly inserted posts are appended to output/reddit/reddit_posts.json
  │      (flat records: id, platform, title, body, url, author, source,
  │      keyword, published, collected_at). ingest.py's reddit loader reads
  │      that single file (older nested-format records in it are flattened
  │      on load), so no merge step is needed on this worker's side.

Pinterest runs a single self-contained pinterest/ project — its own
.env (PINTEREST_DB_* creds, loaded directly by db_config.py — these
actually resolve to the SAME shared shaktidb_social database ingest.py
uses for every other platform, not a truly separate dedicated Pinterest
database, despite the naming), own config/keywords.json, own rotation
state, and its own logs/ — as a standalone subprocess:
  ┌─ pinterest_daily_scraper_v2.py (keyword search + pin scraper)
  │    - REWRITTEN 2026-08-07: single shared persistent browser profile
  │      (pinterest/profiles/pinterest_001/ by default, overridable via
  │      PINTEREST_PROFILE_PATH) — no more avatar rotation, no more
  │      separate browser_data/discovery/ vs browser_data/worker_<id>/
  │      split, no more session.json storage-state loading. One
  │      Playwright context, launched once per run, does ALL browser
  │      work (search + pin scraping) sequentially. CURRENT LIMITATION:
  │      no detection for Pinterest force-redirecting that one shared
  │      session into its own account-recovery flow
  │      (.../password/reset/) — only generic content-based
  │      detect_login_overlay()/detect_block_or_challenge() checks
  │      exist; a redirect there isn't specifically recognized, so it
  │      can retry/fail against a broken session with no distinct alert
  │      until someone notices 0 pins in the logs and re-logs in by
  │      hand (`python main.py --pinterest-login`).
  │    - Reads pinterest/config/keywords.json
  │    - Rotates PINTEREST_KEYWORDS_PER_RUN keywords per run (state in
  │      pinterest/pinterest_keyword_state.txt) — same rotation scheme
  │      as every other platform's keyword batch (LinkedIn, YouTube)
  │    - For each keyword: discovers candidate pins, then extracts each
  │      pin's Relay metadata via the SAME browser context (no
  │      concurrency during the browser phase). Once browsing finishes,
  │      comment-fetch (plain HTTP, not Playwright) + DB insert for all
  │      collected pins run concurrently across PINTEREST_MAX_WORKERS
  │      threads — MAX_WORKERS now only applies to that post-processing
  │      stage, not to browsing.
  │    - Every successfully DB-inserted pin is appended to
  │      pinterest/output/pinterest_results_<YYYYMMDD>.jsonl (one JSON
  │      object per line, flat file per day — same naming convention as
  │      linkedin_results_*.jsonl, NOT nested in YYYY/MM
  │      subdirectories like an earlier version of this script used;
  │      _pinterest_merge_output()'s glob pattern below was updated to
  │      match, since the old "*/*/pinterest_results.jsonl" pattern
  │      silently matched zero files against this layout)
  │    - Separately, the same rows are inserted into Postgres
  │      (pinterest_posts table, in the shared shaktidb_social database
  │      — see NOTE above) one at a time as each pin's post-processing
  │      completes. insert_good_row()'s own INSERT is aligned to that
  │      table's live schema (posted_at, no platform column).
  │    - Dedup key across records: "pin_id"

LinkedIn runs TWO independent pipelines out of a self-contained
linkedin/ project (own config/, own linkedin_keyword_state.txt, own
output/, own logs/YYYY/MM/, and its own .env with LINKEDIN_DB_* creds
for its own "linkedin" Postgres database — separate from every other
platform's DB and from this framework's `social_posts` table):
  ┌─ Pipeline 1: linkedin_pipeline_v5.py (keyword monitor)
  └─ Pipeline 2: linkedin_source_monitor_v2.py (company/source monitor)

Snapchat runs a single self-contained snapchat/ project (own
config/snapchat_keywords.json, own state/search_batch_state.json, own
Playwright persistent profile in profiles/snapchat_001/, own logs/YYYY/MM/,
and its own SNAPCHAT_DB_* creds — read out of THIS framework's own .env,
own "snap_spotlight_metadata" Postgres table, separate from every other
platform's DB and from this framework's `social_posts` table) as a
standalone subprocess.

Telegram worker (telegram_pipeline.py — imported in-process like Reddit):
  - Reads telegram/config/config.json (api_id, api_hash, channels list
    with enabled flag, channel_batch_size, batches_per_cycle, history_days)
  - Uses the existing authenticated telegram/session.session file (Telethon)
  - Scrapes enabled channels in configurable batches; rotates cursor across
    runs via telegram/batch_state.json
  - Inserts new records into the server Postgres telegram_posts table
    (ON CONFLICT (channel_id, message_id) DO NOTHING)
  - Writes/accumulates output/telegram/telegram_posts.json directly via
    _save_json_output() — no separate post-run merge step required
  - Pipeline run logged to telegram_pipeline_runs Postgres table
  - Bounded to TELEGRAM_SCRIPT_TIMEOUT_SECONDS so a slow run never blocks
    the framework

WhatsApp runs a single script — whatsapp/whatsapp_scraper.py — as a
standalone subprocess (Selenium/WhatsApp Web channel scraper).
CORRECTED 2026-08-07: this framework used to invoke whatsapp/
data-scraping.py, which doesn't exist in whatsapp/ at all —
script_path.exists() failed every time, same failure shape as the
pre-restructure Instagram bug documented above, so WhatsApp silently
never ran via main.py. The real entry point is whatsapp_scraper.py,
self-locating (SCRIPT_DIR = dirname(__file__)) so cwd doesn't matter.
Reads whatsapp/config/whatsapp_channels.json for its channel list
(dashboard-managed, "channels": [{id, name, enabled}, ...]) falling
back to whatsapp/config.json's "whatsapp.channels" list only if that
file is missing; historical window still comes from config.json's
"scraper_settings.historical_days" either way.

CONFIRMED BUG fixed 2026-08-10 in THIS framework's own merge step
(not in whatsapp_scraper.py itself): whatsapp_scraper.py resolves
config.json's scraper_settings.output_file ("whatsapp-data.json" by
default) relative to its OWN "output" subfolder, i.e. it always
writes to whatsapp/output/whatsapp-data.json — never directly inside
whatsapp/ itself. _whatsapp_merge_output() used to look for that file
at whatsapp/<output_file> (missing the "output" segment entirely), so
it silently found nothing to merge every single run — freshly scraped
messages piled up in whatsapp/output/whatsapp-data.json while
output/whatsapp/ kept serving a stale copy from whichever run last
happened to match by coincidence. Fixed by reading from
whatsapp/output/<output_file> instead.

CONFIRMED BUG fixed 2026-08-10, same worker: even after that path fix,
the merged file was being written into output/whatsapp/ under the
scraper's own filename ("whatsapp-data.json"), but ingest.py's
PLATFORM_FILENAMES["whatsapp"] only ever looks for
output/whatsapp/whatsapp_posts.json — so WhatsApp data would merge
successfully but still never reach Postgres via ingest.py. Rather than
touch the vendored scraper or ingest.py's shared filename map, the
merge step now writes the merged file under
WHATSAPP_INGEST_OUTPUT_FILENAME ("whatsapp_posts.json") in
output/whatsapp/, decoupled from whatsapp_scraper.py's own working
filename in whatsapp/output/.

Mastodon runs a single self-contained Mastodon_Social/ project (own src/,
own config/hashtag.json, own log/, own utils/MastodonPipelineRunLogger.py)
as a standalone subprocess:
  ┌─ src/mastodon.py (hashtag timeline collector)
  │    - Reads Mastodon_Social/config/hashtag.json "hashtags" (rotates
  │      hashtags_per_run per run, state in log/batch_cursor.json)
  │    - Fetches mastodon.social's public, unauthenticated hashtag
  │      timeline API (no OAuth/app registration needed)
  │    - Own lock file (log/collector.lock, auto-cleared if stale) so two
  │      overlapping runs of src/mastodon.py can't collide — separate from
  │      this framework's own main.lock
  │    - Append-only: writes newly found posts (deduped by status id
  │      against everything already stored) to
  │      Mastodon_Social/output/output.jsonl — never rewrites existing
  │      lines, so run cost scales with what's newly collected, not with
  │      the size of the whole archive
  │    - own mastodon_pipeline_run Postgres logging (best-effort, never
  │      fails the scrape) via utils/MastodonPipelineRunLogger.py, which —
  │      same bug shape as FacebookPipelineRunLogger/LinkedIn's BASE_DIR
  │      mismatch — computes its "shared root .env" path one level too
  │      high (Mastodon_Social.parent.parent, i.e. one level above this
  │      framework's own BASE_DIR) AND looks for a file literally named
  │      ".env" when the real file here is named "env" (no dot). Either
  │      problem alone would already make DB_HOST/PORT/NAME/USER/PASSWORD
  │      resolve to None and every insert/update silently no-op. Fixed the
  │      same way as Facebook/LinkedIn: _mastodon_load_env() below
  │      preloads Mastodon_Social/env (override=False) into this worker's
  │      own environment before the subprocess launches, so the variables
  │      are already present by the time the vendored logger's own
  │      (wrongly pathed AND wrongly named) load_dotenv() call runs and
  │      simply no-ops.
  │
  After the subprocess exits, this worker merges whatever output.jsonl
  currently holds (deduped by "id", the table's real PRIMARY KEY) into
  output/mastodon/mastodon_posts.json — same accumulate-and-merge shape
  as the Pinterest/Snapchat/Facebook workers — so ingest.py finds
  Mastodon data in the same place every other platform's output lands.

Truth Social runs a single self-contained truth_social/ project (own
collector.py, common.py, config/keywords.json, own utils/
TruthSocialPipelineLogger.py + utils/truthsocial_db_insert.py, own .env)
as a standalone subprocess:
  ┌─ collector.py --mode live --no-warp (live leg only, direct connection —
  │      no WARP proxy, no RSS leg)
  │    - LEG 1 (live): truthbrush keyword search against every topic in
  │      config/keywords.json (topic -> list of search variants), routed
  │      through a Cloudflare WARP SOCKS5 proxy scoped ONLY around this
  │      leg (warp_proxy_scope() — restores whatever HTTP(S)_PROXY was set
  │      before, after). No batch rotation — every enabled topic/variant
  │      is attempted every run; a circuit breaker aborts the whole live
  │      leg early after CIRCUIT_BREAKER_THRESHOLD consecutive failed
  │      variants (Cloudflare challenge / ban) instead of grinding through
  │      the rest at full sleep cost.
  │    - LEG 2 (rss): trumpstruth.org's RSS archive, direct connection
  │      (deliberately outside the WARP scope — never needed it).
  │    - Both legs build every post through common.make_post_record() (one
  │      consistent schema regardless of source) and write incrementally,
  │      per topic, to truth_social/output/<topic>/posts.json (own
  │      project-local output dir, NOT this framework's shared output/ —
  │      merged into place below), deduped by post_id.
  │    - collector.py ALREADY does its own DB sync at the end of
  │      run_collection() via utils/truthsocial_db_insert.py's insert_all()
  │      — upserts every output/<topic>/posts.json straight into
  │      truthsocial_posts (ON CONFLICT (post_id) DO UPDATE), best-effort
  │      (a DB failure there is logged but never fails the run — the JSON
  │      output already succeeded and stays the source of truth). This
  │      worker's own merge/ingest.py pass below is therefore a harmless,
  │      idempotent re-upsert of data that (in the common case) already
  │      made it to Postgres once — same "belt and suspenders" shape as
  │      YouTube's keywordScraper_v4/channel_monitor_v4 writing directly to
  │      Postgres AND leaving a JSONL for ingest.py to re-read.
  │    - utils/TruthSocialPipelineLogger.py and utils/truthsocial_db_insert.py
  │      both correctly resolve truth_social/.env directly (BASE_DIR =
  │      Path(__file__).resolve().parent.parent from utils/, landing on
  │      truth_social/ itself) — UNLIKE Mastodon/Facebook's loggers, there
  │      is no PROJECT_ROOT path bug here, so no env-preload fix is needed
  │      in this worker.
  │
  After the subprocess exits, this worker globs every
  truth_social/output/<topic>/posts.json file, combines them (deduped by
  post_id, the table's real PRIMARY KEY), and writes the merged result to
  output/truth_social/truthsocial_posts.json — same accumulate-and-merge
  shape as the Pinterest/Snapchat/Mastodon workers — so ingest.py finds
  Truth Social data in the same place every other platform's output lands.

Twitter (X) worker (twitter/src/main.py — self-contained twitter/ project,
run as its own subprocess, NOT part of the pre-existing 9-platform set
above — this is the 10th platform added to this framework):
  - Reads twitter/usernames.json (enabled handles), rotating
    BATCH_SIZE handles/run (twitter/.env, default 10) — same round-robin
    batching shape as every other platform's keyword/profile rotation,
    state in twitter/data/batch_state.json
  - Calls EnsembleData's user_info + user_tweets (paginated, stops early
    the moment a page comes back with zero new tweets) per handle, saves
    every raw API page under twitter/data/raw_json/, and dedups everything
    into its own local SQLite DB (twitter/data/tweets.db)
  - Also pushes every tweet directly into the shared Postgres twitter_posts
    table (own DATABASE_URL in twitter/.env, upsert on tweet_id).

  CORRECTED (twitter/ project reorganized into src/ + data/ + logs/ — see
  twitter/STRUCTURE.md's "2026-08-10 reorg" note): twitter/src/main.py
  re-exports the FULL deduped SQLite dataset on every run to its OWN
  project-local twitter/data/tweets.json + twitter/data/profiles.json
  (twitter/src/config.py's TWEETS_JSON_FILE / PROFILES_JSON_FILE, under
  DATA_DIR = twitter/data — there is no "OUTPUT_DIR" pointed at this
  framework's shared output/ any more, unlike what an earlier version of
  this docstring assumed). ingest.py's Twitter branch reads from
  output/twitter/tweets.json + output/twitter/profiles.json, so
  _twitter_worker() below DOES need a merge step, same shape as
  Mastodon/Truth Social: after the subprocess exits, _twitter_merge_output()
  copies twitter/data/tweets.json and twitter/data/profiles.json into
  output/twitter/ — a straight atomic copy, not an append-dedup merge like
  Mastodon's, since twitter/src/json_writer.py already re-derives the full,
  already-deduped dataset from SQLite on every run (same reasoning as
  Reddit/Telegram's own already-accumulated output files).
  - Self-locating (twitter/src/config.py's BASE_DIR is computed from
    __file__, not cwd) — cwd=twitter/ is used only for consistency with
    every other worker in this file, not because the script needs it.
  - Bounded to TWITTER_SCRIPT_TIMEOUT_SECONDS so a stuck run (e.g. a
    quota/rate-limit retry loop) never blocks the rest of the framework.

Baidu Video runs a single self-contained BaiduVideo/ project (own src/,
scraper/, utils/, keywords/*.json, config/config.json, own .env with DB_*) as
ONE subprocess — `python src/baidu_video_data.py` with cwd=BaiduVideo/ (the
Playwright version of the scraper; the Apify actor and APIFY_TOKEN are gone):
  - N headless Chromium workers (spawned by the scraper) search Haokan for
    every keyword in keywords/*.json (Chinese + English), keep only videos
    published inside RECENCY_WINDOW_HOURS (24 h) and spool them to
    data/pending/<run_id>_w<k>.jsonl; the scraper's main process then merges
    the spool, drops what the DB already has and stores the rest.
  - DB FIRST: upserts straight into Postgres baidu_video_posts (UNIQUE
    video_url) and writes its own baidu_video_pipeline_run audit row
    (utils/BaiduVideoPipelineRunLogger.py, resolves BaiduVideo/.env itself),
    THEN appends only what the DB accepted to data/baidu_video_posts.jsonl.
    The spool is only stored once the whole crawl has finished, so after a
    timeout kill this worker runs src/push_last_run.py to store it anyway.
  - Exit codes: 0 success, 1 failed, 3 partial (a worker stopped by captchas /
    crashed, or rows failed to store) — 3 is logged as a warning here and the
    archive is still merged.
  - _baidu_video_merge_output() writes the videos collected in the last
    BAIDU_VIDEO_OUTPUT_DAYS days (deduped by url, taken from
    data/baidu_video_posts.jsonl) to output/BaiduVideo/baidu_video_posts.json
    (CamelCase folder like BaiduVideo/; ingest.py maps it via
    PLATFORM_OUTPUT_DIR_OVERRIDE), which ingest.py loads into baidu_video_posts
    with ON CONFLICT DO NOTHING (the scraper already upserted these rows;
    ingest only back-fills any it missed).
  - The child gets BaiduVideo/.env's non-empty values forced into its
    environment so another platform's DB_* can never shadow them; if that .env
    points at a different database than ingest.py (the folder is re-dropped
    from the developer's machine and carried the retired DB host on
    2026-11-11) the framework database is used instead.
  - haokan.baidu.com resets direct connections from this server (like
    image.baidu.com), so Chromium is routed through the WARP SOCKS5 proxy when
    BAIDU_PROXY is set in BaiduVideo/.env (falling back to BaiduImage/.env's).
    The scraper has no proxy option, so a sitecustomize shim generated at run
    time (_BAIDU_VIDEO_PROXY_SHIM) adds it to Playwright's launch call; nothing
    inside BaiduVideo/ is edited.

Baidu Image runs a single self-contained BaiduImage/ project (own src/,
config/keywords.json, own .env with DB_*) as TWO subprocesses with cwd=BaiduImage/:
  1. `python run.py` — translates the enabled keywords to Chinese, pages through
     Baidu's image acjson endpoint and writes ONE summary file per scrape,
     outputs/YYYY-MM/baidu_images_<ts>.json (+ a live .jsonl). It never touches
     the DB (originally because Baidu needed a VPN the DB couldn't be reached
     through; on this server both are reachable, so main.py chains the two steps).
     Exit 0 = ok/partial, 1 = failed (Baidu unreachable, no keyword produced a result).
  2. `python push_to_db.py` — DB FIRST: 24h dedup against baidu_images (an image
     already stored in the last 24h is skipped), inserts the new images, writes the
     scrape's baidu_image_pipeline_run row (the one the dashboard reads) and renames
     each pushed file to *.done. It also retries any file an earlier cycle could not
     push, so it runs even when step 1 failed.
  - _baidu_image_merge_output() writes the images of every summary file that was
    pending this cycle (deduped by run_id + image_hash) into
    output/BaiduImage/baidu_images.json, REPLACING the previous cycle's file (an
    accumulating file would grow by ~18k images per cycle). ingest.py loads it and
    only back-fills images that are NOT already in baidu_images (same 24h rule as
    push_to_db.py) — baidu_images has no unique key, so this is what keeps the
    ingest stage from storing every image twice.
  - The child gets BaiduImage/.env's non-empty values forced into its environment
    so another platform's DB_* can never shadow them — except that if BaiduImage/.env's
    DB host/port/name differ from ingest.DB_CONFIG (e.g. a re-dropped folder bringing the
    developer's own .env), the framework's database is used (_baidu_image_align_db), since
    push_to_db.py and ingest.py's back-fill must see the same baidu_images table.
  - run.py is started again (up to BAIDU_IMAGE_SCRAPE_ATTEMPTS) when it dies within
    BAIDU_IMAGE_SCRAPE_QUICK_FAIL_SECONDS — image.baidu.com resets many fresh direct
    connections from this server, which makes run.py's preflight exit 1 immediately.
    BaiduImage/.env routes Baidu through the WARP proxy (BAIDU_PROXY) to avoid most of that.
  - The scraper's per-request INFO lines are NOT copied into logs/baidu_image.log
    (they are ~1,700 lines per run); the full log stays in
    BaiduImage/logs/YYYY-MM/baidu_images_YYYY-MM.log, warnings/errors/summary are kept.

Baidu Tieba runs a single self-contained BaiduTieba/ project (own src/, utils/,
config/zh_keywords.json = forums + keywords, own .env with DB_*) as ONE subprocess —
`python src/baidu_tieba_data.py` with cwd=BaiduTieba/ (aiotieba, no API key):
  - Phase 1 scans the newest threads of every forum, phase 2 runs a global search per
    keyword; keeps posts from the last 24h (dedup by url across ALL of data/).
  - DB FIRST: upserts straight into Postgres baidu_tieba_posts (UNIQUE post_url) and
    writes its own scraper_runs row (platform 'baidu-tieba', utils/
    BaiduTiebaPipelineRunLogger.py). If the DB is unreachable (it was, on the original
    machine: Baidu needed ExpressVPN, the DB needed Juniper) posts/runs are parked in
    BaiduTieba/pending/ and a detached `push_pending.py --watch` pushes them later.
    Exit 0 = finished (SUCCESS or PARTIAL is recorded in scraper_runs), non-zero = crashed.
  - The scraper appends the new posts to data/YYYY-MM/baidu_tieba_posts.json (kept
    forever). _baidu_tieba_merge_output() writes the posts COLLECTED in the last
    BAIDU_TIEBA_MERGE_WINDOW_DAYS days (deduped by url) into
    output/BaiduTieba/baidu_tieba_posts.json, REPLACING the previous file (an
    accumulating file would grow without bound); ingest.py loads it into
    baidu_tieba_posts with ON CONFLICT DO NOTHING (the scraper already upserted these
    rows, ingest only back-fills any it missed and never overwrites its fresher counts).
  - Network: tieba.baidu.com resets direct connections from this server (the forum-scan
    API still answers, but the global-search web endpoint does not — with direct access
    every keyword came back empty, the scraper's circuit breaker tripped after 10 and the
    runs recorded "keywords=10/174 ... throttle breaker tripped"). The scraper has no SOCKS
    support (aiotieba/aiohttp only speak HTTP proxies), so a runtime-generated
    sitecustomize shim (_BAIDU_TIEBA_SHIM, a temp dir on the child's PYTHONPATH — nothing
    inside BaiduTieba/ is edited) tunnels the scraper's asyncio TCP connections through the
    WARP SOCKS5 proxy (BAIDU_PROXY from BaiduTieba/.env / the environment, else
    BaiduImage/.env's — same server, same Baidu block). No proxy configured/reachable =
    direct connection.
  - Database: utils/baidu_tieba_db_insert.py loads BaiduTieba/.env with override=True, so the
    folder's own .env decides where it writes — and a re-dropped folder brings the
    developer's .env (on 2026-11-11 it carried the retired host 10.10.116.215). If its DB
    host/port/name differ from ingest.DB_CONFIG, main.py pins the framework database for the
    child: the same shim re-applies DB_HOST/PORT/NAME(/USER/PASSWORD) right after the
    scraper's load_dotenv(override=True), so the scraper, its run logger and its detached
    pusher all use the database ingest.py reads. (Before, the scraper was not launched at all.)
  - Run time: the scraper only saves its posts AFTER the whole crawl (it keeps them in memory)
    and caps the crawl at MAX_RUN_SECONDS (config.json, default 3600 s) — longer than the
    48 min main12 gives a platform, and a kill would lose the whole run. The shim therefore
    supplies MAX_RUN_SECONDS = (script timeout - 5 min) whenever config.json does not set it
    itself, so the crawl stops by itself, saves, upserts and records a PARTIAL run.
  - The child gets BaiduTieba/.env's non-empty values forced into its environment so
    another platform's DB_* can never shadow them. Per-forum / per-keyword progress
    lines (~100+ per run) and the per-retry gateway warnings are not copied into
    logs/baidu_tieba.log; the full log stays in
    BaiduTieba/logs/YYYY-MM/baidu_tieba_audit_YYYY-MM.log.
  - On a timeout the scraper's whole process group is killed (it is started in its own
    session). Its detached `push_pending.py --watch` helper lives in a session of its own on
    purpose, finds nothing pending (or pushes what is parked) and exits by itself.
  - Needs `aiotieba` in the venv that runs main.py (not in requirements.txt).

Weibo runs a single self-contained Weibo/ project (own src/, own .env, keywords from the
shared monitor_targets table, platform='weibo' / target_type='keyword') as ONE subprocess —
`python main.py` with cwd=Weibo/ (Apify "Weibo Scraper" actor, searchWeibo per keyword):
  - The scraper only APPENDS to its own Weibo/output/output.jsonl (deduped by weiboId, one
    line per post, never rewritten) and writes its own weibo_pipeline_runs row. It does NOT
    write weibo_posts: ingest.py is the loader. _weibo_merge_output() therefore folds that
    file (deduped by weiboId) into output/Weibo/weibo_posts.json, REPLACING the previous file:
    the first cycle (no output file yet) carries the whole archive so history reaches the
    table, afterwards only the posts fetched in the last WEIBO_MERGE_WINDOW_DAYS days (the
    archive grows forever, and weibo_posts.weibo_id UNIQUE + ON CONFLICT DO NOTHING makes
    re-reading a post harmless). db_scripts/weibo_schema.sql creates weibo_posts /
    weibo_pipeline_runs (+ translation/embedding/search columns) in step 0 of run_all.py.
  - The project was written for Windows: src/lockfile.py imports msvcrt, and src/main.py loads
    Weibo/.env with load_dotenv(override=True) (that .env points at a local dev database).
    Rather than editing the project, the worker starts it through a small bootstrap
    (_WEIBO_BOOTSTRAP): an fcntl-backed `msvcrt` stand-in, and load_dotenv forced to
    override=False so the environment this worker builds wins. That environment is this
    process's, with every NON-EMPTY value from Weibo/.env on top (APIFY_API_TOKEN, MAX_PAGES,
    BATCH_SIZE, DAILY_BUDGET_USD) and DB_* set to the framework database (ingest.DB_CONFIG):
    keywords are read from, and runs recorded in, the same database ingest.py writes to.
    APIFY_API_TOKEN: when Weibo/.env (or the environment) leaves it empty, the worker uses the
    Facebook scrapers' Apify token (facebook/config/config.json APIFY.TOKEN), read at run time
    and never logged — one Apify account for both, so a rotated Facebook token is picked up
    automatically. A token set in Weibo/.env always wins.
  - Exit 0 = the run finished (per-keyword failures are recorded as status 'partial' in
    weibo_pipeline_runs and do not change the exit code); non-zero = startup problem (missing
    token, DB unreachable, auth failure, another instance holding output/scraper.lock).
  - With no enabled platform='weibo' rows in monitor_targets the scraper has nothing to do
    (import them once with Weibo/scripts/import_keywords_to_db.py --execute).

ChirpWire runs a single self-contained ChirpWire/ project (own chirpwire_collector/, own .env,
hashtags from the shared monitor_targets table, platform='chirpwire' / target_type='hashtag') as
ONE subprocess — `python run_once.py` with cwd=ChirpWire/ (plain unauthenticated GETs of chirpwire.net's
internal explore search API, httpx + BeautifulSoup, one request every ~4 s, no browser, no API key):
  - The collector only APPENDS to its own ChirpWire/output/output.jsonl (one line per
    (post_id, hashtag_queried), each carrying its ~14 KB raw_html) and writes its own
    chirpwire_pipeline_runs row. It does NOT write chirpwire_posts: ingest.py is the loader.
    _chirpwire_merge_output() therefore folds that file into output/ChirpWire/chirpwire_posts.json
    with ONE record per post_id (the hashtag that found a post first wins — exactly chirpwire_posts'
    UNIQUE post_id), REPLACING the previous file: the first cycle (no output file yet) carries the whole
    archive so history reaches the table, afterwards only the posts first fetched in the last
    CHIRPWIRE_MERGE_WINDOW_DAYS days (the archive grows forever and is large; ON CONFLICT DO NOTHING
    makes re-reading a post harmless). db_scripts/chirpwire_schema.sql creates chirpwire_posts /
    chirpwire_pipeline_runs (+ translation/embedding/search columns) in step 0 of run_all.py.
  - Runs unchanged on Linux (filelock, httpx, psycopg v3 — `psycopg[binary]` must be installed in the
    venv that runs main.py). Its .env is read with load_dotenv(override=False), so the environment
    this worker builds wins: this process's env, every NON-EMPTY value from ChirpWire/.env on top
    (CHIRPWIRE_COOKIE), and DB_* set to the framework database (ingest.DB_CONFIG) — the delivered
    .env only holds placeholders, and the hashtags and run rows must live in the database
    ingest.py writes to.
  - Exit 0 = the run finished with every hashtag processed; 1 = some hashtags failed after retries
    (status 'partial_success'), all failed, or nothing could be loaded; also 0 when another
    instance holds logs/run_once.lock. With no enabled platform='chirpwire' hashtags in
    monitor_targets the worker does not launch the collector (it would record a 'failed' run every
    hour); import them once with ChirpWire/scripts/migrate_hashtags_to_db.py.

KashmirFight is a DATA-DROP platform: kashmirfight/ is a Windows-only collector (pywinauto drives the
Element Desktop window through UI Automation, README "Setup (Windows 10/11)") that appends the messages
of the Matrix rooms in config/rooms.json (KashmirFight, ...) to kashmirfight/all_data.json. It cannot
run on this Linux server and never touches the database, so the worker launches NOTHING:
  - The operator copies the collector's all_data.json into kashmirfight/ (rooms.json / media/ /
    the other files are not needed here). _kashmirfight_worker() validates it (a JSON list; a
    half-copied file keeps the previous output untouched), keeps ONE record per dedupe_key (the
    collector's own hash of username + timestamp + content + filename — message_id is always null and
    the record "id" is just its position in the file) and writes them to
    output/kashmirfight/kashmirfight_posts.json, REPLACING the previous file (the archive is small:
    ~480 messages, 0.4 MB, so it is carried whole rather than windowed).
  - ingest.py is the loader (ON CONFLICT DO NOTHING on dedupe_key, so a re-read never overwrites
    translated_message_content / embedding); db_scripts/kashmirfight_schema.sql creates
    kashmirfight_posts (+ translation/embedding/search columns) in step 0 of run_all.py.
  - With no new copy the cycle is a cheap no-op (nothing new to insert). The worker logs how old
    all_data.json and its newest message are and WARNS when the file is more than
    KASHMIRFIGHT_STALE_WARN_DAYS days old — i.e. when the Windows collector has not been run /
    copied over recently.

Rocket.Chat runs the self-contained RocketChat/ project (requests + SQLAlchemy + python-dotenv; channels in
config/config.json) as ONE subprocess — `python rocketchat_data.py --hours 24` with cwd=RocketChat/
(Rocket.Chat REST API on ROCKET_CHAT_BASE_URL / ROCKET_URL, default https://open.rocket.chat;
X-Auth-Token / X-User-Id):
  - Every run collects the LAST 24 HOURS of every enabled channel (channels.history, 100 per page,
    1 s apart; a few seconds to a minute in total), skips what is already in the DB (24 h dedup), writes
    the new messages to Postgres rocketchat_messages and logs the run to scraper_runs
    (rocketchat_pipeline_run view). It also writes rocket_chat_research_data_last24h.json (this run's
    channels -> messages) and a cumulative rocketchat_YYYY-MM.json into RocketChat/output/. The
    database is required for the collector itself (exit 2 when it is unreachable).
  - Credentials: ROCKET_CHAT_AUTH_TOKEN / ROCKET_CHAT_USER_ID (aliases ROCKET_AUTH_TOKEN /
    ROCKET_USER_ID; optionally ROCKET_CHAT_BASE_URL / ROCKET_URL) from RocketChat/.env or the
    environment; DB settings TARGETS_DB_* / DB_* (see RocketChat/README.md). .env.example is never
    read. Without credentials the collector is NOT launched (it would exit at once).
  - _rocketchat_merge_output() flattens rocket_chat_research_data_last24h.json into
    output/RocketChat/rocketchat_messages.json — ONE record per message_id (the message plus
    channel_name, workspace_url and collected_at) — and ACCUMULATES it across runs: a failed / partial
    run can never shrink it, and a message keeps the collected_at of its first sighting. A run that
    did not refresh the data file is not merged again. ingest.py loads that file into
    rocketchat_messages (ON CONFLICT DO NOTHING, so messages the collector already saved are skipped and
    translated_text / embedding are never overwritten); db_scripts/rocketchat_schema.sql creates /
    completes the table (+ run_id, translation/embedding/search columns) in step 0 of run_all.py.
  - On a timeout the collector's whole process group is killed.

Discord runs the self-contained discord_scraper/ project (Playwright; the delivered folder is nested:
discord_scraper/discord_scraper/ holds the code, discord_scraper/.venv is a Windows venv and unused) as
ONE subprocess — `python scrape.py` with cwd=<project folder>. It drives a persistent, logged-in
Chromium profile (config.json "profile_dir"; log in once with `python login.py`) through every channel,
forum post and thread of the servers the account joined, keeps the messages of the last 24 h that match
config/keywords.json, and:
  - writes everything inside its own folder: output/YYYY-MM/run_<ts>.json (meta + records, written when
    the run ENDS — also after SIGINT), output/YYYY-MM/all.jsonl, logs/YYYY-MM.log, data/seen.db (its own
    dedup). It never touches the database.
  - _discord_worker() folds the run files (one record per message_id, the first cycle in full, afterwards
    the last DISCORD_MERGE_WINDOW_DAYS days; every record gets collected_at = its run's time) into
    output/discord_scraper/discord_posts.json, REPLACING the previous file. ingest.py is the loader (ON
    CONFLICT DO NOTHING on message_id, into the existing discord_posts table);
    db_scripts/discord_schema.sql adds the translation/embedding/search columns in step 0 of run_all.py.
  - Because the scraper has no database logging, the worker writes ONE discord_pipeline_run row per
    cycle (status, servers/channels/messages, matched, duplicates already stored, "not logged in" /
    timeout failures) for the dashboard's Overview / Pipelines pages.
  - On the timeout scrape.py gets SIGINT first (it writes its run file in a finally block), then the
    whole process group (Playwright + Chromium) is killed, and any Chromium still holding the profile
    is swept. With no profile folder yet (not logged in) the scraper is NOT launched: one FAILED run row
    with the instruction instead.

Usage:
    python main.py
        Runs the normal full framework (all 22 platforms + ingestion).

    python main.py --pinterest-login
        One-off interactive helper: opens pinterest_daily_scraper_v2.py's
        own PINTEREST_PROFILE_PATH profile (pinterest/profiles/
        pinterest_001/ by default) in a VISIBLE browser window so you can
        log into Pinterest by hand. Does NOT run the other platforms and
        does NOT touch the single-instance lock.
"""

import asyncio
import importlib
import json
import logging
import multiprocessing
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

# ─────────────────────────────────────────────────────────────
# ROOT PATHS
# ─────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent

# PipelineLogger (backend/log_pipeline_step.py) lives in the sibling
# `backend` project, not inside social_media — add its parent directory to
# sys.path so `from backend.log_pipeline_step import PipelineLogger` below
# resolves regardless of this script's cwd (cron/nohup may launch it from
# anywhere).
_PROJECT_ROOT = BASE_DIR.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from backend.log_pipeline_step import PipelineLogger

# Monitoring targets (keywords / channels / profiles ...) live in PostgreSQL public.monitor_targets.
# These helpers replace the old "does config/keywords.json exist / how many entries" checks.
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
from target_store import load_targets as _ts_load_targets, load_target_rows as _ts_load_rows


def _db_targets(platform: str, target_type: str) -> list | None:
    """Enabled target values from monitor_targets, or None if the table cannot be read."""
    try:
        return list(_ts_load_targets(platform, target_type))
    except Exception:
        return None


def _db_target_count(platform: str, target_type: str) -> int | None:
    vals = _db_targets(platform, target_type)
    return None if vals is None else len(vals)


def _db_gate(log, label: str, platform: str, target_type: str) -> bool:
    """False (and log an error) when monitor_targets cannot be read; 0 targets still runs."""
    if _db_target_count(platform, target_type) is None:
        log.error("[%s] Could not read %s/%s targets from monitor_targets — skipping.",
                  label, platform, target_type)
        return False
    return True

OUTPUT = {
    "facebook":  BASE_DIR / "output" / "facebook",
    "instagram": BASE_DIR / "output" / "instagram",
    "reddit":    BASE_DIR / "output" / "reddit",
    "linkedin":  BASE_DIR / "output" / "linkedin",
    "youtube":   BASE_DIR / "output" / "youtube",
    "pinterest": BASE_DIR / "output" / "pinterest",
    "snapchat":  BASE_DIR / "output" / "snapchat",
    "telegram":  BASE_DIR / "output" / "telegram",
    "whatsapp":  BASE_DIR / "output" / "whatsapp",
    "twitter":   BASE_DIR / "output" / "twitter",
    "mastodon":  BASE_DIR / "output" / "mastodon",
    "truth_social": BASE_DIR / "output" / "truth_social",
    "tiktok":    BASE_DIR / "output" / "tiktok",
    "baidu_video": BASE_DIR / "output" / "BaiduVideo",
    "baidu_image": BASE_DIR / "output" / "BaiduImage",
    "baidu_tieba": BASE_DIR / "output" / "BaiduTieba",
    "x_crawler": BASE_DIR / "output" / "x-crawler",
    "weibo":     BASE_DIR / "output" / "Weibo",
    "chirpwire": BASE_DIR / "output" / "ChirpWire",
    "kashmirfight": BASE_DIR / "output" / "kashmirfight",
    "rocketchat": BASE_DIR / "output" / "RocketChat",
    "discord":   BASE_DIR / "output" / "discord_scraper",
    "truecaller": BASE_DIR / "output" / "truecaller",
    "wechat":    BASE_DIR / "output" / "WeChat",
}

LOGS_DIR = BASE_DIR / "logs"

# ─────────────────────────────────────────────────────────────
# INGESTION SETTINGS (runs automatically once all scrapers finish)
# ─────────────────────────────────────────────────────────────
RUN_INGEST_AUTOMATICALLY = True

# DB CLEANING / PREPROCESSING SETTINGS (runs automatically once scraping
# finishes, BEFORE ingest — so the clean_text_content() function + the
# BEFORE INSERT/UPDATE "clean_before_write" triggers are guaranteed present
# before ingest.py inserts this run's new rows, which are then cleaned at
# insert time by the trigger. run_all.py's watermark backfill covers rows
# already in the DB. Idempotent and cheap to re-run: the first run cleans
# every existing row, later runs only touch rows added since the last run.
RUN_DB_CLEANING_AUTOMATICALLY = True
DB_SCRIPTS_DIR             = BASE_DIR / "db_scripts"
DB_SCRIPTS_RUNNER          = "run_all.py"
DB_SCRIPTS_TIMEOUT_SECONDS = 60 * 90  # 90 minutes (first run backfills every table)

# TRANSLATION SETTINGS (runs automatically once ingestion finishes, before
# embedding, so embeddings are built from translated_<col> text when present)
RUN_TRANSLATION_AUTOMATICALLY = True

# EMBEDDING + FAISS SETTINGS (runs automatically once translation finishes)
RUN_EMBEDDING_AUTOMATICALLY = True

# ─────────────────────────────────────────────────────────────
# FACEBOOK SETTINGS (two independent pipelines, run as subprocesses,
# sequentially — same shape as Instagram/LinkedIn)
# ─────────────────────────────────────────────────────────────
FACEBOOK_DIR = BASE_DIR / "facebook"
FACEBOOK_DATA_SUBDIR = "data"

# Pipeline 1: src/facebook_data.py (Apify keyword-search scraper)
FACEBOOK_KEYWORD_SCRIPT_RELATIVE_PATH = Path("src") / "facebook_data.py"
FACEBOOK_KEYWORD_CONFIG_RELATIVE_PATH = Path("config") / "config.json"
FACEBOOK_KEYWORD_TIMEOUT_SECONDS = 60 * 30  # 30 minutes
FACEBOOK_KEYWORD_DEFAULT_OUTPUT_FILENAME = "facebook_trending_posts.json"

# Pipeline 2: src/facebook_profile_data.py (Apify per-profile post scraper)
FACEBOOK_PROFILE_SCRIPT_RELATIVE_PATH = Path("src") / "facebook_profile_data.py"
FACEBOOK_PROFILE_CONFIG_RELATIVE_PATH = Path("config") / "facebook_profile.json"
FACEBOOK_PROFILE_TIMEOUT_SECONDS = 60 * 30  # 30 minutes
FACEBOOK_PROFILE_DEFAULT_OUTPUT_FILENAME = "facebook_profile_posts.json"

# ─────────────────────────────────────────────────────────────
# INSTAGRAM SETTINGS
# ─────────────────────────────────────────────────────────────
INSTAGRAM_DIR          = BASE_DIR / "Instagram"
INSTAGRAM_DIR_FALLBACK = BASE_DIR / "instagram"
INSTAGRAM_SCRIPT_TIMEOUT_SECONDS = 60 * 45  # 45 minutes

# ─────────────────────────────────────────────────────────────
# REDDIT SETTINGS (self-contained project, run IN-PROCESS via import)
# ─────────────────────────────────────────────────────────────
REDDIT_DIR             = BASE_DIR / "reddit"
REDDIT_MODULE_FILENAME = "reddit_data.py"
REDDIT_KEYWORDS_FILE   = "config/keywords.json"
# reddit_data.py's own "already seen" table (it creates it if missing).
# Must NOT be reddit_posts — that is ingest.py's table, with a different schema.
REDDIT_DEDUPE_TABLE    = "reddit_ensembledata_seen"
REDDIT_SCRIPT_TIMEOUT_SECONDS      = 60 * 60 * 7  # 7 hours
REDDIT_HEARTBEAT_INTERVAL_SECONDS  = 60 * 15       # 15 minutes

# ─────────────────────────────────────────────────────────────
# PINTEREST SETTINGS (v2 — self-contained project, run as subprocess)
# ─────────────────────────────────────────────────────────────
PINTEREST_DIR    = BASE_DIR / "pinterest"
PINTEREST_SCRIPT = "pinterest_daily_scraper_v2.py"
PINTEREST_SCRIPT_TIMEOUT_SECONDS = 60 * 30  # 30 minutes

# ─────────────────────────────────────────────────────────────
# SNAPCHAT SETTINGS (self-contained project, run as subprocess via `-m`)
# ─────────────────────────────────────────────────────────────
SNAPCHAT_DIR    = BASE_DIR / "snapchat"
SNAPCHAT_MODULE = "snapchat.collectors.snap_search_scraper"
SNAPCHAT_SCRIPT_TIMEOUT_SECONDS = 60 * 45  # 45 minutes

# ─────────────────────────────────────────────────────────────
# LINKEDIN SETTINGS (v5 — two independent pipelines, run as subprocesses)
# ─────────────────────────────────────────────────────────────
LINKEDIN_DIR          = BASE_DIR / "linkedin"
LINKEDIN_DIR_FALLBACK = BASE_DIR / "linkedIn"
LINKEDIN_KEYWORDS_FILE      = "config/keywords.json"
LINKEDIN_STATE_FILENAME     = "linkedin_keyword_state.txt"
LINKEDIN_TEMP_KEYWORDS_FILE = "keywords_current_run.txt"
LINKEDIN_KEYWORD_SCRIPT     = "linkedin_pipeline_v5.py"
LINKEDIN_SOURCE_SCRIPT      = "linkedin_source_monitor_v2.py"
LINKEDIN_KEYWORDS_PER_RUN        = 50
LINKEDIN_KEYWORD_TIMEOUT_SECONDS = 60 * 45  # 45 minutes
LINKEDIN_SOURCE_TIMEOUT_SECONDS  = 60 * 20  # 20 minutes

# ─────────────────────────────────────────────────────────────
# YOUTUBE SETTINGS
# ─────────────────────────────────────────────────────────────
# Pipeline 1: keywordScraper_v4.py
#   Module:  YOUTUBE1.scripts.keywordScraper_v4
#   Writes:  output/youtube/youtube_comments_YYYYMMDD.jsonl  (comments)
#            output/youtube/youtube_videos_YYYYMMDD.jsonl    (video metadata)
#   Patches: OUTPUT_DIR -> out_dir
#            save_results_jsonl -> _yt_make_jsonl_saver (output/youtube/ + IST date)
#   insert_comments NOT patched — inserts to youtube_comments (ON CONFLICT
#            DO NOTHING); also written to JSONL for ingest.py.
#   upsert_video_metadata NOT patched — Pipeline 3 needs those DB rows.
#
# Pipeline 2: channel_monitor_v4.py
#   Module:  YOUTUBE1.scripts.channel_monitor_v4
#   Writes:  output/youtube/youtubeChannel_results_YYYYMMDD.jsonl  (comments)
#            output/youtube/youtube_videos_YYYYMMDD.jsonl          (videos, shared)
#   Patches: OUTPUT_DIR -> out_dir
#            save_results_jsonl -> _yt_make_jsonl_saver (IST-dated channel file)
#   insert_comments NOT patched — inserts to youtube_comments (ON CONFLICT
#            DO NOTHING); also written to JSONL for ingest.py.
#   upsert_video_metadata NOT patched — writes real rows into youtube_videos
#   (shaktidb_social, PG_*); Pipeline 3 needs those DB rows.
#
# Pipeline 3: video_enricher_v4.py
#   Module:  YOUTUBE1.scripts.video_enricher_v4
#   No JSONL output of its own — SELECTs youtube_videos rows where
#   transcript_fetch_status IS NULL, enriches them, UPDATEs in Postgres,
#   and merges enriched rows back into the day's youtube_videos_YYYYMMDD.jsonl
#   via its own upsert_videos_jsonl().
#   Log file: YOUTUBE1/logs/video_metadata_enricher.log
#   strip_argv=True required (argparse.parse_args() called at import time).
#   No patches needed.
#
# IMPORTANT: keywordScraper_v4.py and channel_monitor_v4.py import
# YOUTUBE1.utils.* directly (not youtube.utils.*). The sys.modules["youtube"]
# alias from _yt_alias_package() is still kept for any other internal YOUTUBE1
# modules that use hardcoded "youtube.*" import paths, and _yt_alias_package()
# also pre-loads YOUTUBE1/.env and fixes sys.path.
YOUTUBE_PKG_NAME = "YOUTUBE1"
YOUTUBE_DIR      = BASE_DIR / YOUTUBE_PKG_NAME
YOUTUBE_TZ       = ZoneInfo("Asia/Kolkata")

# Output filename prefixes — all different so no two pipelines ever collide:
YOUTUBE_COMMENTS_FILE_PREFIX = "youtube_comments"        # Pipeline 1 comments
YOUTUBE_VIDEOS_FILE_PREFIX   = "youtube_videos"          # Pipeline 1 video metadata
YOUTUBE_CHANNEL_FILE_PREFIX  = "youtubeChannel_results"  # Pipeline 2

# Hard ceiling on Pipeline 3 (transcript/metadata enrichment).
YOUTUBE_PIPELINE3_TIMEOUT_SECONDS = 60 * 60  # 1 hour

# ─────────────────────────────────────────────────────────────
# TELEGRAM SETTINGS (telegram_pipeline.py — imported in-process like Reddit)
# ─────────────────────────────────────────────────────────────
TELEGRAM_DIR          = BASE_DIR / "telegram"
TELEGRAM_CONFIG_FILE  = TELEGRAM_DIR / "config" / "config.json"
TELEGRAM_PIPELINE_MODULE = "telegram_pipeline"      # telegram/telegram_pipeline.py
TELEGRAM_SESSION_NAME = str(TELEGRAM_DIR / "session")
TELEGRAM_SCRIPT_TIMEOUT_SECONDS = 60 * 60 * 2      # 2 hours (batched channel scrape)

# ─────────────────────────────────────────────────────────────
# WHATSAPP SETTINGS
# ─────────────────────────────────────────────────────────────
WHATSAPP_DIR          = BASE_DIR / "Whatsapp"
WHATSAPP_DIR_FALLBACK = BASE_DIR / "whatsapp"
# whatsapp_scraper.py's own working file (config.json's
# scraper_settings.output_file), always written to
# whatsapp/output/<this> — see whatsapp_scraper.py's output_file
# construction. NOT the filename ingest.py looks for; see
# WHATSAPP_INGEST_OUTPUT_FILENAME below.
WHATSAPP_DEFAULT_OUTPUT_FILENAME        = "whatsapp-data.json"
# ingest.py's PLATFORM_FILENAMES["whatsapp"] — the merged file must be
# saved under THIS name in output/whatsapp/, deliberately different
# from WHATSAPP_DEFAULT_OUTPUT_FILENAME above, or ingest.py silently
# finds nothing to load for WhatsApp.
WHATSAPP_INGEST_OUTPUT_FILENAME         = "whatsapp_posts.json"
WHATSAPP_HARD_TIMEOUT_SECONDS           = 60 * 130  # 130 minutes
WHATSAPP_GRACEFUL_SHUTDOWN_WAIT_SECONDS = 30
WHATSAPP_FAST_FAILURE_THRESHOLD_SECONDS = 10
# How often the hard-timeout watchdog re-checks elapsed time while waiting
# on whatsapp_scraper.py's stdout. Decoupled from stdout activity on
# purpose — see _whatsapp_run_script()'s reader-thread docstring: a naive
# `for line in proc.stdout` blocks forever the moment the child stops
# producing output (e.g. stuck on a blocking input() prompt), which used to
# make WHATSAPP_HARD_TIMEOUT_SECONDS above dead code in exactly that case.
WHATSAPP_TIMEOUT_POLL_INTERVAL_SECONDS  = 1.0

# ─────────────────────────────────────────────────────────────
# TWITTER (X) SETTINGS (self-contained twitter/ project, run as subprocess
# — writes output/twitter/{tweets,profiles}.json directly, no merge step)
# ─────────────────────────────────────────────────────────────
TWITTER_DIR                    = BASE_DIR / "twitter"
TWITTER_SCRIPT_RELATIVE_PATH   = Path("src") / "main.py"
TWITTER_USERNAMES_RELATIVE_PATH = "usernames.json"
# twitter/src/config.py's DATA_DIR — where src/main.py writes its own
# tweets.json / profiles.json (project-local, NOT this framework's shared
# output/). _twitter_merge_output() copies from here into output/twitter/.
TWITTER_DATA_RELATIVE_PATH     = "data"
TWITTER_SCRIPT_TIMEOUT_SECONDS = 60 * 45  # 45 minutes

# ─────────────────────────────────────────────────────────────
# MASTODON SETTINGS (self-contained project, single script run as subprocess)
# ─────────────────────────────────────────────────────────────
MASTODON_DIR = BASE_DIR / "Mastodon_Social"
MASTODON_SCRIPT_TIMEOUT_SECONDS = 60 * 20  # 20 minutes

# ─────────────────────────────────────────────────────────────
# TRUTH SOCIAL SETTINGS (self-contained project, single script run as
# subprocess with --mode live --no-warp: live truthbrush leg only, direct
# connection, no WARP proxy, no RSS leg)
# ─────────────────────────────────────────────────────────────
TRUTH_SOCIAL_DIR = BASE_DIR / "truth_social"
# Generous timeout: no batch rotation across runs (every topic in
# config/keywords.json is attempted every run), and the live leg sleeps
# SLEEP_BETWEEN_VARIANTS seconds after EVERY variant across ~65 topics
# (some with 15-20 variants each) — a full live+rss run has been observed
# to legitimately take 35-40+ minutes even when most topics return zero
# results quickly.
TRUTH_SOCIAL_SCRIPT_TIMEOUT_SECONDS = 60 * 60  # 60 minutes

# ─────────────────────────────────────────────────────────────
# TIKTOK SETTINGS (self-contained tiktok/ project, run as
# `python -m src.main` subprocess with cwd=tiktok/ — EnsembleData keyword
# search, own progress.json batch-rotation cursor over config/keywords.json,
# writes output/all_posts.jsonl append-only, deduped by post_id)
# ─────────────────────────────────────────────────────────────
TIKTOK_DIR = BASE_DIR / "tiktok"
# 174 enabled keywords, --batch-size default 100/run (rotates the rest into
# the next run) — generous timeout in case of retries/rate limiting,
# consistent with Twitter's own batched-subprocess timeout.
TIKTOK_SCRIPT_TIMEOUT_SECONDS = 60 * 45  # 45 minutes

# ─────────────────────────────────────────────────────────────
# BAIDU VIDEO SETTINGS (self-contained BaiduVideo/ project, run as
# `python src/baidu_video_data.py` subprocess with cwd=BaiduVideo/ — Playwright
# keyword search on Haokan (keywords/*.json), DB-first upsert into
# baidu_video_posts, append-only archive at data/baidu_video_posts.jsonl)
# ─────────────────────────────────────────────────────────────
BAIDU_VIDEO_DIR = BASE_DIR / "BaiduVideo"
BAIDU_VIDEO_SCRIPT = "src/baidu_video_data.py"
BAIDU_VIDEO_PUSH_SCRIPT = "src/push_last_run.py"
# The crawl (all keywords x 3 workers) is the long part; the DB write comes only
# AFTER it, so a kill at the cap would strand that run's spool — the leftover
# spool is then stored by push_last_run.py (below) and again by the next run.
# main12.py lowers this to its own per-platform cap anyway.
BAIDU_VIDEO_SCRIPT_TIMEOUT_SECONDS = 60 * 90  # 90 minutes
# push_last_run.py only talks to the DB (no browser); upsert_with_retry inside it
# can wait 3 x 150 s if the DB is down, so give it room but bound it.
BAIDU_VIDEO_PUSH_TIMEOUT_SECONDS = 60 * 12  # 12 minutes
# Scraper exit codes (BaiduVideo/src/baidu_video_data.py)
BAIDU_VIDEO_EXIT_OK, BAIDU_VIDEO_EXIT_FAILED, BAIDU_VIDEO_EXIT_PARTIAL = 0, 1, 3
# output/BaiduVideo/baidu_video_posts.json holds the videos collected in the last N
# days (the scraper already stored them DB-first; ingest only back-fills misses), so
# the file stays small instead of growing by every video ever found.
BAIDU_VIDEO_OUTPUT_DAYS = 7
BAIDU_VIDEO_OUTPUT_FILENAME = "baidu_video_posts.json"  # see ingest.PLATFORM_FILENAMES
# One INFO line per keyword per worker ("... | w0 | [12/314] haokan | kw -> 19 results,
# 3 kept") is ~630 lines per run; those stay in BaiduVideo/logs/workers/. Everything
# else (NEW videos, warnings, errors, [CRAWL]/[PERSIST] summaries) is mirrored.
# A failed page load (Baidu unreachable / proxy down) also prints Playwright's multi-line
# "Call log:" block under every WARNING; the WARNING line itself carries the error, so the
# block is dropped too (it stays in the worker logs).
_BAIDU_VIDEO_NOISE_RE = re.compile(
    r"\| INFO \| w\d+ \| \[\d+/\d+\] "
    r"|^\s*Call log:$"
    r"|^\s+- (?:navigating to|waiting for|waiting until)\b"
)
# Chromium cannot be pointed at a proxy by the scraper (no option), so the child gets
# this sitecustomize.py on PYTHONPATH (written to a temp dir at run time; also loaded
# by the scraper's spawned workers). It only acts when BAIDU_VIDEO_CHROMIUM_PROXY is set.
_BAIDU_VIDEO_PROXY_SHIM = '''\
import os
_proxy = os.environ.get("BAIDU_VIDEO_CHROMIUM_PROXY")
if _proxy:
    try:
        from playwright.sync_api import BrowserType
        _orig_launch = BrowserType.launch_persistent_context

        def _launch_with_proxy(self, *args, **kwargs):
            kwargs.setdefault("proxy", {"server": _proxy})
            return _orig_launch(self, *args, **kwargs)

        BrowserType.launch_persistent_context = _launch_with_proxy
    except Exception:
        pass
'''

# ─────────────────────────────────────────────────────────────
# BAIDU IMAGE SETTINGS (self-contained BaiduImage/ project: `python run.py`
# scrapes Baidu's image acjson endpoint into outputs/YYYY-MM/baidu_images_<ts>.json,
# then `python push_to_db.py` stores it in baidu_images with 24h dedup and writes
# the baidu_image_pipeline_run row — both as subprocesses with cwd=BaiduImage/)
# ─────────────────────────────────────────────────────────────
BAIDU_IMAGE_DIR = BASE_DIR / "BaiduImage"
BAIDU_IMAGE_SCRAPE_SCRIPT = "run.py"
BAIDU_IMAGE_PUSH_SCRIPT = "push_to_db.py"
# A full scrape (~426 keywords x 2 pages, 4 workers) takes about 3 minutes; the
# caps only exist so a hung connection can never block the framework. A scrape
# killed at the cap leaves its live .jsonl behind, which push_to_db.py recovers.
BAIDU_IMAGE_SCRAPE_TIMEOUT_SECONDS = 60 * 25  # 25 minutes
BAIDU_IMAGE_PUSH_TIMEOUT_SECONDS = 60 * 15     # 15 minutes
# run.py's preflight GET of image.baidu.com fails on a fresh connection fairly often from
# this server (measured 2026-11-03: 9 of 20 direct attempts reset by peer, 0 of 20 through
# the WARP proxy BAIDU_PROXY in BaiduImage/.env), and one failed preflight makes run.py
# exit 1 within seconds — losing the whole hourly scrape. A scrape that dies this fast
# never started the keyword loop, so it is simply started again (nothing to clean up).
# A run that got going and failed / hit the timeout cap is NOT retried.
BAIDU_IMAGE_SCRAPE_ATTEMPTS = 3
BAIDU_IMAGE_SCRAPE_RETRY_WAIT_SECONDS = 20
BAIDU_IMAGE_SCRAPE_QUICK_FAIL_SECONDS = 120
# Single file under output/BaiduImage/ that ingest.py reads (see PLATFORM_FILENAMES there).
BAIDU_IMAGE_OUTPUT_FILENAME = "baidu_images.json"

# ─────────────────────────────────────────────────────────────
# BAIDU TIEBA SETTINGS (self-contained BaiduTieba/ project, run as
# `python src/baidu_tieba_data.py` subprocess with cwd=BaiduTieba/ — aiotieba
# forum scan + keyword search over config/zh_keywords.json, DB-first upsert into
# baidu_tieba_posts + own scraper_runs row, posts also appended to
# data/YYYY-MM/baidu_tieba_posts.json)
# ─────────────────────────────────────────────────────────────
BAIDU_TIEBA_DIR = BASE_DIR / "BaiduTieba"
BAIDU_TIEBA_SCRIPT = "src/baidu_tieba_data.py"
# The scraper keeps its posts in memory and only saves them (JSON + DB) when its crawl
# ends; it caps the crawl at MAX_RUN_SECONDS (config.json, default 3600). main12 lowers
# this timeout to 48 min, so _baidu_tieba_run_script hands the scraper a MAX_RUN_SECONDS of
# (this timeout - BAIDU_TIEBA_SAVE_MARGIN_SECONDS) unless config.json sets its own — the
# crawl then stops itself in time and still saves. Real runs take roughly 25-40 minutes.
BAIDU_TIEBA_SCRIPT_TIMEOUT_SECONDS = 60 * 65  # 65 minutes
BAIDU_TIEBA_SAVE_MARGIN_SECONDS = 60 * 5      # left for the DB upsert + run record after the crawl
# Single file under output/BaiduTieba/ that ingest.py reads (see PLATFORM_FILENAMES there).
BAIDU_TIEBA_OUTPUT_FILENAME = "baidu_tieba_posts.json"
# Posts collected more than this many days ago are not carried into that file.
BAIDU_TIEBA_MERGE_WINDOW_DAYS = 7

# sitecustomize shim for the Tieba scraper (written to a temp dir on the child's
# PYTHONPATH by _baidu_tieba_apply_proxy; python imports it at start-up, so it also
# covers the detached push_pending.py helper). Three independent parts, each only
# active when main.py set its environment variable:
#   BAIDU_TIEBA_SOCKS_PROXY  tunnel asyncio TCP connections through that SOCKS5 proxy
#                            (aiotieba/aiohttp cannot use SOCKS; tieba.baidu.com resets
#                            direct connections from this server). aiohttp >= 3.10 opens
#                            the socket itself via aiohappyeyeballs and then calls
#                            loop.create_connection(sock=...), so both are patched.
#                            Loopback/private addresses stay direct.
#   BAIDU_TIEBA_PIN_DB_*     re-apply the framework DB settings after the scraper's
#                            load_dotenv(override=True) of BaiduTieba/.env.
#   BAIDU_TIEBA_MAX_RUN_SECONDS  default for config.json BAIDU_TIEBA.MAX_RUN_SECONDS
#                            (setdefault: a value set in config.json always wins).
_BAIDU_TIEBA_SHIM = r'''
import os

_proxy = os.environ.get("BAIDU_TIEBA_SOCKS_PROXY")
if _proxy:
    try:
        import asyncio
        import ipaddress
        import socket
        import struct
        from urllib.parse import urlsplit

        _u = urlsplit(_proxy)
        _ph, _pp = _u.hostname or "127.0.0.1", _u.port or 1080

        def _is_local(host):
            if host in ("localhost", ""):
                return True
            try:
                ip = ipaddress.ip_address(host)
                return ip.is_loopback or ip.is_private or ip.is_link_local
            except ValueError:
                return False

        def _handshake(host, port):
            s = socket.create_connection((_ph, _pp), timeout=15)
            try:
                s.sendall(b"\x05\x01\x00")
                if s.recv(2) != b"\x05\x00":
                    raise OSError("SOCKS5 proxy refused no-auth")
                try:
                    ip = ipaddress.ip_address(host)
                    addr = (b"\x01" if ip.version == 4 else b"\x04") + ip.packed
                except ValueError:
                    hb = host.encode("idna")
                    addr = b"\x03" + bytes([len(hb)]) + hb
                s.sendall(b"\x05\x01\x00" + addr + struct.pack(">H", int(port)))

                def _read(n):
                    buf = b""
                    while len(buf) < n:
                        chunk = s.recv(n - len(buf))
                        if not chunk:
                            raise OSError("SOCKS5 proxy closed the connection")
                        buf += chunk
                    return buf

                head = _read(4)
                if head[1] != 0:
                    raise OSError("SOCKS5 connect to %s:%s failed (code %d)" % (host, port, head[1]))
                if head[3] == 1:
                    _read(6)
                elif head[3] == 4:
                    _read(18)
                else:
                    _read(_read(1)[0] + 2)
                s.settimeout(None)
                s.setblocking(False)
                return s
            except BaseException:
                s.close()
                raise

        _orig_cc = asyncio.base_events.BaseEventLoop.create_connection

        async def _cc(self, protocol_factory, host=None, port=None, **kw):
            if host and port and kw.get("sock") is None and not _is_local(str(host)):
                sock = await self.run_in_executor(None, _handshake, str(host), port)
                for k in ("local_addr", "happy_eyeballs_delay", "interleave", "family", "proto", "flags"):
                    kw.pop(k, None)
                if kw.get("ssl") and not kw.get("server_hostname"):
                    kw["server_hostname"] = str(host)
                return await _orig_cc(self, protocol_factory, sock=sock, **kw)
            return await _orig_cc(self, protocol_factory, host, port, **kw)

        asyncio.base_events.BaseEventLoop.create_connection = _cc

        try:
            import aiohappyeyeballs
            _orig_sc = aiohappyeyeballs.start_connection

            async def _sc(addr_infos, **kw):
                infos = list(addr_infos)
                if infos:
                    host, port = str(infos[0][4][0]), infos[0][4][1]
                    if not _is_local(host):
                        loop = kw.get("loop") or asyncio.get_running_loop()
                        return await loop.run_in_executor(None, _handshake, host, port)
                return await _orig_sc(addr_infos, **kw)

            aiohappyeyeballs.start_connection = _sc
        except Exception:
            pass
    except Exception:
        pass

_pin = {k: os.environ["BAIDU_TIEBA_PIN_" + k]
        for k in ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD")
        if os.environ.get("BAIDU_TIEBA_PIN_" + k)}
if _pin:
    try:
        import dotenv
        _orig_load_dotenv = dotenv.load_dotenv

        def _load_dotenv(*args, **kwargs):
            result = _orig_load_dotenv(*args, **kwargs)
            os.environ.update(_pin)
            return result

        dotenv.load_dotenv = _load_dotenv
    except Exception:
        pass

_max_run = os.environ.get("BAIDU_TIEBA_MAX_RUN_SECONDS")
if _max_run:
    try:
        import json
        _orig_loads = json.loads

        def _loads(*args, **kwargs):
            result = _orig_loads(*args, **kwargs)
            if isinstance(result, dict) and isinstance(result.get("BAIDU_TIEBA"), dict):
                result["BAIDU_TIEBA"].setdefault("MAX_RUN_SECONDS", float(_max_run))
            return result

        json.loads = _loads
    except Exception:
        pass
'''

# ─────────────────────────────────────────────────────────────
# X-CRAWLER SETTINGS (self-contained x-crawler/ project: Playwright crawler for
# x.com, logged in with the X_AUTH_TOKEN/X_CT0 cookies from x-crawler/.env. Run as
# `python main.py --config <chunk config>` subprocesses with cwd=x-crawler/. DB-first:
# each run upserts into x_posts / x_profiles itself and exports
# output/tweets_<ts>.json + .jsonl at the END of the run, so the worker runs the
# targets in chunks (a kill only loses the chunk in flight) and merges the new
# exports into output/x-crawler/x_posts.json for ingest.py)
# ─────────────────────────────────────────────────────────────
X_CRAWLER_DIR = BASE_DIR / "x-crawler"
X_CRAWLER_SCRIPT = "main.py"
X_CRAWLER_CONFIG_RELATIVE_PATH = Path("config") / "keywords.json"
# ~15-20 s per profile / keyword search, so a 25-target chunk takes 5-10 minutes.
X_CRAWLER_CHUNK_SIZE = 25
# Whole worker budget; main12 lowers it to its own per-platform cap. No new chunk is
# started with less than X_CRAWLER_MIN_CHUNK_SECONDS left.
X_CRAWLER_SCRIPT_TIMEOUT_SECONDS = 60 * 45  # 45 minutes
X_CRAWLER_MIN_CHUNK_SECONDS = 60 * 5
# Single file under output/x-crawler/ that ingest.py reads (see PLATFORM_FILENAMES there).
X_CRAWLER_OUTPUT_FILENAME = "x_posts.json"
# Tweets scraped more than this many days ago are not kept in that file (they are in x_posts).
X_CRAWLER_MERGE_WINDOW_DAYS = 7
# Round-robin cursor + the export files already merged. Lives in logs/, not in output/
# (the framework counts every *.json under output/<platform>/ as scraped items).
X_CRAWLER_STATE_FILE = LOGS_DIR / "x_crawler_state.json"
X_CRAWLER_CHUNK_CONFIG_FILE = LOGS_DIR / "x_crawler_chunk_config.json"
# x-crawler/main.py exits with this code when X throttles/restricts the account. The cycle
# then pauses for a cooldown (doubling on every consecutive hit, capped) and resumes by
# itself from the unfinished chunk; a fully successful chunk resets it.
X_CRAWLER_EXIT_RATE_LIMITED = 75
X_CRAWLER_COOLDOWN_BASE_SECONDS = 30 * 60
X_CRAWLER_COOLDOWN_MAX_SECONDS = 6 * 60 * 60
_X_CRAWLER_COOLDOWN_KEYS = ("cooldown_until", "cooldown_set_at", "rate_limit_strikes")

# ─────────────────────────────────────────────────────────────
# WEIBO SETTINGS (self-contained Weibo/ project, run as `python main.py` subprocess
# with cwd=Weibo/ — Apify "Weibo Scraper" actor (searchWeibo) once per keyword of the
# shared monitor_targets table, platform='weibo'. The scraper appends the posts to
# Weibo/output/output.jsonl (deduped by weiboId) and writes weibo_pipeline_runs; it never
# writes weibo_posts, so ingest.py loads output/Weibo/weibo_posts.json into it)
# ─────────────────────────────────────────────────────────────
WEIBO_DIR = BASE_DIR / "Weibo"
WEIBO_SCRIPT = "main.py"
# BATCH_SIZE in Weibo/.env rotates a few keywords per run (seconds to a few minutes); with
# BATCH_SIZE=0 every enabled keyword runs in one go, which the project README puts at well
# over an hour for ~160 keywords. Safety net only; main12 lowers it to its own cap.
WEIBO_SCRIPT_TIMEOUT_SECONDS = 60 * 45  # 45 minutes
# Weibo's scraper project file (relative to WEIBO_DIR) holding the posts, one JSON object per line.
WEIBO_SOURCE_RELATIVE_PATH = Path("output") / "output.jsonl"
# Single file under output/Weibo/ that ingest.py reads (see PLATFORM_FILENAMES there).
WEIBO_OUTPUT_FILENAME = "weibo_posts.json"
# After the first cycle only posts fetched within this many days are carried into that file
# (weibo_posts keeps them all; the window just has to cover a DB outage).
WEIBO_MERGE_WINDOW_DAYS = 7
# Runs Weibo/main.py unchanged on Linux: the project was written for Windows.
#  1. src/lockfile.py does `import msvcrt` (msvcrt.locking LK_NBLCK/LK_UNLCK on a 1-byte
#     file) — an fcntl.flock-backed stand-in is registered, but ONLY while src.lockfile is
#     imported (lockfile keeps its own reference): subprocess.py decides it is running on
#     Windows when `import msvcrt` succeeds and then fails on `import _winapi`, so the
#     stand-in must not stay visible to the rest of the process. Contention still raises
#     OSError, which the project turns into its "another instance is already running" exit.
#  2. src/main.py calls load_dotenv(.env, override=True), so Weibo/.env (a local dev database
#     in the delivered copy) would beat the DB_* this worker passes in — load_dotenv is forced
#     to override=False, so what _weibo_env() built wins (values only the .env has still load).
# cwd is Weibo/, so `src` imports exactly as `python main.py` would.
_WEIBO_BOOTSTRAP = """
import os, sys, types
if os.name != "nt":
    import fcntl
    _m = types.ModuleType("msvcrt")
    _m.LK_UNLCK, _m.LK_LOCK, _m.LK_NBLCK = 0, 1, 2
    def _locking(fd, mode, nbytes):
        if mode == _m.LK_UNLCK:
            fcntl.flock(fd, fcntl.LOCK_UN)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | (fcntl.LOCK_NB if mode == _m.LK_NBLCK else 0))
    _m.locking = _locking
    sys.modules["msvcrt"] = _m
    try:
        import src.lockfile
    finally:
        del sys.modules["msvcrt"]
import dotenv
_load_dotenv = dotenv.load_dotenv
def _load_dotenv_no_override(*args, **kwargs):
    kwargs["override"] = False
    return _load_dotenv(*args, **kwargs)
dotenv.load_dotenv = _load_dotenv_no_override
sys.argv = ["main.py"]
from src.main import main
main()
"""

# ─────────────────────────────────────────────────────────────
# CHIRPWIRE SETTINGS (self-contained ChirpWire/ project, run as `python run_once.py`
# subprocess with cwd=ChirpWire/ — hashtag search of chirpwire.net's internal explore API
# for every enabled monitor_targets row platform='chirpwire' / target_type='hashtag'. The
# collector appends the posts to ChirpWire/output/output.jsonl (one line per post_id +
# hashtag) and writes chirpwire_pipeline_runs; it never writes chirpwire_posts, so ingest.py
# loads output/ChirpWire/chirpwire_posts.json into it)
# ─────────────────────────────────────────────────────────────
CHIRPWIRE_DIR = BASE_DIR / "ChirpWire"
CHIRPWIRE_SCRIPT = "run_once.py"
# A full pass over ~65 hashtags took ~7.5 minutes in the project's own logs (one request every
# ~4 s, stops per hashtag at the 24 h lookback), but the worst case is max_pages=20 for every
# hashtag (~85 minutes). The collector has no time cap of its own and writes each hashtag's posts
# as soon as that hashtag is done, so a kill loses only the run summary row. Safety net only;
# main12 lowers it to its own cap.
CHIRPWIRE_SCRIPT_TIMEOUT_SECONDS = 60 * 45  # 45 minutes
# ChirpWire's collector file holding the posts, one JSON object per line (relative to CHIRPWIRE_DIR).
CHIRPWIRE_SOURCE_RELATIVE_PATH = Path("output") / "output.jsonl"
# Single file under output/ChirpWire/ that ingest.py reads (see PLATFORM_FILENAMES there).
CHIRPWIRE_OUTPUT_FILENAME = "chirpwire_posts.json"
# After the first cycle only posts first fetched within this many days are carried into that file
# (chirpwire_posts keeps them all; the window just has to cover a DB outage). Each record carries
# its ~14 KB raw_html, so this is kept short.
CHIRPWIRE_MERGE_WINDOW_DAYS = 3

# ─────────────────────────────────────────────────────────────
# KASHMIRFIGHT SETTINGS (kashmirfight/ — Windows-only Element Desktop collector, see the module
# docstring: nothing is launched here; the operator copies its all_data.json into kashmirfight/
# and _kashmirfight_worker folds it into output/kashmirfight/ for ingest.py)
# ─────────────────────────────────────────────────────────────
KASHMIRFIGHT_DIR = BASE_DIR / "kashmirfight"
# The collector's main output: a JSON array of message records (relative to KASHMIRFIGHT_DIR).
KASHMIRFIGHT_SOURCE_FILENAME = "all_data.json"
# Single file under output/kashmirfight/ that ingest.py reads (see PLATFORM_FILENAMES there).
KASHMIRFIGHT_OUTPUT_FILENAME = "kashmirfight_posts.json"
# all_data.json older than this many days (by file time) is reported as stale in the log.
KASHMIRFIGHT_STALE_WARN_DAYS = 3

# ─────────────────────────────────────────────────────────────
# ROCKET.CHAT SETTINGS (self-contained RocketChat/ project, run as `python rocketchat_data.py
# --hours 24` subprocess with cwd=that folder — Rocket.Chat REST API collection of the channels in
# config/config.json; the collector saves new messages to Postgres itself and writes
# RocketChat/output/rocket_chat_research_data_last24h.json, which is flattened into
# output/RocketChat/rocketchat_messages.json for ingest.py)
# ─────────────────────────────────────────────────────────────
ROCKETCHAT_DIR = BASE_DIR / "RocketChat"
ROCKETCHAT_SCRIPT = "rocketchat_data.py"
# Collection window handed to the script (--hours). One cycle is ~1 h apart, so 24 h overlaps
# generously (the collector and ingest.py both dedup) and survives a few missed cycles.
ROCKETCHAT_WINDOW_HOURS = 24
# A 24 h run over 10 channels takes seconds to a minute; main12 lowers this to its own cap.
ROCKETCHAT_SCRIPT_TIMEOUT_SECONDS = 60 * 15  # 15 minutes
# The collector's per-run output (relative to ROCKETCHAT_DIR): {"collected_at": ..., "channels": [
# {"channel_name": ..., "messages": [...]}, ...]}. It is overwritten by every run.
ROCKETCHAT_SOURCE_FILENAME = "output/rocket_chat_research_data_last24h.json"
# Single file under output/RocketChat/ that ingest.py reads (see PLATFORM_FILENAMES there).
ROCKETCHAT_OUTPUT_FILENAME = "rocketchat_messages.json"
# Workspace used by the collector when no URL is set in the environment / .env.
ROCKETCHAT_DEFAULT_URL = "https://open.rocket.chat"

# ─────────────────────────────────────────────────────────────
# DISCORD SETTINGS (discord_scraper/ — Playwright keyword scraper over the Discord servers the
# logged-in account joined, run as `python scrape.py` subprocess with cwd=<project folder>. The
# delivered folder is nested (discord_scraper/discord_scraper/ is the project, discord_scraper/.venv
# a Windows venv that is not used); the project keeps its run files / logs / dedup db inside its own
# folder and never touches the database, so ingest.py loads output/discord_scraper/discord_posts.json)
# ─────────────────────────────────────────────────────────────
DISCORD_DIR_CANDIDATES = (
    BASE_DIR / "discord_scraper" / "discord_scraper",
    BASE_DIR / "discord_scraper",
)
DISCORD_SCRIPT = "scrape.py"
# A run crawls every channel of every joined server for the last 24 h (~10 min for 2 servers / 33
# channels in the project's own logs; its own caps are server_timeout_seconds per server). Safety net
# only; main12 lowers it to its own cap. On expiry scrape.py is sent SIGINT first (it writes its run
# file in a finally block), then the whole process group is killed after the grace period.
DISCORD_SCRIPT_TIMEOUT_SECONDS = 60 * 45  # 45 minutes
DISCORD_GRACEFUL_STOP_SECONDS = 60
# Single file under output/discord_scraper/ that ingest.py reads (see PLATFORM_FILENAMES there).
DISCORD_OUTPUT_FILENAME = "discord_posts.json"
# After the first cycle only runs generated within this many days are carried into that file
# (discord_posts keeps every message; the window just has to cover a DB outage).
DISCORD_MERGE_WINDOW_DAYS = 3
# pipeline_name of the discord_pipeline_run rows (same as the earlier Discord scraper's rows).
DISCORD_PIPELINE_NAME = "discord_keyword_scraper"

# ─────────────────────────────────────────────────────────────
# FOLDER CREATION
# ─────────────────────────────────────────────────────────────
def create_folders() -> None:
    for path in list(OUTPUT.values()) + [LOGS_DIR]:
        path.mkdir(parents=True, exist_ok=True)
    TELEGRAM_DIR.mkdir(parents=True, exist_ok=True)


# ─────────────────────────────────────────────────────────────
# LOGGER FACTORY
# ─────────────────────────────────────────────────────────────
def setup_logger(name: str, log_file: Path) -> logging.Logger:
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    # video_enricher_v4.py calls logging.basicConfig() at import time,
    # which installs a handler on the ROOT logger pointed at
    # YOUTUBE1/logs/video_metadata_enricher.log. Loggers propagate to root
    # by default, so without this every platform's log lines would also
    # get duplicated into that file the moment that module is imported.
    logger.propagate = False
    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    # Size-rotated: logs/main12.log grew to 10 GB with a plain FileHandler. LOG_MAX_MB (default 200) x LOG_BACKUPS (default 3).
    from logging.handlers import RotatingFileHandler
    for handler in [
        RotatingFileHandler(
            log_file, maxBytes=int(float(os.environ.get("LOG_MAX_MB", "200")) * 1024 * 1024),
            backupCount=int(os.environ.get("LOG_BACKUPS", "3")), encoding="utf-8",
        ),
        logging.StreamHandler(sys.stdout),
    ]:
        handler.setFormatter(fmt)
        logger.addHandler(handler)
    return logger


# ─────────────────────────────────────────────────────────────
# FACEBOOK HELPERS (facebook/ — two standalone scripts, each run as its
# own subprocess: Pipeline 1 keyword search, Pipeline 2 profile monitor)
# ─────────────────────────────────────────────────────────────

def _facebook_load_env(facebook_dir: Path, log: logging.Logger) -> None:
    env_file = facebook_dir / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)
        log.info("[Facebook] Pre-loaded environment variables from %s", env_file)
    else:
        log.warning(
            "[Facebook] No .env file found at %s — facebook_pipeline_run "
            "logging will silently fail to reach Postgres (see "
            "FacebookPipelineRunLogger.py's PROJECT_ROOT path bug in this "
            "worker's docstring) unless DB_HOST/PORT/NAME/USER/PASSWORD "
            "are already set in the environment some other way. The scrape "
            "itself is unaffected either way — this only breaks the new "
            "facebook_pipeline_run audit table.",
            env_file,
        )


def _facebook_count_enabled_keywords(config_file: Path) -> int | None:
    try:
        with open(config_file, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        return sum(1 for kw in cfg.get("TREND_KEYWORDS", []) if kw.get("enabled", True))
    except Exception:
        return None


def _facebook_read_output_filename(config_file: Path, log: logging.Logger) -> str:
    try:
        with open(config_file, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        name = cfg.get("FACEBOOK", {}).get("OUTPUT_FILE")
        if name:
            return name
        log.warning(
            "[Facebook] FACEBOOK.OUTPUT_FILE missing in %s — falling back to '%s'.",
            config_file, FACEBOOK_KEYWORD_DEFAULT_OUTPUT_FILENAME,
        )
    except Exception as exc:
        log.warning(
            "[Facebook] Could not read %s: %s — falling back to '%s'.",
            config_file, exc, FACEBOOK_KEYWORD_DEFAULT_OUTPUT_FILENAME,
        )
    return FACEBOOK_KEYWORD_DEFAULT_OUTPUT_FILENAME


def _facebook_count_enabled_profiles(config_file: Path) -> int | None:
    try:
        with open(config_file, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        return sum(1 for p in cfg.get("PROFILES", []) if p.get("enabled", True))
    except Exception:
        return None


def _facebook_read_profile_output_filename(config_file: Path, log: logging.Logger) -> str:
    try:
        with open(config_file, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        name = cfg.get("PROFILE", {}).get("OUTPUT_FILE")
        if name:
            return name
        log.warning(
            "[Facebook] PROFILE.OUTPUT_FILE missing in %s — falling back to '%s'.",
            config_file, FACEBOOK_PROFILE_DEFAULT_OUTPUT_FILENAME,
        )
    except Exception as exc:
        log.warning(
            "[Facebook] Could not read %s: %s — falling back to '%s'.",
            config_file, exc, FACEBOOK_PROFILE_DEFAULT_OUTPUT_FILENAME,
        )
    return FACEBOOK_PROFILE_DEFAULT_OUTPUT_FILENAME


def _facebook_run_script(
    facebook_dir: Path,
    script_relative_path: Path,
    label: str,
    log: logging.Logger,
    timeout_seconds: int,
) -> bool:
    script_path = facebook_dir / script_relative_path
    if not script_path.exists():
        log.error("[Facebook] %s not found at %s — skipping.", label, script_path)
        return False

    log.info("=" * 55)
    log.info("[Facebook] Starting %s", label)
    log.info("=" * 55)

    start = time.perf_counter()
    try:
        child_env = dict(os.environ)
        child_env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-u", str(script_path)],
            cwd=str(facebook_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
        )
    except Exception:
        log.exception("[Facebook] %s — failed to launch subprocess.", label)
        return False

    timed_out = False
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log.info("[Facebook] %s | %s", label, line)
            if timeout_seconds and (time.perf_counter() - start) > timeout_seconds:
                log.warning(
                    "[Facebook] %s exceeded %d min timeout — terminating.",
                    label, timeout_seconds // 60,
                )
                proc.kill()
                timed_out = True
                break
        proc.wait(timeout=30)
    except Exception:
        log.exception("[Facebook] %s — error while reading subprocess output.", label)
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass

    elapsed = time.perf_counter() - start
    if timed_out:
        log.error("[Facebook] %s timed out and was killed after %.1f min.", label, elapsed / 60)
        return False
    if proc.returncode == 0:
        log.info("[Facebook] %s completed in %.1f min.", label, elapsed / 60)
        return True

    log.error(
        "[Facebook] %s exited with code %s after %.1f min — see output above.",
        label, proc.returncode, elapsed / 60,
    )
    return False


def _facebook_merge_output(
    facebook_dir: Path,
    filename: str,
    dest_dir: Path,
    dedup_key: str,
    log: logging.Logger,
) -> None:
    src = facebook_dir / FACEBOOK_DATA_SUBDIR / filename
    if not src.exists():
        log.warning(
            "[Facebook] Expected output file not found: %s — nothing to merge "
            "(the scraper likely produced zero new posts this run, or "
            "hasn't written its first file yet).",
            src,
        )
        return

    try:
        with open(src, "r", encoding="utf-8") as f:
            new_posts = json.load(f)
        if not isinstance(new_posts, list):
            log.warning("[Facebook] %s is not a JSON array — skipping merge.", src)
            return
    except Exception as exc:
        log.error("[Facebook] Could not read %s: %s — skipping merge.", src, exc)
        return

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / filename

    existing_posts: list = []
    existing_keys: set = set()
    if dest_file.exists():
        try:
            with open(dest_file, "r", encoding="utf-8") as f:
                existing_posts = json.load(f)
            if not isinstance(existing_posts, list):
                existing_posts = []
            existing_keys = {
                row.get(dedup_key)
                for row in existing_posts
                if isinstance(row, dict) and row.get(dedup_key)
            }
        except Exception as exc:
            log.warning("[Facebook] Could not read %s: %s — starting fresh.", dest_file, exc)
            existing_posts, existing_keys = [], set()

    added = 0
    for post in new_posts:
        key = post.get(dedup_key) if isinstance(post, dict) else None
        if key and key in existing_keys:
            continue
        if key:
            existing_keys.add(key)
        existing_posts.append(post)
        added += 1

    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(existing_posts, f, ensure_ascii=False, indent=2, default=str)
        tmp_file.replace(dest_file)
        log.info(
            "[Facebook] %s — merged %d new / %d total → %s",
            filename, added, len(existing_posts), dest_file,
        )
    except Exception as exc:
        log.error("[Facebook] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────
# WHATSAPP HELPERS
# ─────────────────────────────────────────────────────────────

def _whatsapp_locate_dir(log: logging.Logger):
    for candidate in (WHATSAPP_DIR, WHATSAPP_DIR_FALLBACK):
        if candidate.exists():
            return candidate
    log.error(
        "[WhatsApp] Project folder not found at %s or %s — skipping.",
        WHATSAPP_DIR, WHATSAPP_DIR_FALLBACK,
    )
    return None


def _whatsapp_read_output_filename(config_file: Path, log: logging.Logger) -> str:
    try:
        with open(config_file, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        name = cfg.get("scraper_settings", {}).get("output_file")
        if name:
            return name
        log.warning(
            "[WhatsApp] scraper_settings.output_file missing in %s — falling "
            "back to '%s'.",
            config_file, WHATSAPP_DEFAULT_OUTPUT_FILENAME,
        )
    except Exception as exc:
        log.warning(
            "[WhatsApp] Could not read %s: %s — falling back to '%s'.",
            config_file, exc, WHATSAPP_DEFAULT_OUTPUT_FILENAME,
        )
    return WHATSAPP_DEFAULT_OUTPUT_FILENAME


def _whatsapp_expected_log_file(whatsapp_dir: Path) -> Path:
    """
    Mirrors whatsapp_scraper.py's own DEFAULT_LOG_FILE construction.
    config.json has no "logging.log_file" override in this deployment,
    so this is where its RotatingFileHandler actually writes:
    whatsapp/logs/<UTC year>/<UTC month>/whatsapp_channel_monitor.log —
    NOT whatsapp/whatsapp_scraper.log (that file doesn't exist).
    """
    now = datetime.now(timezone.utc)
    return (
        whatsapp_dir / "logs" / f"{now.year:04d}" / f"{now.month:02d}"
        / "whatsapp_channel_monitor.log"
    )


def _whatsapp_kill_chrome_profile(profile_dir: Path, log: logging.Logger) -> None:
    """
    Sweeps for and kills, by PID, any chrome/chromedriver process still
    holding whatsapp_dir/chrome_profile open after whatsapp_scraper.py's own
    process has exited. Selenium launches Chrome as a descendant of that
    process, not of main.py — a plain proc.kill() reaps the top-level PID
    but can leave Chrome (and chromedriver) running as an orphan, which
    keeps the live WhatsApp Web session alive and holds a lock on
    chrome_profile/ that makes the NEXT run fail with "DevToolsActivePort
    file doesn't exist" (see the note in _whatsapp_run_script's caller).
    Matches processes by profile_dir appearing in their own command line, so
    only this WhatsApp profile's browser is touched — never unrelated Chrome
    windows on the machine.
    """
    profile_str = str(profile_dir.resolve())

    try:
        if os.name == "nt":
            result = subprocess.run(
                ["wmic", "process", "get", "ProcessId,CommandLine"],
                capture_output=True, text=True, timeout=15,
            )
            lines = result.stdout.splitlines()
        else:
            result = subprocess.run(
                ["ps", "-eo", "pid,args"],
                capture_output=True, text=True, timeout=15,
            )
            lines = result.stdout.splitlines()[1:]
    except Exception:
        log.exception(
            "[WhatsApp] Could not list system processes to check for a "
            "lingering Chrome holding %s — skipping the post-exit sweep.",
            profile_dir,
        )
        return

    killed = []
    for line in lines:
        line = line.strip()
        if not line or profile_str not in line or "chrome" not in line.lower():
            continue

        pid = None
        if os.name == "nt":
            m = re.search(r"(\d+)\s*$", line)
            if m:
                pid = int(m.group(1))
        else:
            parts = line.split(None, 1)
            if parts:
                try:
                    pid = int(parts[0])
                except ValueError:
                    pid = None

        if pid is None or pid == os.getpid():
            continue

        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/PID", str(pid)],
                    capture_output=True, timeout=10,
                )
            else:
                os.kill(pid, signal.SIGKILL)
            killed.append(pid)
        except ProcessLookupError:
            pass
        except Exception:
            log.warning("[WhatsApp] Failed to kill lingering Chrome PID %d.", pid)

    if killed:
        log.warning(
            "[WhatsApp] Killed %d lingering Chrome/chromedriver process(es) "
            "still holding profile %s after whatsapp_scraper.py exited: "
            "PID(s) %s. This clears the live WhatsApp Web session so the "
            "next run can reacquire the profile cleanly.",
            len(killed), profile_dir, killed,
        )
    else:
        log.info(
            "[WhatsApp] No lingering Chrome/chromedriver process found for "
            "profile %s after exit — nothing to clean up.", profile_dir,
        )


def _whatsapp_kill_process_tree(proc: subprocess.Popen, log: logging.Logger) -> None:
    """
    Kills whatsapp_scraper.py's own process AND every descendant it spawned
    (chromedriver, chrome, chrome's helper/renderer/gpu subprocesses) in one
    shot. A plain proc.kill() only reaps the top-level PID — chromedriver
    and chrome are children of THAT process, not of main.py, so they survive
    as orphans until _whatsapp_kill_chrome_profile()'s post-exit sweep finds
    them by profile path. This kills the whole tree immediately instead,
    using the process group start_new_session=True (POSIX) / taskkill /T
    (Windows) already set up for exactly this purpose when proc was
    launched. The profile-path sweep still runs afterward as a backstop.
    """
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True, timeout=15,
            )
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except Exception:
        log.warning(
            "[WhatsApp] Failed to kill process tree rooted at PID %d — "
            "falling back to killing the top-level process only.",
            proc.pid,
        )
        try:
            proc.kill()
        except Exception:
            pass


def _whatsapp_run_script(
    whatsapp_dir: Path,
    log: logging.Logger,
    hard_timeout_seconds: int,
    graceful_wait_seconds: int,
    profile_dir: Path,
    likely_qr_login_needed: bool = False,
) -> bool:
    script_path = whatsapp_dir / "whatsapp_scraper.py"
    if not script_path.exists():
        log.error("[WhatsApp] whatsapp_scraper.py not found at %s — skipping.", script_path)
        return False

    log.info("=" * 55)
    log.info("[WhatsApp] Starting whatsapp_scraper.py")
    log.info("=" * 55)

    child_env = dict(os.environ)
    child_env["PYTHONUNBUFFERED"] = "1"

    popen_kwargs = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    start = time.perf_counter()
    try:
        proc = subprocess.Popen(
            [sys.executable, "-u", str(script_path)],
            cwd=str(whatsapp_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
            **popen_kwargs,
        )
    except Exception:
        log.exception("[WhatsApp] whatsapp_scraper.py — failed to launch subprocess.")
        return False

    crawl_completed = False
    hit_hard_timeout = False
    saw_any_output = False

    # A plain `for line in proc.stdout:` blocks on readline() and only lets
    # the hard-timeout check below run again once a NEW line arrives. If
    # whatsapp_scraper.py stops producing output entirely — e.g. stuck on
    # its own blocking input() prompt when it can't find a channel — that
    # loop hangs forever and hard_timeout_seconds never actually fires,
    # even though this function "checks" it. Reading on a background daemon
    # thread and polling a queue with a bounded timeout instead means the
    # elapsed-time check below always re-runs on a fixed cadence
    # (WHATSAPP_TIMEOUT_POLL_INTERVAL_SECONDS), regardless of whether the
    # child is still talking.
    line_queue: "queue.Queue[str | None]" = queue.Queue()

    def _stream_reader() -> None:
        try:
            for raw_line in proc.stdout:
                line_queue.put(raw_line)
        except Exception:
            pass
        finally:
            line_queue.put(None)  # sentinel: stdout closed (process exited)

    reader_thread = threading.Thread(
        target=_stream_reader, name="whatsapp-stdout-reader", daemon=True,
    )
    reader_thread.start()

    try:
        while True:
            remaining = hard_timeout_seconds - (time.perf_counter() - start)
            if remaining <= 0:
                log.warning(
                    "[WhatsApp] whatsapp_scraper.py exceeded %d min without logging "
                    "CRAWL COMPLETED — terminating. (Checked on a fixed timer, "
                    "independent of the child's own stdout activity, so a hung "
                    "child that has stopped producing output — e.g. stuck on an "
                    "interactive prompt — can no longer defeat this timeout.)",
                    hard_timeout_seconds // 60,
                )
                hit_hard_timeout = True
                break

            try:
                raw_line = line_queue.get(
                    timeout=min(WHATSAPP_TIMEOUT_POLL_INTERVAL_SECONDS, remaining)
                )
            except queue.Empty:
                continue

            if raw_line is None:
                break  # stdout closed — process has exited on its own

            saw_any_output = True
            line = raw_line.rstrip()
            if line:
                log.info("[WhatsApp] %s", line)
            if "CRAWL COMPLETED" in line:
                crawl_completed = True
                log.info(
                    "[WhatsApp] First crawl cycle finished — requesting graceful "
                    "shutdown instead of waiting on the script's own internal "
                    "crawl_interval_minutes rescheduling loop."
                )
                break
    except Exception:
        log.exception("[WhatsApp] Error while reading whatsapp_scraper.py's output.")

    if crawl_completed:
        try:
            if os.name == "nt":
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                proc.send_signal(signal.SIGINT)
            log.info(
                "[WhatsApp] Shutdown signal sent, waiting up to %ds for a clean exit "
                "(scheduler.shutdown + driver.quit).",
                graceful_wait_seconds,
            )
            proc.wait(timeout=graceful_wait_seconds)
            log.info("[WhatsApp] whatsapp_scraper.py shut down cleanly — browser profile released.")
        except subprocess.TimeoutExpired:
            log.warning(
                "[WhatsApp] whatsapp_scraper.py did not exit within %ds of the shutdown "
                "signal — killing its whole process tree (chromedriver/chrome "
                "included) so nothing is left holding chrome_profile/.",
                graceful_wait_seconds,
            )
            _whatsapp_kill_process_tree(proc, log)
            try:
                proc.wait(timeout=10)
            except Exception:
                pass
        except Exception:
            log.exception("[WhatsApp] Failed to signal whatsapp_scraper.py for shutdown — killing it.")
            _whatsapp_kill_process_tree(proc, log)
            try:
                proc.wait(timeout=10)
            except Exception:
                pass
    else:
        if hit_hard_timeout:
            _whatsapp_kill_process_tree(proc, log)
        try:
            proc.wait(timeout=10)
        except Exception:
            try:
                _whatsapp_kill_process_tree(proc, log)
                proc.wait(timeout=10)
            except Exception:
                pass

        if not hit_hard_timeout:
            elapsed_now = time.perf_counter() - start
            if not saw_any_output and elapsed_now < WHATSAPP_FAST_FAILURE_THRESHOLD_SECONDS:
                log.error(
                    "[WhatsApp] whatsapp_scraper.py exited (code %s) after only %.1fs "
                    "and produced NO output at all before dying. This looks like a "
                    "STARTUP CRASH — not a QR-scan timeout (that would take minutes, "
                    "not seconds, to fire) — most likely a bad/missing config.json "
                    "value, a missing Python dependency, a ChromeDriver/Chrome version "
                    "mismatch, or an import error at the top of the script. Run "
                    "'python whatsapp_scraper.py' by hand inside %s to see the actual "
                    "traceback (it was swallowed here because nothing was written to "
                    "stdout/stderr before the process exited), and check %s for any "
                    "partial log line.",
                    proc.returncode, elapsed_now, whatsapp_dir,
                    _whatsapp_expected_log_file(whatsapp_dir),
                )
            elif likely_qr_login_needed:
                log.error(
                    "[WhatsApp] whatsapp_scraper.py exited (code %s) after %.1f min "
                    "before logging CRAWL COMPLETED — see output above. No "
                    "chrome_profile/ existed before this run and it's configured "
                    "headless, so the likely cause IS qr_scan_timeout_seconds "
                    "expiring on a QR-login screen nobody could see (see the note "
                    "in _whatsapp_worker()).",
                    proc.returncode, elapsed_now / 60,
                )
            else:
                log.error(
                    "[WhatsApp] whatsapp_scraper.py exited (code %s) after %.1f min "
                    "before logging CRAWL COMPLETED — see output above for the "
                    "actual error. chrome_profile/ already existed for this run, so "
                    "this is unlikely to be a QR-login timeout; check %s and %s for "
                    "the underlying cause.",
                    proc.returncode, elapsed_now / 60,
                    _whatsapp_expected_log_file(whatsapp_dir),
                    whatsapp_dir / "debug_dumps",
                )

    # whatsapp_scraper.py's own process (proc) has now exited one way or
    # another (clean shutdown, killed after a graceful-shutdown timeout, or
    # killed on the hard timeout) — sweep for and kill, by PID, any Chrome/
    # chromedriver it leaves behind still holding this profile, so the live
    # WhatsApp Web session doesn't linger past this run. See
    # _whatsapp_kill_chrome_profile()'s docstring.
    _whatsapp_kill_chrome_profile(profile_dir, log)

    elapsed = time.perf_counter() - start
    if crawl_completed:
        log.info("[WhatsApp] whatsapp_scraper.py crawl completed in %.1f min.", elapsed / 60)
        return True

    log.error(
        "[WhatsApp] whatsapp_scraper.py did not complete a crawl cycle (%.1f min elapsed).",
        elapsed / 60,
    )
    return False


def _whatsapp_merge_output(
    whatsapp_dir: Path,
    src_filename: str,
    dest_dir: Path,
    dest_filename: str,
    dedup_key: str,
    log: logging.Logger,
) -> None:
    # whatsapp_scraper.py resolves scraper_settings.output_file relative to
    # its OWN "output" subfolder (see output_file construction in
    # whatsapp_scraper.py) — it always writes to whatsapp/output/<src_filename>,
    # never directly inside whatsapp_dir itself.
    src = whatsapp_dir / "output" / src_filename
    if not src.exists():
        log.warning(
            "[WhatsApp] Expected output file not found: %s — nothing to merge "
            "(the scraper likely produced zero new messages this run, or "
            "hasn't written its first file yet).",
            src,
        )
        return

    try:
        with open(src, "r", encoding="utf-8") as f:
            new_messages = json.load(f)
        if not isinstance(new_messages, list):
            log.warning("[WhatsApp] %s is not a JSON array — skipping merge.", src)
            return
    except Exception as exc:
        log.error("[WhatsApp] Could not read %s: %s — skipping merge.", src, exc)
        return

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / dest_filename

    existing_messages: list = []
    existing_keys: set = set()
    if dest_file.exists():
        try:
            with open(dest_file, "r", encoding="utf-8") as f:
                existing_messages = json.load(f)
            if not isinstance(existing_messages, list):
                existing_messages = []
            existing_keys = {
                row.get(dedup_key)
                for row in existing_messages
                if isinstance(row, dict) and row.get(dedup_key)
            }
        except Exception as exc:
            log.warning("[WhatsApp] Could not read %s: %s — starting fresh.", dest_file, exc)
            existing_messages, existing_keys = [], set()

    added = 0
    for msg in new_messages:
        key = msg.get(dedup_key) if isinstance(msg, dict) else None
        if key and key in existing_keys:
            continue
        if key:
            existing_keys.add(key)
        existing_messages.append(msg)
        added += 1

    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(existing_messages, f, ensure_ascii=False, indent=2, default=str)
        tmp_file.replace(dest_file)
        log.info(
            "[WhatsApp] %s — merged %d new / %d total → %s",
            dest_filename, added, len(existing_messages), dest_file,
        )
    except Exception as exc:
        log.error("[WhatsApp] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────
# LINKEDIN HELPERS
# ─────────────────────────────────────────────────────────────

def _linkedin_locate_dir(log: logging.Logger):
    for candidate in (LINKEDIN_DIR, LINKEDIN_DIR_FALLBACK):
        if candidate.exists():
            return candidate
    log.error(
        "[LinkedIn] Project folder not found at %s or %s — skipping "
        "both LinkedIn pipelines.",
        LINKEDIN_DIR, LINKEDIN_DIR_FALLBACK,
    )
    return None


def _linkedin_load_env(linkedin_dir: Path, log: logging.Logger) -> None:
    env_file = linkedin_dir / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)
        log.info("[LinkedIn] Pre-loaded environment variables from %s", env_file)
    else:
        log.warning(
            "[LinkedIn] No .env file found at %s — LINKEDIN_DB_* variables "
            "must already be set in the environment for either pipeline "
            "to reach Postgres.",
            env_file,
        )


def _linkedin_get_next_keyword_batch(linkedin_dir: Path, log: logging.Logger) -> list:
    keywords = _ts_load_targets("linkedin", "keyword")

    if not keywords:
        raise ValueError("No enabled keywords found in monitor_targets (linkedin/keyword)")

    state_file = linkedin_dir / LINKEDIN_STATE_FILENAME
    if not state_file.exists():
        state_file.write_text("0", encoding="utf-8")

    try:
        start_idx = int(state_file.read_text(encoding="utf-8").strip())
    except (ValueError, OSError):
        start_idx = 0

    batch = [
        keywords[(start_idx + i) % len(keywords)]
        for i in range(LINKEDIN_KEYWORDS_PER_RUN)
    ]

    next_idx = (start_idx + LINKEDIN_KEYWORDS_PER_RUN) % len(keywords)
    state_file.write_text(str(next_idx), encoding="utf-8")

    log.info(
        "[LinkedIn] Keyword batch — %d/%d total keywords | first: '%s' | state %s → %s",
        len(batch), len(keywords), batch[0], start_idx, next_idx,
    )
    return batch


def _linkedin_write_temp_keywords_file(linkedin_dir: Path, batch: list, log: logging.Logger) -> Path:
    temp_file = linkedin_dir / LINKEDIN_TEMP_KEYWORDS_FILE
    with open(temp_file, "w", encoding="utf-8") as f:
        for kw in batch:
            f.write(kw + "\n")
    log.info("[LinkedIn] Wrote %d keywords → %s", len(batch), temp_file)
    return temp_file


def _linkedin_run_script(
    script_path: Path,
    label: str,
    linkedin_dir: Path,
    log: logging.Logger,
    timeout_seconds: int,
    extra_env: dict | None = None,
) -> bool:
    if not script_path.exists():
        log.error("[LinkedIn] %s not found at %s — skipping.", label, script_path)
        return False

    log.info("=" * 55)
    log.info("[LinkedIn] Starting %s", label)
    log.info("=" * 55)

    start = time.perf_counter()
    try:
        child_env = dict(os.environ)
        child_env["PYTHONUNBUFFERED"] = "1"
        if extra_env:
            child_env.update(extra_env)
        proc = subprocess.Popen(
            [sys.executable, "-u", str(script_path)],
            cwd=str(linkedin_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
        )
    except Exception:
        log.exception("[LinkedIn] %s — failed to launch subprocess.", label)
        return False

    timed_out = False
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log.info("[LinkedIn] %s | %s", label, line)
            if timeout_seconds and (time.perf_counter() - start) > timeout_seconds:
                log.warning(
                    "[LinkedIn] %s exceeded %d min timeout — terminating.",
                    label, timeout_seconds // 60,
                )
                proc.kill()
                timed_out = True
                break
        proc.wait(timeout=30)
    except Exception:
        log.exception("[LinkedIn] %s — error while reading subprocess output.", label)
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass

    elapsed = time.perf_counter() - start
    if timed_out:
        log.error("[LinkedIn] %s timed out and was killed after %.1f min.", label, elapsed / 60)
        return False
    if proc.returncode == 0:
        log.info("[LinkedIn] %s completed in %.1f min.", label, elapsed / 60)
        return True

    log.error(
        "[LinkedIn] %s exited with code %s after %.1f min — see output above.",
        label, proc.returncode, elapsed / 60,
    )
    return False


def _linkedin_merge_jsonl_output(
    linkedin_output_dir: Path,
    dest_dir: Path,
    dedup_key: str,
    log: logging.Logger,
) -> None:
    if not linkedin_output_dir.exists():
        log.warning(
            "[LinkedIn] Pipeline output dir not found: %s — nothing to merge.",
            linkedin_output_dir,
        )
        return

    src_files = sorted(linkedin_output_dir.glob("linkedin_results_*.jsonl"))
    if not src_files:
        log.info(
            "[LinkedIn] No linkedin_results_*.jsonl files in %s — nothing to merge "
            "(the keyword monitor likely found zero new posts this run).",
            linkedin_output_dir,
        )
        return

    dest_dir.mkdir(parents=True, exist_ok=True)

    for src_file in src_files:
        new_rows: list = []
        try:
            with open(src_file, "r", encoding="utf-8") as f:
                for lineno, line in enumerate(f, start=1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        new_rows.append(json.loads(line))
                    except json.JSONDecodeError as exc:
                        log.warning(
                            "[LinkedIn] JSON parse error in %s line %d: %s",
                            src_file.name, lineno, exc,
                        )
        except Exception as exc:
            log.error("[LinkedIn] Could not read %s: %s — skipping.", src_file, exc)
            continue

        dest_file = dest_dir / src_file.name

        existing_rows: list = []
        existing_keys: set = set()
        if dest_file.exists():
            try:
                with open(dest_file, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        row = json.loads(line)
                        existing_rows.append(row)
                        key = row.get(dedup_key) if isinstance(row, dict) else None
                        if key:
                            existing_keys.add(key)
            except Exception as exc:
                log.warning("[LinkedIn] Could not read %s: %s — starting fresh.", dest_file, exc)
                existing_rows, existing_keys = [], set()

        added = 0
        for row in new_rows:
            key = row.get(dedup_key) if isinstance(row, dict) else None
            if key and key in existing_keys:
                continue
            if key:
                existing_keys.add(key)
            existing_rows.append(row)
            added += 1

        tmp_file = dest_file.with_suffix(".tmp")
        try:
            with open(tmp_file, "w", encoding="utf-8") as f:
                for row in existing_rows:
                    f.write(json.dumps(row, ensure_ascii=False, default=str))
                    f.write("\n")
            tmp_file.replace(dest_file)
            log.info(
                "[LinkedIn] %s — merged %d new / %d total → %s",
                src_file.name, added, len(existing_rows), dest_file,
            )
        except Exception as exc:
            log.error("[LinkedIn] Failed to save %s: %s", dest_file, exc)
            try:
                tmp_file.unlink(missing_ok=True)
            except Exception:
                pass


# ─────────────────────────────────────────────────────────────
# INSTAGRAM HELPERS
# ─────────────────────────────────────────────────────────────

def _instagram_locate_dir(log: logging.Logger):
    for candidate in (INSTAGRAM_DIR, INSTAGRAM_DIR_FALLBACK):
        if candidate.exists():
            return candidate
    log.error(
        "[Instagram] Project folder not found at %s or %s — skipping "
        "both Instagram pipelines.",
        INSTAGRAM_DIR, INSTAGRAM_DIR_FALLBACK,
    )
    return None


def _instagram_run_script(
    script_name: str,
    label: str,
    instagram_dir: Path,
    log: logging.Logger,
    timeout_seconds: int,
) -> bool:
    script_path = instagram_dir / script_name
    if not script_path.exists():
        log.error("[Instagram] %s not found at %s — skipping.", label, script_path)
        return False

    log.info("=" * 55)
    log.info("[Instagram] Starting %s", label)
    log.info("=" * 55)

    start = time.perf_counter()
    try:
        child_env = dict(os.environ)
        child_env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-u", str(script_path)],
            cwd=str(instagram_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
        )
    except Exception:
        log.exception("[Instagram] %s — failed to launch subprocess.", label)
        return False

    timed_out = False
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log.info("[Instagram] %s | %s", label, line)
            if timeout_seconds and (time.perf_counter() - start) > timeout_seconds:
                log.warning(
                    "[Instagram] %s exceeded %d min timeout — terminating.",
                    label, timeout_seconds // 60,
                )
                proc.kill()
                timed_out = True
                break
        proc.wait(timeout=30)
    except Exception:
        log.exception("[Instagram] %s — error while reading subprocess output.", label)
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass

    elapsed = time.perf_counter() - start
    if timed_out:
        log.error("[Instagram] %s timed out and was killed after %.1f min.", label, elapsed / 60)
        return False
    if proc.returncode == 0:
        log.info("[Instagram] %s completed in %.1f min.", label, elapsed / 60)
        return True

    log.error(
        "[Instagram] %s exited with code %s after %.1f min — see output above.",
        label, proc.returncode, elapsed / 60,
    )
    return False


def _instagram_merge_output(
    src: Path,
    dest_dir: Path,
    dest_filename: str,
    dedup_key: str,
    log: logging.Logger,
) -> None:
    if not src.exists():
        log.warning(
            "[Instagram] Expected output file not found: %s — nothing to merge "
            "(the pipeline likely produced zero new posts this run).",
            src,
        )
        return

    try:
        with open(src, "r", encoding="utf-8") as f:
            new_posts = json.load(f)
        if not isinstance(new_posts, list):
            log.warning("[Instagram] %s is not a JSON array — skipping merge.", src)
            return
    except Exception as exc:
        log.error("[Instagram] Could not read %s: %s — skipping merge.", src, exc)
        return

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / dest_filename

    existing_posts: list = []
    existing_keys: set = set()
    if dest_file.exists():
        try:
            with open(dest_file, "r", encoding="utf-8") as f:
                existing_posts = json.load(f)
            if not isinstance(existing_posts, list):
                existing_posts = []
            existing_keys = {
                row.get(dedup_key)
                for row in existing_posts
                if isinstance(row, dict) and row.get(dedup_key)
            }
        except Exception as exc:
            log.warning("[Instagram] Could not read %s: %s — starting fresh.", dest_file, exc)
            existing_posts, existing_keys = [], set()

    added = 0
    for post in new_posts:
        key = post.get(dedup_key) if isinstance(post, dict) else None
        if key and key in existing_keys:
            continue
        if key:
            existing_keys.add(key)
        existing_posts.append(post)
        added += 1

    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(existing_posts, f, ensure_ascii=False, indent=2, default=str)
        tmp_file.replace(dest_file)
        log.info(
            "[Instagram] %s — merged %d new / %d total → %s",
            dest_filename, added, len(existing_posts), dest_file,
        )
    except Exception as exc:
        log.error("[Instagram] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────
# REDDIT HELPERS
# ─────────────────────────────────────────────────────────────

def _reddit_count_enabled_keywords(reddit_dir: Path) -> int | None:
    return _db_target_count("reddit", "keyword")


def _reddit_prepare_env(reddit_dir: Path, log: logging.Logger) -> bool:
    """
    Make sure everything reddit_data.run() reads from os.environ is set.
    load_dotenv(override=False) never replaces a value that is already set.
    Returns False (after logging why) if the EnsembleData token is missing.
    """
    for env_file in (reddit_dir / ".env", BASE_DIR / ".env"):
        if env_file.exists():
            load_dotenv(env_file, override=False)
            log.info("[Reddit] Pre-loaded environment variables from %s", env_file)

    if not os.environ.get("ENSEMBLEDATA_TOKEN", "").strip():
        # Same EnsembleData account is already configured for twitter/tiktok.
        for sibling in ("twitter", "tiktok"):
            sib_env = BASE_DIR / sibling / ".env"
            if not sib_env.exists():
                continue
            try:
                from dotenv import dotenv_values
                token = (dotenv_values(sib_env).get("ENSEMBLEDATA_TOKEN") or "").strip()
            except Exception:
                token = ""
            if token:
                os.environ["ENSEMBLEDATA_TOKEN"] = token
                log.info("[Reddit] ENSEMBLEDATA_TOKEN not in reddit/.env — using the one from %s", sib_env)
                break
    if not os.environ.get("ENSEMBLEDATA_TOKEN", "").strip():
        log.error(
            "[Reddit] ENSEMBLEDATA_TOKEN is not set (looked in the environment, "
            "reddit/.env, .env, twitter/.env, tiktok/.env) — reddit_data.run() "
            "cannot call the EnsembleData API. Skipping.",
        )
        return False

    # reddit_data._db_connect() wants DB_*; fall back to PG_* / ingest.py's defaults.
    db_fallbacks = {
        "DB_HOST":     ("PG_HOST",     "PGHOST",     "10.10.116.215"),
        "DB_PORT":     ("PG_PORT",     "PGPORT",     "13366"),
        "DB_NAME":     ("PG_DBNAME",   "PGDATABASE", "shaktidb_social"),
        "DB_USER":     ("PG_USER",     "PGUSER",     "social-media"),
        "DB_PASSWORD": ("PG_PASSWORD", "PGPASSWORD", "social-media"),
    }
    for key, (pg_key, libpq_key, default) in db_fallbacks.items():
        if not os.environ.get(key):
            os.environ[key] = os.environ.get(pg_key) or os.environ.get(libpq_key) or default

    os.environ["REDDIT_TABLE"] = REDDIT_DEDUPE_TABLE
    return True


def _reddit_keywords_config(reddit_dir: Path) -> dict:
    """{"group": ["kw", ...]} of every enabled keyword in config/keywords.json."""
    grouped: dict[str, list[str]] = {}
    for row in _ts_load_rows("reddit", "keyword"):
        kw = str(row.get("value") or "").strip()
        if kw:
            grouped.setdefault(str(row.get("group_name") or "general"), []).append(kw)
    return grouped


def _reddit_run_module(
    reddit_dir: Path,
    output_folder: str,
    log: logging.Logger,
    timeout_seconds: int,
    heartbeat_interval: int,
) -> bool:
    module_path = reddit_dir / REDDIT_MODULE_FILENAME
    if not module_path.exists():
        log.error("[Reddit] %s not found at %s — skipping.", REDDIT_MODULE_FILENAME, module_path)
        return False

    reddit_path = str(reddit_dir)
    if reddit_path not in sys.path:
        sys.path.insert(0, reddit_path)

    prev_cwd = os.getcwd()
    os.chdir(reddit_path)

    try:
        import reddit_data
    except Exception:
        log.exception("[Reddit] Failed to import %s from %s.", REDDIT_MODULE_FILENAME, reddit_dir)
        os.chdir(prev_cwd)
        return False

    # reddit/config.json has no "ensembledata" block, so reddit_data would find
    # no keywords. Inject them from config/keywords.json (an existing
    # "ensembledata" block in config.json always wins).
    _orig_load_config = reddit_data._load_config

    def _load_config_with_keywords() -> dict:
        cfg = _orig_load_config()
        ens = cfg.setdefault("ensembledata", {})
        if not ens.get("keywords"):
            ens["keywords"] = _reddit_keywords_config(reddit_dir)
        return cfg

    reddit_data._load_config = _load_config_with_keywords

    log.info("=" * 55)
    log.info("[Reddit] Starting reddit_data.run() (cwd=%s)", reddit_dir)
    log.info("=" * 55)

    done = threading.Event()
    outcome = {"exception": None}

    def _runner() -> None:
        try:
            reddit_data.run(output_folder, logger=log)
        except Exception as exc:
            outcome["exception"] = exc
            log.exception("[Reddit] reddit_data.run() raised an exception.")
        finally:
            done.set()

    start = time.perf_counter()
    thread = threading.Thread(target=_runner, name="reddit-collector", daemon=True)
    thread.start()

    waited = 0
    finished_in_time = False
    while waited < timeout_seconds:
        this_wait = min(heartbeat_interval, timeout_seconds - waited)
        finished_in_time = done.wait(timeout=this_wait)
        waited += this_wait
        if finished_in_time:
            break
        log.info(
            "[Reddit] Still running after %d min (timeout at %d min) — one "
            "EnsembleData call per keyword plus delays means this is "
            "expected, not necessarily stuck.",
            waited // 60, timeout_seconds // 60,
        )

    os.chdir(prev_cwd)

    elapsed = time.perf_counter() - start
    if not finished_in_time:
        log.warning(
            "[Reddit] reddit_data.run() did not finish within %d min — moving "
            "on so this worker (and the rest of the framework) isn't blocked. "
            "reddit_posts.json is only written once, at the very end of "
            "run(), so %s was not updated this cycle. Posts are only "
            "marked as seen in the DB right before that write, so the next "
            "run will pick the same ones up again.",
            timeout_seconds // 60, Path(output_folder) / "reddit_posts.json",
        )
        return False

    if outcome["exception"] is not None:
        log.error(
            "[Reddit] reddit_data.run() failed after %.1f min: %s",
            elapsed / 60, outcome["exception"],
        )
        return False

    log.info("[Reddit] reddit_data.run() completed in %.1f min.", elapsed / 60)
    return True


# ─────────────────────────────────────────────────────────────
# YOUTUBE HELPERS
# ─────────────────────────────────────────────────────────────

def _yt_count_config_items(config_file: Path, list_key: str) -> int | None:
    try:
        with open(config_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        items = data.get(list_key, [])
        return len(items)
    except Exception:
        return None


def _yt_today_str() -> str:
    """Today's date in Asia/Kolkata timezone, YYYYMMDD."""
    return datetime.now(YOUTUBE_TZ).strftime("%Y%m%d")


def _yt_make_jsonl_saver(output_dir: Path, filename_prefix: str, log: logging.Logger):
    """
    Build a drop-in replacement for channel_monitor_v4's save_results_jsonl(records).

    channel_monitor_v4's own save_results_jsonl() writes
    "youtube_comments_{date}.jsonl" dated by UTC (via its own utc_now()). We swap
    it so the channel-monitor comments land in a distinctly-named, IST-dated
    file rather than sharing Pipeline 1's youtube_comments_*.jsonl. This returns
    a function with the SAME signature (records -> Path|None, appends one JSON
    object per line) but writes to:
        output_dir / f"{filename_prefix}_{YYYYMMDD}.jsonl"
    using Asia/Kolkata local time for YYYYMMDD — so the filename always matches
    the operator's own calendar day.

    keywordScraper_v4 does NOT use this saver — it manages its own output filenames
    internally (youtube_comments_YYYYMMDD.jsonl via save_results_jsonl and
    youtube_videos_YYYYMMDD.jsonl via save_videos_jsonl). We no-op
    save_results_jsonl on Pipeline 1 and leave save_videos_jsonl unpatched.
    """
    def _saver(records):
        if not records:
            log.info("[YouTube] %s — no records to write this run.", filename_prefix)
            return None

        date_str = datetime.now(YOUTUBE_TZ).strftime("%Y%m%d")
        output_file = output_dir / f"{filename_prefix}_{date_str}.jsonl"
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
            with open(output_file, "a", encoding="utf-8") as f:
                for row in records:
                    f.write(json.dumps(row, ensure_ascii=False, default=str))
                    f.write("\n")
            log.info(
                "[YouTube] %s — wrote %d record(s) → %s",
                filename_prefix, len(records), output_file,
            )
            return output_file
        except Exception:
            log.exception("[YouTube] %s — failed writing to %s", filename_prefix, output_file)
            return None

    return _saver


def _yt_run_pipeline(
    pipeline_label: str,
    module_path: str,
    log: logging.Logger,
    patches: dict | None = None,
    strip_argv: bool = False,
) -> None:
    """
    Import + run one YOUTUBE1 pipeline module's main(), with a start/elapsed
    heartbeat in the log.

    `patches`, if given, is a dict of {attribute_name: value} applied to the
    imported module object after import but before calling main() — e.g.
    overriding OUTPUT_DIR, save_results_jsonl, or insert_comments redirects
    the pipeline's behavior for this run without editing the vendored script.

    `strip_argv` must be True for video_enricher_v4 only: it calls
    argparse.parse_args() at module-import time (for --retry-ip-blocked),
    and left alone that parses THIS process's real argv, which errors on
    "unrecognized arguments" if main.py was invoked with anything unrelated.
    This must stay opt-in and off by default: Pipelines 1 & 2 run
    concurrently as threads sharing this one process's sys.argv, so
    unconditionally mutating it here would be a data race between them. Only
    Pipeline 3 (run strictly after 1 & 2 have finished) opts in.
    """
    log.info("=" * 55)
    log.info("[YouTube] Starting %s", pipeline_label)
    log.info("=" * 55)

    start = time.perf_counter()
    try:
        if strip_argv:
            _orig_argv = sys.argv
            sys.argv = [sys.argv[0]] if sys.argv else ["main.py"]
            try:
                module = importlib.import_module(module_path)
            finally:
                sys.argv = _orig_argv
        else:
            module = importlib.import_module(module_path)

        if patches:
            for attr, value in patches.items():
                had_attr_before = hasattr(module, attr)
                setattr(module, attr, value)
                if not had_attr_before:
                    log.warning(
                        "[YouTube] %s — patch target '%s' did NOT already exist on "
                        "module '%s' before patching. This usually means the "
                        "vendored script does not call this name directly at its "
                        "top level, so this patch may silently have NO effect on "
                        "its actual behavior. Verify %s's own source for how it "
                        "really saves/records results.",
                        pipeline_label, attr, module_path, module_path,
                    )
            log.info(
                "[YouTube] %s — patched: %s",
                pipeline_label, ", ".join(patches.keys()),
            )
        module.main()
        elapsed = time.perf_counter() - start
        log.info("[YouTube] %s completed in %.1f min.", pipeline_label, elapsed / 60)
    except Exception:
        elapsed = time.perf_counter() - start
        log.exception(
            "[YouTube] %s raised an exception after %.1f min.",
            pipeline_label, elapsed / 60,
        )


def _yt_alias_package(log: logging.Logger) -> bool:
    """
    Import the real "YOUTUBE1" package and register it in sys.modules under
    the literal name "youtube" as well, so any vendored internal scripts that
    still use hardcoded `from youtube.xxx import yyy` imports resolve to
    YOUTUBE1/ without needing every internal file rewritten.

    keywordScraper_v4.py and channel_monitor_v4.py already import
    YOUTUBE1.utils.* directly, but other internal helpers may still use the old
    "youtube.*" path. This alias keeps both working.

    Must run once per child process, before importing any YOUTUBE1.scripts.*
    module. Returns True on success.
    """
    sm_root = str(BASE_DIR)
    if sm_root not in sys.path:
        sys.path.insert(0, sm_root)

    # Pre-load YOUTUBE1's own .env (DB creds) BEFORE importing anything
    # from it, in case any vendored module resolves its own dotenv path
    # incorrectly. load_dotenv() never overrides a variable already
    # present in os.environ, so loading YOUTUBE1/.env here first guarantees
    # these values are already set no matter what any internal
    # load_dotenv() call inside YOUTUBE1 resolves to.
    yt_env_file = YOUTUBE_DIR / ".env"
    if yt_env_file.exists():
        load_dotenv(yt_env_file, override=False)
        log.info("[YouTube] Pre-loaded environment variables from %s", yt_env_file)
    else:
        log.warning(
            "[YouTube] No .env file found at %s — YOUTUBE_DB_* variables "
            "must already be set in the environment or in %s.",
            yt_env_file, BASE_DIR / ".env",
        )

    # Evict any stale cached copies from a previous worker invocation
    # in this same interpreter (relevant if the start method is "fork").
    for mod_name in list(sys.modules.keys()):
        if (
            mod_name == "youtube"
            or mod_name.startswith("youtube.")
            or mod_name == YOUTUBE_PKG_NAME
            or mod_name.startswith(YOUTUBE_PKG_NAME + ".")
        ):
            sys.modules.pop(mod_name, None)

    try:
        real_pkg = importlib.import_module(YOUTUBE_PKG_NAME)
        sys.modules["youtube"] = real_pkg
        log.info(
            "[YouTube] Registered sys.modules['youtube'] -> %s package (%s).",
            YOUTUBE_PKG_NAME, YOUTUBE_DIR,
        )
        return True
    except Exception:
        log.exception(
            "[YouTube] Failed to import the '%s' package from %s.",
            YOUTUBE_PKG_NAME, BASE_DIR,
        )
        return False


# ─────────────────────────────────────────────────────────────
# TELEGRAM HELPERS (telegram_pipeline.py — imported in-process like Reddit)
# ─────────────────────────────────────────────────────────────


def _telegram_load_env(telegram_dir: Path, log: logging.Logger) -> None:
    """
    Pre-load telegram/.env into the current process environment before importing
    telegram_pipeline, so DB_HOST/PORT/NAME/USER/PASSWORD are already set when
    telegram_pipeline's own module-level load_dotenv() runs and no-ops (same
    pattern as _linkedin_load_env / _facebook_load_env).

    telegram/utils/PipelineRunLogger.py tries to load the root social_media/.env
    one level above telegram/ — which may not exist on all deployments.
    Pre-loading telegram/.env here guarantees the DB creds are present either way.
    """
    env_file = telegram_dir / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)
        log.info("[Telegram] Pre-loaded environment variables from %s", env_file)
    else:
        log.warning(
            "[Telegram] No .env file found at %s — DB_HOST/PORT/NAME/USER/PASSWORD "
            "must already be set in the environment for the pipeline to reach Postgres.",
            env_file,
        )


def _telegram_count_enabled_channels(config_file: Path) -> int | None:
    """Return the number of enabled channels in telegram/config/config.json."""
    try:
        with open(config_file, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        channels = cfg.get("channels", [])
        return sum(
            1 for ch in channels
            if (isinstance(ch, dict) and ch.get("enabled", True))
               or isinstance(ch, str)
        )
    except Exception:
        return None


def _telegram_run_module(
    telegram_dir: Path,
    output_folder: str,
    log: logging.Logger,
    timeout_seconds: int,
) -> bool:
    """
    Import telegram/telegram_pipeline.py and call its run(output_folder, logger)
    entry point in a bounded daemon thread — same pattern as _reddit_run_module().

    telegram_pipeline.py scrapes all enabled channels (config-driven batch
    rotation via telegram/batch_state.json), inserts records into Postgres
    (telegram_posts table, ON CONFLICT (channel_id, message_id) DO NOTHING),
    and calls _save_json_output(records, output_folder, log) which writes/
    accumulates output_folder/telegram_posts.json directly — so the JSON lands
    in output/telegram/ with no separate post-run merge step required.

    POSTGRES_SCHEMA fix: telegram_pipeline.py references POSTGRES_SCHEMA inside
    run() (for SET search_path) but never defines it at module level — this is
    a bug in the vendored script. We default it to "public" via os.environ and
    patch it into the imported module's namespace before calling run() so it
    never raises NameError. Set DB_SCHEMA in telegram/.env to override.

    The module is imported with telegram/ on sys.path so its own internal
    imports (utils/PipelineRunLogger etc.) resolve correctly — same as Reddit.
    """
    pipeline_path = telegram_dir / f"{TELEGRAM_PIPELINE_MODULE}.py"
    if not pipeline_path.exists():
        log.error(
            "[Telegram] %s not found at %s — skipping.",
            TELEGRAM_PIPELINE_MODULE, pipeline_path,
        )
        return False

    # Ensure POSTGRES_SCHEMA has a value before import — telegram_pipeline.py
    # references it inside run() but never defines it at module level.
    # Default to "public"; set DB_SCHEMA in telegram/.env to override.
    if "POSTGRES_SCHEMA" not in os.environ:
        schema_val = os.environ.get("DB_SCHEMA", "public")
        os.environ["POSTGRES_SCHEMA"] = schema_val
        log.info(
            "[Telegram] POSTGRES_SCHEMA not set — defaulting to '%s'. "
            "Set DB_SCHEMA in telegram/.env to override.",
            schema_val,
        )

    telegram_path = str(telegram_dir)
    if telegram_path not in sys.path:
        sys.path.insert(0, telegram_path)

    # Evict any stale cached copy from a previous run in this interpreter.
    for mod_name in list(sys.modules.keys()):
        if mod_name == TELEGRAM_PIPELINE_MODULE or mod_name.startswith("telegram_pipeline."):
            sys.modules.pop(mod_name, None)

    try:
        import telegram_pipeline as _tg_mod
    except Exception:
        log.exception(
            "[Telegram] Failed to import %s from %s.",
            TELEGRAM_PIPELINE_MODULE, telegram_dir,
        )
        return False

    # Patch POSTGRES_SCHEMA into the imported module's namespace so the
    # SET search_path statement inside run() resolves without NameError.
    if not hasattr(_tg_mod, "POSTGRES_SCHEMA"):
        schema_val = os.environ.get("POSTGRES_SCHEMA", "public")
        setattr(_tg_mod, "POSTGRES_SCHEMA", schema_val)
        log.info(
            "[Telegram] Patched POSTGRES_SCHEMA = '%s' into telegram_pipeline module.",
            schema_val,
        )

    log.info("=" * 55)
    log.info("[Telegram] Starting telegram_pipeline.run() (output → %s)", output_folder)
    log.info("=" * 55)

    done = threading.Event()
    outcome = {"exception": None}

    def _runner() -> None:
        try:
            _tg_mod.run(output_folder, logger=log)
        except Exception as exc:
            outcome["exception"] = exc
            log.exception("[Telegram] telegram_pipeline.run() raised an exception.")
        finally:
            done.set()

    start = time.perf_counter()
    thread = threading.Thread(target=_runner, name="telegram-pipeline", daemon=True)
    thread.start()

    heartbeat = 300  # 5 min heartbeat
    waited = 0
    finished_in_time = False
    while waited < timeout_seconds:
        this_wait = min(heartbeat, timeout_seconds - waited)
        finished_in_time = done.wait(timeout=this_wait)
        waited += this_wait
        if finished_in_time:
            break
        log.info(
            "[Telegram] Still running after %d min (timeout at %d min). "
            "Progress detail is in %s.",
            waited // 60, timeout_seconds // 60,
            telegram_dir / "logs" / "telegram_pipeline.log",
        )

    elapsed = time.perf_counter() - start
    if not finished_in_time:
        log.warning(
            "[Telegram] telegram_pipeline.run() did not finish within %d min — "
            "moving on. The daemon thread is abandoned; its partial per-channel "
            "progress in %s/telegram_posts.json is preserved for the next run.",
            timeout_seconds // 60, output_folder,
        )
        return False

    if outcome["exception"] is not None:
        log.error(
            "[Telegram] telegram_pipeline.run() failed after %.1f min: %s",
            elapsed / 60, outcome["exception"],
        )
        return False

    log.info("[Telegram] telegram_pipeline.run() completed in %.1f min.", elapsed / 60)
    return True


# ─────────────────────────────────────────────────────────────
# PINTEREST HELPERS (pinterest/ — standalone script, run as subprocess)
# ─────────────────────────────────────────────────────────────

def _pinterest_run_script(
    pinterest_dir: Path,
    script_name: str,
    log: logging.Logger,
    timeout_seconds: int,
) -> bool:
    script_path = pinterest_dir / script_name
    if not script_path.exists():
        log.error("[Pinterest] %s not found at %s — skipping.", script_name, script_path)
        return False

    log.info("=" * 55)
    log.info("[Pinterest] Starting %s", script_name)
    log.info("=" * 55)

    start = time.perf_counter()
    try:
        child_env = dict(os.environ)
        child_env["PYTHONUNBUFFERED"] = "1"

        # 2026-08-07: PINTEREST_HEADLESS=true was getting the session
        # treated as unauthenticated by Pinterest almost immediately after
        # a real, successful manual login (screenshots confirmed a
        # "You are signed out" overlay + isAuthenticated:false in the
        # page's own embedded state, seconds into headless automation on
        # freshly-logged-in cookies) -- consistent with headless
        # Chromium's fingerprint being distrusted independent of having
        # valid cookies. The fix is to run the real (headed) Chromium
        # code path instead of the headless one, which needs an X
        # display Pinterest launches into -- xvfb-run provides exactly
        # that on a server with no physical/remote display, without
        # requiring a human to watch it (unlike the interactive
        # --pinterest-login / session.py flows, which still need a real
        # visible display for a human to click through). Falls back to a
        # plain launch if xvfb-run isn't installed (`apt install xvfb`),
        # or is skipped entirely if a real DISPLAY is already set.
        command = [sys.executable, "-u", str(script_path)]
        if not child_env.get("DISPLAY") and not child_env.get("WAYLAND_DISPLAY"):
            xvfb_run = shutil.which("xvfb-run")
            if xvfb_run:
                command = [xvfb_run, "-a", *command]
                log.info(
                    "[Pinterest] No DISPLAY set — launching %s under xvfb-run "
                    "so it can run headed (see PINTEREST_HEADLESS in .env).",
                    script_name,
                )
            else:
                log.warning(
                    "[Pinterest] No DISPLAY set and xvfb-run not found "
                    "(`apt install xvfb`) — %s will run exactly as its own "
                    "HEADLESS setting says, with no virtual display to fall "
                    "back on if that's headed.",
                    script_name,
                )

        proc = subprocess.Popen(
            command,
            cwd=str(pinterest_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
        )
    except Exception:
        log.exception("[Pinterest] %s — failed to launch subprocess.", script_name)
        return False

    timed_out = False
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log.info("[Pinterest] %s", line)
            if timeout_seconds and (time.perf_counter() - start) > timeout_seconds:
                log.warning(
                    "[Pinterest] %s exceeded %d min timeout — terminating.",
                    script_name, timeout_seconds // 60,
                )
                proc.kill()
                timed_out = True
                break
        proc.wait(timeout=30)
    except Exception:
        log.exception("[Pinterest] %s — error while reading subprocess output.", script_name)
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass

    elapsed = time.perf_counter() - start
    if timed_out:
        log.error("[Pinterest] %s timed out and was killed after %.1f min.", script_name, elapsed / 60)
        return False
    if proc.returncode == 0:
        log.info("[Pinterest] %s completed in %.1f min.", script_name, elapsed / 60)
        return True

    log.error(
        "[Pinterest] %s exited with code %s after %.1f min — see output above.",
        script_name, proc.returncode, elapsed / 60,
    )
    return False


def _pinterest_merge_output(
    pinterest_dir: Path,
    dest_dir: Path,
    dedup_key: str,
    log: logging.Logger,
) -> None:
    if not pinterest_dir.exists():
        log.warning(
            "[Pinterest] Project folder not found: %s — nothing to merge.",
            pinterest_dir,
        )
        return

    # pinterest_daily_scraper_v2.py's write_jsonl() writes flat files
    # directly into output/ named pinterest_results_YYYYMMDD.jsonl (the
    # date is in the filename, not a YYYY/MM subdirectory structure) —
    # same pattern as LinkedIn's linkedin_results_*.jsonl. This used to
    # glob "*/*/pinterest_results.jsonl" (two levels of date
    # subdirectories, no date in the filename), which matched an older
    # version of the scraper and has matched zero files since — merges
    # were silently finding "nothing to merge" every run even when the
    # scraper was successfully collecting and writing pins.
    scraper_output_dir = pinterest_dir / "output"
    src_files = sorted(scraper_output_dir.glob("pinterest_results_*.jsonl"))

    if not src_files:
        log.info(
            "[Pinterest] No pinterest_results_*.jsonl files found under %s — "
            "nothing to merge (the scraper likely found zero new pins this "
            "run, or hasn't written its first file yet).",
            scraper_output_dir,
        )
        return

    new_rows: list = []
    for src_file in src_files:
        try:
            with open(src_file, "r", encoding="utf-8") as f:
                for lineno, line in enumerate(f, start=1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        new_rows.append(json.loads(line))
                    except json.JSONDecodeError as exc:
                        log.warning(
                            "[Pinterest] JSON parse error in %s line %d: %s",
                            src_file, lineno, exc,
                        )
        except Exception as exc:
            log.error("[Pinterest] Could not read %s: %s — skipping.", src_file, exc)

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / "pinterest_posts.json"

    existing_rows: list = []
    existing_keys: set = set()
    if dest_file.exists():
        try:
            with open(dest_file, "r", encoding="utf-8") as f:
                existing_rows = json.load(f)
            if not isinstance(existing_rows, list):
                existing_rows = []
            existing_keys = {
                row.get(dedup_key)
                for row in existing_rows
                if isinstance(row, dict) and row.get(dedup_key)
            }
        except Exception as exc:
            log.warning("[Pinterest] Could not read %s: %s — starting fresh.", dest_file, exc)
            existing_rows, existing_keys = [], set()

    added = 0
    for row in new_rows:
        key = row.get(dedup_key) if isinstance(row, dict) else None
        if key and key in existing_keys:
            continue
        if key:
            existing_keys.add(key)
        existing_rows.append(row)
        added += 1

    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(existing_rows, f, ensure_ascii=False, indent=2, default=str)
        tmp_file.replace(dest_file)
        log.info(
            "[Pinterest] %d source file(s) — merged %d new / %d total → %s",
            len(src_files), added, len(existing_rows), dest_file,
        )
    except Exception as exc:
        log.error("[Pinterest] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────
# PINTEREST — ONE-OFF INTERACTIVE LOGIN HELPER
# ─────────────────────────────────────────────────────────────
def _pinterest_manual_login() -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(
            "playwright is not installed in this Python environment "
            "(pip install playwright && playwright install chromium)."
        )
        return

    pinterest_dir = PINTEREST_DIR
    if not pinterest_dir.exists():
        print(f"Pinterest project folder not found at {pinterest_dir} — nothing to do.")
        return

    # CORRECTED 2026-08-07: this used to open pinterest/browser_data/
    # discovery/, a profile the current pinterest_daily_scraper_v2.py
    # (rewritten to a single shared persistent profile, no more avatar
    # rotation / no more separate discovery-vs-worker split) never reads
    # from at all — logging in there was silently wasted, since the
    # scraper always launches PINTEREST_PROFILE_PATH instead. Loading
    # pinterest/.env here (same as db_config.py does) so a custom
    # PINTEREST_PROFILE_PATH override is honored the same way the
    # scraper itself would resolve it, not just the bare default.
    load_dotenv(pinterest_dir / ".env")
    profile_dir = Path(
        os.getenv("PINTEREST_PROFILE_PATH", str(pinterest_dir / "profiles" / "pinterest_001"))
    )
    profile_dir.mkdir(parents=True, exist_ok=True)

    print("=" * 70)
    print("Pinterest manual login")
    print(f"Opening the real browser profile: {profile_dir}")
    print("This is the SAME profile pinterest_daily_scraper_v2.py launches")
    print("for every run — logging in here fixes it for normal runs too.")
    print("=" * 70)

    with sync_playwright() as p:
        try:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                headless=False,
                # pinterest.com is blocked from this server: honour PINTEREST_PROXY
                # (same JSON as pinterest_daily_scraper_v2.py) so the login works too.
                **({"proxy": json.loads(os.getenv("PINTEREST_PROXY"))} if os.getenv("PINTEREST_PROXY") else {}),
                viewport={"width": 1366, "height": 768},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
                ignore_https_errors=True,
                args=[
                    "--disable-session-crashed-bubble",
                    "--disable-infobars",
                    "--disable-restore-session-state",
                    "--no-first-run",
                    "--disable-background-timer-throttling",
                    "--disable-backgrounding-occluded-windows",
                    "--disable-renderer-backgrounding",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                ],
            )
        except Exception as exc:
            print(f"Could not open a headed browser here: {exc}")
            print(
                "If this machine has no display (a headless server), this "
                f"mode can't work here — run it on a machine with a display "
                f"instead, pointed at the same {profile_dir} folder (copy "
                "it over, or run this against a mounted/synced copy of "
                "the pinterest/ folder)."
            )
            return

        page = context.pages[0] if context.pages else context.new_page()
        try:
            page.goto("https://www.pinterest.com/login/", wait_until="domcontentloaded")
        except Exception as exc:
            print(f"(Could not auto-load the login page: {exc})")
            print("Navigate to pinterest.com and log in manually in the window.")

        print()
        print("In the browser window:")
        print("  1. Log in (complete any password-reset / security challenge,")
        print("     and any 'Continue as...' confirmation Pinterest shows you).")
        print("  2. Once you can see your normal, logged-in feed with pins")
        print("     loaded, come back here.")
        print()
        input("Press Enter once you're fully logged in... ")

        try:
            print(f"Current page: {page.url}")
            if "password/reset" in page.url or "/login" in page.url:
                print(
                    "That still looks like a login/reset page. If you believe "
                    "you're actually logged in, that's fine — the session is "
                    "saved either way; otherwise finish logging in and re-run "
                    "this command."
                )
        except Exception:
            pass

        context.close()

    print()
    print(f"Session saved into: {profile_dir}")
    print("You can now run the normal framework: python main.py")


# ─────────────────────────────────────────────────────────────
# TWITTER (X) HELPERS (twitter/ — self-contained project, run as subprocess)
# ─────────────────────────────────────────────────────────────

def _twitter_count_enabled_usernames(twitter_dir: Path) -> int | None:
    return _db_target_count("twitter", "username")


def _twitter_run_script(
    twitter_dir: Path,
    log: logging.Logger,
    timeout_seconds: int,
) -> bool:
    script_path = twitter_dir / TWITTER_SCRIPT_RELATIVE_PATH
    if not script_path.exists():
        log.error("[Twitter] src/main.py not found at %s — skipping.", script_path)
        return False

    log.info("=" * 55)
    log.info("[Twitter] Starting src/main.py")
    log.info("=" * 55)

    start = time.perf_counter()
    try:
        child_env = dict(os.environ)
        child_env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-u", str(script_path)],
            cwd=str(twitter_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
        )
    except Exception:
        log.exception("[Twitter] src/main.py — failed to launch subprocess.")
        return False

    timed_out = False
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log.info("[Twitter] %s", line)
            if timeout_seconds and (time.perf_counter() - start) > timeout_seconds:
                log.warning(
                    "[Twitter] src/main.py exceeded %d min timeout — terminating.",
                    timeout_seconds // 60,
                )
                proc.kill()
                timed_out = True
                break
        proc.wait(timeout=30)
    except Exception:
        log.exception("[Twitter] src/main.py — error while reading subprocess output.")
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass

    elapsed = time.perf_counter() - start
    if timed_out:
        log.error("[Twitter] src/main.py timed out and was killed after %.1f min.", elapsed / 60)
        return False
    if proc.returncode == 0:
        log.info("[Twitter] src/main.py completed in %.1f min.", elapsed / 60)
        return True

    log.error(
        "[Twitter] src/main.py exited with code %s after %.1f min — see output above.",
        proc.returncode, elapsed / 60,
    )
    return False


def _twitter_copy_json_file(src_file: Path, dest_file: Path, count_key: str, log: logging.Logger) -> bool:
    """
    Copy one twitter/data/*.json envelope file (already the FULL, deduped
    dataset — see twitter/src/json_writer.py) into output/twitter/ atomically.

    Not an append/dedup merge like Mastodon's: the source file is
    re-derived from twitter/data/tweets.db in full on every run, so the
    latest copy always supersedes whatever was there before.
    """
    if not src_file.exists():
        log.info(
            "[Twitter] No %s found at %s — nothing to copy yet (src/main.py "
            "likely hasn't completed a run for this dataset yet).",
            src_file.name, src_file,
        )
        return False

    try:
        with open(src_file, "r", encoding="utf-8") as f:
            payload = json.load(f)
    except Exception as exc:
        log.error("[Twitter] Could not read %s: %s — skipping.", src_file, exc)
        return False

    count = payload.get(count_key) if isinstance(payload, dict) else None

    dest_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2, default=str)
        tmp_file.replace(dest_file)
        log.info(
            "[Twitter] copied %s (%s=%s) → %s",
            src_file, count_key, count if count is not None else "?", dest_file,
        )
        return True
    except Exception as exc:
        log.error("[Twitter] Failed to write %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def _twitter_merge_output(twitter_dir: Path, dest_dir: Path, log: logging.Logger) -> None:
    """
    Copy twitter/data/tweets.json and twitter/data/profiles.json (both
    already the full, deduped dataset re-exported by src/main.py this run)
    into dest_dir (output/twitter/) — the location ingest.py's Twitter /
    Twitter-profile branches actually read from.
    """
    data_dir = twitter_dir / TWITTER_DATA_RELATIVE_PATH
    _twitter_copy_json_file(data_dir / "tweets.json", dest_dir / "tweets.json", "tweet_count", log)
    _twitter_copy_json_file(data_dir / "profiles.json", dest_dir / "profiles.json", "profile_count", log)


# ─────────────────────────────────────────────────────────────
# PROCESS WORKERS — one per platform, fully isolated
# ─────────────────────────────────────────────────────────────

def _facebook_worker(output_folder: str) -> None:
    log = setup_logger("facebook", LOGS_DIR / "facebook.log")
    log.info("Facebook process started (PID %s).", os.getpid())

    facebook_dir = FACEBOOK_DIR
    if not facebook_dir.exists():
        log.error("[Facebook] Project folder not found at %s — skipping.", facebook_dir)
        log.info("Facebook process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    _facebook_load_env(facebook_dir, log)

    # ── Pipeline 1: src/facebook_data.py (keyword search) ──
    keyword_config_file = facebook_dir / FACEBOOK_KEYWORD_CONFIG_RELATIVE_PATH
    if not keyword_config_file.exists():
        log.error(
            "[Facebook] config/config.json not found at %s — skipping "
            "Pipeline 1 (keyword search).", keyword_config_file,
        )
    else:
        keyword_output_filename = _facebook_read_output_filename(keyword_config_file, log)
        kw_count = _facebook_count_enabled_keywords(keyword_config_file)
        log.info(
            "[Facebook] Pipeline 1 — keyword search | project folder: %s "
            "(config: %s, output file: %s/%s%s)",
            facebook_dir, keyword_config_file, FACEBOOK_DATA_SUBDIR, keyword_output_filename,
            f", {kw_count} enabled keyword(s) configured" if kw_count is not None else "",
        )

        if _facebook_run_script(
            facebook_dir,
            FACEBOOK_KEYWORD_SCRIPT_RELATIVE_PATH,
            "Pipeline 1 — facebook_data.py (keyword search)",
            log,
            FACEBOOK_KEYWORD_TIMEOUT_SECONDS,
        ):
            _facebook_merge_output(facebook_dir, keyword_output_filename, out_dir, "url", log)
        else:
            log.warning(
                "[Facebook] src/facebook_data.py did not complete successfully — "
                "%s was not merged into %s this run.", keyword_output_filename, out_dir,
            )

    # ── Pipeline 2: src/facebook_profile_data.py (profile monitor) ──
    profile_config_file = facebook_dir / FACEBOOK_PROFILE_CONFIG_RELATIVE_PATH
    if not profile_config_file.exists():
        log.error(
            "[Facebook] config/facebook_profile.json not found at %s — skipping "
            "Pipeline 2 (profile monitor).", profile_config_file,
        )
    else:
        profile_output_filename = _facebook_read_profile_output_filename(profile_config_file, log)
        profile_count = _facebook_count_enabled_profiles(profile_config_file)
        log.info(
            "[Facebook] Pipeline 2 — profile monitor | project folder: %s "
            "(config: %s, output file: %s/%s%s)",
            facebook_dir, profile_config_file, FACEBOOK_DATA_SUBDIR, profile_output_filename,
            f", {profile_count} enabled profile(s) configured" if profile_count is not None else "",
        )

        if _facebook_run_script(
            facebook_dir,
            FACEBOOK_PROFILE_SCRIPT_RELATIVE_PATH,
            "Pipeline 2 — facebook_profile_data.py (profile monitor)",
            log,
            FACEBOOK_PROFILE_TIMEOUT_SECONDS,
        ):
            _facebook_merge_output(facebook_dir, profile_output_filename, out_dir, "url", log)
        else:
            log.warning(
                "[Facebook] src/facebook_profile_data.py did not complete successfully — "
                "%s was not merged into %s this run.", profile_output_filename, out_dir,
            )

    log.info("Facebook completed.")
    log.info("Facebook process exiting.")


def _instagram_worker(output_folder: str) -> None:
    log = setup_logger("instagram", LOGS_DIR / "instagram.log")
    log.info("Instagram process started (PID %s).", os.getpid())

    instagram_dir = _instagram_locate_dir(log)
    if instagram_dir is None:
        log.info("Instagram process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    session_file = instagram_dir / "data" / "sessions" / "session.json"
    if not session_file.exists():
        log.error(
            "[Instagram] session.json not found at %s — both src/instagram.py "
            "and src/monitor_profiles.py need a pre-generated logged-in session "
            "(see src/save_session.py — run it by hand once, interactively, "
            "to log in and save the session) to run — skipping.",
            session_file,
        )
        log.info("Instagram process exiting.")
        return

    log.info("[Instagram] Using project folder: %s", instagram_dir)

    if _instagram_run_script(
        "src/instagram.py",
        "Pipeline 1 — instagram.py (hashtag scraper)",
        instagram_dir,
        log,
        INSTAGRAM_SCRIPT_TIMEOUT_SECONDS,
    ):
        _instagram_merge_output(
            instagram_dir / "data" / "output" / "instagram_posts.json",
            out_dir, "instagram_posts.json", "post_url", log,
        )
    else:
        log.warning(
            "[Instagram] Hashtag scraper did not complete successfully — "
            "instagram_posts.json was not merged into %s this run.", out_dir,
        )

    if _instagram_run_script(
        "src/monitor_profiles.py",
        "Pipeline 2 — monitor_profiles.py (profile monitor)",
        instagram_dir,
        log,
        INSTAGRAM_SCRIPT_TIMEOUT_SECONDS,
    ):
        _instagram_merge_output(
            instagram_dir / "data" / "output" / "profile_posts.json",
            out_dir, "profile_posts.json", "post_url", log,
        )
    else:
        log.warning(
            "[Instagram] Profile monitor did not complete successfully — "
            "profile_posts.json was not merged into %s this run.", out_dir,
        )

    log.info("Instagram completed.")
    log.info("Instagram process exiting.")


def _reddit_worker(output_folder: str) -> None:
    log = setup_logger("reddit", LOGS_DIR / "reddit.log")
    log.info("Reddit process started (PID %s).", os.getpid())

    reddit_dir = REDDIT_DIR
    if not reddit_dir.exists():
        log.error("[Reddit] Project folder not found at %s — skipping.", reddit_dir)
        log.info("Reddit process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    log.info("[Reddit] Using project folder: %s", reddit_dir)

    if not _reddit_prepare_env(reddit_dir, log):
        log.info("Reddit process exiting.")
        return

    kw_count = _reddit_count_enabled_keywords(reddit_dir)
    if kw_count is None:
        log.error(
            "[Reddit] Could not read keywords from %s — nothing to search. Skipping.",
            reddit_dir / REDDIT_KEYWORDS_FILE,
        )
        log.info("Reddit process exiting.")
        return
    log.info(
        "[Reddit] %d enabled keyword(s) in %s (ceiling: %d min).",
        kw_count, reddit_dir / REDDIT_KEYWORDS_FILE, REDDIT_SCRIPT_TIMEOUT_SECONDS // 60,
    )
    if kw_count == 0:
        log.warning("[Reddit] 0 enabled keywords — nothing to collect. Check %s.",
                    reddit_dir / REDDIT_KEYWORDS_FILE)

    if _reddit_run_module(
        reddit_dir,
        str(out_dir),
        log,
        REDDIT_SCRIPT_TIMEOUT_SECONDS,
        REDDIT_HEARTBEAT_INTERVAL_SECONDS,
    ):
        log.info(
            "[Reddit] reddit_data.run() already wrote %s directly — no "
            "separate merge step needed.",
            out_dir / "reddit_posts.json",
        )
    else:
        log.warning(
            "[Reddit] reddit_data.run() did not complete successfully — "
            "%s was not updated this run.", out_dir / "reddit_posts.json",
        )

    log.info("Reddit completed.")
    log.info("Reddit process exiting.")


def _linkedin_worker(output_folder: str) -> None:
    log = setup_logger("linkedin", LOGS_DIR / "linkedin.log")
    log.info("LinkedIn process started (PID %s).", os.getpid())

    linkedin_dir = _linkedin_locate_dir(log)
    if linkedin_dir is None:
        log.info("LinkedIn process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    log.info("[LinkedIn] Using project folder: %s", linkedin_dir)
    _linkedin_load_env(linkedin_dir, log)

    try:
        batch = _linkedin_get_next_keyword_batch(linkedin_dir, log)
    except Exception as exc:
        log.error(
            "[LinkedIn] Could not build this run's keyword batch: %s — "
            "skipping Pipeline 1 (keyword monitor).", exc,
        )
        batch = None

    if batch:
        temp_keywords_file = _linkedin_write_temp_keywords_file(linkedin_dir, batch, log)
        keyword_script = linkedin_dir / LINKEDIN_KEYWORD_SCRIPT
        if _linkedin_run_script(
            keyword_script,
            "Pipeline 1 — linkedin_pipeline_v5.py (keyword monitor)",
            linkedin_dir,
            log,
            LINKEDIN_KEYWORD_TIMEOUT_SECONDS,
            extra_env={"KEYWORDS_FILE": str(temp_keywords_file)},
        ):
            _linkedin_merge_jsonl_output(linkedin_dir / "output", out_dir, "post_url", log)
        else:
            log.warning(
                "[LinkedIn] Keyword monitor did not complete successfully — "
                "today's linkedin_results_*.jsonl was not merged into %s this run.",
                out_dir,
            )

    source_script = linkedin_dir / LINKEDIN_SOURCE_SCRIPT
    if _linkedin_run_script(
        source_script,
        "Pipeline 2 — linkedin_source_monitor_v2.py (source monitor)",
        linkedin_dir,
        log,
        LINKEDIN_SOURCE_TIMEOUT_SECONDS,
    ):
        log.info(
            "[LinkedIn] Source monitor completed — its posts are written "
            "straight to Postgres (linkedin_posts), it has no JSONL output "
            "to merge into %s.", out_dir,
        )
    else:
        log.warning("[LinkedIn] Source monitor did not complete successfully this run.")

    log.info("LinkedIn completed.")
    log.info("LinkedIn process exiting.")


def _snapchat_run_script(sm_root: Path, log: logging.Logger, timeout_seconds: int) -> bool:
    log.info("=" * 55)
    log.info("[Snapchat] Starting %s", SNAPCHAT_MODULE)
    log.info("=" * 55)

    start = time.perf_counter()
    try:
        child_env = dict(os.environ)
        child_env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-u", "-m", SNAPCHAT_MODULE],
            cwd=str(sm_root),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
        )
    except Exception:
        log.exception("[Snapchat] %s — failed to launch subprocess.", SNAPCHAT_MODULE)
        return False

    timed_out = False
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log.info("[Snapchat] %s", line)
            if timeout_seconds and (time.perf_counter() - start) > timeout_seconds:
                log.warning(
                    "[Snapchat] %s exceeded %d min timeout — terminating.",
                    SNAPCHAT_MODULE, timeout_seconds // 60,
                )
                proc.kill()
                timed_out = True
                break
        proc.wait(timeout=30)
    except Exception:
        log.exception("[Snapchat] %s — error while reading subprocess output.", SNAPCHAT_MODULE)
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass

    elapsed = time.perf_counter() - start
    if timed_out:
        log.error("[Snapchat] %s timed out and was killed after %.1f min.", SNAPCHAT_MODULE, elapsed / 60)
        return False
    if proc.returncode == 0:
        log.info("[Snapchat] %s completed in %.1f min.", SNAPCHAT_MODULE, elapsed / 60)
        return True

    log.error(
        "[Snapchat] %s exited with code %s after %.1f min — see output above.",
        SNAPCHAT_MODULE, proc.returncode, elapsed / 60,
    )
    return False


def _snapchat_merge_output(
    snapchat_dir: Path,
    dest_dir: Path,
    dedup_key: str,
    log: logging.Logger,
) -> None:
    scraper_output_dir = snapchat_dir / "output"
    src_files = sorted(scraper_output_dir.glob("snapchat_results_*.jsonl"))

    if not src_files:
        log.info(
            "[Snapchat] No snapchat_results_*.jsonl files found under %s — "
            "nothing to merge (the scraper likely found zero new Spotlight "
            "posts this run, or hasn't written its first file yet).",
            scraper_output_dir,
        )
        return

    new_rows: list = []
    for src_file in src_files:
        try:
            with open(src_file, "r", encoding="utf-8") as f:
                for lineno, line in enumerate(f, start=1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        new_rows.append(json.loads(line))
                    except json.JSONDecodeError as exc:
                        log.warning(
                            "[Snapchat] JSON parse error in %s line %d: %s",
                            src_file, lineno, exc,
                        )
        except Exception as exc:
            log.error("[Snapchat] Could not read %s: %s — skipping.", src_file, exc)

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / "snapchat_posts.json"

    existing_rows: list = []
    existing_keys: set = set()
    if dest_file.exists():
        try:
            with open(dest_file, "r", encoding="utf-8") as f:
                existing_rows = json.load(f)
            if not isinstance(existing_rows, list):
                existing_rows = []
            existing_keys = {
                row.get(dedup_key)
                for row in existing_rows
                if isinstance(row, dict) and row.get(dedup_key)
            }
        except Exception as exc:
            log.warning("[Snapchat] Could not read %s: %s — starting fresh.", dest_file, exc)
            existing_rows, existing_keys = [], set()

    added = 0
    for row in new_rows:
        key = row.get(dedup_key) if isinstance(row, dict) else None
        if key and key in existing_keys:
            continue
        if key:
            existing_keys.add(key)
        existing_rows.append(row)
        added += 1

    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(existing_rows, f, ensure_ascii=False, indent=2, default=str)
        tmp_file.replace(dest_file)
        log.info(
            "[Snapchat] %d source file(s) — merged %d new / %d total → %s",
            len(src_files), added, len(existing_rows), dest_file,
        )
    except Exception as exc:
        log.error("[Snapchat] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass


def _snapchat_worker(output_folder: str) -> None:
    log = setup_logger("snapchat", LOGS_DIR / "snapchat.log")
    log.info("Snapchat process started (PID %s).", os.getpid())

    snapchat_dir = SNAPCHAT_DIR
    if not snapchat_dir.exists():
        log.error("[Snapchat] Project folder not found at %s — skipping.", snapchat_dir)
        log.info("Snapchat process exiting.")
        return

    if not _db_gate(log, "Snapchat", "snapchat", "keyword"):
        log.info("Snapchat process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    log.info("[Snapchat] Using project folder: %s", snapchat_dir)

    script_succeeded = _snapchat_run_script(BASE_DIR, log, SNAPCHAT_SCRIPT_TIMEOUT_SECONDS)
    _snapchat_merge_output(snapchat_dir, out_dir, "spotlight_url", log)

    if script_succeeded:
        log.info("[Snapchat] %s completed successfully this run.", SNAPCHAT_MODULE)
    else:
        log.warning(
            "[Snapchat] %s did not complete successfully this run (see errors "
            "above) — merged whatever partial progress was already written to "
            "%s, but this run's batch may be incomplete.",
            SNAPCHAT_MODULE, snapchat_dir / "output",
        )

    log.info("Snapchat completed.")
    log.info("Snapchat process exiting.")


def _mastodon_load_env(mastodon_dir: Path, log: logging.Logger) -> None:
    """
    Same bug shape as _facebook_load_env: MastodonPipelineRunLogger.py
    computes PROJECT_ROOT one level above this framework's own BASE_DIR
    (Mastodon_Social.parent.parent instead of Mastodon_Social.parent), AND
    looks for a file literally named ".env" — but the real file here is
    named "env" (no dot). Either problem alone would leave
    DB_HOST/PORT/NAME/USER/PASSWORD unresolved and every
    mastodon_pipeline_run insert/update silently no-op. Preloading here
    (override=False) means the variables are already present by the time
    the vendored logger's own (wrongly pathed AND wrongly named)
    load_dotenv() call runs and simply no-ops.
    """
    env_file = mastodon_dir / "env"
    if env_file.exists():
        load_dotenv(env_file, override=False)
        log.info("[Mastodon] Pre-loaded environment variables from %s", env_file)
    else:
        log.warning(
            "[Mastodon] No env file found at %s — mastodon_pipeline_run "
            "logging will silently fail to reach Postgres (see "
            "MastodonPipelineRunLogger.py's PROJECT_ROOT/filename bug in "
            "this worker's docstring) unless DB_HOST/PORT/NAME/USER/PASSWORD "
            "are already set in the environment some other way. The scrape "
            "itself is unaffected either way — this only breaks the "
            "mastodon_pipeline_run audit table.",
            env_file,
        )


def _mastodon_run_script(mastodon_dir: Path, log: logging.Logger, timeout_seconds: int) -> bool:
    script_path = mastodon_dir / "src" / "mastodon.py"
    if not script_path.exists():
        log.error("[Mastodon] src/mastodon.py not found at %s — skipping.", script_path)
        return False

    log.info("=" * 55)
    log.info("[Mastodon] Starting src/mastodon.py")
    log.info("=" * 55)

    start = time.perf_counter()
    try:
        child_env = dict(os.environ)
        child_env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-u", str(script_path)],
            cwd=str(mastodon_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
        )
    except Exception:
        log.exception("[Mastodon] src/mastodon.py — failed to launch subprocess.")
        return False

    timed_out = False
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log.info("[Mastodon] %s", line)
            if timeout_seconds and (time.perf_counter() - start) > timeout_seconds:
                log.warning(
                    "[Mastodon] src/mastodon.py exceeded %d min timeout — terminating.",
                    timeout_seconds // 60,
                )
                proc.kill()
                timed_out = True
                break
        proc.wait(timeout=30)
    except Exception:
        log.exception("[Mastodon] src/mastodon.py — error while reading subprocess output.")
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass

    elapsed = time.perf_counter() - start
    if timed_out:
        log.error("[Mastodon] src/mastodon.py timed out and was killed after %.1f min.", elapsed / 60)
        return False
    if proc.returncode == 0:
        log.info("[Mastodon] src/mastodon.py completed in %.1f min.", elapsed / 60)
        return True

    log.error(
        "[Mastodon] src/mastodon.py exited with code %s after %.1f min — see output above.",
        proc.returncode, elapsed / 60,
    )
    return False


def _mastodon_merge_output(
    mastodon_dir: Path,
    dest_dir: Path,
    dedup_key: str,
    log: logging.Logger,
) -> None:
    """
    src/mastodon.py writes ONE append-only file (output/output.jsonl) that
    already accumulates every post ever collected, deduped by "id" — unlike
    Snapchat's dated-per-run *.jsonl files, there's only ever this one
    source file to read. Still merged rather than copied wholesale so a
    partial/failed run never strands whatever was already merged from a
    prior run.
    """
    src_file = mastodon_dir / "output" / "output.jsonl"

    if not src_file.exists():
        log.info(
            "[Mastodon] No output.jsonl found at %s — nothing to merge (the "
            "collector likely hasn't written its first post yet).",
            src_file,
        )
        return

    new_rows: list = []
    try:
        with open(src_file, "r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    new_rows.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    log.warning(
                        "[Mastodon] JSON parse error in %s line %d: %s",
                        src_file, lineno, exc,
                    )
    except Exception as exc:
        log.error("[Mastodon] Could not read %s: %s — skipping.", src_file, exc)
        return

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / "mastodon_posts.json"

    existing_rows: list = []
    existing_keys: set = set()
    if dest_file.exists():
        try:
            with open(dest_file, "r", encoding="utf-8") as f:
                existing_rows = json.load(f)
            if not isinstance(existing_rows, list):
                existing_rows = []
            existing_keys = {
                row.get(dedup_key)
                for row in existing_rows
                if isinstance(row, dict) and row.get(dedup_key)
            }
        except Exception as exc:
            log.warning("[Mastodon] Could not read %s: %s — starting fresh.", dest_file, exc)
            existing_rows, existing_keys = [], set()

    added = 0
    for row in new_rows:
        key = row.get(dedup_key) if isinstance(row, dict) else None
        if key and key in existing_keys:
            continue
        if key:
            existing_keys.add(key)
        existing_rows.append(row)
        added += 1

    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(existing_rows, f, ensure_ascii=False, indent=2, default=str)
        tmp_file.replace(dest_file)
        log.info(
            "[Mastodon] merged %d new / %d total → %s",
            added, len(existing_rows), dest_file,
        )
    except Exception as exc:
        log.error("[Mastodon] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass


def _mastodon_worker(output_folder: str) -> None:
    log = setup_logger("mastodon", LOGS_DIR / "mastodon.log")
    log.info("Mastodon process started (PID %s).", os.getpid())

    mastodon_dir = MASTODON_DIR
    if not mastodon_dir.exists():
        log.error("[Mastodon] Project folder not found at %s — skipping.", mastodon_dir)
        log.info("Mastodon process exiting.")
        return

    hashtag_config_file = mastodon_dir / "config" / "hashtag.json"
    if not hashtag_config_file.exists():
        log.error(
            "[Mastodon] Config file not found: %s — skipping.",
            hashtag_config_file,
        )
        log.info("Mastodon process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    _mastodon_load_env(mastodon_dir, log)

    log.info("[Mastodon] Using project folder: %s", mastodon_dir)

    script_succeeded = _mastodon_run_script(mastodon_dir, log, MASTODON_SCRIPT_TIMEOUT_SECONDS)
    _mastodon_merge_output(mastodon_dir, out_dir, "id", log)

    if script_succeeded:
        log.info("[Mastodon] src/mastodon.py completed successfully this run.")
    else:
        log.warning(
            "[Mastodon] src/mastodon.py did not complete successfully this run "
            "(see errors above) — merged whatever partial progress was already "
            "written to %s, but this run's batch may be incomplete.",
            mastodon_dir / "output" / "output.jsonl",
        )

    log.info("Mastodon completed.")
    log.info("Mastodon process exiting.")


# ─────────────────────────────────────────────────────────────
# TRUTH SOCIAL HELPERS (truth_social/ — self-contained project,
# collector.py run as a subprocess, output merged afterwards)
# ─────────────────────────────────────────────────────────────
def _truth_social_run_script(
    truth_social_dir: Path, log: logging.Logger, timeout_seconds: int
) -> bool:
    """Runs collector.py --mode live (live leg only, no RSS leg): first on a DIRECT
    connection (--no-warp), and only if Cloudflare blocks that run (collector.py reports
    `Run complete (blocked)`) a second time through the WARP proxy. Which route Cloudflare
    accepts changes over time -- 2026-11-12: direct worked (lookup + search OK) while every
    request through the WARP exit IP got a Cloudflare challenge; earlier it was the reverse --
    so neither is hard-wired. Same subprocess-tailing / bounded-timeout shape as
    _mastodon_run_script. collector.py is self-locating (BASE_DIR =
    Path(__file__).resolve().parent) so cwd=truth_social_dir is only for consistency with the
    other workers."""
    state: dict = {}
    ok = _truth_social_run_once(truth_social_dir, log, timeout_seconds, ["--no-warp"], "direct", state)
    if state.get("blocked"):
        log.warning("[TruthSocial] direct run was blocked by Cloudflare — retrying once via the WARP proxy.")
        state = {}
        ok = _truth_social_run_once(truth_social_dir, log, timeout_seconds, [], "WARP proxy", state)
        if state.get("blocked"):
            log.error("[TruthSocial] blocked on both routes (direct and WARP) — no new posts this run.")
            return False
    return ok


def _truth_social_run_once(
    truth_social_dir: Path, log: logging.Logger, timeout_seconds: int,
    extra_args: list, route: str, state: dict,
) -> bool:
    script_path = truth_social_dir / "collector.py"
    if not script_path.exists():
        log.error("[TruthSocial] collector.py not found at %s — skipping.", script_path)
        return False

    log.info("=" * 55)
    log.info("[TruthSocial] Starting collector.py --mode live (%s)", route)
    log.info("=" * 55)

    start = time.perf_counter()
    try:
        child_env = dict(os.environ)
        child_env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-u", str(script_path), "--mode", "live", *extra_args],
            cwd=str(truth_social_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
        )
    except Exception:
        log.exception("[TruthSocial] collector.py — failed to launch subprocess.")
        return False

    timed_out = False
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log.info("[TruthSocial] %s", line)
                if "Run complete (blocked)" in line or "Circuit breaker tripped" in line:
                    state["blocked"] = True
            if timeout_seconds and (time.perf_counter() - start) > timeout_seconds:
                log.warning(
                    "[TruthSocial] collector.py exceeded %d min timeout — terminating.",
                    timeout_seconds // 60,
                )
                proc.kill()
                timed_out = True
                break
        proc.wait(timeout=30)
    except Exception:
        log.exception("[TruthSocial] collector.py — error while reading subprocess output.")
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass

    elapsed = time.perf_counter() - start
    if timed_out:
        log.error("[TruthSocial] collector.py timed out and was killed after %.1f min.", elapsed / 60)
        return False
    if proc.returncode == 0:
        log.info("[TruthSocial] collector.py completed in %.1f min.", elapsed / 60)
        return True

    log.error(
        "[TruthSocial] collector.py exited with code %s after %.1f min — see output above.",
        proc.returncode, elapsed / 60,
    )
    return False


def _truth_social_merge_output(
    truth_social_dir: Path,
    dest_dir: Path,
    dedup_key: str,
    log: logging.Logger,
) -> None:
    """collector.py (via common.write_topic_outputs()) writes one
    output/<topic>/posts.json per topic under the project-local output/
    dir, each a bare JSON list of common.make_post_record()-shaped dicts.
    Glob every one of them, combine (deduped by post_id — the
    truthsocial_posts PRIMARY KEY), and write the merged list to
    output/truth_social/truthsocial_posts.json so ingest.py finds Truth
    Social data in the same place every other platform's output lands.
    Merged rather than copied wholesale so a partial/failed run never
    strands whatever was already merged from a prior run."""
    if not truth_social_dir.exists():
        log.warning(
            "[TruthSocial] Project folder not found: %s — nothing to merge.",
            truth_social_dir,
        )
        return

    scraper_output_dir = truth_social_dir / "output"
    src_files = sorted(scraper_output_dir.glob("*/posts.json"))

    if not src_files:
        log.info(
            "[TruthSocial] No <topic>/posts.json files found under %s — nothing "
            "to merge (the collector likely returned zero posts this run, or "
            "hasn't written its first topic yet).",
            scraper_output_dir,
        )
        return

    new_rows: list = []
    for src_file in src_files:
        try:
            with open(src_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                new_rows.extend(row for row in data if isinstance(row, dict))
            else:
                log.warning(
                    "[TruthSocial] %s is not a JSON list (%s) — skipping.",
                    src_file, type(data).__name__,
                )
        except Exception as exc:
            log.error("[TruthSocial] Could not read %s: %s — skipping.", src_file, exc)

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / "truthsocial_posts.json"

    existing_rows: list = []
    existing_keys: set = set()
    if dest_file.exists():
        try:
            with open(dest_file, "r", encoding="utf-8") as f:
                existing_rows = json.load(f)
            if not isinstance(existing_rows, list):
                existing_rows = []
            existing_keys = {
                row.get(dedup_key)
                for row in existing_rows
                if isinstance(row, dict) and row.get(dedup_key)
            }
        except Exception as exc:
            log.warning("[TruthSocial] Could not read %s: %s — starting fresh.", dest_file, exc)
            existing_rows, existing_keys = [], set()

    added = 0
    for row in new_rows:
        key = row.get(dedup_key) if isinstance(row, dict) else None
        if key and key in existing_keys:
            continue
        if key:
            existing_keys.add(key)
        existing_rows.append(row)
        added += 1

    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(existing_rows, f, ensure_ascii=False, indent=2, default=str)
        tmp_file.replace(dest_file)
        log.info(
            "[TruthSocial] merged %d new / %d total (from %d topic file(s)) → %s",
            added, len(existing_rows), len(src_files), dest_file,
        )
    except Exception as exc:
        log.error("[TruthSocial] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass


def _truth_social_worker(output_folder: str) -> None:
    log = setup_logger("truth_social", LOGS_DIR / "truth_social.log")
    log.info("Truth Social process started (PID %s).", os.getpid())

    truth_social_dir = TRUTH_SOCIAL_DIR
    if not truth_social_dir.exists():
        log.error("[TruthSocial] Project folder not found at %s — skipping.", truth_social_dir)
        log.info("Truth Social process exiting.")
        return

    if not _db_gate(log, "TruthSocial", "truthsocial", "keyword"):
        log.info("Truth Social process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    log.info("[TruthSocial] Using project folder: %s", truth_social_dir)

    script_succeeded = _truth_social_run_script(
        truth_social_dir, log, TRUTH_SOCIAL_SCRIPT_TIMEOUT_SECONDS
    )
    _truth_social_merge_output(truth_social_dir, out_dir, "post_id", log)

    if script_succeeded:
        log.info("[TruthSocial] collector.py completed successfully this run.")
    else:
        log.warning(
            "[TruthSocial] collector.py did not complete successfully this run "
            "(see errors above) — merged whatever partial progress was already "
            "written under %s, but this run's batch may be incomplete.",
            truth_social_dir / "output",
        )

    log.info("Truth Social completed.")
    log.info("Truth Social process exiting.")


# ─────────────────────────────────────────────────────────────
# TIKTOK HELPERS (tiktok/ — self-contained project, `python -m src.main`
# run as a subprocess with cwd=tiktok/, output merged afterwards)
# ─────────────────────────────────────────────────────────────
def _tiktok_count_enabled_keywords(tiktok_dir: Path) -> int | None:
    return _db_target_count("tiktok", "keyword")


def _tiktok_run_script(tiktok_dir: Path, log: logging.Logger, timeout_seconds: int) -> bool:
    """Runs `python -u -m src.main` (module form, not a bare script path —
    src/main.py itself does `from src.config_loader import ...` etc., so it
    must be launched as a module with cwd=tiktok_dir so `src` resolves on
    sys.path). Same subprocess-tailing / bounded-timeout shape as
    _mastodon_run_script/_truth_social_run_script. src/main.py is
    self-locking (logs/.scraper.lock, timeout=0) and self-batching
    (progress.json), so default CLI args are used as-is — no extra flags
    needed here."""
    script_path = tiktok_dir / "src" / "main.py"
    if not script_path.exists():
        log.error("[TikTok] src/main.py not found at %s — skipping.", script_path)
        return False

    log.info("=" * 55)
    log.info("[TikTok] Starting python -m src.main")
    log.info("=" * 55)

    start = time.perf_counter()
    try:
        child_env = dict(os.environ)
        child_env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-u", "-m", "src.main"],
            cwd=str(tiktok_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
        )
    except Exception:
        log.exception("[TikTok] python -m src.main — failed to launch subprocess.")
        return False

    timed_out = False
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log.info("[TikTok] %s", line)
            if timeout_seconds and (time.perf_counter() - start) > timeout_seconds:
                log.warning(
                    "[TikTok] python -m src.main exceeded %d min timeout — terminating.",
                    timeout_seconds // 60,
                )
                proc.kill()
                timed_out = True
                break
        proc.wait(timeout=30)
    except Exception:
        log.exception("[TikTok] python -m src.main — error while reading subprocess output.")
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass

    elapsed = time.perf_counter() - start
    if timed_out:
        log.error("[TikTok] python -m src.main timed out and was killed after %.1f min.", elapsed / 60)
        return False
    if proc.returncode == 0:
        log.info("[TikTok] python -m src.main completed in %.1f min.", elapsed / 60)
        return True

    log.error(
        "[TikTok] python -m src.main exited with code %s after %.1f min — see output above.",
        proc.returncode, elapsed / 60,
    )
    return False


def _tiktok_merge_output(
    tiktok_dir: Path,
    dest_dir: Path,
    dedup_key: str,
    log: logging.Logger,
) -> None:
    """src/main.py writes ONE append-only file (output/all_posts.jsonl)
    that already accumulates every post ever collected, deduped by
    post_id — same one-file shape as Mastodon's output/output.jsonl. Each
    row also carries a `keyword_id` field that is NOT a tiktok_posts
    column (only `keyword` is) — dropped here before merging. Still
    merged rather than copied wholesale so a partial/failed run never
    strands whatever was already merged from a prior run."""
    src_file = tiktok_dir / "output" / "all_posts.jsonl"

    if not src_file.exists():
        log.info(
            "[TikTok] No all_posts.jsonl found at %s — nothing to merge (the "
            "scraper likely hasn't written its first post yet).",
            src_file,
        )
        return

    new_rows: list = []
    try:
        with open(src_file, "r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as exc:
                    log.warning(
                        "[TikTok] JSON parse error in %s line %d: %s",
                        src_file, lineno, exc,
                    )
                    continue
                if isinstance(row, dict):
                    row.pop("keyword_id", None)
                new_rows.append(row)
    except Exception as exc:
        log.error("[TikTok] Could not read %s: %s — skipping.", src_file, exc)
        return

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / "tiktok_posts.json"

    existing_rows: list = []
    existing_keys: set = set()
    if dest_file.exists():
        try:
            with open(dest_file, "r", encoding="utf-8") as f:
                existing_rows = json.load(f)
            if not isinstance(existing_rows, list):
                existing_rows = []
            existing_keys = {
                row.get(dedup_key)
                for row in existing_rows
                if isinstance(row, dict) and row.get(dedup_key)
            }
        except Exception as exc:
            log.warning("[TikTok] Could not read %s: %s — starting fresh.", dest_file, exc)
            existing_rows, existing_keys = [], set()

    added = 0
    for row in new_rows:
        key = row.get(dedup_key) if isinstance(row, dict) else None
        if key and key in existing_keys:
            continue
        if key:
            existing_keys.add(key)
        existing_rows.append(row)
        added += 1

    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(existing_rows, f, ensure_ascii=False, indent=2, default=str)
        tmp_file.replace(dest_file)
        log.info(
            "[TikTok] merged %d new / %d total → %s",
            added, len(existing_rows), dest_file,
        )
    except Exception as exc:
        log.error("[TikTok] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass


def _tiktok_worker(output_folder: str) -> None:
    log = setup_logger("tiktok", LOGS_DIR / "tiktok.log")
    log.info("TikTok process started (PID %s).", os.getpid())

    tiktok_dir = TIKTOK_DIR
    if not tiktok_dir.exists():
        log.error("[TikTok] Project folder not found at %s — skipping.", tiktok_dir)
        log.info("TikTok process exiting.")
        return

    if not _db_gate(log, "TikTok", "tiktok", "keyword"):
        log.info("TikTok process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    log.info("[TikTok] Using project folder: %s", tiktok_dir)

    script_succeeded = _tiktok_run_script(tiktok_dir, log, TIKTOK_SCRIPT_TIMEOUT_SECONDS)
    _tiktok_merge_output(tiktok_dir, out_dir, "post_id", log)

    if script_succeeded:
        log.info("[TikTok] python -m src.main completed successfully this run.")
    else:
        log.warning(
            "[TikTok] python -m src.main did not complete successfully this run "
            "(see errors above) — merged whatever partial progress was already "
            "written to %s, but this run's batch may be incomplete.",
            tiktok_dir / "output" / "all_posts.jsonl",
        )

    log.info("TikTok completed.")
    log.info("TikTok process exiting.")


# ─────────────────────────────────────────────────────────────
# BAIDU VIDEO HELPERS (BaiduVideo/ — self-contained project,
# `python src/baidu_video_data.py` run as a subprocess with cwd=BaiduVideo/,
# archive merged afterwards)
# ─────────────────────────────────────────────────────────────
def _baidu_video_count_enabled_keywords(baidu_dir: Path) -> int | None:
    """Keywords the scraper will search: every {group: [keywords]} entry of
    keywords/*.json (the scraper reads these, not config.json's TREND_KEYWORDS any
    more), restricted to BAIDU_VIDEO.KEYWORD_LANG by file name (*_zh / *_en).
    The scraper de-duplicates, so it may search slightly fewer."""
    try:
        lang = "both"
        try:
            with open(baidu_dir / "config" / "config.json", "r", encoding="utf-8") as f:
                lang = json.load(f).get("BAIDU_VIDEO", {}).get("KEYWORD_LANG", lang)
        except Exception:
            pass
        total = 0
        for kw_file in sorted((baidu_dir / "keywords").glob("*.json")):
            stem = kw_file.stem.lower()
            if lang == "zh" and not stem.endswith("_zh"):
                continue
            if lang == "en" and not stem.endswith("_en"):
                continue
            with open(kw_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                total += sum(len(v) for v in data.values() if isinstance(v, list))
            elif isinstance(data, list):
                total += len(data)
        return total or None
    except Exception:
        return None


def _baidu_video_archive_path(baidu_dir: Path) -> Path:
    """data/<BAIDU_VIDEO.OUTPUT_FILE> — same file name the scraper appends to."""
    name = "baidu_video_posts.jsonl"
    try:
        with open(baidu_dir / "config" / "config.json", "r", encoding="utf-8") as f:
            name = json.load(f).get("BAIDU_VIDEO", {}).get("OUTPUT_FILE") or name
    except Exception:
        pass
    return baidu_dir / "data" / name


def _baidu_video_env(baidu_dir: Path, log: logging.Logger) -> dict:
    """Environment for the scraper subprocess: this process's env, with every
    NON-EMPTY value from BaiduVideo/.env forced on top. BaiduVideo/utils/db.py
    uses load_dotenv() without override, so without this a DB_* already present
    in the parent environment (from another platform's .env) would silently
    shadow BaiduVideo's own. Then: use the framework database if BaiduVideo/.env
    points elsewhere, and (if a proxy is configured) hand Chromium the proxy."""
    child_env = dict(os.environ)
    child_env["PYTHONUNBUFFERED"] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"  # video titles are Chinese
    env_file = baidu_dir / ".env"
    if env_file.exists():
        try:
            from dotenv import dotenv_values
            for key, value in dotenv_values(env_file).items():
                if value not in (None, ""):
                    child_env[key] = value
            log.info("[BaiduVideo] Loaded environment overrides from %s", env_file)
        except Exception as exc:
            log.warning("[BaiduVideo] Could not read %s: %s", env_file, exc)
    else:
        log.warning(
            "[BaiduVideo] No .env at %s — DB_* must already be set in the "
            "environment (copy BaiduVideo/.env.example to .env).",
            env_file,
        )
    child_env.pop("APIFY_TOKEN", None)  # the Apify actor is gone; never leak the token to a browser scraper
    _baidu_video_align_db(child_env, log)
    _baidu_video_apply_proxy(baidu_dir, child_env, log)
    return child_env


def _baidu_video_align_db(child_env: dict, log: logging.Logger) -> None:
    """The scraper (BaiduVideo/.env DB_*) and ingest.py's back-fill (ingest.DB_CONFIG)
    must write to the SAME database. BaiduVideo/ is a folder the developer re-drops
    from their own machine, .env included — on 2026-11-11 it carried the retired DB
    host 10.10.116.215 (the DB moved to 10.10.180.241), so every upsert timed out.
    If BaiduVideo's database differs from the framework's (host/port/name) the
    framework's is used for the child and the mismatch is logged; credentials are
    only replaced together with that switch."""
    try:
        import ingest  # same module _run_ingest_stage() uses; DB_CONFIG = what ingest writes to
        shared = ingest.DB_CONFIG
        wanted = {
            "DB_HOST": str(shared["host"]), "DB_PORT": str(shared["port"]),
            "DB_NAME": str(shared["database"]), "DB_USER": str(shared["user"]),
            "DB_PASSWORD": str(shared["password"]),
        }
    except Exception as exc:
        log.warning("[BaiduVideo] Could not read the framework DB settings from ingest.py (%s) — "
                    "using BaiduVideo/.env as is.", exc)
        return
    if child_env.get("DATABASE_URL"):
        # utils/db.py prefers DATABASE_URL over DB_*; it can only point somewhere else on purpose.
        log.info("[BaiduVideo] DATABASE_URL is set — using it as is.")
        return
    current = (child_env.get("DB_HOST"), str(child_env.get("DB_PORT") or ""), child_env.get("DB_NAME"))
    if current != (wanted["DB_HOST"], wanted["DB_PORT"], wanted["DB_NAME"]):
        log.warning(
            "[BaiduVideo] BaiduVideo/.env points at %s:%s/%s, but ingest.py writes to %s:%s/%s — "
            "using the framework database for the scraper. Fix DB_HOST/DB_PORT/DB_NAME in "
            "BaiduVideo/.env.",
            current[0], current[1], current[2],
            wanted["DB_HOST"], wanted["DB_PORT"], wanted["DB_NAME"],
        )
        child_env.update(wanted)


def _baidu_video_apply_proxy(baidu_dir: Path, child_env: dict, log: logging.Logger) -> None:
    """Route the scraper's Chromium through the WARP SOCKS5 proxy: haokan.baidu.com
    resets direct connections from this server (TLS reset by peer, like
    image.baidu.com). Proxy = BAIDU_PROXY from BaiduVideo/.env / the environment,
    else BaiduImage/.env's (same server, same Baidu block). Chromium wants
    socks5:// (it resolves names through the proxy itself; it does not know
    socks5h://). The sitecustomize shim that applies it is written to a temp dir
    and put on the child's PYTHONPATH. No proxy configured = direct connection."""
    proxy = (child_env.get("BAIDU_PROXY") or "").strip()
    source = "BaiduVideo/.env or environment"
    if not proxy:
        try:
            from dotenv import dotenv_values
            image_env = BASE_DIR / "BaiduImage" / ".env"
            if image_env.exists():
                proxy = (dotenv_values(image_env).get("BAIDU_PROXY") or "").strip()
                source = "BaiduImage/.env"
        except Exception:
            proxy = ""
    if not proxy:
        log.info("[BaiduVideo] No BAIDU_PROXY configured — Chromium connects directly.")
        return
    if proxy.startswith("socks5h://"):
        proxy = "socks5://" + proxy[len("socks5h://"):]
    try:
        import tempfile
        shim_dir = Path(tempfile.mkdtemp(prefix="baidu_video_shim_"))
        (shim_dir / "sitecustomize.py").write_text(_BAIDU_VIDEO_PROXY_SHIM, encoding="utf-8")
    except Exception as exc:
        log.warning("[BaiduVideo] Could not write the proxy shim (%s) — Chromium connects directly.", exc)
        return
    child_env["BAIDU_VIDEO_CHROMIUM_PROXY"] = proxy
    child_env["PYTHONPATH"] = os.pathsep.join(
        p for p in (str(shim_dir), child_env.get("PYTHONPATH")) if p
    )
    child_env["BAIDU_VIDEO_SHIM_DIR"] = str(shim_dir)  # removed by the worker when the run ends
    log.info("[BaiduVideo] Chromium will use proxy %s (from %s).",
             re.sub(r"//[^@/]*@", "//***@", proxy), source)


def _baidu_video_kill_tree(proc: "subprocess.Popen", log: logging.Logger) -> None:
    """SIGKILL the scraper's whole process group. The scraper spawns worker
    processes and each of those a Chromium (plus its helper processes), so
    proc.kill() alone would leave them running as orphans. The child was started
    with start_new_session=True, so its pid is also the process-group id."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=15)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass  # nothing left in the group
    except Exception:
        log.warning("[BaiduVideo] Could not kill the process group of PID %s — killing the "
                    "top-level process only.", proc.pid)
        try:
            proc.kill()
        except Exception:
            pass


def _baidu_video_run_script(
    baidu_dir: Path, script: str, child_env: dict, log: logging.Logger, timeout_seconds: int
) -> tuple[bool, bool]:
    """Runs `python -u <script>` with cwd=BaiduVideo/ (src/baidu_video_data.py and
    src/push_last_run.py put their own project root on sys.path, so a plain script
    path works — no `-m` needed). Returns (ok, timed_out).

    ok: exit 0, or exit 3 ("partial": a worker was stopped by captchas / crashed, or
    rows failed to store) — that still produced usable data. Exit 1, a timeout and a
    launch failure are not ok. A watchdog timer kills the scraper's whole process
    tree at the cap (a `for line in stdout` loop alone never wakes up when the child
    stops printing), and the group is swept again after the run so no Chromium of
    a crashed scraper survives."""
    script_path = baidu_dir / script
    if not script_path.exists():
        log.error("[BaiduVideo] %s not found at %s — skipping.", script, script_path)
        return False, False

    log.info("=" * 55)
    log.info("[BaiduVideo] Starting %s", script)
    log.info("=" * 55)

    start = time.perf_counter()
    try:
        popen_kwargs = {}
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True  # own process group -> killable as a tree
        proc = subprocess.Popen(
            [sys.executable, "-u", script],
            cwd=str(baidu_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
            **popen_kwargs,
        )
    except Exception:
        log.exception("[BaiduVideo] %s — failed to launch subprocess.", script)
        return False, False

    timed_out = threading.Event()

    def _kill_on_timeout() -> None:
        timed_out.set()
        log.warning("[BaiduVideo] %s exceeded %d min timeout — terminating.",
                    script, timeout_seconds // 60)
        _baidu_video_kill_tree(proc, log)

    timer = threading.Timer(timeout_seconds, _kill_on_timeout)
    timer.daemon = True
    timer.start()
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line and not _BAIDU_VIDEO_NOISE_RE.search(line):
                log.info("[BaiduVideo] %s", line)
        proc.wait(timeout=30)
    except Exception:
        log.exception("[BaiduVideo] %s — error while reading subprocess output.", script)
        _baidu_video_kill_tree(proc, log)
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
    finally:
        timer.cancel()
        _baidu_video_kill_tree(proc, log)  # sweep leftovers (no-op when the group is gone)

    elapsed = (time.perf_counter() - start) / 60
    if timed_out.is_set():
        log.error("[BaiduVideo] %s timed out and was killed after %.1f min.", script, elapsed)
        return False, True
    if proc.returncode == BAIDU_VIDEO_EXIT_OK:
        log.info("[BaiduVideo] %s completed in %.1f min.", script, elapsed)
        return True, False
    if proc.returncode == BAIDU_VIDEO_EXIT_PARTIAL:
        log.warning(
            "[BaiduVideo] %s finished PARTIAL (exit 3: a worker was stopped by captchas / "
            "crashed, or rows failed to store — see baidu_video_pipeline_run / "
            "BaiduVideo/data/db_failed.jsonl) after %.1f min.",
            script, elapsed,
        )
        return True, False

    log.error(
        "[BaiduVideo] %s exited with code %s after %.1f min — see output above.",
        script, proc.returncode, elapsed,
    )
    return False, False


def _baidu_video_merge_output(
    baidu_dir: Path,
    dest_dir: Path,
    log: logging.Logger,
) -> None:
    """The scraper appends every video its DB upsert accepted to ONE
    append-only archive (data/baidu_video_posts.jsonl): the scraper's post dict
    (url, title, viewCount, publishedDate, posted_time, collected_time, source,
    keywords_matched, ... plus lang/snippet/found_via, which land in raw_data).
    The videos collected in the last BAIDU_VIDEO_OUTPUT_DAYS days (deduped by url,
    falling back to videoUrl/link) are written to
    output/BaiduVideo/baidu_video_posts.json for ingest.py. The file is REPLACED,
    not accumulated: the scraper stored these rows itself, ingest only back-fills
    misses, so there is no point re-reading every video ever found each cycle —
    and an archive older than the window simply yields an empty list rather than a
    stale file being counted/ingested again. A missing or unreadable archive leaves
    the existing output file untouched."""
    src_file = _baidu_video_archive_path(baidu_dir)

    def _key(row) -> str | None:
        if not isinstance(row, dict):
            return None
        for k in ("url", "videoUrl", "link"):
            if row.get(k):
                return row[k]
        return None

    if not src_file.exists():
        log.info(
            "[BaiduVideo] No archive found at %s — nothing to merge (the scraper "
            "likely hasn't stored its first video yet).",
            src_file,
        )
        return

    archived: list = []
    try:
        with open(src_file, "r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as exc:
                    log.warning(
                        "[BaiduVideo] JSON parse error in %s line %d: %s",
                        src_file, lineno, exc,
                    )
                    continue
                archived.append(row)
    except Exception as exc:
        log.error("[BaiduVideo] Could not read %s: %s — skipping.", src_file, exc)
        return

    # collected_time is naive UTC "%Y-%m-%d %H:%M:%S" (see BaiduVideo/scraper/posts.py).
    # A row whose time can't be read is kept rather than silently dropped.
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=BAIDU_VIDEO_OUTPUT_DAYS)

    def _recent(row) -> bool:
        raw = row.get("collected_time") if isinstance(row, dict) else None
        if not raw:
            return True
        try:
            return datetime.strptime(str(raw)[:19], "%Y-%m-%d %H:%M:%S") >= cutoff
        except ValueError:
            return True

    rows: list = []
    seen: set = set()
    for row in archived:
        key = _key(row)
        if key is None or key in seen:
            continue  # ingest needs a url to dedupe/insert on
        if not _recent(row):
            continue
        seen.add(key)
        rows.append(row)

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / BAIDU_VIDEO_OUTPUT_FILENAME
    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=2, default=str)
        tmp_file.replace(dest_file)
        log.info(
            "[BaiduVideo] merged %d video(s) collected in the last %d day(s) "
            "(of %d archived) → %s",
            len(rows), BAIDU_VIDEO_OUTPUT_DAYS, len(archived), dest_file,
        )
    except Exception as exc:
        log.error("[BaiduVideo] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass


def _baidu_video_worker(output_folder: str) -> None:
    log = setup_logger("baidu_video", LOGS_DIR / "baidu_video.log")
    log.info("Baidu Video process started (PID %s).", os.getpid())

    baidu_dir = BAIDU_VIDEO_DIR
    if not baidu_dir.exists():
        log.error("[BaiduVideo] Project folder not found at %s — skipping.", baidu_dir)
        log.info("Baidu Video process exiting.")
        return

    config_file = baidu_dir / "config" / "config.json"
    if not config_file.exists():
        log.error("[BaiduVideo] Config file not found: %s — skipping.", config_file)
        log.info("Baidu Video process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    log.info("[BaiduVideo] Using project folder: %s", baidu_dir)

    child_env = _baidu_video_env(baidu_dir, log)
    shim_dir = child_env.get("BAIDU_VIDEO_SHIM_DIR")

    script_succeeded = False
    try:
        import importlib.util
        if importlib.util.find_spec("playwright") is None:
            # Same interpreter runs the scraper (sys.executable). Without playwright every
            # worker would crash on import; one actionable line beats an opaque traceback.
            log.error(
                "[BaiduVideo] The 'playwright' package is not installed for %s — not launching "
                "the scraper this run. Install it with: %s -m pip install -r %s && %s -m "
                "playwright install chromium",
                sys.executable, sys.executable, baidu_dir / "requirements.txt", sys.executable,
            )
        elif not all(child_env.get(k) for k in ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD")) \
                and not child_env.get("DATABASE_URL"):
            log.error(
                "[BaiduVideo] DB_* settings are incomplete (BaiduVideo/.env or environment) — "
                "not launching the scraper this run (it stores DB-first)."
            )
        else:
            script_succeeded, timed_out = _baidu_video_run_script(
                baidu_dir, BAIDU_VIDEO_SCRIPT, child_env, log, BAIDU_VIDEO_SCRIPT_TIMEOUT_SECONDS
            )
            if timed_out:
                # The scraper stores to the DB only after its crawl, so a kill at the cap leaves
                # this run's videos in data/pending/. Store them now rather than a cycle later.
                _baidu_video_run_script(
                    baidu_dir, BAIDU_VIDEO_PUSH_SCRIPT, child_env, log, BAIDU_VIDEO_PUSH_TIMEOUT_SECONDS
                )
    finally:
        if shim_dir:
            shutil.rmtree(shim_dir, ignore_errors=True)

    _baidu_video_merge_output(baidu_dir, out_dir, log)

    if script_succeeded:
        log.info("[BaiduVideo] %s completed this run.", BAIDU_VIDEO_SCRIPT)
    else:
        log.warning(
            "[BaiduVideo] %s did not complete successfully this run (see errors "
            "above) — merged whatever was already archived at %s, but this run's "
            "keywords may be incomplete.",
            BAIDU_VIDEO_SCRIPT, _baidu_video_archive_path(baidu_dir),
        )

    log.info("Baidu Video completed.")
    log.info("Baidu Video process exiting.")


# ─────────────────────────────────────────────────────────────
# BAIDU IMAGE HELPERS (BaiduImage/ — self-contained project: `python run.py`
# scrapes, `python push_to_db.py` stores (DB-first, 24h dedup, run row), both
# subprocesses with cwd=BaiduImage/; this process then merges the scrape
# summaries for ingest.py)
# ─────────────────────────────────────────────────────────────
# run.py logs one INFO line per HTTP request ("GET acjson word=... pn=... -> 200")
# and one per keyword ("[12/426] 'kw' -> 'zh' (cat)") — ~1,700 lines per scrape.
# Those stay in BaiduImage/logs/YYYY-MM/; everything else (run start/summary,
# warnings, errors, tracebacks, push_to_db.py output) is mirrored into our log.
_BAIDU_IMAGE_NOISE_RE = re.compile(r"\| INFO \| \[[^\]]*\] (?:GET acjson |\[\d+/\d+\] )")


def _baidu_image_count_enabled_keywords(baidu_dir: Path) -> int | None:
    """Enabled entries in config/keywords.json (run.py de-duplicates them
    case-insensitively, so the scrape may process slightly fewer)."""
    return _db_target_count("baidu_image", "keyword")


def _baidu_image_env(baidu_dir: Path, log: logging.Logger) -> dict:
    """Environment for the scraper subprocesses: this process's env, with every
    NON-EMPTY value from BaiduImage/.env forced on top. BaiduImage/src/db.py and
    run.py use load_dotenv() without override, so without this a DB_* already
    present in the parent environment (from another platform's .env) would
    silently shadow BaiduImage's own. PYTHONIOENCODING: keywords/titles are Chinese."""
    child_env = dict(os.environ)
    child_env["PYTHONUNBUFFERED"] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"
    env_file = baidu_dir / ".env"
    if env_file.exists():
        try:
            from dotenv import dotenv_values
            for key, value in dotenv_values(env_file).items():
                if value not in (None, ""):
                    child_env[key] = value
            log.info("[BaiduImage] Loaded environment overrides from %s", env_file)
        except Exception as exc:
            log.warning("[BaiduImage] Could not read %s: %s", env_file, exc)
    else:
        log.warning(
            "[BaiduImage] No .env at %s — DB_* must already be set in the environment "
            "(copy BaiduImage/.env.example to .env).",
            env_file,
        )
    _baidu_image_align_db(child_env, log)
    return child_env


def _baidu_image_align_db(child_env: dict, log: logging.Logger) -> None:
    """push_to_db.py (BaiduImage/.env DB_*) and ingest.py's _baidu_image_drop_stored()
    (ingest.DB_CONFIG) must talk to the SAME database: the back-fill only avoids
    duplicates if it sees the rows push_to_db.py stored. BaiduImage/ is a folder the
    developer re-drops from their own machine, and its .env comes with it — on
    2026-11-03 it carried the retired DB host 10.10.116.215 (the DB moved to
    10.10.180.241), which would have failed every push. If BaiduImage's database
    differs from the framework's (host/port/name), use the framework's for the child
    processes and say so; credentials are only replaced together with that switch."""
    try:
        import ingest  # same module _run_ingest_stage() uses; DB_CONFIG = what ingest writes to
        shared = ingest.DB_CONFIG
        wanted = {
            "DB_HOST": str(shared["host"]), "DB_PORT": str(shared["port"]),
            "DB_NAME": str(shared["database"]), "DB_USER": str(shared["user"]),
            "DB_PASSWORD": str(shared["password"]),
        }
    except Exception as exc:
        log.warning("[BaiduImage] Could not read the framework DB settings from ingest.py (%s) — "
                    "using BaiduImage/.env as is.", exc)
        return
    current = (child_env.get("DB_HOST"), str(child_env.get("DB_PORT") or ""), child_env.get("DB_NAME"))
    if current != (wanted["DB_HOST"], wanted["DB_PORT"], wanted["DB_NAME"]):
        log.warning(
            "[BaiduImage] BaiduImage/.env points at %s:%s/%s, but ingest.py writes to %s:%s/%s — "
            "using the framework database for run.py/push_to_db.py. Fix DB_HOST/DB_PORT/DB_NAME in "
            "BaiduImage/.env.",
            current[0], current[1], current[2],
            wanted["DB_HOST"], wanted["DB_PORT"], wanted["DB_NAME"],
        )
        child_env.update(wanted)


def _baidu_image_run_script(
    baidu_dir: Path, script: str, child_env: dict, log: logging.Logger, timeout_seconds: int
) -> bool:
    """Runs `python -u <script>` with cwd=BaiduImage/ (run.py / push_to_db.py put
    their own project root on sys.path, so a plain script path works). Returns
    True on exit 0. A watchdog timer kills a hung child (a `for line in stdout`
    loop alone never wakes up when the child stops printing)."""
    script_path = baidu_dir / script
    if not script_path.exists():
        log.error("[BaiduImage] %s not found at %s — skipping.", script, script_path)
        return False

    log.info("=" * 55)
    log.info("[BaiduImage] Starting %s", script)
    log.info("=" * 55)

    start = time.perf_counter()
    try:
        proc = subprocess.Popen(
            [sys.executable, "-u", script],
            cwd=str(baidu_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
        )
    except Exception:
        log.exception("[BaiduImage] %s — failed to launch subprocess.", script)
        return False

    timed_out = threading.Event()

    def _kill_on_timeout() -> None:
        timed_out.set()
        log.warning("[BaiduImage] %s exceeded %d min timeout — terminating.",
                    script, timeout_seconds // 60)
        try:
            proc.kill()
        except Exception:
            pass

    timer = threading.Timer(timeout_seconds, _kill_on_timeout)
    timer.daemon = True
    timer.start()
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line and not _BAIDU_IMAGE_NOISE_RE.search(line):
                log.info("[BaiduImage] %s", line)
        proc.wait(timeout=30)
    except Exception:
        log.exception("[BaiduImage] %s — error while reading subprocess output.", script)
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass
    finally:
        timer.cancel()

    elapsed = (time.perf_counter() - start) / 60
    if timed_out.is_set():
        log.error("[BaiduImage] %s timed out and was killed after %.1f min.", script, elapsed)
        return False
    if proc.returncode == 0:
        log.info("[BaiduImage] %s completed in %.1f min.", script, elapsed)
        return True
    log.error("[BaiduImage] %s exited with code %s after %.1f min — see output above.",
              script, proc.returncode, elapsed)
    return False


def _baidu_image_pending_files(baidu_dir: Path) -> list:
    """Scrape summaries (outputs/YYYY-MM/baidu_images_<ts>.json) that
    push_to_db.py has not stored yet — pushed files are renamed *.done, which
    this pattern deliberately does not match. Same selection as its find_files()
    for the current summary format."""
    out_root = baidu_dir / "outputs"
    return sorted(out_root.glob("**/baidu_images_*.json")) if out_root.exists() else []


def _baidu_image_merge_output(
    pending: list,
    dest_dir: Path,
    log: logging.Logger,
) -> None:
    """Writes the images of every summary file that was pending this cycle
    (`pending`, captured BEFORE push_to_db.py renamed the pushed ones to *.done)
    into output/BaiduImage/baidu_images.json, deduped by (run_id, image_hash).
    The file is REPLACED, not accumulated: a scrape yields ~18k images, so an
    accumulating file would grow by that every cycle, and everything already
    stored is dropped again by ingest.py anyway. An empty list is written when
    nothing was scraped so a stale file is never counted/ingested twice. Files a
    failed push left pending are still in `pending` next cycle, so nothing is lost."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / BAIDU_IMAGE_OUTPUT_FILENAME

    rows: list = []
    seen: set = set()
    files_read = 0
    for f in pending:
        src = f if f.exists() else f.with_name(f.name + ".done")
        if not src.exists():
            log.warning("[BaiduImage] %s disappeared before it could be merged — skipping.", f.name)
            continue
        try:
            with open(src, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception as exc:
            log.warning("[BaiduImage] Could not read %s: %s — skipping.", src.name, exc)
            continue
        images = data.get("images") if isinstance(data, dict) else data
        if not isinstance(images, list):
            log.warning("[BaiduImage] %s has no image list — skipping.", src.name)
            continue
        files_read += 1
        for img in images:
            if not isinstance(img, dict) or not img.get("image_hash"):
                continue  # ingest needs the hash to dedupe/insert on
            key = (img.get("run_id"), img["image_hash"])
            if key in seen:
                continue
            seen.add(key)
            rows.append(img)

    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, default=str)
        tmp_file.replace(dest_file)
        log.info("[BaiduImage] merged %d images from %d summary file(s) → %s",
                 len(rows), files_read, dest_file)
    except Exception as exc:
        log.error("[BaiduImage] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass


def _baidu_image_worker(output_folder: str) -> None:
    log = setup_logger("baidu_image", LOGS_DIR / "baidu_image.log")
    log.info("Baidu Image process started (PID %s).", os.getpid())

    baidu_dir = BAIDU_IMAGE_DIR
    if not baidu_dir.exists():
        log.error("[BaiduImage] Project folder not found at %s — skipping.", baidu_dir)
        log.info("Baidu Image process exiting.")
        return

    if not _db_gate(log, "BaiduImage", "baidu_image", "keyword"):
        log.info("Baidu Image process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    log.info("[BaiduImage] Using project folder: %s", baidu_dir)

    child_env = _baidu_image_env(baidu_dir, log)

    # Step 1 — scrape (no DB). run.py exits 1 when Baidu is unreachable or no
    # keyword produced a result; either way step 2 still runs for older files.
    # A run that fails within seconds (Baidu preflight reset, see
    # BAIDU_IMAGE_SCRAPE_ATTEMPTS) is started again; anything slower is final.
    scrape_ok = False
    for attempt in range(1, BAIDU_IMAGE_SCRAPE_ATTEMPTS + 1):
        attempt_start = time.perf_counter()
        scrape_ok = _baidu_image_run_script(
            baidu_dir, BAIDU_IMAGE_SCRAPE_SCRIPT, child_env, log, BAIDU_IMAGE_SCRAPE_TIMEOUT_SECONDS
        )
        if scrape_ok:
            break
        failed_fast = (time.perf_counter() - attempt_start) < BAIDU_IMAGE_SCRAPE_QUICK_FAIL_SECONDS
        if not failed_fast or attempt == BAIDU_IMAGE_SCRAPE_ATTEMPTS:
            break
        log.warning(
            "[BaiduImage] %s failed within %ds (Baidu unreachable?) — retrying in %ds "
            "(attempt %d/%d).",
            BAIDU_IMAGE_SCRAPE_SCRIPT, BAIDU_IMAGE_SCRAPE_QUICK_FAIL_SECONDS,
            BAIDU_IMAGE_SCRAPE_RETRY_WAIT_SECONDS, attempt + 1, BAIDU_IMAGE_SCRAPE_ATTEMPTS,
        )
        time.sleep(BAIDU_IMAGE_SCRAPE_RETRY_WAIT_SECONDS)

    # Captured BEFORE the push, which renames the files it stores to *.done.
    pending = _baidu_image_pending_files(baidu_dir)

    # Step 2 — push (24h dedup + baidu_images insert + baidu_image_pipeline_run row).
    if not all(child_env.get(k) for k in ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD")):
        log.error(
            "[BaiduImage] DB_* settings are incomplete (BaiduImage/.env or environment) — "
            "not running %s; the scrape summaries stay pending in %s.",
            BAIDU_IMAGE_PUSH_SCRIPT, baidu_dir / "outputs",
        )
        push_ok = False
    else:
        push_ok = _baidu_image_run_script(
            baidu_dir, BAIDU_IMAGE_PUSH_SCRIPT, child_env, log, BAIDU_IMAGE_PUSH_TIMEOUT_SECONDS
        )

    _baidu_image_merge_output(pending, out_dir, log)

    if scrape_ok and push_ok:
        log.info("[BaiduImage] scrape + push completed this run.")
    else:
        log.warning(
            "[BaiduImage] scrape %s, push %s this run (see errors above) — unpushed "
            "summaries stay in %s and are retried next cycle.",
            "ok" if scrape_ok else "FAILED", "ok" if push_ok else "FAILED",
            baidu_dir / "outputs",
        )

    log.info("Baidu Image completed.")
    log.info("Baidu Image process exiting.")


# ─────────────────────────────────────────────────────────────
# BAIDU TIEBA HELPERS (BaiduTieba/ — self-contained project,
# `python src/baidu_tieba_data.py` run as a subprocess with cwd=BaiduTieba/,
# its data/ files merged afterwards for ingest.py)
# ─────────────────────────────────────────────────────────────
# One INFO line per forum ("[FORUM 3/37] 印度 -> threads=...") and per keyword
# ("[12/427] kw -> raw=... | 2 fresh") — 100+ per run. Those stay in
# BaiduTieba/logs/YYYY-MM/; everything else (start/config/summary, warnings, errors,
# tracebacks, run-log + DB messages) is mirrored into our log.
_BAIDU_TIEBA_NOISE_RE = re.compile(
    r"\| INFO \| \[[^\]]*\] (?:\[FORUM \d+/\d+\]|\[\d+/\d+\] )"        # per-forum / per-keyword progress
    r"|^<\d{4}-\d\d-\d\d \d\d:\d\d:\d\d> \[WARN\] \[\w+\] "             # aiotieba's own per-retry warning
    r"|\| WARN(?:ING)? +\| \[[^\]]*\] \[GATEWAY\] \w+ failed .*; retry \d+/\d+ in "  # gateway retry (final "gave up" is kept)
)


def _baidu_tieba_flatten_terms(data) -> list:
    """Same shape handling as the scraper's _flatten_keywords()."""
    if isinstance(data, str):
        return [data]
    if isinstance(data, list):
        return [t for item in data for t in _baidu_tieba_flatten_terms(item)]
    if isinstance(data, dict):
        return [t for value in data.values() for t in _baidu_tieba_flatten_terms(value)]
    return []


def _baidu_tieba_count_targets(baidu_dir: Path) -> str | None:
    """'<forums> forum(s) + <keywords> keyword(s)' from config/zh_keywords.json
    (the scraper de-duplicates, so it may process slightly fewer)."""
    forums = _db_target_count("baidu_tieba", "forum")
    kws = _db_target_count("baidu_tieba", "keyword")
    if forums is None or kws is None:
        return None
    return f"{forums} forum(s) + {kws} keyword(s)"


def _baidu_tieba_output_name(baidu_dir: Path) -> str:
    """config/config.json BAIDU_TIEBA.OUTPUT_FILE — the file name the scraper writes
    under data/YYYY-MM/."""
    try:
        with open(baidu_dir / "config" / "config.json", "r", encoding="utf-8-sig") as f:
            return json.load(f).get("BAIDU_TIEBA", {}).get("OUTPUT_FILE") or BAIDU_TIEBA_OUTPUT_FILENAME
    except Exception:
        return BAIDU_TIEBA_OUTPUT_FILENAME


def _baidu_tieba_env(baidu_dir: Path, log: logging.Logger) -> dict:
    """Environment for the scraper subprocess: this process's env, with every
    NON-EMPTY value from BaiduTieba/.env forced on top (the scraper itself loads that
    file with override=True, so it wins there anyway — this just makes the env a
    faithful picture of what the scraper will see). Then the framework database is pinned
    if the file points elsewhere, and the WARP proxy shim is set up.
    PYTHONIOENCODING: forum names, keywords and posts are Chinese."""
    child_env = dict(os.environ)
    child_env["PYTHONUNBUFFERED"] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"
    env_file = baidu_dir / ".env"
    if env_file.exists():
        try:
            from dotenv import dotenv_values
            for key, value in dotenv_values(env_file).items():
                if value not in (None, ""):
                    child_env[key] = value
            log.info("[BaiduTieba] Loaded environment overrides from %s", env_file)
        except Exception as exc:
            log.warning("[BaiduTieba] Could not read %s: %s", env_file, exc)
    else:
        log.warning(
            "[BaiduTieba] No .env at %s — DB_* must already be set in the environment.",
            env_file,
        )
    _baidu_tieba_align_db(child_env, log)
    _baidu_tieba_apply_proxy(baidu_dir, child_env, log)
    return child_env


def _baidu_tieba_align_db(child_env: dict, log: logging.Logger) -> None:
    """The scraper (BaiduTieba/.env DB_*) and ingest.py's back-fill (ingest.DB_CONFIG)
    must write to the SAME database. BaiduTieba/ is a folder the developer re-drops from
    their own machine, .env included — on 2026-11-11 it carried the retired DB host
    10.10.116.215 (the DB moved to 10.10.180.241). The scraper loads that file with
    override=True, so the environment alone cannot correct it: if the file's database
    (host/port/name) differs from the framework's, the framework's DB_* are put in the
    child's environment AND handed to the shim as BAIDU_TIEBA_PIN_DB_*, which re-applies
    them right after the scraper's load_dotenv (also in the detached pusher). Credentials
    are only replaced together with that switch. If the framework's settings cannot be
    read, BaiduTieba/.env is used as is."""
    try:
        import ingest  # same module _run_ingest_stage() uses; DB_CONFIG = what ingest writes to
        shared = ingest.DB_CONFIG
        wanted = {
            "DB_HOST": str(shared["host"]), "DB_PORT": str(shared["port"]),
            "DB_NAME": str(shared["database"]), "DB_USER": str(shared["user"]),
            "DB_PASSWORD": str(shared["password"]),
        }
    except Exception as exc:
        log.warning("[BaiduTieba] Could not read the framework DB settings from ingest.py (%s) — "
                    "using BaiduTieba/.env as is.", exc)
        return
    current = (child_env.get("DB_HOST"), str(child_env.get("DB_PORT") or ""), child_env.get("DB_NAME"))
    if current == (wanted["DB_HOST"], wanted["DB_PORT"], wanted["DB_NAME"]):
        return
    log.warning(
        "[BaiduTieba] BaiduTieba/.env points at %s:%s/%s, but ingest.py writes to %s:%s/%s — "
        "using the framework database for the scraper. Fix DB_HOST/DB_PORT/DB_NAME in "
        "BaiduTieba/.env.",
        current[0], current[1], current[2],
        wanted["DB_HOST"], wanted["DB_PORT"], wanted["DB_NAME"],
    )
    child_env.update(wanted)
    for key, value in wanted.items():
        child_env["BAIDU_TIEBA_PIN_" + key] = value


def _baidu_tieba_cleanup_old_shims(max_age_seconds: float = 8 * 3600) -> None:
    """Removes this user's leftover shim dirs from earlier runs. A dir is not removed when
    its run ends because the scraper's detached pusher (which lives up to 6 h) imports it at
    start-up; anything older than max_age_seconds is certainly unused."""
    try:
        import shutil
        import tempfile
        cutoff = time.time() - max_age_seconds
        for d in Path(tempfile.gettempdir()).glob("baidu_tieba_shim_*"):
            try:
                st = d.stat()
                if d.is_dir() and st.st_mtime < cutoff and (not hasattr(os, "getuid") or st.st_uid == os.getuid()):
                    shutil.rmtree(d, ignore_errors=True)
            except OSError:
                pass
    except Exception:
        pass


def _baidu_tieba_apply_proxy(baidu_dir: Path, child_env: dict, log: logging.Logger) -> None:
    """Route the scraper's connections through the WARP SOCKS5 proxy: tieba.baidu.com resets
    direct connections from this server (global search comes back empty; see the module
    docstring). Proxy = BAIDU_PROXY from BaiduTieba/.env / the environment, else
    BaiduImage/.env's (same server, same Baidu block). Only socks5:// / socks5h:// are
    supported (the shim does the SOCKS5 handshake itself). A proxy that is not accepting
    connections is skipped with a warning (direct connection) rather than failing every
    request. The sitecustomize shim is written to a temp dir and put on the child's
    PYTHONPATH."""
    proxy = (child_env.get("BAIDU_PROXY") or "").strip()
    source = "BaiduTieba/.env or environment"
    if not proxy:
        try:
            from dotenv import dotenv_values
            image_env = BASE_DIR / "BaiduImage" / ".env"
            if image_env.exists():
                proxy = (dotenv_values(image_env).get("BAIDU_PROXY") or "").strip()
                source = "BaiduImage/.env"
        except Exception:
            proxy = ""
    if not proxy:
        log.info("[BaiduTieba] No BAIDU_PROXY configured — connecting directly.")
        return
    if proxy.startswith("socks5h://"):
        proxy = "socks5://" + proxy[len("socks5h://"):]
    shown = re.sub(r"//[^@/]*@", "//***@", proxy)
    if not proxy.startswith("socks5://"):
        log.warning("[BaiduTieba] BAIDU_PROXY %s is not a socks5:// URL — not supported, connecting directly.", shown)
        return
    try:
        import socket
        from urllib.parse import urlsplit
        parts = urlsplit(proxy)
        with socket.create_connection((parts.hostname or "127.0.0.1", parts.port or 1080), timeout=3):
            pass
    except Exception as exc:
        log.warning("[BaiduTieba] Proxy %s (from %s) is not accepting connections (%s) — connecting "
                    "directly; Baidu will likely reset the keyword searches.", shown, source, exc)
        return
    try:
        import tempfile
        _baidu_tieba_cleanup_old_shims()
        shim_dir = Path(tempfile.mkdtemp(prefix="baidu_tieba_shim_"))
        (shim_dir / "sitecustomize.py").write_text(_BAIDU_TIEBA_SHIM, encoding="utf-8")
    except Exception as exc:
        log.warning("[BaiduTieba] Could not write the proxy shim (%s) — connecting directly.", exc)
        return
    child_env["BAIDU_TIEBA_SOCKS_PROXY"] = proxy
    child_env["PYTHONPATH"] = os.pathsep.join(
        p for p in (str(shim_dir), child_env.get("PYTHONPATH")) if p
    )
    log.info("[BaiduTieba] Scraper connections will use proxy %s (from %s).", shown, source)


def _baidu_tieba_kill_tree(proc: "subprocess.Popen", log: logging.Logger) -> None:
    """SIGKILL the scraper's whole process group (it was started with start_new_session=True,
    so its pid is also the group id). The scraper's detached push_pending.py helper is in a
    session of its own on purpose and is not touched (it exits by itself)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=15)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass  # nothing left in the group
    except Exception:
        log.warning("[BaiduTieba] Could not kill the process group of PID %s — killing the "
                    "top-level process only.", proc.pid)
        try:
            proc.kill()
        except Exception:
            pass


def _baidu_tieba_run_script(
    baidu_dir: Path, child_env: dict, log: logging.Logger, timeout_seconds: int
) -> tuple[bool, bool]:
    """Runs `python -u src/baidu_tieba_data.py` with cwd=BaiduTieba/ (the script puts
    its own project root on sys.path, so a plain script path works). Returns
    (ok, timed_out). ok = exit 0 — the scraper itself records SUCCESS/PARTIAL/FAILED in
    scraper_runs; a non-zero exit means it crashed (e.g. missing config/module) or found
    nothing usable (every request failed). The scraper is told to stop its crawl by itself
    (MAX_RUN_SECONDS) BAIDU_TIEBA_SAVE_MARGIN_SECONDS before the timeout, because it only
    saves at the end of the crawl; a watchdog timer kills its process group at the timeout
    (a `for line in stdout` loop alone never wakes up when the child stops printing)."""
    script_path = baidu_dir / BAIDU_TIEBA_SCRIPT
    if not script_path.exists():
        log.error("[BaiduTieba] %s not found at %s — skipping.", BAIDU_TIEBA_SCRIPT, script_path)
        return False, False

    child_env = dict(child_env)
    max_run = max(60, int(timeout_seconds) - BAIDU_TIEBA_SAVE_MARGIN_SECONDS)
    child_env["BAIDU_TIEBA_MAX_RUN_SECONDS"] = str(max_run)
    try:
        with open(baidu_dir / "config" / "config.json", "r", encoding="utf-8-sig") as f:
            own = json.load(f).get("BAIDU_TIEBA", {}).get("MAX_RUN_SECONDS")
    except Exception:
        own = None
    if own is not None:
        try:
            if float(own) > max_run:
                log.warning(
                    "[BaiduTieba] config.json BAIDU_TIEBA.MAX_RUN_SECONDS=%s is longer than this run's "
                    "budget (%d s) — the crawl may be killed before it saves. Lower it to <= %d.",
                    own, max_run, max_run,
                )
        except (TypeError, ValueError):
            pass

    log.info("=" * 55)
    log.info("[BaiduTieba] Starting %s (crawl budget %d min)", BAIDU_TIEBA_SCRIPT, max_run // 60)
    log.info("=" * 55)

    start = time.perf_counter()
    try:
        proc = subprocess.Popen(
            [sys.executable, "-u", BAIDU_TIEBA_SCRIPT],
            cwd=str(baidu_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
            start_new_session=(os.name != "nt"),
        )
    except Exception:
        log.exception("[BaiduTieba] %s — failed to launch subprocess.", BAIDU_TIEBA_SCRIPT)
        return False, False

    timed_out = threading.Event()

    def _kill_on_timeout() -> None:
        timed_out.set()
        log.warning("[BaiduTieba] %s exceeded %d min timeout — terminating.",
                    BAIDU_TIEBA_SCRIPT, timeout_seconds // 60)
        _baidu_tieba_kill_tree(proc, log)

    timer = threading.Timer(timeout_seconds, _kill_on_timeout)
    timer.daemon = True
    timer.start()
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line and not _BAIDU_TIEBA_NOISE_RE.search(line):
                log.info("[BaiduTieba] %s", line)
        proc.wait(timeout=30)
    except Exception:
        log.exception("[BaiduTieba] %s — error while reading subprocess output.", BAIDU_TIEBA_SCRIPT)
        _baidu_tieba_kill_tree(proc, log)
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
    finally:
        timer.cancel()
        _baidu_tieba_kill_tree(proc, log)  # sweep anything the scraper left in its group

    elapsed = (time.perf_counter() - start) / 60
    if timed_out.is_set():
        log.error("[BaiduTieba] %s timed out and was killed after %.1f min (its posts of this run "
                  "were not saved — the crawl should have stopped itself at %d min).",
                  BAIDU_TIEBA_SCRIPT, elapsed, max_run // 60)
        return False, True
    if proc.returncode == 0:
        log.info("[BaiduTieba] %s completed in %.1f min.", BAIDU_TIEBA_SCRIPT, elapsed)
        return True, False
    log.error("[BaiduTieba] %s exited with code %s after %.1f min — see output above.",
              BAIDU_TIEBA_SCRIPT, proc.returncode, elapsed)
    return False, False


def _baidu_tieba_merge_output(
    baidu_dir: Path,
    dest_dir: Path,
    log: logging.Logger,
) -> None:
    """Writes the posts COLLECTED within the last BAIDU_TIEBA_MERGE_WINDOW_DAYS days
    from the scraper's own append-only files (data/YYYY-MM/<OUTPUT_FILE>, plus a
    legacy data/<OUTPUT_FILE>), deduped by url, into output/BaiduTieba/
    baidu_tieba_posts.json. The file is REPLACED each cycle: data/ keeps every month
    forever, so merging all of it would grow the file (and what ingest.py re-reads)
    without bound, while the scraper has already upserted these posts into
    baidu_tieba_posts itself — the window only has to cover a DB outage long enough
    for push_pending.py to catch up. collected_time is the scraper host's local time
    ('%Y-%m-%d %H:%M:%S'); a record whose time cannot be parsed is kept."""
    name = _baidu_tieba_output_name(baidu_dir)
    data_root = baidu_dir / "data"
    sources = sorted(data_root.glob(f"*/{name}")) + ([data_root / name] if (data_root / name).exists() else [])
    cutoff = datetime.now() - timedelta(days=BAIDU_TIEBA_MERGE_WINDOW_DAYS)

    rows: list = []
    seen: set = set()
    total = 0
    for src in sources:
        try:
            with open(src, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
        except Exception as exc:
            log.warning("[BaiduTieba] Could not read %s: %s — skipping.", src, exc)
            continue
        if not isinstance(data, list):
            log.warning("[BaiduTieba] %s is not a JSON list — skipping.", src)
            continue
        for rec in data:
            if not isinstance(rec, dict):
                continue
            url = str(rec.get("url") or "").strip()
            if not url:
                continue  # ingest needs the url to dedupe/insert on
            total += 1
            try:
                collected = datetime.strptime(str(rec.get("collected_time")), "%Y-%m-%d %H:%M:%S")
            except ValueError:
                collected = None
            if collected is not None and collected < cutoff:
                continue
            if url in seen:
                continue
            seen.add(url)
            rows.append(rec)

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / BAIDU_TIEBA_OUTPUT_FILENAME
    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, default=str)
        tmp_file.replace(dest_file)
        log.info("[BaiduTieba] merged %d posts (collected in the last %d days, of %d in %d data file(s)) → %s",
                 len(rows), BAIDU_TIEBA_MERGE_WINDOW_DAYS, total, len(sources), dest_file)
    except Exception as exc:
        log.error("[BaiduTieba] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass


def _baidu_tieba_worker(output_folder: str) -> None:
    log = setup_logger("baidu_tieba", LOGS_DIR / "baidu_tieba.log")
    log.info("Baidu Tieba process started (PID %s).", os.getpid())

    baidu_dir = BAIDU_TIEBA_DIR
    if not baidu_dir.exists():
        log.error("[BaiduTieba] Project folder not found at %s — skipping.", baidu_dir)
        log.info("Baidu Tieba process exiting.")
        return

    config_file = baidu_dir / "config" / "config.json"
    if not _db_gate(log, "BaiduTieba", "baidu_tieba", "keyword"):
        log.info("Baidu Tieba process exiting.")
        return
    missing = [str(p) for p in (config_file,) if not p.exists()]
    if missing:
        log.error("[BaiduTieba] Config file(s) not found: %s — skipping.", ", ".join(missing))
        log.info("Baidu Tieba process exiting.")
        return

    import importlib.util
    if importlib.util.find_spec("aiotieba") is None:
        log.error("[BaiduTieba] The 'aiotieba' package is not installed in %s — skipping. "
                  "Install it in the venv that runs main.py (pip install aiotieba).", sys.executable)
        log.info("Baidu Tieba process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    log.info("[BaiduTieba] Using project folder: %s", baidu_dir)

    child_env = _baidu_tieba_env(baidu_dir, log)

    if not all(child_env.get(k) for k in ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD")):
        # utils/baidu_tieba_db_insert.py raises at import on this, so the scraper
        # could not even start; one actionable line instead of a traceback.
        log.error(
            "[BaiduTieba] DB_* settings are incomplete (BaiduTieba/.env or environment) — "
            "not launching the scraper this run (it stores DB-first)."
        )
        script_succeeded = False
    else:
        script_succeeded, _timed_out = _baidu_tieba_run_script(
            baidu_dir, child_env, log, BAIDU_TIEBA_SCRIPT_TIMEOUT_SECONDS
        )

    # Merged even after a failed run: the files hold what earlier runs collected.
    _baidu_tieba_merge_output(baidu_dir, out_dir, log)

    if script_succeeded:
        log.info("[BaiduTieba] %s completed this run.", BAIDU_TIEBA_SCRIPT)
    else:
        log.warning(
            "[BaiduTieba] %s did not complete successfully this run (see errors above) — "
            "merged whatever earlier runs already collected from %s.",
            BAIDU_TIEBA_SCRIPT, baidu_dir / "data",
        )

    log.info("Baidu Tieba completed.")
    log.info("Baidu Tieba process exiting.")


# ─────────────────────────────────────────────────────────────
# WEIBO HELPERS (Weibo/ — see the WEIBO SETTINGS note above: `python main.py` with
# cwd=Weibo/ through _WEIBO_BOOTSTRAP, posts appended to Weibo/output/output.jsonl)
# ─────────────────────────────────────────────────────────────
def _facebook_apify_token() -> str | None:
    """The Apify token the Facebook scrapers use (facebook/config/config.json -> APIFY.TOKEN),
    or None if it cannot be read. Never logged."""
    try:
        with open(FACEBOOK_DIR / "config" / "config.json", "r", encoding="utf-8-sig") as f:
            token = ((json.load(f).get("APIFY") or {}).get("TOKEN") or "").strip()
        return token or None
    except Exception:
        return None


def _weibo_env(weibo_dir: Path, log: logging.Logger) -> dict:
    """Environment for the scraper subprocess: this process's env, with every NON-EMPTY
    value from Weibo/.env on top (APIFY_API_TOKEN, MAX_PAGES, BATCH_SIZE, DAILY_BUDGET_USD,
    ...), then DB_* forced to the framework database (ingest.DB_CONFIG). The delivered
    Weibo/.env points at a local dev database (localhost/postgres) while the keywords
    (monitor_targets) and the weibo_pipeline_runs audit table live in the framework
    database, which is also where ingest.py writes weibo_posts. _WEIBO_BOOTSTRAP stops the
    project's own load_dotenv(override=True) from undoing this. Values are never logged.
    PYTHONIOENCODING: keywords and posts are Chinese."""
    child_env = dict(os.environ)
    child_env["PYTHONUNBUFFERED"] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"
    env_file = weibo_dir / ".env"
    if env_file.exists():
        try:
            from dotenv import dotenv_values
            for key, value in dotenv_values(env_file).items():
                if value not in (None, ""):
                    child_env[key] = value
            log.info("[Weibo] Loaded environment overrides from %s", env_file)
        except Exception as exc:
            log.warning("[Weibo] Could not read %s: %s", env_file, exc)
    else:
        log.warning("[Weibo] No .env at %s — APIFY_API_TOKEN must already be set in the environment.",
                    env_file)
    if not (child_env.get("APIFY_API_TOKEN") or "").strip():
        token = _facebook_apify_token()
        if token:
            child_env["APIFY_API_TOKEN"] = token
            log.info("[Weibo] APIFY_API_TOKEN is empty in Weibo/.env — using the Facebook scrapers' Apify "
                     "token (facebook/config/config.json APIFY.TOKEN).")
        else:
            log.warning("[Weibo] APIFY_API_TOKEN is empty and the Facebook Apify token could not be read "
                        "from facebook/config/config.json either.")
    try:
        import ingest  # same module _run_ingest_stage() uses
        shared = ingest.DB_CONFIG
        child_env["DB_HOST"] = str(shared["host"])
        child_env["DB_PORT"] = str(shared["port"])
        child_env["DB_NAME"] = str(shared["database"])
        child_env["DB_USER"] = str(shared["user"])
        child_env["DB_PASSWORD"] = str(shared["password"])
        log.info("[Weibo] DB_* set to the framework database %s:%s/%s (the DB settings in "
                 "Weibo/.env are ignored).", shared["host"], shared["port"], shared["database"])
    except Exception as exc:
        log.warning("[Weibo] Could not read the framework DB settings from ingest.py (%s) — "
                    "the scraper will use the DB_* from Weibo/.env / the environment.", exc)
    return child_env


def _weibo_run_script(
    weibo_dir: Path, child_env: dict, log: logging.Logger, timeout_seconds: int
) -> bool:
    """Runs Weibo/main.py (through _WEIBO_BOOTSTRAP, cwd=Weibo/). True on exit 0 — the
    scraper itself records success / partial / failure in weibo_pipeline_runs and a
    keyword that fails all its retries does not change the exit code; non-zero means it
    could not start or crashed (missing token, DB unreachable, Apify auth error, another
    instance holding output/scraper.lock). A watchdog timer kills a hung child."""
    script_path = weibo_dir / WEIBO_SCRIPT
    if not script_path.exists():
        log.error("[Weibo] %s not found at %s — skipping.", WEIBO_SCRIPT, script_path)
        return False

    log.info("=" * 55)
    log.info("[Weibo] Starting %s", WEIBO_SCRIPT)
    log.info("=" * 55)

    start = time.perf_counter()
    try:
        proc = subprocess.Popen(
            [sys.executable, "-u", "-c", _WEIBO_BOOTSTRAP],
            cwd=str(weibo_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
        )
    except Exception:
        log.exception("[Weibo] %s — failed to launch subprocess.", WEIBO_SCRIPT)
        return False

    timed_out = threading.Event()

    def _kill_on_timeout() -> None:
        timed_out.set()
        log.warning("[Weibo] %s exceeded %d min timeout — terminating.",
                    WEIBO_SCRIPT, timeout_seconds // 60)
        try:
            proc.kill()
        except Exception:
            pass

    timer = threading.Timer(timeout_seconds, _kill_on_timeout)
    timer.daemon = True
    timer.start()
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log.info("[Weibo] %s", line)
        proc.wait(timeout=30)
    except Exception:
        log.exception("[Weibo] %s — error while reading subprocess output.", WEIBO_SCRIPT)
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass
    finally:
        timer.cancel()

    elapsed = (time.perf_counter() - start) / 60
    if timed_out.is_set():
        log.error("[Weibo] %s timed out and was killed after %.1f min.", WEIBO_SCRIPT, elapsed)
        return False
    if proc.returncode == 0:
        log.info("[Weibo] %s completed in %.1f min.", WEIBO_SCRIPT, elapsed)
        return True
    log.error("[Weibo] %s exited with code %s after %.1f min — see output above.",
              WEIBO_SCRIPT, proc.returncode, elapsed)
    return False


def _weibo_fetched_at(rec: dict):
    """_fetchedAt / processedAt: ISO 8601 UTC ('...Z') set when the scraper fetched the post."""
    value = rec.get("_fetchedAt") or rec.get("processedAt")
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _weibo_merge_output(weibo_dir: Path, dest_dir: Path, log: logging.Logger) -> None:
    """Writes Weibo/output/output.jsonl (the scraper's append-only archive, one post per
    line, already deduped by weiboId) as a JSON array into output/Weibo/weibo_posts.json,
    deduped by weiboId (falling back to id, like the scraper). The file is REPLACED each
    cycle. The scraper never writes weibo_posts, so ingest.py is the only loader: the
    FIRST cycle (no destination file yet) carries the whole archive so earlier posts reach
    the table, afterwards only posts fetched within the last WEIBO_MERGE_WINDOW_DAYS days
    (the archive grows forever; weibo_posts.weibo_id is UNIQUE and ingest uses ON CONFLICT
    DO NOTHING, so re-reading a post is harmless). A row whose fetch time cannot be parsed
    is kept. A line that cannot be parsed (e.g. the last one of a run killed mid-write) is
    skipped with a warning. A failed read leaves the previous file untouched."""
    src_file = weibo_dir / WEIBO_SOURCE_RELATIVE_PATH
    dest_file = dest_dir / WEIBO_OUTPUT_FILENAME

    if not src_file.exists():
        log.info("[Weibo] No %s found at %s — nothing to merge (the scraper has not stored "
                 "a post yet: no enabled platform='weibo' keywords in monitor_targets?).",
                 WEIBO_SOURCE_RELATIVE_PATH.as_posix(), src_file)
        return

    cutoff = None
    if dest_file.exists():
        cutoff = datetime.now(timezone.utc) - timedelta(days=WEIBO_MERGE_WINDOW_DAYS)

    rows: list = []
    seen: set = set()
    total = 0
    try:
        with open(src_file, "r", encoding="utf-8-sig") as f:
            for lineno, line in enumerate(f, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError as exc:
                    log.warning("[Weibo] JSON parse error in %s line %d: %s", src_file, lineno, exc)
                    continue
                if not isinstance(rec, dict):
                    continue
                key = str(rec.get("weiboId") or rec.get("id") or "").strip()
                if not key:
                    continue  # ingest needs the post id to dedupe/insert on
                total += 1
                if key in seen:
                    continue
                seen.add(key)
                if cutoff is not None:
                    fetched = _weibo_fetched_at(rec)
                    if fetched is not None and fetched < cutoff:
                        continue
                rows.append(rec)
    except Exception as exc:
        log.error("[Weibo] Could not read %s: %s — keeping the previous %s.",
                  src_file, exc, WEIBO_OUTPUT_FILENAME)
        return

    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, default=str)
        tmp_file.replace(dest_file)
        log.info("[Weibo] merged %d posts (%s, of %d in %s) → %s",
                 len(rows),
                 "whole archive: first cycle" if cutoff is None
                 else f"fetched in the last {WEIBO_MERGE_WINDOW_DAYS} days",
                 total, src_file, dest_file)
    except Exception as exc:
        log.error("[Weibo] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass


def _weibo_worker(output_folder: str) -> None:
    log = setup_logger("weibo", LOGS_DIR / "weibo.log")
    log.info("Weibo process started (PID %s).", os.getpid())

    weibo_dir = WEIBO_DIR
    if not weibo_dir.exists():
        log.error("[Weibo] Project folder not found at %s — skipping.", weibo_dir)
        log.info("Weibo process exiting.")
        return

    missing = [str(p) for p in (weibo_dir / WEIBO_SCRIPT, weibo_dir / "src" / "main.py")
               if not p.exists()]
    if missing:
        log.error("[Weibo] Project file(s) not found: %s — skipping.", ", ".join(missing))
        log.info("Weibo process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    log.info("[Weibo] Using project folder: %s", weibo_dir)

    child_env = _weibo_env(weibo_dir, log)

    if not child_env.get("APIFY_API_TOKEN"):
        # src/main.py would only exit 1 with "Missing APIFY_API_TOKEN"; one actionable line instead.
        log.error("[Weibo] APIFY_API_TOKEN is not set (Weibo/.env or environment) — "
                  "not launching the scraper this run.")
        script_succeeded = False
    else:
        script_succeeded = _weibo_run_script(weibo_dir, child_env, log, WEIBO_SCRIPT_TIMEOUT_SECONDS)

    # Merged even after a failed run: the archive holds what earlier runs collected (and a
    # killed run's already-written lines).
    _weibo_merge_output(weibo_dir, out_dir, log)

    if script_succeeded:
        log.info("[Weibo] %s completed this run.", WEIBO_SCRIPT)
    else:
        log.warning(
            "[Weibo] %s did not complete successfully this run (see errors above) — "
            "merged whatever the archive %s already holds.",
            WEIBO_SCRIPT, weibo_dir / WEIBO_SOURCE_RELATIVE_PATH,
        )

    log.info("Weibo completed.")
    log.info("Weibo process exiting.")


# ─────────────────────────────────────────────────────────────
# CHIRPWIRE HELPERS (ChirpWire/ — see the CHIRPWIRE SETTINGS note above: `python run_once.py`
# with cwd=ChirpWire/, posts appended to ChirpWire/output/output.jsonl)
# ─────────────────────────────────────────────────────────────
def _chirpwire_env(chirpwire_dir: Path, log: logging.Logger) -> dict:
    """Environment for the collector subprocess: this process's env, with every NON-EMPTY value
    from ChirpWire/.env on top (CHIRPWIRE_COOKIE, optional), then DB_* forced to the framework
    database (ingest.DB_CONFIG). The delivered ChirpWire/.env only holds placeholders for DB_*
    (your_db_name_here, ...) while the hashtags (monitor_targets) and the chirpwire_pipeline_runs
    audit table live in the framework database, which is also where ingest.py writes
    chirpwire_posts. The collector loads its .env with load_dotenv(override=False), so what is set
    here wins. Values are never logged. PYTHONIOENCODING: hashtags and posts are Arabic/Bengali/..."""
    child_env = dict(os.environ)
    child_env["PYTHONUNBUFFERED"] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"
    env_file = chirpwire_dir / ".env"
    if env_file.exists():
        try:
            from dotenv import dotenv_values
            for key, value in dotenv_values(env_file).items():
                if value not in (None, ""):
                    child_env[key] = value
            log.info("[ChirpWire] Loaded environment overrides from %s", env_file)
        except Exception as exc:
            log.warning("[ChirpWire] Could not read %s: %s", env_file, exc)
    else:
        log.info("[ChirpWire] No .env at %s — running without a session cookie.", env_file)
    try:
        import ingest  # same module _run_ingest_stage() uses
        shared = ingest.DB_CONFIG
        child_env["DB_HOST"] = str(shared["host"])
        child_env["DB_PORT"] = str(shared["port"])
        child_env["DB_NAME"] = str(shared["database"])
        child_env["DB_USER"] = str(shared["user"])
        child_env["DB_PASSWORD"] = str(shared["password"])
        log.info("[ChirpWire] DB_* set to the framework database %s:%s/%s (the DB settings in "
                 "ChirpWire/.env are ignored).", shared["host"], shared["port"], shared["database"])
    except Exception as exc:
        log.warning("[ChirpWire] Could not read the framework DB settings from ingest.py (%s) — "
                    "the collector will use the DB_* from ChirpWire/.env / the environment.", exc)
    return child_env


def _chirpwire_count_hashtags() -> int | None:
    """Enabled platform='chirpwire' / target_type='hashtag' rows of monitor_targets that carry the
    extra.src_id the collector requires (rows without it are skipped by it), read from the
    framework database. None when that cannot be determined (DB unreachable, table missing) —
    the caller then simply launches the collector, which reports the problem itself."""
    try:
        import ingest
        conn = ingest.get_connection()
        try:
            conn.set_session(readonly=True)
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT count(*) FROM monitor_targets WHERE platform = 'chirpwire' "
                    "AND target_type = 'hashtag' AND enabled = true AND extra->>'src_id' IS NOT NULL"
                )
                return int(cur.fetchone()[0])
        finally:
            conn.close()
    except Exception:
        return None


def _chirpwire_run_script(
    chirpwire_dir: Path, child_env: dict, log: logging.Logger, timeout_seconds: int
) -> bool:
    """Runs `python -u run_once.py` with cwd=ChirpWire/. True on exit 0 (every hashtag processed,
    or another instance already holds logs/run_once.lock); the collector itself records
    success / partial_success / failed in chirpwire_pipeline_runs and exits 1 for anything but
    success. A watchdog timer kills a hung child (a killed run loses only its summary row: each
    hashtag's posts are appended as soon as that hashtag is done)."""
    script_path = chirpwire_dir / CHIRPWIRE_SCRIPT
    if not script_path.exists():
        log.error("[ChirpWire] %s not found at %s — skipping.", CHIRPWIRE_SCRIPT, script_path)
        return False

    log.info("=" * 55)
    log.info("[ChirpWire] Starting %s", CHIRPWIRE_SCRIPT)
    log.info("=" * 55)

    start = time.perf_counter()
    try:
        proc = subprocess.Popen(
            [sys.executable, "-u", CHIRPWIRE_SCRIPT],
            cwd=str(chirpwire_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
        )
    except Exception:
        log.exception("[ChirpWire] %s — failed to launch subprocess.", CHIRPWIRE_SCRIPT)
        return False

    timed_out = threading.Event()

    def _kill_on_timeout() -> None:
        timed_out.set()
        log.warning("[ChirpWire] %s exceeded %d min timeout — terminating.",
                    CHIRPWIRE_SCRIPT, timeout_seconds // 60)
        try:
            proc.kill()
        except Exception:
            pass

    timer = threading.Timer(timeout_seconds, _kill_on_timeout)
    timer.daemon = True
    timer.start()
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log.info("[ChirpWire] %s", line)
        proc.wait(timeout=30)
    except Exception:
        log.exception("[ChirpWire] %s — error while reading subprocess output.", CHIRPWIRE_SCRIPT)
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass
    finally:
        timer.cancel()

    elapsed = (time.perf_counter() - start) / 60
    if timed_out.is_set():
        log.error("[ChirpWire] %s timed out and was killed after %.1f min.", CHIRPWIRE_SCRIPT, elapsed)
        return False
    if proc.returncode == 0:
        log.info("[ChirpWire] %s completed in %.1f min.", CHIRPWIRE_SCRIPT, elapsed)
        return True
    log.error("[ChirpWire] %s exited with code %s after %.1f min — see output above "
              "(1 also means some hashtags failed after retries: the posts of the others are kept).",
              CHIRPWIRE_SCRIPT, proc.returncode, elapsed)
    return False


def _chirpwire_merge_output(chirpwire_dir: Path, dest_dir: Path, log: logging.Logger) -> None:
    """Writes ChirpWire/output/output.jsonl (the collector's append-only archive: one line per
    (post_id, hashtag_queried), a post matching two tracked hashtags has two lines) as a JSON
    array into output/ChirpWire/chirpwire_posts.json with ONE record per post_id — the earliest
    line of a post wins, i.e. the hashtag that found it first, exactly what chirpwire_posts'
    UNIQUE post_id + ON CONFLICT DO NOTHING keeps. The file is REPLACED each cycle. The collector
    never writes chirpwire_posts, so ingest.py is the only loader: the FIRST cycle (no destination
    file yet) carries the whole archive so earlier posts reach the table, afterwards only posts
    whose first fetch is within the last CHIRPWIRE_MERGE_WINDOW_DAYS days (the archive grows
    forever and every record holds its raw_html; re-reading a post is harmless). A record whose
    fetched_at cannot be parsed is kept. A line that cannot be parsed (e.g. the last one of a
    run killed mid-write) is skipped with a warning. A failed read leaves the previous file
    untouched."""
    src_file = chirpwire_dir / CHIRPWIRE_SOURCE_RELATIVE_PATH
    dest_file = dest_dir / CHIRPWIRE_OUTPUT_FILENAME

    if not src_file.exists():
        log.info("[ChirpWire] No %s found at %s — nothing to merge (the collector has not stored "
                 "a post yet: no enabled platform='chirpwire' hashtags in monitor_targets?).",
                 CHIRPWIRE_SOURCE_RELATIVE_PATH.as_posix(), src_file)
        return

    cutoff = None
    if dest_file.exists():
        cutoff = datetime.now(timezone.utc) - timedelta(days=CHIRPWIRE_MERGE_WINDOW_DAYS)

    rows: list = []
    seen: set = set()
    total = 0
    try:
        with open(src_file, "r", encoding="utf-8-sig") as f:
            for lineno, line in enumerate(f, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError as exc:
                    log.warning("[ChirpWire] JSON parse error in %s line %d: %s", src_file, lineno, exc)
                    continue
                if not isinstance(rec, dict):
                    continue
                key = str(rec.get("post_id") or "").strip()
                if not key:
                    continue  # ingest needs the post id to dedupe/insert on
                total += 1
                if key in seen:
                    continue
                seen.add(key)
                if cutoff is not None:
                    try:
                        fetched = datetime.fromisoformat(str(rec.get("fetched_at")).replace("Z", "+00:00"))
                        if fetched.tzinfo is None:
                            fetched = fetched.replace(tzinfo=timezone.utc)
                    except ValueError:
                        fetched = None
                    if fetched is not None and fetched < cutoff:
                        continue
                rows.append(rec)
    except Exception as exc:
        log.error("[ChirpWire] Could not read %s: %s — keeping the previous %s.",
                  src_file, exc, CHIRPWIRE_OUTPUT_FILENAME)
        return

    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, default=str)
        tmp_file.replace(dest_file)
        log.info("[ChirpWire] merged %d posts (%s, of %d lines / %d unique post ids in %s) → %s",
                 len(rows),
                 "whole archive: first cycle" if cutoff is None
                 else f"first fetched in the last {CHIRPWIRE_MERGE_WINDOW_DAYS} days",
                 total, len(seen), src_file, dest_file)
    except Exception as exc:
        log.error("[ChirpWire] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass


def _chirpwire_worker(output_folder: str) -> None:
    log = setup_logger("chirpwire", LOGS_DIR / "chirpwire.log")
    log.info("ChirpWire process started (PID %s).", os.getpid())

    chirpwire_dir = CHIRPWIRE_DIR
    if not chirpwire_dir.exists():
        log.error("[ChirpWire] Project folder not found at %s — skipping.", chirpwire_dir)
        log.info("ChirpWire process exiting.")
        return

    missing = [str(p) for p in (chirpwire_dir / CHIRPWIRE_SCRIPT,
                                chirpwire_dir / "chirpwire_collector" / "collector.py")
               if not p.exists()]
    if missing:
        log.error("[ChirpWire] Project file(s) not found: %s — skipping.", ", ".join(missing))
        log.info("ChirpWire process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    log.info("[ChirpWire] Using project folder: %s", chirpwire_dir)

    child_env = _chirpwire_env(chirpwire_dir, log)

    hashtag_count = _chirpwire_count_hashtags()
    if hashtag_count == 0:
        # run_once.py would only record a 'failed' run ("No hashtags configured") and exit 1,
        # every hour; one actionable line instead.
        log.error(
            "[ChirpWire] No enabled platform='chirpwire' / target_type='hashtag' rows (with "
            "extra.src_id) in monitor_targets — not launching the collector this run. Import the "
            "project's hashtags once with ChirpWire/scripts/migrate_hashtags_to_db.py."
        )
        script_succeeded = False
    else:
        if hashtag_count is not None:
            log.info("[ChirpWire] %d enabled hashtag(s) in monitor_targets.", hashtag_count)
        script_succeeded = _chirpwire_run_script(
            chirpwire_dir, child_env, log, CHIRPWIRE_SCRIPT_TIMEOUT_SECONDS
        )

    # Merged even after a failed run: the archive holds what earlier runs collected (and every
    # hashtag finished before a failure / kill).
    _chirpwire_merge_output(chirpwire_dir, out_dir, log)

    if script_succeeded:
        log.info("[ChirpWire] %s completed this run.", CHIRPWIRE_SCRIPT)
    else:
        log.warning(
            "[ChirpWire] %s did not complete successfully this run (see above) — merged whatever "
            "the archive %s already holds.",
            CHIRPWIRE_SCRIPT, chirpwire_dir / CHIRPWIRE_SOURCE_RELATIVE_PATH,
        )

    log.info("ChirpWire completed.")
    log.info("ChirpWire process exiting.")


# ─────────────────────────────────────────────────────────────
# KASHMIRFIGHT HELPERS (kashmirfight/ — see the KASHMIRFIGHT SETTINGS note above: nothing is
# launched, the operator's copy of all_data.json is folded into output/kashmirfight/)
# ─────────────────────────────────────────────────────────────
def _kashmirfight_load_source(src: Path, log: logging.Logger) -> list | None:
    """Reads the collector's all_data.json. None (after logging why) when it cannot be used —
    missing, unreadable, half-copied (invalid JSON) or not a list — so the caller leaves the
    previous output untouched instead of replacing it with nothing."""
    if not src.exists():
        log.error("[KashmirFight] %s not found — copy the Windows collector's all_data.json into %s. "
                  "Keeping the previous output.", src, src.parent)
        return None
    try:
        with open(src, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except Exception as exc:
        log.error("[KashmirFight] Could not read %s: %s — it may be half-copied; keeping the previous output.",
                  src, exc)
        return None
    if not isinstance(data, list):
        log.error("[KashmirFight] %s is not a JSON list (got %s) — keeping the previous output.",
                  src, type(data).__name__)
        return None
    return data


def _kashmirfight_merge_output(records: list, dest_dir: Path, log: logging.Logger) -> int | None:
    """Writes ONE record per dedupe_key (a later occurrence replaces an earlier one: the collector
    completes older records' null fields on a later run) into output/kashmirfight/
    kashmirfight_posts.json, REPLACING the previous file atomically. Records that are not objects
    or carry no dedupe_key cannot be de-duplicated or inserted (ingest keys on it) and are
    skipped. Returns the number of records written, None if the file could not be saved."""
    by_key: dict = {}
    skipped = 0
    for rec in records:
        key = str((rec or {}).get("dedupe_key") or "").strip() if isinstance(rec, dict) else ""
        if not key:
            skipped += 1
            continue
        by_key[key] = rec  # dict keeps the first-seen position, the later record's content
    rows = list(by_key.values())

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / KASHMIRFIGHT_OUTPUT_FILENAME
    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, default=str)
        tmp_file.replace(dest_file)
    except Exception as exc:
        log.error("[KashmirFight] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass
        return None
    log.info("[KashmirFight] wrote %d message(s) (of %d in the source; %d duplicate(s), %d without a "
             "dedupe_key) → %s", len(rows), len(records), len(records) - len(rows) - skipped, skipped, dest_file)
    return len(rows)


def _kashmirfight_report_freshness(src: Path, records: list, log: logging.Logger) -> None:
    """Logs how old the copied all_data.json and its newest message are, and warns when the file
    is older than KASHMIRFIGHT_STALE_WARN_DAYS (the Windows collector has not been run/copied)."""
    newest = None
    for rec in records:
        ts = rec.get("timestamp") if isinstance(rec, dict) else None
        if isinstance(ts, str) and (newest is None or ts > newest):
            newest = ts  # ISO strings: lexical order == chronological order
    try:
        age_days = (time.time() - src.stat().st_mtime) / 86400
    except OSError:
        return
    log.info("[KashmirFight] %s was last updated %.1f day(s) ago; newest message: %s.",
             src.name, age_days, newest or "unknown")
    if age_days > KASHMIRFIGHT_STALE_WARN_DAYS:
        log.warning("[KashmirFight] %s is %.0f day(s) old (> %d) — the Windows collector (kashmirfight/src/main.py) "
                    "has not been run and copied here recently, so no new messages are arriving.",
                    src.name, age_days, KASHMIRFIGHT_STALE_WARN_DAYS)


def _kashmirfight_worker(output_folder: str) -> None:
    log = setup_logger("kashmirfight", LOGS_DIR / "kashmirfight.log")
    log.info("KashmirFight process started (PID %s).", os.getpid())

    kf_dir = KASHMIRFIGHT_DIR
    if not kf_dir.exists():
        log.error("[KashmirFight] Project folder not found at %s — skipping.", kf_dir)
        log.info("KashmirFight process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)
    log.info("[KashmirFight] Using project folder: %s (data-drop: the collector is Windows-only and is "
             "not launched here).", kf_dir)

    src = kf_dir / KASHMIRFIGHT_SOURCE_FILENAME
    records = _kashmirfight_load_source(src, log)
    if records is None:
        log.warning("[KashmirFight] Nothing merged this run (see the error above).")
    else:
        _kashmirfight_report_freshness(src, records, log)
        _kashmirfight_merge_output(records, out_dir, log)

    log.info("KashmirFight completed.")
    log.info("KashmirFight process exiting.")


# ─────────────────────────────────────────────────────────────
# ROCKET.CHAT HELPERS (RocketChat/ — see the ROCKET.CHAT SETTINGS note above:
# `python rocketchat_data.py --hours 24`, its per-run data file flattened for ingest.py)
# ─────────────────────────────────────────────────────────────
# Per-page ("  Retrieved 300 messages so far...") and per-image ("Image: x.jpg -> NO_URL") progress lines
# are ~500 per run; "Collecting: <channel>", "Messages collected: N", errors and the final
# "Collection complete." are kept.
_ROCKETCHAT_NOISE_RE = re.compile(r"^\s+Retrieved \d+ messages so far|^Image: ")


def _rocketchat_env(rc_dir: Path, log: logging.Logger) -> tuple[dict, bool]:
    """(child_env, have_credentials). The child gets this process's environment with every
    NON-EMPTY value of the project's own .env on top. The collector accepts ROCKET_CHAT_BASE_URL |
    ROCKET_CHAT_URL | ROCKET_URL, ROCKET_CHAT_AUTH_TOKEN | ROCKET_AUTH_TOKEN and ROCKET_CHAT_USER_ID |
    ROCKET_USER_ID; they are normalised here onto the ROCKET_* names (used for workspace_url and the
    credentials check). A placeholder URL is ignored. .env.example itself is never read."""
    child_env = dict(os.environ)
    child_env["PYTHONUNBUFFERED"] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"
    env_file = rc_dir / ".env"
    if env_file.exists():
        try:
            from dotenv import dotenv_values
            for key, value in dotenv_values(env_file).items():
                if value not in (None, ""):
                    child_env[key] = value
            log.info("[RocketChat] Loaded environment overrides from %s", env_file)
        except Exception as exc:
            log.warning("[RocketChat] Could not read %s: %s", env_file, exc)
    for wanted, aliases in (
        ("ROCKET_URL", ("ROCKET_CHAT_URL", "ROCKET_CHAT_BASE_URL")),  # collector reads these too
        ("ROCKET_USER_ID", ("ROCKET_CHAT_USER_ID",)),
        ("ROCKET_AUTH_TOKEN", ("ROCKET_CHAT_AUTH_TOKEN",)),
    ):
        if not child_env.get(wanted):
            for alias in aliases:
                if child_env.get(alias):
                    child_env[wanted] = child_env[alias]
                    break
    url = (child_env.get("ROCKET_URL") or "").strip()
    if url and re.search(r"\.example\b|//your-", url, re.I):
        log.warning("[RocketChat] ROCKET_URL %r is a placeholder from .env.example — ignored (the scraper "
                    "falls back to %s).", url, ROCKETCHAT_DEFAULT_URL)
        child_env.pop("ROCKET_URL", None)
    have = bool(child_env.get("ROCKET_AUTH_TOKEN") and child_env.get("ROCKET_USER_ID"))
    return child_env, have


def _rocketchat_kill_tree(proc: "subprocess.Popen", log: logging.Logger) -> None:
    """SIGKILL the scraper's whole process group (it was started with start_new_session=True,
    so its pid is also the group id)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=15)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass  # nothing left in the group
    except Exception:
        log.warning("[RocketChat] Could not kill the process group of PID %s — killing the "
                    "top-level process only.", proc.pid)
        try:
            proc.kill()
        except Exception:
            pass


def _rocketchat_run_script(rc_dir: Path, child_env: dict, log: logging.Logger, timeout_seconds: int) -> bool:
    """Runs `python -u rocketchat_data.py --hours N` with cwd=RocketChat/ (it reads config/config.json
    and writes its files under output/ relative to the folder). True on exit 0; exit 1 (collection
    failed / some channels failed to save), 2 (database unavailable) and 130 are failures. A watchdog
    timer kills the whole process group at the timeout."""
    script_path = rc_dir / ROCKETCHAT_SCRIPT
    if not script_path.exists():
        log.error("[RocketChat] %s not found at %s — skipping.", ROCKETCHAT_SCRIPT, script_path)
        return False

    log.info("=" * 55)
    log.info("[RocketChat] Starting %s --hours %d", ROCKETCHAT_SCRIPT, ROCKETCHAT_WINDOW_HOURS)
    log.info("=" * 55)
    start = time.perf_counter()
    try:
        proc = subprocess.Popen(
            [sys.executable, "-u", ROCKETCHAT_SCRIPT, "--hours", str(ROCKETCHAT_WINDOW_HOURS)],
            cwd=str(rc_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
            start_new_session=(os.name != "nt"),
        )
    except Exception:
        log.exception("[RocketChat] %s — failed to launch subprocess.", ROCKETCHAT_SCRIPT)
        return False

    timed_out = threading.Event()

    def _kill_on_timeout() -> None:
        timed_out.set()
        log.warning("[RocketChat] %s exceeded %d min timeout — terminating.",
                    ROCKETCHAT_SCRIPT, timeout_seconds // 60)
        _rocketchat_kill_tree(proc, log)

    timer = threading.Timer(timeout_seconds, _kill_on_timeout)
    timer.daemon = True
    timer.start()
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line and not _ROCKETCHAT_NOISE_RE.search(line):
                log.info("[RocketChat] %s", line)
        proc.wait(timeout=30)
    except Exception:
        log.exception("[RocketChat] %s — error while reading subprocess output.", ROCKETCHAT_SCRIPT)
        _rocketchat_kill_tree(proc, log)
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
    finally:
        timer.cancel()
        _rocketchat_kill_tree(proc, log)  # sweep anything left in its group

    elapsed = (time.perf_counter() - start) / 60
    if timed_out.is_set():
        log.error("[RocketChat] %s timed out and was killed after %.1f min.", ROCKETCHAT_SCRIPT, elapsed)
        return False
    if proc.returncode == 0:
        log.info("[RocketChat] %s completed in %.1f min.", ROCKETCHAT_SCRIPT, elapsed)
        return True
    log.error("[RocketChat] %s exited with code %s after %.1f min — see output above.",
              ROCKETCHAT_SCRIPT, proc.returncode, elapsed)
    return False


def _rocketchat_load_source(src: Path, log: logging.Logger) -> dict | None:
    """The collector's data file ({'collected_at': ..., 'channels': [...]}) or None, after logging
    why it cannot be used (missing / unreadable / not the expected shape)."""
    if not src.exists():
        log.warning("[RocketChat] %s not found.", src)
        return None
    try:
        with open(src, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except Exception as exc:
        log.error("[RocketChat] Could not read %s: %s", src, exc)
        return None
    if not isinstance(data, dict) or not isinstance(data.get("channels"), list):
        log.error("[RocketChat] %s has no 'channels' list — unexpected format.", src)
        return None
    return data


def _rocketchat_data_age_hours(data: dict | None, src: Path) -> float | None:
    """Hours since the data file was collected: its own collected_at, else the file time."""
    stamp = (data or {}).get("collected_at")
    if isinstance(stamp, str):
        try:
            dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - dt).total_seconds() / 3600
        except ValueError:
            pass
    try:
        return (time.time() - src.stat().st_mtime) / 3600
    except OSError:
        return None


def _rocketchat_merge_output(data: dict, dest_dir: Path, workspace_url: str, log: logging.Logger) -> int | None:
    """Flattens channels -> messages into ONE record per message_id (the message plus
    channel_name, workspace_url and collected_at) and ACCUMULATES it into output/
    RocketChat/rocketchat_messages.json, replacing the file atomically:
    records already in the previous file are kept (a failed / partial run can never shrink it),
    fresher data for the same message wins (attachment download status), and a message keeps the
    collected_at of its first sighting. Returns the number of records written, None if the file
    could not be saved."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / ROCKETCHAT_OUTPUT_FILENAME

    by_id: dict = {}
    if dest_file.exists():
        try:
            with open(dest_file, "r", encoding="utf-8-sig") as f:
                previous = json.load(f)
            for rec in previous if isinstance(previous, list) else []:
                if isinstance(rec, dict) and rec.get("message_id"):
                    by_id[str(rec["message_id"])] = rec
        except Exception as exc:
            log.warning("[RocketChat] Could not read the previous %s (%s) — rebuilding it from the data file.",
                        dest_file, exc)
    carried = len(by_id)

    collected_at = data.get("collected_at")
    new = skipped = 0
    for channel in data.get("channels") or []:
        if not isinstance(channel, dict):
            continue
        for msg in channel.get("messages") or []:
            if not isinstance(msg, dict) or not msg.get("message_id"):
                skipped += 1
                continue
            mid = str(msg["message_id"])
            rec = dict(msg)
            rec["channel_name"] = channel.get("channel_name")
            rec.setdefault("channel_id", channel.get("channel_id"))
            rec["workspace_url"] = workspace_url
            if mid in by_id:
                rec["collected_at"] = by_id[mid].get("collected_at") or collected_at
            else:
                rec["collected_at"] = collected_at
                new += 1
            by_id[mid] = rec

    rows = list(by_id.values())
    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, default=str)
        tmp_file.replace(dest_file)
    except Exception as exc:
        log.error("[RocketChat] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass
        return None
    log.info("[RocketChat] wrote %d message(s) (%d new, %d carried over from the previous file, %d without a "
             "message_id skipped) → %s", len(rows), new, carried, skipped, dest_file)
    return len(rows)


def _rocketchat_worker(output_folder: str) -> None:
    log = setup_logger("rocketchat", LOGS_DIR / "rocketchat.log")
    log.info("Rocket.Chat process started (PID %s).", os.getpid())

    rc_dir = ROCKETCHAT_DIR
    if not rc_dir.exists():
        log.error("[RocketChat] Project folder not found at %s — skipping.", rc_dir)
        log.info("Rocket.Chat process exiting.")
        return
    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)
    log.info("[RocketChat] Using project folder: %s", rc_dir)

    src = rc_dir / ROCKETCHAT_SOURCE_FILENAME
    child_env, have_credentials = _rocketchat_env(rc_dir, log)
    workspace_url = (child_env.get("ROCKET_URL") or ROCKETCHAT_DEFAULT_URL).strip().rstrip("/")

    try:
        src_mtime_before = src.stat().st_mtime
    except OSError:
        src_mtime_before = None

    ran_ok = False
    if not have_credentials:
        log.error(
            "[RocketChat] ROCKET_CHAT_AUTH_TOKEN / ROCKET_CHAT_USER_ID are not set (create %s with the "
            "workspace URL, user id and token) — the collector is NOT launched; merging the existing "
            "%s only.", rc_dir / ".env", ROCKETCHAT_SOURCE_FILENAME,
        )
    else:
        ran_ok = _rocketchat_run_script(rc_dir, child_env, log, ROCKETCHAT_SCRIPT_TIMEOUT_SECONDS)
        if ran_ok:
            log.info("[RocketChat] %s completed this run.", ROCKETCHAT_SCRIPT)
        else:
            log.error("[RocketChat] %s did not complete successfully this run (see errors above).",
                      ROCKETCHAT_SCRIPT)

    data = _rocketchat_load_source(src, log)
    try:
        refreshed = src_mtime_before is None or src.stat().st_mtime > src_mtime_before
    except OSError:
        refreshed = False
    if data is not None and have_credentials and not refreshed:
        # The collector exited before writing its data file: re-merging last run's file would only
        # repeat it, so leave the accumulated output alone.
        log.warning("[RocketChat] %s was not refreshed by this run — nothing new to merge.", src.name)
        data = None
    elif data is not None and ran_ok and data.get("successful_channels") == 0:
        log.error(
            "[RocketChat] The run reached 0 of %s channels — wrong ROCKET_CHAT_AUTH_TOKEN / "
            "ROCKET_CHAT_USER_ID, workspace %s unreachable, or access denied? See "
            "other_channels_test_report.json in %s/output. The accumulated output is kept as it is.",
            data.get("channels_tested"), workspace_url, rc_dir,
        )

    if data is not None:
        _rocketchat_merge_output(data, out_dir, workspace_url, log)
    else:
        log.warning("[RocketChat] Nothing merged this run — the previous output file (if any) is unchanged.")

    log.info("Rocket.Chat completed.")
    log.info("Rocket.Chat process exiting.")


# ─────────────────────────────────────────────────────────────
# DISCORD HELPERS (discord_scraper/ — see the DISCORD SETTINGS note above: `python scrape.py`
# with cwd=<project folder>; one output/YYYY-MM/run_<ts>.json per run inside the project)
# ─────────────────────────────────────────────────────────────
_DISCORD_IST = timezone(timedelta(hours=5, minutes=30))


def _discord_locate_dir(log: logging.Logger) -> Path | None:
    for candidate in DISCORD_DIR_CANDIDATES:
        if (candidate / DISCORD_SCRIPT).exists():
            return candidate
    log.error("[Discord] %s not found in any of: %s — skipping.", DISCORD_SCRIPT,
              ", ".join(str(c) for c in DISCORD_DIR_CANDIDATES))
    return None


def _discord_profile_dir(discord_dir: Path) -> Path:
    """The persistent Chromium profile scrape.py and login.py share: ROOT / config.json's
    profile_dir (default data/browser_profile) — resolved exactly like scrape.py's launch(). The
    delivered config says "C:/discord_profile" (Windows): on this server that is the RELATIVE path
    <project>/C:/discord_profile, which is where login.py has to save the session as well."""
    profile_dir = "data/browser_profile"
    try:
        cfg = json.loads((discord_dir / "config" / "config.json").read_text(encoding="utf-8"))
        profile_dir = str(cfg.get("profile_dir") or profile_dir)
    except Exception:
        pass
    return discord_dir / profile_dir


def _discord_sweep_profile_chrome(profile_dir: Path, log: logging.Logger) -> None:
    """SIGKILLs any Chromium still holding profile_dir (a killed Playwright run can leave it
    behind, and the NEXT launch would then fail on the profile lock). Matches processes by the
    profile path in their own command line only — never unrelated Chrome windows."""
    try:
        lines = subprocess.run(["ps", "-eo", "pid,args"], capture_output=True, text=True,
                               timeout=15).stdout.splitlines()[1:]
    except Exception:
        log.exception("[Discord] Could not list processes to look for a lingering Chromium on %s.", profile_dir)
        return
    profile_str = str(profile_dir.resolve())
    killed = []
    for line in lines:
        parts = line.strip().split(None, 1)
        if len(parts) < 2 or profile_str not in parts[1] or "chrom" not in parts[1].lower():
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        if pid == os.getpid():
            continue
        try:
            os.kill(pid, signal.SIGKILL)
            killed.append(pid)
        except ProcessLookupError:
            pass
        except Exception:
            log.warning("[Discord] Failed to kill lingering Chromium PID %d.", pid)
    if killed:
        log.warning("[Discord] Killed %d lingering Chromium process(es) holding %s: PID(s) %s.",
                    len(killed), profile_dir, killed)


# Lines of scrape.py's stdout worth copying into logs/discord.log (it logs every channel; the full
# detail is in the project's own logs/YYYY-MM.log).
_DISCORD_LOG_MARKERS = (" WARNING ", " ERROR ", "run start", "run done", "servers to scrape",
                        "Not logged in", "Traceback", "Error", "launching chromium")


def _discord_run_script(discord_dir: Path, child_env: dict, log: logging.Logger,
                        timeout_seconds: int) -> dict:
    """Runs `python -u scrape.py` (cwd=<project>, own session/process group). scrape.py writes its
    run file only when the run ENDS (also after a Ctrl+C / SIGINT), so on the timeout it is sent
    SIGINT first and given DISCORD_GRACEFUL_STOP_SECONDS to write what it already matched, then the
    whole process group (Playwright + Chromium) is SIGKILLed. Returns {ok, exit_code, timed_out,
    tail}; ok = exit 0 (a "Not logged in" exit is 1)."""
    log.info("=" * 55)
    log.info("[Discord] Starting %s", DISCORD_SCRIPT)
    log.info("=" * 55)
    start = time.perf_counter()
    try:
        proc = subprocess.Popen(
            [sys.executable, "-u", DISCORD_SCRIPT], cwd=str(discord_dir),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace", bufsize=1, env=child_env, start_new_session=True,
        )
    except Exception:
        log.exception("[Discord] %s — failed to launch subprocess.", DISCORD_SCRIPT)
        return {"ok": False, "exit_code": None, "timed_out": False, "tail": ["could not launch scrape.py"]}

    timed_out = threading.Event()

    def _stop_on_timeout() -> None:
        timed_out.set()
        log.warning("[Discord] %s exceeded %d min — asking it to stop (SIGINT) so it still writes "
                    "the run file.", DISCORD_SCRIPT, timeout_seconds // 60)
        try:
            os.killpg(proc.pid, signal.SIGINT)
        except Exception:
            pass
        for _ in range(DISCORD_GRACEFUL_STOP_SECONDS):
            if proc.poll() is not None:
                return
            time.sleep(1)
        log.error("[Discord] %s did not stop within %d s — killing it.", DISCORD_SCRIPT,
                  DISCORD_GRACEFUL_STOP_SECONDS)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            pass

    timer = threading.Timer(timeout_seconds, _stop_on_timeout)
    timer.daemon = True
    timer.start()
    tail: list = []
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            tail.append(line)
            del tail[:-15]
            if any(marker in line for marker in _DISCORD_LOG_MARKERS):
                log.info("[Discord] %s", line)
        proc.wait(timeout=30)
    except Exception:
        log.exception("[Discord] %s — error while reading subprocess output.", DISCORD_SCRIPT)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
        except Exception:
            pass
    finally:
        timer.cancel()
        try:  # the group may still hold orphans (Chromium) even after scrape.py itself is gone
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            pass

    elapsed = (time.perf_counter() - start) / 60
    if timed_out.is_set():
        log.error("[Discord] %s stopped by the %d-min timeout after %.1f min.", DISCORD_SCRIPT,
                  timeout_seconds // 60, elapsed)
    elif proc.returncode == 0:
        log.info("[Discord] %s completed in %.1f min.", DISCORD_SCRIPT, elapsed)
    else:
        log.error("[Discord] %s exited with code %s after %.1f min — see above.", DISCORD_SCRIPT,
                  proc.returncode, elapsed)
    return {"ok": proc.returncode == 0 and not timed_out.is_set(), "exit_code": proc.returncode,
            "timed_out": timed_out.is_set(), "tail": tail}


def _discord_run_files(discord_dir: Path) -> list:
    """The project's run files, oldest first (run_<YYYYmmdd_HHMMSS>.json sorts chronologically)."""
    return sorted((discord_dir / "output").glob("*/run_*.json"), key=lambda p: p.name)


def _discord_read_run(path: Path, log: logging.Logger) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else None
    except Exception as exc:
        log.warning("[Discord] Could not read run file %s: %s — skipped.", path, exc)
        return None


def _discord_merge_output(discord_dir: Path, dest_dir: Path, log: logging.Logger) -> None:
    """Folds the project's run files (<project>/output/YYYY-MM/run_<ts>.json: meta + records, one
    record per matched Discord message) into output/discord_scraper/discord_posts.json as a JSON
    array with ONE record per message_id — the earliest run that found a message wins, exactly what
    discord_posts' UNIQUE message_id + ON CONFLICT DO NOTHING keeps — and stamps every record with
    collected_at = its run's meta.generated_at (UTC; ingest.py turns it into collected_time). The
    file is REPLACED each cycle. The scraper never writes the database, so ingest.py is the only
    loader: the FIRST cycle (no destination file yet) carries every run file, afterwards only runs
    generated within the last DISCORD_MERGE_WINDOW_DAYS days (re-reading a message is harmless).
    A run file that cannot be read is skipped with a warning; an empty result still replaces the
    file (nothing new to load)."""
    dest_file = dest_dir / DISCORD_OUTPUT_FILENAME
    cutoff = None
    if dest_file.exists():
        cutoff = datetime.now(timezone.utc) - timedelta(days=DISCORD_MERGE_WINDOW_DAYS)

    rows: list = []
    seen: set = set()
    files = _discord_run_files(discord_dir)
    used = 0
    total = 0
    for path in files:
        data = _discord_read_run(path, log)
        if data is None:
            continue
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        generated = meta.get("generated_at")
        if cutoff is not None and generated:
            try:
                gen = datetime.fromisoformat(str(generated).replace("Z", "+00:00"))
                if gen.tzinfo is None:
                    gen = gen.replace(tzinfo=timezone.utc)
                if gen < cutoff:
                    continue
            except ValueError:
                pass
        used += 1
        for rec in data.get("records") or []:
            if not isinstance(rec, dict):
                continue
            key = str(rec.get("message_id") or "").strip()
            if not key:
                continue  # ingest needs the message id to dedupe/insert on
            total += 1
            if key in seen:
                continue
            seen.add(key)
            rec = dict(rec)
            rec.setdefault("collected_at", generated)
            rows.append(rec)

    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, default=str)
        tmp_file.replace(dest_file)
        log.info("[Discord] merged %d message(s) (%s: %d of %d run file(s), %d record(s) incl. repeats) → %s",
                 len(rows),
                 "whole archive: first cycle" if cutoff is None
                 else f"runs of the last {DISCORD_MERGE_WINDOW_DAYS} days",
                 used, len(files), total, dest_file)
    except Exception as exc:
        log.error("[Discord] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass


def _discord_count_stored(message_ids: list) -> int | None:
    """How many of these message ids discord_posts already holds (so the run row can report
    duplicates). None when the database cannot be read."""
    if not message_ids:
        return 0
    try:
        import ingest
        conn = ingest.get_connection()
        try:
            conn.set_session(readonly=True)
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM discord_posts WHERE message_id = ANY(%s)",
                            (list(message_ids),))
                return int(cur.fetchone()[0])
        finally:
            conn.close()
    except Exception:
        return None


def _discord_record_run(started: datetime, finished: datetime, status: str, *, items_loaded: int = 0,
                        items_processed: int = 0, rows_collected: int = 0, duplicates: int = 0,
                        warnings: int = 0, errors: int = 0, warning_summary: str | None = None,
                        error_summary: str | None = None, status_message: str = "",
                        stats: dict | None = None, log: logging.Logger) -> None:
    """One discord_pipeline_run row per cycle (the scraper itself never writes the database), for
    the dashboard's Overview / Pipelines / Statistics pages. started/finished are timezone-aware;
    stored as naive IST wall-clock like the earlier Discord scraper's rows (the backend reads
    discord_pipeline_run times as IST). Failure to write is logged and ignored."""
    try:
        from psycopg2.extras import Json
        import ingest
        to_ist = lambda d: d.astimezone(_DISCORD_IST).replace(tzinfo=None)
        conn = ingest.get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO discord_pipeline_run (pipeline_name, item_type, status, started_at, "
                    "finished_at, duration_seconds, items_loaded, items_processed, rows_collected, "
                    "rows_inserted, duplicates_skipped, rows_filtered, api_limit_hit, warnings, "
                    "warning_summary, errors, error_summary, status_message, stats_json) "
                    "VALUES (%s,'SERVER',%s,%s,%s,%s,%s,%s,%s,%s,%s,0,false,%s,%s,%s,%s,%s,%s)",
                    (DISCORD_PIPELINE_NAME, status, to_ist(started), to_ist(finished),
                     round((finished - started).total_seconds(), 3), items_loaded, items_processed,
                     rows_collected, max(0, rows_collected - duplicates), duplicates, warnings,
                     warning_summary, errors, error_summary, status_message,
                     Json(stats or {}, dumps=lambda o: json.dumps(o, ensure_ascii=False, default=str))),
                )
            conn.commit()
        finally:
            conn.close()
        log.info("[Discord] Recorded discord_pipeline_run: %s — %s", status, status_message)
    except Exception as exc:
        log.warning("[Discord] Could not record the discord_pipeline_run row: %s", exc)


def _discord_worker(output_folder: str) -> None:
    log = setup_logger("discord", LOGS_DIR / "discord.log")
    log.info("Discord process started (PID %s).", os.getpid())

    discord_dir = _discord_locate_dir(log)
    if discord_dir is None:
        log.info("Discord process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)
    log.info("[Discord] Using project folder: %s", discord_dir)

    child_env = dict(os.environ)
    child_env["PYTHONUNBUFFERED"] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"

    profile = _discord_profile_dir(discord_dir)
    started = datetime.now(timezone.utc)
    runs_before = set(_discord_run_files(discord_dir))  # to tell THIS launch's run file apart

    if not profile.exists():
        # scrape.py would open a brand-new, logged-out Chromium profile, wait 60 s for the server
        # list and exit "Not logged in" — one actionable line (and run row) instead, every cycle.
        msg = (f"No browser profile at {profile} — log in to Discord once on this server "
               f"(cd {discord_dir} && python login.py, with a display) so the session is saved there.")
        log.error("[Discord] %s", msg)
        _discord_record_run(started, datetime.now(timezone.utc), "FAILED", errors=1,
                            error_summary=msg[:500], status_message="not logged in: no browser profile",
                            stats={"ended": "not_logged_in"}, log=log)
        script = {"ok": False}
    else:
        _discord_sweep_profile_chrome(profile, log)
        script = _discord_run_script(discord_dir, child_env, log, DISCORD_SCRIPT_TIMEOUT_SECONDS)
        _discord_sweep_profile_chrome(profile, log)
        finished = datetime.now(timezone.utc)

        # This launch's run file = the one that did not exist before it (scrape.py writes it at the
        # end of the run, also after SIGINT).
        run_data = None
        for path in reversed(_discord_run_files(discord_dir)):
            if path not in runs_before:
                run_data = _discord_read_run(path, log)
                break
        if run_data is None:
            reason = next((l for l in reversed(script.get("tail") or []) if "Not logged in" in l),
                          (script.get("tail") or ["scrape.py produced no run file"])[-1])
            log.error("[Discord] No run file written by this run — %s", reason)
            _discord_record_run(started, finished, "FAILED", errors=1, error_summary=str(reason)[:500],
                                status_message="run failed: " + str(reason)[:200],
                                stats={"ended": "timeout" if script.get("timed_out") else "failed",
                                       "exit_code": script.get("exit_code")}, log=log)
        else:
            meta = run_data.get("meta") if isinstance(run_data.get("meta"), dict) else {}
            stats = meta.get("stats") if isinstance(meta.get("stats"), dict) else {}
            records = [r for r in (run_data.get("records") or []) if isinstance(r, dict)]
            ids = [str(r.get("message_id")) for r in records if r.get("message_id")]
            stored = _discord_count_stored(ids)
            n_err, n_tmo = int(stats.get("errors") or 0), int(stats.get("timeouts") or 0)
            status = "SUCCESS" if (script.get("ok") and not n_err and not n_tmo) else "PARTIAL_SUCCESS"
            ended = "timeout" if script.get("timed_out") else ("finished" if script.get("ok") else "failed")
            _discord_record_run(
                started, finished, status,
                items_loaded=len(meta.get("servers") or {}),
                items_processed=int(stats.get("servers_visited") or 0),
                rows_collected=len(records), duplicates=stored or 0,
                warnings=n_tmo, errors=n_err,
                warning_summary=f"{n_tmo} server timeout(s)" if n_tmo else None,
                error_summary=f"{n_err} server(s) failed" if n_err else None,
                status_message=(f"{ended}: {stats.get('servers_visited', 0)} servers, "
                                f"{stats.get('channels_visited', 0)} channels, "
                                f"{stats.get('messages_seen', 0)} messages seen, {len(records)} matched"),
                stats={"ended": ended, "exit_code": script.get("exit_code"), "records": len(records),
                       "matched": len(records), **stats}, log=log)

    # Merged even after a failed run: the run files hold what earlier runs matched.
    _discord_merge_output(discord_dir, out_dir, log)

    if script.get("ok"):
        log.info("[Discord] %s completed this run.", DISCORD_SCRIPT)
    else:
        log.warning("[Discord] %s did not complete successfully this run (see above) — merged "
                    "whatever the run files already hold.", DISCORD_SCRIPT)

    log.info("Discord completed.")
    log.info("Discord process exiting.")


# ─────────────────────────────────────────────────────────────
# TRUECALLER WORKER
# ─────────────────────────────────────────────────────────────
TRUECALLER_DIR = BASE_DIR / "Truecaller"
TRUECALLER_SCRIPT = TRUECALLER_DIR / "src" / "truecaller_data.py"


def _truecaller_worker(output_folder: str) -> None:
    log = setup_logger("truecaller", LOGS_DIR / "truecaller.log")
    log.info("Truecaller process started (PID %s).", os.getpid())

    if not TRUECALLER_DIR.exists():
        log.error("[Truecaller] Project folder not found at %s — skipping.", TRUECALLER_DIR)
        log.info("Truecaller process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)
    log.info("[Truecaller] Using project folder: %s", TRUECALLER_DIR)

    python_bin = BASE_DIR / ".venv" / "bin" / "python"
    if not python_bin.exists():
        python_bin = Path(sys.executable)

    cmd = [str(python_bin), str(TRUECALLER_SCRIPT)]
    started = time.time()
    try:
        log.info("[Truecaller] Running: %s", " ".join(cmd))
        res = subprocess.run(
            cmd,
            cwd=str(TRUECALLER_DIR),
            capture_output=True,
            text=True,
            timeout=15 * 60,
        )
        if res.stdout:
            for line in res.stdout.strip().splitlines():
                log.info("[Truecaller] %s", line)
        if res.stderr:
            for line in res.stderr.strip().splitlines():
                log.warning("[Truecaller][stderr] %s", line)

        if res.returncode == 0:
            log.info("[Truecaller] Finished cleanly in %.2f min.", (time.time() - started) / 60)
        else:
            log.error("[Truecaller] Exited with code %s in %.2f min.", res.returncode, (time.time() - started) / 60)
    except subprocess.TimeoutExpired:
        log.error("[Truecaller] Timed out after 15 minutes.")
    except Exception as exc:
        log.error("[Truecaller] Worker error: %s", exc)
    log.info("Truecaller process exiting.")


# ─────────────────────────────────────────────────────────────
# WECHAT HELPERS (WeChat/ — Apify wechat-articles-scraper, keywords from
# monitor_targets platform='wechat', writes to wechat_posts & logs via ScraperRunLogger)
# ─────────────────────────────────────────────────────────────
WECHAT_DIR = BASE_DIR / "WeChat"
WECHAT_SCRIPT = WECHAT_DIR / "wechat_apify_pipeline.py"


def _wechat_worker(output_folder: str) -> None:
    log = setup_logger("wechat", LOGS_DIR / "wechat.log")
    log.info("WeChat process started (PID %s).", os.getpid())

    if not WECHAT_DIR.exists():
        log.error("[WeChat] Project folder not found at %s — skipping.", WECHAT_DIR)
        log.info("WeChat process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)
    log.info("[WeChat] Using project folder: %s", WECHAT_DIR)

    python_bin = BASE_DIR / ".venv" / "bin" / "python"
    if not python_bin.exists():
        python_bin = Path(sys.executable)

    cmd = [str(python_bin), str(WECHAT_SCRIPT), "--once"]
    started = time.time()
    try:
        log.info("[WeChat] Running: %s", " ".join(cmd))
        res = subprocess.run(
            cmd,
            cwd=str(WECHAT_DIR),
            capture_output=True,
            text=True,
            timeout=30 * 60,
        )
        if res.stdout:
            for line in res.stdout.strip().splitlines():
                log.info("[WeChat] %s", line)
        if res.stderr:
            for line in res.stderr.strip().splitlines():
                log.warning("[WeChat][stderr] %s", line)

        if res.returncode == 0:
            log.info("[WeChat] Finished cleanly in %.2f min.", (time.time() - started) / 60)
        else:
            log.error("[WeChat] Exited with code %s in %.2f min.", res.returncode, (time.time() - started) / 60)
    except subprocess.TimeoutExpired:
        log.error("[WeChat] Timed out after 30 minutes.")
    except Exception as exc:
        log.error("[WeChat] Worker error: %s", exc)
    log.info("WeChat process exiting.")


# ─────────────────────────────────────────────────────────────
# X-CRAWLER HELPERS (x-crawler/ — see the X-CRAWLER SETTINGS note above)
# ─────────────────────────────────────────────────────────────
_X_CRAWLER_TARGET_KEYS = {"keywords": "keyword", "usernames": "username", "urls": "url"}


def _x_crawler_load_targets(x_dir: Path) -> tuple[dict, list]:
    """Read x-crawler/config/keywords.json -> (scraper settings, [(kind, value), ...]),
    kind being "keywords" | "usernames" | "urls" (the order the scraper itself uses).

    Two shapes are accepted: the dict x-crawler/main.py's load_config() expects
    ({"keywords": [...], "usernames": [...], "urls": [...], plus settings such as
    "search_tab" / "scrape_replies"), and the plain list of {"id", "username",
    "enabled"} entries the file holds today (read as usernames). The scraper itself
    can only read the dict, so every chunk gets its own dict config built from these
    targets (see _x_crawler_worker) and the project's own config/ is never touched.
    Entries with "enabled": false are skipped; duplicates are dropped."""
    with open(x_dir / X_CRAWLER_CONFIG_RELATIVE_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)

    def _value(item, key: str) -> str:
        if isinstance(item, dict):
            if not item.get("enabled", True):
                return ""
            item = item.get(key)
        return item.strip() if isinstance(item, str) else ""

    settings: dict = {}
    raw: list = []
    if isinstance(data, list):
        raw = [("usernames", item) for item in data]
    elif isinstance(data, dict):
        settings = {k: v for k, v in data.items() if k not in _X_CRAWLER_TARGET_KEYS}
        for kind in _X_CRAWLER_TARGET_KEYS:
            raw += [(kind, item) for item in (data.get(kind) or [])]
    else:
        raise ValueError(f"unexpected JSON type {type(data).__name__} (need a list or an object)")

    targets, seen = [], set()
    for kind, item in raw:
        value = _value(item, _X_CRAWLER_TARGET_KEYS[kind])
        if value and (kind, value.lower()) not in seen:
            seen.add((kind, value.lower()))
            targets.append((kind, value))
    return settings, targets


def _x_crawler_read_state(log: logging.Logger) -> dict:
    try:
        with open(X_CRAWLER_STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as exc:
        log.warning("[X-Crawler] Could not read %s: %s — starting from a fresh state.", X_CRAWLER_STATE_FILE, exc)
        return {}


def _x_crawler_write_state(state: dict, log: logging.Logger) -> None:
    tmp_file = X_CRAWLER_STATE_FILE.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        tmp_file.replace(X_CRAWLER_STATE_FILE)
    except Exception as exc:
        log.error("[X-Crawler] Failed to save %s: %s", X_CRAWLER_STATE_FILE, exc)


def _x_crawler_env(x_dir: Path, log: logging.Logger) -> dict:
    """Environment for the scraper subprocess: this process's environment (root .env is
    preloaded above) with every NON-EMPTY value from x-crawler/.env forced on top, so
    the project's own X_AUTH_TOKEN / X_CT0 / PG_* settings win. Values are never logged."""
    child_env = dict(os.environ)
    child_env["PYTHONUNBUFFERED"] = "1"
    child_env["PYTHONIOENCODING"] = "utf-8"
    env_file = x_dir / ".env"
    if env_file.exists():
        try:
            from dotenv import dotenv_values
            for key, value in dotenv_values(env_file).items():
                if value not in (None, ""):
                    child_env[key] = value
        except Exception as exc:
            log.warning("[X-Crawler] Could not read %s: %s", env_file, exc)
    else:
        log.warning("[X-Crawler] No .env at %s — PG_* / X_AUTH_TOKEN must already be set.", env_file)
    return child_env


def _x_crawler_start_cooldown(state: dict, log: logging.Logger) -> None:
    strikes = int(state.get("rate_limit_strikes") or 0) + 1
    seconds = min(X_CRAWLER_COOLDOWN_BASE_SECONDS * 2 ** (strikes - 1), X_CRAWLER_COOLDOWN_MAX_SECONDS)
    now = time.time()
    state.update(rate_limit_strikes=strikes, cooldown_set_at=now, cooldown_until=now + seconds)
    _x_crawler_write_state(state, log)
    log.warning("[X-Crawler] X rate limit / restriction (hit #%d in a row): pausing the crawl for %d min "
                "(until %s). The cycle resumes from the unfinished chunk automatically afterwards.",
                strikes, seconds // 60, datetime.fromtimestamp(now + seconds).strftime("%H:%M"))


def _x_crawler_cooldown_left(state: dict, x_dir: Path, log: logging.Logger) -> float:
    """Seconds of cooldown left (0 = free to run). A cooldown is cancelled early when someone
    updated the X login (x-crawler/.env or config/storage_state.json) after it started."""
    until = float(state.get("cooldown_until") or 0)
    left = until - time.time()
    if left <= 0:
        return 0.0
    set_at = float(state.get("cooldown_set_at") or 0)
    for p in (x_dir / ".env", x_dir / "config" / "storage_state.json"):
        try:
            if p.exists() and p.stat().st_mtime > set_at:
                log.info("[X-Crawler] %s changed since the cooldown began — cooldown cancelled.", p.name)
                for k in _X_CRAWLER_COOLDOWN_KEYS:
                    state.pop(k, None)
                _x_crawler_write_state(state, log)
                return 0.0
        except OSError:
            pass
    log.warning("[X-Crawler] Cooling down after an X rate limit / restriction: skipping this run, "
                "%d min left (resumes at %s from the unfinished chunk).",
                int(left // 60) + 1, datetime.fromtimestamp(until).strftime("%H:%M"))
    return left


def _x_crawler_run_chunk(
    x_dir: Path, config_file: Path, child_env: dict, log: logging.Logger, timeout_seconds: int
) -> str:
    """Runs `python -u main.py --config <config_file>` with cwd=x-crawler/ (the project
    resolves config/, output/, logs/ and the browser session relative to it). Returns "ok"
    on exit 0, "rate_limited" on X_CRAWLER_EXIT_RATE_LIMITED (partial data already saved),
    else "failed"; the scraper raises on a failed run, so any other exit is a real failure.
    Killed after timeout_seconds (a Timer, so a silent hang can't outlive the budget)."""
    log.info("[X-Crawler] Starting python %s --config %s (timeout %d min)",
             X_CRAWLER_SCRIPT, config_file.name, max(1, timeout_seconds // 60))
    start = time.perf_counter()
    try:
        proc = subprocess.Popen(
            [sys.executable, "-u", X_CRAWLER_SCRIPT, "--config", str(config_file)],
            cwd=str(x_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
        )
    except Exception:
        log.exception("[X-Crawler] main.py — failed to launch subprocess.")
        return "failed"

    timed_out = threading.Event()

    def _kill_on_timeout() -> None:
        timed_out.set()
        log.warning("[X-Crawler] main.py exceeded its time budget — terminating.")
        try:
            proc.kill()
        except Exception:
            pass

    timer = threading.Timer(timeout_seconds, _kill_on_timeout)
    timer.daemon = True
    timer.start()
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log.info("[X-Crawler] %s", line)
        proc.wait(timeout=30)
    except Exception:
        log.exception("[X-Crawler] main.py — error while reading subprocess output.")
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass
    finally:
        timer.cancel()

    elapsed = (time.perf_counter() - start) / 60
    if timed_out.is_set():
        log.error("[X-Crawler] main.py timed out and was killed after %.1f min.", elapsed)
        return "failed"
    if proc.returncode == 0:
        log.info("[X-Crawler] main.py completed in %.1f min.", elapsed)
        return "ok"
    if proc.returncode == X_CRAWLER_EXIT_RATE_LIMITED:
        log.warning("[X-Crawler] main.py stopped after %.1f min: X rate limit / restriction.", elapsed)
        return "rate_limited"
    log.error("[X-Crawler] main.py exited with code %s after %.1f min — see output above.",
              proc.returncode, elapsed)
    return "failed"


def _x_crawler_merge_output(x_dir: Path, dest_dir: Path, state: dict, log: logging.Logger) -> None:
    """Every scraper run exports x-crawler/output/tweets_<ts>.jsonl (the normalized
    tweets, posts and replies alike; the .json twin only adds profiles, which the
    scraper stores in x_profiles itself) and the same tweet shows up in many of them.
    Files not merged yet (state["merged_files"]) are folded into ONE file,
    output/x-crawler/x_posts.json, deduped by tweet id (the newest sighting wins) and
    limited to the last X_CRAWLER_MERGE_WINDOW_DAYS
    days of scraped_at — x_posts already has everything older. A file with an unparsable
    line (one still being written by a manual run) is merged for what it has but NOT marked
    done, so the next run reads it again, until it is older than 10 minutes."""
    jsonl_files = sorted((x_dir / "output").glob("tweets_*.jsonl"))
    merged_names = set(state.get("merged_files") or [])
    new_files = [f for f in jsonl_files if f.name not in merged_names]

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_file = dest_dir / X_CRAWLER_OUTPUT_FILENAME

    tweets: dict = {}
    if dest_file.exists():
        try:
            with open(dest_file, "r", encoding="utf-8") as f:
                for row in json.load(f):
                    if isinstance(row, dict) and row.get("id"):
                        tweets[str(row["id"])] = row
        except Exception as exc:
            log.warning("[X-Crawler] Could not read %s: %s — starting fresh.", dest_file, exc)
            tweets = {}

    if not new_files and not tweets:
        log.info("[X-Crawler] No tweets_*.jsonl export found in %s — nothing to merge.", x_dir / "output")
        return

    read = 0
    done_files = []
    for src_file in new_files:
        parse_errors = 0
        try:
            with open(src_file, "r", encoding="utf-8") as f:
                for lineno, line in enumerate(f, start=1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError as exc:
                        parse_errors += 1
                        log.warning("[X-Crawler] JSON parse error in %s line %d: %s", src_file.name, lineno, exc)
                        continue
                    if not isinstance(row, dict) or not row.get("id"):
                        continue
                    read += 1
                    # newest sighting wins, exactly like the scraper's own upsert into
                    # x_posts (sources are NOT unioned across runs: content_type /
                    # is_reply are derived from them, so the back-filled row would differ)
                    tweets[str(row["id"])] = row
        except Exception as exc:
            log.error("[X-Crawler] Could not read %s: %s — it will be retried next run.", src_file, exc)
            continue
        if parse_errors and time.time() - src_file.stat().st_mtime < 600:
            log.info("[X-Crawler] %s has unparsable line(s) and is younger than 10 min — will be read again next run.",
                     src_file.name)
            continue
        done_files.append(src_file)

    cutoff = datetime.now(timezone.utc) - timedelta(days=X_CRAWLER_MERGE_WINDOW_DAYS)

    def _recent(row: dict) -> bool:
        try:
            scraped = datetime.fromisoformat(str(row.get("scraped_at")).replace("Z", "+00:00"))
            if scraped.tzinfo is None:
                scraped = scraped.replace(tzinfo=timezone.utc)
            return scraped >= cutoff
        except (TypeError, ValueError):
            return True  # no usable timestamp: keep it rather than drop real data

    kept = [row for row in tweets.values() if _recent(row)]

    tmp_file = dest_file.with_suffix(".tmp")
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(kept, f, ensure_ascii=False, indent=2, default=str)
        tmp_file.replace(dest_file)
    except Exception as exc:
        log.error("[X-Crawler] Failed to save %s: %s", dest_file, exc)
        try:
            tmp_file.unlink(missing_ok=True)
        except Exception:
            pass
        return

    present = {f.name for f in jsonl_files}
    state["merged_files"] = sorted((merged_names | {f.name for f in done_files}) & present)
    _x_crawler_write_state(state, log)
    log.info("[X-Crawler] merged %d tweet(s) from %d new export file(s) → %d tweet(s) kept (last %d days) in %s",
             read, len(done_files), len(kept), X_CRAWLER_MERGE_WINDOW_DAYS, dest_file)


def _x_crawler_worker(output_folder: str) -> None:
    log = setup_logger("x_crawler", LOGS_DIR / "x_crawler.log")
    log.info("X-Crawler process started (PID %s).", os.getpid())

    x_dir = X_CRAWLER_DIR
    if not x_dir.exists():
        log.error("[X-Crawler] Project folder not found at %s — skipping.", x_dir)
        log.info("X-Crawler process exiting.")
        return

    script_file = x_dir / X_CRAWLER_SCRIPT
    config_file = x_dir / X_CRAWLER_CONFIG_RELATIVE_PATH
    missing = [str(p) for p in (script_file, config_file) if not p.exists()]
    if missing:
        log.error("[X-Crawler] File(s) not found: %s — skipping.", ", ".join(missing))
        log.info("X-Crawler process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    log.info("[X-Crawler] Using project folder: %s", x_dir)

    state = _x_crawler_read_state(log)
    child_env = _x_crawler_env(x_dir, log)
    script_succeeded = False
    in_cooldown = False

    # Test hook: X_CRAWLER_TARGET_LIMIT=3 crawls only the first 3 targets and leaves the
    # round-robin cursor alone.
    try:
        limit = int(os.environ.get("X_CRAWLER_TARGET_LIMIT") or 0)
    except ValueError:
        limit = 0

    try:
        settings, targets = _x_crawler_load_targets(x_dir)
    except Exception as exc:
        log.error("[X-Crawler] Could not read %s: %s — not launching the scraper this run.", config_file, exc)
        settings, targets = {}, []
    else:
        if limit > 0:
            targets = targets[:limit]
            log.info("[X-Crawler] X_CRAWLER_TARGET_LIMIT=%d — crawling only the first %d target(s).", limit, len(targets))

    has_login = bool(child_env.get("X_AUTH_TOKEN") and child_env.get("X_CT0")) \
        or (x_dir / "config" / "storage_state.json").exists()

    if not targets:
        log.warning("[X-Crawler] No enabled keywords/usernames/urls in %s — nothing to crawl.", config_file)
    elif not all(child_env.get(k) for k in ("PG_HOST", "PG_PORT", "PG_USER", "PG_PASSWORD", "PG_DBNAME")):
        # storage/database.py reads these at start-up, so the scraper could not even
        # begin; one actionable line instead of a traceback.
        log.error("[X-Crawler] PG_* settings are incomplete (x-crawler/.env or environment) — "
                  "not launching the scraper this run (it stores DB-first).")
    elif not has_login:
        log.error("[X-Crawler] No X login: set X_AUTH_TOKEN + X_CT0 in x-crawler/.env or create "
                  "x-crawler/config/storage_state.json (python main.py --no-headless) — not launching the scraper.")
    elif _x_crawler_cooldown_left(state, x_dir, log) > 0:
        in_cooldown = True  # logged by the helper; the cursor stays where it is
    else:
        n = len(targets)
        cursor = 0 if limit > 0 else int(state.get("cursor") or 0) % n
        log.info("[X-Crawler] %d target(s), chunks of %d, starting at target #%d.",
                 n, X_CRAWLER_CHUNK_SIZE, cursor + 1)
        budget_start = time.monotonic()
        done = 0
        script_succeeded = True
        while done < n:
            remaining = X_CRAWLER_SCRIPT_TIMEOUT_SECONDS - (time.monotonic() - budget_start)
            if remaining < X_CRAWLER_MIN_CHUNK_SECONDS:
                log.info("[X-Crawler] Time budget used up after %d of %d target(s) — the rest follows next run "
                         "(from target #%d).", done, n, cursor + 1)
                break
            size = min(X_CRAWLER_CHUNK_SIZE, n - done)
            chunk = [targets[(cursor + i) % n] for i in range(size)]
            chunk_cfg = dict(settings)
            for kind in _X_CRAWLER_TARGET_KEYS:
                chunk_cfg[kind] = [value for k, value in chunk if k == kind]
            with open(X_CRAWLER_CHUNK_CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(chunk_cfg, f, ensure_ascii=False, indent=2)
            log.info("[X-Crawler] Chunk: targets #%d-#%d of %d (%d keyword(s), %d username(s), %d url(s)).",
                     cursor + 1, cursor + size, n, len(chunk_cfg["keywords"]),
                     len(chunk_cfg["usernames"]), len(chunk_cfg["urls"]))
            outcome = _x_crawler_run_chunk(x_dir, X_CRAWLER_CHUNK_CONFIG_FILE, child_env, log, int(remaining))
            if outcome == "rate_limited":
                # X is throttling the account: pause, keep the cursor on this chunk (what it
                # collected before the limit is already exported) and resume after the cooldown.
                if limit <= 0:
                    _x_crawler_start_cooldown(state, log)
                script_succeeded = False
                break
            if outcome != "ok":
                # A crash is systemic (DB down, login expired...), so stop instead of
                # failing every remaining chunk; the cursor stays on the failed chunk.
                script_succeeded = False
                break
            cursor = (cursor + size) % n
            done += size
            for k in _X_CRAWLER_COOLDOWN_KEYS:  # a clean chunk ends any rate-limit streak
                state.pop(k, None)
            if limit <= 0:
                state["cursor"] = cursor
                _x_crawler_write_state(state, log)

    # Merged even after a failed run: earlier chunks / runs already exported what they collected.
    _x_crawler_merge_output(x_dir, out_dir, state, log)

    if script_succeeded:
        log.info("[X-Crawler] %s completed this run.", X_CRAWLER_SCRIPT)
    elif in_cooldown:
        log.info("[X-Crawler] Run skipped (rate-limit cooldown) — merged what was already exported.")
    else:
        log.warning("[X-Crawler] %s did not complete successfully this run (see above) — merged whatever "
                    "was already exported to %s.", X_CRAWLER_SCRIPT, x_dir / "output")

    log.info("X-Crawler completed.")
    log.info("X-Crawler process exiting.")


def _pinterest_worker(output_folder: str) -> None:
    log = setup_logger("pinterest", LOGS_DIR / "pinterest.log")
    log.info("Pinterest process started (PID %s).", os.getpid())

    pinterest_dir = PINTEREST_DIR
    if not pinterest_dir.exists():
        log.error("[Pinterest] Project folder not found at %s — skipping.", pinterest_dir)
        log.info("Pinterest process exiting.")
        return

    if not _db_gate(log, "Pinterest", "pinterest", "keyword"):
        log.info("Pinterest process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    log.info("[Pinterest] Using project folder: %s", pinterest_dir)

    if _pinterest_run_script(
        pinterest_dir,
        PINTEREST_SCRIPT,
        log,
        PINTEREST_SCRIPT_TIMEOUT_SECONDS,
    ):
        _pinterest_merge_output(pinterest_dir, out_dir, "pin_id", log)
    else:
        log.warning(
            "[Pinterest] %s did not complete successfully — this run's "
            "pinterest_results.jsonl was not merged into %s.",
            PINTEREST_SCRIPT, out_dir,
        )

    log.info("Pinterest completed.")
    log.info("Pinterest process exiting.")


def _telegram_worker(output_folder: str) -> None:
    """
    Telegram worker — imports telegram/telegram_pipeline.py in-process and calls
    run(output_folder, logger) directly (same pattern as _reddit_worker).

    telegram_pipeline.py:
      - Reads telegram/config/config.json (api_id/api_hash, channels list with
        enabled flags, channel_batch_size, batches_per_cycle, history_days)
      - Rotates channel batches across runs via telegram/batch_state.json
      - Scrapes each selected channel via Telethon (telegram/session.session)
      - Inserts new records into Postgres telegram_posts table
        (ON CONFLICT (channel_id, message_id) DO NOTHING)
      - Writes/accumulates output_folder/telegram_posts.json directly via its
        own _save_json_output() — JSON lands in output/telegram/ with no
        separate post-run merge step required
      - Records run metadata to telegram_pipeline_runs Postgres table

    Session file:   telegram/session.session  (pre-authenticated Telethon session)
    Config file:    telegram/config/config.json
    Pipeline log:   telegram/logs/telegram_pipeline.log  (module's own RotatingFileHandler)
    Framework log:  logs/telegram.log
    Timeout:        TELEGRAM_SCRIPT_TIMEOUT_SECONDS (2 hours)
    """
    log = setup_logger("telegram", LOGS_DIR / "telegram.log")
    log.info("Telegram process started (PID %s).", os.getpid())

    telegram_dir = TELEGRAM_DIR
    if not telegram_dir.exists():
        log.error("[Telegram] Project folder not found at %s — skipping.", telegram_dir)
        log.info("Telegram process exiting.")
        return

    if not TELEGRAM_CONFIG_FILE.exists():
        log.error("[Telegram] Config file not found: %s — skipping.", TELEGRAM_CONFIG_FILE)
        log.info("Telegram process exiting.")
        return

    session_file = Path(TELEGRAM_SESSION_NAME + ".session")
    if not session_file.exists():
        log.error(
            "[Telegram] Session file not found: %s — a pre-authenticated Telethon "
            "session is required (run the login flow once locally and keep "
            "telegram/session.session in the project folder) — skipping.",
            session_file,
        )
        log.info("Telegram process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    _telegram_load_env(telegram_dir, log)

    ch_count = _telegram_count_enabled_channels(TELEGRAM_CONFIG_FILE)
    log.info(
        "[Telegram] Using project folder: %s | config: %s | session: %s.session "
        "| %s enabled channel(s) configured | output: %s/telegram_posts.json "
        "| pipeline log: %s",
        telegram_dir, TELEGRAM_CONFIG_FILE, TELEGRAM_SESSION_NAME,
        ch_count if ch_count is not None else "unknown",
        output_folder,
        telegram_dir / "logs" / "telegram_pipeline.log",
    )

    success = _telegram_run_module(
        telegram_dir,
        output_folder,
        log,
        TELEGRAM_SCRIPT_TIMEOUT_SECONDS,
    )

    if success:
        dest = out_dir / "telegram_posts.json"
        if dest.exists():
            try:
                with open(dest, "r", encoding="utf-8") as f:
                    posts = json.load(f)
                log.info(
                    "[Telegram] telegram_posts.json — %d total accumulated records in %s",
                    len(posts) if isinstance(posts, list) else "?", dest,
                )
            except Exception:
                pass
        log.info("Telegram completed successfully.")
    else:
        log.warning(
            "[Telegram] telegram_pipeline.run() did not complete successfully — "
            "telegram_posts.json in %s reflects whatever was written before the "
            "failure/timeout.", output_folder,
        )

    log.info("Telegram process exiting.")


def _whatsapp_worker(output_folder: str) -> None:
    log = setup_logger("whatsapp", LOGS_DIR / "whatsapp.log")
    log.info("WhatsApp process started (PID %s).", os.getpid())

    whatsapp_dir = _whatsapp_locate_dir(log)
    if whatsapp_dir is None:
        log.info("WhatsApp process exiting.")
        return

    config_file = whatsapp_dir / "config.json"
    if not config_file.exists():
        log.error("[WhatsApp] config.json not found in %s — skipping.", whatsapp_dir)
        log.info("WhatsApp process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    output_filename = _whatsapp_read_output_filename(config_file, log)
    log.info(
        "[WhatsApp] Using project folder: %s (output file: %s)",
        whatsapp_dir, output_filename,
    )

    profile_dir = whatsapp_dir / "chrome_profile"
    likely_qr_login_needed = False
    if not profile_dir.exists():
        headless = True
        try:
            with open(config_file, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            headless = cfg.get("browser_settings", {}).get("headless", True)
        except Exception:
            pass
        if headless:
            likely_qr_login_needed = True
            log.error(
                "[WhatsApp] No chrome_profile/ found yet (this looks like a "
                "first-ever run) AND browser_settings.headless is true (or "
                "unset, which defaults to true) — the QR-login screen will "
                "render in a headless, invisible browser and this run will "
                "simply time out waiting for a scan nobody can see. Set "
                "browser_settings.headless to false in %s, run "
                "whatsapp_scraper.py manually once (outside this framework) to "
                "scan the QR code and establish chrome_profile/, then switch "
                "headless back to true for unattended runs.",
                config_file,
            )

    crawl_completed = _whatsapp_run_script(
        whatsapp_dir,
        log,
        WHATSAPP_HARD_TIMEOUT_SECONDS,
        WHATSAPP_GRACEFUL_SHUTDOWN_WAIT_SECONDS,
        profile_dir,
        likely_qr_login_needed=likely_qr_login_needed,
    )

    _whatsapp_merge_output(
        whatsapp_dir, output_filename, out_dir, WHATSAPP_INGEST_OUTPUT_FILENAME,
        "message_id", log,
    )

    if crawl_completed:
        log.info("[WhatsApp] Full crawl cycle completed cleanly this run.")
    else:
        log.warning(
            "[WhatsApp] whatsapp_scraper.py did NOT complete a full crawl cycle "
            "this run (see errors above) — merged whatever partial progress "
            "was already saved in %s, but some configured channels were "
            "likely not (re)visited this run.",
            whatsapp_dir / "output" / output_filename,
        )

    log.info("WhatsApp completed.")
    log.info("WhatsApp process exiting.")


def _twitter_worker(output_folder: str) -> None:
    log = setup_logger("twitter", LOGS_DIR / "twitter.log")
    log.info("Twitter process started (PID %s).", os.getpid())

    twitter_dir = TWITTER_DIR
    if not twitter_dir.exists():
        log.error("[Twitter] Project folder not found at %s — skipping.", twitter_dir)
        log.info("Twitter process exiting.")
        return

    out_dir = Path(output_folder)
    out_dir.mkdir(parents=True, exist_ok=True)

    log.info("[Twitter] Using project folder: %s", twitter_dir)

    handle_count = _twitter_count_enabled_usernames(twitter_dir)
    if handle_count is None:
        log.warning(
            "[Twitter] Could not read enabled username count from %s — "
            "src/main.py will surface its own error if the file is "
            "genuinely missing/invalid.",
            twitter_dir / TWITTER_USERNAMES_RELATIVE_PATH,
        )
    else:
        log.info(
            "[Twitter] %d enabled username(s) configured in %s (batched "
            "BATCH_SIZE handles/run — see twitter/.env).",
            handle_count, twitter_dir / TWITTER_USERNAMES_RELATIVE_PATH,
        )
        if handle_count == 0:
            log.warning(
                "[Twitter] 0 enabled usernames — src/main.py WILL still run "
                "but has nothing to collect. Check %s.",
                twitter_dir / TWITTER_USERNAMES_RELATIVE_PATH,
            )

    script_succeeded = _twitter_run_script(twitter_dir, log, TWITTER_SCRIPT_TIMEOUT_SECONDS)
    _twitter_merge_output(twitter_dir, out_dir, log)

    if script_succeeded:
        log.info("[Twitter] src/main.py completed successfully this run.")
    else:
        log.warning(
            "[Twitter] src/main.py did not complete successfully — %s / %s "
            "may not reflect this run (whatever twitter/data/*.json already "
            "held from a prior run was still copied above).",
            out_dir / "tweets.json", out_dir / "profiles.json",
        )

    log.info("Twitter completed.")
    log.info("Twitter process exiting.")


def _youtube_worker(output_folder: str) -> None:
    """
    YouTube worker — runs THREE pipelines out of the self-contained YOUTUBE1/ project:

      Pipeline 1: keywordScraper_v4.main()
        Module: YOUTUBE1.scripts.keywordScraper_v4
        Patches:
          OUTPUT_DIR         -> out_dir   (so save_videos_jsonl writes to output/youtube/)
          save_results_jsonl -> _yt_make_jsonl_saver (output/youtube/ + IST date)
        insert_comments NOT patched — inserts straight to youtube_comments
        (ON CONFLICT (comment_id) DO NOTHING); rows also land in the JSONL, which
        ingest.py re-loads idempotently later.
        upsert_video_metadata NOT patched — Pipeline 3 needs those DB rows.

      Pipeline 2: channel_monitor_v4.main()
        Module: YOUTUBE1.scripts.channel_monitor_v4
        Patches:
          OUTPUT_DIR         -> out_dir
          save_results_jsonl -> _yt_make_jsonl_saver (IST-dated channel-comments file)
        insert_comments NOT patched — inserts straight to youtube_comments
        (ON CONFLICT DO NOTHING); main() upserts videos before comments so the
        fk_youtube_video FK holds.
        upsert_video_metadata NOT patched — writes real rows into youtube_videos
        (shaktidb_social, via PG_*), same unified table Pipeline 1 and Pipeline 3
        use. The old channel_monitor_v2 wrote to a legacy youtube_video_metadata
        table in a separate Fortress DB that no longer exists, which is why every
        channel_monitor run used to log "relation youtube_video_metadata does not
        exist".

      Pipeline 3: video_enricher_v4.main()
        Module: YOUTUBE1.scripts.video_enricher_v4
        No patches — manages its own DB reads/writes and merges enriched rows
        back into the day's youtube_videos_YYYYMMDD.jsonl via upsert_videos_jsonl().
        strip_argv=True required: calls argparse.parse_args() at import time.
        Runs in a bounded daemon thread AFTER Pipelines 1 & 2 both finish.
        Log: YOUTUBE1/logs/video_metadata_enricher.log

    Pipelines 1 & 2 run CONCURRENTLY as threads.
    Pipeline 3 runs only after both finish.
    """
    log = setup_logger("youtube", LOGS_DIR / "youtube.log")
    log.info("YouTube process started (PID %s).", os.getpid())

    if not YOUTUBE_DIR.exists():
        log.error("[YouTube] Project folder not found: %s — skipping.", YOUTUBE_DIR)
        return

    if not _yt_alias_package(log):
        log.error("[YouTube] Could not set up the YOUTUBE1 package — skipping all pipelines.")
        return

    out_dir = Path(output_folder)
    today_str = _yt_today_str()

    kw_count = _db_target_count("youtube", "keyword")
    ch_count = _db_target_count("youtube", "channel")
    log.info(
        "[YouTube] Config loaded — %s keyword(s) configured, %s channel(s) configured. "
        "Today (Asia/Kolkata) is %s — that's the date this run's output files will be "
        "named with, regardless of what UTC date it happens to be when the request "
        "started. Pipelines 1 & 2 run in parallel and rate-limit themselves (2-6s / "
        "1-3s sleeps between requests), so a full run can take a while and won't "
        "write JSONL until it finishes — that's expected, not a hang.",
        kw_count if kw_count is not None else "unknown",
        ch_count if ch_count is not None else "unknown",
        today_str,
    )
    if kw_count == 0:
        log.warning(
            "[YouTube] youtube_keywords.json has 0 enabled keywords — Pipeline 1 "
            "WILL run but has nothing to search for and will write no output. "
            "Check %s.", YOUTUBE_DIR / "config" / "youtube_keywords.json",
        )
    if ch_count == 0:
        log.warning(
            "[YouTube] youtube_channels.json has 0 enabled channels — Pipeline 2 "
            "WILL run but has nothing to monitor and will write no output. "
            "Check %s.", YOUTUBE_DIR / "config" / "youtube_channels.json",
        )

    # ── Pipelines 1 & 2, running concurrently ──────────────────────────────────

    def _run_keyword_pipeline() -> None:
        _yt_run_pipeline(
            "Pipeline 1 — keywordScraper_v4 (keyword batch)",
            f"{YOUTUBE_PKG_NAME}.scripts.keywordScraper_v4",
            log,
            patches={
                # Redirect OUTPUT_DIR so save_videos_jsonl writes into output/youtube/
                "OUTPUT_DIR": out_dir,
                # insert_comments NOT patched — keywordScraper_v4 inserts comments
                # straight into youtube_comments (shaktidb_social, PG_*) with
                # ON CONFLICT (comment_id) DO NOTHING. ingest.py later re-reads the
                # JSONL below and no-ops on the same conflict clause, so the direct
                # insert and the ingest pass are idempotent, not double-counted.
                # Write comments to output/youtube/youtube_comments_YYYYMMDD.jsonl
                # dated by IST (Asia/Kolkata) — keywordScraper_v4's own
                # save_results_jsonl() already writes youtube_comments_{date}.jsonl
                # internally, so patching it with _yt_make_jsonl_saver ensures
                # the file lands in output/youtube/ with the correct IST date.
                "save_results_jsonl": _yt_make_jsonl_saver(
                    out_dir, YOUTUBE_COMMENTS_FILE_PREFIX, log
                ),
                # upsert_video_metadata intentionally NOT patched —
                # Pipeline 3 needs those DB rows to exist.
            },
        )

    def _run_channel_pipeline() -> None:
        _yt_run_pipeline(
            "Pipeline 2 — channel_monitor_v4 (channel upload monitor)",
            f"{YOUTUBE_PKG_NAME}.scripts.channel_monitor_v4",
            log,
            patches={
                # Redirect OUTPUT_DIR so channel_monitor_v4's own
                # save_videos_jsonl() appends into output/youtube/ (the same
                # youtube_videos_YYYYMMDD.jsonl file Pipeline 1 and Pipeline 3
                # share, guarded by the same cross-process file lock).
                "OUTPUT_DIR": out_dir,
                # insert_comments NOT patched — channel_monitor_v4 inserts comments
                # straight into youtube_comments (shaktidb_social, PG_*) with
                # ON CONFLICT (comment_id) DO NOTHING, same as Pipeline 1. main()
                # upserts videos before comments, so the fk_youtube_video FK is
                # satisfied; ingest.py re-reading the JSONL afterwards is idempotent.
                # channel_monitor_v4's own save_results_jsonl() writes
                # youtube_comments_{UTC date}.jsonl; swap it for the IST-dated
                # channel-results saver so the operator's calendar day is used
                # and the file is named distinctly from Pipeline 1's comments.
                "save_results_jsonl": _yt_make_jsonl_saver(
                    out_dir, YOUTUBE_CHANNEL_FILE_PREFIX, log
                ),
                # upsert_video_metadata intentionally NOT patched — it writes
                # real rows into youtube_videos (shaktidb_social, via PG_*),
                # which Pipeline 3 needs to exist.
            },
        )

    threads = [
        threading.Thread(target=_run_keyword_pipeline, name="yt-keyword-pipeline"),
        threading.Thread(target=_run_channel_pipeline, name="yt-channel-pipeline"),
    ]
    log.info("[YouTube] Starting Pipeline 1 (keywordScraper_v4) and Pipeline 2 (channel_monitor_v4) in parallel...")
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    log.info("[YouTube] Pipeline 1 and Pipeline 2 both finished.")

    # Post-run visibility: log what files exist for each pipeline
    for prefix, label in (
        (YOUTUBE_COMMENTS_FILE_PREFIX, "Pipeline 1 comments (keywordScraper_v4)"),
        (YOUTUBE_VIDEOS_FILE_PREFIX,   "Pipelines 1 & 2 videos (keyword + channel v4, shared file)"),
        (YOUTUBE_CHANNEL_FILE_PREFIX,  "Pipeline 2 comments (channel_monitor_v4)"),
    ):
        todays_file = out_dir / f"{prefix}_{today_str}.jsonl"
        if todays_file.exists():
            try:
                with open(todays_file, "r", encoding="utf-8") as f:
                    line_count = sum(1 for _ in f)
            except Exception:
                line_count = "unknown"
            log.info(
                "[YouTube] %s → today's file exists: %s (%s lines).",
                label, todays_file, line_count,
            )
        else:
            matches = sorted(out_dir.glob(f"{prefix}_*.jsonl"))
            if matches:
                log.warning(
                    "[YouTube] %s produced NO file for today (%s). Most recent "
                    "existing file is %s instead — this run likely found 0 new/"
                    "matching records rather than crashing (check the log lines "
                    "above for 'no records to write this run').",
                    label, todays_file.name, matches[-1].name,
                )
            else:
                log.warning(
                    "[YouTube] %s produced NO output files at all in %s.",
                    label, out_dir,
                )

    # ── Pipeline 3, run only after 1 & 2 have finished ─────────────────────────
    # video_enricher_v4 has no JSONL output of its own — it works entirely
    # against Postgres youtube_videos, draining every row where
    # transcript_fetch_status IS NULL (rows Pipelines 1/2 just upserted),
    # then merges enriched data back into the day's youtube_videos_YYYYMMDD.jsonl
    # via its own upsert_videos_jsonl().
    #
    # strip_argv=True is required: video_enricher_v4.py calls
    # argparse.parse_args() at module-import time (for --retry-ip-blocked).
    # No patches are needed — it manages its own file paths internally.
    #
    # Runs in a daemon thread with a bounded join so a slow/stuck enrichment
    # run never blocks the rest of the framework indefinitely.
    pipeline3_done = threading.Event()

    def _run_enricher_pipeline() -> None:
        try:
            _yt_run_pipeline(
                "Pipeline 3 — video_enricher_v4 (transcript/metadata enrichment)",
                f"{YOUTUBE_PKG_NAME}.scripts.video_enricher_v4",
                log,
                strip_argv=True,
            )
        finally:
            pipeline3_done.set()

    enricher_thread = threading.Thread(
        target=_run_enricher_pipeline, name="yt-enricher-pipeline", daemon=True
    )
    enricher_thread.start()

    # Heartbeat while we wait, so a long-but-healthy Pipeline 3 run is
    # visibly distinguishable in logs/youtube.log from a truly stuck one.
    heartbeat_interval = 300  # 5 minutes
    waited = 0
    finished_in_time = False
    while waited < YOUTUBE_PIPELINE3_TIMEOUT_SECONDS:
        this_wait = min(heartbeat_interval, YOUTUBE_PIPELINE3_TIMEOUT_SECONDS - waited)
        finished_in_time = pipeline3_done.wait(timeout=this_wait)
        waited += this_wait
        if finished_in_time:
            break
        log.info(
            "[YouTube] Pipeline 3 (video_enricher_v4) still running after %d min "
            "(timeout at %d min) — this is expected for a large backlog, "
            "not necessarily stuck. Progress detail is in %s.",
            waited // 60, YOUTUBE_PIPELINE3_TIMEOUT_SECONDS // 60,
            YOUTUBE_DIR / "logs" / "video_metadata_enricher.log",
        )

    if finished_in_time:
        log.info(
            "[YouTube] Pipeline 3 (video_enricher_v4) finished. Enriched rows "
            "merged back into the day's youtube_videos_YYYYMMDD.jsonl. "
            "Run details in %s.",
            YOUTUBE_DIR / "logs" / "video_metadata_enricher.log",
        )
    else:
        log.warning(
            "[YouTube] Pipeline 3 (video_enricher_v4) did not finish within %d "
            "minutes — moving on so this worker (and the rest of the framework) "
            "isn't blocked. Its daemon thread is terminated the moment this "
            "process exits (daemon threads do NOT keep running in the background "
            "after process exit) — whatever it was doing is abandoned, not paused, "
            "and it will resume from its own DB state (transcript_fetch_status IS "
            "NULL) on the next run. Pipelines 1 & 2's JSONL output above is "
            "unaffected either way.",
            YOUTUBE_PIPELINE3_TIMEOUT_SECONDS // 60,
        )

    log.info("YouTube process exiting.")


# ─────────────────────────────────────────────────────────────
# SCRAPED ITEM COUNT — best-effort, for PipelineLogger.finish_scraping()'s
# items_collected. Counts records across every merged output file (the
# same output/<platform>/ files ingest.py reads next), independent of
# ingest.py's own per-table counting so it's available immediately once the
# worker processes join, before db-cleaning/ingest even start.
# ─────────────────────────────────────────────────────────────
def _count_items_in_file(path: Path) -> int:
    try:
        if path.suffix == ".jsonl":
            with open(path, "r", encoding="utf-8") as fh:
                return sum(1 for line in fh if line.strip())
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, list):
            return len(data)
        if isinstance(data, dict):
            return 1
    except Exception:
        pass
    return 0


def _count_scraped_items() -> int:
    total = 0
    for output_dir in OUTPUT.values():
        if not output_dir.exists():
            continue
        for f in list(output_dir.glob("*.json")) + list(output_dir.glob("*.jsonl")):
            total += _count_items_in_file(f)
    return total


# ─────────────────────────────────────────────────────────────
# AUTOMATIC INGESTION — runs once every scraper process has exited
# ─────────────────────────────────────────────────────────────
def _run_ingest_stage(log: logging.Logger) -> None:
    if not RUN_INGEST_AUTOMATICALLY:
        log.info("RUN_INGEST_AUTOMATICALLY is False — skipping automatic ingestion.")
        return

    log.info("=" * 65)
    log.info("Session complete — starting automatic ingestion into PostgreSQL...")
    log.info("=" * 65)
    try:
        import ingest  # ingest.py must live in BASE_DIR next to main.py
        summary = ingest.run_ingest(logger=log)
        log.info(
            "Ingestion finished. inserted/updated=%s errors=%s schema_warnings=%s",
            summary.get("inserted"), summary.get("errors"), summary.get("schema_warnings"),
        )
    except ModuleNotFoundError as exc:
        log.error(
            "Could not import ingest.py (%s). Make sure ingest.py is in %s.",
            exc, BASE_DIR,
        )
    except Exception as exc:
        log.exception("Automatic ingestion failed: %s", exc)
    log.info("=" * 65)


# ─────────────────────────────────────────────────────────────
# AUTOMATIC DB CLEANING / PREPROCESSING — runs once scraping finishes,
# BEFORE ingest. Runs db_scripts/run_all.py as its own subprocess (it does
# argparse/DB work at import time, so it can't just be imported): installs
# the clean_text_content() function + the BEFORE INSERT/UPDATE
# "clean_before_write" triggers on the platform tables, then watermark-
# backfills rows already in the DB that predate the triggers. Running this
# first guarantees the triggers exist before ingest.py inserts this run's
# new rows, so those rows are cleaned at insert time and translation +
# embedding then read the cleaned text. run_all.py has its own
# db_scripts/.env (DST_* creds for the same shaktidb_social DB) and its own
# db_scripts/logs/run_all_<ts>.log. A failure here is logged and swallowed
# so it never blocks ingest/translation/embedding, same contract as the
# other post-scrape stages.
# ─────────────────────────────────────────────────────────────
def _run_db_cleaning_stage(log: logging.Logger) -> None:
    if not RUN_DB_CLEANING_AUTOMATICALLY:
        log.info("RUN_DB_CLEANING_AUTOMATICALLY is False — skipping automatic DB cleaning/preprocessing.")
        return

    runner = DB_SCRIPTS_DIR / DB_SCRIPTS_RUNNER
    if not runner.exists():
        log.error("DB cleaning runner not found at %s — skipping.", runner)
        return

    log.info("=" * 65)
    log.info(
        "Scraping complete — installing text-cleaning triggers + backfilling the "
        "DB before ingest via db_scripts/%s ...", DB_SCRIPTS_RUNNER,
    )
    log.info("=" * 65)

    start = time.perf_counter()
    try:
        child_env = dict(os.environ)
        child_env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-u", str(runner)],
            cwd=str(DB_SCRIPTS_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=child_env,
        )
    except Exception:
        log.exception("DB cleaning — failed to launch db_scripts/%s.", DB_SCRIPTS_RUNNER)
        log.info("=" * 65)
        return

    timed_out = False
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log.info("[DBClean] %s", line)
            if DB_SCRIPTS_TIMEOUT_SECONDS and (time.perf_counter() - start) > DB_SCRIPTS_TIMEOUT_SECONDS:
                log.warning(
                    "DB cleaning exceeded %d min timeout — terminating.",
                    DB_SCRIPTS_TIMEOUT_SECONDS // 60,
                )
                proc.kill()
                timed_out = True
                break
        proc.wait(timeout=30)
    except Exception:
        log.exception("DB cleaning — error while reading run_all.py output.")
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass

    elapsed_min = (time.perf_counter() - start) / 60
    if timed_out:
        log.error("DB cleaning timed out and was killed after %.1f min.", elapsed_min)
    elif proc.returncode == 0:
        log.info("DB cleaning finished cleanly in %.1f min.", elapsed_min)
    else:
        log.error(
            "DB cleaning exited with code %s after %.1f min — see output above / "
            "db_scripts/logs/. Ingest, translation and embedding will still run.",
            proc.returncode, elapsed_min,
        )
    log.info("=" * 65)


# ─────────────────────────────────────────────────────────────
# AUTOMATIC TRANSLATION — runs once ingestion finishes, before embedding
# ─────────────────────────────────────────────────────────────
def _run_translation_stage(log: logging.Logger) -> tuple:
    """Returns (status, rows_translated): status is 'SUCCESS', 'FAILED', or
    'SKIPPED' (RUN_TRANSLATION_AUTOMATICALLY is False). Used to drive
    PipelineLogger.finish_translation()."""
    if not RUN_TRANSLATION_AUTOMATICALLY:
        log.info("RUN_TRANSLATION_AUTOMATICALLY is False — skipping automatic translation.")
        return "SKIPPED", 0

    log.info("=" * 65)
    log.info(
        "Ingestion complete — detecting language then translating "
        "non-English text columns..."
    )
    log.info("=" * 65)
    status, rows_translated = "FAILED", 0
    try:
        import run_translation  # run_translation.py must live in BASE_DIR next to main.py
        # run_translation_pipeline() runs translation/language_detector.py
        # first (tags every row's `language` column), then translation/run.py
        # (which filters rows on that column) — detection must finish first
        # or newly-ingested rows won't be picked up for translation.
        ok, rows_translated = run_translation.run_translation_pipeline(logger=log)
        status = "SUCCESS" if ok else "FAILED"
        log.info("Translation finished. ok=%s rows_translated=%s", ok, rows_translated)
    except ModuleNotFoundError as exc:
        log.error(
            "Could not import run_translation.py (%s). Make sure it is in %s.",
            exc, BASE_DIR,
        )
    except Exception as exc:
        log.exception("Automatic translation failed: %s", exc)
    log.info("=" * 65)
    return status, rows_translated


# ─────────────────────────────────────────────────────────────
# AUTOMATIC EMBEDDING + FAISS INDEXING — runs once translation finishes
# ─────────────────────────────────────────────────────────────
def _run_embedding_stage(log: logging.Logger) -> tuple:
    """Returns (status, vectors_generated): status is 'SUCCESS', 'FAILED',
    or 'SKIPPED' (RUN_EMBEDDING_AUTOMATICALLY is False). Used to drive
    PipelineLogger.finish_embedding()."""
    if not RUN_EMBEDDING_AUTOMATICALLY:
        log.info("RUN_EMBEDDING_AUTOMATICALLY is False — skipping automatic embedding/indexing.")
        return "SKIPPED", 0

    log.info("=" * 65)
    log.info("Translation complete — embedding new/updated rows and updating the FAISS index...")
    log.info("=" * 65)
    status, vectors_generated = "FAILED", 0
    try:
        import embed_and_index  # embed_and_index.py must live in BASE_DIR next to main.py
        result = embed_and_index.run_embedding_pipeline(logger=log)
        vectors_generated = result.get("vectors_generated", 0)
        ok = result.get("embed_ok") is not False and result.get("index_ok") is not False
        status = "SUCCESS" if ok else "FAILED"
        log.info(
            "Embedding/indexing finished. embed_ok=%s index_ok=%s vectors_generated=%s",
            result.get("embed_ok"), result.get("index_ok"), vectors_generated,
        )
    except ModuleNotFoundError as exc:
        log.error(
            "Could not import embed_and_index.py (%s). Make sure it is in %s.",
            exc, BASE_DIR,
        )
    except Exception as exc:
        log.exception("Automatic embedding/indexing failed: %s", exc)
    log.info("=" * 65)
    return status, vectors_generated


# ─────────────────────────────────────────────────────────────
# SINGLE-INSTANCE LOCK
# ─────────────────────────────────────────────────────────────
LOCK_FILE = BASE_DIR / "main.lock"


def _acquire_lock():
    lock_fp = open(LOCK_FILE, "w")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock_fp.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock_fp.close()
        return None

    lock_fp.write(f"{os.getpid()}\n{datetime.now(ZoneInfo('Asia/Kolkata')).isoformat()}\n")
    lock_fp.flush()
    return lock_fp


def _release_lock(lock_fp) -> None:
    if lock_fp is None:
        return
    try:
        if os.name == "nt":
            import msvcrt
            lock_fp.seek(0)
            msvcrt.locking(lock_fp.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_fp, fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        lock_fp.close()
        try:
            LOCK_FILE.unlink(missing_ok=True)
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────
# MAIN ORCHESTRATOR
# ─────────────────────────────────────────────────────────────
def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "--pinterest-login":
        _pinterest_manual_login()
        return

    create_folders()
    log = setup_logger("main", LOGS_DIR / "main.log")

    lock_fp = _acquire_lock()
    if lock_fp is None:
        existing_info = ""
        try:
            existing_info = LOCK_FILE.read_text(encoding="utf-8").strip()
        except Exception:
            pass
        log.error(
            "=" * 65 + "\n"
            "Another main.py run is already in progress (lock: %s). "
            "Existing lock info: [%s]. Exiting WITHOUT starting a new run "
            "to avoid overlapping/killing an in-progress run — this is "
            "almost certainly why YouTube Pipeline 3 and the channel "
            "monitor were never completing: a new run kept starting (or "
            "was scheduled) before the previous one finished, and got in "
            "the previous one's way or was itself cut short. If this "
            "message shows up unexpectedly and no run is actually active, "
            "delete %s manually and re-run." + "\n" + "=" * 65,
            LOCK_FILE, existing_info, LOCK_FILE,
        )
        return

    run_start = time.perf_counter()
    try:
        log.info("=" * 65)
        log.info("SM Automation Framework — starting 22 platforms")
        for platform, path in OUTPUT.items():
            log.info("  %-10s → %s", platform, path)
        log.info("=" * 65)
        log.info(
            "Facebook project : %s | Pipeline 1 src/facebook_data.py (config-driven "
            "FACEBOOK.KEYWORDS_PER_RUN keyword(s)/run — currently %s enabled — Apify "
            "actor call per keyword) -> data/%s | Pipeline 2 src/facebook_profile_data.py "
            "(config-driven PROFILE.PROFILES_PER_RUN profile(s)/run — currently %s enabled) "
            "-> data/%s | own facebook_pipeline_run Postgres logging on the SHARED root DB "
            "(see the .env preload note above) | both run as subprocesses, sequentially, "
            "merged into %s",
            FACEBOOK_DIR,
            _facebook_count_enabled_keywords(FACEBOOK_DIR / FACEBOOK_KEYWORD_CONFIG_RELATIVE_PATH)
                if (FACEBOOK_DIR / FACEBOOK_KEYWORD_CONFIG_RELATIVE_PATH).exists() else "?",
            FACEBOOK_KEYWORD_DEFAULT_OUTPUT_FILENAME,
            _facebook_count_enabled_profiles(FACEBOOK_DIR / FACEBOOK_PROFILE_CONFIG_RELATIVE_PATH)
                if (FACEBOOK_DIR / FACEBOOK_PROFILE_CONFIG_RELATIVE_PATH).exists() else "?",
            FACEBOOK_PROFILE_DEFAULT_OUTPUT_FILENAME,
            OUTPUT["facebook"],
        )
        log.info(
            "LinkedIn project : %s | Pipeline 1 linkedin_pipeline_v5.py "
            "(%d keywords/run, state: %s) -> linkedin_results_*.jsonl, merged "
            "into %s | Pipeline 2 linkedin_source_monitor_v2.py (all enabled "
            "sources, DB-only, no JSONL) | both run as subprocesses, sequentially",
            LINKEDIN_DIR if LINKEDIN_DIR.exists() else LINKEDIN_DIR_FALLBACK,
            LINKEDIN_KEYWORDS_PER_RUN, LINKEDIN_STATE_FILENAME, OUTPUT["linkedin"],
        )
        log.info(
            "Instagram project: %s (session: %s) | Pipeline 1 src/instagram.py "
            "(5 hashtags/run) -> data/output/instagram_posts.json | Pipeline 2 "
            "src/monitor_profiles.py (2 profiles/run) -> data/output/profile_posts.json | "
            "both run as subprocesses, sequentially, merged into %s",
            INSTAGRAM_DIR if INSTAGRAM_DIR.exists() else INSTAGRAM_DIR_FALLBACK,
            "data/sessions/session.json", OUTPUT["instagram"],
        )
        log.info(
            "Reddit project   : %s | reddit_data.py (%s keyword(s) from "
            "config/keywords.json, EnsembleData keyword search, last 24h, top 500/run) "
            "-> writes %s directly (dedup: id, via DB table " + REDDIT_DEDUPE_TABLE + "), "
            "imported in-process (not a subprocess), bounded to %d min",
            REDDIT_DIR,
            _reddit_count_enabled_keywords(REDDIT_DIR) if REDDIT_DIR.exists() else "?",
            OUTPUT["reddit"] / "reddit_posts.json",
            REDDIT_SCRIPT_TIMEOUT_SECONDS // 60,
        )
        log.info(
            "YouTube project  : %s (package alias: 'youtube' -> '%s')",
            YOUTUBE_DIR, YOUTUBE_PKG_NAME,
        )
        log.info(
            "YouTube pipelines: [parallel] keywordScraper_v4 -> %s_*.jsonl + "
            "%s_*.jsonl | channel_monitor_v4 -> %s_*.jsonl (comment + video DB "
            "writes left on -> youtube_comments/youtube_videos, JSONL also written "
            "for ingest.py, filenames dated by Asia/Kolkata) | "
            "[then, bounded to %d min] video_enricher_v4 -> enriches Postgres "
            "youtube_videos rows + merges back into %s_*.jsonl. "
            "All JSONL output written directly to %s",
            YOUTUBE_COMMENTS_FILE_PREFIX, YOUTUBE_VIDEOS_FILE_PREFIX,
            YOUTUBE_CHANNEL_FILE_PREFIX,
            YOUTUBE_PIPELINE3_TIMEOUT_SECONDS // 60,
            YOUTUBE_VIDEOS_FILE_PREFIX, OUTPUT["youtube"],
        )
        log.info(
            "Pinterest project: %s | pinterest_daily_scraper_v2.py "
            "(own .env / shared shaktidb_social Postgres DB / own keyword "
            "rotation) -> output/pinterest_results_<YYYYMMDD>.jsonl | run "
            "as subprocess, merged (dedup: pin_id) into %s",
            PINTEREST_DIR, OUTPUT["pinterest"] / "pinterest_posts.json",
        )
        log.info(
            "Snapchat project : %s | snap_search_scraper.py (1 keyword "
            "batch/run, own SNAPCHAT_DB_* Postgres) -> "
            "snapchat_results_*.jsonl, run as `python -m "
            "snapchat.collectors.snap_search_scraper` subprocess, merged "
            "(dedup: spotlight_url, unconditionally — even on a "
            "timeout/failure so partial batches aren't stranded) into %s",
            SNAPCHAT_DIR, OUTPUT["snapchat"] / "snapchat_posts.json",
        )
        log.info(
            "Telegram project : %s | telegram_pipeline.py (%s enabled channel(s), "
            "config-driven batch rotation) -> telegram_posts.json (written directly "
            "to %s, accumulated across runs) | imported in-process, bounded to %d min "
            "| pipeline log: %s | session: %s.session",
            TELEGRAM_DIR,
            _telegram_count_enabled_channels(TELEGRAM_CONFIG_FILE)
                if TELEGRAM_CONFIG_FILE.exists() else "?",
            OUTPUT["telegram"],
            TELEGRAM_SCRIPT_TIMEOUT_SECONDS // 60,
            TELEGRAM_DIR / "logs" / "telegram_pipeline.log",
            TELEGRAM_SESSION_NAME,
        )
        log.info(
            "WhatsApp project : %s | whatsapp_scraper.py (channel list from "
            "config/whatsapp_channels.json, falling back to config.json's "
            "whatsapp.channels; Selenium/WhatsApp Web; historical window from "
            "scraper_settings.historical_days) -> output/%s (raw, per-run "
            "working file), merged into %s/%s | run as subprocess, tailed for "
            "'CRAWL COMPLETED' then asked to shut down cleanly (bounded to "
            "%d min)",
            WHATSAPP_DIR if WHATSAPP_DIR.exists() else WHATSAPP_DIR_FALLBACK,
            WHATSAPP_DEFAULT_OUTPUT_FILENAME,
            OUTPUT["whatsapp"], WHATSAPP_INGEST_OUTPUT_FILENAME,
            WHATSAPP_HARD_TIMEOUT_SECONDS // 60,
        )
        log.info(
            "Twitter project  : %s | src/main.py (%s enabled handle(s) "
            "configured, EnsembleData user_info + paginated user_tweets, "
            "own SQLite dedup + direct Postgres twitter_posts upsert) -> "
            "writes %s / %s (project-local) | run as subprocess, copied "
            "(full-dataset, no dedup needed) into %s / %s, bounded to %d min",
            TWITTER_DIR,
            _twitter_count_enabled_usernames(TWITTER_DIR) if TWITTER_DIR.exists() else "?",
            TWITTER_DIR / TWITTER_DATA_RELATIVE_PATH / "tweets.json",
            TWITTER_DIR / TWITTER_DATA_RELATIVE_PATH / "profiles.json",
            OUTPUT["twitter"] / "tweets.json", OUTPUT["twitter"] / "profiles.json",
            TWITTER_SCRIPT_TIMEOUT_SECONDS // 60,
        )
        log.info(
            "Mastodon project : %s | src/mastodon.py (hashtags_per_run "
            "rotation over config/hashtag.json, mastodon.social's public "
            "hashtag timeline API, no OAuth) -> output/output.jsonl "
            "(append-only, own dedup) | run as subprocess, merged "
            "(dedup: id) into %s",
            MASTODON_DIR, OUTPUT["mastodon"] / "mastodon_posts.json",
        )
        log.info(
            "Truth Social project : %s | collector.py --mode live --no-warp "
            "(truthbrush keyword search over config/keywords.json, direct "
            "connection, no WARP proxy, no RSS leg) -> output/<topic>/posts.json "
            "(own dedup by post_id) | run as subprocess, merged (dedup: post_id) "
            "into %s",
            TRUTH_SOCIAL_DIR, OUTPUT["truth_social"] / "truthsocial_posts.json",
        )
        log.info(
            "TikTok project   : %s | python -m src.main (EnsembleData keyword "
            "search over config/keywords.json, %s enabled keyword(s), own "
            "progress.json batch-rotation cursor + dedup by post_id) -> "
            "output/all_posts.jsonl (project-local, append-only) | run as "
            "subprocess, merged (dedup: post_id) into %s, bounded to %d min",
            TIKTOK_DIR,
            _tiktok_count_enabled_keywords(TIKTOK_DIR) if TIKTOK_DIR.exists() else "?",
            OUTPUT["tiktok"] / "tiktok_posts.json",
            TIKTOK_SCRIPT_TIMEOUT_SECONDS // 60,
        )
        log.info(
            "Baidu Video proj : %s | python %s (Playwright/Haokan keyword search over "
            "keywords/*.json, %s keyword(s), DB-first "
            "upsert into baidu_video_posts + own baidu_video_pipeline_run audit) -> "
            "data/baidu_video_posts.jsonl (project-local, append-only) | run as "
            "subprocess, last-7-days merged (dedup: url) into %s, bounded to %d min",
            BAIDU_VIDEO_DIR, BAIDU_VIDEO_SCRIPT,
            _baidu_video_count_enabled_keywords(BAIDU_VIDEO_DIR) if BAIDU_VIDEO_DIR.exists() else "?",
            OUTPUT["baidu_video"] / "baidu_video_posts.json",
            BAIDU_VIDEO_SCRIPT_TIMEOUT_SECONDS // 60,
        )
        log.info(
            "Baidu Image proj : %s | python %s (Baidu image acjson keyword search "
            "over config/keywords.json, %s enabled keyword(s), keywords translated to "
            "Chinese) -> outputs/YYYY-MM/baidu_images_<ts>.json (project-local), then "
            "python %s (24h dedup, DB-first insert into baidu_images + own "
            "baidu_image_pipeline_run row) | run as subprocesses; this cycle's images "
            "merged (dedup: run_id+image_hash) into %s, bounded to %d + %d min",
            BAIDU_IMAGE_DIR, BAIDU_IMAGE_SCRAPE_SCRIPT,
            _baidu_image_count_enabled_keywords(BAIDU_IMAGE_DIR) if BAIDU_IMAGE_DIR.exists() else "?",
            BAIDU_IMAGE_PUSH_SCRIPT,
            OUTPUT["baidu_image"] / BAIDU_IMAGE_OUTPUT_FILENAME,
            BAIDU_IMAGE_SCRAPE_TIMEOUT_SECONDS // 60, BAIDU_IMAGE_PUSH_TIMEOUT_SECONDS // 60,
        )
        log.info(
            "Baidu Tieba proj : %s | python %s (aiotieba forum scan + global keyword "
            "search over config/zh_keywords.json, %s forum(s) + keyword(s), last 24h, "
            "DB-first upsert into baidu_tieba_posts + own scraper_runs row; connections "
            "via the WARP SOCKS5 proxy, framework DB pinned) -> "
            "data/YYYY-MM/baidu_tieba_posts.json (project-local, append-only) | run as "
            "subprocess; posts collected in the last %d days merged (dedup: url) into "
            "%s, bounded to %d min (the crawl stops itself %d min earlier and saves)",
            BAIDU_TIEBA_DIR, BAIDU_TIEBA_SCRIPT,
            _baidu_tieba_count_targets(BAIDU_TIEBA_DIR) if BAIDU_TIEBA_DIR.exists() else "?",
            BAIDU_TIEBA_MERGE_WINDOW_DAYS,
            OUTPUT["baidu_tieba"] / BAIDU_TIEBA_OUTPUT_FILENAME,
            BAIDU_TIEBA_SCRIPT_TIMEOUT_SECONDS // 60,
            BAIDU_TIEBA_SAVE_MARGIN_SECONDS // 60,
        )
        log.info(
            "X-Crawler project: %s | python %s --config <chunk> (Playwright crawler for "
            "x.com over %s: keywords / usernames / urls, chunks of %d, DB-first upsert into "
            "x_posts + x_profiles, exports output/tweets_<ts>.jsonl) | run as subprocesses; "
            "new exports merged (dedup: tweet id, last %d days) into %s, bounded to %d min",
            X_CRAWLER_DIR, X_CRAWLER_SCRIPT, X_CRAWLER_CONFIG_RELATIVE_PATH, X_CRAWLER_CHUNK_SIZE,
            X_CRAWLER_MERGE_WINDOW_DAYS,
            OUTPUT["x_crawler"] / X_CRAWLER_OUTPUT_FILENAME,
            X_CRAWLER_SCRIPT_TIMEOUT_SECONDS // 60,
        )
        log.info(
            "Weibo project    : %s | python %s (Apify 'Weibo Scraper' actor searchWeibo per "
            "keyword of monitor_targets platform='weibo', own batch cursor, DB_* = framework "
            "database, own weibo_pipeline_runs audit) -> output/output.jsonl (project-local, "
            "append-only, dedup: weiboId) | run as subprocess via a Linux bootstrap; archive "
            "merged (first cycle whole, then the last %d days) into %s, loaded by ingest.py "
            "into weibo_posts, bounded to %d min",
            WEIBO_DIR, WEIBO_SCRIPT, WEIBO_MERGE_WINDOW_DAYS,
            OUTPUT["weibo"] / WEIBO_OUTPUT_FILENAME,
            WEIBO_SCRIPT_TIMEOUT_SECONDS // 60,
        )
        log.info(
            "ChirpWire project: %s | python %s (chirpwire.net explore search per hashtag of "
            "monitor_targets platform='chirpwire', 24 h lookback, no API key, DB_* = framework "
            "database, own chirpwire_pipeline_runs audit) -> output/output.jsonl (project-local, "
            "append-only, dedup: post_id + hashtag) | run as subprocess; archive merged (dedup: "
            "post_id; first cycle whole, then the last %d days) into %s, loaded by ingest.py into "
            "chirpwire_posts, bounded to %d min",
            CHIRPWIRE_DIR, CHIRPWIRE_SCRIPT, CHIRPWIRE_MERGE_WINDOW_DAYS,
            OUTPUT["chirpwire"] / CHIRPWIRE_OUTPUT_FILENAME,
            CHIRPWIRE_SCRIPT_TIMEOUT_SECONDS // 60,
        )
        log.info(
            "KashmirFight proj: %s | data-drop (Windows-only Element Desktop collector, not launched "
            "here): %s copied in by the operator, merged (dedup: dedupe_key) into %s, loaded by "
            "ingest.py into kashmirfight_posts; warns when the file is > %d days old",
            KASHMIRFIGHT_DIR, KASHMIRFIGHT_SOURCE_FILENAME,
            OUTPUT["kashmirfight"] / KASHMIRFIGHT_OUTPUT_FILENAME, KASHMIRFIGHT_STALE_WARN_DAYS,
        )
        log.info(
            "Rocket.Chat proj : %s | python %s --hours %d (Rocket.Chat REST API, last %d h of the channels in "
            "config/config.json, needs ROCKET_CHAT_AUTH_TOKEN / ROCKET_CHAT_USER_ID in the project .env; saves "
            "to Postgres itself) -> %s flattened and accumulated (dedup: message_id) into %s, loaded by "
            "ingest.py into rocketchat_messages, bounded to %d min",
            ROCKETCHAT_DIR, ROCKETCHAT_SCRIPT, ROCKETCHAT_WINDOW_HOURS, ROCKETCHAT_WINDOW_HOURS,
            ROCKETCHAT_SOURCE_FILENAME, OUTPUT["rocketchat"] / ROCKETCHAT_OUTPUT_FILENAME,
            ROCKETCHAT_SCRIPT_TIMEOUT_SECONDS // 60,
        )
        log.info(
            "Discord project  : %s | python %s (Playwright, persistent logged-in Chromium profile, "
            "every channel/forum/thread of the joined servers, last 24 h, keywords from "
            "config/keywords.json) -> output/YYYY-MM/run_<ts>.json (project-local) | run as "
            "subprocess; run files folded (first cycle whole, then the last %d days; dedup: "
            "message_id) into %s, loaded by ingest.py into discord_posts; one discord_pipeline_run "
            "row per cycle; bounded to %d min",
            DISCORD_DIR_CANDIDATES[0], DISCORD_SCRIPT, DISCORD_MERGE_WINDOW_DAYS,
            OUTPUT["discord"] / DISCORD_OUTPUT_FILENAME, DISCORD_SCRIPT_TIMEOUT_SECONDS // 60,
        )

        sm_root = str(BASE_DIR)
        if sm_root not in sys.path:
            sys.path.insert(0, sm_root)

        run_id = f"run-{uuid.uuid4().hex[:8]}"
        pipeline_logger = PipelineLogger(run_id=run_id, platform="all")
        log.info("PipelineLogger started (run_id=%s) — logging stage timings to pipeline_process_logs.", run_id)

        workers = [
            ("Facebook",  _facebook_worker,  str(OUTPUT["facebook"])),
            ("Instagram", _instagram_worker, str(OUTPUT["instagram"])),
            ("Reddit",    _reddit_worker,    str(OUTPUT["reddit"])),
            ("LinkedIn",  _linkedin_worker,  str(OUTPUT["linkedin"])),
            ("YouTube",   _youtube_worker,   str(OUTPUT["youtube"])),
            ("Pinterest", _pinterest_worker, str(OUTPUT["pinterest"])),
            ("Snapchat",  _snapchat_worker,  str(OUTPUT["snapchat"])),
            ("Telegram",  _telegram_worker,  str(OUTPUT["telegram"])),
            ("WhatsApp",  _whatsapp_worker,  str(OUTPUT["whatsapp"])),
            ("Twitter",   _twitter_worker,   str(OUTPUT["twitter"])),
            ("Mastodon",  _mastodon_worker,  str(OUTPUT["mastodon"])),
            ("TruthSocial", _truth_social_worker, str(OUTPUT["truth_social"])),
            ("TikTok",    _tiktok_worker,    str(OUTPUT["tiktok"])),
            ("BaiduVideo", _baidu_video_worker, str(OUTPUT["baidu_video"])),
            ("BaiduImage", _baidu_image_worker, str(OUTPUT["baidu_image"])),
            ("BaiduTieba", _baidu_tieba_worker, str(OUTPUT["baidu_tieba"])),
            ("X_Crawler", _x_crawler_worker,  str(OUTPUT["x_crawler"])),
            ("Weibo",     _weibo_worker,      str(OUTPUT["weibo"])),
            ("ChirpWire", _chirpwire_worker,  str(OUTPUT["chirpwire"])),
            ("KashmirFight", _kashmirfight_worker, str(OUTPUT["kashmirfight"])),
            ("RocketChat", _rocketchat_worker, str(OUTPUT["rocketchat"])),
            ("Discord",   _discord_worker,   str(OUTPUT["discord"])),
            ("Truecaller", _truecaller_worker, str(OUTPUT["truecaller"])),
            ("WeChat",    _wechat_worker,    str(OUTPUT["wechat"])),
        ]

        processes: list[tuple[str, multiprocessing.Process]] = []

        pipeline_logger.start_scraping()

        for name, target, out_folder in workers:
            proc = multiprocessing.Process(
                target=target,
                args=(out_folder,),
                name=f"{name}Process",
                daemon=False,
            )
            proc.start()
            processes.append((name, proc))
            log.info("%s process started (PID %s).", name, proc.pid)

        scraping_had_failure = False
        for name, proc in processes:
            proc.join()
            if proc.exitcode == 0:
                log.info("%s finished cleanly (exit 0).", name)
            else:
                scraping_had_failure = True
                log.error(
                    "%s exited with code %s — see logs/%s.log for details.",
                    name, proc.exitcode, name.lower(),
                )

        log.info("All 19 platform processes exited. Framework shutting down.")
        log.info("=" * 65)

        count_scraped = _count_scraped_items()
        pipeline_logger.finish_scraping(
            status="PARTIAL_SUCCESS" if scraping_had_failure else "SUCCESS",
            items_collected=count_scraped,
        )

        _run_db_cleaning_stage(log)
        _run_ingest_stage(log)

        pipeline_logger.start_translation()
        translation_status, count_translated = _run_translation_stage(log)
        pipeline_logger.finish_translation(status=translation_status, items_processed=count_translated)

        pipeline_logger.start_embedding()
        embedding_status, count_vectors = _run_embedding_stage(log)
        pipeline_logger.finish_embedding(status=embedding_status, vectors_generated=count_vectors)

        # NER: tag the now-translated posts with entities (ner_service; time-capped, never blocks the run).
        try:
            import run_ner
            ner_status, ner_rows = run_ner.run_ner_stage(log)
            log.info("NER stage: %s (%d rows tagged).", ner_status, ner_rows)
        except Exception:
            log.exception("NER stage crashed - continuing.")

        elapsed_min = (time.perf_counter() - run_start) / 60
        log.info(
            "Full run complete in %.1f minutes. If this run is launched on a "
            "schedule, make sure the interval between scheduled runs is safely "
            "longer than this (including headroom for video_enricher_v4, "
            "bounded at %d min) — scheduling it more often than a run actually "
            "takes is what the single-instance lock above now prevents, but "
            "it will mean runs increasingly queue up behind each other instead.",
            elapsed_min, YOUTUBE_PIPELINE3_TIMEOUT_SECONDS // 60,
        )
    finally:
        _release_lock(lock_fp)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()