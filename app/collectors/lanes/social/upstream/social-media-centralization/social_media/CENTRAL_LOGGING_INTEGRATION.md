# Central pipeline runs + monthly logs

## What you get
* **`scraper_runs`** – one row per scraper run (all 15 platforms): status `RUNNING/SUCCESS/PARTIAL/FAILED/SKIPPED`, counters, log file.
* **`scraper_run_targets`** – per-target outcome (used by code that calls `target_started/target_finished`).
* **`platform_log_files`** – one row per platform per month (`reddit_2026-10.log`).
* **`platform_log_entries`** – every log line as its own row, **partitioned by month**, filterable by platform / date-time / level / run.
* **Monthly file** – `<platform folder>/logs/<platform>_YYYY-MM.log`, JSON lines, every run appends to the same file. No per-run central log file is created; date/time filtering uses `logged_at` in `platform_log_entries` and the `start`/`end` API query parameters.
* **Retention** – 180 days (`CENTRAL_LOG_RETENTION_DAYS`). Whole monthly partitions are dropped; run history and file metadata are trimmed. Files on disk are *not* deleted by Python.

## Targets vs items
* **Target** = the thing you tell the scraper to go look at: a keyword, channel, profile, hashtag, username. *Targets loaded* = how many were read from the DB/config; *targets processed* = how many were actually finished.
* **Item** = what you find on a target: posts, videos, messages. *Items processed* = found/seen (not necessarily inserted); *items saved* = newly inserted; *duplicates* = already in DB. A target that was attempted and reached a final outcome (including a failure) counts as *targets processed*; skipped targets do not.
* Example: 10 keywords loaded, 9 finished, 400 posts seen, 120 new, 280 duplicates, 1 keyword failed → status `PARTIAL`.
* Status rule: no failures → `SUCCESS`; some targets failed → `PARTIAL`; all failed or the scraper crashed → `FAILED`.

## How each platform is hooked up (no scraper logic changed)
| Platforms | Mechanism |
|---|---|
| YouTube, Snapchat, Telegram, Facebook, Instagram, Mastodon, TikTok, Truth Social, Baidu Video | `@central_bridge("<platform>")` above the existing `*PipelineRunLogger` class. Every legacy `set_items_loaded / increment_* / warning / log_error / finish_*` call is mirrored after it runs. Legacy tables and dashboards are untouched. |
| Baidu Tieba | Same decorator with `owns_run_row=True`: its logger already writes `scraper_runs`, so the bridge only adds log lines and never touches its counters/status. |
| Reddit, WhatsApp, Twitter, LinkedIn, Pinterest | `@central_run(...)` on the entry function + one `report_run(...)` call inside the existing "record run" code. Exceptions re-raise unchanged and mark the run `FAILED`. |

All hooks are **fail-open**: if `central_logging` can't import or the DB is down, the scraper runs exactly as before (DB outage costs ~0 – writes are skipped for 30 s after a failure; file logging continues).
The package is named `central_logging` (not `common`) because `truthsocial/common.py` and `BaiduVideo/utils/common.py` already exist and would shadow it.

## Concurrency / no file locks
* No lock files and no OS-level file locks. File handles are opened only for each append and closed immediately. A process-local path lock serializes threads sharing the same monthly file; `O_APPEND` is used across processes.
* DB log lines are independent INSERTs – no shared hot row. The per-month file-metadata row is touched only at run start/finish.
* Partition creation uses a transaction advisory lock, so simultaneous scrapers can't race.
* Don't run log-rotation tools that rename the active monthly file.

## Deploy
1. **Back up** `shaktidb_social`.
2. `psql ... -f sql/migrations/001_central_pipeline_and_logs.sql` (idempotent; upgrades the hand-made `scraper_runs` table in place; converts `error_summary` to JSONB).
3. `pip install psycopg2-binary` in every scraper environment; add the DB vars from `.env.central-logging.example` to each scraper's `.env`.
4. Copy over `central_logging/` and the patched files (listed in `CHANGED_FILES.txt`).
5. `python -m central_logging.selftest` → must print `SELFTEST PASSED`.
6. Run **one platform first** (e.g. Reddit), compare its `scraper_runs` row with its legacy table, then roll out the rest.
7. Ensure `backend/main.py` imports and includes `central_pipeline_logs_router`. This patch does that in the accompanying backend changes. Endpoints are `/api/central/pipeline-runs`, `/api/central/logs`, `/api/central/logs/metadata`. The API `main.py` serves the dashboard; it does not itself launch scraper processes. Each configured scheduler/launcher must invoke the platform entry points for their runs to appear.

## Known limits
* `main.py` in the zip is the FastAPI dashboard, **not** a launcher. Each platform has its own scheduler (`*_scheduler.py`, cron, `BlockingScheduler`), and each scraper process registers its own run. LinkedIn/Reddit say "called by main.py", but no orchestrator that does so is in the zip – if you have one, runs are still recorded because the hook is inside `run()`.
* Runs killed with `kill -9`/power loss can't report themselves; `close_stale_scraper_runs(12)` marks them `FAILED` after 12 h (called on every run finish).
* Legacy `scraper_runs.started_at` columns that were `timestamp` (no tz) are left as-is.

## Frontend pipeline-run tables
The updated frontend `services/centralPipelineRuns.ts` reads the central `/api/central/pipeline-runs` endpoint for the generic Pipelines page and all platform pipeline-run tables. During rollout, it merges matching legacy history where available (central rows take precedence) and falls back to the existing platform endpoint if the central endpoint has no data or is unavailable. Central fields are mapped to the legacy table aliases so the existing tables can render without removing their platform-specific columns. New central runs therefore become visible across the platform tables once the corresponding scraper hook runs.

## Launcher note
Both uploaded `backend/main.py` and `social_media/main.py` are FastAPI application entry points. Neither one starts all scraper scripts by itself. The logging integrations wrap the scraper entry functions and legacy `PipelineRunLogger` classes, so every scraper that is actually invoked records a central run. If you have a separate orchestrator script that is supposed to launch all platforms, it was not present in the uploaded folders and must be wired to launch the platform entry points; do not start all scrapers automatically from FastAPI startup, because that can spawn duplicate scrapers when the API reloads or restarts.
