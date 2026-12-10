# Weather Dataset & Architecture Guide: ERA5 vs NOAA GFS & The AeroCast GIS Pipeline

---

## Executive Summary

This document provides a concise, 2-page architectural and dataset comparison for stakeholders and technical teams. It explains **why our system uses NOAA GFS 0.25° as its primary operational dataset**, **how it compares to ECMWF's ERA5**, and **how our end-to-end GIS pipeline ingests, transforms, stores, and serves interactive weather layers**.

---

## 1. ERA5 vs Our Dataset (NOAA GFS 0.25°)

While both datasets are authoritative global atmospheric models produced by premier meteorological agencies, they serve fundamentally different functions:

- **ERA5 (ECMWF):** A **reanalysis dataset** that blends historical weather observations with a numerical model. It looks **backward in time** (from 1940 to ~5 days ago) to create an accurate historical record of the Earth's climate.
- **NOAA GFS (Our Dataset):** An **operational numerical weather prediction (NWP) model**. It looks **forward in time** (from right now up to 16 days ahead), computing live future atmospheric forecasts updated four times daily.

### Side-by-Side Comparison

| Feature / Criteria | ERA5 (ECMWF / Copernicus) | Our Operational Dataset (NOAA GFS 0.25°) |
| :--- | :--- | :--- |
| **Primary Purpose** | Historical weather & climate analysis | **Live operational forecasting** (Windy-style) |
| **Time Horizon** | Past: 1940 to ~5 days ago | **Future: Today (f000) to +5–16 days (f384)** |
| **Data Latency** | 5 days to 2 months release lag | **Near-zero latency** (published ~3.5h after synoptic run) |
| **Update Frequency** | Monthly updates (daily provisional ERA5T) | **4 cycles daily** (00Z, 06Z, 12Z, 18Z) |
| **Grid Resolution** | 0.25° (~27 km) single-level | **0.25° (~27 km)** global grid (native ~13 km) |
| **Temporal Frequency** | 1-hour steps (historical) | **1-hour to 3-hour synoptic steps** (forecast) |
| **Access Method** | Copernicus Climate Data Store (CDS API) | **NOAA AWS S3 Open Data Bucket** |
| **API Limits & Cost** | Mandatory API key, queue wait times, throttles | **Public Domain (free), zero rate limits, zero quota** |
| **Bandwidth Efficiency** | Must download large NetCDF/GRIB files | **HTTP byte-range `.idx` fetching** (fetches only 9 variables) |
| **GIS Compatibility** | Requires format conversion & tiling | **Directly processed to Cloud-Optimized GeoTIFFs (COGs)** |
| **Role in Our Project** | Reference baseline & historical validation | **Core operational engine for live web map & timeline** |

> **Key Takeaway:** ERA5 **cannot** be used to predict tomorrow's or next week's weather because it does not produce operational forecasts. NOAA GFS is the optimal, industry-standard solution for live weather applications.

---

## 2. Our End-to-End Weather Pipeline Architecture

Our platform ingests raw GRIB2 forecast data, processes it into GIS standards, stores it in spatial databases, and serves dynamic web tiles at 60 FPS.

```
┌─────────────────────────────────────────────────────────────────────────────────┐
│ 1. INGESTION (NOAA AWS Open Data Bucket — S3 Byte-Range Fetching)                │
│    • Queries latest NOAA GFS cycle (00Z, 06Z, 12Z, 18Z).                        │
│    • Parses .idx index files to identify exact byte offsets for 9 variables.    │
│    • Downloads only target slices (~10 MB/hour vs 500 MB full file = 98% saved).│
└────────────────────────────────────────┬────────────────────────────────────────┘
                                         ▼
┌─────────────────────────────────────────────────────────────────────────────────┐
│ 2. DECODING & NORMALIZATION (Python, cfgrib, ecCodes, xarray)                   │
│    • Rolls longitudes from [0°, 360°) to standard GIS [-180°, +180°).            │
│    • Enforces North (+90°) to South (-90°) row order for standard GeoTIFF layout│
│    • Unit standardization: Kelvin -> °C, Pascals -> hPa, m -> mm.               │
│    • De-accumulates GFS precipitation buckets into discrete hourly rates (mm/h).│
│    • Crops datasets into Dual Profiles: Global (world) & India (subcontinent).  │
└────────────────────────────────────────┬────────────────────────────────────────┘
                                         ▼
┌─────────────────────────────────────────────────────────────────────────────────┐
│ 3. STORAGE & INDEXING (Cloud-Optimized GeoTIFFs + PostgreSQL 17 / PostGIS 3.5)  │
│    • Generates 256×256 tiled Cloud-Optimized GeoTIFFs (.cog.tif) with overviews.│
│    • Stores 11 physical weather variables in organized date/hour directory trees│
│    • Ingests spatial station observations & point time-series into PostGIS.     │
│    • Enforces 5-day forecast retention and purges outdated historical cache.    │
└────────────────────────────────────────┬────────────────────────────────────────┘
                                         ▼
┌─────────────────────────────────────────────────────────────────────────────────┐
│ 4. WINDY-STYLE SERVING & FRONTEND (FastAPI + React 18 + MapLibre GL + WebGL)    │
│    • Dynamic XYZ Raster Tiles: `/v1/tiles/{profile}/{layer}/{time}/{z}/{x}/{y}` │
│    • GPU Vector Particle Velocity Textures: `/v1/wind/{profile}/{time}/uv.png`  │
│    • GeoJSON Atmospheric Isobars: `/v1/isobars/{profile}/{time}.geojson`        │
│    • Multi-Day Segmented Timeline: 3-hour synoptic steps, LIVE snap, no overlap │
│    • Dynamic Floating Color Ramp: Proportional scales, no label collisions.     │
└─────────────────────────────────────────────────────────────────────────────────┘
```

---

## 3. Pipeline Highlights & Innovations

### A. HTTP Byte-Range Optimization (98% Bandwidth Reduction)
Rather than downloading full 500 MB GRIB2 files, our ingestion reads the corresponding `.idx` metadata files and issues HTTP `Range: bytes=start-end` requests. It retrieves only the 9 essential layers (Temperature, Humidity, U/V Wind, Wind Gusts, Surface Pressure, Precipitation, Snow Depth, and Cloud Cover), reducing transfer to **~10 MB per forecast hour**.

### B. Sub-15ms Tile Serving via Cloud-Optimized GeoTIFFs (COGs)
Our pipeline compiles arrays into EPSG:4326 Cloud-Optimized GeoTIFFs with internal pyramid overviews (Deflate compression, 256×256 tile blocks). When a user pans or zooms the map, FastAPI and `rio-tiler` read only the necessary byte offsets from disk without decompressing the entire global grid.

### C. True Wind Vector Particle Field (WebGL)
Instead of static wind arrows, the server encodes instantaneous $U$ and $V$ wind velocity components into the Red and Green channels of a PNG image. The client's WebGL custom layer reads this texture on the GPU and animates thousands of streamline particles at 60 FPS with real-time speed interpolation.

### D. PostgreSQL 17 + PostGIS 3.5 Integration
In addition to raster map overlays, all weather values are indexed in PostgreSQL using PostGIS spatial geometries (`ST_Point(lon, lat)`). This allows instantaneous spatial queries (`/api/db/point` and `/api/db/stations`), enabling clickable point-inspection charts, elevation corrections, and localized multi-day forecast graphs.

### E. Windy-Style Interactive Timeline
- **5-Day Horizon Starting Today:** Strictly starts at the current day (`f000`) and steps forward 5 full days (up to `f120`). Yesterday's data is automatically filtered out.
- **Uniform 3-Hour Intervals:** Days are grouped into clear columns (`TODAY`, `WED 18`, `THU 19`, etc.) with standardized 3-hour buttons (`00`, `03`, `06`, `09`, `12`, `15`, `18`, `21`), ensuring zero text overlapping.
- **Decoupled Responsive Legend:** Floating dynamic gradient pill sits above the timeline dock, with variable units in the header to ensure clean, readable numeric ticks.

---

## 4. Summary & Recommendations

1. **For Live Forecasting:** **NOAA GFS 0.25°** is the verified standard. It provides live updates every 6 hours, predictions up to 5–16 days, global coverage, and commercial-friendly public-domain licensing with zero API quotas.
2. **For Historical Benchmarking:** If historical climate comparisons or baseline validation (e.g., "how did this year's monsoon compare to the 30-year average?") are needed in the future, **ERA5** can be added as a complementary archive source.
3. **Pipeline Scalability:** The current COG + PostGIS + FastAPI architecture handles both global and localized India domains with sub-second response times, zero paid third-party dependencies, and full containerized deployability.
