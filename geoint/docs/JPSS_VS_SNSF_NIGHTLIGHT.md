# JPSS night-light app vs. SNSF night light (2026-11-25)

Source studied: `/data/keerthana/Kavin/NightLight_JPSS_Live` (the standalone JPSS VIIRS app). Mine: the night-light workspace in `geoint_snsf` (engine `geoint/modules/nightlight`, add-on `fortress/modules/nightlight`, feed `ingestion_service/workers/nightlight.py`, UI `frontend/fortress/src/nightlight`).

## 1. Where the JPSS app gets its data

| Source | What | Used for |
|---|---|---|
| NASA CMR (search) + LAADS DAAC (download), token in env `LAADS_TOKEN` | per satellite (NOAA-20 `VJ1xx`, NOAA-21 `VJ2xx`): DNB radiance `VJ102DNB`/`VJ202DNB` (+`_NRT`), DNB geolocation `VJ103DNB`/`VJ203DNB`, cloud mask `CLDMSK_L2_VIIRS_NOAA20/21`, VNF fire `VJ114IMG`/`VJ214IMG`, I-band `VJ102IMG`/`VJ103IMG`, M-band `VJ102MOD`/`VJ103MOD` | the nightly radiance grids; cloud / fire masks; M15 brightness temperature for the RGB composite's cloud mask |
| OSM Overpass, geoBoundaries (IND ADM2), ESA WorldCover 2021, GHSL, Natural Earth ports | planning and area-of-interest helpers | choosing what to download |
| Global Fishing Watch v3 (vessel search), AISStream websocket | vessel identity, live AIS | maritime: lit-vs-AIS |
| Local files: World EEZ v12, WDPA (IND/PAK/CHN), offshore rigs | EEZ, protected areas, platforms | maritime classes |
| Schedule | auto pipeline 06:00 IST (off by default), retries every 3 h when NASA has nothing; 20-day retention with keep / delete decisions | operations |

**Security finding:** `src/jpss_live/maritime.py` has a Global Fishing Watch token written in as the default of `GFW_API_TOKEN`. Rotate it and never copy it. Mine reads no token and downloads nothing from NASA (the ingestion service only catalogues the volume).

## 2. What mine has already

Nightly radiance as a real raster (whole 25-180 E, 15 S-75 N coverage, globe-capable), Low / Average / High tier pictures, cloud and quality masks, 20 JPSS regions + areas people draw (add by coordinates, Excel in and out, edit, history), per-region trend and alerts (outage / surge), spikes (new / lost lights), border-corridor light, RGB composite, maritime (lit-vs-AIS, EEZ, fishing bans), timeline with passes per night, per-role access, alert e-mails.

## 3. Missing in mine (JPSS has it)

| Feature | Notes |
|---|---|
| Downloading from NASA, the pipeline stages, retention | needs your go (credits, disk); acquire stage says so |
| Observation filters (solar > 108 deg, moon rule, view < 60 deg, cloud buffer, fire buffer) | live in the JPSS preprocessing; mine trusts the delivered nightly GeoTIFF and its QA json |
| Cross-satellite intercalibration (NOAA-20 vs NOAA-21), merged 12-day layer, monthly / annual growth | needs more months of data |
| Stable-light composites (mean / median / std / CV / cf_cvg, EOG-style cleaning, festival nights excluded) | `outputs/composites/*.tif` exist but are not shown |
| Pattern engine PE1-PE9 (hotspots, footprints, patch metrics, spatial stats, confidence) | not ported |
| Analytics: Mann-Kendall / Theil-Sen / STL trends, urban growth (lit area, SOL, compactness), outage recovery curve, flares, electrification | the JPSS app's own endpoints for these are partly demo data; trend / outage / surge are in mine |
| Festival analysis (Diwali city-core change) | not ported |
| VNF fire (375 m) and flare vs crop-burn split | not ported |
| Boat detection (VBD): MAD spikes over water, no-AIS candidates | mine has lit-vs-AIS only |
| Light candidates (unverified bright observations by QA status) | not ported |
| Live AIS and the AIS GIF | needs an AIS key |
| Border light across the 7 neighbours as a table | mine draws the corridor per border |
| Data-hub UI: draw AOI / pick countries / dry run / progress stream | follows the NASA download |

## 4. Images it has that mine did not

| Image | How it is made | Status in mine |
|---|---|---|
| `pngs_bright`: orange (255,140,30) -> cream (255,250,225), log stretch 2-100 nW, mean of the top 3 pixels per 6x6 block so villages survive zooming out | `dnb_render.py` | **added now**: layer "Bright picture (JPSS look)" in Intensity |
| `overlays_smooth`: validity-weighted Gaussian (sigma 1 cell, min weight 0.05), linear 0-10 nW, black -> orange -> yellow | `build_smooth_dnb_overlays.py` | smoothing added to the RGB composite (below); not yet a radiance layer |
| Cloud classes (cloudy / probably cloudy / probably clear / clear / unknown / mixed) | `cloud_confidence.py` | mine has one cloud mask |
| Quality layers (cloud, bright moon, daylight, below noise floor) | `quality_layers.py` | mine has one quality mask |
| Raw DNB frames per region and night (`region_raw`) | `prerender_region_raw.py` | not ported |
| Spike comparison between two nights (`change/dnb_spikes.*`) | `dnb_spike_change.py` | ported (New and old lights) |
| RGB composites: sliding + random sets, change-intensity heat map, contact sheets, titled PNGs, 12-band QGIS stack | `build_rgb_composites.py` | **upgraded now** (below) |
| Stable lights GeoTIFFs | `composite.py` | not shown |

## 5. RGB composite: what mine does now (beyond the JPSS script)

- Three ways to pick nights: neighbouring (sliding), random (seeded, 8 sets, never a plain neighbour), or any three you choose (first = red, second = green, third = blue).
- Smoothing slider (0-3 cells; validity-weighted Gaussian, only over cells that had data, so no light is invented). The JPSS composite is unsmoothed, so cell-to-cell speckle shows as colour.
- Change-intensity heat map, coverage per night, one stretch for all nights (2nd-99.5th percentile of log10).
- Files: titled PNG (title, R/G/B nights, longitude / latitude ticks, colour legend, coverage, stretch, smoothing note), GeoTIFF of the picture (4 bands, QGIS), "nights stack" GeoTIFF (3 bands of log10 radiance, band 1 = first night), and a contact sheet of all sets.
- Works on any region (the 20 JPSS regions, anything drawn or added by coordinates), not one fixed Chennai-Bengaluru box. Up to 12 degrees wide.
- Not possible from the delivered GeoTIFFs: the JPSS script's own M15 cloud mask (it re-grids the raw granules); mine uses the delivered QA-filtered nights.

## 6. The NASA download (done 2026-11-25) and the methodology doc (`/data/keerthana/Kavin/UI_FEATURES_AND_METHODOLOGY.md`)

**Download pipeline = `nightlight_pipeline/download.py`, ported to `ingestion_service/workers/jpss_download.py`** with the same rules and numbers: IST night window 19:00-05:30; screened mode (area overlap >= 2%, sun <= -18 deg, moon index <= 0.60, view angle, cloud probe of the best 14, score = overlap x clear x (1 - 0.7 moon) x (0.6 + 0.4 cos vza), clear >= 0.15, up to 10 per satellite and night, plus the 375 m fire granules); all-data mode (every granule of dnb / cld / img / mod and the Black Marble monthly / yearly composites); `earthaccess` login and retry-with-re-login; manifest.csv and candidates_log.csv in the same columns. Off unless `INGEST_NIGHTLIGHT_ACQUIRE=on` + `EARTHDATA_USERNAME` / `EARTHDATA_PASSWORD` (compose passes them from `.env`); writes only under `INGEST_NIGHTLIGHT_DATA` (default `./data/nightlight-raw`). UI: Administration > Night-light operations > Data hub (mode, area box / point+radius / outline, night presets, satellites, products, Dry run, Download with a confirm, Stop, progress, Candidates and Manifest tables, Test login). Tested with a fake NASA (ingestion 122 tests); never run against NASA from here.

| Methodology doc item | Status |
|---|---|
| 4.1 Ingest: mode, AOI (box / centre+radius / outline), date presets, satellites, products, dry run, download, stop, progress, candidates, manifest, Test | done (countries multi-select and map drawing are not; paste an outline or a box) |
| 4.2 Pipeline stages 0-7 (raw -> nightly swath preprocessing -> intercalibration -> composites -> VNF -> VBD -> Diwali -> QA report) and Daily auto-ingest | stage 0 (download) done; stages 1-7 not ported (stage 1 is `nightlight_pipeline/preprocess.py`: 13-bit QC mask, 15 arc-second GeoTIFF) |
| 4.3 Storage 90-day retention (keep / delete per date) | not ported |
| 3 Intensity: 12-day merged composite, observation calendar with moon phase, raw DNB toggle, Latest jump | not ported (mine: nights, tiers, masks) |
| 2 Layers: basemap choice, layer counters, Show / Hide all | partly (Layers panel of the shell) |
| 1 Radiance telemetry HUD, Focus India | not ported |
| 5 Maritime: GFW search, WDPA table, live AIS | EEZ, bans, lit-vs-AIS done; GFW / WDPA / AIS need keys and data |
| 6 Change detection: 20 sites + radius, trend metrics, CSV / GeoJSON export, spike overlay | regions, trend, spikes done; the Intelligence Hub (INFO / AVERAGE / HIGH / BLACKOUT / FLOOD alert register, scatter, ranking) and the CSV / GeoJSON exports are not |
| Fonts and styling | Inter and JetBrains Mono were declared but never loaded (the browser fell back to system fonts); both are now bundled with the app. The palette already is the JPSS one (`theme.css`) |

## 7. Stage 2 (processing), night region access, and what changed on 2026-11-25 (late)

**Stage 2 = `viirs_india/preprocess` ported to `ingestion_service/workers/jpss_process.py`.** Raw granules on disk -> one night per satellite: decode from the file's own attributes; keep pixels that pass, in this order, inside the domain and a real value, solar zenith >= 108 deg, moon below the horizon or < 8% lit, view angle <= 60 deg, cloud mask 2 or 3 with a 1-pixel buffer, not within ~1 km of a fire; average per 1/240 degree cell (25-180 E, 15 S-75 N). Writes `nightly/YYYY/MM/vnl_<sat>_<date>_radiance.tif`, `qa/qa_<sat>_<date>.json` (`surviving_clean_pixels` = the accepted-cell count the app uses) and merges `nightly_catalogue.csv` (the original rewrote the whole file). Run from Data hub: "Process downloaded" (no NASA) or "Process after downloading". Tested on tiny synthetic netCDF granules (ingestion 134 tests). One deliberate deviation: the original's unit test `"w/cm^2/sr" in "nw/cm^2/sr"` would scale nW data by 1e9; the nW check comes first. VIIRS L1B is W/cm2/sr so real results are unchanged. NOT run on the real 15 / 16 / 22 / 23 Nov granules (none are on disk) and not compared pixel-for-pixel with the JPSS outputs. The ingest container now mounts the night-light folder read-write (it is the folder's only writer; it writes only when a run is told to process).

**Night region access.** Night light has its own region groups, its own grants and its own roles: `gis_user`, `nightlight_viewer`, `nightlight_manager` (permission `fortress_sicd.nightlight.manage`). A viewer sees the regions they were given (a group or single regions) plus areas they add; managers and administrators see all. Admin pages in the night workspace: Regions, Border map (full-page corridor explorer, measures a chosen night), Region groups. The user dialog's Regions tab edits night regions here (the satellite workspace still edits places). Tables in `nightlight.duckdb`: `nightlight_region_groups`, `nightlight_region_group_members`, `nightlight_user_regions` plus indexes on stats / events / nights.
