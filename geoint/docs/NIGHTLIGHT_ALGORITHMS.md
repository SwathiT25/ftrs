# Night light: how the algorithms work

Every number, picture and alert in the night-light workspace comes from one of the algorithms below. Each section says **what goes in, what is done, what comes out, and where the code is**. The JPSS project (`NightLight_JPSS_Live`) is the origin of the rules; they run here on the nightly GeoTIFFs (VIIRS day/night band, NOAA-20 and NOAA-21, radiance in nW/cm²/sr).

Code lives in `services/satellite_imagery_service/geoint/src/geoint/modules/nightlight/` (the engine) and `.../fortress/src/fortress/modules/nightlight/` (the customer part: regions, alerts, routes).

## 0. Ground rules used everywhere

| Rule | Value | Why |
|---|---|---|
| A night | the brighter of the two satellites in each cell | a gap in one pass is filled by the other |
| "No light seen" floor | 0.5 nW/cm²/sr (`VALID_MIN`) | below this is sensor noise, not a measurement of darkness |
| Brightness classes | Low < 5, Average 5–30, High ≥ 30 (`LOW_MAX`, `AVERAGE_MAX`) | the classes the JPSS project publishes |
| A night with no accepted light | reported as a **gap**, never as darkness | cloud, moon or viewing angle removed every cell |
| Files | the nightly GeoTIFF tree is read-only; results are cached on disk by night, satellite, version and settings | a re-delivered night is measured again, an unchanged one never is |

Times shown to people are IST (UTC+5:30), dates are `dd-mm-yy`; layer names read `NL dd-mm-yy HH:mm` (the night, and the time it was delivered).

## 1. Intensity: how the night looks (`application/intensity.py`)

* **Input:** the night's GeoTIFF.
* **Statistics:** read every 6th cell each way (a 36th of the grid, block by block, never the whole 21600 × 37200 grid), keep cells ≥ 0.5, count Low / Average / High, mean, median, 90th percentile, maximum.
* **Class pictures:** reproject to Web Mercator with *maximum* resampling (a small light is never averaged away), colour only the cells of one class.
* **Pseudo-colour picture (`application/styled.py`):** the same raster drawn with any colour ramp, any value range, and a linear / log / square-root stretch (`t = (v − min) / (max − min)`, log and sqrt applied before the ramp), optionally reversed. The default look is the JPSS one: log stretch 1–100 nW, orange to white. This is what the layer's Symbology tab drives.

## 2. Border monitoring: light in a corridor along a border (`application/corridor.py`, `application/clip.py`)

Border monitoring answers: *how much light is there within X km of a border, on each side, tonight, and where is it?*

1. **Which border.** The same border atlas the satellite Border scan uses: a whole border (a country), the part inside chosen states, or the stretch between two clicked points (each point is moved to the nearest border line; both must be on one continuous piece). Output: one border **line** per country.
2. **Exact distance, no tiles.** The person types the distance for each side in km (1, 0.5, 2.5 …). For every border line:
   * the line is projected to an azimuthal-equidistant projection centred on it (metres are metres, not degrees);
   * it is buffered by `india_km` and `foreign_km` (round ends, 16 segments per quarter);
   * the buffer is cut at the **India outline**: the part *inside* India is the India side, the part *outside* is the other side. A side set to 0 km is left out. Limit 500 km.
   * areas (km²) are measured in the same projection (error well under 1 %).
3. **Light in the corridor.** The night's GeoTIFF is read once over the corridor's bounding box. Each side is rasterised onto the cell grid (a cell counts when its **centre** is inside the side). For each side and for the union: lit cells (≥ 0.5), mean, peak, sum, Low / Average / High counts, cell count.
4. **The picture.** Only the lit cells of the corridor are drawn (everything else is transparent) in the JPSS area look; it is added to the Layers list as "Border light". Answers and pictures are cached by night, satellite, version and the request.
* **Resolution note:** a night-light cell is about 0.46 km. A side narrower than one cell can hold no cell centre and then reports 0 cells; widen it or read the box between two points.
* **Not used any more:** the map-tile corridor (zoom-15 tiles, 1.1 km steps) that the satellite Border scan still uses for scanning. Night light no longer follows tiles.

## 3. Regions: light inside a polygon (`application/clip.py`, `application/__init__.py`)

* A region is a preset (the 20 JPSS regions) or an area someone drew. Night light has its **own** regions and never uses satellite places.
* **Zonal statistics** (`aoi_stats`): cells whose centre is inside the polygon → lit cells, mean, median, peak, sum, class counts, and **observed %** = the share of the polygon's cells that carried usable light that night.
* **Series:** one statistics row per night is stored (table `nightlight_place_stats`), so a region's history is a database read, not a recomputation.

## 4. Trend and alerts: outages and surges (`anomaly_detection`, `application/__init__.py::judge`, Fortress `domain/rules.py`)

For a **watched** region and a night:

1. **Trusted night?** `observed % ≥ min_observed_percent` (default 50). Otherwise there is **no verdict** and never an alert (cloud, moon).
2. **Normal (baseline).** The *median* of the region's mean radiance over the earlier trusted nights in the last `baseline_days` (14). Fewer than `min_baseline_nights` (3) earlier nights → no normal yet → no verdict. A normal under `min_baseline_radiance` (1.0) is too dim for a percentage to mean anything.
3. **Change.** `change % = 100 × (mean − normal) / normal`.
4. **Alert.** `change ≤ −drop_percent` (40) → **outage**; `change ≥ +surge_percent` (100) → **surge**. 0 turns a rule off. Only nights within `alert_recent_days` (3) alert: a back-fill or a late delivery is stored but stays quiet.
5. **Delivery.** In-app (the bell, scoped to the night-light workspace) and, per person, e-mail to people who verified their address with a 6-digit code (unrestricted users only; one mail per person).

All thresholds are editable in Administration → Night-light operations; every value is range-checked and an invalid patch saves nothing.

## 5. New and old lights (`application/spikes.py`)

A port of the JPSS `dnb_spike_change.py`: compare two nights over a region.

* **Threshold:** `max(3 nW, median of all lit cells of both nights + 6 × 1.4826 × MAD)`.
* **Peaks:** a cell equal to the maximum of its 5 × 5 neighbourhood and ≥ threshold (a flat top counts once); the 5 strongest per night.
* **Matching:** strongest *after* peak first, to the nearest unmatched *before* peak within 2 cells.
* **Statuses:** `MAIN_SPIKE` (the strongest before-peak persists), `SPIKE`, `NEW_SPIKE`, `LOST_SPIKE`, `NOT_COMPARED` (too little observed), `NEW_HIGH` (both nights observed, after ≥ threshold, up by ≥ 10 nW **and** at least doubled).
* **Changed area (km²)** over cells both nights observed: *new* (< 1 → ≥ 3 nW), *lost* (≥ 3 → < 1), *brightening* (both lit, ×1.5), *dimming* (both lit, ÷1.5), stable.
* **Pair choice:** when no pair is given, the two nights seen together over the most area, at least 3 days apart.

## 6. RGB composite and change intensity (`application/rgb.py`)

Three nights of a region in one picture. Earliest night → red, middle → green, latest → blue. Each night: brighter of the two satellites, cells under 0.5 are no data, `log10`; **one** stretch (2nd to 99.5th percentile of all three nights together) for every channel, so equal light on all three nights is grey/white and no light is black. Reading: white/grey no change · red bright only on the earliest night · blue only on the latest · yellow bright then dark · cyan dark then bright · green/magenta a change on the middle night only. The *change intensity* view is the per-cell standard deviation of the three log values, drawn with a heat ramp capped at its 99th percentile. Usable nights have ≥ 40 % of cells seen; sliding triplets over the newest 12 usable nights are offered.

## 7. Maritime: lights at sea (`application/maritime.py`)

* The night over the Indian Ocean (45°E–105°E, 5°S–30°N) is thinned to the brightest cell of every 6 × 6 block (~2.7 km); blocks at or above the threshold are kept.
* Blocks inside a sea zone (EEZ) are classed: **platform** (within 3 km of an offshore platform) → else **unknown** (no AIS recorded that day) → else **ais** (a recorded ship within 10 km) → else **no_ais** (a bright light with nobody reporting).
* Also: the EEZ summary and the seasonal fishing bans. Sea zones, platforms and AIS recordings are handed in; nothing is fetched.

## 8. Mosaic Timeline

One entry per night; the dock under the map is the same control the satellite Mosaic Timeline uses (play, step, speed, day / month / year). A night with no accepted light stays on the timeline as a gap. The chosen night moves every picture, the border corridor, the region light and the trend card together.

## 9. Not ported (needs data that does not exist here yet)

Growth / trend regression and inter-calibration (need multi-month history), the pattern engine, candidate / QA / cloud-mask building from raw granules, the MPA table, and the NASA download/pipeline/retention stage. They are listed in `NIGHTLIGHT_WORKSPACE_PLAN.md` §9.
