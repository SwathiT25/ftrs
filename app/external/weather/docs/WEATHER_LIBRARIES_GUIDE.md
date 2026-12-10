# GeoCast Weather Module — Libraries & Usage Guide

Complete reference of all **Backend**, **Frontend**, and **Database** software libraries used in `weather/`, along with why each is required.

---

## 1. Backend Libraries (Python `3.12.3`)

| Library | Version | License | Why It Is Used in Weather |
| :--- | :--- | :--- | :--- |
| **FastAPI** | `0.141.1` | MIT | Powers the REST API and tile endpoints (`/health`, `/api/weather/*`, `/api/tiles/*`, `/api/pipeline/dashboard/data`). |
| **Uvicorn** | `0.52.0` | BSD-3-Clause | High-performance ASGI web server that runs the FastAPI application on port `8082` and handles concurrent tile requests. |
| **Pydantic** | `2.13.4` | MIT | Validates API request parameters and serializes JSON responses cleanly. |
| **Requests** | `2.34.2` | Apache-2.0 | Crawls NOAA GFS `.idx` index files and downloads targeted GRIB2 byte ranges from AWS S3 (`noaa-gfs-bdp-pds`). |
| **ecCodes** | `2.50.1` | Apache-2.0 | Official ECMWF C-library bindings for decoding WMO-standard **GRIB2** binary weather files. |
| **cfgrib** | `0.9.15.1` | Apache-2.0 | Bridges `ecCodes` and `xarray` so GRIB2 messages can be read directly as labeled Python datasets. |
| **xarray** | `2026.9.0` | Apache-2.0 | Reads multi-dimensional weather grids (latitude × longitude × forecast hour) cleanly. |
| **NumPy** | `2.5.5` | BSD-3-Clause | Performs fast array math on weather grids (wind speed/direction from U/V components, hourly rainfall de-accumulation, unit conversions). |
| **Rasterio** | `1.5.1` | BSD-3-Clause | Writes processed weather variables to Cloud-Optimized GeoTIFFs (COGs) and reads geospatial bounds/transforms. |
| **rio-tiler** | `9.4.14` | BSD-3-Clause | Slices COGs on demand into standard Web Mercator `256×256` XYZ tiles for the map frontend. |
| **ContourPy** | `1.3.3` | BSD-3-Clause | Generates smooth sea-level pressure (`PRMSL`) isobar contour lines from 2D pressure grids. |
| **Pillow** | `12.3.0` | MIT-CMU | Applies colormaps and encodes rendered weather tiles into lightweight PNG/WebP images. |
| **psycopg2-binary** | `2.9.12` | LGPL-3.0 | Connects the backend and ingestion scripts to **ShaktiDB (PostgreSQL/PostGIS)** to store/query weather rasters, isobars, forecasts, and place names. |
| **DuckDB** | `ingest_gazetteer_to_shaktidb.py` | MIT | Reads the local `gazetteer.duckdb` file during one-time import of global place names into ShaktiDB. |
| **PyYAML** | `6.0.3` | MIT | Parses YAML configuration files when used by backend/ops utilities. |
| **pytest** | `9.1.1` | MIT | Runs automated unit and API endpoint tests (`tests/test_unit.py`, `tests/test_api.py`, `tests/test_evict_cache.py`). |

---

## 2. Frontend Libraries (Node.js `20.20.2`)

| Library | Version | License | Why It Is Used in Weather |
| :--- | :--- | :--- | :--- |
| **React** | `^18.3.1` | MIT | Core UI framework for the Weather Portal (`App.tsx`, layer controls, timeline bar, charts, and pipeline health modal). |
| **React DOM** | `^18.3.1` | MIT | Renders the React component tree into the browser DOM. |
| **MapLibre GL JS** | `^4.7.1` | BSD-3-Clause | Interactive WebGL map engine that renders basemaps, animated weather raster overlays, isobar contours, wind particles, and station markers. |
| **Lucide React** | `^1.16.0` | ISC | Provides clean vector icons across the toolbar, layer panel, and pipeline dashboard modal. |
| **Vite** | `^5.4.2` | MIT | Fast frontend dev server (port `5173`) and production bundler. |
| **TypeScript** | `^5.5.3` | Apache-2.0 | Provides static type checking across `.ts`/`.tsx` components to catch UI/API contract errors early. |

---

## 3. Database & Runtime

| Software | Version | License | Why It Is Used in Weather |
| :--- | :--- | :--- | :--- |
| **ShaktiDB (PostgreSQL / PostGIS)** | `18.4.1.0` | PostgreSQL / GPL-2.0 | Spatial database storing `weather_rasters`, `weather_isobars`, `weather_forecasts`, and the global place-name gazetteer. |
