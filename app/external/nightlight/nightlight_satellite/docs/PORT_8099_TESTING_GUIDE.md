# NightLight JPSS Live — Port 8099 Functional Testing Guide

**Target URL:** `http://127.0.0.1:8099/` (or `http://10.10.180.241:8099/`)  
**Service:** `uvicorn` (`start_nightlight_pipeline_ui.sh` / `stop_nightlight_pipeline_ui.sh`)  
**UI Source:** `ui/index.html`, `ui/app.js`, `ui/pixel_change.js`, `ui/change_dashboard.js`, `ui/pipeline_health.js`

---

## 1. Preflight & Backend API Smoke Checks

### 1.1 Verify Service & Port
```bash
ss -tlnp | grep 8099
curl -s -o /dev/null -w "UI HTTP %{http_code}\n" http://127.0.0.1:8099/
```
- **Expected:** `uvicorn` listening on `0.0.0.0:8099` and `UI HTTP 200`.

### 1.2 Core API & Asset Endpoints
Run all checks below; every endpoint should return `200`:
```bash
for url in \
  "http://127.0.0.1:8099/api/v1/intensity/dates" \
  "http://127.0.0.1:8099/api/v1/intensity/data?date=2026-11-29" \
  "http://127.0.0.1:8099/api/v1/intensity/dnb/2026-11-29.png" \
  "http://127.0.0.1:8099/outputs/pngs_raw/2026-11-29.png" \
  "http://127.0.0.1:8099/outputs/pngs_masks/cloud/2026-11-29.png" \
  "http://127.0.0.1:8099/outputs/pngs_masks/quality/2026-11-29.png" \
  "http://127.0.0.1:8099/api/v1/change-detection" \
  "http://127.0.0.1:8099/outputs/change_pixel/region_alerts.json" \
  "http://127.0.0.1:8099/outputs/change_pixel/heat/Dompo_r20.json" \
  "http://127.0.0.1:8099/api/v1/retention/status" \
  "http://127.0.0.1:8099/api/v1/pipeline-health" \
  "http://127.0.0.1:8099/api/v1/auto-pipeline/status" \
  "http://127.0.0.1:8099/api/download/status" \
  "http://127.0.0.1:8099/assets/india_boundary_web.geojson"; do
  echo "$(curl -s -o /dev/null -w '%{http_code}' "$url") $url"
done
```

### 1.3 Pixel Timeline POST Check
```bash
curl -s -o /dev/null -w "POST pixel-timeline HTTP %{http_code}\n" \
  -X POST http://127.0.0.1:8099/api/v1/aoi/pixel-timeline \
  -H "Content-Type: application/json" \
  -d '{"lat":28.6139,"lon":77.2090}'
```

---

## 2. Global Shell, Topbar & Status Bar

| # | Test Case | Steps | Expected Result | Status |
| --- | --- | --- | --- | --- |
| 2.1 | **Initial Load** | Open `http://127.0.0.1:8099/` | Dark GIS workstation loads with no console errors; India boundary (`#f59e0b`) and DNB raster render on map. | [ ] |
| 2.2 | **Topbar Message Popover** | Click the **💬 Message** icon in the top-right | Opens **Storage Retention & Lifecycle** popover; shows pending 90-day retention alert (if `pending_count > 0`) with `Delete from NAS`, `Keep in NAS`, `Review All`, `Open Data Hub`, and `Dismiss`. | [ ] |
| 2.3 | **Topbar Alerts Bell** | Click the **🔔 Bell** icon in the top-right | Opens **System Alerts** popover; clicking outside or `Close` dismisses it. | [ ] |
| 2.4 | **Panel Collapse / Close** | Click `◂` or `✕` in the sidebar header | Left panel collapses to give full map width; clicking any left-rail tab reopens it. | [ ] |
| 2.5 | **Footer Diagnostics** | Click **Diagnostics** (`0`) in bottom-left | Opens **System & Map Diagnostics** modal showing `Map Engine`, `Basemap`, `Zoom / Sites`, `Pipeline Health`, and `Runtime Events & Errors` with working `Copy` and `Clear`. | [ ] |
| 2.6 | **Footer Timeline Pill** | Click `⏱ <date> · NOAA-21 ▾` in bottom-center | Toggles visibility of the bottom timeline dock (`▴` / `▾`). | [ ] |
| 2.7 | **Live Coords & Zoom** | Pan and zoom the map | Bottom-right `Lat`, `Lon`, and `Zoom` values update continuously. | [ ] |

---

## 3. Map Controls, Search & Context Menu

| # | Test Case | Steps | Expected Result | Status |
| --- | --- | --- | --- | --- |
| 3.1 | **Zoom & North Reset** | Click `+`, `−`, and `▲` on top-right tool column | Map zooms in, zooms out, and resets bearing/pitch. | [ ] |
| 3.2 | **3D Globe Toggle** | Click the **Globe** icon | Switches between Mercator and 3D Globe projection cleanly. | [ ] |
| 3.3 | **Basemap Picker Modal** | Click the **Map** icon on top-right or in `BASEMAPS` header | Opens **Change basemap** modal; switching between `OSM Dark`, `OSM Light`, `ESRI Satellite`, or a custom tile URL updates the map. | [ ] |
| 3.4 | **Place Search** | Click the **🔍 Search** icon, type a city/place (e.g. `Delhi`), select a result, then clear | Flies to location and drops a marker; clearing removes the marker and restores view. | [ ] |
| 3.5 | **Right-Click Context Menu** | Right-click anywhere on the map | Shows coordinates (`lat, lon`) and actions (Center, Zoom, Copy, Google Maps). | [ ] |

---

## 4. Tab 1 — Map Layers (`#layers`)

| # | Test Case | Steps | Expected Result | Status |
| --- | --- | --- | --- | --- |
| 4.1 | **Border Shapefile Toggle & Opacity** | Uncheck/check `Border shapefile (India)` and drag opacity slider | India boundary hides/shows and fades smoothly (`0.10`–`1.00`). | [ ] |
| 4.2 | **DNB Layer Toggle & Opacity** | Uncheck/check `DNB Layer` and drag opacity slider | DNB raster hides/shows and updates opacity. | [ ] |
| 4.3 | **Cloud Confidence Mask** | Check `Cloud Confidence Mask` and adjust opacity | Loads `/outputs/pngs_masks/cloud/<date>.png` over the map. | [ ] |
| 4.4 | **Observation Quality Mask** | Check `Observation Quality Mask` and adjust opacity | Loads `/outputs/pngs_masks/quality/<date>.png` over the map. | [ ] |
| 4.5 | **OSM Basemap Toggle & Opacity** | Uncheck/check `OSM Dark` and adjust opacity slider | Basemap tiles turn off/on and adjust opacity. | [ ] |
| 4.6 | **8-Icon Card Action Bar** | On any layer card, test: `^` Move up, `v` Move down, `🔍+` Zoom to layer, `Sliders` Properties (rename/opacity), `Pointer` Identify, `•••` More menu, `i` Metadata JSON (`Copy JSON`), `🗑` Remove | All 8 actions execute without errors; `up`/`down` buttons disable at top/bottom bounds. | [ ] |

---

## 5. Tab 2 — Intensity & Radiance (`#intensity`)

| # | Test Case | Steps | Expected Result | Status |
| --- | --- | --- | --- | --- |
| 5.1 | **Date Stepper & Latest** | Click `<`, `>`, and `Latest` | Steps through available nights; `Latest` jumps to the most recent date. | [ ] |
| 5.2 | **Observation Calendar** | Click the date pill (`CAL`) or `OBSERVATION CALENDAR` header, switch months, click a highlighted date | Calendar expands with Monday-first grid, `NOAA-20` / `NOAA-21` / `Both` dots, and `★` on latest; clicking a valid day updates the active night. | [ ] |
| 5.3 | **Satellite Pass Info Strip** | Inspect the info strip below the calendar | Displays selected date (`🛰 YYYY-MM-DD`), pass counts, IST time range, and granule counts for `NOAA-20` / `NOAA-21`. | [ ] |
| 5.4 | **Raw DNB Toggle** | Check `Raw DNB (unfiltered radiance)` | Hides filtered DNB and displays `/outputs/pngs_raw/<date>.png` on map; unchecking restores filtered DNB. | [ ] |
| 5.5 | **Calibrated Intensity Master & Tiers** | Toggle `Calibrated Intensity`, adjust opacity, toggle `Low (<5 nW)`, `Avg (5–30 nW)`, `High (≥30 nW)`, click `Show All Tiers` / `Hide All Tiers` | Cluster markers on map update visibility, opacity, and tier counts; clicking a cluster opens its radiance popup. | [ ] |

---

## 6. Tab 3 — Change Detection & Monitoring (`#change`)

| # | Test Case | Steps | Expected Result | Status |
| --- | --- | --- | --- | --- |
| 6.1 | **Preset Target & BBOX Radius** | Select `Dompo` (or `Paka`), switch radius between `5 km`, `10 km`, `20 km`, `50 km` via pills/slider/input | Map zooms to target, cyan BBOX resizes to match radius, and `Clear` resets the target. | [ ] |
| 6.2 | **Temporal Window & Submit** | Pick `All Available` / `Last 14d` / `Last 7d` / `Latest Night` or click start/end dates in the calendar, then click **Submit & Run Change Analysis** | Loads `/outputs/change_pixel/heat/<Region>_r<R>.json`; renders smooth Grabient (plum → orange → cream) heat-map for usable nights or cloud-mask notice for cloudy nights. | [ ] |
| 6.3 | **Spike Overlay Switch** | Toggle `Overlay` in `03 · HEAT MAP & SPIKES` | Shows/hides target spike markers and heat-map overlay. | [ ] |
| 6.4 | **Custom Draw — Point** | Switch to `Custom Draw` → `Select Point (Pixel Analysis)` → click map | Drops pin and loads night-by-night radiance telemetry from `/api/v1/aoi/pixel-timeline`. | [ ] |
| 6.5 | **Custom Draw — Polygon** | Select `Draw Polygon` → click 3+ corners (verify 3rd, 4th+ points render smoothly) → double-click, press `Enter`, click yellow start point, or click `Finish`; also test `Undo` and `Clear` | Live dashed polygon preview updates on every corner; closing opens Daily Monitor prompt and stages the custom AOI. | [ ] |
| 6.6 | **Custom Draw — Rectangle** | Select `Draw Rectangle` → click 2 opposite corners | Draws rectangle preview and stages the custom AOI. | [ ] |
| 6.7 | **Nightlight Intelligence Hub** | Click **🛰️ Nightlight Intelligence Hub** | Opens full-screen `#cdOverlay`: 6 KPI cards, log-log scatter plot with hover tooltips, site ranking bars, stacked per-night chart, sortable `Change Alert Register` & `Peak Intensity per Night` tabs, `Export CSV`, and `🎯 Focus Map`. | [ ] |

---

## 7. Tab 4 — Data Hub (`#download`)

| # | Test Case | Steps | Expected Result | Status |
| --- | --- | --- | --- | --- |
| 7.1 | **System Health KPI Strip** | Open `Data Hub` | Top 4 tiles show `HEALTH`, `PIPELINE`, `NEXT RUN`, and `LAST SYNC`. | [ ] |
| 7.2 | **Download — Search (Dry-Run)** | Select `Latest` (or an already-published date like `2026-11-28`), choose Satellites & Products, click **Search** | Calls `POST /api/download/run` (`dry_run: true`) and streams live progress/logs via `/api/download/logs/stream` without `405` errors. *(Note: current night granules appear on NASA LAADS ~6h after acquisition.)* | [ ] |
| 7.3 | **Download — Live & Stop** | Click **Download**, then click **Stop** while running; click `Clear` on Log | Starts ingestion job, updates `Done / Queue / Errors` counters, stops cleanly (`SIGTERM`) on **Stop**, and clears log on **Clear**. | [ ] |
| 7.4 | **Edit AOI** | Expand `✏️ Edit AOI`, test `Draw` / `Coord` / `Country`, `Focus`, `Reset`, `GeoJSON` | Updates download BBOX/polygon and exports valid GeoJSON. | [ ] |
| 7.5 | **Pipeline & Health Sub-tab** | Switch to `Pipeline & Health`, toggle `Daily ingestion`, click `View log`, click **Open health dashboard** | Opens full-page **Pipeline Health Dashboard** (`#phOverlay`) with status banner, `Details` drawer, 6 KPIs, clickable night cards, stage table, and `Re-check`. | [ ] |
| 7.6 | **Storage & Retention Sub-tab** | Switch to `Storage`, toggle `⚠️ Alerts` / `All Dates`, click `🔄` Scan NAS, test `Keep` / `Delete` | Displays `Pending`, `Size`, `Kept`, `Freed` metrics and updates ledger via `/api/v1/retention/decision` and `/api/v1/retention/scan`. | [ ] |

---

## 8. Bottom Timeline Dock

| # | Test Case | Steps | Expected Result | Status |
| --- | --- | --- | --- | --- |
| 8.1 | **Playback Controls** | Click `▶` Play, `⏸` Pause, `⏮` Prev, `⏭` Next, and `.5x` / `1x` / `2x` | Advances frames at selected speed and updates map + date badge + `N/N` counter. | [ ] |
| 8.2 | **Ruler Ticks & Span** | Click a date tick on the ruler; toggle `6D` / `ALL`; click `⟳` Reset | Jumps directly to clicked night; `6D / ALL` toggles 6-day window vs all dates; `⟳` resets to latest. | [ ] |
| 8.3 | **Layer Pills** | Toggle `Intensity` and `DNB` pills on the right of the timeline | Synchronizes with `Calibrated Intensity` and `DNB Layer` visibility. | [ ] |

---

## 9. Sign-Off Summary

- **Tester Name:** `____________________`
- **Date / Build:** `____________________`
- **Browser / Resolution:** `____________________`
- **Overall Result:** `[ ] PASS`  `[ ] FAIL (see notes below)`

**Notes / Defects Found:**
- _None yet._
