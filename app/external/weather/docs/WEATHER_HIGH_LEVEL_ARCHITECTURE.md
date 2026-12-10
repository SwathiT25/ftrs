# GeoCast Weather Platform — High-Level Architecture

## Architecture Diagram

```mermaid
flowchart TB
    subgraph Source ["1. External Data Source"]
        NOAA["NOAA AWS S3 Bucket\n(GFS 0.25° GRIB2 Cycles: 00Z, 06Z, 12Z, 18Z)"]
    end

    subgraph Ingestion ["2. Automated Ingestion & Processing"]
        Sched["Background Scheduler\n(scheduler.py - Hourly Sync Check)"]
        Ingest["GRIB2 Byte-Range Downloader\n(gfs_ingest.py)"]
        Decode["GRIB Decoder & COG Writer\n(grib_processor.py & cog_writer.py)"]
        Purge["Rolling 5-Day Retention Purge\n(Past 5d + Next 5d = 10-Day Horizon)"]
        Sched --> Ingest --> Decode --> Purge
    end

    subgraph Storage ["3. Storage & Spatial Engine"]
        COG["Local COG Disk Cache\n(Global & India Profiles)"]
        DB["ShaktiDB + ShaktiGIS (:15432)\nTables: weather_rasters, weather_isobars,\nweather_forecasts, weather_stations"]
    end

    subgraph Backend ["4. FastAPI Visualization & Tile Server (:8082)"]
        Cache["In-Memory LRU Tile & TIFF Cache"]
        TileAPI["Raster & Wind Endpoints\n(/weather/{var}/{z}/{x}/{y}.png,\n/weather/wind/...json)"]
        VectorAPI["Vector & Analytics Endpoints\n(/weather/isobars.geojson,\n/weather/point, /api/timeline)"]
        Cache <--> TileAPI
        Cache <--> VectorAPI
    end

    subgraph Frontend ["5. Frontend Web Portal (:5173)"]
        UI["React + MapLibre GL Canvas"]
        Layers["Weather Layers & Dynamic Legend\n(Wind Particles, Temp, Rain, Clouds, Humidity)"]
        Controls["10-Day Timeline Player, Search,\nPoint HUD & Scientific Inspector"]
    end

    NOAA -->|"HTTPS Range Requests"| Ingest
    Decode -->|"Write COGs"| COG
    Decode -->|"Upsert Rasters, Isobars & Stations"| DB
    COG -->|"Fallback / Pre-gen"| Cache
    DB -->|"ShaktiGIS Queries"| Cache
    TileAPI -->|"PNG Tiles & U/V Grids"| UI
    VectorAPI -->|"GeoJSON & Point JSON"| UI
    UI --- Layers
    UI --- Controls
```

---

## Layer Summary

1. **External Data Source:** NOAA GFS (`0.25°` global grid) published 4 times daily (`00Z`, `06Z`, `12Z`, `18Z`) on AWS S3.
2. **Automated Ingestion (`weather/backend/scheduler.py`):** Hourly background worker checks for new cycles, downloads forecast hours (`f000`–`f120`), converts fields to Cloud-Optimized GeoTIFFs (COGs), and maintains a rolling 10-day window (past 5 days + next 5 days).
3. **Storage & Spatial Engine:** **ShaktiDB** (`127.0.0.1:15432`, `shaktidb_weather`) with native **ShaktiGIS (`0.2.0`)** stores rasters, isobar MultiLineStrings, and station forecasts alongside the local COG disk cache.
4. **Backend API (`:8082`):** FastAPI serves XYZ weather tiles, wind U/V vector grids, isobar GeoJSON, timeline steps, and point IDW analytics backed by an in-memory LRU cache.
5. **Frontend UI (`:5173`):** React + MapLibre GL renders weather overlays, WebGL wind streamlines, the 10-day scrubber, and interactive point inspection popups.
