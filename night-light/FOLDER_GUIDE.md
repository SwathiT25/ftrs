# night_light_crawler: what is in this folder

A restructured copy of `NightLight_Live`. The application is split into four services that talk to each other only through files on the NAS:

| Service | Job | Internet |
|---|---|---|
| `crawler` | downloads the VIIRS granules from NASA | **yes** (the only one) |
| `preprocessing` | turns raw granules into processed layers | no |
| `backend` | the API and the night-light database | no |
| `frontend` | the web UI (nginx) | no |

`crawler` and `preprocessing` run together on the server that has internet. `backend` and `frontend` run together on the server that has none.
All four share the NAS. **No NAS path, `data/` / `outputs/` path or database path was changed, and no feature code was edited**:
everything the application does is in the same files as before. What is new is the wiring: the files listed under "New files" below.

How the services connect: `docs/WIRING.md`. How to build, ship, start and troubleshoot: `docs/RUNBOOK.md`.

---

## Top level

| Path | What it is |
|---|---|
| `crawler/` | the download service |
| `preprocessing/` | the processing service |
| `backend/` | the API service (the whole application, with its scheduler switched off) |
| `frontend/` | the web UI and its nginx config |
| `shared/` | the small Python package all services use to exchange files (hand-off contract) |
| `deploy/` | the two compose files and the env-file examples |
| `docs/` | `WIRING.md` and `RUNBOOK.md` (the original application docs are in `backend/docs/`) |
| `tests/` | repository-level checks: each service is self-contained; copied code is identical to the backend's |
| `.dockerignore` | keeps data, secrets, tests and caches out of the images |
| `FOLDER_GUIDE.md` | this file |

## New files (the wiring)

| File | What it does |
|---|---|
| `shared/nightlight_shared/handoff.py` | the contract: `ready/`, `processed/`, `control/`, `state/` files in `<DATA_DIR>/_handoff`; atomic writes |
| `shared/nightlight_shared/runner.py` | runs a pipeline command as a child process: log file, low CPU / IO priority, stop on request |
| `crawler/crawler_service/main.py` | `CrawlerManager`: the original `AutoPipelineManager` (scheduler, retries, status texts) with the download half of its cycle; publishes `ready` markers, answers UI requests |
| `crawler/crawler_service/cycle.py`, `preprocessing/preprocessing_service/cycle.py` | GENERATED from the original `run_daily_cycle` text (the download half / the processing half); never edited by hand |
| `scripts/generate_cycles.py` | cuts those two halves out of the original file, with assertions; `--check` is run by the tests |
| `preprocessing/preprocessing_service/main.py` | `PreprocessingManager`: the original manager with the processing half of the cycle; takes the oldest night with a new `ready` marker, keeps the original retry / recovery rules, publishes `processed` markers |
| `backend/backend_service/main.py` | starts the unchanged application, routes the UI buttons / status through `_handoff`, merges the services' state files into `auto_pipeline_config.json` / `auto_pipeline.log`, registers new nights in the database, pre-builds the map cache, checks the UI lists the night |
| `preprocessing/service/jpss_live/api.py` | one function copied verbatim from the backend's `api.py` (see `docs/WIRING.md`) |
| `crawler/Dockerfile`, `preprocessing/Dockerfile`, `backend/Dockerfile` | one image per service (same base image, user, absolute project path and environment as the original image) |
| `crawler/service/jpss_live/auto_pipeline.py`, `preprocessing/service/jpss_live/auto_pipeline.py` | the ORIGINAL scheduler / cycle file, byte-identical to the backend's (a test checks it) |
| `crawler/requirements.txt`, `preprocessing/requirements.txt` | the same pinned versions as the original, only what each service needs |
| `deploy/docker-compose.crawler-preprocessing.yml` | crawler + preprocessing, with the original NAS / `data/` / `outputs/` mounts |
| `deploy/docker-compose.backend-frontend.yml` | backend + frontend, with the original NAS / `data/` / `outputs/` mounts |
| `deploy/env/*.env.example` | settings per service (copy to `*.env`); only `crawler.env` holds NASA credentials |
| `*/tests/` and `tests/` | tests for the wiring (see the end of this file) |

---

## `crawler/`: download service

```
crawler/
├─ crawler_service/main.py          the service: CrawlerManager (new)
├─ crawler_service/cycle.py         the download half of the original cycle (generated)
├─ service/
│  ├─ jpss_live/__init__.py
│  ├─ jpss_live/auto_pipeline.py    the original scheduler and cycle (unchanged); retention.py beside it (unchanged)
│  ├─ jpss_live/fotress_store/
│  │  ├─ downloader.py              NASA CMR / LAADS search, ranking by sun / moon / cloud / view angle, download (unchanged)
│  │  ├─ download_cli.py            the command line the service runs (unchanged)
│  │  ├─ naming.py                  file and folder naming convention (unchanged)
│  │  └─ __init__.py                `JPSS_STORE=fotress` switch (unchanged)
│  ├─ config/config.yaml            area (`domain`), satellites, product prefixes (unchanged)
│  └─ tests/                        the original downloader tests (unchanged)
├─ download/                        the original downloader, kept as the fallback: download.py, config.py, ncio.py (unchanged)
├─ tests/                           wiring tests
├─ Dockerfile
└─ requirements.txt
```

Writes: `<DATA_DIR>/raw/<kind>/<SAT>/<night>/*.nc`, `manifest.csv` / `candidates_log.csv`, `_handoff/ready/`, `_handoff/state/crawler.json`, `_handoff/state/crawler/` (the original state file, log, command output).
Reads only: `outputs/nightly` (the original decides from the processed rasters whether a night needs processing).
Does not touch: the database, the processed layers.

## `preprocessing/`: processing service

```
preprocessing/
├─ preprocessing_service/main.py    the service: PreprocessingManager (new)
├─ preprocessing_service/cycle.py   the processing half of the original cycle (generated)
├─ service/
│  ├─ viirs_india/                  swath reading, grid, filters, nightly rasters, manifest, process_full_asia.py (unchanged)
│  ├─ jpss_live/
│  │  ├─ adaptive.py                dynamic concurrency
│  │  ├─ dnb_render.py              Web Mercator warping for the PNG layers
│  │  ├─ raw_dnb.py                 raw DNB layer helpers
│  │  ├─ auto_pipeline.py           the original scheduler and cycle (unchanged)
│  │  ├─ retention.py               NAS retention scan and ledger
│  │  ├─ api.py                     ONE function copied from the backend (new, see WIRING.md)
│  │  └─ fotress_store/             naming.py, index.py, sync.py (copy to the night-light convention folder); repository.py, db.py (imported, database is not used here)
│  ├─ config/config.yaml            thresholds, satellites, NAS paths (unchanged)
│  └─ assets/                       boundary GeoJSON files used by the layers (unchanged)
├─ tools/
│  ├─ process_new_data.py           the main processing script: nightly GeoTIFFs, PNG layers, masks, web PNGs
│  ├─ build_filter_masks.py         cloud / quality rejection masks
│  ├─ make_web_pngs.py              half-resolution web copies
│  ├─ build_rgb_composites.py       RGB composites (the original runs it when `JPSS_BUILD_RGB=1`)
│  ├─ prerender_region_raw.py, build_raw_dnb_layers.py, build_night_moon.py,
│  │  region_night_quality.py, build_region_thick_cloud.py, region_change_alerts.py     the change-detection chain
│  └─ change_pixel/                 01_grid, 02_quality, 03_masks, 13_heat + their config / common (unchanged)
├─ tests/                           wiring tests
├─ Dockerfile
└─ requirements.txt
```

Reads: `<DATA_DIR>/raw/...`, `_handoff/ready/`. Writes: `outputs/` (nightly rasters, PNGs, masks), `years/NOAA21/outputs/data/processed`, the convention folder, `data/nas_retention_ledger.json`, `_handoff/processed/`, `_handoff/state/preprocessing.json`, `_handoff/state/preprocessing/` (the original state file, log, command output).
Left to the backend on purpose: the database registration and the API map cache (they need the API module and the database).

## `backend/`: API service

The complete application, unchanged, plus the wiring file `backend_service/main.py`.

```
backend/
├─ backend_service/main.py          entry point (new): `uvicorn backend_service.main:app`
├─ service/
│  ├─ jpss_live/
│  │  ├─ api.py                     the FastAPI application: every UI endpoint
│  │  ├─ auto_pipeline.py           the original daily cycle manager; its scheduler is OFF here, its status / run / toggle / stop methods are redirected by backend_service
│  │  ├─ pipeline_health.py, retention.py, aoi_monitor.py, aoi_timeline.py   data-hub and monitoring pages
│  │  ├─ analytics.py, patterns.py, pattern_engine/, growth.py, table.py,
│  │  │  light_candidates.py, quality_layers.py, qa_fractions.py,
│  │  │  cloud_confidence.py, observation_quality.py, change_detection_store.py   analysis the API serves
│  │  ├─ catalog.py, cmr.py, planner.py, downloader.py, inventory.py, pairing.py, preprocess.py, run_phase2..8.py, time_window.py, storage.py, config.py, auth.py, adaptive.py, dnb_render.py, raw_dnb.py, logging_utils.py   the earlier phase pipeline and helpers (kept: the application imports them)
│  │  └─ fotress_store/             database and naming layer: db.py, repository.py, index.py, sync.py, bridge.py, chain.py, naming.py, watch_*.py (watched places), downloader.py + download_cli.py + daily_check.py
│  ├─ viirs_india/                  processing package (kept: the API reads from it)
│  ├─ config/config.yaml            the application configuration (NAS paths, domain, thresholds), unchanged
│  ├─ assets/                       boundary GeoJSON files
│  └─ tests/                        the original test suite (143 tests)
├─ tools/                           all original scripts, incl. `precompute_map_cache.py` (run by the backend after each night), pattern engine runners, economic_boom/, change_pixel/, start / stop scripts
├─ download/                        the original downloader folder (kept so the application's paths resolve)
├─ docs/                            the original application documentation (user guide, operations, helpdesk, pilot report, ...)
├─ data/, outputs/                  empty mount points: the real ones are on the NAS (database `data/nightlight.duckdb`, state, results)
├─ tests/                           wiring tests
├─ Dockerfile
├─ requirements.txt, requirements-dev.txt     identical to the original
└─ README.md
```

The download / processing modules inside the backend are the application's own code and stay in place (nothing in the application was edited). The backend has no internet and its scheduler is off, so they are never run there.

## `frontend/`

The original UI, unchanged: `index.html`, `app.js`, the page scripts and styles (`change_dashboard`, `economic_boom`, `pipeline_health`, `pixel_change`, `rgb_composite`), `vendor/` (every library vendored, no Node at run time), `assets/`, `map/`, `nginx.conf` (static files, everything else forwarded to `backend:8099`), `Dockerfile`, `e2e/` (browser tests).

## `shared/`

```
shared/
├─ nightlight_shared/handoff.py     the hand-off contract
├─ nightlight_shared/runner.py      child-process runner
└─ tests/test_handoff.py            12 tests
```

Standard library only. Copied into every image.

## `deploy/`

```
deploy/
├─ docker-compose.crawler-preprocessing.yml
├─ docker-compose.backend-frontend.yml
└─ env/
   ├─ ingest.env.example            host user ids, optional path / network overrides (internet group)
   ├─ crawler.env.example           NASA credentials, first-start enabled flag
   ├─ preprocessing.env.example     first-start enabled flag, poll interval
   └─ serve.env.example             host user ids, published port, tile server (serving group)
```

Copy each `*.env.example` to `*.env` and fill it in. `.env` files are never committed and never baked into an image.

## `docs/`

| File | Content |
|---|---|
| `WIRING.md` | how the original scheduler is split in two, the hand-off folder, the life of one night, how the UI buttons and status are wired, failure behaviour |
| `RUNBOOK.md` | setup, building and shipping the images, start / stop, day-to-day commands, troubleshooting, tests |

## Tests

| Where | What it proves | Count |
|---|---|---|
| `shared/tests` | markers (with the original cycle decisions), requests, state files | 12 |
| `crawler/tests` | the real original download cycle with a fake NASA: command line, `WAITING` / `PARTIAL` texts, cloud-only, give-up after 3 days, ready marker, requests, state overlay | 9 |
| `crawler/service/tests` | the original downloader tests | 19 |
| `preprocessing/tests` | the real original processing cycle with a recorder: step order, `SUCCESS` / `WARNING` / `ERROR`, skip-heavy, which night is next, manual stop, retry rule, startup recovery | 12 |
| `backend/tests` | the UI buttons and status, merging the services' state, log mirroring, database registration, maps, the real routes | 12 |
| `backend/service/tests` | the original application test suite | 143 |
| `tests/` | each service imports only what it carries; copied files (including `auto_pipeline.py`) are identical to the backend's; the generated cycles are current and consist of original lines | 7 |
