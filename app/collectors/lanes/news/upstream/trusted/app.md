# KeywordScout — Pipeline Logging + "Trusted Sources" Dashboard

**Implementation plan. Planning artifact only — nothing in this document has been implemented.**

Author: research + design pass, 2026-08-22
Branch at time of writing: `trustedSourcesPipeline`
Status: **awaiting user review and sign-off.** Do not begin Phase 0 until the Open Questions in the final section are answered.

---

## 1. Executive Summary

This plan adds two things to KeywordScout, both **purely additive**:

1. **Structured pipeline-run logging + stats persistence.** Every crawl execution — whether it comes from the live app (`process_search_query`) or from the CLI verification harness (`tools/verify_site.py`) — opens a run record, accumulates counters (sites processed, articles extracted, failures, warnings, errors, per-keyword match efficacy), and closes it out to two places: a month-partitioned log file under `logs/<YYYY>/<MM>/`, and a new `pipeline_runs` DB table queryable by the dashboard.

2. **A new "Trusted Sources" dashboard section** mounted at `/ts/*` in the existing SPA: Dashboard, Overview, Pipelines, URL CRUD, Keywords, Scheduler, Statistics, plus login reuse and in-app notifications.

### The lock-in note (read this first)

The crawler and extraction pipeline are **frozen as of this plan**. `SITE_STATUS.md` currently records **56/61 reachable**; the remaining 5 are understood and are not bugs to fix here:

| Domain | Why it's out of scope |
|---|---|
| `mizzima.com`, `bdnews24.com` | Real interactive Cloudflare Turnstile. Every transport exhausted (6+ curl_cffi TLS profiles, ExpressVPN across 4 exits, WARP, CloakBrowser stealth). Only remaining lever is a paid CAPTCHA-solving service — **not approved**. |
| `mmbiztoday.com`, `freebalochistan.com` | Live and extractable, but publish nothing inside the 90-day recency window. Pipeline is working correctly. |
| `pri.gov.np` | Reachable; its real content is scanned-PDF widgets that need more OCR backlog passes. |

**Implementation rule for every phase below: do not modify crawl/discovery/extraction logic.** The only edits permitted inside `backend/queue_manager.py`, `backend/crawler.py`, `backend/adapters/**`, `backend/sitemap_discovery.py`, and `backend/url_classifier.py` are **additive instrumentation calls** (a logger method call, a counter increment) that cannot change control flow. If instrumenting something appears to require restructuring crawl logic, stop and raise it as a question instead — that is the signal you are about to break the lock-in.

### Execution model this plan is written for

Implementation will be done by **Sonnet, at most 2 subagents, token-constrained**. Therefore this plan is written so that:

- Each phase is **independently shippable** — the app works, and nothing regresses, at the end of every phase.
- Each phase names **exact files and exact endpoints**, so an agent with no prior context can start at "Phase 4" and be productive from its first tool call.
- Backend phases (0-5) come before frontend phases (6-10), so the frontend is never built against an API that doesn't exist yet.
- Phases 0-2 deliver the logging feature standalone. If the dashboard is deferred or descoped, phases 0-2 still stand on their own.

---

## 2. Current-State Findings

Everything in this section was verified by reading the code, not inferred.

### 2.1 There is no file logging today

`backend/main.py:15-32` configures `logging.config.dictConfig` with a **console handler only**:

```python
"handlers": {"console": {"class": "logging.StreamHandler", "formatter": "default"}},
"root": {"level": "INFO", "handlers": ["console"]},
```

Format: `"%(asctime)s [%(levelname)s] %(name)s — %(message)s"`, datefmt `"%Y-%m-%dT%H:%M:%S"`.

Named loggers exist in 9 modules (`backend/main.py:32` `keywordscout.main`, `backend/postgres_integration.py:22`, `backend/discovery_cache.py:32`, `backend/sitemap_discovery.py:29`, `backend/tor_router.py:26`, `backend/expressvpn_router.py:19`, `backend/tor_setup.py:11`, `backend/search_engine.py:14`, `backend/db_verify.py:9`) — but **`queue_manager.py` uses bare `print()` throughout**, not a logger. There is **no `logs/` directory** in the repo. `.gitignore` line 58 and 138 both carry `*.log`.

**Implication:** all crawl telemetry today is ephemeral console output. Nothing survives the process. This is the gap the feature closes.

### 2.2 What a "pipeline run" already is

Two distinct entry points, both bottoming out in the same function:

- **Live app:** `backend/queue_manager.py:3767 queue_worker_loop()` polls for `SearchQuery.status == "pending"` one at a time and calls `process_search_query(pending_query.id)` (`:3777`). Started/stopped from the FastAPI `lifespan` in `backend/main.py:192-201` via `start_queue_worker()` / `stop_queue_worker()`.
- **CLI:** `tools/verify_site.py:130` calls the exact same `process_search_query(search_id)` after creating its own `SearchQuery` row (`:102-117`). `tools/verify_all_sites.py:111` shells out to `verify_site.py` once per domain via `subprocess.Popen` with a per-domain timeout (`:113`), tree-killing on timeout (`:116`).

`process_search_query` (`backend/queue_manager.py:3242-3765`) is the natural run boundary. Its terminal states are already well-defined at `:3661-3710`:

| Condition | Final `SearchQuery.status` |
|---|---|
| `is_job_stopped(search_id)` | `"aborted"` |
| normal completion | `"completed"` |
| `_queue_stop_event.is_set()` (worker shutting down) | `"failed"` |
| exception (`:3712`) | `"failed"` |

All four paths already force a final blocking Postgres sync. **These four branches are the exact hook points for `finish_*()` calls.**

### 2.3 Counters that already exist (do not recompute these)

`process_search_query` already computes, at `:3650-3659`:

```python
crawled_count = ...count(CrawledURL).where(search_id==, status != "pending")
matched_count = ...count(CrawledURL).where(search_id==, status == "matched")
query.total_urls_crawled = crawled_count
query.total_urls_matched = matched_count
```

And `SearchQuery` (`backend/models.py:43-49`) already carries `total_urls_found`, `total_urls_crawled`, `total_urls_matched`, `scraped_news`, `last_synced_crawled_url_id`, `last_synced_at`.

`KeywordProgress` (`backend/models.py:123-136`) already carries **per-keyword** `status`, `articles_found`, `started_at`, `completed_at`, incremented live at `queue_manager.py:3052-3055` and finalized at `:3222-3225`. **This is already 80% of the "did the keyword search actually work" signal** — it just isn't aggregated, isn't per-domain, and isn't retained anywhere queryable across runs.

`CrawledURL.status` values (`backend/models.py:81`): `"pending" | "crawling" | "matched" | "skipped" | "failed"`. `CrawledURL.domain` is indexed (`:72`). So per-domain pass/fail/skip breakdown is a single `GROUP BY domain, status` query — no new instrumentation needed for the *outcome* counters, only for *timing* and *warnings*.

### 2.4 Adapter dispatch already prints per-domain outcomes

`backend/adapters/dispatch.py:192`: `print(f"[Adapter:{adapter.name}] {domain}: collected {new_count} new article(s)")`, and `:177` writes adapter exceptions into `query.status_message`. `try_adapter_crawl()` returns `new_count` or `None` (meaning "no adapter registered, fall through to generic"). **That return value is exactly the per-domain `adapter_used` / `articles_from_adapter` field** the log wants.

### 2.5 Database conventions

`backend/database.py` — engine chosen at import time. Tries `DATABASE_URL`, else discrete `POSTGRES_*` vars, with a **2-second socket reachability probe** (`is_postgres_reachable`, `:12-17`) before committing to Postgres; falls back to `sqlite:///keywordscout.db` (`:42`). `IS_POSTGRES` (`:63`) drives whether models schema-qualify under `POSTGRES_SCHEMA` (default `news_media`, `:21`).

**No Alembic.** New columns are added by hand in `init_db()` (`:95-260`) behind an inspector guard. The established idiom, repeated ~20 times:

```python
if 'crawled_urls' in existing_tables:
    columns = [col['name'] for col in inspector.get_columns('crawled_urls', schema=_insp_schema)]
    if 'published_date' not in columns:
        with engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE {_qualified('crawled_urls')} ADD COLUMN published_date TIMESTAMPTZ NULL;"))
        print("Database migration: added published_date column to crawled_urls.")
```

`Base.metadata.create_all(bind=engine)` at `:137` creates *new* tables automatically — so a brand-new table needs **no** ALTER block, only an import in the `from backend.models import ...` line at `:136` (which is what forces the model to be registered on `Base.metadata` before `create_all` runs).

SQLite runs WAL + `synchronous=NORMAL` + 30s busy timeout (`:66-78`).

**Known hazard, already burned this project twice** (documented in `CLAUDE.md`): SQLite's `DateTime(timezone=True)` reads back **naive**. Any new datetime comparison must normalize both sides to UTC-aware first.

### 2.6 Auth — reuse verbatim

`backend/auth.py`: `python-jose` HS256, `JWT_SECRET` required at import or `RuntimeError` (`:15-17`), access 30 min (`:20`), refresh 7 days (`:21`), bcrypt directly (`:23-34`). `get_current_user` (`:54`) is a FastAPI dependency that decodes, asserts `type == "access"`, and re-fetches the `User` row.

Frontend: `frontend/src/api/client.js:3-67` — a hand-rolled `request()` wrapper that attaches `Authorization: Bearer`, and on a 401 (excluding the refresh/login calls themselves) **transparently refreshes once and retries** (`:17-54`), falling back to a full logout. Tokens live in `localStorage` under `kws_access_token` / `kws_refresh_token` / `kws_user`.

**This refresh-and-retry flow is better than the reference repo's** (which has no refresh at all). Keep it; the new section will reuse the same `request()` function.

### 2.7 The auth gap to close

`/api/search`, `/api/schedules`, `/api/export/*`, `/api/scrape`, and the CloakBrowser routes all gate on `Depends(get_current_user)` — **17 references total** in `backend/main.py`.

**None of the `/api/config/*` mutating endpoints do.** Confirmed by signature:

```
backend/main.py:569  def add_config_keyword(entry: dict):
backend/main.py:614  def add_config_keywords_bulk(payload: dict):
backend/main.py:698  def update_config_keyword(index: int, entry: dict):
backend/main.py:737  def delete_config_keyword(index: int):
backend/main.py:756  def add_config_url(entry: dict):
backend/main.py:809  def add_config_urls_bulk(payload: dict):
backend/main.py:904  def delete_config_url(index: int):
```

All seven are **unauthenticated writes to disk**. The new `/api/ts/*` endpoints will all require auth. Retro-fitting auth onto the seven legacy endpoints is listed as an Open Question (it would break the existing frontend's Config Manager, which calls them without a token today — actually it sends one, since `request()` always attaches it if present, so the risk is low; but it is a behavior change to an existing surface and therefore needs sign-off).

### 2.8 Config files are the real source of truth for the crawl

`config/urls.json` — `{version, description, groups: {key: label}, urls: [...], defaults}`. **61 entries.** Each: `{url, label, group, type, language, notes}`. **No `id`. No `enabled`.** Identity today is *array index*, which is why the CRUD endpoints are `DELETE /api/config/urls/{index}`.

`config/keywords.json` — `{version, description, keywords: [...], groups}`. **101 entries.** Each: `{keyword, group, match_type, notes}`. No `enabled`, no URL binding.

Read directly from disk by at least four independent consumers:
- `backend/main.py:384` `get_config_urls()` and the six mutating endpoints, via `_read_config_file`/`_write_config_file` (`:66-99`, atomic temp-file + `os.replace`).
- `backend/scheduler.py:102-135` — the `source_type == "config"` branch resolves **both** files at trigger time, joining all URLs with `"\n"` and all keywords with `","` into one `SearchQuery`.
- `tools/verify_site.py:40-47` `_seed_url_for()`.
- `tools/verify_all_sites.py:230-231`.

**This multi-consumer, on-disk coupling is the single strongest argument against migrating URL storage to the DB** — see Architecture Decision AD-4.

### 2.9 Concurrency model already in place

`ThreadPoolExecutor` is used in ~10 places in `queue_manager.py`. The load-bearing one for scheduling: `process_search_query` fans **keywords** out across a pool — `:3443` (`KWDiscover`), `:3522` (`KWVPN`), `:3601` (`KWNormal`) — sized by `_kw_max_workers` (env `KS_MAX_KEYWORD_WORKERS`). Each worker runs `_process_single_keyword()` (`:2267`), which internally spawns its own crawl pool at `:2882`.

**Critical consequence for the Scheduler design:** parallelism across keywords is *already free* if multiple keywords are packed into one `SearchQuery.keyword` (comma- or JSON-list-separated — parsed at `:3263-3277`). The queue worker itself is strictly serial (one `SearchQuery` at a time, `:3773`). So "run these 5 keywords in parallel" = **one** SearchQuery with 5 keywords, **not** 5 SearchQueries.

`backend/scheduler.py` is a separate 10s-poll thread (`:175-195`) started from the same `lifespan`.

### 2.10 Frontend — no router today

`frontend/package.json`: React 18.3, Zustand 4.5, Vite 5.2. **Three runtime dependencies total** (`react`, `react-dom`, `zustand`). No router, no UI kit, no chart library, no data-fetching library.

`frontend/src/App.jsx:35-52` — a `switch (activeView)` over six strings. `frontend/src/store/appStore.js:8` holds `activeView`, persisted via Zustand `persist` but `partialize`d to only `historyList` (`:170`).

`frontend/src/components/layout/Sidebar.jsx:5-11` — a flat `NAV_ITEMS` array, **no nesting, no dropdown/accordion support**. FontAwesome icons via CSS classes (`fa-solid fa-chart-pie`), loaded globally, not as a package.

`frontend/vite.config.js` — `outDir: '../static'`, dev proxy `'/api' → localhost:8000`.

`backend/main.py` (last line) — `app.mount("/", StaticFiles(directory=static_dir, html=True), name="static")`. Because this mount is registered **last**, any explicit route declared before it wins. That is what makes AD-6's SPA-fallback route safe and surgical.

### 2.11 Classifier fields — an important gotcha for the Statistics page

`backend/postgres_integration.py:97-207` `classify_article()` returns **five** fields: `source_type`, `content_type`, `subject_theme`, `country_region`, `language`.

But the `ScrapedNews` insert at `:380-403` persists only **three** of them, and renames two:

| Classifier output | `scraped_news` column | Persisted? |
|---|---|---|
| `subject_theme` | `category` | yes (`:398`, truncated to 100) |
| `country_region` | `country` | yes (`:394`, truncated to 50) |
| `language` | `language` | yes (`:393`, truncated to 20) |
| `source_type` | — | **NO — computed and discarded** |
| `content_type` | — | **NO — computed and discarded** |

Plus `sentiment` from `analyze_sentiment()` (`:397`) and `source` = `r.domain` (`:385`).

**Therefore the Statistics page's "content analysis" section can only chart `category`, `country`, `language`, `sentiment`, and `source`** — not source type or content type, unless two columns are added to `scraped_news` (Open Question OQ-5). Do not design charts against fields that don't exist.

`ScrapedNews` full column list (`backend/postgres_integration.py:64-93`): `id, keyword, title, url (unique), source, author, published_date, scraped_date, language, country, summary, content, sentiment, category, image_url, crawl_id (UUID), status, created_at, updated_at`.

---

## 3. Reference-Repo Findings

Reference: `github.com/EuphoricDas/Social_Monitoring`, branch `binduja/dashboard`, shallow-cloned to the scratchpad.

### 3.1 The YouTube pipeline's logging (`social_media/YOUTUBE1/`)

Everything load-bearing is **one file**: `utils/PipelineRunLogger.py` (799 lines, a single class, no ORM). The three pipeline scripts each just instantiate it in `main()`.

**File layout — `logs/<YYYY>/<MM>/<pipeline_name>.log`, one file per pipeline per calendar month.** Real files on disk:

```
logs/2026/06/keyword_monitor.log            (61 lines)
logs/2026/07/keyword_monitor.log            (8480 lines)
logs/2026/07/channel_monitor.log            (2823 lines)
logs/2026/07/video_metadata_enricher.log    (7730 lines)
```

The month folder is computed from **process start time**, so a run straddling midnight on the 1st stays in the month it began.

**Rotation: none.** Plain `logging.FileHandler` in append mode. Month-foldering *is* the rotation, since the path changes on the 1st. Setup (`_create_logger`, `:105-154`):

```python
logger = logging.getLogger(self.pipeline_name)
logger.setLevel(logging.INFO)
logger.propagate = False              # keep records out of the root logger
if logger.handlers:                   # idempotent: no duplicate handlers
    return logger
log_dir = base_dir / "logs" / today.strftime("%Y") / today.strftime("%m")
log_dir.mkdir(parents=True, exist_ok=True)
formatter = logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s")
file_handler = logging.FileHandler(log_dir / f"{self.pipeline_name}.log", encoding="utf-8")
```

Three details worth copying verbatim: `propagate = False`, the `if logger.handlers: return` guard, and `_cleanup_logger()` (`:636-650`) which flushes/closes/clears handlers at the end of every `finish_*()` so a second run in the same process re-opens the file and **re-evaluates the month folder**.

**Record format:** `2026-07-01 11:51:58,220 | INFO    | ...`

**Run header** (`start()`, `:271-291`) — a 70-char `=` banner, then pipeline name, uuid4 run id, item type, **OS PID**, ISO start time. **Run footer** (`:657-800`, shared by `finish_success` / `finish_partial_success` / `finish_failed`) — the counter block:

```
| INFO    | PIPELINE FINISHED
| INFO    | Status              : PARTIAL_SUCCESS
| INFO    | Duration (seconds)  : 140
| INFO    | Items Loaded        : 27
| INFO    | Items Processed     : 27
| INFO    | Rows Collected      : 27
| INFO    | Rows Inserted       : 27
| INFO    | Duplicates Skipped  : 0
| INFO    | Warnings            : 0
| INFO    | Errors              : 2
| INFO    | Reason              : Successfully enriched 27 video(s).
```

**DB table `pipeline_runs`** — raw SQL via SQLAlchemy Core `text()`, DDL in `config/setup_db.py:65-107`:

```
id BIGSERIAL PK | run_id UUID NOT NULL UNIQUE | pipeline_name VARCHAR(100) NOT NULL
started_at TIMESTAMP NOT NULL | finished_at TIMESTAMP | duration_seconds INTEGER
status VARCHAR(20) NOT NULL | item_type VARCHAR(30)
items_loaded, items_processed, rows_inserted, duplicates_skipped,
rows_collected, video_metadata_upserted    -- INTEGER NOT NULL DEFAULT 0
warnings INTEGER DEFAULT 0 | warning_summary JSONB DEFAULT '{}'
errors   INTEGER DEFAULT 0 | error_summary   JSONB DEFAULT '{}'
status_message TEXT | created_at TIMESTAMP DEFAULT NOW()
```

Indexes on `pipeline_name`, `started_at DESC`, `status`.

**Write pattern: exactly two writes per run.** INSERT on `start()` with only 5 columns and `status='RUNNING'`; UPDATE on `finish_*()` `WHERE run_id = :run_id` with everything else. A crashed process therefore leaves a row **stuck in `RUNNING` forever — that is the intended orphan detector.**

`warning_summary` / `error_summary` are JSONB `{friendly_message: count}` — e.g. `{"Network connection failure": 3, "YouTube rate limit": 1}` — built by `map_exception()` (`:201-246`), a hand-rolled ladder mapping `OperationalError → "Database connection failed"`, `429 → "YouTube rate limit"`, etc. **This aggregation is what makes the table queryable instead of forcing a log grep** — the single best idea in the reference and worth copying exactly.

All DB writes go through `_safe_db_operation()` (`:466-492`) which **swallows every exception** and lets the run continue. Logging must never break the pipeline.

**A run = one process invocation = one logger instance = one row.** Never per keyword, never per channel. Outcome is a uniform 3-way rule (`keywordScraper_v2.py:2096-2113`):

```python
if PIPELINE_SUCCESSFUL_ITEMS == 0:      logger.finish_failed(...)
elif PIPELINE_RECOVERABLE_ERRORS > 0:   logger.finish_partial_success(...)
else:                                    logger.finish_success(...)
```

with the enricher adding `if items_loaded == 0: finish_success("No videos pending enrichment.")` — **an idle run is a SUCCESS, not a FAILURE** (109 of ~260 July runs were empty no-ops). That distinction matters for us too.

**Anti-patterns found, explicitly do not copy:**
- `set_items_processed()` logs on every call and is called **inside** the `as_completed` loop (`keywordScraper_v2.py:1986`) → 2942 of 8480 lines in one month's log are `Items processed : N` noise. **Use silent incrementers in hot loops; log totals only at finish.**
- Counter increments are **not lock-protected** despite being called from 8 worker threads. Safe by GIL accident, not design. **We must use a lock — our pools are larger.**
- The `readme.md` still documents the *old* flat `logs/*.log` layout; the year/month scheme exists only in code. Stale docs.
- `logging.basicConfig` in `video_metadata_enricher_v2.py:104-113` creates a **second, competing** flat log file. The split is an artifact, not a design. **Pick one channel.**
- `log_keyword()` / `log_video()` / `log_section()` helpers exist but are effectively dead (one call site repo-wide).

**Stack:** Python 3.11+ (actual runtime 3.14 on Windows), PostgreSQL via **SQLAlchemy Core only** (no ORM, no models file, no migration tool), schema in an idempotent `setup_db.py`. Scheduling via **APScheduler `BlockingScheduler`**, each tick `subprocess.run([sys.executable, "-m", ...])`-ing a fresh process — which is precisely why one invocation equals one run row.

### 3.2 The dashboard app (top-level `backend/` + `frontend/`)

It is a **pipeline-health/observability dashboard over 9 social platforms**. It does **not** run the scrapers — it reads the run tables and log files the scrapers write, and CRUDs the scrapers' JSON config files. That read-only-observer posture is a close match for what we want, with one difference: our dashboard **will** also trigger crawls (the Scheduler page).

**Backend:** FastAPI. Entry `backend/main.py` → CORS → `@app.on_event("startup")` → `init_db()` + alert poll task → ~20 `include_router()` calls. Layering is `routers/` (thin, HTTP only) → `services/` (all logic, **raw `text()` SQL** + JSON-file IO) → `database.py`. Pydantic request models declared **inline at the top of each router**; no `schemas/` package. **No ORM at all** — `backend/models.py` holds only response DTOs.

Endpoint families (the information architecture worth mirroring):

- `GET /api/pipeline-summary` — latest run per pipeline via `DISTINCT ON (pipeline_name)`
- `GET /api/pipeline-runs` — full history, `ORDER BY started_at DESC`
- `GET /api/platforms/<p>/overview`
- `GET .../statistics?date_range=24h|7d|30d|90d|all&pipeline=all|<name>&group_by=hour|day|week|month`
- Sources/keywords CRUD in a **uniform 5-verb shape**: `GET|POST /collection`, `PUT|DELETE /collection/{id}`, **`PATCH /collection/{id}/toggle`**
- `GET /api/logs/metadata` + `GET /api/logs?pipeline&year&month&day&hour&level&search&page`
- `GET /api/notifications/pipeline-failures`
- `GET|POST /api/alert-emails`, `PATCH|DELETE /api/alert-emails/{id}`

**There is NO scheduler anywhere.** Grepping `schedul|cron|apscheduler|celery` across the whole dashboard backend and frontend returns **zero hits**. Our Scheduler page is net-new and has no reference to mirror — but we don't need one, because `backend/scheduler.py` + `SearchSchedule` already exist here.

**Defensive pattern worth copying:** every pipeline-table query is wrapped in `try/except ProgrammingError: db.rollback(); return []`, because a given environment may not have every platform's table yet. **Missing table = empty data, not a 500.** We want the same for the `scraped_news` content-analysis queries, since the Postgres sync target may be unreachable (our own `database.py` already falls back to SQLite when it is).

**Auth:** PyJWT HS256, 24h access token, **no refresh**, `localStorage["auth_token"]`, 401 → clear token + `window.dispatchEvent(new Event("auth:unauthorized"))`. Protection applied per-router via `dependencies=[Depends(get_current_user)]` — but inconsistently, leaving `/api/pipeline-runs` effectively open. **Our existing auth is strictly better** (refresh + retry). Do not port theirs.

**Their config storage is file-based, exactly like ours** — `backend/utils/paths.py` resolves into the sibling scraper tree, and `youtube_config_service.py` does load → mutate → **assign `next_id = max(ids)+1`** → write. Record shape `{id, keyword|name, url?, channel_id?, enabled}`. **This is direct precedent for AD-4 and AD-5** (keep files, add `id` + `enabled`).

**Background work:** one homegrown asyncio loop in the startup hook (`main.py:65-88`), `ALERT_POLL_INTERVAL_SECONDS` default 300, calling `check_and_send_pipeline_failure_alerts(hours=48)`: scan run tables for `UPPER(status) NOT IN ('SUCCESS','RUNNING')` → build a synthetic dedup id `f"{platform}:{pipeline_name}:{started_at.isoformat()}"` → filter against a `sent_pipeline_alerts` ledger → email → insert into ledger. **The synthetic-dedup-key idea is the part to copy.** Caveats they hit: deprecated `@app.on_event` (not lifespan), task not cancelled on shutdown, and **per-process** — with `uvicorn --workers N` you get N racing pollers.

**Frontend stack — and this is where the mismatch is:**

| | Reference | KeywordScout | Verdict |
|---|---|---|---|
| Backend | FastAPI | FastAPI | **Same** — IA ports directly |
| ORM | none, raw SQL | SQLAlchemy ORM | Their queries don't port; their **column sets** and degradation pattern do |
| Migrations | `CREATE TABLE IF NOT EXISTS` at startup | ad hoc `ALTER TABLE` in `init_db()` | Compatible philosophies |
| Auth | PyJWT, no refresh | jose, **with** refresh | Ours is better — keep ours |
| Frontend | React 19 + **TypeScript** | React 18 + **JavaScript** | Don't port `.tsx` — retype as `.jsx` |
| Routing | react-router-dom v7 | **none** | Must add (AD-6) |
| Server state | **@tanstack/react-query v5** | **Zustand** | **Biggest delta** — see AD-7 |
| UI kit | **MUI v9 + @mui/x-data-grid** | plain CSS + hand-rolled `components/ui/*` | Don't add MUI (AD-8) |
| Charts | **Recharts v3** | none | Add Recharts (AD-9) |
| Forms | react-hook-form + zod | plain `useState` | Don't add |

**Their page/route structure** (`frontend/src/router/AppRouter.tsx`): `/login` public; everything else nested under `<RequireAuth>` → `<AppLayout>`; `/` redirects to `/dashboard`. Each platform is a nested route with `index` = Overview:

```
/dashboard                    DashboardPage.tsx        (global, cross-platform)
/youtube                      OverviewPage.tsx         (index)
/youtube/pipelines            PipelinesPage.tsx
/youtube/keywords             KeywordsPage.tsx
/youtube/channels             ChannelsPage.tsx
/youtube/logs                 LogsPage.tsx
/youtube/statistics           StatisticsPage.tsx
/settings, /settings/users, /settings/alerts
```

**Their sidebar dropdown — the piece we mirror most directly.** Four cleanly separated files:

1. `frontend/src/config/navigation.tsx` — **pure data**. `interface NavigationItem { label; icon; path?; indent?; children?: NavigationItem[] }`, and three arrays: `mainNavigation`, `platformNavigation` (each parent has **no `path`**, only `children[]` with `indent: true`), `bottomNavigation`.
2. `components/layout/Sidebar.tsx` — fixed-width box rendering `<SidebarSection title="Platforms" items={platformNavigation}/>`.
3. `components/layout/SidebarSection.tsx` — owns accordion state as **a single string** (`useState("YouTube")`), so **only one section is open at a time**; `<Collapse in={isExpanded} unmountOnExit>` wraps children; `if (!item.children) return;` makes leaves non-toggling.
4. `components/layout/SidebarItem.tsx` — `component={path ? RouterLink : "div"}`, active from `useLocation().pathname === path`, `ml: indent ? 4 : 1.5`, chevron when it has children.

**Two bugs there not to copy:** the auto-expand `useEffect` hardcodes only `/youtube` and `/linkedin`, so deep-linking to `/reddit/pipelines` leaves the section collapsed; and `TopBar` derives its title from a hardcoded `pageTitles` map that omits most platforms. **Fix both by deriving from `location.pathname` against the nav config.**

**What the Pipelines page shows:** `PipelinesPage.tsx` is 37 lines — a `PageHeader` and one MUI `<DataGrid>` (`PipelineRunsTable.tsx`) in a fixed 700px box, `pageSize: 20`, all rows fetched at once via plain `useEffect` (client-side paging, no server paging), `getRowId={row => row.started_at + row.pipeline_name}` because the API returns no id. Columns: **Pipeline** (snake_case → Title Case), **Status** (colored Chip: `SUCCESS`→success, `PARTIAL_SUCCESS`→warning, `RUNNING`→info, else error), **Started**, **Duration** (`${v} sec`), **Loaded**, **Processed**, **Inserted**, **Errors**. Their "Refresh" icon is **decorative and not clickable** — ours should actually work.

**What the Statistics page shows** (`StatisticsPage.tsx`), top to bottom — this is the template to mirror:

1. `PageHeader`
2. **Filter bar** — three selects: Date Range (24h/7d/30d/90d/All), Pipeline (hardcoded list, not fetched), Group By (Hour/Day/Week/Month). Their Refresh button is `disabled` and Export has no `onClick` — **both non-functional; ours should work or be omitted.**
3. **KPI row** — 4 cards at `md:3`: Total Videos, Total Comments, **Healthy Pipelines** rendered as `"{healthy} / {configured}"`, Failed pipelines. `"--"` while loading.
4. **Section "Pipeline Activity"** — 8/4 split: a Recharts **LineChart** (`height 340`, `strokeWidth 3`) of runs over time, beside a **donut PieChart** (`innerRadius 70`, `outerRadius 100`, `paddingAngle 4`) with exactly three slices: Healthy `#4CAF50`, Running `#FFB300`, Failed `#F44336`.
5. **Section "Content Analytics"** — two side-by-side bar charts, "Top Keywords" and "Top Channels", top 15 from the server.
6. **Section "Error Analytics"** — a literal `"Chart will be added in the next phase."` placeholder.

Every platform's stats page follows the identical skeleton: **KPI row → Pipeline Activity (line + donut) → domain distribution (2 bar charts).**

**Their CRUD page template** (`ChannelsPage.tsx` / `KeywordsPage.tsx`) is worth stealing wholesale: `PageHeader` + "Add X" button → table with `onEdit/onDelete/onToggle` → `AppDialog` for add → `AppDialog` for edit → `ConfirmDialog` for delete → `AppSnackbar` toast. Four mutations, each `onSuccess` invalidating the query key + closing + toasting.

**Their notifications** are a **TopBar popover only — there is no Notifications page.** `NotificationBell.tsx` + `usePipelineFailureNotifications.ts`: a badged bell → 360px popover listing failures (platform icon, `Platform - pipeline_name`, status chip, timestamp, `status_message`, per-item dismiss, "Mark all as seen"), polling on `refetchInterval: 45000`. **Dismissals are client-only, in `localStorage`** — no server-side read state. We will do better (server-side `read_at`), because our notifications need to survive a browser change.

---

## 4. Architecture Decisions

### AD-1 — A "pipeline run" is one `process_search_query()` invocation

**Decision.** One `PipelineRun` row per call to `process_search_query(search_id)`, regardless of caller. Not per keyword, not per domain, not per `SearchQuery` (a retried `SearchQuery` produces a *second* run row — that is intentional and desirable).

**Rationale.** Matches the reference exactly ("a run = one process invocation"). It is the only boundary where a clean start and all four terminal states already exist (`§2.2`). It makes the live app and the CLI harness produce *identical* run records with zero special-casing, which is what the user asked for.

**Consequence.** `tools/verify_all_sites.py` produces **N run rows** (one per domain subprocess), not one. A batch gets tied together by a shared `batch_id` (nullable, passed via an env var the parent sets) so the UI can group them. This is strictly better than one coarse batch row — per-domain rows are what the Pipelines page wants anyway.

### AD-2 — Log to a **single** monthly file, keyed by run id

**Decision.** `logs/<YYYY>/<MM>/<YYYY>-<MM>.log`, e.g. `logs/2026/08/2026-08.log`. One file per calendar month, **all run types appended to it**, month folder computed from process start time.

**Rationale.** The user specified this convention explicitly. It differs from the reference (which splits per `pipeline_name`) — with only two pipeline names (`crawl`, `verify_site`) a split would just create two thin files. The `pipeline_name` is carried **in each record** instead, so `grep 'verify_site'` recovers the split for free.

**Every record carries a short run id** so interleaved concurrent runs stay disentanglable:

```
2026-08-22 14:03:11,204 | INFO    | [a1b2c3d4] crawl | ...
```

This matters more here than in the reference: the reference's pipelines are single-threaded-per-process, ours runs a `ThreadPoolExecutor` over keywords, each with its own crawl pool.

**Explicitly rejected:** `RotatingFileHandler` / `TimedRotatingFileHandler`. Month-foldering *is* the rotation (per the reference), and a size-based rotator would fight the "one file per month" requirement. Add a retention/pruning job later if files get large — see OQ-3.

### AD-3 — Two new tables, not four: `pipeline_runs` + `pipeline_run_sites`

**Decision.** Run-level counters in `pipeline_runs`. Per-domain detail in `pipeline_run_sites`. **Per-keyword efficacy lives in a JSON column on `pipeline_run_sites`, not its own table.**

**Rationale.** A third `pipeline_run_keywords` table would fan out to `61 domains × 101 keywords = 6,161 rows per run` in the worst case — an unacceptable write amplification for telemetry, and a table that would dwarf `crawled_urls` within weeks. A JSON map `{keyword: match_count}` on the site row answers every question the Statistics page actually asks ("did keyword K find anything on domain D in run R?") with one column and no join.

**Trade-off accepted:** you cannot `GROUP BY keyword` in SQL across runs without JSON operators (which differ between SQLite and Postgres). Mitigation: the run-level `keyword_stats` JSON column on `pipeline_runs` pre-aggregates the same map across all domains, so the common "which keywords are dead?" question is a single-row read. If cross-run per-keyword SQL becomes genuinely necessary later, add the third table then — the JSON is a superset of what it would hold, so backfill is possible.

### AD-4 — URL storage stays **file-based** (`config/urls.json`), extended with `id` + `enabled`

**Decision.** Do **not** migrate URLs to the database. Add two fields to each entry — a stable integer `id` and a boolean `enabled` — and build the new `/api/ts/sources/*` CRUD against the file, reusing the existing atomic `_write_config_file()` helper.

**Rationale.** `config/urls.json` has **four independent consumers** (`§2.8`), two of which (`tools/verify_site.py`, `tools/verify_all_sites.py`) are standalone CLI scripts that run **outside the FastAPI process and outside any DB session**. Moving to the DB would require rewriting all four — including the verification harness that produced the 56/61 scoreboard — which is exactly the crawler-adjacent rework the lock-in forbids. The reference repo independently reached the same conclusion for the same reason (`§3.2`: their config is file-based, in the sibling scraper tree, with `next_id = max(ids)+1`).

**Backward compatibility is total:**
- `id` is assigned lazily: on first write, any entry lacking one gets `max(existing_ids, default=0) + 1`. A one-time backfill happens on first read.
- `enabled` absent is treated as `True` everywhere. No existing entry changes meaning.
- The legacy index-based endpoints (`DELETE /api/config/urls/{index}`) keep working untouched, because array order is preserved.

**The one real cost:** two clients (legacy Config Manager by index, new UI by id) writing the same file can interleave badly. Mitigated by a module-level `threading.Lock` around read-modify-write in the new service, and by the fact that both go through the same single-process FastAPI app. Cross-process collision (a `verify_site.py` run reading mid-write) is already prevented by the existing atomic `os.replace` pattern.

### AD-5 — Keyword→URL binding lives in `config/keywords.json` as `target_source_ids`

**Decision.** Extend each keyword entry with `id`, `enabled`, and `target_source_ids: []`. An **empty or absent** array means "all enabled sources" — which is both the sensible default and the "select all URLs in config" option the user asked for, requiring no special sentinel value.

**Rationale.** Symmetry with AD-4, same consumers, same backward-compat story. Putting the binding in the DB while the keywords themselves are in a file would split one concept across two stores and force a join at trigger time in `scheduler.py` — which runs in a bare thread with its own session.

**Consequence for the Scheduler:** a saved schedule that targets keyword-groups with *different* URL sets must fan out into **one `SearchQuery` per distinct URL set** (see AD-10).

### AD-6 — New section is a **new route subtree in the same SPA**, at `/ts/*`

**Decision.** Add `react-router-dom` and restructure **only `frontend/src/main.jsx`** into:

```
<BrowserRouter>
  <Routes>
    <Route path="/ts/*" element={<TrustedSourcesApp />} />
    <Route path="/*"    element={<App />} />        {/* existing, untouched */}
  </Routes>
</BrowserRouter>
```

`frontend/src/App.jsx`, `appStore.js`, `Sidebar.jsx` and every existing view are **not edited at all**. The legacy app keeps its `activeView` switch and never knows a router exists above it.

**Rationale for same-SPA over a separate app.** A separate Vite app would need: a second build output, a second static mount, a second copy of `client.js`/auth/token handling, and duplicated CSS. It would also break the shared login session unless tokens were re-plumbed. One build, two route subtrees, zero edits to existing files gets the isolation the user asked for at a fraction of the cost — and a Sonnet-driven implementation benefits enormously from not maintaining two build pipelines.

**Rationale for `BrowserRouter` over `HashRouter`.** Clean URLs, and the server-side cost is exactly one small additive route. Because `app.mount("/", StaticFiles(...))` is registered **last** in `backend/main.py` (`§2.10`), an explicit route declared before it wins:

```python
@app.get("/ts/{full_path:path}")
def serve_ts_spa(full_path: str):
    return FileResponse(os.path.join(static_dir, "index.html"))
```

This is scoped to `/ts/*` only — it cannot shadow `/api/*` or any existing static asset. Without it, a hard refresh on `/ts/pipelines` 404s.

**Risk if `react-router-dom` is unwanted:** fall back to `HashRouter` (`/#/ts/pipelines`), which needs no backend route at all. Flagged as OQ-6.

### AD-7 — State: **Zustand + a small `useApiResource` hook**, not React Query

**Decision.** A new `frontend/src/store/trustedSourcesStore.js` (separate from `appStore.js`, so the two sections cannot interfere) plus a ~40-line `useApiResource(fetcher, deps)` hook wrapping `{data, loading, error, refetch}`.

**Rationale.** This is the reference's biggest stack delta (`§3.2`): ~90% of what it calls "state" is React Query cache. Adopting React Query would add a dependency **and a second mental model** to a project that currently has three runtime deps and a hand-rolled `usePolling` hook that already does exactly this job for the live results view. For a token-constrained Sonnet implementation, one small familiar hook beats learning query keys, invalidation, and `staleTime` semantics. The pages here are read-mostly with explicit refresh buttons — the caching sophistication React Query buys is not needed.

**Explicit rule to prevent the reference's own inconsistency:** the reference bypasses React Query with raw `useEffect` on its two most important pages (Pipelines and Statistics) while using it everywhere else. **Use `useApiResource` for every server read in the new section. No raw `useEffect` fetches.**

### AD-8 — No UI kit; extend the existing hand-rolled component set

**Decision.** Build new components against `frontend/src/styles/components.css` and reuse `components/ui/{DataTable,Modal,Badge,Toggle,Pagination,Dropdown}.jsx`. Do **not** add MUI.

**Rationale.** MUI v9 + `@mui/x-data-grid` + Emotion + `@mui/x-date-pickers` would roughly quadruple the frontend bundle and introduce a theming system that fights the existing CSS-variable design (`--font-title`, etc.). The project already has a `DataTable` and a `Pagination`. The one genuine loss versus the reference is DataGrid's free column-hide/density/CSV-export toolbar — an acceptable trade, and CSV export already exists server-side via `/api/export/{id}`.

### AD-9 — Add **Recharts** (one dependency) for the Statistics page

**Decision.** Add `recharts` to `frontend/package.json`. Use exactly three chart types, matching the reference's whole vocabulary: **LineChart** (runs over time), **donut PieChart** (health mix), **BarChart** (top-N distributions).

**Rationale.** Hand-rolling SVG charts is a genuinely bad use of a token-constrained implementation budget, and it is the one place the reference's choice ports cleanly (Recharts is framework-agnostic React, no MUI coupling). One dependency, well-scoped.

**Flagged as OQ-4** since it is the only new runtime dependency besides the router.

### AD-10 — Scheduler **reuses `SearchSchedule`**; parallelism comes from packing keywords into one `SearchQuery`

**Decision.**
- Reuse the existing `SearchSchedule` table and `backend/scheduler.py` loop. No new schedule table.
- Add a new `source_type == "trusted_sources"` branch to `trigger_scheduled_search()` (`backend/scheduler.py:98-136`), **leaving the existing `"config"` branch byte-identical**.
- That branch resolves `config/keywords.json` + `config/urls.json`, groups enabled keywords by their resolved target-URL set, and emits **one `SearchQuery` per distinct URL set**, with that group's keywords comma-joined into `SearchQuery.keyword`.
- Add the three endpoints `SearchSchedule` is missing today: **toggle active**, **update**, and **run now**.

**Rationale.** `process_search_query` already fans keywords across a `ThreadPoolExecutor` (`§2.9`, `queue_manager.py:3443/3522/3601`, sized by `KS_MAX_KEYWORD_WORKERS`). So the parallel/threaded execution the user asked for is obtained by **packing keywords into one query**, not by creating many. Creating N single-keyword `SearchQuery` rows would be strictly *worse* — the queue worker is serial (`:3773`), so they'd run one after another with no parallelism at all, and each would redo discovery from scratch.

This is the single most important design point to get right, and the most likely to be implemented backwards by someone who hasn't read `§2.9`.

**"Run now"** inserts a `SearchQuery` with `status="pending"` and returns its id; the existing queue worker picks it up within 2 seconds (`:3794`). No new execution path.

### AD-11 — Notifications: server-side table, in-app delivery, dedup key

**Decision.** A `notifications` table with a `UNIQUE dedup_key`, written by the same code paths that close out a run. Delivered in-app via a bell + a list page, polled every 45s. **Email is deferred** (OQ-7).

**Rationale.** The reference's dismissals are client-only in `localStorage` (`§3.2`) — they don't survive a browser change and can't be shared across users. A `read_at` column costs nothing and fixes both. The `dedup_key` idea *is* worth copying verbatim: `f"{kind}:{entity_type}:{entity_id}"` with a unique constraint means the writer can fire naively and let the DB drop repeats (`ON CONFLICT DO NOTHING` on Postgres; a pre-`SELECT` guard on SQLite, since the dialects differ).

**Triggers** (kept deliberately small — three, all derivable from data we already produce):

| Kind | Fires when | Severity |
|---|---|---|
| `pipeline_failed` | a run closes as `FAILED` | error |
| `pipeline_partial` | a run closes as `PARTIAL_SUCCESS` | warning |
| `keyword_no_match` | a run finishes with ≥1 enabled keyword that matched **zero** articles across **all** targeted sites | warning |

`keyword_no_match` is the direct answer to the user's "verify keyword search is genuinely working" requirement, surfaced as an alert rather than something you have to go read a log for.

**Explicitly not a trigger:** "schedule fired". A successful scheduled run is normal operation; alerting on it would train users to ignore the bell. Reconsider only if the user asks (OQ-7).

### AD-12 — Logging must never break a crawl

**Decision.** Every DB write and every file write in the new logger goes through a `_safe()` wrapper that catches `BaseException`, prints to stderr, and returns. Counter mutation is guarded by a `threading.Lock`.

**Rationale.** Copied from the reference's `_safe_db_operation()` (`§3.1`) — the right call. Ours needs the lock the reference lacks, because our keyword pool is genuinely concurrent (`§2.9`) whereas theirs relied on GIL luck.

---

## 5. Database Schema

Three new tables. All follow the existing conventions in `backend/models.py`: `__table_args__ = _TABLE_ARGS` for schema qualification, `_fk()` for foreign keys, `DateTime(timezone=True)`, `default=lambda: datetime.now(timezone.utc)`.

**All three are brand-new tables, so `Base.metadata.create_all()` at `backend/database.py:137` creates them automatically. The only required edit to `init_db()` is adding them to the import list at `:136`** — no `ALTER TABLE` blocks are needed for the initial ship. ALTER guards are only needed for columns added to these tables *later*.

### 5.1 `pipeline_runs`

```python
class PipelineRun(Base):
    __tablename__ = "pipeline_runs"
    __table_args__ = (
        Index("ix_pipeline_runs_started", "started_at"),
        Index("ix_pipeline_runs_status", "status"),
        Index("ix_pipeline_runs_name_started", "pipeline_name", "started_at"),
        _TABLE_ARGS,
    )

    id                 = Column(Integer, primary_key=True, index=True)
    run_id             = Column(String(36), nullable=False, unique=True, index=True)  # uuid4 hex-with-dashes
    batch_id           = Column(String(36), nullable=True, index=True)   # groups a verify_all_sites sweep
    pipeline_name      = Column(String(64), nullable=False, index=True)  # "crawl" | "verify_site"
    trigger            = Column(String(32), nullable=False, default="manual")
                         # "manual" | "schedule" | "cli" | "retry"
    search_id          = Column(Integer, ForeignKey(_fk("search_queries.id"), ondelete="SET NULL"), nullable=True, index=True)
    schedule_id        = Column(Integer, nullable=True)     # deliberately NOT an FK (schedules are deletable)
    host               = Column(String(128), nullable=True)
    pid                = Column(Integer, nullable=True)

    started_at         = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    finished_at        = Column(DateTime(timezone=True), nullable=True)
    duration_seconds   = Column(Integer, nullable=True)
    status             = Column(String(20), nullable=False, default="RUNNING")
                         # RUNNING | SUCCESS | PARTIAL_SUCCESS | FAILED | ABORTED
    status_message     = Column(Text, nullable=True)

    # --- run-level counters (all NOT NULL DEFAULT 0) ---
    sites_total        = Column(Integer, nullable=False, default=0)  # seed URLs/domains in scope
    sites_succeeded    = Column(Integer, nullable=False, default=0)  # >=1 article extracted
    sites_failed       = Column(Integer, nullable=False, default=0)  # 0 articles AND >=1 hard error
    sites_empty        = Column(Integer, nullable=False, default=0)  # 0 articles, no error (stale site)
    urls_discovered    = Column(Integer, nullable=False, default=0)
    urls_crawled       = Column(Integer, nullable=False, default=0)
    urls_matched       = Column(Integer, nullable=False, default=0)
    urls_skipped       = Column(Integer, nullable=False, default=0)
    urls_failed        = Column(Integer, nullable=False, default=0)
    duplicates_skipped = Column(Integer, nullable=False, default=0)
    rows_synced        = Column(Integer, nullable=False, default=0)  # into news_media.scraped_news

    keywords_total     = Column(Integer, nullable=False, default=0)
    keywords_with_hits = Column(Integer, nullable=False, default=0)
    keywords_zero_hits = Column(Integer, nullable=False, default=0)

    warnings           = Column(Integer, nullable=False, default=0)
    errors             = Column(Integer, nullable=False, default=0)
    warning_summary    = Column(Text, nullable=True)  # JSON {friendly_msg: count}
    error_summary      = Column(Text, nullable=True)  # JSON {friendly_msg: count}
    keyword_stats      = Column(Text, nullable=True)  # JSON {keyword: total_matches_across_all_sites}

    log_file           = Column(Text, nullable=True)  # relative, e.g. "logs/2026/08/2026-08.log"
    created_at         = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
```

Notes:
- `warning_summary` / `error_summary` / `keyword_stats` are `Text` holding JSON, **not** `JSONB`. Reason: the app DB may be SQLite (`§2.5`), which has no JSONB. The reference could use JSONB because it is Postgres-only. Serialize with `json.dumps(..., ensure_ascii=False)`; deserialize defensively in the API layer.
- `schedule_id` is intentionally **not** a foreign key — schedules are hard-deleted by `DELETE /api/schedules/{id}` and we don't want that to cascade away run history.
- `search_id` uses `ondelete="SET NULL"` for the same reason: `DELETE /api/search/{id}` cascade-deletes `CrawledURL` rows (`models.py:61`) and must not take run history with it.
- **A row stuck in `RUNNING` is the orphan detector** (copied from the reference). `recover_stuck_jobs()` in `backend/main.py:165` should close these out on startup — see Phase 2.

### 5.2 `pipeline_run_sites`

One row per (run, domain).

```python
class PipelineRunSite(Base):
    __tablename__ = "pipeline_run_sites"
    __table_args__ = (
        UniqueConstraint("run_id", "domain", name="uq_pipeline_run_sites_run_domain"),
        Index("ix_pipeline_run_sites_domain", "domain"),
        _TABLE_ARGS,
    )

    id               = Column(Integer, primary_key=True, index=True)
    run_id           = Column(String(36), nullable=False, index=True)   # -> pipeline_runs.run_id
    domain           = Column(String(255), nullable=False)
    seed_url         = Column(Text, nullable=True)
    source_id        = Column(Integer, nullable=True)   # config/urls.json entry id (AD-4)

    adapter_used     = Column(String(64), nullable=True)  # "wordpress"|"declarative"|... NULL = generic pipeline
    transport_notes  = Column(Text, nullable=True)        # e.g. "warp", "cloakbrowser", "vpn:singapore"

    started_at       = Column(DateTime(timezone=True), nullable=True)
    finished_at      = Column(DateTime(timezone=True), nullable=True)
    duration_seconds = Column(Integer, nullable=True)

    status           = Column(String(20), nullable=False, default="RUNNING")
                       # RUNNING | SUCCESS | EMPTY | FAILED
    urls_discovered  = Column(Integer, nullable=False, default=0)
    urls_crawled     = Column(Integer, nullable=False, default=0)
    urls_matched     = Column(Integer, nullable=False, default=0)
    urls_failed      = Column(Integer, nullable=False, default=0)
    articles_stored  = Column(Integer, nullable=False, default=0)

    keyword_matches  = Column(Text, nullable=True)  # JSON {keyword: match_count} — AD-3
    error_message    = Column(Text, nullable=True)
    created_at       = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
```

`status` semantics, chosen to distinguish "broken" from "nothing new to say" — the exact distinction `SITE_STATUS.md` cares about:
- `SUCCESS` — ≥1 article stored.
- `EMPTY` — 0 articles, no hard error. A stale-but-healthy site (`mmbiztoday.com`, `freebalochistan.com`). **Not** an alert.
- `FAILED` — 0 articles **and** ≥1 hard error. **Is** an alert.

### 5.3 `notifications`

```python
class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_notifications_dedup_key"),
        Index("ix_notifications_created", "created_at"),
        Index("ix_notifications_read", "read_at"),
        _TABLE_ARGS,
    )

    id          = Column(Integer, primary_key=True, index=True)
    dedup_key   = Column(String(512), nullable=False)   # "{kind}:{entity_type}:{entity_id}"
    kind        = Column(String(64), nullable=False, index=True)
                  # pipeline_failed | pipeline_partial | keyword_no_match
    severity    = Column(String(16), nullable=False, default="info")   # info | warning | error
    title       = Column(String(255), nullable=False)
    body        = Column(Text, nullable=True)
    entity_type = Column(String(32), nullable=True)   # "pipeline_run" | "keyword" | "source"
    entity_id   = Column(String(128), nullable=True)
    link_path   = Column(String(255), nullable=True)  # e.g. "/ts/pipelines?run=<uuid>"
    read_at     = Column(DateTime(timezone=True), nullable=True)
    created_at  = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), index=True)
```

Read state is **global, not per-user** (single-tenant tool today). If per-user is wanted, that becomes a `notification_reads(notification_id, user_id, read_at)` join table — flagged as OQ-8, not built now.

### 5.4 Config-file schema additions (not DB)

`config/urls.json` — each entry gains:
```json
{ "id": 1, "enabled": true }
```
`config/keywords.json` — each entry gains:
```json
{ "id": 1, "enabled": true, "target_source_ids": [] }
```
Both backfilled lazily on first read; absent `enabled` reads as `true`; absent/empty `target_source_ids` means all enabled sources (AD-5).

### 5.5 Required `init_db()` edit

`backend/database.py:136` — extend the existing import so `create_all` sees the new tables:

```python
from backend.models import (User, SearchQuery, CrawledURL, SearchSchedule, KeywordProgress,
                            PipelineRun, PipelineRunSite, Notification)   # <-- three added
```

No `ALTER TABLE` guards required for the initial ship (`§2.5`). If a column is added to one of these tables in a later phase, add a guard in the same style as the ~20 existing ones.

---

## 6. Logging Design

New module: **`backend/pipeline_logger.py`** (new file, no edits to existing logging config).

### 6.1 Path convention

```
<repo_root>/logs/<YYYY>/<MM>/<YYYY>-<MM>.log
```

Concretely: `logs/2026/08/2026-08.log`. Directory created with `mkdir(parents=True, exist_ok=True)`. Month derived from **process/run start time**, so a run crossing midnight on the 1st stays in the month it began (matching the reference).

`.gitignore` already has `*.log` twice (lines 58, 138), so log content is ignored automatically. Add `logs/` to `.gitignore` explicitly for clarity — or add `logs/.gitkeep` with a negation if the empty directory should be tracked. Cosmetic; either is fine.

### 6.2 Handler setup

Mirrors the reference's `_create_logger()` (`§3.1`), with our own path shape:

```python
logger = logging.getLogger("keywordscout.pipeline")
logger.setLevel(logging.INFO)
logger.propagate = False          # do NOT double-write to main.py's console root handler
if not logger.handlers:           # idempotent guard
    handler = logging.FileHandler(month_path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s"))
    logger.addHandler(handler)
```

- **`propagate = False` is mandatory.** `backend/main.py:30` sets a root console handler; without this every pipeline record would also spam the console, and `queue_manager.py` already prints heavily.
- **`_cleanup_logger()` on every `finish_*()`** — flush, close, `handlers.clear()`. This is what makes the month folder re-evaluate on the next run in a long-lived process (the FastAPI app runs for weeks; without this, a server started in July would still be writing to `logs/2026/07/` in August).
- **No console handler on this logger.** One channel only — the reference's dual-channel split was an artifact, not a design (`§3.1`).

### 6.3 Record format

```
%(asctime)s | %(levelname)-7s | %(message)s
```

with every message emitted by the logger wrapper prefixed `[<run_id[:8]>] <pipeline_name> | `:

```
2026-08-22 14:03:11,204 | INFO    | [a1b2c3d4] crawl | SITE  eastmojo.com  adapter=wordpress  matched=744  in 61s
```

Prefixing in the wrapper (rather than a custom `LogRecord` factory or a `LoggerAdapter`) keeps it simple and keeps the format string identical to the reference's.

### 6.4 What gets written, and when

| Event | Trigger | Level |
|---|---|---|
| **Run header** | `start()` | INFO |
| **Site start** | one per seed domain entering the pipeline | INFO |
| **Site finish** | one per domain, with counters + duration | INFO / WARNING if `FAILED` |
| **Keyword efficacy block** | once at run end, one line per keyword | INFO / WARNING if zero hits |
| **Warning** | `warning()` — increments counter + `warning_summary` | WARNING |
| **Error** | `error()` / `exception()` — increments counter + `error_summary` | ERROR |
| **Run footer** | any `finish_*()` | INFO |

**Run header** (mirrors the reference's banner):

```
======================================================================
PIPELINE STARTED
======================================================================
Pipeline    : crawl
Run ID      : a1b2c3d4-...-...
Trigger     : schedule
Search ID   : 412
Host / PID  : DESKTOP-XYZ / 31184
Sites       : 61
Keywords    : 12
Started     : 2026-08-22T14:03:11.204+00:00
```

**Per-site line** — one per domain, the operationally useful one:

```
SITE  eastmojo.com | status=SUCCESS adapter=wordpress discovered=1204 crawled=812 matched=744 failed=3 | 61s
SITE  mizzima.com  | status=FAILED  adapter=-          discovered=0    crawled=0   matched=0   failed=1 | 12s | Cloudflare challenge
SITE  mmbiztoday.com | status=EMPTY adapter=wordpress discovered=88  crawled=88  matched=0   failed=0 | 34s | no content in window
```

**Keyword efficacy block** — this is the piece the user specifically asked for ("verify keyword search is genuinely working, not just crawling"):

```
----------------------------------------------------------------------
KEYWORD EFFICACY (12 keywords over 61 sites)
----------------------------------------------------------------------
  'maritime security'  : 214 matches across 31/61 sites
  'Belt and Road'      :  88 matches across 12/61 sites
  'CPEC'               :   0 matches across  0/61 sites      <-- ZERO
Keywords with hits : 11 / 12
Keywords zero hits : 1  ('CPEC')
```

Any keyword with zero hits is logged at **WARNING**, counted into `keywords_zero_hits`, and raises a `keyword_no_match` notification (AD-11). This directly addresses the known `config/keywords.json` problem documented in `CLAUDE.md` — entries that are site-*description* prose and can never match under `match_type: "phrase"`. Once this ships, those become visible instead of silently producing zeros.

**Run footer:**

```
======================================================================
PIPELINE FINISHED
======================================================================
Status              : PARTIAL_SUCCESS
Duration (seconds)  : 1841
Sites   total/ok/empty/failed : 61 / 54 / 5 / 2
URLs discovered/crawled/matched/skipped/failed : 18402 / 12119 / 3044 / 8901 / 174
Duplicates skipped  : 612
Rows synced         : 3044
Keywords with hits  : 11 / 12
Warnings            : 8
Errors              : 2
Reason              : 2 site(s) failed: mizzima.com, bdnews24.com
======================================================================
```

### 6.5 Counter API — silent incrementers vs. logging setters

**The reference's single worst bug** was a setter that logs, called inside an `as_completed` loop, producing 2942 noise lines in one month (`§3.1`). Avoid structurally:

- `incr_*(n=1)` methods are **always silent** and **always lock-guarded**. Use these in hot paths.
- There are **no logging setters**. The only things that write to the file are: `start()`, `site_start()`, `site_finish()`, `warning()`, `error()`, `exception()`, and `finish_*()`.
- Totals are logged exactly once, in the footer.

```python
self._lock = threading.Lock()
def incr(self, field: str, n: int = 1) -> None:
    with self._lock:
        self._counters[field] = self._counters.get(field, 0) + n
```

### 6.6 Exception mapping

Port the reference's `map_exception()` ladder (`§3.1`), retargeted at our failure modes, so `error_summary` aggregates into a handful of readable buckets instead of thousands of distinct tracebacks:

| Match | Friendly bucket |
|---|---|
| `requests.exceptions.SSLError` | `SSL certificate verification failed` |
| `requests.exceptions.ConnectTimeout` / `ReadTimeout` | `Network timeout` |
| `requests.exceptions.ConnectionError` / DNS failure | `Host unreachable` |
| HTTP 403 / `cf-mitigated` / `challenge-platform` | `Blocked by WAF / Cloudflare challenge` |
| HTTP 429 | `Rate limited` |
| `sqlalchemy.exc.OperationalError` containing `locked` | `Database locked` |
| `sqlalchemy.exc.OperationalError` (other) | `Database connection failed` |
| `TimeoutError` from the crawl-task watchdog | `Crawl task watchdog timeout` |
| anything else | `type(exc).__name__` |

Tracebacks are written **one `logger.error()` call per line** so every line carries a timestamp prefix — the reference's own current fix for its earlier unparseable multi-line dumps.

### 6.7 Where it hooks in

**`backend/queue_manager.py::process_search_query`** — five additive touch points, none altering control flow:

| Location | Call |
|---|---|
| after `query.status = "processing"` / `db.commit()` (`~:3258`) | `run = PipelineRunLogger(pipeline_name="crawl", search_id=search_id, trigger=...); run.start()` |
| the four terminal branches (`:3662`, `:3677`, `:3693`, `:3712`) | `run.finish_aborted()` / `finish_success()` or `finish_partial_success()` / `finish_failed()` / `finish_failed()` |
| `finally` block (`:3756`) | `run.close()` — belt-and-braces, no-op if already finished |

Per-site rows are best populated **at the end of the run** by a single `GROUP BY domain, status` query over `CrawledURL` for that `search_id` (`§2.3`), rather than by threading a logger handle down through `_process_single_keyword` → `crawl_url_task`. **This is deliberate and important:** it keeps instrumentation entirely out of the hot, concurrent, load-bearing crawl path, satisfying the lock-in constraint with a single read-only query. Per-site *timing* is the one thing this can't recover; accept coarse timing (or capture start/finish only at the seed-dispatch level, which is outside the crawl path) rather than instrumenting the inner loop.

`adapter_used` comes from the `try_adapter_crawl()` return value at the dispatch site (`queue_manager.py:3343`) — a `None` return already means "no adapter" (`§2.4`), so recording it is a one-line addition in the existing `_dispatch_seed` closure.

**`tools/verify_site.py`** — wrap `run_verification()`: `start()` before `process_search_query(search_id)` (`:130`), `finish_*()` after scoring (`:138-155`), mapping `result["passed"]` to `SUCCESS` / `PARTIAL_SUCCESS`. Since `verify_site.py` calls `process_search_query` directly, **an outer run would nest inside the inner `crawl` run** — resolve by having `PipelineRunLogger` accept `pipeline_name="verify_site"` and having `process_search_query` skip creating its own run when an ambient run is already active (a module-level `contextvars.ContextVar` holding the current run, checked at `start()`). Simple, and avoids double-counting.

**`tools/verify_all_sites.py`** — generate one `batch_id` (uuid4) in `main()` and pass it to each subprocess via an env var (e.g. `KS_PIPELINE_BATCH_ID`), which `PipelineRunLogger` reads in its constructor. No other change; each domain's subprocess already produces its own run row (AD-1).

### 6.8 Configuration

Following the established `KS_*` convention (28 such vars exist today):

| Var | Default | Meaning |
|---|---|---|
| `KS_PIPELINE_LOG_DIR` | `<repo>/logs` | Root of the year/month tree |
| `KS_PIPELINE_LOG_ENABLED` | `true` | Master off switch |
| `KS_PIPELINE_DB_LOG_ENABLED` | `true` | Write `pipeline_runs` rows (file logging independent) |
| `KS_PIPELINE_BATCH_ID` | unset | Set by `verify_all_sites.py` for its children |

---

## 7. Backend API Design

All new endpoints live under **`/api/ts/`** (Trusted Sources) so they cannot collide with anything existing. All require `Depends(get_current_user)`. All get a `@limiter.limit(...)` decorator matching existing conventions (30/min for GET, 10/min for mutations; the one polling endpoint gets 300/min like `/api/results/{id}`).

**Structural decision:** put these in a **new file, `backend/routers/trusted_sources.py`**, included via `app.include_router(ts_router, prefix="/api/ts", dependencies=[Depends(get_current_user)])`. `backend/main.py` is already ~1400 lines of flat `@app.*` decorators; adding ~30 more would make it unmaintainable. The reference uses exactly this routers/services split (`§3.2`). **This requires creating `backend/routers/__init__.py`** — a new package, no existing file moved. Do **not** refactor existing routes into it; that's out of scope.

Learn from the reference's mistake (`§3.2`): its prefixes are inconsistent, with some routers landing outside `/api` entirely. **Every route here is declared prefix-less in the router and gets its full prefix once, at `include_router`.**

### 7.1 Pipelines

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/ts/pipelines/runs` | Paginated run history. Params: `page`, `limit`, `status`, `pipeline_name`, `trigger`, `date_from`, `date_to`, `batch_id`. **Server-side paging** (unlike the reference, which fetches all rows). |
| GET | `/api/ts/pipelines/runs/{run_id}` | One run + its `pipeline_run_sites` rows + parsed JSON summaries. |
| GET | `/api/ts/pipelines/summary` | Latest run per `pipeline_name` (the reference's `DISTINCT ON`; on SQLite use a `max(started_at)` correlated subquery — **must work on both engines**). |
| GET | `/api/ts/pipelines/health` | `{healthy, running, failed, configured}` — feeds the donut + the "Healthy Pipelines" KPI. |
| GET | `/api/ts/pipelines/runs/{run_id}/log` | Tail of that run's log lines, filtered by `[run_id[:8]]` from the month file. Params: `level`, `search`, `limit`. |

### 7.2 Sources (URL CRUD) — the reference's 5-verb shape

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/ts/sources` | All entries + `groups` map. Backfills `id`/`enabled` on read. |
| POST | `/api/ts/sources` | Add. Assigns `id = max(ids)+1`. Validates URL scheme. |
| PUT | `/api/ts/sources/{id}` | Update label/group/type/language/notes/url. |
| DELETE | `/api/ts/sources/{id}` | Remove by **stable id**, not index. |
| PATCH | `/api/ts/sources/{id}/toggle` | Flip `enabled`. |
| POST | `/api/ts/sources/bulk` | Bulk add (reuse the existing validation in `main.py:809`). |
| GET | `/api/ts/sources/{id}/health` | Last N runs for this domain from `pipeline_run_sites` — per-source health sparkline. |

### 7.3 Keywords

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/ts/keywords` | All entries + groups. Backfills `id`/`enabled`/`target_source_ids`. |
| POST | `/api/ts/keywords` | Add, with optional `target_source_ids`. |
| PUT | `/api/ts/keywords/{id}` | Update text/match_type/group/notes/targets. |
| DELETE | `/api/ts/keywords/{id}` | Remove by stable id. |
| PATCH | `/api/ts/keywords/{id}/toggle` | Flip `enabled`. |
| PUT | `/api/ts/keywords/{id}/targets` | Set the URL selection. Body `{"source_ids": [...]}` or `{"all": true}` → stores `[]`. |
| GET | `/api/ts/keywords/efficacy` | Per-keyword match totals over the last N runs, from `pipeline_runs.keyword_stats`. **Backs the "is keyword search working?" view.** |

### 7.4 Scheduler

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/ts/schedules` | List `SearchSchedule` rows with a decoded `config_json` and a resolved plan preview. |
| POST | `/api/ts/schedules` | Create with `source_type: "trusted_sources"`. Body: `{frequency, hour, minute, weekday?, day?, keyword_ids[], engine, match_type}`. |
| PUT | `/api/ts/schedules/{id}` | Update. **New capability — no update endpoint exists today.** |
| PATCH | `/api/ts/schedules/{id}/toggle` | Flip `active`. **New — `SearchSchedule.active` exists (`models.py:115`) but nothing can set it.** |
| DELETE | `/api/ts/schedules/{id}` | Delete (can delegate to existing logic). |
| POST | `/api/ts/schedules/{id}/run-now` | Materialize the plan into `SearchQuery` rows immediately, `status="pending"`. Returns `{search_ids: [...]}`. |
| GET | `/api/ts/schedules/{id}/runs` | Runs produced by this schedule (`pipeline_runs.schedule_id`). |
| GET | `/api/ts/schedules/preview` | Dry-run the fan-out: given keyword ids, return the `SearchQuery` grouping that *would* be created, without creating it. |

`/preview` exists because AD-10's grouping-by-URL-set is non-obvious to users; showing "this creates 2 queries: 8 keywords × 61 sites, and 3 keywords × 12 sites" prevents surprise.

### 7.5 Statistics

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/ts/stats/overview` | KPI row: `articles_total`, `articles_window`, `sources_enabled`, `sources_healthy`, `keywords_enabled`, `pipelines_healthy`, `pipelines_failed`. |
| GET | `/api/ts/stats/timeseries` | Runs + articles over time. Params `date_range=24h|7d|30d|90d|all`, `group_by=hour|day|week|month` (**same param vocabulary as the reference**). |
| GET | `/api/ts/stats/sources` | Top-N sources by articles collected. |
| GET | `/api/ts/stats/keywords` | Top-N keywords by matches. |
| GET | `/api/ts/stats/content` | **Content analysis.** Distributions over `scraped_news`: `category` (= subject_theme), `country` (= country_region), `language`, `sentiment`. |

**Critical implementation note for `/stats/content`** (see `§2.11`): these come from `news_media.scraped_news` via `backend/postgres_integration.py`'s engine — a **different database** from the app DB, which may be unreachable (the app falls back to SQLite by design). Wrap every query in the reference's degradation pattern:

```python
try:
    ...
except (ProgrammingError, OperationalError, SQLAlchemyError):
    db.rollback()
    return {"available": False, "reason": "sync target unreachable", "data": []}
```

**Missing/unreachable table returns empty data with an `available: false` flag, never a 500.** The frontend renders "Content analysis unavailable — Postgres sync target not reachable" instead of an error toast. And do **not** build charts for `source_type` / `content_type`: they are computed and discarded (`§2.11`).

### 7.6 Notifications

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/ts/notifications` | Params `unread_only`, `limit`, `kind`. Rate limit 300/min (polled every 45s). |
| GET | `/api/ts/notifications/count` | `{unread: n}` — cheap badge poll. |
| PATCH | `/api/ts/notifications/{id}/read` | Mark one read. |
| POST | `/api/ts/notifications/read-all` | Mark all read. |
| DELETE | `/api/ts/notifications/{id}` | Dismiss permanently. |

### 7.7 One additive route in `backend/main.py`

The SPA fallback from AD-6, declared **before** the `app.mount("/")` line:

```python
@app.get("/ts/{full_path:path}", include_in_schema=False)
def serve_ts_spa(full_path: str):
    return FileResponse(os.path.join(static_dir, "index.html"))
```

---

## 8. Frontend Design

### 8.1 File layout (all new; nothing existing is edited except `main.jsx`)

```
frontend/src/
  main.jsx                          <-- ONLY existing file modified (adds BrowserRouter)
  trusted/
    TrustedSourcesApp.jsx           route table + <RequireAuth> + layout
    config/navigation.js            pure-data nav tree (mirrors the reference)
    layout/
      TSLayout.jsx                  sidebar + topbar + <Outlet/>
      TSSidebar.jsx
      TSSidebarSection.jsx          accordion (one open at a time)
      TSSidebarItem.jsx
      TSTopBar.jsx                  title from route + NotificationBell + user menu
      NotificationBell.jsx
    pages/
      DashboardPage.jsx
      OverviewPage.jsx
      PipelinesPage.jsx
      PipelineRunDetailPage.jsx
      SourcesPage.jsx
      KeywordsPage.jsx
      SchedulerPage.jsx
      StatisticsPage.jsx
      NotificationsPage.jsx
    components/
      StatCard.jsx  StatusChip.jsx  RunsTable.jsx  SectionHeader.jsx
      ChartCard.jsx  ConfirmDialog.jsx  FormDialog.jsx  Snackbar.jsx
      SourceSelector.jsx            multi-select + "Select all"
    hooks/
      useApiResource.js             {data, loading, error, refetch}
      useNotifications.js           45s poll
    api/tsClient.js                 wraps the EXISTING request() from ../../api/client.js
    store/trustedSourcesStore.js    Zustand: filters, dialog state, snackbar
    styles/trusted.css
```

### 8.2 Routes

```
/ts                       → redirect to /ts/dashboard
/ts/dashboard             DashboardPage
/ts/sources               (index → overview)
/ts/sources/overview      OverviewPage
/ts/sources/pipelines     PipelinesPage
/ts/sources/pipelines/:runId  PipelineRunDetailPage
/ts/sources/urls          SourcesPage        (URL CRUD)
/ts/sources/keywords      KeywordsPage
/ts/sources/scheduler     SchedulerPage
/ts/sources/statistics    StatisticsPage
/ts/notifications         NotificationsPage
*                         → redirect to /ts/dashboard   (the reference forgot this)
```

Nav tree — "Trusted Sources" is a **parent with no `path`**, only children (the reference's exact pattern):

```js
export const mainNav = [{ label: 'Dashboard', icon: 'fa-chart-pie', path: '/ts/dashboard' }]
export const sectionNav = [{
  label: 'Trusted Sources', icon: 'fa-shield-halved',
  children: [
    { label: 'Overview',   icon: 'fa-gauge',           path: '/ts/sources/overview',   indent: true },
    { label: 'Pipelines',  icon: 'fa-diagram-project', path: '/ts/sources/pipelines',  indent: true },
    { label: 'URLs',       icon: 'fa-link',            path: '/ts/sources/urls',       indent: true },
    { label: 'Keywords',   icon: 'fa-tags',            path: '/ts/sources/keywords',   indent: true },
    { label: 'Scheduler',  icon: 'fa-calendar-days',   path: '/ts/sources/scheduler',  indent: true },
    { label: 'Statistics', icon: 'fa-chart-line',      path: '/ts/sources/statistics', indent: true },
  ],
}]
```

**Fix both reference sidebar bugs (`§3.2`):** derive the expanded section from `useLocation().pathname` matched against child paths (not a hardcoded label list), and derive the TopBar title the same way (not a hardcoded map).

### 8.3 Auth

`<RequireAuth>` wraps everything under `/ts`. It reads `isAuthenticated` from the **existing** `appStore` — so a user logged into the legacy app is already logged into the new section, and vice versa. Unauthenticated → render the existing `<LoginView/>` (do not build a second login form).

`tsClient.js` imports and reuses the existing `request()` from `frontend/src/api/client.js`, inheriting the Bearer attach + 401-refresh-and-retry for free (`§2.6`). **Do not write a second fetch wrapper.**

### 8.4 Page contents

**Dashboard** (`/ts/dashboard`) — 5 stat cards (Sources Enabled, Articles Collected, Pipelines Healthy, Runs Today, Unread Alerts), a system-status strip of chips (`Running (n)` / `Success (n)` / `Partial (n)` / `Failed (n)`), and the 10 most recent runs. Mirrors the reference's global dashboard — but **each card loads independently**; do not early-return "Loading..." if any one request is pending (an explicit reference bug, `§3.2`).

**Overview** (`/ts/sources/overview`) — health banner, 4 metric cards, then a card per source: domain, status chip, last run, and articles/errors. This is `SITE_STATUS.md` rendered live.

**Pipelines** — filter bar (status, pipeline, date range) + `RunsTable`. Columns mirroring the reference: Pipeline, Status chip (`SUCCESS`→green, `PARTIAL_SUCCESS`→amber, `RUNNING`→blue, `FAILED`→red, `ABORTED`→grey), Started, Duration, Sites ok/total, URLs matched, Errors. **Server-side paging** via `?page&limit`. Row click → detail page. A **working** refresh button (the reference's is decorative).

**Pipeline run detail** (`/ts/sources/pipelines/:runId`) — header with status/duration/trigger, the counter block, `error_summary`/`warning_summary` as bucket-count chips, a keyword-efficacy table (zero-hit rows highlighted), a per-site table from `pipeline_run_sites`, and a log tail from `/runs/{run_id}/log`.

**URL CRUD** (`/ts/sources/urls`) — reuse the reference's CRUD template (`§3.2`): header + "Add URL" → table (URL, Label, Group, Type, Language, Enabled toggle, actions) → add dialog → edit dialog → confirm-delete → toast. Group filter + text search. Bulk-enable/disable. Rendered from `GET /api/ts/sources`.

**Keywords** (`/ts/sources/keywords`) — same template, plus a **Targets** column showing "All sources" or "12 selected", opening `SourceSelector` (grouped checkbox list, "Select all in config", per-group select-all, search box). An **Efficacy** column from `/keywords/efficacy` showing recent match counts, with a warning icon on zero-hit keywords — which is where the `keywords.json` prose-entry problem becomes visible.

**Scheduler** (`/ts/sources/scheduler`) — create form (frequency, time, weekday/day, keyword multi-select, engine, match type), a **plan preview** panel calling `/schedules/preview` that states plainly *"This will create 2 crawl jobs: Job 1 — 8 keywords across 61 sources; Job 2 — 3 keywords across 12 sources. Keywords within each job run in parallel."* (making AD-10's threading model visible), and a schedules table with Active toggle, Last Run, Next Run, Run Now, Edit, Delete. Below it, runs produced by the selected schedule, polled while any is `RUNNING`.

**Statistics** — mirrors the reference's skeleton exactly (`§3.2`):
1. Filter bar: Date Range (24h/7d/30d/90d/All), Pipeline, Group By (Hour/Day/Week/Month). **Working** refresh.
2. KPI row: Articles Collected, Sources Healthy (`"{healthy} / {configured}"`), Keywords With Hits, Failed Pipelines.
3. Section "Pipeline Activity": LineChart (runs over time) + donut PieChart (Healthy `#4CAF50` / Running `#FFB300` / Failed `#F44336`).
4. Section "Collection Analytics": two BarCharts — Top Sources, Top Keywords.
5. Section "Content Analysis": distributions over `category`, `country`, `language`, `sentiment` from `/stats/content` — **rendering an "unavailable" state when `available: false`** (`§7.5`). No source-type/content-type charts (`§2.11`).

Skip the reference's "Chart will be added in the next phase" placeholder — ship sections that work.

**Notifications** — bell in the topbar with an unread badge polling `/notifications/count` every 45s, opening a popover of the 10 most recent; plus a full page with filters and mark-all-read. Unlike the reference, read state is **server-side** (AD-11), so it survives a browser change.

### 8.5 Dependencies to add

```json
"react-router-dom": "^6.26.0",
"recharts": "^2.12.0"
```

Two additions, both justified (AD-6, AD-9). Nothing else. React 18 is current — **do not** pull react-router v7 patterns that assume React 19.

---

## 9. Concurrency / Threading Design

### 9.1 The rule

**Keyword-level parallelism already exists. Do not build a second concurrency model.**

`process_search_query` fans keywords across a `ThreadPoolExecutor` at `queue_manager.py:3443` / `:3522` / `:3601`, sized by `_kw_max_workers` (`KS_MAX_KEYWORD_WORKERS`), and each worker's `_process_single_keyword` opens its own crawl pool at `:2882` (`KS_FAST_WORKERS` / `KS_SELENIUM_WORKERS`, with per-domain rate limiting via `KS_DOMAIN_RATE_LIMIT`).

The queue worker is **strictly serial** — one `SearchQuery` at a time (`:3773`).

**Therefore:**

| Goal | Correct approach | Wrong approach |
|---|---|---|
| Run 5 keywords in parallel | **One** `SearchQuery`, `keyword = "a,b,c,d,e"` | 5 `SearchQuery` rows |
| Run 2 different URL sets | 2 `SearchQuery` rows (unavoidable — `direct_urls` is per-query) | one query with a union |

`process_search_query` already parses comma-, newline-, and JSON-list-separated keywords (`:3263-3277`), so packing needs no parser change.

### 9.2 Schedule fan-out algorithm

In the new `source_type == "trusted_sources"` branch of `trigger_scheduled_search()`:

```
1. Load config/keywords.json + config/urls.json.
2. keywords = [k for k in keywords if k.enabled and k.id in schedule.keyword_ids]
3. For each keyword, resolve its URL set:
     target_source_ids empty/absent -> all enabled sources
     else                           -> enabled sources whose id is in the list
4. Group keywords by the frozenset of resolved URLs.
5. For each group, insert ONE SearchQuery:
     keyword      = ",".join(group keywords)
     direct_urls  = "\n".join(sorted(url set))
     source_type  = "direct"
     status       = "pending"
6. Advance schedule.next_run via the existing calculate_next_run().
```

Step 4 is what makes N keywords over the same 61 sites collapse into one parallel job instead of N serial ones.

### 9.3 Not changing

- The queue worker stays single-job. Running two `SearchQuery` rows concurrently would multiply live Selenium/CloakBrowser/VPN usage and contend on the SQLite writer — the exact resource strain documented in `CLAUDE.md` (orphaned `chrome.exe`, "Memory Compression", batch runs dying).
- **No new thread pools.** The scheduler thread inserts rows and returns; it does not crawl.
- The notification writer runs **inside** `finish_*()`, on the thread already closing the run — no poller needed for the three triggers in AD-11. (Contrast with the reference's separate 5-minute asyncio poller, which exists only because its dashboard doesn't run the pipelines.)

### 9.4 Thread safety of the logger

`PipelineRunLogger` is constructed once per run on the `process_search_query` thread but its `incr()` may be called from keyword-pool threads. **All counter mutation is `threading.Lock`-guarded** (`§6.5`) — explicitly fixing the reference's unguarded `+=` (`§3.1`). `logging` handlers are already thread-safe.

### 9.5 SQLite writer contention

`pipeline_runs` gets **2 writes per run** (INSERT at start, UPDATE at finish) and `pipeline_run_sites` gets one bulk insert at the end. That is negligible against the thousands of `CrawledURL` writes a run already performs — a deliberate consequence of the "aggregate at the end, don't instrument the hot loop" choice in `§6.7`.

The standing warning in `CLAUDE.md` still applies to *humans*: **do not run `verify_site.py` concurrently with the app against the same `keywordscout.db`.** Nothing here changes that.

---

## 10. Phased Implementation Plan

Ten phases. Each ends with a working app. **Do not start a phase whose Open Questions are unanswered.**

---

### Phase 0 — Data model (backend only, no behavior change)

**Blocked on:** OQ-1 (table names/scope).

- [ ] `backend/models.py` — add `PipelineRun`, `PipelineRunSite`, `Notification` exactly as in `§5`. Follow existing conventions: `_TABLE_ARGS`, `_fk()`, `DateTime(timezone=True)`, `default=lambda: datetime.now(timezone.utc)`.
- [ ] `backend/database.py:136` — add the three classes to the `from backend.models import ...` line so `create_all` registers them.
- [ ] Verify: start the app, confirm the three tables exist in both SQLite and (if reachable) Postgres under `news_media`.
- [ ] Confirm no existing table was altered.

**Done when:** app starts clean, three empty tables exist, every existing test script still runs.

---

### Phase 1 — `PipelineRunLogger` (standalone, not yet wired)

**Blocked on:** OQ-2 (log path), OQ-3 (retention).

- [ ] New `backend/pipeline_logger.py`:
  - [ ] `_month_log_path()` → `logs/<YYYY>/<MM>/<YYYY>-<MM>.log`, `mkdir(parents=True, exist_ok=True)`.
  - [ ] `_create_logger()` with `propagate=False` + `if logger.handlers: return` guard (`§6.2`).
  - [ ] `_cleanup_logger()` — flush/close/clear on every finish.
  - [ ] `class PipelineRunLogger`: `__init__(pipeline_name, search_id=None, schedule_id=None, trigger="manual", batch_id=None)` generating `run_id = str(uuid.uuid4())`, reading `KS_PIPELINE_BATCH_ID`.
  - [ ] `start()` — write header (`§6.4`), INSERT the `pipeline_runs` row with `status="RUNNING"`.
  - [ ] `incr(field, n=1)` — **silent**, lock-guarded (`§6.5`).
  - [ ] `site_start(domain, seed_url, source_id)` / `site_finish(domain, **counters)` — buffer in memory, write one log line each.
  - [ ] `warning(msg)` / `error(msg, exc=None)` / `exception(exc, msg)` — increment counters + summary dicts.
  - [ ] `map_exception(exc)` — the ladder in `§6.6`.
  - [ ] `finish_success/partial_success/failed/aborted(reason)` — keyword-efficacy block, footer, UPDATE the row, bulk-insert `pipeline_run_sites`, cleanup.
  - [ ] `_safe(fn)` wrapper — swallow everything, print to stderr (`§AD-12`).
  - [ ] Honor `KS_PIPELINE_LOG_ENABLED` / `KS_PIPELINE_DB_LOG_ENABLED`.
  - [ ] `contextvars.ContextVar` ambient-run guard so a nested `start()` is a no-op (`§6.7`).
- [ ] New `test_pipeline_logger.py` at repo root (matching the existing standalone-script test convention): fake run start→incr→finish, assert one log file at the right path, one row, correct counters, and that a raised DB error does not propagate.

**Done when:** `python test_pipeline_logger.py` passes and `logs/2026/08/2026-08.log` appears. **Nothing in the crawl path has been touched yet.**

---

### Phase 2 — Wire logging into the real pipelines

**Blocked on:** nothing (given 0-1).
**Lock-in risk: highest of any phase. Additive calls only.**

- [ ] `backend/queue_manager.py::process_search_query` — 5 touch points from `§6.7`. Each is one line. **No control-flow changes.**
  - [ ] Construct + `start()` after `status = "processing"` (`~:3258`).
  - [ ] `finish_aborted()` in the `is_job_stopped` branch (`:3662`).
  - [ ] `finish_success()` / `finish_partial_success()` in the completed branch (`:3677`) — partial if `errors > 0` or `sites_failed > 0`, mirroring the reference's 3-way rule (`§3.1`). **An empty run with no errors is SUCCESS, not FAILED.**
  - [ ] `finish_failed()` in the worker-shutdown branch (`:3693`) and the exception handler (`:3712`).
  - [ ] `run.close()` in `finally` (`:3756`).
- [ ] Populate per-site rows from a single `GROUP BY domain, status` over `CrawledURL` before `finish_*()` (`§6.7`) — **not** by instrumenting the crawl loop.
- [ ] Record `adapter_used` from the `try_adapter_crawl()` return in `_dispatch_seed` (`:3342-3347`).
- [ ] Populate keyword efficacy from the existing `KeywordProgress` rows for this `search_id` (`§2.3`) — no new counters needed.
- [ ] `backend/main.py::recover_stuck_jobs()` (`:165`) — additionally close out `pipeline_runs` rows stuck in `RUNNING` as `FAILED` ("Recovered after server restart"), matching the existing `SearchQuery` recovery.
- [ ] `tools/verify_site.py` — wrap `run_verification()` with `pipeline_name="verify_site"` (`§6.7`).
- [ ] `tools/verify_all_sites.py` — generate `batch_id` in `main()`, pass via `KS_PIPELINE_BATCH_ID` in the subprocess env (`:111`).
- [ ] **Regression gate:** run `python tools/verify_site.py eastmojo.com --keyword ""` and confirm the article count matches the 744 in `SITE_STATUS.md`, plus one clean `pipeline_runs` row.

**Done when:** a real crawl produces a correct log file and run row, and a known-good domain's article count is unchanged. **If any count moves, revert and re-approach.**

---

### Phase 3 — Config service: `id` + `enabled` + `target_source_ids`

**Blocked on:** OQ-1 (file vs DB — AD-4/AD-5 must be confirmed).

- [ ] New `backend/services/trusted_sources_config.py` (new package; add `backend/services/__init__.py`):
  - [ ] Module-level `threading.Lock` around every read-modify-write (`§AD-4`).
  - [ ] `load_sources()` / `load_keywords()` — lazy backfill of `id` (`max+1`), `enabled` (default `True`), `target_source_ids` (default `[]`). Persist the backfill on first write, not on read.
  - [ ] CRUD by stable id; reuse `_read_config_file`/`_write_config_file` from `backend/main.py:66-99` (import, don't duplicate).
  - [ ] `resolve_keyword_targets(keyword)` → list of enabled source URLs (empty targets = all enabled).
  - [ ] `group_keywords_by_target_set(keywords)` → the AD-10 fan-out grouping.
- [ ] Verify the legacy index-based endpoints still work against the backfilled files (array order must be preserved).
- [ ] **Regression gate:** `GET /api/config/urls` returns 61 entries; `python tools/verify_site.py <any domain>` still resolves its seed URL via `_seed_url_for()`.

**Done when:** both JSON files carry ids and `enabled`, and every existing consumer is unaffected.

---

### Phase 4 — Read APIs: pipelines, sources, keywords, stats

**Blocked on:** OQ-5 (content-analysis scope).

- [ ] New `backend/routers/__init__.py` + `backend/routers/trusted_sources.py`. Prefix-less routes; full prefix once at `include_router` (`§7`).
- [ ] `backend/main.py` — one `include_router(...)` call with `prefix="/api/ts"` and `dependencies=[Depends(get_current_user)]`.
- [ ] Pipelines endpoints (`§7.1`), **server-side paging**.
- [ ] `/pipelines/summary` — must work on **both** SQLite and Postgres (no `DISTINCT ON`).
- [ ] Sources + Keywords read endpoints (`§7.2`, `§7.3`).
- [ ] Stats endpoints (`§7.5`), with the `try/except → {available: false}` degradation on all `scraped_news` queries.
- [ ] Log-tail endpoint filtering the month file by `[run_id[:8]]`.
- [ ] Inline Pydantic response models at the top of the router (the reference's convention), or add to `backend/schemas.py` — pick one and be consistent.

**Done when:** every GET returns real data via curl with a bearer token, and `/stats/content` degrades gracefully when Postgres is down.

---

### Phase 5 — Write APIs: source/keyword CRUD, scheduler, notifications

**Blocked on:** OQ-7 (notification triggers/delivery).

- [ ] Source CRUD + toggle + bulk (`§7.2`).
- [ ] Keyword CRUD + toggle + targets (`§7.3`).
- [ ] `backend/scheduler.py` — new `source_type == "trusted_sources"` branch implementing `§9.2`. **Leave the existing `"config"` branch byte-identical.**
- [ ] Schedule endpoints incl. the three new capabilities: update, toggle-active, run-now (`§7.4`).
- [ ] `/schedules/preview` dry-run.
- [ ] New `backend/services/notifications.py` — `emit(kind, severity, title, body, entity, link)` with `dedup_key` uniqueness. **Dialect split:** `ON CONFLICT DO NOTHING` on Postgres, pre-`SELECT` guard on SQLite (`§AD-11`).
- [ ] Call `emit()` from `PipelineRunLogger.finish_failed` / `finish_partial_success`, and once per zero-hit keyword.
- [ ] Notification endpoints (`§7.6`).
- [ ] **Regression gate:** create a schedule, "Run Now", confirm the expected number of `SearchQuery` rows with correctly packed keywords, and that the queue worker picks them up.

**Done when:** the full backend is exercisable by curl with no frontend.

---

### Phase 6 — Frontend shell

**Blocked on:** OQ-6 (BrowserRouter vs HashRouter), OQ-4 (Recharts).

- [ ] `npm i react-router-dom recharts`.
- [ ] `frontend/src/main.jsx` — wrap in `BrowserRouter` with the two-branch `Routes` (`§AD-6`). **This is the only existing frontend file edited in the entire plan.**
- [ ] `backend/main.py` — the `/ts/{full_path:path}` fallback, **before** the static mount (`§7.7`).
- [ ] `trusted/TrustedSourcesApp.jsx`, `config/navigation.js`, `layout/TS*.jsx` (`§8.1`).
- [ ] Sidebar accordion: single-open-at-a-time, expanded state **derived from `useLocation()`** (fixing the reference's bug).
- [ ] TopBar title derived from the nav config (fixing the reference's other bug).
- [ ] `<RequireAuth>` reading the existing `appStore`; unauthenticated → existing `<LoginView/>`.
- [ ] `api/tsClient.js` wrapping the existing `request()`.
- [ ] `hooks/useApiResource.js`.
- [ ] `store/trustedSourcesStore.js`.
- [ ] `styles/trusted.css`.
- [ ] Catch-all `*` → `/ts/dashboard`.
- [ ] **Regression gate:** the legacy app at `/` behaves identically — every view, login, polling. Hard-refresh `/ts/sources/pipelines` must not 404.

**Done when:** `/ts` renders an empty shell with working nav, and `/` is untouched.

---

### Phase 7 — Dashboard, Overview, Pipelines

- [ ] `StatCard`, `StatusChip`, `SectionHeader`, `RunsTable` (`§8.1`).
- [ ] `DashboardPage` — 5 cards + status strip + recent runs. **Independent per-card loading**, no global early-return.
- [ ] `OverviewPage` — health banner, metrics, per-source cards.
- [ ] `PipelinesPage` — filters + paginated table + **working** refresh.
- [ ] `PipelineRunDetailPage` — counters, error/warning buckets, keyword efficacy (zero-hit highlighted), per-site table, log tail.

**Done when:** a real crawl is fully inspectable in the UI.

---

### Phase 8 — URL CRUD + Keywords

- [ ] `FormDialog`, `ConfirmDialog`, `Snackbar`, `SourceSelector` (`§8.1`).
- [ ] `SourcesPage` — table, add/edit/delete/toggle, group filter, search, bulk enable/disable.
- [ ] `KeywordsPage` — same, plus Targets column + `SourceSelector` with "Select all in config", plus the Efficacy column with a zero-hit warning icon.
- [ ] **Regression gate:** after editing via the new UI, the legacy Config Manager still loads and edits both files correctly.

**Done when:** both configs are fully manageable from `/ts` without breaking the legacy editor.

---

### Phase 9 — Scheduler + Notifications

- [ ] `SchedulerPage` — create form, **plan-preview panel** (making the AD-10 fan-out explicit), schedules table with Active toggle / Run Now / Edit / Delete, and a runs list polled while any run is `RUNNING`.
- [ ] `NotificationBell` in the topbar, 45s badge poll.
- [ ] `NotificationsPage` — list, filters, mark-read, mark-all-read, dismiss.
- [ ] `hooks/useNotifications.js`.

**Done when:** a schedule can be created, run, watched to completion, and its failure raises a visible notification.

---

### Phase 10 — Statistics

**Blocked on:** OQ-5.

- [ ] `ChartCard`.
- [ ] `StatisticsPage` — filter bar, KPI row, Pipeline Activity (LineChart + donut), Collection Analytics (2 BarCharts), Content Analysis.
- [ ] Content Analysis renders the **unavailable state** when `available: false` (`§7.5`).
- [ ] **No** source-type/content-type charts (`§2.11`).

**Done when:** all sections render real data, and the page degrades cleanly with Postgres down.

---

### Post-phase housekeeping (already outstanding, per `CLAUDE.md`)

Not part of this feature, but worth doing while touching adjacent code — **only with user sign-off**:

- [ ] `SITE_STATUS.md` line 7 header count is stale relative to its own table.
- [ ] Stuck `SearchQuery` rows (ids 131/135/136/137, plus `nenow.in`) still need `recover_stuck_jobs()` via a real server restart.
- [ ] `backend/postgres_integration.py` still carries a real-looking hardcoded production credential fallback — **flagged for rotation, still not done.** Same for `backend/database.py:24-28`.

---

## 11. Open Questions — need user sign-off

Ordered by how much downstream work they block.

### OQ-1 — File-based vs DB-backed URL/keyword storage **(blocks Phases 0, 3, 4, 5)**

This plan recommends **keeping `config/urls.json` / `config/keywords.json` as the source of truth**, adding `id` + `enabled` + `target_source_ids` (AD-4, AD-5), because four independent consumers read those files — two of which are CLI scripts running outside the app process, including the verification harness that produced the 56/61 scoreboard. Migrating to the DB means rewriting all four, which is the crawler-adjacent rework the lock-in forbids. The reference repo independently made the same call.

**Confirm:** keep files (recommended), or migrate to DB and accept rewriting `scheduler.py`, `verify_site.py`, and `verify_all_sites.py`?

### OQ-2 — Exact log file naming **(blocks Phase 1)**

Recommended: `logs/2026/08/2026-08.log` — one file per month, all run types, `pipeline_name` carried in each record (AD-2). The reference splits per pipeline (`logs/2026/08/keyword_monitor.log`); with only two names here that would produce two thin files.

**Confirm:** single monthly file (recommended), or split into `crawl.log` + `verify_site.log` per month?

### OQ-3 — Log retention **(blocks Phase 1)**

The reference has **no rotation and no retention** — one month's file reached 8,480 lines, and ours will be larger (61 sites/run, several runs/day). Nothing prunes old months.

**Decide:** unbounded (simplest, matches the reference), or a retention policy (e.g. delete month folders older than N months, or gzip them)? If retention, what N?

### OQ-4 — Adding `recharts` **(blocks Phases 6, 10)**

The frontend currently has exactly **three** runtime dependencies. Statistics needs charts; hand-rolling SVG is a poor use of a constrained implementation budget (AD-9).

**Confirm:** add `recharts` (recommended, ~1 dep), or defer the Statistics page's charts to tables-only for v1?

### OQ-5 — Content-analysis scope **(blocks Phases 4, 10)**

`classify_article()` computes five fields, but `scraped_news` **persists only three** — `subject_theme→category`, `country_region→country`, `language`. **`source_type` and `content_type` are computed and thrown away** (`§2.11`, `postgres_integration.py:380-403`).

**Decide one:**
- (a) Chart only what exists: category, country, language, sentiment. *Recommended — zero risk, zero pipeline change.*
- (b) Add `source_type` + `content_type` columns to `scraped_news` and persist them. Richer, but touches the sync path and needs a backfill over ~2,000+ existing rows.

Also confirm: is `scraped_news` (the Postgres sync target) the right source for content stats, or should they come from the local `CrawledURL` table? The sync target may be a *different, possibly unreachable* database (`§7.5`).

### OQ-6 — `BrowserRouter` vs `HashRouter` **(blocks Phase 6)**

`BrowserRouter` gives clean `/ts/pipelines` URLs but needs one additive SPA-fallback route in `backend/main.py` (safe: it's scoped to `/ts/*` and registered before the catch-all static mount). `HashRouter` gives `/#/ts/pipelines` and needs **zero** backend change.

**Confirm:** BrowserRouter + the one-line backend route (recommended), or HashRouter for absolute zero backend risk?

### OQ-7 — Notification triggers and delivery **(blocks Phase 5)**

Proposed triggers (AD-11): `pipeline_failed`, `pipeline_partial`, `keyword_no_match`. Deliberately **excluded**: "schedule fired" (routine success trains people to ignore the bell).

Delivery is **in-app only**. The reference also sends **email** via an `alert_emails` recipient table + an SMTP template with a dedup ledger.

**Decide:** (a) in-app only for v1 *(recommended)*; (b) add email — which needs SMTP credentials, a recipients table, and a poller. Also: should "schedule fired" notify after all?

### OQ-8 — Per-user vs global notification read state **(blocks Phase 5)**

Proposed: a single global `read_at` (single-tenant tool). Per-user needs a `notification_reads(notification_id, user_id)` join table.

**Confirm:** global (recommended) or per-user?

### OQ-9 — Retro-fit auth onto the seven legacy `/api/config/*` write endpoints? **(blocks nothing; safe to defer)**

They are currently **unauthenticated writes to disk** (`§2.7`). All new `/api/ts/*` endpoints require auth regardless. Adding `Depends(get_current_user)` to the legacy seven is a one-line-each fix, and the existing frontend already attaches a token when present — so the practical break risk is low but non-zero.

**Decide:** fix now (small, closes a real hole), fix later, or leave as-is?

### OQ-10 — Should the new section eventually **replace** the legacy UI?

This plan keeps both permanently side by side (`/` legacy, `/ts` new). If the intent is for Trusted Sources to become *the* UI, some pages (History ≈ Pipelines, Config Manager ≈ URLs+Keywords, Schedules ≈ Scheduler) will end up duplicated, and it would be worth planning a redirect/retirement path now rather than growing two UIs.

**Clarify:** permanent coexistence, or eventual replacement?

---

## 12. Appendix — Quick file index for the implementing agent

**Read before touching anything:** `CLAUDE.md` (architecture + session history), `backend/adapters/README.md` (adapter contract), `SITE_STATUS.md` (current scoreboard).

| Concern | File / anchor |
|---|---|
| Run boundary + terminal states | `backend/queue_manager.py:3242` `process_search_query`, branches at `:3662/3677/3693/3712` |
| Queue worker loop | `backend/queue_manager.py:3767` |
| Keyword thread pools | `backend/queue_manager.py:3443`, `:3522`, `:3601` |
| Per-keyword worker | `backend/queue_manager.py:2267` `_process_single_keyword` |
| Existing counters | `backend/queue_manager.py:3650-3659`; `backend/models.py:43-49`, `:123-136` |
| Adapter dispatch return | `backend/adapters/dispatch.py:49` `try_adapter_crawl`, `:192` |
| Ad hoc migration idiom | `backend/database.py:157-258` |
| `create_all` import line | `backend/database.py:136` |
| Auth dependency | `backend/auth.py:54` `get_current_user` |
| Config read/write helpers | `backend/main.py:66-99` |
| Unauthenticated config writes | `backend/main.py:569, 614, 698, 737, 756, 809, 904` |
| Schedule trigger + fan-out point | `backend/scheduler.py:88` `trigger_scheduled_search`, config branch `:102-135` |
| `next_run` math | `backend/scheduler.py:18` `calculate_next_run` |
| Static mount (routes before it win) | `backend/main.py` final line |
| Classifier → column mapping | `backend/postgres_integration.py:97` `classify_article`, insert `:380-403` |
| Frontend view switch (do not edit) | `frontend/src/App.jsx:35-52` |
| Existing store (do not edit) | `frontend/src/store/appStore.js` |
| API client to reuse | `frontend/src/api/client.js:3-67` |
| Verification harness | `tools/verify_site.py:95` `run_verification`, `:130`; `tools/verify_all_sites.py:77` `run_one` |
