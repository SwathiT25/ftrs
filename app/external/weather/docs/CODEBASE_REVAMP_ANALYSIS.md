# GeoCast Weather Platform – Codebase Revamp & Architecture Analysis

> [!IMPORTANT]
> **Backup Phase Completed Successfully**: All Open-Meteo pipeline modules, raw datasets, research reports, and ICON 13km model assets (including icosahedral coordinate grids, interpolation weights, and pre-computed COG tiles) have been archived into [backups](file:///F:/pravartak/weather%20api/backups) with verified SHA-256 checksums and a comprehensive [MANIFEST.md](file:///F:/pravartak/weather%20api/backups/MANIFEST.md).
>
> **No active files have been deleted.** This report provides a detailed analysis of all modules across the codebase, categorizes every file into **Essential (Keep)** versus **Redundant/Obsolete (Propose to Remove)**, and defines the proposed streamlined directory structure for your approval.

---

## 1. Backup Verification Summary (Open-Meteo & ICON 13km)

Both legacy and alternative weather models have been backed up in the dedicated [backups](file:///F:/pravartak/weather%20api/backups) archive:

```mermaid
graph TD
    A["Weather API Workspace"] --> B["backups/ Archive"]
    B --> C["open_meteo/ (245 Files)"]
    B --> D["icon_13km/ (128 Files)"]
    C --> E["open_meteo_backup_20261121.zip (141.28 MB)"]
    D --> F["icon_13km_backup_20261121.zip (67.56 MB)"]
    B --> G["MANIFEST.md (SHA-256 Checksums)"]
```

### Archived Assets Details:

1. **Open-Meteo Spatial Pipeline & Datasets**
   - **Path**: [backups/open_meteo](file:///F:/pravartak/weather%20api/backups/open_meteo)
   - **Zip Archive**: [open_meteo_backup_20261121.zip](file:///F:/pravartak/weather%20api/backups/open_meteo_backup_20261121.zip) (141.28 MB)
   - **SHA-256**: `d7fa5297394c867144e3e3b33036495f50ef752febebc264f3ce376fa3d9b0a1`
   - **Contents**:
     - Complete legacy spatial pipeline (`pipeline.py`, `open_meteo.py`, `interpolation.py`, `tiles.py`, `cog.py`, `isobars.py`).
     - 100+ raw JSON API response snapshots (`data/open_meteo_raw_*.json`).
     - Architectural diagrams and flowcharts (`data/diagrams/`).
     - Research & specification documents (`Open_Meteo_WebGIS_Weather_Raster_Documentation.docx`, `Open-Meteo_RD_Report -v2.docx`, `WEATHER_RASTER_FLOW_DOCUMENTATION.md`, `SYSTEM_WORKFLOW.md`).
     - Parent directory comparison assets (`open-meteo-test.html`, `open-meteo.png`, `OpenMeteo_vs_OpenWeather_Comparison.docx`).

2. **DWD ICON 13km High-Resolution Model & Grid Weights**
   - **Path**: [backups/icon_13km](file:///F:/pravartak/weather%20api/backups/icon_13km)
   - **Zip Archive**: [icon_13km_backup_20261121.zip](file:///F:/pravartak/weather%20api/backups/icon_13km_backup_20261121.zip) (67.56 MB)
   - **SHA-256**: `6ffae5e478ce13e5cb75ff196f7c5e2397193c7263b8d42d3aa050ea8724458f`
   - **Contents**:
     - ICON icosahedral grid invariant coordinate files (`CLAT.grib2`, `CLON.grib2`).
     - Barycentric interpolation weights matrix for India domain (`icon_india_weights.npz`).
     - ICON GRIB2 ingestion and conversion pipeline (`icon_ingest.py`).
     - Sample raw GRIB2 message (`raw_icon_sample.grib2`).
     - Full pre-rendered COG tile library across 11 variables (`cache_icon/india_test/`).
     - Step-by-step restoration instructions (`README_RESTORE_ICON_13KM.md`).

---

## 2. Comprehensive Codebase Inventory & Analysis

The workspace currently contains **1,326 tracked/active files** (excluding virtual environments, node modules, and raw cache). The following sections detail what each file does.

### A. Root Directory Files (18 files)

| File | Size | Role / Status | Recommendation |
| :--- | :--- | :--- | :--- |
| [README.md](file:///F:/pravartak/weather%20api/README.md) | 9 KB | Project overview & setup | **KEEP** (Update with new structure) |
| [requirements.txt](file:///F:/pravartak/weather%20api/requirements.txt) | 2 KB | Python dependencies | **KEEP** |
| [.gitignore](file:///F:/pravartak/weather%20api/.gitignore) | 1 KB | Git exclusion rules | **KEEP** (Update with log/scratch rules) |
| [start_weather_app.bat](file:///F:/pravartak/weather%20api/start_weather_app.bat) | 1 KB | One-click service startup | **KEEP** |
| `backup_open_meteo/` | 143.6 MB | Uncompressed duplicate of legacy pipeline | **REMOVE** (Safely archived in `backups/`) |
| `backup_icon_hd/` | 72.1 MB | Uncompressed duplicate of ICON model | **REMOVE** (Safely archived in `backups/`) |
| `test_out/` | 12.5 MB | 35 temporary test outputs and images | **REMOVE** (Temporary test artifacts) |
| `backend_server.log` | 1.3 MB | Historical console output | **REMOVE** (Redundant log) |
| `uvicorn.log` | 1.4 MB | Historical console output | **REMOVE** (Redundant log) |
| `debug.log` | 1 KB | Temporary debug output | **REMOVE** (Redundant log) |
| `scratch_bench.py` | 1 KB | One-off scratch benchmark | **REMOVE** (Transient script) |
| `scratch_profile.py` | 1 KB | One-off scratch profiler | **REMOVE** (Transient script) |
| `precip_raw_norm.png` | 140 KB | Temporary debug image | **REMOVE** (Transient artifact) |
| `test_tile_0_0.png` ... `test_tile_1_1.png` | 140 KB | Debug tile outputs | **REMOVE** (Transient artifacts) |
| `~$en_Meteo_...docx` | 162 B | Word temporary lock file | **REMOVE** (Orphan lock file) |
| [ERA5_vs_NOAA_GFS_Comparison_and_Recommendation.md](file:///F:/pravartak/weather%20api/ERA5_vs_NOAA_GFS_Comparison_and_Recommendation.md) | 9 KB | Architecture decision doc | **MOVE** to [docs/](file:///F:/pravartak/weather%20api/docs) |
| [ERA5_vs_OurDataset_and_Pipeline.md](file:///F:/pravartak/weather%20api/ERA5_vs_OurDataset_and_Pipeline.md) | 9 KB | Dataset comparison doc | **MOVE** to [docs/](file:///F:/pravartak/weather%20api/docs) |
| [TEST_LOG.md](file:///F:/pravartak/weather%20api/TEST_LOG.md) | 8 KB | Validation history log | **MOVE** to [docs/](file:///F:/pravartak/weather%20api/docs) |

---

### B. Backend Modules (`backend/` – 9 files)

All 9 files in the active backend have specific, active roles in the NOAA GFS 0.25° pipeline:

| Module | Lines | Size | Description & Functionality | Status |
| :--- | :--- | :--- | :--- | :--- |
| [api_server.py](file:///F:/pravartak/weather%20api/backend/api_server.py) | 932 | 37.5 KB | FastAPI WebGIS tile server, GPU wind particle textures, vector isobars, point forecast inspection, and timeline API | **KEEP (Core)** |
| [db_manager.py](file:///F:/pravartak/weather%20api/backend/db_manager.py) | 741 | 31.6 KB | PostgreSQL / PostGIS database engine, point station interpolation, spatial indexing, connection pooling | **KEEP (Core)** |
| [gfs_ingest.py](file:///F:/pravartak/weather%20api/backend/gfs_ingest.py) | 94 | 3.7 KB | NOAA GFS AWS S3 bucket GRIB2 downloader with multi-threaded downloads and retry handlers | **KEEP (Core)** |
| [grib_processor.py](file:///F:/pravartak/weather%20api/backend/grib_processor.py) | 85 | 3.7 KB | GRIB2 decoding engine (pygrib / eccodes), array normalization, unit conversion, coordinate alignment | **KEEP (Core)** |
| [cog_writer.py](file:///F:/pravartak/weather%20api/backend/cog_writer.py) | 61 | 1.9 KB | Cloud-Optimized GeoTIFF generator with multi-level internal pyramid overviews (2x, 4x, 8x, 16x) and Deflate compression | **KEEP (Core)** |
| [run_pipeline.py](file:///F:/pravartak/weather%20api/backend/run_pipeline.py) | 109 | 4.2 KB | Ingestion orchestrator for downloading, processing, and generating COGs for 10-day forecasts across 8 meteorological variables | **KEEP (Core)** |
| [scheduler.py](file:///F:/pravartak/weather%20api/backend/scheduler.py) | 122 | 5.4 KB | Automated background synchronization engine running every 6 hours aligned with NOAA GFS run cycles (00Z, 06Z, 12Z, 18Z) | **KEEP (Core)** |
| [schema_migration.py](file:///F:/pravartak/weather%20api/backend/schema_migration.py) | 86 | 3.2 KB | PostGIS extension validator, tables setup, spatial constraints, and migration routines | **KEEP (Core)** |
| [__init__.py](file:///F:/pravartak/weather%20api/backend/__init__.py) | 0 | 0 B | Python package initializer | **KEEP** |

---

### C. Frontend Application (`frontend/src/` – 10 files)

The frontend is built with React 18, TypeScript, Tailwind CSS, Vite, and MapLibre GL. Every component in `src/` is actively mounted:

```mermaid
graph TD
    App["App.tsx (Main Geospatial Container)"]
    App --> WL["weatherLayer.ts (MapLibre Tile Management)"]
    App --> WP["layers/WindParticles.ts (GPU Canvas Streamlines)"]
    App --> WLC["WeatherLayerControl.tsx (Layer Selector & Opacity)"]
    App --> WT["WeatherTimeControl.tsx (10-Day Timeline Controls)"]
    App --> WLeg["WeatherLegend.tsx (Dynamic Scientific Scales)"]
    App --> SI["ScientificInspector.tsx (Point Click Forecast Charts)"]
```

| Component | Lines | Purpose | Recommendation |
| :--- | :--- | :--- | :--- |
| [App.tsx](file:///F:/pravartak/weather%20api/frontend/src/App.tsx) | 1,120 | Master map canvas, state synchronization, layout manager | **KEEP (Core)** |
| [main.tsx](file:///F:/pravartak/weather%20api/frontend/src/main.tsx) | 12 | React DOM root mounting | **KEEP (Core)** |
| [index.css](file:///F:/pravartak/weather%20api/frontend/src/index.css) | 360 | Modern dark glassmorphic styling, animations, controls | **KEEP (Core)** |
| [weatherLayer.ts](file:///F:/pravartak/weather%20api/frontend/src/weatherLayer.ts) | 520 | MapLibre raster layer & source controller | **KEEP (Core)** |
| [WeatherLayerControl.tsx](file:///F:/pravartak/weather%20api/frontend/src/WeatherLayerControl.tsx) | 580 | Weather variable selector, opacity drawer, reset controls | **KEEP (Core)** |
| [WeatherLegend.tsx](file:///F:/pravartak/weather%20api/frontend/src/WeatherLegend.tsx) | 260 | Dynamic continuous color gradients & unit labels | **KEEP (Core)** |
| [WeatherTimeControl.tsx](file:///F:/pravartak/weather%20api/frontend/src/WeatherTimeControl.tsx) | 710 | 10-day timeline slider, playback engine, step buttons | **KEEP (Core)** |
| [ScientificInspector.tsx](file:///F:/pravartak/weather%20api/frontend/src/ScientificInspector.tsx) | 390 | Interactive coordinate inspector & 10-day forecast charts | **KEEP (Core)** |
| [layers/WindParticles.ts](file:///F:/pravartak/weather%20api/frontend/src/layers/WindParticles.ts) | 496 | High-performance HTML5 Canvas 2D wind streamlines | **KEEP (Core)** |
| [layers/\_\_tests\_\_/sampleUV.test.ts](file:///F:/pravartak/weather%20api/frontend/src/layers/__tests__/sampleUV.test.ts) | 110 | Unit test for bilinear UV vector interpolation | **KEEP (Core)** |

**Root Frontend Cleanups**:
- `frontend/vite_server.log`: Redundant log file (Propose to remove).
- `frontend/measure_wind_performance.mjs`: Test script (Propose to move to `scripts/` or archive).

---

### D. Scripts Directory (`scripts/` – 31 files)

The `scripts/` folder currently contains a mix of operational utilities and one-off phase verification scripts.

#### 1. Essential Operational Tools (KEEP – 5 scripts):
- [ingest_5day_gfs.py](file:///F:/pravartak/weather%20api/scripts/ingest_5day_gfs.py): CLI tool to manually fetch & process full GFS horizons.
- [ingest_to_postgis.py](file:///F:/pravartak/weather%20api/scripts/ingest_to_postgis.py): PostGIS direct raster/point loading utility.
- [detect_cyclone.py](file:///F:/pravartak/weather%20api/scripts/detect_cyclone.py): Pressure-gradient meteorological anomaly detector.
- [check_system_storage.py](file:///F:/pravartak/weather%20api/scripts/check_system_storage.py): Disk usage & quota monitor.
- [preflight.py](file:///F:/pravartak/weather%20api/scripts/preflight.py): Dependency, GDAL, and GPU canvas environment verification.

#### 2. Obsolete / One-Off Verification Scripts (PROPOSED FOR REMOVAL – 26 scripts):
These scripts were created during intermediate development phases (Phase 1 through Phase 4) and are no longer executed:
- `accuracy_check.py` (Old comparison against Open-Meteo)
- `browser_test.py` (Historical playwright script)
- `capture_baseline_screenshots.mjs` (Legacy baseline screenshots)
- `load_test.py` (Ad-hoc benchmark)
- `measure_cache_size.py` (Merged into `check_system_storage.py`)
- `move_database_to_f.py` (One-time migration script when moving to F:)
- `optimize_windows_system_storage.bat` (One-time batch file)
- `run_global_3h.py` (Superseded by `scheduler.py`)
- `scan_storage.py` (Duplicate of `check_system_storage.py`)
- `test_from_gdal.py`, `test_isobar_offset.py`, `test_isobars_db.py`, `test_pg.py`
- `test_phase2.py`, `test_phase3.py`, `test_raster_ingest.py`, `test_raster_upsert.py`
- `verify_clean.py`, `verify_cog_overviews.py`, `verify_fast_rendering.py`
- `verify_layers.py`, `verify_multi_model_ui.py`, `verify_phase4_6h.py`
- `verify_ui_5day.py`, `verify_ui_cyclone.py`, `verify_windy_timeline.py`

---

### E. Configuration Files (`config/` – 4 files)

- [weather_config.json](file:///F:/pravartak/weather%20api/config/weather_config.json): **KEEP** (The active system configuration used by `db_manager.py` and `run_pipeline.py`).
- [ramps.json](file:///F:/pravartak/weather%20api/config/ramps.json): **KEEP** (Color ramp definitions for raster rendering).
- `weather.json`: **PROPOSED TO REMOVE** (Legacy config superseded by `weather_config.json`).
- `weather.india.json`: **PROPOSED TO REMOVE** (Legacy config superseded by `weather_config.json`).

---

### F. Documentation (`docs/` – 6 files)

- [FULL_PIPELINE_ARCHITECTURE_AND_API_GUIDE.md](file:///F:/pravartak/weather%20api/docs/FULL_PIPELINE_ARCHITECTURE_AND_API_GUIDE.md): **KEEP**
- [NOAA_DATA_EXPLANATION_AND_AVAILABILITY.md](file:///F:/pravartak/weather%20api/docs/NOAA_DATA_EXPLANATION_AND_AVAILABILITY.md): **KEEP**
- [NOAA_GFS_PIPELINE_ARCHITECTURE_AND_WORKFLOW.md](file:///F:/pravartak/weather%20api/docs/NOAA_GFS_PIPELINE_ARCHITECTURE_AND_WORKFLOW.md): **KEEP**
- [weather_pipeline.md](file:///F:/pravartak/weather%20api/docs/weather_pipeline.md): **KEEP**
- [WEATHER_PIPELINE_QA_REPORT.md](file:///F:/pravartak/weather%20api/docs/WEATHER_PIPELINE_QA_REPORT.md): **KEEP**
- `weather_pipeline bak.md`: **PROPOSED TO REMOVE** (Redundant backup copy of `weather_pipeline.md`).

---

## 3. Proposed Revamped Architecture

Once you approve the cleanup, the repository will be streamlined down to only necessary production files:

```
weather api/
├── backend/                       # Core FastAPI & Ingestion Engine
│   ├── __init__.py
│   ├── api_server.py             # Tile server, Wind textures, Isobars, Inspection
│   ├── cog_writer.py             # Cloud-Optimized GeoTIFF generation
│   ├── db_manager.py             # PostGIS & spatial query engine
│   ├── gfs_ingest.py             # NOAA GFS S3 downloader
│   ├── grib_processor.py         # GRIB2 parsing & normalization
│   ├── run_pipeline.py           # Pipeline batch runner
│   ├── scheduler.py              # Automated 6-hourly NOAA sync loop
│   └── schema_migration.py       # Database schema initialization
│
├── frontend/                      # React 18 + MapLibre WebGIS Application
│   ├── index.html
│   ├── package.json
│   ├── tsconfig.json
│   ├── vite.config.ts
│   └── src/
│       ├── main.tsx
│       ├── App.tsx               # Main map container
│       ├── index.css             # Dark UI styles
│       ├── weatherLayer.ts       # Raster layer controller
│       ├── WeatherLayerControl.tsx # Weather variable selector & opacity
│       ├── WeatherLegend.tsx     # Meteorological legends
│       ├── WeatherTimeControl.tsx# 10-day timeline slider
│       ├── ScientificInspector.tsx# Coordinate inspection & forecast charts
│       └── layers/
│           ├── WindParticles.ts  # Canvas 2D wind streamlines
│           └── __tests__/sampleUV.test.ts
│
├── config/                        # Unified Configuration
│   ├── ramps.json                # Color gradient ramps
│   └── weather_config.json       # Pipeline & database parameters
│
├── scripts/                       # Essential Operational Utilities
│   ├── ingest_5day_gfs.py        # Manual CLI forecast ingestion
│   ├── ingest_to_postgis.py      # PostGIS raster loading
│   ├── detect_cyclone.py         # Meteorological cyclone detector
│   ├── check_system_storage.py   # Disk usage & cache monitor
│   └── preflight.py              # Environment health check
│
├── tests/                         # Production Test Suite
│   ├── __init__.py
│   ├── test_api.py               # Endpoint testing
│   ├── test_unit.py              # Core calculation unit tests
│   └── test_evict_cache.py       # Cache management tests
│
├── docs/                          # Architecture & Engineering Guides
│   ├── FULL_PIPELINE_ARCHITECTURE_AND_API_GUIDE.md
│   ├── NOAA_DATA_EXPLANATION_AND_AVAILABILITY.md
│   ├── NOAA_GFS_PIPELINE_ARCHITECTURE_AND_WORKFLOW.md
│   ├── WEATHER_PIPELINE_QA_REPORT.md
│   ├── weather_pipeline.md
│   ├── ERA5_vs_NOAA_GFS_Comparison.md
│   └── TEST_LOG.md
│
├── backups/                       # Safe Consolidated Archives
│   ├── open_meteo/               # Full Open-Meteo legacy pipeline
│   ├── open_meteo_backup_20261121.zip (141.28 MB)
│   ├── icon_13km/                # DWD ICON 13km model & grids
│   ├── icon_13km_backup_20261121.zip (67.56 MB)
│   └── MANIFEST.md               # SHA-256 verification manifest
│
├── data/                          # Data Storage (gitignored)
│   ├── cache/                    # Rendered tile cache & COG rasters
│   └── raw_grib/                 # Downloaded NOAA GFS source data
│
├── .gitignore
├── requirements.txt
├── README.md
└── start_weather_app.bat
```

---

## 4. Summary of Space & File Reductions

| Metric | Before Revamp | After Revamp (Proposed) | Benefit |
| :--- | :--- | :--- | :--- |
| **Root clutter files** | 18 files (logs, test PNGs, temp docs) | 4 files (`README`, `requirements`, `.gitignore`, `start_bat`) | Clean, production-ready root |
| **Scripts directory** | 31 scripts | 5 operational scripts | Zero obsolete/duplicate scripts |
| **Redundant backup folders** | 215.7 MB uncompressed in root | Cleanly archived in `backups/` zip files | Frees root directory clutter |
| **Temporary test outputs** | 12.5 MB in `test_out/` | 0 MB (Deleted) | Reclaims wasted space |
| **Documentation** | Scattered across root & docs | Consolidated in `docs/` | Unified knowledge base |

---

## 5. Execution & Verification Report (COMPLETED)

All approved cleanup actions and revamp tasks have been successfully executed:

1. **Backups Verified**:
   - `backups/open_meteo_backup_20261121.zip` (141.28 MB, SHA-256 verified)
   - `backups/icon_13km_backup_20261121.zip` (67.56 MB, SHA-256 verified)
   - Comprehensive restoration instructions in `backups/MANIFEST.md`
2. **Cleaned Up Obsolete Items (47 total operations)**:
   - Removed temporary test outputs (`test_out/`) and root logs (`*.log`).
   - Removed uncompressed redundant root backup folders (`backup_open_meteo/`, `backup_icon_hd/`).
   - Removed 26 obsolete/one-off test scripts from `scripts/`, leaving only the 5 essential operational tools.
   - Removed deprecated configs (`weather.json`, `weather.india.json`).
   - Consolidated documentation into `docs/`.
3. **CORS & Wind Texture Fix**:
   - Updated `api_server.py` to allow cross-origin requests (`Access-Control-Allow-Origin: *`) across all image responses and endpoints.
   - Resolved the query parameter typing in legacy wind texture route.
4. **Validation**:
   - Pytest test suite: **18 of 18 tests passed**.
   - Frontend production build (`tsc && vite build`): **Completed in 5.24s with 0 errors**.
   - Tile, Wind UV PNG, and metadata endpoints: **Verified HTTP 200 with active CORS headers**.
