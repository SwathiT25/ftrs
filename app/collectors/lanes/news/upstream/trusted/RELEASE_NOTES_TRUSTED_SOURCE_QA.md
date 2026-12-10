# QA Release Notes: Trusted Source Scraping Tool

**Release Version:** v2.0.0-trusted-sources  
**Document Classification:** QA / Test Engineering Specification  
**Target Audience:** Testing & QA Team, Site Reliability Engineers, Data Operations  
**Date:** October 8, 2026  
**Build Target:** FastAPI 0.110+ (Python 3.10+) / React 18 + Vite Frontend / PostgreSQL 14+ / SQLite 3.35+ (WAL)  

---

## Executive Summary & Scope

This release note specifies the **currently implemented** capabilities, architecture, verified workflows, database integration, and test requirements for the **Trusted Source Scraping Tool** (`website-scraper`).

### Scope
* Trusted Source web harvesting across 135 configured regional and national sources (58/61 active domains reachable).
* Automated discovery (Sitemap, RSS/Atom Feeds, Multi-level DOM crawl, bespoke site adapters).
* Anti-bot mitigation cascade (Direct HTTP, `curl_cffi` TLS impersonation, Headless Selenium, CloakBrowser, Botasaurus Turnstile solver, and Cloudflare WARP SOCKS5 egress).
* Tripartite database architecture: Operational SQLite WAL storage (`keywordscout.db`), Real-time Local PostgreSQL sync (`news_media.scraped_news` / `raw.scraped_articles_trusted`), and Shakti Production DB ingest.
* Keyword relevance matching (exact phrase, regex boundaries, recursive Boolean expressions `AND`/`OR`/`NOT`), and no-keyword rolling 90-day archive dump.
* Background IST-based (+5:30) scheduling with automatic 6-hour overlap incremental re-scraping.
* Web Management Dashboard, Pipeline Run Health drilldowns, Run abort controls, and Multi-format Data Export (CSV, JSON, XLSX, Parquet).

---

## 1. Project Architecture

The Trusted Source Scraping Tool operates as a distributed web ingestion platform that bridges client-side crawl orchestration with deep extraction and enterprise database persistence.

```
+--------------------------------------------------------------------------------------------------+
|                                           TESTER / USER                                          |
+--------------------------------------------------------------------------------------------------+
                                                 |
                                                 v
+--------------------------------------------------------------------------------------------------+
|                                FRONTEND: React 18 + Vite (SPA)                                  |
|   Dashboard | Sources Manager | Keywords Matrix | Scheduler (IST) | Run Details | Legacy Tools    |
+--------------------------------------------------------------------------------------------------+
                                                 |
                                                 | HTTP REST (JSON / Bearer JWT)
                                                 v
+--------------------------------------------------------------------------------------------------+
|                                    BACKEND: FastAPI 0.110+                                       |
|  - main.py (Lifespan Manager, SlowAPI Rate Limiting, Static SPA Server, Process Reaper)         |
|  - routers/trusted_sources.py (Pipelines, Sources, Keywords, Health, Scheduler, Stats APIs)      |
+--------------------------------------------------------------------------------------------------+
                                                 |
                                                 | Background Enqueue & Watchdog
                                                 v
+--------------------------------------------------------------------------------------------------+
|                                        ORCHESTRATION LAYER                                       |
|  - scheduler.py: 10s Polling Loop | IST (+5:30) Next-Run Math | Fan-out Query Builder           |
|  - queue_manager.py: SQLite FIFO Worker | Job Duration Watchdog | ThreadPoolExecutor             |
+--------------------------------------------------------------------------------------------------+
                                                 |
                        +------------------------+------------------------+
                        |                                                 |
                        v                                                 v
+-----------------------------------------------+ +-----------------------------------------------+
|             URL DISCOVERY ENGINE              | |               TRANSPORT CASCADE               |
|  - Sitemaps (XML / Gz)                        | |  1. Fast HTTP (requests / urllib3)            |
|  - RSS / Atom Feeds                           | |  2. TLS Impersonation (curl_cffi)             |
|  - Native Website Adapters (WP/Quintype/Feed) | |  3. Cloudflare WARP SOCKS5 (Port 1080)        |
|  - Bespoke Crawlers (Dawn, BRecorder, etc.)   | |  4. CloakBrowser Container (Port 8801)        |
|  - Discovery Cache (discovery_cache table)    | |  5. Botasaurus Turnstile Solver (Port 8802)   |
+-----------------------------------------------+ +-----------------------------------------------+
                                                 |
                                                 v
+--------------------------------------------------------------------------------------------------+
|                                    ARTICLE EXTRACTION PIPELINE                                   |
|  - Trafilatura 1.6+ Primary Text Extractor                                                       |
|  - Beautiful Soup 4 DOM Fallback with 95% Text Retention Threshold                               |
|  - Metadata Parser: JSON-LD, OpenGraph, Dublin Core, Canonical Links, Author Tag Parsing        |
|  - PyMuPDF Native PDF Text Stream Processing                                                     |
+--------------------------------------------------------------------------------------------------+
                                                 |
                                                 v
+--------------------------------------------------------------------------------------------------+
|                                   MATCHING & DEDUPLICATION ENGINE                                |
|  - Keyword Engine: Substring | Exact Word Boundary Regex | Recursive Boolean (AND, OR, NOT)     |
|  - Relevance Scoring: Title (+35), Description (+15), URL (+10), Body Density (+0 to 40)        |
|  - No-Keyword Recency Policy: 90-Day Rolling Window (KS_NO_KEYWORD_MAX_AGE_DAYS=90)              |
|  - Deduplication: Visited URL Set | MD5 Content Hash | 64-bit Charikar SimHash (Hamming <= 3)    |
+--------------------------------------------------------------------------------------------------+
                                                 |
                                                 v
+--------------------------------------------------------------------------------------------------+
|                                      DATA PERSISTENCE LAYER                                      |
|                                                                                                  |
|  1. OPERATIONAL SQLITE (keywordscout.db)                                                         |
|     - Pipeline Runs, Per-Site Run Logs, URL Cache, Scheduled Jobs, Users, Alerts                |
|                                                                                                  |
|  2. REAL-TIME LOCAL POSTGRESQL SYNC (news_media.scraped_news / raw.scraped_articles_trusted)     |
|     - Thread-safe UPSERT (ON CONFLICT (sourceurl) DO UPDATE)                                     |
|     - Heuristic Categorization & Rule-based Sentiment Analysis                                   |
|                                                                                                  |
|  3. REMOTE SHAKTI INGESTION (tools/ingest_to_trusted_server.py)                                   |
|     - Schema-preserving Push to shaktidb_news (raw.scraped_articles_trusted)                     |
+--------------------------------------------------------------------------------------------------+
```

---

## 2. Project Components Breakdown

| Subsystem | Key Files / Paths | Description & Responsibility | Status |
| :--- | :--- | :--- | :--- |
| **API Entry Point** | `backend/main.py` | FastAPI application initialization, Lifespan management, JWT auth endpoints, SlowAPI rate limiting, Process reaper thread, static single-page app mounting. | `IMPLEMENTED` |
| **Trusted Sources API** | `backend/routers/trusted_sources.py` | 30+ endpoints powering the Trusted Sources UI: pipelines, health metrics, source management, keywords, schedules, live runs, and alerts. | `IMPLEMENTED` |
| **Configuration Engine** | `backend/services/trusted_sources_config.py` | File-backed JSON store for sources (`config/urls.json`) and keywords (`config/keywords.json`) with stable integer ID backfilling. | `IMPLEMENTED` |
| **Scheduler** | `backend/scheduler.py` | Background polling loop (every 10s), IST (+5:30) datetime arithmetic, next-run scheduling, and schedule fan-out. | `IMPLEMENTED` |
| **Recency Policy** | `backend/recency_policy.py` | Unified 90-day cutoff for keyword-free runs and 6-hour overlap buffer calculation for incremental schedules. | `IMPLEMENTED` |
| **Execution Queue** | `backend/queue_manager.py` | Single-job FIFO queue worker, thread-pool task distribution across domains, cross-run deduplication checks. | `IMPLEMENTED` |
| **Crawler & Extraction** | `backend/crawler.py`<br>`backend/firecrawl_converter.py` | Cascade transport fetching, Trafilatura article extraction, Beautiful Soup fallback, DOM-density scoring, heuristic date parsing. | `IMPLEMENTED` |
| **Site Adapters** | `backend/adapters/` | 3-tier adapter system: WordPress REST API, Quintype JSON API, RSS/Atom feeds, declarative JSON configs, and bespoke Python scrapers. | `IMPLEMENTED` |
| **Deduplication** | `backend/simhash_dedup.py` | MD5 content hashing and 64-bit Charikar SimHash calculation (Hamming distance threshold $\le 3$). | `IMPLEMENTED` |
| **PostgreSQL Sync** | `backend/postgres_integration.py` | Background live sync, UPSERT on unique `sourceurl`, heuristic categorization, rule-based sentiment classifier. | `IMPLEMENTED` |
| **Shakti Server Ingest** | `tools/ingest_to_trusted_server.py` | CLI sync tool pushing local PostgreSQL records to Shakti database (`shaktidb_news` on port 13355). | `IMPLEMENTED` |
| **Watchdog & Reaper** | `backend/job_watchdog.py`<br>`backend/process_reaper.py` | Detects stalled crawls, reaps orphaned Chrome processes, aborts hung requests. | `IMPLEMENTED` |
| **Frontend UI** | `frontend/src/trusted/` | React 18 SPA: Dashboard, Sources Manager, Keywords Matrix, Scheduler, Pipeline Details, Legacy bridge. | `IMPLEMENTED` |
| **Data Exporter** | `backend/exporter.py` | Generates UTF-8-BOM CSV, JSON, XLSX, and Parquet output files. | `IMPLEMENTED` |
| **PDF Text Extraction** | `backend/pdf_ocr.py` | Native text extraction from digital PDF documents via PyMuPDF. | `IMPLEMENTED` |

---

## 3. Prerequisites & System Requirements

### Hardware & Operating System
* **Operating System:** Linux (Ubuntu 22.04 LTS or 24.04 LTS recommended) or Windows Server with bash support.
* **CPU:** Minimum 4 Cores (8 Cores recommended for concurrent Chrome/Botasaurus tasks).
* **RAM:** Minimum 8 GB (16 GB recommended when running Docker anti-bot containers).
* **Storage:** Fast SSD with $\ge 20\text{ GB}$ available space (SQLite WAL and Chrome cache generate intensive I/O).

### Software Requirements
* **Python:** `3.10` or `3.11` (Virtual environment mandatory).
* **Node.js:** `v18.x` or `v20.x` with `npm` (Required only if rebuilding frontend).
* **Docker & Docker Compose:** Version 24+ (Required for WARP, CloakBrowser, and Botasaurus containers).
* **Google Chrome:** Version 120+ installed on host if running local Selenium scraping.
* **PostgreSQL Client / Server:** PostgreSQL 14, 15, or 16.

### Network & Ports
| Port | Protocol | Service / Component | Purpose |
| :--- | :--- | :--- | :--- |
| **8000** | HTTP | Backend API & Static Web UI | FastAPI server (`http://127.0.0.1:8000`) |
| **5173** | HTTP | Vite Dev Server (Optional) | Frontend development server (`npm run dev`) |
| **1080** | SOCKS5 | Cloudflare WARP (`keywordscout-warp`) | Egress proxy for `dawn.com`, `brecorder.com` |
| **8801** | HTTP | CloakBrowser Service | Stealth browser rendering service |
| **8802** | HTTP | Botasaurus Service | Cloudflare Turnstile bypass for `mizzima.com`, `bdnews24.com` |
| **5432** | TCP | Local PostgreSQL Server | Target database (`news_media.scraped_news`) |
| **13355** | TCP | Remote Shakti Database | Remote target server (`shaktidb_news`) |

---

## 4. Installation & Environment Configuration

### Step 1: Clone and Prepare Virtual Environment
```bash
# Navigate to workspace
cd /home/sherya/anjali/website-scraper

# Create Python virtual environment
python3 -m venv .venv

# Activate environment
source .venv/bin/activate

# Upgrade packaging tools
pip install --upgrade pip setuptools wheel

# Install dependencies
pip install -r requirements.txt
```

### Step 2: Environment Variables (`.env`)
Create `.env` based on `.env.example`. **Never commit secrets to version control.**

```bash
# ==========================================
# Application & Authentication
# ==========================================
PORT=8000
HOST=0.0.0.0
APP_ENV=production
API_TOKEN=your_secure_bearer_token_here
JWT_SECRET_KEY=REDACTED
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=1440

# ==========================================
# Operational Database (SQLite WAL)
# ==========================================
DATABASE_URL=sqlite:///keywordscout.db

# ==========================================
# Target PostgreSQL Synchronization
# ==========================================
POSTGRES_HOST=localhost
POSTGRES_PORT=5432
POSTGRES_DB=keywordscout_sync
POSTGRES_USER=postgres
POSTGRES_PASSWORD=your_postgres_password_here
POSTGRES_SCHEMA=news_media
POSTGRES_TABLE=scraped_articles_trusted

# ==========================================
# Remote Shakti Production Ingestion (Optional)
# ==========================================
TRUSTED_DB_HOST=10.10.116.215
TRUSTED_DB_PORT=13355
TRUSTED_DB_USER=trusted_ingest_user
TRUSTED_DB_PASSWORD=your_trusted_password_here
TRUSTED_DB_NAME=shaktidb_news
TRUSTED_DB_SCHEMA=raw
TRUSTED_DB_TABLE=scraped_articles_trusted

# ==========================================
# Crawler Concurrency & Recency Rules
# ==========================================
KS_FAST_WORKERS=15
KS_SELENIUM_WORKERS=2
KS_NO_KEYWORD_MAX_AGE_DAYS=90
KS_SCHEDULE_INCREMENTAL_OVERLAP_HOURS=6
KS_PER_SITE_ARTICLE_LIMIT=500
```

---

## 5. Service Startup Procedures

### 5.1 Docker Anti-Bot Support Services (Mandatory for Full Coverage)
Before launching crawls against Cloudflare-protected sites (`dawn.com`, `brecorder.com`, `mizzima.com`, `bdnews24.com`), start the auxiliary Docker stack:

```bash
# Start WARP, CloakBrowser, and Botasaurus containers
docker compose up -d

# Verify container health
docker compose ps
```
*Expected Output:*
* `keywordscout-warp` (Port 1080): `healthy`
* `keywordscout-cloakbrowser` (Port 8801): `healthy`
* `keywordscout-botasaurus` (Port 8802): `healthy`

### 5.2 Starting the Backend Application
The FastAPI backend serves both the API endpoints and the precompiled React frontend from the `static/` directory.

```bash
# Ensure virtual environment is active
source .venv/bin/activate

# Launch via Uvicorn
uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

**Startup Sequence Verified in Logs:**
1. Logging configured (`keywordscout.main`).
2. SQLite initialized in **WAL mode** (`PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;`).
3. Schema migrations executed (`init_db()`).
4. Stuck jobs recovered (`recover_stuck_jobs()`).
5. Process reaper thread started (`start_reaper_thread()`).
6. Job duration watchdog started (`start_job_duration_watchdog()`).
7. Single-job queue worker started (`start_queue_worker()`).
8. Scheduler background loop started (`start_scheduler()`).

### 5.3 Frontend Options
* **Option A: Production / Default (No action needed):**
  The compiled frontend assets in `/static` are automatically served by FastAPI at `http://localhost:8000/`. Hard reloads on `/ts/*` routes are handled by the SPA fallback route in `backend/main.py`.
* **Option B: Frontend Development Mode (Hot Reload):**
  If QA or developers are modifying UI code:
  ```bash
  cd frontend
  npm install
  npm run dev
  ```
  Access via `http://localhost:5173/` (Vite automatically proxies `/api` calls to `http://localhost:8000`).

---

## 6. Database Architecture & Synchronization

The Trusted Source Scraping Tool utilizes a tripartite database architecture designed for high write throughput and zero lock contention.

```
+--------------------------------------------------------------------------------------------------+
|                                    1. OPERATIONAL SQLITE WAL                                     |
|                                       (keywordscout.db)                                          |
|                                                                                                  |
|  * pipeline_runs: Primary crawl execution runs (ID, trigger, status, counts, started_at)         |
|  * pipeline_run_sites: Per-domain execution breakdown (domain, URLs found, extracted, error)     |
|  * crawled_urls: Full crawled URL history, content_hash, simhash, match status                   |
|  * search_queries: Enqueued/active crawl tasks and configurations                                |
|  * search_schedules: Recurring schedule definitions (frequency, IST hour/min, next_run)         |
|  * discovery_cache: Shared domain discovery cache across multi-keyword queries                   |
|  * notifications: System alerts, pipeline failure warnings, and critical events                  |
+--------------------------------------------------------------------------------------------------+
                                                 |
                                                 | Real-Time Background Sync
                                                 | (backend/postgres_integration.py)
                                                 v
+--------------------------------------------------------------------------------------------------+
|                                  2. LOCAL POSTGRESQL SYNC TARGET                                 |
|                       (news_media.scraped_news / raw.scraped_articles_trusted)                   |
|                                                                                                  |
|  * Table Target: raw.scraped_articles_trusted (Configurable via POSTGRES_TABLE)                  |
|  * Primary Key: id BIGSERIAL                                                                     |
|  * Unique Constraint: sourceurl TEXT UNIQUE                                                      |
|  * Idempotent Write: ON CONFLICT (sourceurl) DO UPDATE                                           |
|  * Classification: Automatic heuristic topic and sentiment tagging                               |
+--------------------------------------------------------------------------------------------------+
                                                 |
                                                 | Scheduled / On-Demand Sync Tool
                                                 | (tools/ingest_to_trusted_server.py)
                                                 v
+--------------------------------------------------------------------------------------------------+
|                                  3. REMOTE SHAKTI PRODUCTION DB                                  |
|                            (shaktidb_news @ 10.10.116.215:13355)                                 |
|                                                                                                  |
|  * Final enterprise repository for trusted source intelligence                                   |
|  * Additive schema migrations only (never drops or overwrites columns)                           |
+--------------------------------------------------------------------------------------------------+
```

### PostgreSQL Synchronized Article Schema (`raw.scraped_articles_trusted`)
| Field Name | Type | Key / Constraint | Description |
| :--- | :--- | :--- | :--- |
| `id` | `BIGINT` | `PRIMARY KEY` | Auto-incrementing unique identifier. |
| `keyword` | `TEXT` | `NOT NULL`, Indexed | Associated keyword from search query, or empty for full dump. |
| `article_title` | `TEXT` | Mapped from `title` | Full extracted title of the article. |
| `sourceurl` | `TEXT` | `UNIQUE`, Indexed | Full canonical web URL. Used as UPSERT conflict element. |
| `source` | `TEXT` | Indexed | Publisher domain or registered media label. |
| `author` | `TEXT` | None | Extracted author / byline name (or "Unknown"). |
| `published_date` | `TIMESTAMP` | Indexed | Genuinely extracted article publication date (UTC). |
| `scraped_at` | `TIMESTAMP` | None | UTC timestamp when the article was scraped and synced. |
| `language` | `VARCHAR(20)`| None | Detected language code (`en`, `ur`, `my`, `ne`, etc.). |
| `country` | `VARCHAR(50)`| None | Inferred country / geographical coverage. |
| `summary` | `TEXT` | Max 5000 chars | Lead description or generated snippet. |
| `article_content`| `TEXT` | **Unrestricted** | **Complete article body text (Zero artificial truncation).** |
| `sentiment` | `VARCHAR(20)`| None | Heuristic sentiment classification (`positive`, `negative`, `neutral`). |
| `category` | `VARCHAR(100)`| None | Subject theme (Maritime, Defence, Security, Politics, etc.). |
| `image_url` | `TEXT` | None | Primary lead/hero image URL. |
| `crawl_id` | `UUID` | Indexed | Stable UUIDv5 generated from search query ID. |
| `status` | `VARCHAR(20)`| Indexed | Processing status (`matched`, `processed`). |
| `created_at` | `TIMESTAMP` | Default NOW() | Creation timestamp. |
| `updated_at` | `TIMESTAMP` | Default NOW() | Timestamp of last modification/refresh. |

---

## 7. URL Discovery & Transport Cascade

The Trusted Source Tool supports multiple discovery strategies that adapt automatically to the architecture of target news websites.

```
                        Target Domain / URL
                                 |
                                 v
        +--------------------------------------------------+
        | Does a Bespoke or Framework Adapter Exist?        |
        +--------------------------------------------------+
               /                                    \
       YES   /                                        \   NO
            v                                          v
+-------------------------------+              +-------------------------------+
| Tier 1: Per-Site Adapter      |              | Tier 2: Generic Discovery     |
| - WordPress REST API          |              | - Sitemap.xml / Sitemap_index |
| - Quintype JSON API           |              | - RSS / Atom Feed Feeder      |
| - Bespoke Python Scrapers     |              | - Multi-level DOM Link Crawl  |
+-------------------------------+              +-------------------------------+
            \                                          /
             \--------------------+-------------------/
                                  |
                                  v
+------------------------------------------------------------------------------+
|                           TRANSPORT FALLBACK CASCADE                         |
|                                                                              |
|  1. Fast HTTP (requests / curl_cffi)                                         |
|     -> Direct connection for standard static HTML & REST APIs                |
|                                                                              |
|  2. Cloudflare WARP SOCKS5 Proxy (Port 1080)                                 |
|     -> Routed for Cloudflare Managed Challenges (dawn.com, brecorder.com)     |
|                                                                              |
|  3. Headless Chrome (Selenium)                                               |
|     -> Used for client-side rendered Single-Page Applications                |
|                                                                              |
|  4. CloakBrowser Container (Port 8801)                                       |
|     -> Stealth anti-detect browser for basic bot-protection scripts          |
|                                                                              |
|  5. Botasaurus Container (Port 8802)                                         |
|     -> Headful Chrome under Xvfb for interactive Turnstile solvers           |
|        (mizzima.com, bdnews24.com)                                           |
+------------------------------------------------------------------------------+
```

### Verified Domain Coverage Scoreboard
As verified by the test harness (`tools/verify_all_sites.py`):
* **Reachable & Extracting:** **58 of 61 Target Sources**
* **Known Unreachable / Stale Domains:**
  1. `mmbiztoday.com` (Domain offline / DNS NXDOMAIN).
  2. `freebalochistan.com` (Domain expired / connection timed out).
* **Restricted Content Sources:**
  1. `pri.gov.np` (Scanned image PDFs without embedded text streams; native text extraction returns empty).

---

## 8. Keyword Matching & Relevance Scoring

### 8.1 Matching Modes
When keywords are configured, the crawler matches candidate pages against text extracted from four distinct DOM locations: Title, Description/Snippet, Source URL, and Article Body.

1. **Substring Match (`match_type: "substring"`):** Standard case-insensitive or case-sensitive substring inclusion.
2. **Exact Word Boundary (`exact_match: true`):** Uses regex word boundaries (`\bkeyword\b`) to eliminate partial word false positives (e.g., matching "war" inside "software").
3. **Boolean Query Expressions:** Recursive-descent parser (`evaluate_boolean_query`) supporting:
   * `AND` operator: Both terms must match (`navy AND submarine`).
   * `OR` operator: Either term matches (`defense OR security`).
   * `NOT` operator: Excludes pages containing term (`missile NOT ballistic`).
   * Parentheses: Precedence grouping (`(china OR pakistan) AND border`).

### 8.2 Relevance Scoring Algorithm
When keywords are specified, the relevance score (0.0 to 100.0) is calculated deterministically via `_calculate_relevance_score()` in `backend/crawler.py`:

$$\text{Relevance Score} = \text{Score}_{\text{title}} + \text{Score}_{\text{desc}} + \text{Score}_{\text{url}} + \text{Score}_{\text{body}}$$

| Matched Location | Weight / Points | Condition |
| :--- | :--- | :--- |
| **Article Title** | **+35.0 pts** | Keyword appears in `title`. |
| **Description / Snippet** | **+15.0 pts** | Keyword appears in meta description or lead paragraph. |
| **Source URL Path** | **+10.0 pts** | Keyword appears in slug / URL path. |
| **Body Keyword Density** | **+0.0 to +40.0 pts** | Proportional density: $\min\left(40.0, \frac{\text{keyword\_count}}{\text{word\_count}} \times 2000\right)$<br>*(A 2.0% keyword density earns the full 40.0 points).* |

* **Keyword-Free Scrapes:** Automatically assigned a score of **100.0**.

---

## 9. 90-Day Recency & Incremental Scraping Policies

### 9.1 No-Keyword Full Dump Policy
When a crawl runs without keywords (or in `full_dump` mode):
* **Recency Cap:** The engine applies a rolling 90-day cutoff (`KS_NO_KEYWORD_MAX_AGE_DAYS=90`) defined in `backend/recency_policy.py`:
  $$\text{Cutoff Date} = \text{UTC Now} - 90\text{ days}$$
* **Discovery Filtering:** Articles with published dates older than 90 days are discarded at discovery time—they are never downloaded or stored.
* **Keyword Searches are UNCAPPED:** If a query contains keywords, **no date cap is applied**, allowing deep archive crawling.

### 9.2 Incremental Schedule Policy
For recurring schedules configured with `incremental: true`:
* **First Run (`last_run = None`):** Crawls the entire scope (up to 90 days for full dumps; full archives for keyword runs).
* **Subsequent Runs (`last_run` exists):** The query builder sets:
  $$\text{date\_range\_start} = \text{schedule.last\_run} - 6\text{ hours}$$
  *(The 6-hour overlap absorbs network latency, clock drift, and late-published articles).*
* **Deduplication:** Any article previously collected within the 6-hour overlap is matched against the database and safely updated via UPSERT (`ON CONFLICT (sourceurl) DO UPDATE`).

---

## 10. Scheduler Implementation & Timing Mechanics

The scheduler operates as a background thread spawned during FastAPI lifespan startup:
* **Polling Interval:** Checks database every **10 seconds** for active schedules where `next_run <= now(UTC)`.
* **Timezone Semantics:**
  * User inputs on the Scheduler page are entered in **India Standard Time (IST, UTC+5:30)**.
  * The backend (`calculate_next_run`) calculates execution time in IST and converts back to UTC before storing in `next_run`.
* **Fan-Out Grouping:**
  Schedules fan out into **one SearchQuery per distinct URL target set**, enabling parallel crawling of multiple keywords over shared domains without duplicating requests.
* **Timing of `last_run` Update:**
  `schedule.last_run` is updated to the current time **immediately upon enqueuing the search query into `pending` state**, and `next_run` is recalculated immediately.

---

## 11. Article Extraction Completeness & Truncation

* **Code Review Findings:** Code inspection across `crawler.py`, `firecrawl_converter.py`, and database models confirms **no artificial character truncation limit exists for article content**.
  * `CrawledURL.full_content` is defined as unbounded `Text`.
  * PostgreSQL `ScrapedNews.content` (`article_content`) is defined as unbounded `Text`.
  * Only the `summary` field is bounded (capped at 5,000 characters).
* **Extraction Fallback:** Trafilatura extracts clean main body text. If Trafilatura yields empty results or fails, Beautiful Soup DOM extraction runs with a **95% retention self-healing threshold** to strip boilerplate while preserving article text.

---

## 12. Timestamp & Timezone Architecture

| Timestamp Field | Source Origin | Format / Storage | Role & Usage |
| :--- | :--- | :--- | :--- |
| `published_date` | Extracted from article JSON-LD / `<meta>` / `<time>` tags. | UTC Datetime | Editorial publication timestamp. Rejects future dates. |
| `discovered_at` | Generated at crawl time in SQLite. | UTC Datetime | Time URL was found during discovery. |
| `scraped_at` | Generated at sync time in PostgreSQL. | UTC Datetime | Time article was written to PostgreSQL database. |
| `started_at` | Set when PipelineRun begins. | UTC Datetime | Execution start time. Displayed in UI as local time. |
| `finished_at` | Set when PipelineRun completes. | UTC Datetime | Execution completion time. |

*QA Note: Publication date and scrape date represent distinct business milestones. Discrepancies between them are expected and do not indicate a defect.*

---

## 13. Deduplication Architecture

1. **Per-Crawl Memory Dedup:** In-memory `visited_urls` set prevents re-fetching duplicate links within the same run.
2. **Cross-Run Database Dedup:** `crawled_urls` table checks URL existence. If an article already exists and content is unchanged, it is tagged as `ALREADY_IN_DB` and reused.
3. **SimHash Near-Duplicate Detection:**
   * Computes a 64-bit Charikar SimHash over tokenized body text.
   * If Hamming distance between two articles is $\le 3$, the article is flagged as a near-duplicate.
4. **PostgreSQL Target Dedup:** Governed by `UNIQUE(sourceurl)` with `ON CONFLICT (sourceurl) DO UPDATE`.

---

## 14. Dashboard Architecture & Metrics Trace

### Verified "Runs Today" Calculation Trace
The trace of the "Runs Today" counter was verified from UI to database:
1. **Frontend:** `DashboardPage.jsx` triggers `tsApi.listRuns({ limit: 10 })`.
2. **API Endpoint:** `GET /api/ts/pipelines/runs?limit=10` handled by `backend/routers/trusted_sources.py:list_pipeline_runs`.
3. **SQL Query:** Executes `SELECT * FROM pipeline_runs ORDER BY started_at DESC LIMIT 10`.
4. **Frontend Calculation:** Filters the returned 10 items for `started_at` matching today's local date.

* **QA Validation Finding:** Because the Dashboard query currently requests `limit=10`, if more than 10 pipeline runs occur in a single day, the "Runs Today" counter will reflect only today's runs present in the 10 most recent runs (capping at 10). This is documented under QA Validation Items.

---

## 15. Error Handling, Abort Controls & Exporters

### Error Handling & Resiliency
* **Per-Site Timeouts:** Each domain crawl is bounded by configurable timeouts.
* **Process Reaper:** `backend/process_reaper.py` runs every 60 seconds to reap zombie Chrome or Selenium processes.
* **Job Watchdog:** Detects crawls exceeding execution ceilings and marks them as stalled/failed.

### Crawl Abort Controls
* **Endpoint:** `POST /api/ts/pipelines/{pipeline_id}/abort` sets the run status to `ABORTED`.
* **State Preservation:** Articles scraped before the abort signal was received are preserved in SQLite and PostgreSQL.

### Export Capabilities
Exports are supported via `POST /api/export` and `GET /api/ts/export`:
* **CSV:** Generated with UTF-8-BOM (`utf-8-sig`) encoding for seamless Microsoft Excel compatibility.
* **JSON:** Full structured JSON array.
* **XLSX:** Multi-column Excel workbook via `openpyxl`.
* **Parquet:** Columnar binary format via `pyarrow` (when optional dependencies are installed).

---

## 16. Comprehensive QA Test Case Matrix

| Test ID | Module | Precondition | Test Steps | Expected Result | Priority | Status |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **TC-AUTH-01** | Security | Server running | Call `GET /api/ts/sources` without Bearer token. | HTTP 401 / 403 Unauthorized returned. | High | `IMPLEMENTED` |
| **TC-DISC-01** | Discovery | Valid source URL | Run crawl against Sitemap-enabled source. | Discovers articles from XML sitemap; respects 90-day cutoff. | High | `IMPLEMENTED` |
| **TC-DISC-02** | Discovery | RSS source | Run crawl against RSS/Atom source. | Parses feed entries and enqueues article URLs. | High | `IMPLEMENTED` |
| **TC-CRAWL-01** | Transport | Docker active | Crawl Cloudflare-protected site (`dawn.com`). | WARP proxy routes traffic; HTTP 200 clean extraction. | Critical | `IMPLEMENTED` |
| **TC-CRAWL-02** | Transport | Docker active | Crawl Turnstile-protected site (`mizzima.com`). | Botasaurus service solves Turnstile; articles extracted. | Critical | `IMPLEMENTED` |
| **TC-MATCH-01** | Matching | Keyword run | Run crawl with phrase "maritime security". | Matches Title, Desc, and Body; calculates score $\le 100$. | High | `IMPLEMENTED` |
| **TC-MATCH-02** | Matching | Boolean run | Run crawl with `navy AND submarine NOT civilian`. | Correctly applies Boolean logic; rejects excluded term. | High | `IMPLEMENTED` |
| **TC-REC-01** | Recency | No keyword | Launch full dump with no keywords. | Articles older than 90 days are skipped at discovery. | Critical | `IMPLEMENTED` |
| **TC-REC-02** | Recency | Keyword run | Launch keyword crawl on archive source. | Crawls articles beyond 90 days without date restriction. | High | `IMPLEMENTED` |
| **TC-SCHED-01** | Scheduler | Active schedule| Create daily schedule for 14:30 IST. | `next_run` stores correct UTC equivalent (09:00 UTC). | Critical | `IMPLEMENTED` |
| **TC-SCHED-02** | Scheduler | Incremental | Trigger 2nd run of incremental schedule. | `date_range_start` equals `last_run - 6h`; fetches new items. | Critical | `IMPLEMENTED` |
| **TC-SYNC-01** | DB Sync | Postgres active| Execute crawl producing 5 matched articles. | 5 records upserted to `scraped_articles_trusted`. | Critical | `IMPLEMENTED` |
| **TC-SYNC-02** | DB Sync | Duplicate URL | Run identical crawl twice. | PostgreSQL uses `ON CONFLICT`; updates metadata, no dups. | High | `IMPLEMENTED` |
| **TC-DASH-01** | Dashboard | Runs executed | Execute 3 runs today. | "Runs Today" KPI reflects 3; Health modal opens. | Medium | `IMPLEMENTED` |
| **TC-ABORT-01** | Control | Active run | Click "Abort" during crawl. | Run transitions to ABORTED; extracted articles preserved. | High | `IMPLEMENTED` |
| **TC-EXP-01** | Export | Stored articles | Request CSV export. | Downloads valid UTF-8-BOM CSV with complete text. | Medium | `IMPLEMENTED` |

---

## 17. Confirmed Known Issues vs. QA Validation Items

### 17.1 Confirmed Known Issues (Evidence-Backed)
1. **Stale / Offline Target Domains (2 Domains):**
   * `mmbiztoday.com`: Domain DNS resolution fails (NXDOMAIN).
   * `freebalochistan.com`: Connection times out; host server unreachable.
   * *Status:* Upstream domain availability failure.
2. **Nepali Government Scanned PDF Limitation (`pri.gov.np`):**
   * Scanned image PDFs lack digital text streams and yield empty content via native PyMuPDF parsing.
   * *Status:* Content format limitation.

### 17.2 QA Validation Items (To Be Verified During Testing)
1. **Article Completeness Verification:**
   * QA should test long-form analytical reports (>10,000 words) from WordPress and custom sources to confirm the DOM extractor captures the entire text without truncation.
2. **IST Rollover Across Day Boundaries:**
   * Verify schedules set for late evening IST (e.g., 23:30 IST), which map to the previous UTC calendar day (18:00 UTC), to confirm next-run intervals calculate accurately.
3. **Incremental Overlap Deduplication:**
   * Validate that the 6-hour overlap on incremental runs updates existing records without inflating total article count.

---

## 18. Release Acceptance Criteria

| Criteria | Verification Method | Acceptance Standard |
| :--- | :--- | :--- |
| **1. Service Startup** | Backend & Docker launch | FastAPI, WARP, CloakBrowser, and Botasaurus start cleanly with zero fatal errors. |
| **2. Reachability** | Test harness | $\ge 58$ of the 61 target media sources execute extraction successfully. |
| **3. Full Dump Recency** | No-keyword crawl | No articles older than 90 days are persisted to the database. |
| **4. Keyword Archiving** | Keyword crawl | Historical articles older than 90 days matching keywords are extracted successfully. |
| **5. Database Persistence** | PostgreSQL query | Scraped articles are persisted to `scraped_articles_trusted` with valid timestamps. |
| **6. Scheduling Execution** | Automated run | Scheduled jobs fire within 60 seconds of their calculated UTC time. |
| **7. Abort Stability** | Manual abort test | Active crawl aborts cleanly within 5 seconds without leaving zombie Chrome processes. |
| **8. Data Export** | File download | CSV, JSON, and XLSX files export with complete article bodies and UTF-8 encoding. |

---
*Document prepared and verified against the `/home/sherya/anjali/website-scraper` codebase.*
