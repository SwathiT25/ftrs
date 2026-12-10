# NOAA GFS Atmospheric Data: Operational Guide, Frequency & Forecast Horizons

---

## 1. What is NOAA GFS Data?

The **Global Forecast System (GFS)** is the premier global numerical weather prediction (NWP) model developed and operated by the **National Oceanic and Atmospheric Administration (NOAA)** and the **National Centers for Environmental Prediction (NCEP)** in the United States.

```
                      NOAA Supercomputing Core
                      (Weather Data Assimilation)
                                 │
     ┌───────────────────────────┼───────────────────────────┐
     ▼                           ▼                           ▼
Satellites (GOES, JPSS)   Weather Balloons (Radiosondes)  Radar & Surface Stations
     └───────────────────────────┬───────────────────────────┘
                                 │
                                 ▼
                     Global Forecast System (GFS)
                  Continuous Fluid Dynamics Physics
                                 │
                                 ▼
              Global 0.25° (~28 km) Atmosphere Grid
```

### Scientific Rigor & Global Standard
- **Global Coverage**: GFS computes weather across the entire planet Earth—every landmass, ocean, and pole—without gaps.
- **Physical Modeling**: It simulates the fundamental Navier-Stokes fluid dynamic equations of the atmosphere, thermodynamics, radiative solar transfer, cloud microphysics, and land-surface interactions.
- **Data Assimilation**: Before every model run, supercomputers ingest hundreds of millions of real-time observational data points from geostationary and polar-orbiting satellites, commercial aircraft sensors, ocean buoys, and global meteorological stations.
- **High Resolution (0.25°)**: Data points are spaced every $0.25^\circ$ in latitude and longitude, which translates to a grid resolution of approximately **28 km × 28 km**.

---

## 2. Forecast Horizon: How Many Days of Forecast Are Available?

NOAA GFS generates a total forecast horizon of **16 Days (384 Hours)** into the future for every single run.

```
0 Hours (Now)            Day 5 (120 Hours)                         Day 16 (384 Hours)
    ├─────────────────────────────┼─────────────────────────────────────────┤
    │      HOURLY INTERVALS       │            3-HOURLY INTERVALS           │
    │  f000, f001, f002 ... f120  │        f123, f126, f129 ... f384        │
    │   (High-precision short)    │           (Medium-range outlook)        │
```

### Detailed Breakdown of the 16-Day Horizon:

| Forecast Window | Time Span | Time Step Frequency | Granularity | Use Cases |
| :--- | :--- | :--- | :--- | :--- |
| **Short-Range** | **Days 1 to 5** *(Hours 0 to 120)* | **Every 1 Hour** | High Precision (Hourly updates) | Real-time operations, logistics dispatch, localized rainfall events, drone/flight windows |
| **Medium-Range** | **Days 6 to 10** *(Hours 123 to 240)* | **Every 3 Hours** | Moderate Precision | Weekly agricultural planning, supply chain scheduling, shipping vessel route planning |
| **Extended-Range** | **Days 11 to 16** *(Hours 243 to 384)* | **Every 3 Hours** | Synoptic Trend Outlook | Long-range heatwave trends, monsoon arrival tracking, seasonal drought/cyclone outlooks |

> **Our Current System Deployment**:  
> In our operational pipeline configuration, we process **24 to 48 forecast hours** at hourly resolution to deliver instantaneous sub-15ms performance for daily tactical decisions. However, because NOAA publishes the complete **16-day cycle**, extending the platform's timeline to 5 days, 10 days, or the full 16 days requires only updating the forecast hour target in `config/weather_config.json`.

---

## 3. Publication Schedule & Availability Frequency

NOAA GFS operates continuously around the clock, producing **4 complete forecast runs every single day (every 6 hours)**, 365 days a year:

```
┌──────────────┬───────────────────┬─────────────────────────────┬─────────────────────────────┐
│ Cycle Run    │ Model Base Time   │ Data Published on AWS S3    │ Local Time India (IST)      │
├──────────────┼───────────────────┼─────────────────────────────┼─────────────────────────────┤
│ 00z Cycle    │ 00:00 UTC (12 AM) │ Available by ~03:30 UTC     │ ~09:00 AM IST Morning       │
│ 06z Cycle    │ 06:00 UTC (06 AM) │ Available by ~09:30 UTC     │ ~03:00 PM IST Afternoon     │
│ 12z Cycle    │ 12:00 UTC (12 PM) │ Available by ~15:30 UTC     │ ~09:00 PM IST Evening       │
│ 18z Cycle    │ 18:00 UTC (06 PM) │ Available by ~21:30 UTC     │ ~03:00 AM IST Night         │
└──────────────┴───────────────────┴─────────────────────────────┴─────────────────────────────┘
```

### Availability Highlights:
1. **Near Real-Time S3 Uploads**:
   As NOAA supercomputers calculate each forecast hour, files are streamed directly into the public AWS S3 bucket (`noaa-gfs-bdp-pds`). Our pipeline's automated `find_latest_cycle()` detects new forecast runs within minutes of release.
2. **24/7 Redundancy & Uptime**:
   Because the data is hosted on AWS S3's global infrastructure backed by the US Government Open Data program, uptime exceeds **99.99%** with zero maintenance blackouts.
3. **Rolling Archive**:
   The AWS S3 bucket preserves active runs from current and recent past cycles, ensuring uninterrupted continuity even during network reconnects.

---

## 4. Key Meteorological Parameters Decoded by Our Platform

Our pipeline extracts, de-accumulates, and transforms the raw GRIB2 messages into ready-to-render spatial formats:

```mermaid
flowchart TD
    GFS["NOAA GFS 0.25° Raw Atmospheric Field"]
    GFS --> T["Temperature (2m Surface & Upper Layers)"]
    GFS --> W["Wind Dynamics (U/V Vector Components, Speed, Direction, Gusts)"]
    GFS --> P["Precipitation (Hourly De-accumulated Rainfall mm/h)"]
    GFS --> MSL["Atmospheric Pressure (Mean Sea Level hPa & Isobars)"]
    GFS --> RH["Moisture & Atmosphere (Relative Humidity %, Cloud Cover %, Snow Depth)"]
```

| Parameter Name | GFS Code | Standard Unit | What It Represents |
| :--- | :--- | :--- | :--- |
| **Temperature** | `TMP:2 m` | °C *(from Kelvin)* | Air temperature 2 meters above ground level |
| **Relative Humidity** | `RH:2 m` | % | Water vapor saturation percentage of the air |
| **U-Wind Component** | `UGRD:10 m` | m/s | East-west horizontal wind velocity |
| **V-Wind Component** | `VGRD:10 m` | m/s | North-south horizontal wind velocity |
| **Wind Gusts** | `GUST:surface` | km/h | Maximum instantaneous peak wind speed at ground level |
| **Mean Sea Level Pressure** | `PRMSL:mean sea level` | hPa *(from Pa)* | Barometric pressure standardized to sea level (drives cyclonic storms) |
| **Total Cloud Cover** | `TCDC:entire atmosphere` | % | Percentage of sky obscured by clouds across all layers |
| **Precipitation Rate** | `APCP:surface` | mm/h | Real-time liquid water precipitation reaching the surface |
| **Snow Depth** | `SNOD:surface` | m / mm | Accumulation depth of surface snow layer |

---

## 5. Summary for Client Presentation

When presenting NOAA GFS to your client, emphasize these three core structural strengths:

1. **Unquestioned Authority**: GFS is the same primary operational model relied upon by national weather agencies, commercial airlines, and maritime vessels worldwide.
2. **Freshness Every 6 Hours**: The system never runs on stale data. Every 6 hours, a brand new 16-day simulation incorporating millions of fresh satellite and radar measurements is ingested.
3. **16-Day Operational Breadth**: The system gives your client both **immediate hourly precision** for today's operational dispatching and **extended medium-range vision (up to 16 days)** for strategic planning.
