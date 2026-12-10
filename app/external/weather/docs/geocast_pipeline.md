# GeoCast Weather Platform: End-to-End Pipeline Architecture

This document provides a comprehensive, easy-to-understand walkthrough of the **GeoCast Weather Platform**. It covers how real-world meteorological data travels from satellite and numerical weather prediction supercomputers at NOAA into your web browser as interactive map overlays and particle animations.

---

## 1. High-Level Architecture Overview

```mermaid
flowchart TD
    subgraph S1["1. Raw Data Source (NOAA AWS S3)"]
        AWS["NOAA GFS 0.25° Global Bucket<br/>(AWS S3 Public Dataset)"]
        IDX["Index Files (.idx)<br/>Byte-Range Offsets"]
    end

    subgraph S2["2. Processing Engine (Python & GDAL)"]
        INGEST["GFSIngestor<br/>Selective HTTP Range Downloads"]
        DECODE["GRIBProcessor<br/>eccodes / cfgrib / xarray"]
        COG["COG Writer<br/>Cloud Optimized GeoTIFF (Deflate + Overviews)"]
    end

    subgraph S3["3. Geospatial Database (ShaktiDB + ShaktiGIS)"]
        SRV[("ShaktiDB 18.4.1.0<br/>Port: 15432 (Container: weather)")]
        T_RAST["weather_rasters<br/>(Raster Grid Bands: ST_FromGDALRaster)"]
        T_ISOB["weather_isobars<br/>(Vector MultiLineString: contourpy)"]
        T_FCST["weather_forecasts<br/>(Station Point Time Series)"]
        T_STAT["weather_stations<br/>(32 Global & India Ground Stations)"]
    end

    subgraph S4["4. Fast API Serving Engine (Port 8082)"]
        API["FastAPI / Uvicorn Server"]
        L1["L1 Memory Cache<br/>(Rendered PNGs < 0.1ms)"]
        L15["L1.5 Disk Cache<br/>(Rendered Tiles < 1ms)"]
        L2["L2 In-Memory TIFF Cache<br/>(Coalesced DB Seeks)"]
        TILER["rio-tiler + Pillow<br/>On-The-Fly Colorized XYZ Tiles"]
        WIND["Wind Texture Synthesizer<br/>(U/V Velocity Encoded RGBA PNG)"]
    end

    subgraph S5["5. WebGIS Client (Port 5173)"]
        MAP["MapLibre GL JS Canvas"]
        BUFF["Double-Buffered Raster Layers<br/>(Smooth 250ms Crossfade)"]
        PART["WindParticleOverlay<br/>(WebGL / Canvas 2D Streamlines)"]
        SCRUB["10-Day Timeline Scrubber<br/>(Past 5d ➔ Today ➔ Next 5d)"]
    end

    AWS --> INGEST
    IDX --> INGEST
    INGEST --> DECODE
    DECODE --> COG
    COG --> T_RAST
    COG --> T_ISOB
    COG --> T_FCST
    T_STAT --> T_FCST

    T_RAST --> SRV
    T_ISOB --> SRV
    T_FCST --> SRV

    SRV --> L2
    L2 --> TILER
    TILER --> L15
    L15 --> L1
    L1 --> API
    WIND --> API

    API --> MAP
    API --> BUFF
    API --> PART
    API --> SCRUB
```

---

## 2. Phase-by-Phase Walkthrough

### Phase 1: Ingestion from NOAA AWS S3
Every 6 hours (`00z`, `06z`, `12z`, `18z`), the US National Oceanic and Atmospheric Administration (NOAA) supercomputers run the **Global Forecast System (GFS)** model at 0.25° grid resolution (~25 km resolution) and publish the raw output to Amazon S3.

1. **Selective Byte-Range Downloading**:
   - A full GFS global GRIB2 file for a single timestep is **over 500 MB** because it contains hundreds of atmospheric pressure levels.
   - Instead of downloading the whole 500 MB file, `GFSIngestor` first downloads the lightweight index file (`.idx`, ~15 kB).
   - It searches the index for only our **9 target surface variables** (e.g., `:TMP:2 m above ground:`, `:UGRD:10 m above ground:`, `:VGRD:10 m above ground:`, `:PRMSL:mean sea level:`).
   - It issues HTTP `Range: bytes=start-end` requests to fetch only those specific slices, reducing the download size by **98%** (from ~500 MB down to **~8 MB** per forecast hour).

---

### Phase 2: Processing into Cloud-Optimized GeoTIFFs (COGs)

1. **Decoding GRIB2**:
   - The downloaded GRIB2 binary bytes are decoded into 2D NumPy matrices using `eccodes` and `cfgrib`.
   - **Precipitation De-accumulation**: GFS reports precipitation as cumulative rainfall since model start. The processor computes differences ($P_{hourly} = P_{curr} - P_{prev}$) to deliver instantaneous rainfall in mm/h.
2. **Domain Cropping**:
   - **Global Profile**: Preserves the full $721 \times 1440$ latitude/longitude grid (`-180°` to `+180°`, `-90°` to `+90°`).
   - **India Profile**: Crops to the bounding box `[60°E, 0°N, 102°E, 40°N]`, producing a compact $161 \times 169$ grid.
3. **Writing Cloud Optimized GeoTIFFs (COGs)**:
   - Each layer is written to `/data/cache/<profile>/<variable>/<date>/<hour>.cog.tif` using `rasterio`.
   - Internal image overviews (pyramid zoom levels) and DEFLATE compression are applied, allowing instant random-access reading of any coordinate or sub-region without loading the entire raster into memory.

---

### Phase 3: Geospatial Database Storage (ShaktiDB + ShaktiGIS)

All processed data is ingested into **ShaktiDB** (container `weather` on port `15432`, database `shaktidb_weather`):

| Table Name | Data Type & Format | Storage Engine | Purpose |
| :--- | :--- | :--- | :--- |
| **`weather_rasters`** | ShaktiGIS `raster` type | `ST_FromGDALRaster(cog_bytes)` | Stores the full spatial grid bands. Fast GiST spatial index on `ST_ConvexHull(rast)`. BTree index on `(model, profile, variable, valid_time)`. |
| **`weather_isobars`** | ShaktiGIS `geometry` (`MULTILINESTRING`) | Extracted via `contourpy` | Generates pressure contour lines every 4 hPa (e.g. 1008, 1012, 1016 hPa) for meteorological weather maps. |
| **`weather_forecasts`** | Relational + `geometry(POINT)` | Point sampling | Pre-sampled time-series values for all weather variables across 32 registered ground stations (Delhi, Mumbai, Chennai, Tokyo, London, etc.). |
| **`weather_stations`** | Relational + `geometry(POINT)` | Station Registry | Metadata (name, country, coordinates) for global and regional monitoring stations. |

> [!NOTE]
> **ShaktiGIS Function Compatibility**: In ShaktiDB, standard PostGIS functions like `ST_AsTIFF`, `ST_Value`, `ST_FromGDALRaster`, and `ST_DistanceSphere` operate directly within the engine. When the API queries rasters, ShaktiGIS uses `ST_AsTIFF(rast)` to export GeoTIFF bytes straight out of the database in under 35 milliseconds.

---

### Phase 4: Fast API Server & Multi-Tier Caching

The FastAPI backend (`weather/backend/api_server.py`) runs on port `8082`. When the user pans, zooms, or selects a variable in the web interface, the backend responds via a multi-tier cache:

```
User Request (e.g. Z/X/Y Map Tile)
     │
     ├──► 1. L1 Memory Cache: Instant return if tile is in RAM (< 0.1 ms)
     │
     ├──► 2. L1.5 Disk Cache: Read pre-rendered PNG from disk (< 1.0 ms)
     │
     └──► 3. L2 Database Seek: Single-flight indexed seek in ShaktiDB (~35 ms)
               │
               ├──► ST_AsTIFF(rast) retrieves raster slice
               ├──► rio-tiler extracts 256x256 sub-grid tile
               ├──► Colorizes data using meteorological ramp (e.g., Cold Blue ➔ Hot Red)
               └──► Saves to L1 and L1.5 caches for all subsequent users
```

#### Special Endpoints:
1. **Weather Tiles (`/weather/{variable}/{z}/{x}/{y}.png`)**:
   Standard Web Mercator XYZ tiles compatible with MapLibre, Leaflet, and OpenLayers.
2. **GPU Wind Velocity Texture (`/weather/wind/{date}/{hour}.png`)**:
   Instead of sending thousands of coordinate arrows over the network, the server encodes the raw $U$ (east-west) and $V$ (north-south) wind velocities directly into the **Red and Green color channels** of an RGBA PNG:
   $$R = \text{round}\left(\frac{u + v_{max}}{2 \cdot v_{max}} \times 255\right), \quad G = \text{round}\left(\frac{v + v_{max}}{2 \cdot v_{max}} \times 255\right)$$
   This compact 38 kB PNG image conveys the complete global wind velocity field.
3. **Isobar GeoJSON (`/v1/isobars/{profile}/{time}.geojson`)**:
   Returns atmospheric pressure contour lines formatted for instant vector line styling on the map.
4. **Point Inspection (`/weather/point?lat=...&lon=...`)**:
   Samples the exact pixel value at clicked coordinates or returns the nearest meteorological ground station using `ST_DistanceSphere`.

---

### Phase 5: WebGIS Frontend (MapLibre GL JS + React)

The frontend runs on port `5173` ([http://10.10.180.241:5173](http://10.10.180.241:5173)):

1. **Double-Buffered Raster Layers (Flicker-Free Transitions)**:
   - When scrubbing the timeline or changing variables, web maps typically flicker white while new tiles load.
   - GeoCast uses two alternating raster layers (`weather-layer-a` and `weather-layer-b`).
   - The new layer loads hidden behind the current layer. Once its tiles arrive, it executes a smooth 250 ms CSS cross-fade (`raster-opacity` transition) from Layer A to Layer B.
2. **Canvas Wind Particle Overlay (`WindParticleOverlay`)**:
   - Downloads the 38 kB wind UV PNG texture and reads its pixel buffer into memory.
   - Spawns 1,500 active virtual particles with random coordinates and finite lifespans.
   - In each animation frame (`requestAnimationFrame`), it bilinearly samples the local $u$ and $v$ velocities from the image data, calculates forward physical displacement:
     $$x_{new} = x + u \cdot \Delta t, \quad y_{new} = y - v \cdot \Delta t$$
     and draws glowing particle streamlines on an HTML5 canvas overlaid directly on top of the map.
3. **10-Day Seamless Timeline Scrubber**:
   - Offers 204 hourly steps divided into:
     - **Past 5 Days (Nov 19–23)**: Historical analysis steps.
     - **Today (Nov 24)**: Live active conditions.
     - **Forward 5 Days (Nov 25–29)**: Hourly forecast projections.

---

## 3. Data Flow Summary Matrix

| Variable | Source | Processing Format | DB Representation | Frontend Render Method |
| :--- | :--- | :--- | :--- | :--- |
| **Temperature (`temperature_2m`)** | NOAA GFS | COG (`.tif`) | `weather_rasters` (`rast`) | Colored 256x256 Web Mercator XYZ PNG Tiles |
| **Wind Speed (`wind_speed_10m`)** | NOAA GFS | COG (`.tif`) | `weather_rasters` (`rast`) | Heatmap XYZ PNG Tiles + Speed Legend |
| **Wind Streamlines** | Computed from U/V | UV GeoTIFFs | `weather_rasters` (`wind_u`, `wind_v`) | RGBA UV Texture ➔ Animated Canvas 2D Particles |
| **Pressure & Isobars** | NOAA GFS (`PRMSL`) | COG (`.tif`) | `weather_isobars` (`MULTILINESTRING`) | MapLibre GeoJSON Vector Contour Lines |
| **Clouds & Rain** | NOAA GFS | COG (`.tif`) | `weather_rasters` (`rast`) | Alpha-blended semi-transparent XYZ PNG Tiles |
| **Station Reports** | Bi-linear Grid Sample | JSON / Records | `weather_forecasts` (`POINT`) | Interactive HTML map pins + Clickable Popups |

---

## 4. Key Configuration Files Reference

- **Database & Model Config**: [weather_config.json](file:///data/keerthana/Ravivarma/GeoLibre-main_1/GeoLibre_2026-08-07_11-34-08/weather/config/weather_config.json)
- **Color Palettes & Ramps**: [ramps.json](file:///data/keerthana/Ravivarma/GeoLibre-main_1/GeoLibre_2026-08-07_11-34-08/weather/config/ramps.json)
- **FastAPI Server**: [api_server.py](file:///data/keerthana/Ravivarma/GeoLibre-main_1/GeoLibre_2026-08-07_11-34-08/weather/backend/api_server.py)
- **Database Manager**: [db_manager.py](file:///data/keerthana/Ravivarma/GeoLibre-main_1/GeoLibre_2026-08-07_11-34-08/weather/backend/db_manager.py)
- **Wind Particle Engine**: [WindParticles.ts](file:///data/keerthana/Ravivarma/GeoLibre-main_1/GeoLibre_2026-08-07_11-34-08/weather/frontend/src/layers/WindParticles.ts)
- **Map & Layer Orchestrator**: [weatherLayer.ts](file:///data/keerthana/Ravivarma/GeoLibre-main_1/GeoLibre_2026-08-07_11-34-08/weather/frontend/src/weatherLayer.ts)
