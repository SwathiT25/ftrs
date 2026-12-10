# Weather (Ravi Varma, `Ravivarma-GIS/weather` 7159621): how it fits V.2

Status: TEST RUNNING on Chaisvr since 06/12 (user's OK: 3-4 days only, then continue after the GPU deployment).
`weather.yml` (project fc-weather); the scheduler stops by itself after 4 days (~10/12 01:00 IST).
Measured 06/12: one GFS cycle = 121 forecast hours, 954 MB downloaded (one S3 host through the gateway), 2,662 COGs
(4.7 GB, India + global, 11 variables), loaded into PostGIS: 2,662 rasters + 5,324 station forecasts. API checked from
inside its network: health, timeline, XYZ tile, point series (New Delhi), wind texture, isobars all 200. ~4 GB/day in.
Fixes needed on a stock PostGIS (in `10-weather-db.sql`): create the DB + postgis/postgis_raster first, enable the GTiff
GDAL driver. For Ravi: his raster worker does not close its connection on error (pool exhausted after 16 failures), and
the scheduler never creates the DB (run `DatabaseManager().init_database()` once).

## What it is

NOAA GFS 0.25° forecasts (free, public AWS S3 bucket `noaa-gfs-bdp-pds.s3.amazonaws.com`, no key) -> GRIB2 decode ->
Cloud-Optimized GeoTIFFs + PostGIS (`shaktidb_weather`) -> FastAPI tile/wind/point API (:8082) -> MapLibre UI.
Our app does not call it; **GeoInt reads it** (`FORTRESS_WEATHER_DB_DSN` in Kavin's env). The repo is already split:
`crawler/` (download + schedule, 6-hourly) and `server/` (API, DB).

## Size

Byte-range download of only the needed fields: ~8 MB per forecast hour. A 10-day run = ~161 steps = ~1.3 GB; 4 runs a
day = ~5 GB/day in, plus COG output on disk (retention setting decides how much stays).

## Where each part goes

| Part | Zone | Network | Notes |
|---|---|---|---|
| `crawler.scheduler` (GFS download) | crawler | `crawler`, through the gateway | new lane allowlist: one host, `noaa-gfs-bdp-pds.s3.amazonaws.com` |
| GRIB -> COG + DB load | processing | `fc-processing` | needs the downloaded files (shared volume crawler -> processing, read-only on the processing side) |
| PostGIS `landing_weather` | landing DB host | `fc-processing` + app | our landing-pg has no PostGIS: a separate `postgis/postgis` container (or add PostGIS to landing-pg's image) |
| API (:8082) | app | `app-internal` | GeoInt and (later) our map read it; no route out |

Today the scheduler downloads AND writes the DB in one process. Two ways:
1. **Quick (as is):** run its scheduler in the crawler zone with a DB account that can write only `landing_weather`
   (same pattern as the other crawlers). One image, no code change.
2. **Clean (V.2 rule):** download-only in the crawler zone (its `download_manager`), processing (`run_pipeline` /
   `grib_processor` / `cog_writer` / `db_manager`) in the processing zone. Needs a small flag in its scheduler to
   skip processing, which Ravi should own.

Recommended: 1 now, 2 with Ravi.

## Needs

- User OK for ~5 GB/day of downloads.
- Ravi: which variables/horizon GeoInt really needs (fewer steps = less download), retention, and option 2's flag.
- Disk: COG retention budget on the server (not the NAS unless the user agrees).
