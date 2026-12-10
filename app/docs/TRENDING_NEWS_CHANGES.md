# Trending News port: env changes and changed files

Date: 17/11/2026. Branch: `Dev`, not committed yet.

Trending News (from the `news-engine-handover` project) now runs inside this app's backend process instead of being
a separate service. The backend exposes it under `/api/news/*` (News backend router). The frontend page is
`/trending-news`, with a shortcut icon next to the alert bell on the S2 Grid dashboard.

## 1. Environment changes

### `backend/.env` (new keys, in the block after `NEWS_PG_*`)

Passwords are left out here on purpose. Take them from the live `backend/.env`.

| Key | Value | Used by |
|---|---|---|
| `NEWS_DERIVED_PG_HOST` | `10.10.180.241` | `trending_backend/lib/news_pgstore.py`, the engine's own schema |
| `NEWS_DERIVED_PG_PORT` | `13355` | same |
| `NEWS_DERIVED_PG_DB` | `shaktidb_news` | same |
| `NEWS_DERIVED_PG_USER` | `news-media` | same |
| `NEWS_DERIVED_PG_PASSWORD` | *(secret)* | same |
| `NEWS_OS_URL` | `https://10.10.180.241:9200` | `lib/news_keyword.py`, OpenSearch story text |
| `NEWS_OS_USER` | `admin` | same |
| `NEWS_OS_PASSWORD` | *(secret)* | same |
| `NEWS_OS_VERIFY_CERTS` | `false` | same |
| `GEMMA_URL` | `http://10.10.180.241:30004/v1` | `lib/news_summary.py`, story summaries |
| `GEMMA_MODEL` | `gemma-4-26b-a4b-it` | same |
| `GEMMA_ENABLED` | `1` | same |
| `GEMMA_MAX_CONCURRENCY` | `2` | same |
| `GEMMA_MAX_PER_MIN` | `30` | same |
| `GEMMA_QUEUE_MAX` | `40` | same |
| `GEMMA_TIMEOUT_S` | `40` | same |

Optional keys the code reads, all left unset (code defaults apply): `NEWS_DERIVED_SCHEMA` (default `news_engine`),
`NEWS_DERIVED_PG_DISABLE`, `NEWS_STATE_DIR`, `NEWS_LOCK_PATH`, `NEWS_ENV_FILE`, `NEWS_REFERENCE_FILE`,
`NEWS_SUMMARY_CACHE`, `NEWS_CLUSTER_DEVICE`, `NEWS_LEGACY_CLUSTERING`, `NEWS_V2_CLUSTER_IST_HOURS`,
`NEWS_STORE_SCHEMA_FROM_PATH`, `GEMMA_MAX_TOKENS`.

Note: the engine's source-database lookup (`news_config.pg_settings()`) expects `NEWS_PG_DB` or `NEWS_PG_URL`. This
repo uses `NEWS_PG_DBNAME`. The API path never calls that lookup because all `NEWS_DERIVED_PG_*` keys are set. If
something does call it (for example `news_sources.py`), add `NEWS_PG_DB=shaktidb_news`.

`backend/.env.template` does not list the new keys yet.

### Root `.env` (frontend)

No new keys. The page calls the existing `/api` proxy.

## 2. Changed files

### Backend: modified

| File | Change |
|---|---|
| `backend/news_backend/main.py` | Imports the `trending` router and mounts it with `app.include_router(trending.router)` |
| `backend/Dockerfile` | Adds `COPY trending_backend ./trending_backend` |
| `backend/requirements.txt` | Adds `pycountry`, `scipy` and `shapely` |

### Backend: new

| Path | What it is |
|---|---|
| `backend/news_backend/routers/trending.py` | `GET /api/news/trending_meta`, `/api/news/bell`, `/api/news/bell_votes` and `POST /api/news/bell_feedback`. All of them require a signed-in user (`require_user`). A background thread warms the ranking data at startup |
| `backend/trending_backend/news_api.py` | The engine's API class (`NewsAPI`), copied from `news-engine-handover/api/news_api.py` |
| `backend/trending_backend/lib/news_*.py`, `stats_primitives.py` | 27 engine modules, copied from `news-engine-handover/scripts/lib/`. Only their imports were changed |
| `backend/data/geo/natural_earth_v5.1.2/` | Country and state GeoJSON (admin 0 and admin 1), plus `SHA256SUMS` |
| `backend/data/publisher_registry.csv` | The publisher list |
| `backend/data/bell_summaries.json` | Cached story summaries |
| `backend/requirements.py312.txt` | The requirements list for Python 3.12 |

### Frontend: modified

| File | Change |
|---|---|
| `src/router.jsx` | Lazy-loads `TrendingNews` and adds the route `/trending-news` (`ProtectedRoute`, no module RBAC, the same as Feedback and Translator). `moduleNameForPath` now names this route |
| `src/pages/S2Grid/S2Grid.jsx` | Renders `<TrendingIcon />` next to `AlertBell` in the top bar |
| `src/lib/dateFormat.js` | `trending-news` defaults to IST, because the API already returns IST timestamps |
| `src/lib/timezone.jsx` | Adds the label `'trending-news': 'Trending News'` |
| `src/pages/Login/Login.jsx` | Removes the "Forgot password?" link and the Register / Sign-in toggle, plus the now-unused `Link` import |
| `package.json`, `package-lock.json` | Adds `react-is@^19.3.1` |

### Frontend: new

| Path | What it is |
|---|---|
| `src/pages/TrendingNews/TrendingNews.jsx` | The page |
| `src/pages/TrendingNews/FilterBar.jsx` | Filters: country, taxonomy, keyword, window, dates |
| `src/pages/TrendingNews/StoryList.jsx` | The story list |
| `src/pages/TrendingNews/useTrendingNews.js` | Data hook over `/api/news/*` |
| `src/pages/TrendingNews/TrendingNews.module.css` | Styles |
| `src/pages/S2Grid/TrendingIcon.jsx` | The top-bar shortcut to `/trending-news` |

## 3. Deploy notes

- Rebuild both images: the backend has new Python packages and a new `COPY`, and the frontend has a new dependency.
- `trending_backend/lib/news_store.py` imports `fcntl`, which only exists on Linux. It runs in the container, but
  `uvicorn` will not import it on Windows.
