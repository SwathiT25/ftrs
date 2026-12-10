> **Branch `dev-crawler` = Fortress V.2.** The Fortress app (below) plus the crawler separation: `collectors/` (crawler
> stack), `infra/` (egress gateway, monitoring, secrets), `processing/` (scheduled jobs: index, translate, NER, analytics),
> `appside/` (app-side workers). **Deploying (M3): start at [`deploy/M3_DEPLOY.md`](deploy/M3_DEPLOY.md)**, then
> [`deploy/README.md`](deploy/README.md). Architecture: `docs/v2/v2-architecture.html`, code map: `docs/v2/v2-code-map.html`.

> **Installing on a new (production) server: read [`deploy/PROD_DEPLOY.md`](deploy/PROD_DEPLOY.md) first** (wiring, folder layout,
> ordered install steps, LAN services, cut-over rules, known issues, credentials to rotate). Summary below.

# Fotress SNSF

An open-source intelligence (OSINT) platform combining a React dashboard with
multiple Python-based analysis pipelines: social media intelligence, news
intelligence, ADS-B flight tracking, satellite imagery, night-light analysis,
propaganda detection, and maritime intelligence.

The repository is a monorepo — a React/Vite frontend and a Python/FastAPI
backend, deployed together but developed independently.

## Modules

| Module | Route | Description |
|---|---|---|
| Instability Analysis (S2 Grid) | `/` | The dashboard: GDELT event severity on S2 cells, filters, metrics, news panel, alert rules (`/home` and `/s2-grid` redirect here) |
| ADS-B Flight Tracking | `/adsb-data/*` | Whole in-tree app: live map, time travel, rules, statistics, chat |
| Satellite Imagery | `/satellite-imagery` | The separate GeoInt satellite product in a frame, signed in with the person's SNSF account (no second login); address set by one root `.env` line, see [Docker](#3-docker-production) |
| Report Generator | `/summarizer` | Keyword report + PDF/email, Daily Digest, Alert Sessions |
| Social Media Monitoring | `/social-monitor` | Admin only; iframe over a separate deployment via `/social-app/` |
| Feedback | `/feedback` | Analyst feedback form |
| User Profile / User Management / Live User Tracking | `/user-profile`, `/user-management`, `/admin-usermanagement-tracking` | Account self-service; admin user management and session tracking |
| Social Media, News Media | `/social-media`, `/news-media` | Module pages whose "AI Chatbot" tab talks to `/api/query` / `/api/chat`; the dashboard part is mock data. Not in the left rail; both chats are also reachable from the floating chat on `/` |
| Fake News & Propaganda | `/fake-news-propaganda/*` | Check a claim against fact-checks and trusted news, live social and news feed, review and label posts. The Evidence Desk pages; its service runs separately and is reached at `/api/factcheck` (see [`docs/FAKE_NEWS_PROPAGANDA_MODULE.md`](docs/FAKE_NEWS_PROPAGANDA_MODULE.md)). Replaces the old Propaganda Detection placeholder; `/propaganda-detection` redirects |
| Night Light, GenAI Maritime | `/night-light-satellite`, `/genai-maritime` | Placeholder pages with mock data only |

Every route requires a signed-in session. See `docs/FRONTEND_AUDIT_2026-10-03.md` for the
current list of known frontend bugs.

## Architecture

```
Fotress_SNSF/
├── src/                    React frontend (Vite, React Router v7)
│   ├── pages/              One folder per module, mapped to a route
│   ├── layout/              Shared shell: top bar, side menus, chat panel, alerts
│   ├── components/ui/       Reusable UI primitives
│   └── router.jsx           Route table
├── backend/                Python backend
│   ├── app/                 Social media RAG backend (FastAPI)
│   │   ├── agents/           2-agent pipeline: Scout -> Analyst (see backend/ARCHITECTURE.md)
│   │   ├── retrieval/         FAISS + Postgres FTS + fusion + rerank
│   │   ├── tools/             LLM-callable retrieval/analytics tools
│   │   └── ingestion/         Embedding + FAISS index build scripts
│   ├── news_backend/        GDELT news RAG backend (FastAPI)
│   ├── summarizer_backend/  Report Generator, Daily Digest, Alert Sessions (/api/summarizer)
│   ├── s2grid_backend/      S2 Grid severity map + alert rules (/api/s2)
│   ├── adsb_backend/        ADS-B flight tracking (/api/adsb, prefix-stripped)
│   ├── socialmon_backend/   Social Monitoring admin API (/api/socialmon; unused by this frontend)
│   ├── feedback_backend/    Analyst feedback (/api/feedback)
│   ├── auth/                Shared accounts, JWT, session tracking
│   ├── unified_api.py       Single ASGI entry point routing all seven backends by path
│   └── vendor/yukta/        Agent framework (git submodule-like, cloned separately)
├── docker-compose.yml       Production stack (backend + nginx-served frontend + Phoenix)
├── nginx.conf               Frontend nginx: SPA, /api proxy, /social-app proxy
├── docs/                    Audits and reports (e.g. FRONTEND_AUDIT_2026-10-03.md)
├── API.md                    REST API reference (auth, social, news)
└── CLAUDE.md                 Guidance for AI coding agents working in this repo
```

The backend exposes one unified API (`backend/unified_api.py`) that composes
seven independent FastAPI apps — social, news, summarizer, S2 grid, feedback,
Social Monitoring and ADS-B — routed deterministically by path prefix (the last
two have their prefixes stripped). See [`API.md`](API.md) for the full
endpoint reference and [`backend/ARCHITECTURE.md`](backend/ARCHITECTURE.md)
for the social pipeline's stage-by-stage design.

## Production hand-off (new server, full standalone chain)

The chain is crawlers → landing Postgres → processing (translate, NER, embeddings, analytics) → preproc indexer → OpenSearch
(`full-articles-v1`, `social-posts`, `satp-v1`) → backend `:8300` + frontend `:8301`, plus GTM, tiles, Night Light, GeoInt and weather.

**What you need**

| Item | Where it comes from | Holds |
|---|---|---|
| This git repo | `git clone https://github.com/sharanraj369/Crawler_Preprocessing.git <FORTRESS_ROOT>/teamrepo` (the folder **must** be named `teamrepo`) | all code, compose files, scripts, docs, and the code of the crawler folders under `external/` |
| `fortress-prod-handoff-<date>.zip` (private, copied by hand) | made on the old server by `deploy/make_prod_zip.py` | `fortress.env` (every settings/secret file), `nas.env`, login sessions, original crawler account/API config files, a copy of `PROD_DEPLOY.md` |
| `fortress-browser-profiles-<date>.zip` (optional) | same script | Chrome logins of the browser crawlers |

Not in git on purpose: `.env` files, `*.pw`, `secrets*/`, sessions and browser profiles, databases, search indices, crawler output, logs,
model weights (except the small GTM heads and `lid.176.ftz`). Crawler config `.json` files that held logins are committed with the
secret values replaced by `<redacted>`; the zip carries the originals.

**Folder layout** (`FORTRESS_ROOT` = the folder that holds `teamrepo`)

```
FORTRESS_ROOT/
├── teamrepo/                       this repo
│   └── external/<name>/            code of the sibling crawler folders (copied out by deploy/siblings.sh)
├── social-live-copy/social_media/  news-live-copy/  nightlight/nightlight_satellite/  weather/  tiles/  geoint/
└── GDELT_Topic_Metrics_Pipeline/   same code as teamrepo/processing/gtm (offline bge-m3 model goes in assets/hf_cache)
```

**Install in short** (details and checks: `deploy/PROD_DEPLOY.md`)

```bash
bash deploy/preflight.sh                          # read-only checks: Docker, ports, LAN services, disk, RAM
bash deploy/siblings.sh sync                      # external/* and processing/gtm -> FORTRESS_ROOT
unzip fortress-prod-handoff-<date>.zip -d ~/handoff    # then set FORTRESS_ROOT and HOST_IP at the top of fortress.env
python3 deploy/env_split.py --in ~/handoff/handoff/fortress.env    # writes every settings file (mode 600)
cp -a ~/handoff/handoff/sessions/. "$FORTRESS_ROOT"/   # logins + original crawler config files (after env_split)
bash deploy/images.sh build                       # or: images.sh load (images saved on the old server)
DRY_RUN=1 bash deploy/stack.sh up                 # prints the plan, changes nothing
bash deploy/stack.sh up                           # net landing egress crawlers app wire dbgate relays processing preproc gtm tiles ...
bash deploy/stack.sh verify
```

Rules that matter: never run the same crawlers on two servers at once (stop them on the old server first); the frontend bakes the
`VITE_*` addresses at build time (rebuild it after changing the root `.env`); change the bootstrap admin password before use; two
website-scraper files (`news-live-copy/website-scraper/config/keywords.json`, `urls.json`) are not in git and must be copied from
the old server with sudo.

## Prerequisites

- **Node.js** 18+ and npm
- **Python** 3.10 (the backend's `requirements.txt` is frozen from this
  version; see the Python version note below for 3.12)
- **PostgreSQL** with `pgvector`, reachable from the backend
- Access to an LLM inference endpoint and an embedding/rerank service (BGE-M3)
- Docker + Docker Compose (optional, for containerized deployment)

## Getting started

### 1. Frontend

```bash
npm install
npm run dev       # Vite dev server on http://localhost:3000, proxies /api to the backend
```

`npm run dev` runs Vite only (`proxy.cjs` was deleted when ADS-B was ported
in-tree). On IS4T-X6-G `vite dev` currently hits the host's inotify watcher
limit (`ENOSPC`) because it watches `backend/` and `social_media/` too; until
`server.watch.ignored` is added, use `npm run build && npm run preview`.

Other frontend scripts:

```bash
npm run build      # production build (outputs to dist/)
npm run lint        # oxlint
npm run preview     # preview the production build locally
```

The dev-server API proxy target is configured in `vite.config.js`. It
defaults to **`http://localhost:8302`**, which on IS4T-X6-G is a different
project's backend, so set `VITE_API_TARGET=http://localhost:8300` (in the root
`.env` or your shell) to use this repo's backend. In the Compose deployment,
nginx forwards `/api/*` to the `backend:8300` service.

### 2. Backend

```bash
cd backend
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
pip install --no-deps -e vendor/yukta
```

Create `backend/.env` with your Postgres, LLM, and embedding endpoint
config (see the knobs table below and `backend/config.py` for the full set
of required/optional variables; `backend/news_env.template` documents the
news backend's own set separately).

`vendor/yukta` is committed as a bare gitlink with no `.gitmodules`, so it
does not populate on clone — fetch it explicitly:

```bash
git clone https://github.com/VCoder4646/yukta.git vendor/yukta
```

**Python 3.12 note:** `requirements.txt` pins `backports.asyncio.runner`,
which has no distribution for Python ≥3.11 and aborts the install. Filter it
out on 3.12:

```bash
grep -v '^backports\.asyncio\.runner' requirements.txt | pip install -r /dev/stdin
```

**Build the FAISS index** (required before any query on a fresh clone — it
only issues `SELECT`s, no writes to the database):

```bash
python -m app.ingestion.build_faiss_index
```

**Run it** (must use the venv — system `uvicorn` will crash and login will fail):

```bash
uvicorn unified_api:app --host 0.0.0.0 --port 8300   # all seven backends (what the container runs)
# dev, from backend/ with its venv active: add --reload, or run ./run_dev.sh

python -m pytest tests/ -v      # offline tests, no external services needed
```

See [`HOW_TO_RUN.md`](HOW_TO_RUN.md) for the full two-terminal workflow and
login troubleshooting.

`GET /health` reports configuration readiness (Postgres/LLM configured,
whether a distinct fast model is set, retrieval mode) rather than mere
process liveness.

### 3. Docker (production)

```bash
docker compose -p fotress_snsf-fork -f docker-compose.yml up -d --build
```

This builds and runs the backend (port `8300`), the frontend behind nginx
(port `8301`), and Phoenix tracing (UI/OTLP HTTP on `6018`, OTLP gRPC on
`4317`). Backend spans are exported in-network to `http://phoenix:6006/v1/traces`
under the shared `fortress-media-rag` Phoenix project.

- `-p fotress_snsf-fork`: the root `.env` sets `COMPOSE_PROJECT_NAME` to another stack's name on IS4T-X6-G.
- `-f docker-compose.yml`: skips a local, untracked `docker-compose.override.yml` if one exists.
- The backend build clones Yukta (`VCoder4646/yukta` pinned in `backend/Dockerfile`), so `GITHUB_USER` and
  `GITHUB_TOKEN` must be set in the root `.env`.
- Set `PHOENIX_VOLUME_NAME` in the root `.env` when the host's Phoenix volume is not `fotress_snsf_phoenix-data`.

**Satellite Imagery single sign-on** needs one line, `VITE_SATELLITE_IMAGERY_URL=<GeoInt address>` in the root
`.env`. The frontend frames that address, and the compose file hands the same value to the backend as
`SNSF_SSO_GEOINT_URL`, so SNSF accepts GeoInt's sign-in callback from that address only (set `SNSF_SSO_GEOINT_URL`
in `backend/.env` to override). Empty means the `/api/auth/sso/*` endpoints answer 404 and GeoInt shows its own
login page. On the GeoInt side, `GEOINT_SSO_SNSF_URL` must point at this SNSF.

## Configuration

Everything backend-side is environment-driven via `backend/.env`. There are
no production defaults: a missing required value raises a config error
rather than silently falling back, so a missing `.env` can never
accidentally connect to production.

Notable tuning knobs (full list in `backend/README.md`):

| Variable | Default | Why you'd change it |
|---|---|---|
| `FAST_LLM_MODEL` | falls back to `LLM_MODEL` | no remaining consumer in the social-media pipeline since the Researcher/Planner stages it served were merged into Scout (main tier only) - kept for the news backend's own use |
| `RECENCY_HALF_LIFE_DAYS` | `10.0` | raise if older-but-better evidence is being buried |
| `PER_PLATFORM_QUOTA` | `3` | raise to trade breadth for depth in cross-platform answers |
| `API_DEBUG` | `false` | `true` returns full per-stage `run_stats` on every response |

## Known issues

- **No pgvector ANN indexing.** `CREATE INDEX ... USING hnsw|ivfflat` on
  `vector` columns crashes the target Postgres host, regardless of row count.
  Retrieval uses client-side FAISS instead — see
  `backend/README.md#known-infra-issues`.
- **Conversation sessions.** Both the social and news backends store sessions in
  Postgres, so they survive a restart. The browser keeps session ids per
  browser, not per user, and doesn't clear them on logout (see the frontend audit, H2).
- **`GET /api/news/recent` is dead.** No client uses it, and its OpenSearch
  (`gdelt-chunks` on `10.10.180.48:9200`, hardcoded) has been down since
  2026-08-18.
- **Committed credential needing rotation.**
  `backend/app/ingestion/migrate_linkedin_gap.py` hardcodes credentials for a
  different system's database. It's in git history, so the fix is rotation,
  not just deleting the line.

## Documentation

- [`deploy/PROD_DEPLOY.md`](deploy/PROD_DEPLOY.md) — install on a new production server (start here for a deployment)
- [`deploy/README.md`](deploy/README.md) — deploy scripts (`stack.sh`, `env_collect/env_split`, `images.sh`, `move_data.sh`)
- [`HOW_TO_RUN.md`](HOW_TO_RUN.md) — local start / login troubleshooting (read this first)
- [`API.md`](API.md) — REST API reference for auth, social and news (other backends: see `CLAUDE.md` → API Reference)
- [`docs/FRONTEND_AUDIT_2026-10-03.md`](docs/FRONTEND_AUDIT_2026-10-03.md) — frontend bugs, UI/UX review, browser verification
- [`backend/README.md`](backend/README.md) — backend setup, configuration, and infra notes
- [`backend/ARCHITECTURE.md`](backend/ARCHITECTURE.md) — the social-media agentic pipeline, stage by stage
- [`CLAUDE.md`](CLAUDE.md) — guidance for AI coding agents working in this repo
