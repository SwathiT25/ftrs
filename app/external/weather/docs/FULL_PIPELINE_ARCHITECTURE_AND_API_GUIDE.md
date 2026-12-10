# NOAA GFS Weather WebGIS: Full Pipeline Architecture, Ingestion & REST API Specification

> **System Version:** 2.0
> **Meteorological Engine:** NOAA Global Forecast System (GFS 0.25° ~28 km Resolution)
> **Temporal Window:** 10-Day Seamless Horizon (Past 5 Days Ground Truth + Live Current Run + Forward 5 Days Forecast)
> **Spatial Profiles:** India Subcontinent (`india_test`: 0°–40°N, 60°–102°E) and Global Grid (`global`: 90°S–90°N, 180°W–180°E)
> **Database:** PostgreSQL 17 + PostGIS 3.5 on High-Performance NVMe Tablespace
> **Frontend:** React 18 + Vite + TypeScript + MapLibre GL JS + Deck.gl (Professional WebGIS UI Paradigm)

---

## 1. Executive Summary & Architecture Overview

The **NOAA GFS Weather WebGIS** is an operational, high-throughput meteorological visualization and spatial analytics platform. It ingests official numerical weather prediction data from NOAA NOMADS, transforms high-dimensional multi-band GRIB2 datasets into Cloud-Optimized GeoTIFFs (COGs) and PostGIS Spatial Rasters, extracts atmospheric pressure isobars as OGC vector contours, and serves sub-millisecond XYZ map tiles, wind particle streamlines, and point forecasts through an asynchronous FastAPI application.

The user interface follows a **modern WebGIS layout design**, featuring a sleek floating vertical layer dock on the right, dynamic station temperature badges pinned to the map, a floating search header with live station autocomplete, and a continuous 10-day timeline scrubber distinguishing verified historical data (`PAST`), real-time conditions (`TODAY / LIVE`), and predictive horizons (`+FCAST`).

```mermaid
flowchart TD
    subgraph Data_Source ["1. Raw Data Acquisition"]
        NOMADS["NOAA NOMADS HTTP Server<br/>(GFS 0.25° 3-Hourly & 1-Hourly)"] -->|GRIB Filter API| Downloader["Automated Ingestion Script<br/>scripts/ingest_5day_gfs.py"]
        Downloader -->|Protected Store| RawArchive["data/raw_grib/gfs/<br/>(GRIB2 Binary Slices)"]
    end

    subgraph Processing ["2. Meteorological Processing Engine"]
        RawArchive --> GribProc["GRIB2 Decoder & Grid Sampler<br/>backend/grib_processor.py<br/>(eccodes, pygrib, xarray)"]
        GribProc -->|Bicubic Resampling| CogGen["COG Writer & Overviews<br/>backend/cog_writer.py<br/>(DEFLATE, 256x256 tiles)"]
        GribProc -->|Contour Extraction| IsoGen["Vector Isobar Generator<br/>contourpy (4 hPa Intervals)"]
        CogGen --> TileCache["Multi-Tier File Cache<br/>data/cache/{profile}/{variable}/"]
    end

    subgraph Database ["3. PostGIS Spatial Database"]
        CogGen -->|ST_FromGDALRaster| RasterTable["weather_rasters Table<br/>(In-DB PostGIS Rasters & GiST)"]
        GribProc -->|Point Extraction| ForecastTable["weather_forecasts Table<br/>(32 Indian & Global Stations)"]
        IsoGen -->|ST_GeomFromGeoJSON| IsobarTable["weather_isobars Table<br/>(MultiLineString Contours)"]
        RetPolicy["10-Day Retention Daemon<br/>backend/db_manager.py<br/>(NOW() - 5 Days)"] -.->|Auto-Purge| Database
    end

    subgraph API_Tier ["4. High-Concurrency REST API Server"]
        RasterTable & TileCache --> TileRoute["/weather/{layer}/{z}/{x}/{y}.png<br/>/v1/tiles/... (LRU Cached <0.1ms)"]
        ForecastTable --> PointRoute["/api/db/point & /weather/point<br/>(Bicubic Nearest Query)"]
        ForecastTable --> StationRoute["/api/db/stations/weather<br/>(Live Map Badges)"]
        IsobarTable --> IsobarRoute["/v1/isobars/{profile}/{time}.geojson"]
        TileRoute & PointRoute & StationRoute & IsobarRoute --> FastAPI["FastAPI Engine (uvicorn :8081)"]
    end

    subgraph WebGIS_UI ["5. Modern WebGIS Frontend"]
        FastAPI --> MapLibre["MapLibre GL JS Map Canvas<br/>(Satellite & Standard Basemaps)"]
        FastAPI --> StationPills["Station Temperature Badges<br/>(Delhi, Mumbai, Chennai, etc.)"]
        FastAPI --> TimeScrubber["10-Day Segmented Scrubber<br/>(Sun 15 ➔ Today 20 ➔ Wed 25)"]
        FastAPI --> LayerPalette["Floating Right Layer Menu<br/>(Wind, Rain, Temp, Clouds, RH)"]
    end
```

---

## 2. Meteorological Data Model & Parameters

The operational stack runs on pure **NOAA Global Forecast System (GFS)** data at 0.25° grid spacing (~28 km resolution). All coordinates are modeled in **WGS 84 (EPSG:4326)** and rendered into **Web Mercator (EPSG:3857)** spherical tiles.

### 2.1 Ingested Atmospheric Parameters

| Parameter Key            | Variable Name                     | Physical Unit | Vertical Level    | GRIB2 Short Name                     | Interpolation Method   | Color Ramp / Palette                     |
| :----------------------- | :-------------------------------- | :------------ | :---------------- | :----------------------------------- | :--------------------- | :--------------------------------------- |
| `temperature_2m`       | 2-Meter Air Temperature           | °C           | 2 m above ground  | `2t` / `TMP:2 m`                 | Bicubic Spline         | Turbo/Thermal Ramp (-20°C to +45°C)    |
| `relative_humidity_2m` | 2-Meter Relative Humidity         | %             | 2 m above ground  | `2r` / `RH:2 m`                  | Bilinear               | Brown to Deep Blue (0% to 100%)          |
| `precipitation`        | Hourly Precipitation Rate         | mm/h          | Surface           | `tp` / `APCP:surface`            | Nearest Neighbor       | Transparent to Neon Magenta (0 to 80 mm) |
| `wind_speed_10m`       | 10-Meter Wind Speed               | km/h          | 10 m above ground | Derived (`u10`, `v10`)           | Bicubic Spline         | Blue to Deep Violet (0 to 120 km/h)      |
| `wind_direction_10m`   | 10-Meter Wind Direction           | °            | 10 m above ground | Derived (`u10`, `v10`)           | Circular Trigonometric | Vector compass angle                     |
| `wind_u_10m`           | 10-Meter U-Component (Zonal)      | m/s           | 10 m above ground | `10u` / `UGRD:10 m`              | Bilinear               | Encoded RGBA particle texture            |
| `wind_v_10m`           | 10-Meter V-Component (Meridional) | m/s           | 10 m above ground | `10v` / `VGRD:10 m`              | Bilinear               | Encoded RGBA particle texture            |
| `wind_gusts_10m`       | 10-Meter Peak Wind Gusts          | km/h          | 10 m above ground | `gust` / `GUST:surface`          | Bilinear               | Cyan to Crimson (0 to 140 km/h)          |
| `pressure_msl`         | Mean Sea Level Pressure           | hPa           | Mean Sea Level    | `prmsl` / `PRMSL:mean sea level` | Cubic Spline           | Isobar vector lines (4 hPa intervals)    |
| `cloud_cover`          | Total Cloud Cover                 | %             | Entire Atmosphere | `tcc` / `TCDC:entire`            | Bilinear               | White Cloud Alpha Mask (0% to 100%)      |
| `snow_depth`           | Surface Snow Depth                | cm            | Ground Surface    | `sde` / `SNOD:surface`           | Bilinear               | Transparent to Violet Snow (0 to 500 cm) |

---

## 3. Automated Data Download Pipeline

The ingestion pipeline retrieves operational numerical prediction cycles from NOAA NOMADS via HTTPS GRIB Filter requests.

### 3.1 Download Characteristics

- **Upstream Host:** `https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl`
- **Cadence:** 4 operational daily cycles (`00z`, `06z`, `12z`, `18z`).
- **Spatial Bounding Subsets:**
  - `india_test`: `leftlon=60`, `rightlon=102`, `toplat=40`, `bottomlat=0`
  - `global`: `leftlon=0`, `rightlon=360`, `toplat=90`, `bottomlat=-90`
- **Retry Mechanism:** Exponential backoff with up to 5 attempts, jittered sleep, and automatic fallback to NOAA AWS Open Data Mirror (`https://noaa-gfs-bdp-pds.s3.amazonaws.com`).
- **Archive Policy:** Downloaded raw files are validated with MD5/SHA-256 and stored in `data/raw_grib/gfs/`.

### 3.2 Automation Script Usage

```bash
# Ingest 10-day seamless horizon (Past 5 days + Forward 5 days) for India and Global profiles
python scripts/ingest_5day_gfs.py --profile india_test --days 5 --past 5

# Synchronize current operational run
python backend/run_pipeline.py --model gfs --profile india_test
```

---

## 4. Meteorological Processing Engine

The processing engine transforms binary GRIB2 messages into high-speed WebGIS formats:

### 4.1 Cloud-Optimized GeoTIFF (COG) Generation

Implemented in `backend/cog_writer.py`:

- **Tiling Structure:** Internal 256x256 pixel tiles (`TILED=YES`).
- **Compression:** High-ratio lossless `DEFLATE` with floating-point predictor (`PREDICTOR=3`).
- **Internal Overviews:** Decimated power-of-two pyramids (`2, 4, 8, 16`) generated via GDAL Average Resampling, enabling instant multi-scale tile rendering without reading full rasters into memory.

### 4.2 Vector Isobar Generation

Implemented in `backend/grib_processor.py`:

- Extracts Mean Sea Level Pressure (`pressure_msl`) as a continuous floating-point surface.
- Computes closed contour lines using `contourpy` at strict 4 hPa meteorological intervals (e.g. 1000, 1004, 1008, 1012, 1016, 1020 hPa).
- Smooths vectors and exports them as GeoJSON `MultiLineString` features with pressure labels and high/low pressure center tags.

### 4.3 GPU Wind Streamlines Texture

Implemented in `backend/api_server.py` (`/v1/wind/.../uv.png`):

- Encodes vector zonal ($u$) and meridional ($v$) velocity fields into an 8-bit RGBA PNG texture:
  - Red Channel ($R$): Normalized $U$-component ($[-30, +30] \rightarrow [0, 255]$).
  - Green Channel ($G$): Normalized $V$-component ($[-30, +30] \rightarrow [0, 255]$).
  - Blue Channel ($B$): Scalar magnitude velocity.
  - Alpha Channel ($A$): Valid coverage mask (255 inside coverage, 0 outside).

---

## 5. Spatial Database Architecture & Ingestion

The database backend utilizes **PostgreSQL 17** with the **PostGIS 3.5** spatial extension, deployed on a dedicated NVMe tablespace (`E:\PostgreSQL\weather_tablespace`).

```mermaid
erDiagram
    WEATHER_STATIONS ||--o{ WEATHER_FORECASTS : monitors
    WEATHER_RASTERS {
        int id PK
        string model
        string profile
        string variable
        timestamptz valid_time
        raster rast
        geometry geom_extent
    }
    WEATHER_STATIONS {
        int id PK
        string station_code UK
        string name
        string country
        string profile
        float latitude
        float longitude
        geometry geom
    }
    WEATHER_FORECASTS {
        int id PK
        int station_id FK
        string model
        timestamptz valid_time
        float temperature_2m
        float relative_humidity_2m
        float wind_speed_10m
        float wind_direction_10m
        float precipitation
        float pressure_msl
        float cloud_cover
    }
    WEATHER_ISOBARS {
        int id PK
        string model
        string profile
        timestamptz valid_time
        int pressure_hpa
        geometry geom
    }
```

### 5.1 Tables & Schema Breakdown

1. **`weather_rasters`**:
   - Stores raw tiled raster grids directly in PostgreSQL via `ST_FromGDALRaster` / `ST_AsTIFF`.
   - Indexed via `CREATE INDEX idx_rasters_spatial ON weather_rasters USING GiST(ST_ConvexHull(rast));`
   - Filter index on `(model, profile, variable, valid_time)`.
2. **`weather_stations`**:
   - Stores 32 major meteorological reference stations across India and key global hubs.
   - Point geometry column `geom` in `EPSG:4326`, with GiST spatial indexing for nearest-neighbor queries via `<->`.
3. **`weather_forecasts`**:
   - High-performance numeric time-series table containing hourly meteorological readings for each station.
   - B-tree composite index on `(model, station_id, valid_time)`.
4. **`weather_isobars`**:
   - Vector contour geometries stored as PostGIS `MultiLineString` in `EPSG:4326`.
   - B-tree index on `(model, profile, valid_time, pressure_hpa)` and GiST index on `geom`.

### 5.2 Rolling 10-Day Retention Policy

Enforced by `DatabaseManager.evict_old_records(days=5)`:

- Preserves exactly **5 days of historical data** (`valid_time >= NOW() - INTERVAL '5 days'`).
- Preserves the **active run** (`valid_time ~ NOW()`).
- Preserves **forward-looking forecasts** (`valid_time <= NOW() + INTERVAL '6 days'`).
- Older expired records across `weather_forecasts`, `weather_rasters`, and `weather_isobars` are pruned automatically to prevent storage fragmentation.

---

## 6. REST API Endpoints Specification

FastAPI serves all endpoints under `http://localhost:8081`. Cross-Origin Resource Sharing (CORS) is enabled for all origins (`*`).

### 6.1 Map Tiles: `/weather/{layer}/{z}/{x}/{y}.png`

Returns OSM-compatible 256x256 PNG raster map tiles rendered with scientific color ramps.

- **HTTP Method:** `GET`
- **Path Parameters:**
  - `layer` (string): Weather variable (`temperature_2m`, `relative_humidity_2m`, `precipitation`, `wind_speed_10m`, `cloud_cover`, `snow_depth`).
  - `z` (int): Zoom level (0–12).
  - `x` (int): Tile X coordinate.
  - `y` (int): Tile Y coordinate.
- **Query Parameters:**
  - `time` (string, optional): Target timestamp in `YYYY-MM-DDTHH` format (e.g. `2026-11-20T06`). Defaults to current hour.
  - `profile` (string, optional): `india_test` (default) or `global`.
  - `model` (string, optional): Meteorological model (`gfs`).
- **Response Headers:**
  - `Content-Type: image/png`
  - `Cache-Control: public, max-age=3600, stale-while-revalidate=604800`
  - `X-Tile-Cache: HIT | MISS`
- **Response:** Binary PNG image (256x256 RGBA).

---

### 6.2 Timeline Horizon: `/api/timeline`

Queries distinct available timesteps across the full 10-day dataset.

- **HTTP Method:** `GET`
- **Query Parameters:**
  - `profile` (string): `india_test` (default) or `global`.
  - `model` (string): `gfs` (default).
- **Sample Request:**
  ```http
  GET /api/timeline?profile=india_test&model=gfs HTTP/1.1
  Host: localhost:8081
  ```
- **Sample JSON Response:**
  ```json
  {
    "timeline": [
      "2026-11-15T11:00",
      "2026-11-15T14:00",
      "...",
      "2026-11-20T06:00",
      "...",
      "2026-11-26T02:00"
    ],
    "current_time": "2026-11-20T06:00",
    "horizon_hours": 137,
    "model": "gfs"
  }
  ```

---

### 6.3 Live Station Weather Badges: `/api/db/stations/weather`

Returns all registered weather stations with their real-time meteorological metrics for the target timestamp, powering the interactive location map labels.

- **HTTP Method:** `GET`
- **Query Parameters:**
  - `time_str` (string, optional): Target timestamp (e.g. `2026-11-20T12:00`). Defaults to current clock time.
  - `profile` (string, optional): `india_test`, `global`, or `all` (default).
  - `model` (string, optional): `gfs` (default).
- **Sample JSON Response:**
  ```json
  [
    {
      "id": 1,
      "code": "IND_CHN",
      "name": "Chennai",
      "country": "India",
      "profile": "india_test",
      "latitude": 13.0827,
      "longitude": 80.2707,
      "valid_time": "2026-11-20T11:30:00+05:30",
      "temperature_2m": 29.9,
      "relative_humidity_2m": 68.4,
      "wind_speed_10m": 12.5,
      "precipitation": 0.0,
      "cloud_cover": 24.0
    },
    {
      "id": 2,
      "code": "IND_DEL",
      "name": "Delhi",
      "country": "India",
      "profile": "india_test",
      "latitude": 28.6139,
      "longitude": 77.2090,
      "valid_time": "2026-11-20T11:30:00+05:30",
      "temperature_2m": 20.4,
      "relative_humidity_2m": 42.1,
      "wind_speed_10m": 8.2,
      "precipitation": 0.0,
      "cloud_cover": 10.0
    }
  ]
  ```

---

### 6.4 Point Weather Query: `/weather/point`

Samples all weather variables at arbitrary latitude and longitude coordinates.

- **HTTP Method:** `GET`
- **Query Parameters:**
  - `lat` (float): Latitude (-90.0 to 90.0).
  - `lon` (float): Longitude (-180.0 to 180.0).
  - `time` (string, optional): Target forecast timestamp.
  - `active_variable` (string, optional): Highlighting variable.
  - `profile` (string, optional): `india_test` or `global`.
  - `model` (string, optional): `gfs`.
- **Sample JSON Response:**
  ```json
  {
    "lat": 13.08,
    "lon": 80.27,
    "location_name": "Chennai Region",
    "outside_bounds": false,
    "time": "2026-11-20T06:00:00Z",
    "variables": {
      "temperature_2m": { "name": "Temperature", "value": 29.9, "unit": "°C" },
      "relative_humidity_2m": { "name": "Relative Humidity", "value": 68, "unit": "%" },
      "wind_speed_10m": { "name": "Wind Speed", "value": 12.5, "unit": "km/h" },
      "wind_direction_10m": { "name": "Wind Direction", "value": 85, "unit": "°", "compass": "E" },
      "cloud_cover": { "name": "Cloud Cover", "value": 24, "unit": "%" },
      "precipitation": { "name": "Precipitation", "value": 0.0, "unit": "mm/h" },
      "pressure_msl": { "name": "Sea-Level Pressure", "value": 1012.4, "unit": "hPa" }
    }
  }
  ```

---

### 6.5 Vector Isobars: `/v1/isobars/{profile}/{time_str}.geojson`

Returns GeoJSON FeatureCollection of mean sea level pressure contour lines.

- **HTTP Method:** `GET`
- **Path Parameters:**
  - `profile`: `india_test` or `global`.
  - `time_str`: ISO timestamp (e.g. `2026-11-20T06`).
- **Query Parameters:**
  - `interval` (int, optional): Isobar contour step in hPa (default: `4`).
- **Sample JSON Response:**
  ```json
  {
    "type": "FeatureCollection",
    "features": [
      {
        "type": "Feature",
        "geometry": {
          "type": "MultiLineString",
          "coordinates": [[[75.2, 18.4], [75.8, 19.1], [76.5, 19.8]]]
        },
        "properties": {
          "pressure": 1012,
          "pressure_hpa": 1012,
          "unit": "hPa",
          "major": false
        }
      }
    ]
  }
  ```

---

### 6.6 Color Ramp Legend: `/weather/legend/{layer}`

Returns the scientific color palette, value stops, and units for dynamic frontend legend generation.

- **HTTP Method:** `GET`
- **Path Parameters:**
  - `layer`: Target variable identifier (e.g. `temperature_2m`).
- **Sample JSON Response:**
  ```json
  {
    "variable": "temperature_2m",
    "name": "Temperature",
    "unit": "°C",
    "display_range": [-20, 45],
    "log": false,
    "stops": [
      [-20, [48, 18, 59, 210]],
      [0, [40, 188, 235, 210]],
      [20, [164, 252, 60, 210]],
      [32, [251, 126, 33, 215]],
      [45, [122, 4, 3, 225]]
    ]
  }
  ```

---

## 7. Frontend WebGIS & Modern UI Architecture

The frontend application (`frontend/src/`) delivers a desktop-grade experience with sub-60 FPS rendering:

1. **Floating Vertical Layer Palette (`WeatherLayerControl.tsx`):**
   - Pinned to the top-right of the viewport.
   - Features icons and glowing status indicators for `Wind`, `Rain, thunder`, `Temperature`, `Clouds`, and `Humidity`.
   - Collapsible drawer offering real-time Opacity slider, Satellite vs. Standard Basemap switcher, and layer visibility toggles.
2. **Interactive 10-Day Timeline Scrubber (`WeatherTimeControl.tsx`):**
   - Segmented multi-day grid with distinct visual styling:
     - **Past 5 Days (Nov 15–19):** Slate blue tag `PAST` denoting historical data.
     - **Today (Nov 20):** Vibrant green tag `LIVE / TODAY` with a pulsing dot.
     - **Future 5 Days (Nov 21–25):** Cyan tag `+FCAST` denoting predictive forecast steps.
   - Play/Pause control for smooth animated progression across the 10-day window.
   - 3-hour clean step navigation (`00`, `03`, `06`, `09`, `12`, `15`, `18`, `21` UTC) with no text overlapping.
3. **Map Canvas Station Badges (`App.tsx`):**
   - 32 Indian and Global reference stations displayed with live temperature badges on the map.
   - Clicking any badge instantly centers the map and displays the full weather details popup.
4. **Interactive Location Search (`App.tsx`):**
   - Glassmorphic top-left search input with live autocomplete across all registered cities.
   - Typing "Mumbai" or "London" reveals instantaneous matching suggestions; selecting a result flies the camera smoothly to that coordinate.

---

## 8. Operations & Runbook Guide

### 8.1 Service Controls

```powershell
# 1. Start PostgreSQL & PostGIS Tablespace
net start postgresql-x64-17

# 2. Start Backend API Server (Port 8081)
cd "E:\pravartak\weather api"
venv\Scripts\python.exe -m uvicorn backend.api_server:app --host 0.0.0.0 --port 8081

# 3. Start Frontend Dev Server (Port 5173)
cd "E:\pravartak\weather api\frontend"
npm run dev

# 4. Build Production Bundle
npm run build
```

### 8.2 Automated Verification & Health Checks

```powershell
# Run complete test suite (18 unit, integration, and cache tests)
venv\Scripts\pytest.exe tests/

# Test database connection & retention metrics
curl -s http://localhost:8081/api/db/status

# Test 10-day timeline horizon
curl -s http://localhost:8081/api/timeline?profile=india_test
```

### 8.3 Storage & Retention Maintenance

- **PostGIS Tablespace:** Located on `E:\PostgreSQL\weather_tablespace`.
- **Log Management:** PostgreSQL query log rotation is configured with `log_truncate_on_rotation = on` and `log_rotation_age = 1d` to prevent C: drive bloat.
- **Cache Eviction:** Automated rolling eviction prunes records older than 5 days, keeping database and tile cache storage footprint under 5 GB continuously.
