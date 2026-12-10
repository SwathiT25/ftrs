# Night-Light Pipelines (Detailed End-to-End Walkthrough & Comparison)

This document details **every step, file, product, and processing stage** in both:
1. **GeoInt · Fortress Night-Light (`geoint_snsf`)** — traced with a real live night on disk (**`2026-11-19`**).
2. **Standalone JPSS Night-Light (`NightLight_JPSS_Live`)** — traced through `nightlight_pipeline/`, `scripts/process_new_data.py`, `change_pixel/`, and `economic_boom/`.
3. **Full Side-by-Side Comparison** of both pipelines.

---

## Part 1 — GeoInt · Fortress Night-Light Pipeline (`geoint_snsf`)

### 1.1 Example Night on Disk: `2026-11-19`

- **Location:** `GEOINT_NIGHTLIGHT_HOST_PATH/nights/2026/2026-11-19/`
- **Night Window (IST):** Evening **2026-11-19 (~18:00 IST)** through pre-dawn **2026-11-20 (~06:00 IST)** (`night_window_utc`).
- **Satellites:** **NOAA-20** (`VJ1*`) and **NOAA-21** (`VJ2*`).
- **Total Size on Disk:** **`2.8 GB`** across **6 orbital passes** and **64 NetCDF (`.nc`) files**.

#### Observed Pass Folders (`nights/2026/2026-11-19/passes/`)

| Pass Folder | Satellite | Files | Size |
|---|---|---:|---:|
| `pass_01_2026-11-19_2342IST_noaa21` | NOAA-21 | 12 `.nc` | `464M` |
| `pass_01_2026-11-20_0042IST_noaa20` | NOAA-20 | 12 `.nc` | `454M` |
| `pass_02_2026-11-20_0124IST_noaa21` | NOAA-21 | 12 `.nc` | `453M` |
| `pass_02_2026-11-20_0224IST_noaa20` | NOAA-20 | 12 `.nc` | `440M` |
| `pass_03_2026-11-20_0306IST_noaa21` | NOAA-21 | 12 `.nc` | `448M` |
| `pass_03_2026-11-20_0406IST_noaa20` | NOAA-20 | 4 `.nc` | `155M` |

*(Each full 12-file pass holds 3 consecutive 6-minute granules × 4 products per granule; `pass_03` of NOAA-20 holds 1 granule = 4 files.)*

#### Products Downloaded per Granule (`laads.py` → `ALL_PRODUCTS`)

| Local Suffix | NOAA-20 Product | NOAA-21 Product | Contents | Typical File Size |
|---|---|---|---|---:|
| `*_dnb.nc` | `VJ102DNB` | `VJ202DNB` | VIIRS Day/Night Band L1B radiance (`DNB_observations`) + quality flags (`DNB_quality_flags`) | `~41–43 MB` |
| `*_geo.nc` | `VJ103DNB` | `VJ203DNB` | Geolocation (`latitude`, `longitude`, solar/lunar zenith, sensor view zenith, lunar illumination) | `~56–71 MB` |
| `*_cloud.nc` | `CLDMSK_L2_VIIRS_NOAA20` | `CLDMSK_L2_VIIRS_NOAA21` | VIIRS L2 Cloud Mask (`0`=cloudy, `1`=probably cloudy, `2`=probably clear, `3`=confident clear) | `~46–61 MB` |
| `*_fire.nc` | `VJ114IMG` | `VJ214IMG` | VIIRS 375 m Active Fire detections (used to exclude flares/fires) | `~0.8–2.4 MB` |

*(Optional `img` (`VJ102IMG`/`VJ103IMG`), `mod` (`VJ102MOD`/`VJ103MOD`), and Black Marble composites (`VJ146A3`, `VJ146A4`) are also supported.)*

---

### 1.2 Stage 1 — Download & Pass Grouping (`geoint-ingest` / `laads.py`)

Source: `services/ingestion_service/src/ingestion_service/infrastructure/nightlight/laads.py`

1. **Authentication:**
   - **Primary:** NASA Earthdata Bearer Token (`NASA_TOKEN`) querying CMR + NRT fallback (`PrimaryTokenSource`).
   - **Secondary Fallback:** `EARTHDATA_USERNAME` + `EARTHDATA_PASSWORD` via `earthaccess` (`EarthaccessSource`).
2. **Search & Geometry Filter:** Queries granules overlapping the AOI inside `night_window_utc(night)`.
3. **Screened vs All-Data Mode:**
   - **Screened Mode:** Filters by `aoi_overlap >= 0.02`, `sun_alt <= -18.0°`, `moon_index <= 0.60`, probes up to `14` cloud masks (`clear_fraction >= 0.15`), ranks by `score = overlap × clear × (1 - 0.7·moon) × (0.6 + 0.4·cos(vza))`, keeps top `10` per satellite/night + fire granules.
   - **All-Data Mode:** Downloads every granule intersecting the AOI inside the night window.
4. **Pass Grouping (`assign_pass_groups`):** Groups granules separated by `< PASS_GAP_MINUTES` into `pass_NN_<date>_<HHMM>IST_<sat>/` folders and updates `manifest.csv` + `candidates_log.csv`.

---

### 1.3 Stage 2 — Raw Granules → Nightly GeoTIFF (`process.py`)

Source: `services/ingestion_service/src/ingestion_service/infrastructure/nightlight/process.py`

1. **Decode & Unit-Normalize (`read_dnb_swath`):**
   - Reads `scale_factor`, `add_offset`, `_FillValue`, `valid_min`, `valid_max`, and `units` from each `*_dnb.nc`.
   - Converts units via `unit_factor()` to **`nW/cm²/sr`** (`nW` checked before `W/cm²/sr` to avoid `1e9` mis-scaling).
   - Aligns swath row counts (`_align_rows`) if NOAA-21 DNB/GEO differ by one 16-line scan.
2. **Per-Pixel Quality Gates (Strict Order):**
   1. **Domain & Valid Range:** Inside `-15°..75° N`, `25°..180° E`, finite, within `[valid_min, valid_max]`, and passes `QF_STRICT` quality flags.
   2. **HEP / Cosmic-Ray Spike Removal (`hep_cosmic_ray_mask`):** Masks scan-line spikes where `SHI > 0.995` and radiance `> 1000 nW/cm²/sr`.
   3. **Solar Zenith (`SZA_MIN = 108.0°`):** Sun at least 18° below horizon.
   4. **Lunar Gate:** Moon below horizon (`LUNAR_ZENITH_MIN = 90.0°`) or lunar illumination `<= 8%` (`LUNAR_ILLUM_MAX = 0.08`).
   5. **View Angle (`VZA_MAX = 60.0°`):** Removes extreme swath-edge distortion.
   6. **Cloud Mask (`CLOUD_MODE = "standard"`):** Keeps cloud mask `2` (probably clear) or `3` (confident clear), plus a **1-pixel buffer** (`CLOUD_BUFFER = 1`) around clouds.
   7. **Active Fire Exclusion (`EXCLUDE_FIRE = True`):** Masks pixels within `0.01°` (~1.1 km) of any `*_fire.nc` detection.
3. **Gridding (`Grid.accumulate`):** Accumulates surviving pixels onto a `1/240°` (**15 arc-second**, `EPSG:4326`) grid and writes a `float32` (`NaN` = nodata), `deflate`-compressed, `512×512` tiled GeoTIFF.

#### Stage 2 Outputs for `2026-11-19` (Observed)

- `nights/2026/2026-11-19/noaa20_2026-11-19_radiance.tif` (`207,888,957` bytes)
  - `noaa20_2026-11-19_qa.json`: `40` granules processed, `42,769,597` surviving clean pixels, mean radiance `0.7849 nW/cm²/sr`.
- `nights/2026/2026-11-19/noaa21_2026-11-19_radiance.tif` (`211,699,247` bytes)
  - `noaa21_2026-11-19_qa.json`: `37` granules processed, `45,073,743` surviving clean pixels, mean radiance `0.7398 nW/cm²/sr`.
- `catalogue.csv`: Appends both rows with paths to the `.tif` and `_qa.json`.

---

### 1.4 Stage 3 — Serving, Analytics & UI (`geoint-backend-nl`)

Source: `services/satellite_imagery_service/geoint/src/geoint/modules/nightlight/`

1. **Database Registration (`infrastructure/db.py` → `nightlight.duckdb`):**
   - Registers nights (`nightlight_nights`), region/border stats (`nightlight_place_stats`), alerts (`monitoring_nightlight_events`), region grants (`nightlight_user_regions`), and manual trends (`nightlight_manual_trends`).
2. **COG & Intensity Layers (`application/raster.py`, `intensity.py`, `filters.py`):**
   - Builds/caches Web-Mercator COGs (`*_cog.tif`) and PNG layers: **Night light (radiance)**, **Bright picture** (JPSS orange-to-cream `2–100 nW`), and **Low / Average / High intensity tiers** with optional **3×3 median filter** and **valid-pixel neighbor threshold** (`min_neighbors`).
3. **Trend Analysis (`trend_analysis/`):** Time-series radiance charts per region, live-drawn AOI, or single pixel, with manual trend override support.
4. **Temporal RGB Composite (`application/rgb.py`, `rgb_export.py`):**
   - Default for `T = 2026-11-19`: **Blue = `T-2` (`2026-11-17`)**, **Green = `T-1` (`2026-11-18`)**, **Red = `T` (`2026-11-19`)**, each manually overridable, with Gaussian smoothing slider (`0–3` cells), 4-band GeoTIFF + 3-band log10 stack + contact sheet export.
5. **Maritime & Boat Detection (`application/maritime.py`):**
   - Applies **ground vs water body mask** (`water_mask_png` using South Asia EEZ + land polygons), detects bright offshore lights above user threshold (`nW/cm²/sr`), and matches against offshore platforms (`nightlight_offshore_rigs.geojson`) and AIS tracks.

---

## Part 2 — Standalone JPSS Night-Light Pipeline (`NightLight_JPSS_Live`)

Source studied: `/data/keerthana/Kavin/NightLight_JPSS_Live`

### 2.1 Stage 1 — Download (`nightlight_pipeline/download.py` & `pipeline.py`)

- **Trigger:** Daily auto-pipeline at `06:00 IST` (`src/jpss_live/auto_pipeline.py`), retrying every 3 h when NASA lags, or manual CLI (`python pipeline.py --start ... --end ... --all-data --products dnb,cld,img,mod --satellites NOAA20,NOAA21`).
- **Auth:** `earthaccess` (username/password from env or `~/.netrc`).
- **Night Window:** `19:00 IST (D) → 05:30 IST (D+1)` (`13:30 UTC → 00:00 UTC`).
- **AOI:** India bounding box (`W 67.5, S 5.5, E 98.5, N 38.0`).
- **Output Layout (by product folder, not pass):**
  ```
  Night_Light_data/raw/
  ├── dnb/<SAT>/<YYYY-MM-DD>/       VJ102DNB / VJ202DNB
  ├── geo/<SAT>/<YYYY-MM-DD>/       VJ103DNB / VJ203DNB
  ├── cloud/<SAT>/<YYYY-MM-DD>/     CLDMSK_L2_VIIRS_NOAA20 / NOAA21
  ├── img/<SAT>/<YYYY-MM-DD>/       VJ102IMG / VJ202IMG
  ├── img_geo/<SAT>/<YYYY-MM-DD>/   VJ103IMG / VJ203IMG
  ├── mod/<SAT>/<YYYY-MM-DD>/       VJ102MOD / VJ202MOD
  ├── mod_geo/<SAT>/<YYYY-MM-DD>/   VJ103MOD / VJ203MOD
  ├── manifest.csv
  └── candidates_log.csv
  ```
- *(Without `--all-data`, `download.py` runs in selective/scored mode, max 10 granules per satellite/night.)*

### 2.2 Stage 2A — 13-Bit QC & Anomaly Preprocessor (`nightlight_pipeline/preprocess.py`)

- **13-Bit Per-Pixel Quality Mask (`FLAG` bits `1..4096`):**
  - `1` invalid radiance, `2` bad DNB QF, `4` solar zenith `< 108°`, `8` view zenith `> 60°`, `16` cloud/uncertain (`0,1,2`), `32` cloud unmatched (>2 km KD-tree), `64` bright moon (`> 0.15`), `128` moon metadata unknown, `256` below domain noise floor (separate ocean vs land `median + 3·MAD` floors), `512` invalid geo, `1024` outside region, `2048` cloud-adjacent (~750 m), `4096` HEP/cosmic ray (`SHI > 0.995` and `r > 1000 nW`).
- **Native-Swath Spike Detection:** Computes **SHI** and **Sharpness Index (SI)** (`3×3` core vs `5×5` outer ring) before regridding.
- **Outputs (`out/nightly/<night>/`):**
  - `rad_persistent.tif`, `qa_persistent.tif`, `rad_anomaly_max.tif`, `boat_spike.tif`, `qa_anomaly.tif`, `quicklook_rgba.tif`, `meta.json`, `out/qc_summary.csv`.

### 2.3 Stage 2B — Full-Asia Gridding & Web PNGs (`scripts/process_new_data.py`)

6-step batch script driven by `config/config.yaml`:
1. **Step 1 — Rescan Raw Archive:** `viirs_india.manifest.scan_raw_archive(cfg)` → backs up and rewrites `data/manifest.csv`.
2. **Step 2 — Choose Nights:** Selects dates where `cloud masks >= 50%` of granules (unless `--allow-no-cloud`).
3. **Step 3 — Preprocessing + Gridding:** `viirs_india.process_full_asia.run_asia_pipeline(dates)` → writes `outputs/nightly/YYYY/MM/vnl_noaa20|noaa21_<YYYYMMDD>_radiance.tif` (`25–180° E, 15° S–75° N`, 15 arc-second) + `qa_*.json`.
4. **Step 4 — Bright Night-Light PNGs:** `jpss_live.dnb_render.render_dnb_png` → `outputs/pngs_bright/<date>.png` (orange `255,140,30` → cream `255,250,225`, log stretch `2–100 nW`, top-3 mean per `6×6` block).
5. **Step 5 — Cloud & Quality Masks:** `build_filter_masks.py` → `outputs/pngs_masks/cloud/` & `outputs/pngs_masks/quality/`.
6. **Step 6 — Half-Resolution Web Images:** `make_web_pngs.py` downsamples bright & mask PNGs for the UI.

### 2.4 Stage 3 — Standalone Analytical Modules (`NightLight_JPSS_Live`)

- **Pattern Engine (`scripts/run_pattern_engine_all.py`, PE1–PE9):** Hotspots, footprints, patch metrics, spatial stats, confidence.
- **Pixel Change Engine (`change_pixel/01..12`):** `01_grid` → `02_quality` → `03_masks` → `04_normalize` → `05_baseline` → `06_score` → `07_confirm` → `08_cluster` → `09_outputs` → `10_alerts` → `11_tiles` → `12_validate`.
- **Economic Boom Engine (`economic_boom/00..06`):** `00_boundaries` → `01_preprocess` → `02_trend` → `03_classify_aggregate` → `04_figures` → `05_web_tiles` → `06_validate`.
- **Maritime (`src/jpss_live/maritime.py`, `collect_ais_track.py`, `make_ais_gif.py`):** Global Fishing Watch v3 vessel search, AISStream live websocket, World EEZ v12, WDPA protected areas, AIS GIFs.
- **Extra Scripts:** `build_rgb_composites.py` (fixed box, unsmoothed, M15 cloud mask), `dnb_spike_change.py`, `build_smooth_dnb_overlays.py`, `build_cloud_classes.py`, `build_light_candidates.py`, `prerender_region_raw.py`.

---

## Part 3 — Detailed Side-by-Side Comparison

| Dimension | `NightLight_JPSS_Live` (Standalone) | `geoint_snsf` (GeoInt · Fortress Night-Light) |
|---|---|---|
| **Architecture & Auth** | Standalone FastAPI/UI (`run_ui_local.sh`), no multi-tenant RBAC/SNSF SSO | Multi-container (`geoint-frontend`, `geoint-backend-mrs`, `geoint-backend-nl`, `geoint-ingest`, `phoenix`); full SNSF SSO, RBAC, region/group grants, audit trail |
| **NASA Download Auth** | `earthaccess` username/password (`~/.netrc` or env) | Primary `NASA_TOKEN` Bearer (CMR + NRT fallback) + `earthaccess` secondary fallback, managed via **Data Hub** UI |
| **Raw Disk Organization** | Split by product (`raw/<prod>/<SAT>/<date>/`) | Unified per-night & per-pass (`nights/<YYYY>/<date>/passes/pass_NN_<date>_<HHMM>IST_<sat>/`) |
| **Nightly GeoTIFF Path** | `outputs/nightly/YYYY/MM/vnl_<sat>_<YYYYMMDD>_radiance.tif` | `nights/<YYYY>/<date>/<sat>_<date>_radiance.tif` + `<sat>_<date>_qa.json` + `catalogue.csv` |
| **Stage 2 QC & Gridding** | Two variants: `preprocess.py` (13-bit mask + `rad_persistent`/`boat_spike`) and `process_full_asia.py` (15 arc-sec Asia grid) | Ported `process_full_asia.py` logic into `process.py` (`15 arc-sec`, SZA `>=108°`, moon `<=8%`, VZA `<=60°`, cloud `2/3 + 1px` buffer, fire `~1.1 km`, HEP spike filter, `nW` unit-fix) |
| **Map & Intensity Layers** | `pngs_bright`, `overlays_smooth`, `cloud_classes`, `quality_layers`, `region_raw` | Web-Mercator COGs + **Night light (radiance)**, **Bright picture (JPSS look)**, **Low/Avg/High tiers** with **3×3 median filter** & **valid-pixel neighbor threshold** |
| **Pass-Level Timeline** | Daily chips | Date timeline **plus** per-night pass selector (`NOAA-20` + `NOAA-21` passes with IST timestamps) |
| **Trend Analysis** | Site metrics + Mann-Kendall/Theil-Sen/STL + `economic_boom` | Per-region, **live-drawn AOI**, and **single-pixel** time-series + **manual trend adjustments** (`nightlight_manual_trends`) |
| **RGB Composite** | Fixed region box, unsmoothed, uses raw M15 cloud mask | Any region, **live-drawn AOI**, or pixel; **default `B=T-2, G=T-1, R=T`** (manually selectable); Gaussian smoothing slider (`0–3`); change-intensity heatmap, 4-band GeoTIFF + 3-band log10 stack |
| **Maritime / Boats** | EEZ, fishing bans, WDPA, GFW v3, live AISStream, `boat_spike.tif` | **Ground vs water body mask** (`water_mask_png`), offshore light detection above threshold, platform matching + AIS matching (no live GFW/AISStream key baked in) |
| **Not Yet in `geoint_snsf`** | Pattern Engine PE1–PE9, `change_pixel/01..12` clustering, `economic_boom/00..06`, Diwali festival module, VNF flare vs crop-burn split, GFW/AISStream live tracking, 12-day merged stable composite | Intentionally omitted or deferred until multi-month archive & external API keys are provisioned |
