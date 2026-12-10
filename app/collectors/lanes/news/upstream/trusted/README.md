# 📰 Keyword News Scraper & Content Analyzer

A premium, modern, glassmorphism-styled web application built with **FastAPI**, **SQLAlchemy (SQLite / PostgreSQL)**, and **React (Vite / Zustand)** that dynamically crawls websites for target keyword matches. It supports high-speed HTTP retrieval, Selenium headless browser crawling, per-site/per-platform adapters, several stealth/anti-bot fallback transports, article text expansion, multi-page pagination searching, structured pipeline-run logging, and robust file exports (Excel, CSV, JSON, Parquet).

Alongside the original crawl/search app, the project now also ships a **Trusted Sources dashboard** (`/ts`) — a dedicated operations and observability UI for the ~61-domain "trusted sources" crawl program: pipeline run history, per-site health, keyword-match efficacy, source/keyword CRUD, a scheduler, statistics, and notifications.

---

## ✨ Key Features

### Crawling & discovery
- **🔄 Asynchronous Scraper Engine**: a concurrent `ThreadPoolExecutor` worker queue (`backend/queue_manager.py`), single serial queue worker (`SearchQuery` rows), with keyword-level parallelism inside each run.
- **⚡ Dual Crawling Engines**:
  - **Fast HTTP Engine (`requests`/`curl_cffi`)**: fast, lightweight scraping with browser-header spoofing, TLS-fingerprint impersonation, and rate-limiting enforcement.
  - **Dynamic JS Engine (Selenium)**: spawns Headless Chrome to load dynamic web pages, bypass basic bot checks, progressively scroll to trigger lazy loading, and auto-click article expand buttons ("Read More", "Show More", etc.).
- **🧩 Per-Site / Per-Platform Adapters** (`backend/adapters/`): a generic pipeline is used by default, with registered adapters (WordPress REST, Quintype JSON, RSS/Atom feed, declarative CSS-selector specs, or fully bespoke Python) taking over specific domains for cheaper, more reliable extraction. See `backend/adapters/README.md`.
- **🕵️ Stealth / Anti-Bot Fetch Fallbacks** — three optional Docker services provide escalating levels of bypass for domains the plain pipeline can't reach (see [Docker Services](#-docker-services-cloakbrowser-botasaurus--cloudflare-warp) below):
  - **CloakBrowser** — a stealth headless Chromium, used for discovery seeding, fetch fallback, and capturing a page's own background JSON API calls (useful for pure client-rendered sites).
  - **Botasaurus** — a patched-Chromium driver that clears real interactive Cloudflare Turnstile "verify you are human" challenges, for the couple of domains where nothing else works.
  - **Cloudflare WARP** — routes specific domains through Cloudflare's own network (a local SOCKS5 proxy), which some Cloudflare-protected origins trust more than any third-party VPN or stealth browser.
- **🌐 Tor & ExpressVPN Routing**: SOCKS5 Tor proxy support with DNS-leak prevention, and a dedicated ExpressVPN Singapore phase for Chinese-language sources (falls back to a direct retry if the VPN connection itself fails, rather than failing every pending URL).
- **🛡️ Near-Duplicate Content Deduplication (SimHash)**: 64-bit Charikar SimHash (Blake2b) — skips pages within Hamming distance ≤3 of a known page.
- **🔍 Native Site-Search Form Detection & Interception**, **🗺️ XML Sitemap & RSS/Atom Feed Discovery** (including gzip-compressed sitemaps and correct oldest→newest chronological ordering for windowed searches), **🎯 O(1) URL Classification/Prioritization** before a candidate enters the frontier.
- **📄 Native PDF Text Extraction** (PyMuPDF) for PDF/scanned-document sources (e.g. government gazette sites). OCR support (`easyocr`) exists in the codebase but is **currently disabled** — see [PDF & OCR Handling](#-pdf--ocr-handling) below.

### Matching & processing
- **🔎 Advanced Matching Logic**: Boolean search (`AND`/`OR`/`NOT`, parentheses) via a recursive-descent parser; multi-keyword comma/newline lists; keyword-free full-archive archiving.
- **📅 Recency policy**: keyword searches are uncapped by date by design; keyword-free ("full dump") searches are capped to a rolling window (default 90 days) — shared logic in `backend/recency_policy.py`.
- **🗄️ PostgreSQL Sync & Heuristic Classification**: matched records sync to a PostgreSQL target in the background (incrementally, not just at 100%), classified by source type, content type, subject theme, country/region, and language.
- **🔥 Firecrawl-Compatible Extraction Normalizer**: converts raw HTML into clean Markdown + structured JSON (headings, lists, tables, images, videos) matching the Firecrawl response schema — `/api/scrape` and `/api/results/crawled/{url_id}/firecrawl`.

### Reliability & observability
- **📊 Structured Pipeline-Run Logging**: every crawl run — from the live app or from the CLI verification tools — opens a run record, accumulates per-site and per-keyword counters, and closes out to both a month-partitioned log file (`logs/<YYYY>/<MM>/<YYYY>-<MM>.log`) and a queryable `pipeline_runs` / `pipeline_run_sites` database table. See [Pipeline Run Logging](#-pipeline-run-logging) below.
- **🩺 Process & Resource Safety Nets**: an OS-level browser-process reaper (`backend/process_reaper.py`) kills leaked/orphaned Chrome/chromedriver processes so a hung fetch can't slowly exhaust host memory, and a job watchdog (`backend/job_watchdog.py`) force-stops any `SearchQuery` stuck in `"processing"` past a configurable ceiling.
- **🖥️ Interactive Dashboard**: live processing progress (including a live "N/61 sites done" per-run progress bar), real-time log monitors, matched-term highlighting, full-content read modal.
- **⏱️ Scheduled Automation**: a thread-safe cron-style scheduler (`backend/scheduler.py`) for the legacy config-based schedules, plus a richer scheduler in the Trusted Sources dashboard (keyword-mode vs. full-dump mode, incremental "since last run" crawling, per-schedule source overrides, dry-run plan preview).
- **📥 Advanced Data Exporters**: one-click Excel (.xlsx), CSV, JSON, and Parquet exports.

### Trusted Sources Dashboard (`/ts`)
A separate route subtree in the same React SPA (no separate build, same login session) providing:
- **Dashboard** — cross-cutting stat cards and recent-run status.
- **Overview** — live per-source health, mirroring `SITE_STATUS.md`.
- **Pipelines** — full run history with filters, server-side paging, and a per-run detail page (counters, error/warning buckets, per-site breakdown, keyword-match efficacy, log tail).
- **Sources / Keywords** — CRUD over `config/urls.json` / `config/keywords.json` by stable `id` (not array index), including keyword→source targeting and bulk enable/disable.
- **Scheduler** — keyword-mode or full-dump-mode schedules, incremental crawling, per-schedule source overrides, and a plan-preview endpoint that shows exactly how a schedule's keywords will be grouped into parallel jobs before you save it.
- **Statistics** — KPI row, run-activity line/donut charts, top-source/top-keyword bar charts, and content-analysis charts (category/country/language/sentiment) that degrade gracefully if the Postgres sync target is unreachable.
- **Notifications** — server-side, in-app alerts (pipeline failed / partially failed / a keyword matched zero articles across every targeted site) with a topbar bell and a full notifications page.

See `app.md` for the full original design/planning document (architecture decisions, DB schema, API surface) — it remains the authoritative reference for exact endpoint shapes.

---

## 🛠️ Tech Stack

- **Backend**: Python 3.9+, FastAPI, SQLAlchemy ORM, Uvicorn, Slowapi, Beautiful Soup 4, Requests, `curl_cffi`, Selenium, Psycopg2, PyMuPDF.
- **Database**: SQLite (default/dev, WAL mode) or PostgreSQL (production) for the app DB (`SearchQuery`, `CrawledURL`, schedules, pipeline runs, users); a separate PostgreSQL sync target (`news_media.scraped_news`) for classified, deduplicated output.
- **Frontend**: React 18 (Vite, Zustand) — the legacy app has no router; the Trusted Sources section adds `react-router-dom` and `recharts` (its only two extra runtime dependencies).
- **Optional Docker services**: `cloakbrowser_service` (Playwright-based stealth Chromium), `botasaurus_service` (botasaurus-driver, headful-in-Xvfb Chromium), Cloudflare `warp` client.

---

## 📁 Project Directory Structure

```
├── backend/
│   ├── main.py                    # FastAPI app, lifespan, most API routes, rate limits, SPA mounts
│   ├── auth.py                    # JWT token creation, verification, current-user dependency
│   ├── database.py                # Engine selection (Postgres w/ SQLite fallback), init_db() migrations
│   ├── models.py                  # SQLAlchemy models (User, SearchQuery, CrawledURL, SearchSchedule,
│   │                               #   KeywordProgress, DiscoveryCache, PipelineRun, PipelineRunSite,
│   │                               #   Notification)
│   ├── schemas.py                 # Pydantic serialization definitions
│   ├── queue_manager.py           # Threaded worker loop, discovery, crawl/match orchestration (~3000 lines)
│   ├── crawler.py                 # Page fetching (requests/Selenium/stealth fallbacks), BS4 cleaning
│   ├── recency_policy.py          # Shared keyword-uncapped / no-keyword-90-day-cap date-window logic
│   ├── pipeline_logger.py         # PipelineRunLogger — month-partitioned log files + pipeline_runs rows
│   ├── process_reaper.py          # Kills leaked/orphaned Chrome/chromedriver OS processes
│   ├── job_watchdog.py            # Force-stops SearchQuery rows stuck in "processing" too long
│   ├── pdf_ocr.py                 # PyMuPDF native PDF text extraction (easyocr path currently disabled)
│   ├── exporter.py                # Excel/CSV/JSON/Parquet export streaming
│   ├── scheduler.py                # Legacy config-based cron scheduler loop
│   ├── firecrawl_converter.py     # Firecrawl-compatible Markdown/JSON extraction normalizer
│   ├── postgres_integration.py    # Postgres sync engine + heuristic classifier
│   ├── tor_router.py / tor_setup.py       # Tor SOCKS5 routing + Windows auto-installer
│   ├── expressvpn_router.py       # ExpressVPN exit-node routing (Chinese-source phase)
│   ├── warp_routing.py            # Cloudflare WARP SOCKS5 routing for explicitly listed domains
│   ├── cloakbrowser_client.py     # HTTP client for the cloakbrowser_service container
│   ├── botasaurus_client.py       # HTTP client for the botasaurus_service container
│   ├── botasaurus_routing.py      # Domain routing logic for botasaurus (mirrors warp_routing.py)
│   ├── simhash_dedup.py           # SimHash near-duplicate detection
│   ├── site_search_detector.py    # Native HTML/JS site-search form detection & driving
│   ├── sitemap_discovery.py       # Parallelized sitemap/RSS discovery
│   ├── url_classifier.py          # O(1) candidate URL pre-filtering + challenge-page detection
│   ├── adapters/                  # Per-site/per-platform adapter tier — see adapters/README.md
│   │   ├── dispatch.py
│   │   ├── transport.py           # Shared fetch transport incl. curl_cffi / WARP / botasaurus fallback
│   │   ├── platforms/             # wordpress.py, quintype.py, feed.py, declarative.py
│   │   └── sites/                 # Bespoke per-site adapters
│   ├── routers/
│   │   └── trusted_sources.py     # /api/ts/* endpoints for the Trusted Sources dashboard
│   ├── services/
│   │   └── trusted_sources_config.py  # id/enabled/target_source_ids-aware config file CRUD
│   └── test_site_search.py        # Unit tests for site-search form/AJAX detection
├── tools/                         # Standalone crawl-verification CLI utilities — see below
│   ├── verify_site.py
│   └── verify_all_sites.py
├── frontend/                      # React SPA (Vite project)
│   └── src/
│       ├── App.jsx / store/appStore.js / views/   # Legacy app — untouched by the /ts work
│       ├── api/client.js          # Shared auth-aware fetch wrapper (Bearer + 401 refresh-and-retry)
│       ├── main.jsx               # Adds BrowserRouter, splits "/ts/*" vs legacy "/*"
│       └── trusted/                # Trusted Sources dashboard — pages/, layout/, components/, hooks/
├── config/
│   ├── keywords.json                     # Runtime-editable keyword list + groups
│   ├── urls.json                         # Runtime-editable trusted-source URL list + groups
│   ├── site_adapters/                    # Per-domain adapter registrations
│   ├── warp_routed_domains.json          # Domains routed through the `warp` Docker service
│   ├── botasaurus_routed_domains.json    # Domains routed through the `botasaurus` Docker service
│   └── known_stale_domains.json          # Domains confirmed live/working but with no recent content
├── cloakbrowser_service/          # Dockerized stealth-Chromium fetch service
├── botasaurus_service/            # Dockerized botasaurus-driver fetch service
├── docker-compose.yml             # Defines the `warp`, `cloakbrowser`, and `botasaurus` services
├── logs/                          # Month-partitioned pipeline run logs (logs/<YYYY>/<MM>/) — gitignored
├── static/                        # Compiled frontend build, served directly by FastAPI
├── requirements.txt
├── run.bat                        # Windows one-click setup & launcher
├── app.md                         # Trusted Sources dashboard design/planning document
├── SITE_STATUS.md                 # Regenerated per-domain reachability scoreboard (61 trusted sources)
├── CLAUDE.md                      # Architecture notes + running session history (read before deep work)
└── test_crawler.py / test_*.py    # Standalone diagnostic/unit test scripts (see Running Tests)
```

There is no separate frontend production server — `npm run build` compiles the React app directly into
`static/`, and `backend/main.py` mounts that directory at `/` and serves it alongside the API from the
same FastAPI process (an explicit `/ts/{full_path}` fallback route, declared before the static mount,
keeps a hard-refresh on any `/ts/...` URL from 404ing). See `CLAUDE.md` for the full crawl-pipeline
architecture (discovery, per-site adapters, database design, auth, and a detailed session-by-session
history of what's been fixed and why) — this README only covers getting the project running.

---

## 🚀 Installation & Setup

> **Note:** `run.bat` / the manual setup below get the core app (backend + frontend + Tor) running,
> but three optional Docker-based services (two stealth headless browsers and a Cloudflare WARP proxy)
> are needed for full coverage against Cloudflare-protected/JS-heavy sources. See
> [🐳 Docker Services](#-docker-services-cloakbrowser-botasaurus--cloudflare-warp) below — start those
> with `docker compose up -d` any time before or after the steps here.

### Option A: One-Click Launcher (Windows)
Double-click the **`run.bat`** file in the root workspace. This script will automatically:
1. Verify if Python is installed.
2. Initialize a Python virtual environment (`.venv`).
3. Upgrade `pip` and install all required modules listed in `requirements.txt`.
4. Run a pre-flight check to configure the Tor daemon (starts the Tor proxy automatically).
5. Open the web interface at `http://127.0.0.1:8000` (which serves the pre-built React application).
6. Start the backend Uvicorn development server.

### Option B: Manual Setup & Development Workflow (All OS)

#### 1. Backend Setup
1. **Navigate** into the project root directory.
2. **Create and activate a virtual environment**:
   - **Windows**:
     ```bash
     python -m venv .venv
     .venv\Scripts\activate
     ```
   - **macOS/Linux**:
     ```bash
     python -m venv .venv
     source .venv/bin/activate
     ```
3. **Install python packages**:
   ```bash
   pip install -r requirements.txt
   ```
   `pandas`/`pyarrow` are commented out — uncomment them if XLSX/Parquet export is needed. `easyocr` is
   also commented out (OCR is currently disabled — see [PDF & OCR Handling](#-pdf--ocr-handling)).
4. **Configure Environment Variables**:
   Create or edit the `.env` file in the root directory (based on `.env.example`) and configure your
   database and a secure JWT secret:
   ```bash
   DATABASE_URL=sqlite:///keywordscout.db      # or a postgresql:// URL for the app DB
   JWT_SECRET=your_secure_random_jwt_secret_key
   ```
   See [Configuration & Environment Variables](#-configuration--environment-variables) below for the
   full list of tunable `KS_*` settings (VPN phasing, pipeline logging, watchdog timeouts, etc.).

   **Before starting the application, verify that `.env` contains the intended database credentials.**
   The template uses a new local SQLite database by default. For a PostgreSQL app database or the optional
   `news_media.scraped_news` sync target, set the corresponding `DATABASE_URL` and/or `POSTGRES_*` values
   explicitly in the private `.env`. Do not rely on connection fallback values in source code, and never
   commit or hand over a populated `.env` file.
5. **Launch the FastAPI Server**:
   ```bash
   python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
   ```

#### 2. Frontend Setup
1. **Navigate** into the `frontend/` directory:
   ```bash
   cd frontend
   ```
2. **Install node dependencies**:
   ```bash
   npm install
   ```
3. **Run in Development Mode**:
   ```bash
   npm run dev
   ```
   *This starts the Vite dev server at `http://localhost:5173/`, proxying all `/api` requests to the
   backend. The legacy app is at `/`, the Trusted Sources dashboard is at `/ts`.*
4. **Build for Production**:
   ```bash
   npm run build
   ```
   *This compiles assets directly into the `/static` folder in the project root.*

---

## 🐳 Docker Services: CloakBrowser, Botasaurus & Cloudflare WARP

Three optional Docker services significantly improve reachability against sites that block plain
HTTP scraping (Cloudflare challenges, TLS-fingerprint blocks, interactive CAPTCHA/Turnstile
challenges). **The app works without them** — everything degrades gracefully to the generic crawl
pipeline if these containers aren't running — but a small, explicit set of domains need one of them
to be reachable at all. If you're setting this project up fresh, start all three before running a
full site-verification pass.

### Prerequisites

Install **Docker Desktop** (Windows/Mac) or **Docker Engine + Compose** (Linux) and make sure the
Docker daemon is running (`docker ps` should succeed, not error). No other manual downloads are
needed — everything else (base images, Chrome, Xvfb, browser automation packages) is pulled/installed
automatically by `docker compose up -d` the first time you run it (see below). The one real
prerequisite: **the build machine needs outbound internet access to Docker Hub *and* to
`dl.google.com` directly** — `botasaurus_service/Dockerfile` `wget`s the Google Chrome `.deb` straight
from Google's own CDN during its build step, not through Docker Hub. On a host with restricted/firewalled
egress (common on locked-down production hosts), that build step will fail unless both are reachable.

### What each service is

- **`cloakbrowser`** (port **8801**) — a small FastAPI wrapper (`cloakbrowser_service/`) around a real,
  stealth-configured headless Chromium browser (the `CloakBrowser` package, Playwright-based). Used for:
  1. **Discovery seeding** — for domains in `CLOAKBROWSER_SEED_DOMAINS` (`backend/queue_manager.py`),
     the crawler fetches the homepage/sitemap through this real browser first, since some sites only
     ever expose their real navigation links to a JS-executing client.
  2. **Fetch fallback** — `backend/crawler.py::fetch_page()` retries a failed fetch through it before
     giving up.
  3. **Network-response capture** — pass `capture_api_responses: true` to its `/fetch` endpoint and it
     records every JSON response the page loads during rendering; the fastest way to find a site's real
     (undocumented) data API for a client-rendered React/Next.js page with no server-rendered HTML at
     all. See `backend/adapters/sites/presidentsoffice_gov_lk_json.py` for a worked example.
- **`warp`** — runs Cloudflare's own WARP VPN client and exposes it as a local SOCKS5 proxy
  (`127.0.0.1:1080`), used as a last-resort transport for the domains listed in
  `config/warp_routed_domains.json` (currently `dawn.com` and `brecorder.com`) — both return a
  Cloudflare Managed Challenge to every other transport (direct connection, TLS-impersonated
  `curl_cffi`, a third-party VPN, even the CloakBrowser stealth browser) but respond cleanly once the
  request originates from Cloudflare's own network. **This is not a universal Cloudflare bypass** —
  confirmed it does *not* help every Cloudflare-challenged domain (e.g. `mizzima.com`/`bdnews24.com`,
  below) — don't assume it'll work for a new domain without testing first. See
  `backend/warp_routing.py`.
- **`botasaurus`** (port **8802**) — a small FastAPI wrapper (`botasaurus_service/`) around
  `botasaurus-driver`, a patched-Chromium browser automation library, run **headful inside the
  container against a manually-started Xvfb virtual display** (`Xvfb :99`, `DISPLAY=:99` — deliberately
  *not* Chrome's own `--headless` flag, which is fingerprinted and fails instantly against these
  domains). No visible window anywhere, but not detected as headless either. It's a narrowly-scoped
  **last-resort fetch fallback**, for the domains in `config/botasaurus_routed_domains.json` (currently
  `mizzima.com` and `bdnews24.com`) — both serve a real interactive Cloudflare Turnstile "verify you are
  human" challenge that no other transport in this project (TLS-impersonated `curl_cffi`, ExpressVPN,
  the CloakBrowser stealth browser, SeleniumBase UC Mode) could get past. **Confirmed working end-to-end
  as of 2026-08-30**: both domains now extract real articles reliably (a clean 5.5-hour full-dump run
  produced 369 real `bdnews24.com`-family articles with zero crashes or hangs). It's wired into **both** the
  generic pipeline's fetch path (`crawler.py`) and the per-site adapter transport
  (`backend/adapters/transport.py`), plus a dedicated homepage-link-seeding step
  (`_botasaurus_seed_links()` in `queue_manager.py`) since discovery itself needs to go through it too,
  not just individual article fetches.
  **Important limitation**: the container serves **one fetch at a time** (a single persistent browser
  instance) — the crawl worker pool automatically caps itself to 3 concurrent workers whenever any URL
  in a batch is botasaurus-routed, so a domain with a large article inventory will always take roughly
  `articles × ~12s` to fully crawl. If bulk throughput on these domains ever matters, the fix is a
  second botasaurus browser instance, not raising the worker cap.
  **Known open risk**: only verified working from a residential/office-network IP so far, not from a
  real production datacenter IP — datacenter IP ranges are a coarser risk signal to some WAFs than IP
  history. If it stops working once deployed, try routing it through the `warp` container's SOCKS5 proxy
  first (a plausible, untested-but-reasonable fix) before reaching for ExpressVPN (already proven not to
  help these 2 domains via other transports) or a paid CAPTCHA-solving service. See `CLAUDE.md`'s
  `botasaurus_service` section for the full decision tree.

### Starting all three services

```bash
docker compose up -d
```

This builds `cloakbrowser` and `botasaurus` on first run (a few minutes each) and pulls the `warp`
image, then starts all three in the background. Check they're healthy:

```bash
docker compose ps
# all three should show "healthy" after ~15-20s
```

You can also hit each service's `/health` endpoint directly:

```bash
curl http://127.0.0.1:8801/health   # cloakbrowser
curl http://127.0.0.1:8802/health   # botasaurus
docker exec keywordscout-warp warp-cli --accept-tos status   # warp has no HTTP /health -- see below
```

The **first time** the `warp` container starts, it needs to accept Cloudflare's Terms of Service and
register a new WARP client identity — this happens automatically (`WARP_SLEEP=5` gives it a few
seconds), but confirm it actually connected:

```bash
docker exec keywordscout-warp warp-cli --accept-tos status
# should print: Status update: Connected
```

If it prints `Disconnected`, run `docker exec keywordscout-warp warp-cli --accept-tos connect` once
manually and re-check.

### Stopping / restarting after a code change

`cloakbrowser_service/server.py` and `botasaurus_service/server.py` are baked into their respective
images at build time — if you edit either, rebuild that one service:

```bash
docker compose up -d --build cloakbrowser
docker compose up -d --build botasaurus
```

The `warp` service has no app code of its own (it's just Cloudflare's client), so it never needs a
rebuild — only a restart if it ever gets stuck:

```bash
docker compose restart warp
```

To watch a service's logs (e.g. while debugging why a fetch is failing):

```bash
docker compose logs -f botasaurus
```

### If Docker Desktop crashes or misbehaves under load

Running several Chrome-based services (Selenium + CloakBrowser + botasaurus) concurrently on a
memory-constrained host has been observed to crash Docker Desktop itself (`docker ps` returning a raw
`500 Internal Server Error`), sometimes leaving anonymous duplicate containers behind from Docker's own
crash-recovery. If this happens:
1. Check `docker ps -a` for anonymous duplicate-image containers (random names running the same images
   as your compose services) — a full `docker compose down` + `docker compose up -d` clears these.
2. On Windows, `wsl --shutdown` alone may not be enough — you may need to fully kill and relaunch every
   `Docker Desktop`/`com.docker.*` process before it recovers.
3. Kill any orphaned `chrome.exe`/`chromedriver.exe` processes on the host — on Windows, use PowerShell
   (`Get-Process chrome,chromedriver | Stop-Process -Force`), not `taskkill` via Git Bash, which mangles
   paths on some setups.

### Verifying which sites actually need these

`CLOAKBROWSER_SEED_DOMAINS` in `backend/queue_manager.py` and the `domains` lists in
`config/warp_routed_domains.json` and `config/botasaurus_routed_domains.json` are the lists to check —
all are small, explicit, and documented inline with *why* each domain is there. Everything else in
`config/urls.json` works fine without any of these containers running.

---

## 📊 Pipeline Run Logging

Every crawl execution — whether from the live app's queue worker or from `tools/verify_site.py` /
`tools/verify_all_sites.py` — is wrapped by `backend/pipeline_logger.py::PipelineRunLogger`. One run
(`process_search_query()` invocation) produces:

- **A month-partitioned log file**: `logs/<YYYY>/<MM>/<YYYY>-<MM>.log` — one file per calendar month,
  shared by all run types, with each line prefixed by a short run id
  (`[a1b2c3d4] crawl | ...`) so interleaved concurrent runs stay disentanglable. Includes a run header,
  one line per site (status, discovered/crawled/matched/failed counts, adapter used, duration), a
  keyword-efficacy block (flags any keyword with zero matches across every targeted site — the direct
  answer to "is keyword search actually working?"), and a run footer with the full counter summary.
- **A `pipeline_runs` database row** (plus one `pipeline_run_sites` row per domain) — queryable by the
  Trusted Sources dashboard's Pipelines page without ever grepping a log file. A row stuck in `RUNNING`
  is the built-in orphan detector for a crashed process.

Logging is designed to **never break a crawl** — every DB/file write is wrapped in a swallow-everything
guard, and counter mutation is lock-protected for genuine cross-thread safety (the crawl pipeline runs a
real `ThreadPoolExecutor` per keyword, unlike the single-threaded reference implementation this pattern
was adapted from).

Relevant environment variables (all optional, sane defaults):

| Variable | Default | Meaning |
|---|---|---|
| `KS_PIPELINE_LOG_DIR` | `<repo>/logs` | Root of the year/month log tree |
| `KS_PIPELINE_LOG_ENABLED` | `true` | Master off switch for file logging |
| `KS_PIPELINE_DB_LOG_ENABLED` | `true` | Write `pipeline_runs` rows (independent of file logging) |
| `KS_PIPELINE_BATCH_ID` | unset | Set automatically by `verify_all_sites.py` to group its child runs |

---

## 🧾 PDF & OCR Handling

A handful of trusted sources (government gazette/tender sites) publish content as PDFs, some of them
scanned images with no digital text layer. `backend/pdf_ocr.py::extract_pdf_text()` extracts text
natively via **PyMuPDF** (`pymupdf`, always enabled). An `easyocr`-based OCR fallback for genuinely
scanned pages exists in the same file but is **currently disabled** (commented out, along with
`easyocr` in `requirements.txt`) after it caused a full backend hang in production: a synchronous,
unbounded, first-use model load with no timeout and no process isolation triggered a native-level
memory-allocation stall on a CPU-only, memory-constrained host that no Python exception handler could
catch. Re-enabling it safely would need a GPU host plus process isolation and a hard timeout around the
OCR call. Until then, PDF-only sources with no digital text layer legitimately come back with no
extractable content, rather than being silently OCR'd.

---

## 🖥️ Trusted Sources Dashboard

Once the backend and frontend are running, log in with any existing account (the dashboard reuses the
main app's JWT login — there is no separate login form) and navigate to `/ts`. All `/api/ts/*` endpoints
require the same Bearer auth as the rest of the app.

Key behaviors worth knowing before using the Scheduler page in particular:
- **Keyword-mode parallelism comes from packing keywords into one job, not from many jobs.** The queue
  worker processes exactly one `SearchQuery` at a time; parallelism across keywords already exists
  *inside* a single query via a thread pool. A schedule with many keywords across the same source set
  collapses into one job by design — this is intentional and much faster than N separate jobs would be.
- **Keyword mode with no date cap is a much bigger job than full-dump mode.** Keyword searches are
  deliberately uncapped by date (they walk each site's entire archive); full-dump (keyword-free) runs
  are capped to a rolling 90-day window. A "verify_all_sites.py-like" fast turnaround needs full-dump
  mode — running all keywords against all sites with no date range can plausibly take the better part of
  a day.
- **A scoped run (e.g. 2 of 61 sources) can still take hours** if any targeted domain is routed through
  `botasaurus` (single-browser, serialized fetches) or has a very large candidate-URL pool — this is
  expected, not a hang.

See `app.md` for the full design document (every endpoint, every page's exact contents) and `CLAUDE.md`'s
2026-08-22 through 2026-08-30 session checkpoints for the build/bugfix history.

---

## ⚙️ Configuration & Environment Variables

Beyond `DATABASE_URL` / `POSTGRES_*` and `JWT_SECRET`, these `KS_*` variables tune crawl behavior (all
optional, with working defaults):

| Variable | Default | Meaning |
|---|---|---|
| `KS_DISABLE_VPN` | `false` | Skip ExpressVPN entirely; crawl Chinese sources over the normal connection |
| `KS_MAX_KEYWORD_WORKERS` | framework default | Thread pool size for parallel keywords within one run |
| `KS_FAST_WORKERS` / `KS_SELENIUM_WORKERS` | framework default | Per-engine crawl pool sizing |
| `KS_DOMAIN_RATE_LIMIT` | framework default | Per-domain request rate limiting |
| `KS_CRAWL_TASK_WATCHDOG_SECONDS` | `90` | Max time a single fetch task gets before the watchdog gives up waiting on it |
| `KS_VPN_PHASE_MAX_SECONDS` | `2700` (45 min) | Ceiling on the Chinese-source VPN phase before remaining URLs are left pending |
| `KS_MAX_JOB_DURATION_SECONDS` | `21600` (6h) | Hard ceiling before the job watchdog force-stops a stuck `SearchQuery` |
| `KS_MAX_BROWSER_PROCESS_AGE_SECONDS` | `360` | Age past which the reaper kills a tracked Selenium Chrome process |
| `KS_MAX_ORPHAN_BROWSER_AGE_SECONDS` | `900` | Age past which the reaper kills any automation-fingerprinted Chrome process, tracked or not |
| `KS_FINAL_SYNC_MAX_WAIT_SECONDS` | `120` | Bound on the abort/crash path's final blocking Postgres sync, so a wedged sync can't stall the whole queue worker |
| `KS_MAX_SITEMAP_DISCOVERY_SECONDS` | `35` | Time budget for sitemap/feed discovery per domain |
| `KS_SCHEDULE_INCREMENTAL_OVERLAP_HOURS` | see `recency_policy.py` | Overlap buffer applied to a schedule's "since last run" window |
| `KS_PIPELINE_LOG_DIR` / `KS_PIPELINE_LOG_ENABLED` / `KS_PIPELINE_DB_LOG_ENABLED` / `KS_PIPELINE_BATCH_ID` | see [Pipeline Run Logging](#-pipeline-run-logging) | |

If a variable you need isn't listed here, grep `os.environ`/`os.getenv` calls in `backend/` — this table
covers the ones most relevant to running/tuning crawls, not an exhaustive list.

---

## 🧪 Running Diagnostic Tests

There is no pytest/npm-test runner configured — tests are standalone scripts executed directly:

```bash
python test_crawler.py                    # DB, URL validation, parser, exporter, classifier, Firecrawl normalizer smoke tests
python backend/test_site_search.py         # site-search form/AJAX detection unit tests
python test_crawl_stall_prevention.py      # watchdog/stall unit tests
python test_discovery_dedup.py             # discovery cache dedup unit tests
python test_vpn_phased.py                  # ExpressVPN phase-routing unit tests
python test_pipeline_logger.py             # PipelineRunLogger unit tests
python test_crawl_run.py                   # end-to-end crawl script (hits real network)
python test_schedule_crawl.py              # scheduler trigger script
```

To run a single `unittest` test case/method: `python -m unittest backend.test_site_search.TestSiteSearch.test_method_name`.

---

## 🔎 CLI Verification Tools

Two standalone scripts drive the real crawl pipeline end-to-end against one or many domains and print a
pass/fail scorecard — this is the definition of "done" for a site, and what `SITE_STATUS.md` is built
from. Both go through the same `pipeline_logger` instrumentation as a live app run.

```bash
# Verify a single domain
python tools/verify_site.py <domain> --keyword "<term>"     # keyword-mode
python tools/verify_site.py <domain> --keyword ""            # full-dump / keyword-free mode
python tools/verify_site.py <domain> --china                 # route through the Chinese-source VPN phase

# Verify every domain in config/urls.json (shells out to verify_site.py per domain)
python tools/verify_all_sites.py --months 3 --timeout 300
python tools/verify_all_sites.py --exclude freebalochistan.com,burmese.voanews.com
```

**Do not run these concurrently with each other or with the live app against the same SQLite file** —
concurrent writers throw `database is locked`. Serialize CLI verification runs, and avoid running one
while the app's own queue worker is mid-crawl.

For inspecting/resetting crawl-queue state directly:

```bash
python inspect_search_urls.py --list       # inspect/reset/export crawl queue state
```
- `--search-id <id>` / `--status <status>` / `--limit <num>` / `--export <path>`
- `--reset-failed` / `--reset-skipped` — requeue failed/skipped URLs for a search
- `--interactive` / `-i` — step-by-step console mode

---

## 🚦 Current Site Coverage

`SITE_STATUS.md` holds the regenerated, authoritative per-domain reachability table for the 61 trusted
sources — always check it (not this README) for the current number. As of 2026-08-31: **58/61 reachable
and extracting real content**, including `mizzima.com` and `bdnews24.com` (both fixed via the
`botasaurus` Cloudflare-Turnstile bypass above — see [Docker Services](#-docker-services-cloakbrowser-botasaurus--cloudflare-warp)).
The remaining 3 are understood, non-bug situations, not open problems: `mmbiztoday.com` and
`freebalochistan.com` are confirmed live and working but genuinely have no content inside the recency
window; `pri.gov.np`'s real content is scanned-image PDFs with no text layer, blocked on the currently-disabled
OCR path (see [PDF & OCR Handling](#-pdf--ocr-handling)). See `CLAUDE.md`'s session checkpoints for the
full history of what was fixed, when, and why a given domain is in whichever bucket it's in before
re-investigating one yourself.

---

## 🔐 Rate Limiting & Configurations

- **Rate Limiting**: endpoints are rate-limited via `slowapi`. `/api/results/{search_id}` is set to
  **300 requests/minute** to accommodate real-time front-end polling; the Trusted Sources notification
  count endpoint (polled every 45s) has similar headroom.
- **Database Configuration**: SQLite (default/dev) runs with **Write-Ahead Logging (WAL)** mode, a
  `NORMAL` synchronous level, and a 30-second busy timeout to reduce "database is locked" errors under
  concurrent writers. There is no Alembic — schema changes are hand-written `ALTER TABLE` guards in
  `backend/database.py::init_db()`.
- **PostgreSQL Configuration**: the production synchronizer connects via `DATABASE_URL` / `POSTGRES_*`
  env vars, auto-creating the target database on startup if missing. Treat any hardcoded fallback
  connection values in `database.py`/`postgres_integration.py` as placeholder/legacy, not real
  credentials — always set `DATABASE_URL` explicitly for a real deployment.
- **ExpressVPN Phase Routing**: Chinese sources route through a dedicated ExpressVPN Singapore phase by
  default, with a self-healing daemon restart if ExpressVPN's background service isn't running, and a
  direct-retry fallback (rather than failing every pending URL) if the VPN connection itself fails. Set
  `KS_DISABLE_VPN=true` to skip ExpressVPN entirely.
