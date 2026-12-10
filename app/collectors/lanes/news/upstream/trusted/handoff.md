# KeywordScout handoff guide

This guide gets a new Windows operator from a clean clone to the login page.
It uses the local SQLite database by default; no database server is required
for the core application.

---

## Handover status (as of 2026-08-31) — read this first

This project is being handed over to a new person/team. This section is the map: what's actually
working, what decisions are still open, and what to do next. For deep technical detail on any of this,
`README.md` is the architecture/feature reference and `CLAUDE.md` is the full session-by-session history
of what was built, broken, and fixed, and why — read `CLAUDE.md`'s most recent checkpoints first before
touching crawl/discovery/extraction code, since a lot of non-obvious behavior here was earned the hard
way (real production incidents, not speculative hardening).

### Current state: 58 of 61 trusted sources reachable and extracting real content

`SITE_STATUS.md` is the authoritative per-domain scoreboard — check it, not this file, for the live
number. As of this handover:

- **58/61** sources reachable and extracting real article content. This includes **`mizzima.com` and
  `bdnews24.com`, both newly fixed and confirmed working** — they have a real interactive Cloudflare
  Turnstile ("verify you are human") challenge that no ordinary transport could beat (TLS-fingerprint
  impersonation, VPN, headless-browser stealth all failed); the fix was `botasaurus_service`, a
  dedicated Docker container running a patched-Chromium browser headful inside a virtual display. A
  clean, unattended 5.5-hour full-dump crawl of both domains on 2026-08-30 produced 369 real matched
  articles with zero crashes or hangs — this is a solid, proven fix, not a fragile one.
- **2 sources are confirmed live and working but genuinely have no recent content** (`mmbiztoday.com`,
  `freebalochistan.com`) — not a bug, don't chase these without new evidence the sites started publishing
  again.
- **1 source (`pri.gov.np`) is blocked on scanned-PDF content with no digital text layer** — its real
  content (tender notices, gazettes) is images, not text. This needs OCR, which is currently disabled
  (see the OCR decision below).

### Database architecture — three separate databases, don't conflate them

This tripped up this handover's own review, so it's worth being explicit. There are **three** distinct
databases in play, each with a different job:

1. **The app's own operational database ("KeywordScout")** — `SearchQuery`, `CrawledURL`, `DiscoveryCache`,
   `SearchSchedule`, `PipelineRun`, `User`, etc. This is what the crawler needs internally to function: the
   job queue, per-URL crawl history (this is also the **cross-run de-duplication cache** — see the
   performance section below), schedules, pipeline logs. It is **not** an output/sync target. Controlled by
   `DATABASE_URL` in `.env`. Defaults to a local SQLite file, `keywordscout.db` (hence the name — this is
   just this project's internal branding, nothing more). `backend/database.py` also has a hardcoded
   Postgres connection as a *fallback* if `DATABASE_URL`/`POSTGRES_*` aren't set — **confirmed dead/unused
   by the project owner (2026-08-31); do not connect to it, it's a leftover placeholder, not a real target.**
2. **The local Postgres sync target** (`postgres_integration.py`, table `news_media.scraped_news`,
   controlled by the `POSTGRES_*` env vars) — where the live app *automatically* writes matched articles as
   it crawls, in the background, incrementally. This is a completely different database from #1, even
   though it happens to be governed by env vars with a similar name.
3. **Shakti** (`shaktidb_news` @ `10.10.116.215:13355`, table `raw.scraped_articles_trusted`) — the real
   intended **production output** target. As of 2026-08-31 it holds 70,707 rows, confirmed (by directly
   inspecting it) to be genuine data from this exact project (same keyword-string pattern, same source
   domains, dates matching this whole engagement) — this is not some unrelated shared table.

**Shakti does not get written to automatically today.** `tools/ingest_to_trusted_server.py` is a separate,
manual script (dry-run by default, `--execute` to actually write) that reads from #2 (the local Postgres
sync target) and pushes new rows into #3 (Shakti), translating field names as it goes (`url→sourceurl`,
`title→article_title`, `content→article_content`, `scraped_date→scraped_at`) and additively creating any
other missing columns — it never drops, renames, or backfills an existing remote column. This is exactly
what produced Shakti's current 70,707 rows (most recently, ~30k rows inserted a few hours before this
handover, which is why older rows have `NULL` in whatever columns that run newly added).

**Why you can't just point `.env`'s `POSTGRES_*` vars straight at Shakti and expect the live app to sync
there directly**: `postgres_integration.py`'s `ScrapedNews` model is hardcoded to a table named
`scraped_news` with columns `url`/`title`/`content`/`scraped_date` — none of which match Shakti's real
table (`scraped_articles_trusted`, columns `sourceurl`/`article_title`/`article_content`/`scraped_at`).
Worse than a clean failure: since the app auto-creates a missing table on startup
(`init_postgres_db()`), doing this would likely **silently create a brand-new, empty `raw.scraped_news`
table right next to the real 70,707-row `scraped_articles_trusted`**, splitting data across two
differently-shaped tables on your production database. Don't do this without picking one of the two
options below first.

**Two real paths forward — this needs an explicit decision, not a default:**

| | Keep today's 2-stage design | Make the live app write directly to Shakti |
|---|---|---|
| **How** | Live app keeps auto-syncing to a dedicated Postgres (#2, `scraped_news` shape); run `tools/ingest_to_trusted_server.py --execute` periodically (manually, or wrap it in a cron/scheduled task) to push new rows into Shakti | Either (a) rename Shakti's 4 columns + the table itself to match the code, and add the missing `UNIQUE` constraint on the URL column (confirmed safe to add — no duplicate/NULL `sourceurl` values as of 2026-08-31), or (b) change `postgres_integration.py`'s `ScrapedNews` model to Shakti's real column/table names instead |
| **Needs** | A real Postgres instance for #2 to exist somewhere in production (not Shakti itself) + something actually running the ingest script on a cadence | One-time schema reconciliation (real DDL on a production table with 70,707 live rows, or a multi-spot code change in `postgres_integration.py`) — no separate script needed afterward |
| **Risk** | Shakti is only ever as fresh as the last ingest run — could silently lag if no one remembers to run it | Real production DDL (do this carefully, with a backup/review first) or a code change touching several places, not just one line |

Neither option is implemented/decided as of this handover. Pick one before relying on Shakti as a live
production data source.

### What you need to decide / do next

1. **Decide on OCR for scanned-PDF sources.** `pri.gov.np` (and to a lesser extent `mod.gov.np`, which
   already extracts a little text natively) publish content as scanned-image PDFs. Native text extraction
   (PyMuPDF) is always on and works fine for real digital-text PDFs, but produces nothing for scanned
   images. An `easyocr`-based OCR fallback exists in `backend/pdf_ocr.py` and was **proven to work** on a
   real scanned page — but it is **currently disabled** (commented out, along with `easyocr` in
   `requirements.txt`) because it caused a full, unrecoverable backend hang once in production: a
   synchronous, unbounded, first-use ML model load with no timeout and no process isolation triggered a
   native-level (not Python-catchable) memory-allocation stall on a CPU-only, memory-constrained machine.
   **To safely re-enable it, you need**: a host with a real GPU (CPU-only OCR at this project's scale is
   what caused the hang), plus running the OCR call in an isolated subprocess with a hard timeout so a
   hang there can never again take the whole shared backend down with it. This is scoped, understood work
   — not a research problem — but it's a real feature addition, not a quick fix. Decide whether it's
   worth the investment for what is currently just 1-2 sources, or whether to accept those sources as a
   permanent gap.

2. **Understand the crawler's current performance/reliability characteristics before scheduling
   unattended production runs:**
   - **A full 61-site "full-dump" crawl realistically takes several hours, potentially more than a full
     day** if it includes a keyword-mode sweep with no date cap (keyword searches are deliberately
     uncapped by date; full-dump/keyword-free searches are capped to a rolling 90-day window — use
     full-dump mode for anything resembling routine/scheduled monitoring). Contributing factors: a couple
     of domains have very large candidate-URL pools (`nepjol.info`, `theshillongtimes.com`,
     `nagalandpost.com`), the Chinese-source VPN phase has its own multi-hour ceiling
     (`KS_VPN_PHASE_MAX_SECONDS`), and `mizzima.com`/`bdnews24.com` are inherently serialized — the
     `botasaurus_service` container serves one fetch at a time (a single persistent browser), so those two
     domains alone can take hours if their full article inventory needs crawling. **If you need more
     throughput there, the fix is a second `botasaurus` browser instance, not raising worker-pool caps.**
   - **This machine is a Windows development workstation, not a production server**, and that has caused
     real incidents: a scheduled Windows Update auto-restart silently killed a multi-hour crawl mid-flight
     at least once during this engagement, and Docker Desktop itself has crashed under the memory pressure
     of running several Chrome-based services concurrently (recovery steps are documented in `README.md`'s
     Docker Services section — usually a full kill-and-relaunch of Docker Desktop, not just `wsl
     --shutdown`). **If this is going into real production use, move it to an always-on Linux host running
     Docker Engine directly** — this sidesteps both the Windows Update restart risk and the
     Docker-Desktop-specific instability layer entirely.
   - **Two `SearchSchedule` rows in the database will auto-fire ("catch up") the instant the backend
     restarts if their `next_run` is already overdue** (e.g. the machine was off/restarted past a
     schedule's fire time) — this surprised the previous operator more than once. Both are currently
     **disabled** (`active=false`) as of this handover specifically to prevent that. Before re-enabling
     any schedule, decide whether "auto-fire on catch-up after downtime" is actually the behavior you
     want, or whether it should skip a catch-up fire if too much time has passed — this hasn't been
     changed, just worked around by leaving schedules off when not actively in use.
   - ~~Known, low-priority, unfixed cosmetic bug: the Scheduler and Pipelines dashboard pages show "N/N
     sites attempted" the instant a run starts~~ — **fixed 2026-08-31**. Both pages now lead with the real
     live per-domain succeeded count (`live_site_outcomes`, the same honest source the Pipeline Run Detail
     page already used) instead of the raw dispatch-phase counter. See `CLAUDE.md`'s 2026-08-25, 2026-08-30,
     and 2026-08-31 checkpoints for the full history.

3. **Run a fresh, full, serialized 61-site verification pass** (`python tools/verify_all_sites.py
   --months 3 --timeout 300`) once you're set up — `SITE_STATUS.md`'s current numbers are a manual
   reconciliation of many individual fixes and verification runs across this whole engagement, not one
   single clean confirmation run. This gets you one trustworthy, fully-current number to start from.

4. **Before configuring any real recurring schedule, run one full 61-site full-dump crawl end-to-end
   (Trusted Sources → Scheduler → "Run Now" on an all-sources, full-dump schedule, or the Overview page's
   equivalent) and time it.** Don't guess a schedule cadence — measure it. This engagement's own
   experience: a 2-source scoped full-dump run (just `bdnews24.com` + `nepjol.info`) took 5.5 hours in one
   clean, complete, non-hanging run (2026-08-30); a genuinely full 61-site run has never been let run to
   completion in this environment (interrupted at least twice by a Windows Update restart and by resource
   contention — see `CLAUDE.md`'s 2026-08-29/30/31 checkpoints), but based on that 2-source data point
   alone, budget for **several hours at minimum, plausibly into double digits**, especially once the
   Chinese-source VPN phase and the large-candidate-pool domains (`theshillongtimes.com`,
   `nagalandpost.com`) are included. Once you have a real measured duration, size your schedule's
   frequency around it — e.g. a `daily` schedule makes no sense if a full run takes 14+ hours; a `daily`
   full-dump with `incremental: true` after the first run should be dramatically faster (see below), so
   the *first* run's duration and every *subsequent* incremental run's duration are two different numbers
   you should both actually measure, not assume.

5. **Ways to reduce total scrape time**, roughly ordered by effort-to-payoff — none of these were
   implemented this session, they're documented options for whoever picks this up next:
   - **Use full-dump mode + `incremental: true` for any routine/scheduled crawl, not keyword-mode with no
     date range.** This is a config choice, not a code change, and is already the single biggest lever
     available today. Keyword-mode searches are deliberately uncapped by date (they walk each site's
     entire archive every time); full-dump is capped to a 90-day window on its first run, then narrows to
     "since last run" (minus a 6-hour overlap buffer) on every run after that. A schedule with all keywords
     against all sources and no date range can plausibly take the better part of a day or more — this is
     documented, expected behavior, not a bug, but it's the wrong tool for routine monitoring.
   - **Cross-run URL de-duplication already exists and already works** (`queue_manager.py`, "Cross-run
     duplicate lookup") — any URL already successfully crawled (`matched`/`skipped`) in *any* prior search
     run gets its result reused instantly (`result_source = "ALREADY_IN_DB"`), no re-fetch, no
     re-extraction. This is a big part of why incremental mode is fast — but only if you don't periodically
     wipe `CrawledURL` history. Don't delete old crawl data thinking it's just clutter; it's a real
     performance asset for every future run.
   - **A second `botasaurus` browser instance would directly speed up `mizzima.com`/`bdnews24.com`.**
     `botasaurus_service` serves one fetch at a time by design (a single persistent browser) — the crawl
     worker pool already caps itself to 3 concurrent workers for these two domains specifically because of
     this, so a domain with a large article inventory always takes roughly `articles × ~12s` regardless of
     other tuning. A second container instance (with routing logic to alternate between the two) would
     roughly double throughput for just these two domains — everything else about the fix would stay the
     same.
   - **The single biggest potential win, but real engineering work, not a quick fix**: for a domain with a
     registered adapter (most of the 61 at this point), `queue_manager.py`'s adapter-dispatch loop —
     `for _seed_url in _plain_seeds: _dispatch_seed(_seed_url)`, plus the equivalent loop for
     VPN-routed seeds — processes domains **strictly one at a time**, confirmed by reading the code
     (a plain sequential Python `for` loop, not a thread pool). This is different from the generic
     pipeline's own fallback path (`run_direct_discovery`), which already knows how to discover across up
     to 16 domains concurrently (`exp_pool = ThreadPoolExecutor(max_workers=min(16, len(unique_raw_urls)))`)
     and crawl a combined multi-domain candidate pool concurrently via its keyword worker pool. Since most
     of the 61 sites now go through the adapter tier, **this sequential dispatch loop is very likely the
     single biggest reason a full 61-site run takes as long as it does** — one slow domain
     (`nepjol.info`'s huge candidate pool, or a domain that hits its full per-site timeout) fully blocks
     every other domain from even starting its own adapter dispatch. Parallelizing this loop (e.g. wrapping
     it in a small `ThreadPoolExecutor`, similar to the generic pipeline's own pattern) is a real, plausible
     fix — but it is **not a drop-in change**: `_dispatch_seed()`'s closure currently mutates shared state
     (`_remaining_seed_urls`, the outer `query`/`db` session for status messages) without any locking,
     which is safe only because calls are currently sequential. Making this genuinely concurrent needs real
     thread-safety work (a lock around the shared list, confirming each seed's own `SessionLocal()` usage
     inside `_run_adapter_crawl_isolated` stays fully isolated per thread) before it's safe to ship. Treat
     this as a scoped investigation/project for whoever owns performance next, not a quick win to grab.
   - **Tune the `KS_*` worker-pool environment variables for your actual production host.**
     `KS_FAST_WORKERS` / `KS_SELENIUM_WORKERS` / `KS_MAX_KEYWORD_WORKERS` currently run on their framework
     defaults, sized for this small Windows dev laptop. A real production host likely has more CPU/network
     headroom to raise these — but do this incrementally and watch for `KS_DOMAIN_RATE_LIMIT` implications
     (a target site's own rate limiting/blocking can bite back if you push per-domain concurrency too high).
   - **Move off this Windows dev workstation + Docker Desktop onto an always-on Linux host running Docker
     Engine directly**, as already noted above — removes Docker Desktop's WSL2/virtualization overhead
     layer (likely a real, if unmeasured, speed cost on every container-routed fetch) on top of removing
     the Windows Update / Docker Desktop instability risk.

6. **`config/keywords.json` was cleaned up this session** — 44 of its 101 entries were literal source
   names or site-description prose (e.g. `"China Daily"`, `"The Irrawaddy- News magazine focused on
   Myanmar's politics and society."`) rather than real search phrases, left over from an early
   config-population mistake. Under `"phrase"` match type these could never match real article text, so
   they were silently useless in any "run all keywords" search and were polluting
   `scraped_news.keyword`'s provenance data. Removed entirely (none had per-keyword source targeting set,
   so nothing of value was lost). The remaining 57 keywords are real search terms (named
   groups/organizations, geographic/topical phrases). **Separately noticed, not fixed**: every keyword
   (including the real ones) is tagged with `group: "general"` even though more specific groups already
   exist in the same file (`china`, `myanmar`, `northeast_india`, `pakistan_central_asia`) — worth
   re-grouping for better organization in the Config Manager UI, but that's a judgment call on each
   keyword's real group, not something to do casually in bulk.

7. **Don't forget `.env` and the database are not part of a handoff clone** — see "Required handoff
   contents" below. Generate a fresh `JWT_SECRET`, and decide explicitly whether to carry over the
   existing SQLite database (all the crawl history referenced above lives there) or start clean.
   `keywordscout.db` is already covered by `.gitignore` (`*.db`) and was never committed — a `git push`
   will **not** include it either way; if you want to carry over its crawl history (recommended, for the
   cross-run de-dup cache described in the performance section above), copy the file itself out-of-band,
   the same as any other local file not meant to live in git.

8. **Decide Shakti's data-flow path** — see "Database architecture" above. Two real options, not yet
   decided: keep today's manual `ingest_to_trusted_server.py` 2-stage design, or reconcile the schema so
   the live app can write to Shakti directly. Don't repoint `.env`'s `POSTGRES_*` vars at Shakti without
   picking one first — doing it blind risks silently creating a second, empty, wrongly-shaped table
   alongside the real 70,707-row one.

## What the launcher handles

Run `run.bat` from the repository root. On the first run it:

1. Creates `.venv` with Python 3.9+.
2. Installs packages from `requirements.txt`.
3. Copies `.env.example` to `.env`, then generates a unique `JWT_SECRET`.
4. Starts or installs Tor when available.
5. Starts FastAPI at `http://127.0.0.1:8000` and opens the browser.

At application startup, `backend/main.py` creates the SQLite app database
(`keywordscout.db`), creates tables, and applies its additive migrations.
The compiled frontend in `static/` is served by FastAPI, so Node.js is not
needed merely to run the application.

## Configure `.env` before first start

Before running `run.bat` or starting Uvicorn manually, review the private
`.env` and confirm it contains the intended database configuration. The
template defaults to a new local SQLite app database. If this installation
uses PostgreSQL for the app database or for the optional `news_media.scraped_news`
sync target, set the appropriate `DATABASE_URL` and/or `POSTGRES_*` values
explicitly with the correct host, port, database, username, password, and
schema. Do not rely on connection fallback values embedded in source code.

`JWT_SECRET` is also mandatory. `run.bat` generates one on first creation of
`.env`; manual installations must generate and set a unique high-entropy value.
Never commit, email, or include `.env` in a handoff archive.

## First login

On a new database there are no accounts. At the login screen select
**Request Access (Sign Up)**, create the first operator account, then sign in.
The Trusted Sources dashboard is available at `/ts` using that same session.

## Required handoff contents

Give the operator a clone containing the tracked source, configuration, and
compiled `static/` assets. Do **not** include any of these local files:

- `.env` or credentials
- `keywordscout.db`, its WAL/SHM files, or other local databases
- `logs/`
- `output/` diagnostic screenshots
- `.venv/` or `frontend/node_modules/`

If existing application history or user accounts must be retained, transfer
the SQLite database through an approved secure channel separately. Otherwise,
a new database is created automatically.

### `keywordscout_dedup_seed.db.gz` — a pre-built starting database, not the real one

**What it is**: a slimmed-down copy of this project's real `keywordscout.db`, built 2026-08-31
specifically to hand over. **Do not confuse it with `keywordscout.db` itself** — that live file is 18GB
and was never going to travel through any normal channel; this is a deliberately reduced substitute that
preserves the one thing worth carrying forward (crawl history, for de-duplication) while dropping the
one thing that isn't (18GB of raw HTML nobody reads again).

**Why it exists**: `keywordscout.db` isn't just a cache, it's the record of every URL this project has
already successfully crawled — that's what lets a repeat crawl skip re-fetching a URL it already has good
data for (see "Cross-run URL de-duplication" in the performance section above). Starting the new team on a
completely empty database would work fine, but it would mean re-crawling every one of the ~465k
already-known-good URLs from scratch the first time a full run happens — real, avoidable wasted hours.
Handing over the full 18GB file wasn't practical (can't go through git — GitHub hard-rejects files over
100MB — and is awkward to move through most other channels too), so this is the practical middle ground.

**How it was built** (for anyone who wants to rebuild or audit it later): a fresh SQLite file was created
with the exact same schema as the real `keywordscout.db` (every table, index, and constraint copied
verbatim from `sqlite_master`), then selectively populated:
- **`crawled_urls`**: only rows with `status IN ('matched', 'skipped', 'duplicate')` — these are the only
  statuses the cross-run de-dup lookup (`queue_manager.py`) will ever reuse; `pending`/`failed` rows carry
  no reuse value and were left out. The `raw_html` column was set to `NULL` on every row copied — it
  accounted for 14.7GB of the original 18GB and, confirmed by reading the actual reuse code
  (`queue_manager.py` ~line 3084), is **never read** when a prior result gets copied forward onto a new
  run. `full_content` (1.58GB) **was** kept, since that field genuinely does get reused.
- **`search_queries`**: only the rows referenced by the `crawled_urls` rows above (so nothing looks like
  an orphaned foreign key), 659 rows.
- **`discovery_cache`**: copied in full (75,713 rows, only a few MB) — this is a separate cache (known
  listing/category/sitemap/article URLs per domain) that speeds up the *discovery* phase of a crawl, not
  just per-URL fetching, and was cheap enough to just keep entirely.
- **`users`, `search_schedules`, `pipeline_runs`, `pipeline_run_sites`, `notifications`,
  `keyword_progress`**: left **empty**, deliberately. The new team should create their own accounts, not
  inherit test/dev credentials; old schedules have a documented history of surprise-auto-firing on restart
  (see the Scheduler bullet under "What you need to decide / do next" above) and are better recreated
  fresh with intentional settings; old run/notification history is clutter, not useful state.

Result: 18GB &rarr; 2.5GB (`keywordscout_dedup_seed.db`) &rarr; **675MB** after gzip
(`keywordscout_dedup_seed.db.gz`). `PRAGMA integrity_check` passed clean on the final file.

**How to use it**: `gunzip keywordscout_dedup_seed.db.gz` (or `gzip -d`), then place/rename the resulting
`.db` file to wherever `DATABASE_URL` points — by default that's `keywordscout.db` in the project root —
**before** the first `run.bat`/Uvicorn start. The app's own `init_db()` migration checks will still run
against it normally on startup, same as any other `keywordscout.db`; there's nothing special about it
structurally, it's just pre-populated. If you'd rather start completely clean instead, just don't use this
file — the app creates an empty one automatically either way.

**Not a substitute for the Shakti decision above.** This file only helps the *local* app avoid redundant
re-crawling; it has no bearing on which of the two Shakti data-flow paths gets chosen.

## Optional Docker services for full crawl coverage

The core app works without Docker. For the sources that require stealth
browser, WARP, or Botasaurus routing, install Docker Desktop and run:

```powershell
docker compose up -d
docker compose ps
```

Wait for `cloakbrowser` and `botasaurus` to become healthy. Confirm WARP:

```powershell
docker exec keywordscout-warp warp-cli --accept-tos status
```

If WARP is disconnected, run `docker exec keywordscout-warp warp-cli
--accept-tos connect` once. Docker services are intentionally not started by
`run.bat`: they run Chrome-based workloads and need Docker Desktop installed
and running.

## Optional PostgreSQL sync

The default `.env` makes PostgreSQL sync point at a harmless local placeholder.
If no local PostgreSQL server is available, the app continues to run but logs
that the optional `news_media.scraped_news` sync could not start. To enable
it, set `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`,
`POSTGRES_PASSWORD`, and `POSTGRES_SCHEMA` in the private `.env`. Its schema
and table are initialized automatically when the connection succeeds.

## Preflight checks

Before a real crawl, confirm:

```powershell
# Core app
Invoke-WebRequest http://127.0.0.1:8000/api/health

# Optional Docker services
Invoke-WebRequest http://127.0.0.1:8801/health
Invoke-WebRequest http://127.0.0.1:8802/health
```

The two Docker checks are expected to fail if Docker services were not started.
For deeper diagnostics, see the test commands in `README.md`.

## Operational notes

- `run.bat` is a Windows development launcher and runs Uvicorn with reload
  enabled. Use a managed process/service configuration for a production host.
- The crawler can be resource-intensive. Avoid starting a full 61-source run
  until Docker health checks pass and the machine has adequate memory.
- Back up the app database before changing configuration or handing an
  existing installation to another operator.
