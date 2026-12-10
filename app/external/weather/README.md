# GeoCast – High-Resolution Meteorological WebGIS Platform

A production-ready geospatial weather platform that ingests global numerical weather forecasts from **NOAA GFS (0.25° / ~28 km)** via high-speed AWS S3 pipelines, persists multi-dimensional meteorological fields in **PostgreSQL / PostGIS**, encodes multi-tier **Cloud Optimized GeoTIFFs (COGs)** with pyramidal overviews, serves sub-millisecond dynamic **Web Mercator XYZ raster tiles** and **GPU Wind Particle velocity textures**, and visualizes them on an interactive dark-themed WebGIS portal powered by **MapLibre GL JS**, **HTML5 Canvas 2D Streamlines**, and **React + TypeScript**.

---

## 1. System Architecture

```text
                     NOAA GFS 0.25° (AWS S3 Bucket)
                                   │
                                   ▼
                   Backend Pipeline (FastAPI / Python)
  ┌─────────────────────────────────────────────────────────────────┐
  │ 1. gfs_ingest.py: High-concurrency async AWS S3 GRIB2 downloader│
  │ 2. grib_processor.py: GRIB2 decoding (pygrib / eccodes)        │
  │ 3. cog_writer.py: Cloud-Optimized GeoTIFF writer with overviews │
  │ 4. db_manager.py: PostGIS spatial storage & point inspection   │
  │ 5. run_pipeline.py: 10-day forecast horizon batch processor     │
  │ 6. scheduler.py: Automated 6-hourly NOAA sync loop (00Z/06Z...) │
  │ 7. api_server.py: Multi-tier LRU cached XYZ tile & wind server  │
  └─────────────────────────────────────────────────────────────────┘
                                   │
                                   ▼
                     MapLibre WebGIS (React + TS)
  ┌─────────────────────────────────────────────────────────────────┐
  │ • MapLibre GL JS satellite basemap & raster weather layers      │
  │ • HTML5 Canvas 2D animated wind streamlines overlay             │
  │ • WeatherLayerControl: 8 variables with real-time opacity slider│
  │ • WeatherLegend: Dynamic continuous color gradients & units     │
  │ • WeatherTimeControl: Simplified 10-day timeline & playback     │
  │ • ScientificInspector: Click-to-inspect point forecast charts   │
  └─────────────────────────────────────────────────────────────────┘
```

---

## 2. Supported Meteorological Layers

| Variable | Key | Unit | Range | Visualization Style |
| :--- | :--- | :--- | :--- | :--- |
| **Temperature** | `temperature_2m` | °C | -20 to 45 | Deep purple $\to$ Cyan $\to$ Yellow $\to$ Crimson $\to$ Maroon |
| **Wind Speed** | `wind_speed_10m` | km/h | 0 to 35 | Slate $\to$ Cyan $\to$ Gold $\to$ Orange $\to$ Deep magenta |
| **Precipitation** | `precipitation` | mm/h | 0 to 30 | Transparent (0 mm) $\to$ Sky blue $\to$ Cobalt $\to$ Neon pink |
| **Cloud Cover** | `cloud_cover` | % | 0 to 100 | Natural smooth semi-transparent white over satellite |
| **Snow Depth** | `snow_depth` | cm | 0 to 500 | Transparent $\to$ Light cyan $\to$ Periwinkle $\to$ Deep violet |
| **Relative Humidity** | `relative_humidity_2m` | % | 0 to 100 | Amber $\to$ Light green $\to$ Sky blue $\to$ Deep navy |
| **Surface Pressure** | `pressure_msl` | hPa | 980 to 1035 | Deep violet (low) $\to$ Teal $\to$ Yellow $\to$ Coral (high) |
| **Wind Gusts** | `wind_gusts_10m` | km/h | 0 to 80 | Soft blue $\to$ Aqua $\to$ Amber $\to$ Crimson $\to$ Purple |

---

## 3. Clean Revamped Directory Structure

```text
weather api/
├── backend/                       # Core FastAPI & Ingestion Engine
│   ├── __init__.py
│   ├── api_server.py             # XYZ tile server, wind textures, isobars, timeline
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
│   ├── ERA5_vs_OurDataset_and_Pipeline.md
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

## 4. Quick Start Guide

### 1. Requirements
* Windows 10/11, Linux, or macOS
* Python 3.10+ (with GDAL / Rasterio / Eccodes)
* Node.js 18+ & npm

### 2. Launch Application (Docker Production Stack)

> [!IMPORTANT]
> **`weather/frontend/` is for internal testing/development only.**  
> The production UI for this service is **`Fotress_SICD`** (`/data/keerthana/Ravivarma/GeoLibre-main_1/GeoLibre_2026-08-07_11-34-08/Fotress_SICD`).

Copy `.env.example` to `.env`, set `WEATHER_DB_PASSWORD`, `WEATHER_CORS_ORIGINS`, and `WEATHER_ADMIN_TOKEN`, then start the separated API and scheduler services:
```bash
cp .env.example .env
docker compose up -d --build
```
This starts:
* **`weather-api`**: `http://0.0.0.0:8082` (multi-worker Uvicorn API with `WEATHER_AUTO_SYNC=false`)
* **`weather-scheduler`**: dedicated background worker running `python -u -m crawler.scheduler`

### 3. Run Backend Tests
```bash
python -m pytest tests/ -q
```

---

## 5. Connecting `Fotress_SICD` or Other UIs (API Integration Guide)

Any external UI (such as **`Fotress_SICD`**) consumes the weather service over HTTP from `weather-api` on port **`8082`** (or via your reverse proxy / Kubernetes Ingress).

### A. Configure `Fotress_SICD`
In `Fotress_SICD/.env`, point the weather upstream URL to the deployed `weather-api` service:
```ini
FORTRESS_WEATHER_UPSTREAM_URL=http://<weather-api-host>:8082
```
And in `weather/.env`, allow your UI's origin(s) in `WEATHER_CORS_ORIGINS`:
```ini
WEATHER_CORS_ORIGINS=https://your-ui-domain.com,http://localhost:3000
```

### B. Endpoints Reference
Full machine-readable OpenAPI spec and interactive docs are served at:
* **OpenAPI JSON**: `GET /openapi.json`
* **Swagger UI**: `GET /docs`

Core endpoints for UI & deployment health checks:

| Purpose | Method & Path | Notes |
| :--- | :--- | :--- |
| **Liveness / Health** | `GET /health` | Returns `status`, DB connectivity, `total_rasters` |
| **Database Status** | `GET /api/db/status` | Returns DB name, retention, stations, forecast range |
| **Profile Metadata & Bounds** | `GET /v1/meta/{profile}` | `profile`: `global` or `india_test` |
| **Available Timeline** | `GET /api/timeline?profile=global&model=gfs` | Available forecast timestamps |
| **Variables & Legends** | `GET /api/variables`, `GET /weather/legend/{layer}` | Supported layers & color ramp metadata |
| **XYZ Raster Tiles** | `GET /v1/tiles/{profile}/{layer}/{time_str}/{z}/{x}/{y}.png?model=gfs` | Web Mercator PNG tiles |
| **Wind UV Texture** | `GET /v1/wind/{profile}/{time_str}/uv.png` | GPU wind streamline velocity texture |
| **Isobars GeoJSON** | `GET /v1/isobars/{profile}/{time_str}.geojson` | MSLP contour GeoJSON |
| **Point Forecast** | `GET /v1/point/{profile}?lat={lat}&lon={lon}&time={time_str}` | Single-timestamp values at `(lat, lon)` |
| **Point Time Series** | `GET /weather/point/series?lat={lat}&lon={lon}&profile=global` | Multi-step time series for charts |

#### How to Get & Use Weather XYZ Tile Endpoints (`{z}/{x}/{y}.png`)
1. **Fetch available forecast timestamps** from `/api/timeline`:
   ```bash
   curl -s "http://localhost:8082/api/timeline?profile=global&model=gfs"
   ```
   Pick a timestamp from `timeline` and trim to `YYYY-MM-DDTHH` (for example, `2026-12-05T12`).

2. **Build the XYZ PNG tile URL** using either of the two supported routes:
   * **Primary (`v1`) tile URL:**
     ```text
     http://<host>:8082/v1/tiles/{profile}/{layer}/{time_str}/{z}/{x}/{y}.png?model=gfs
     ```
   * **Shorthand tile URL** (`time` optional — defaults to current UTC hour):
     ```text
     http://<host>:8082/weather/{layer}/{z}/{x}/{y}.png?profile=global&time={time_str}&model=gfs
     ```
   * **`profile`**: `global` or `india_test`
   * **`layer`**: `temperature_2m`, `wind_speed_10m`, `precipitation`, `cloud_cover`, `snow_depth`, `relative_humidity_2m`, `pressure_msl`, `wind_gusts_10m`

3. **Test a single tile with `curl`:**
   ```bash
   curl -o tile.png "http://localhost:8082/v1/tiles/global/temperature_2m/2026-12-05T12/5/23/14.png?model=gfs"
   ```

4. **MapLibre GL JS / Leaflet raster source example:**
   ```json
   {
     "type": "raster",
     "tiles": [
       "http://<host>:8082/v1/tiles/global/temperature_2m/2026-12-05T12/{z}/{x}/{y}.png?model=gfs"
     ],
     "tileSize": 256
   }
   ```

### C. Admin / Operational Endpoints (Protected)
All mutating endpoints require `X-Admin-Token: <WEATHER_ADMIN_TOKEN>` (or `Authorization: Bearer <WEATHER_ADMIN_TOKEN>`). If `WEATHER_ADMIN_TOKEN` is unset, these endpoints return `403`.
* `POST /api/refresh` — Trigger immediate forecast sync
* `POST /api/pipeline/sync` — Queue background forecast sync
* `POST /v1/pregenerate/{profile}/{layer}/{time_str}` — Queue Z3 tile pregeneration

### D. Microservices / Kubernetes Deployment Notes
* **Separate services:** Scale `weather-api` horizontally (`UVICORN_WORKERS`), but keep `weather-scheduler` as a **single** replica (`replicas: 1`) so NOAA GFS downloads do not duplicate.
* **Shared storage:** If scaling `weather-api` across multiple nodes, mount `/app/data` on a shared RWX volume (NFS/EFS) or object storage so all replicas read the same COGs/tile cache.
* **Non-root & Probes:** The Docker image runs as non-root `appuser` and includes a `HEALTHCHECK` on `GET /health`.

---

## 6. Backups & Legacy Restorations

All legacy pipelines and alternative models are safely preserved in `backups/`:
* **Open-Meteo IDW Pipeline**: `backups/open_meteo/` and `backups/open_meteo_backup_20261121.zip`
* **DWD ICON 13km Model**: `backups/icon_13km/` and `backups/icon_13km_backup_20261121.zip`
* Refer to `backups/MANIFEST.md` for SHA-256 verification and restoration instructions.
