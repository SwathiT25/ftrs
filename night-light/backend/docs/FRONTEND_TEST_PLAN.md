# NightLight JPSS Live: UI Function Test Cases

Open `http://10.10.180.241:8099/` and hard-refresh (Ctrl+Shift+R) before testing.
**Status:** `Verified 2026-12-01` = run in a real browser on that date · `Not run` = not yet run.

---

## 1. Page load and navigation

| ID | Steps | Expected | Status |
|---|---|---|---|
| ST-01 | Open the page | The map shows on OSM Dark, the left rail has 6 tabs (Layers, Intensity, Change Detection, Economic Boom, Data Hub, RGB), no blank screen | Verified 2026-12-01 |
| ST-02 | Click each rail tab in turn | The matching panel opens, the previous one closes, the tab is highlighted | Verified 2026-12-01 (Layers, Intensity, Change Detection, Data Hub) |
| ST-03 | Reload the page | It reopens on the Layers tab, on OSM Dark, with the newest night selected | Verified 2026-12-01 |

## 2. Basemaps

| ID | Steps | Expected | Status |
|---|---|---|---|
| BM-01 | Look at **Basemaps** in the Layers panel | Only **OSM Dark** is listed, on, opacity 1.00 | Verified 2026-12-01 |
| BM-02 | Map button (top right) → *Change basemap* → **OSM Light** | The map switches to the light OSM style; the sidebar still lists only OSM Dark | Verified 2026-12-01 |
| BM-03 | *Change basemap* → **ESRI Satellite** | Satellite imagery shows; the sidebar still lists only OSM Dark | Verified 2026-12-01 |
| BM-04 | *Change basemap* → **OSM Dark** | The dark map returns | Verified 2026-12-01 |
| BM-05 | Pick ESRI Satellite, then reload | The page reopens on **OSM Dark**, not ESRI | Verified 2026-12-01 |
| BM-06 | Move the OSM Dark opacity slider to 0.30 | The basemap fades; the readout shows 0.30 | Not run |
| BM-07 | *Change basemap* → Custom URL with a valid tile URL, then an invalid one | Valid: the tiles show. Invalid: rejected | Not run |
| BM-08 | Open the globe view and switch Dark / Light / Satellite in it | The globe changes base; closing it returns to the flat map on the same base | Not run |

## 3. Place search

| ID | Steps | Expected | Status |
|---|---|---|---|
| GS-01 | Click the magnifier, type `Delhi` | A list of matches appears (for example "Delhi, IN") | Verified 2026-12-01 |
| GS-02 | Press Enter or click a result | The map zooms **close in** (town zoom 12, state 8, country 6), a pin appears, the panel closes | Verified 2026-12-01 |
| GS-03 | Click the magnifier and **clear the text** | The pin disappears and the map returns to where it was before the search | Verified 2026-12-01 |
| GS-04 | Search for text with no match (`zzzzqq`) | "No places found" | Not run |
| GS-05 | Use Arrow Up / Down, Enter and Esc in the box | Arrows move the highlight, Enter selects, Esc closes | Not run |

## 4. Layers panel

| ID | Steps | Expected | Status |
|---|---|---|---|
| LY-01 | Toggle **Border shapefile (India)**; move its opacity slider | Border shows / hides; the slider changes its strength | Not run |
| LY-02 | Toggle **DNB Layer** | The night-light raster draws for the selected night and hides again | Not run |
| LY-03 | Toggle **Cloud Confidence Mask** and **Observation Quality Mask** | Each mask draws and hides | Not run |
| LY-04 | Use the ↑ ↓ arrows on a layer card | The layer order changes on the map | Not run |
| LY-05 | Click the info icon on a layer | The *Layer Metadata* dialog opens; Esc closes it | Not run |

## 5. Timeline (bottom)

| ID | Steps | Expected | Status |
|---|---|---|---|
| TL-01 | Load the page | **All nights** (35) show as ticks labelled `DD/MM/YYYY`, scrolled to the newest night, which is highlighted in amber. The button reads **All**, the counter `35 / 35`, and a scroller bar is under the row | Verified 2026-12-01 |
| TL-02 | Click the **All** button | Shows the last 6 nights (`25/11/2026` to `30/11/2026`), counter `6 / 6`, no scroller, button reads **6D**. Click again to return to all nights | Verified 2026-12-01 |
| TL-03 | In 6D mode press **previous night** 8 times | It keeps stepping back past the edge of the row; the 6-night window moves with it and the map follows | Verified 2026-12-01 |
| TL-04 | In All mode drag the scroller thumb, drag the row, use the mouse wheel, click the bar | The row scrolls each time; the selected night stays the same | Verified 2026-12-01 |
| TL-05 | Click a tick | That night is selected and the map shows it | Verified 2026-12-01 |
| TL-06 | Click the **reset** (circular arrow) button | All nights show, newest selected, row scrolled to the end | Verified 2026-12-01 |
| TL-07 | Press **Play**, then **Pause** | Nights advance one by one at the chosen speed (.5x / 1x / 2x); pause stops it | Not run |
| TL-08 | Change the interval box to 1000 ms | Playback speed changes | Not run |
| TL-09 | Close the dock (✕), reopen it from the status-bar pill | It hides and shows; the selected night is kept | Not run |
| TL-10 | Set a range in Change Detection (see CD-09) | The row shows exactly that range; the button reads **Range**; clicking it restores all nights | Verified 2026-12-01 |
| TL-11 | Pick a monitored site in Change Detection | Each tick shows a badge: red `▲N` (new spikes), `☁` (cloudy), `⚑` (flagged) or `0` (clear). The row scrolls and play steps through every night | Verified 2026-12-01 |

## 6. Intensity panel

| ID | Steps | Expected | Status |
|---|---|---|---|
| IN-01 | Open the **Intensity** tab | Observation date (newest preselected), Raw DNB / Calibrated Intensity, and the Low / Avg / High tier toggles | Not run |
| IN-02 | Change the observation date | The map and the timeline selection follow | Not run |
| IN-03 | Untick each tier; use **Show All Tiers** / **Hide All Tiers** | The matching classes appear and disappear; the counts update | Not run |
| IN-04 | Look under the tier buttons for a **Radiance Analytics** button | It is not there | Verified 2026-12-01 (code check) |

## 7. Change Detection

| ID | Steps | Expected | Status |
|---|---|---|---|
| CD-01 | Open **Change Detection**, pick a site from *Select target AOI…* | The map zooms to the site, a heat map builds, *Analysis Date Range* appears | Verified 2026-12-01 |
| CD-02 | Change the radius (5 / 10 / 20 / 50 km) | The box and heat map resize | Not run |
| CD-03 | Choose **Draw Rectangle**, click two opposite corners | A rectangle is staged with its area in km² | Not run |
| CD-04 | Choose **Draw Polygon** and click **6 or more** corners | Every click adds a corner and the outline follows the pointer | Verified 2026-12-01 |
| CD-05 | Close the polygon by clicking the first (yellow) point, by double-click, by Enter, or with **Finish** | The shape closes and is staged with all its corners | Verified 2026-12-01 (first-point close) |
| CD-06 | While drawing, use **Undo** and press Esc | Undo removes the last corner; Esc cancels | Not run |
| CD-07 | Choose **Select Point (Pixel Analysis)** and click a location | The map zooms to **zoom 16** (never out if already closer) and a pin marks the point | Verified 2026-12-01 |
| CD-08 | After CD-07 pick dates and **Submit** | The VIIRS pixel is outlined; a per-night table shows centre value, 3×3 maximum, background, change versus the previous night and spikes | Not run |
| CD-09 | In *Analysis Date Range* click **All Available**, **Last 14d**, **Last 7d**, **Latest Night**; then pick From / To on the calendar | The night count and Submit label update each time (for example `Submit & Run Analysis (35 Nights)`) and the bottom timeline shows that range | Verified 2026-12-01 |
| CD-10 | Submit an analysis | The heat map and spikes draw; the night-by-night chart shows; **Export CSV** downloads the table | Not run |
| CD-11 | Click the **System Alerts** bell, click an alert | The map shows the site's heat map with a ring on the spike and a before → after view | Not run |
| CD-12 | Draw an area; answer *Add this AOI as a Daily Monitor?* with a name | The area joins the monitored regions | Not run |
| CD-13 | Click **Clear** | Drawing, heat map and date range are removed; the map returns to the default view | Not run |

## 8. Data Hub

| ID | Steps | Expected | Status |
|---|---|---|---|
| DH-01 | Open **Data Hub** | Sections show: Area of interest, Time range, Data sources, Downloads, Granule Manifest & Log, Daily ingestion, Pipeline health, Processing Pipeline, 90-Day Retention | Verified 2026-12-01 (tab opens) |
| DH-02 | Choose *All Asia*; draw an area (Rect / Poly / Circle); edit with *Manual BBOX Tuning* | The BBOX values update and the map shows the area | Not run |
| DH-03 | Pick a time range and sources, press **Search** | The candidates list shows granules per night and satellite | Not run |
| DH-04 | Press **Download**, then **Stop** | Progress shows; Stop cancels; the log shows what happened | Not run |
| DH-05 | *Daily ingestion* → **Run now**, then **View log** | A cycle starts and the log streams; it returns to idle when done | Not run |
| DH-06 | Click *Open health dashboard* | The pipeline-health dashboard opens | Not run |
| DH-07 | Open the *Storage Retention* message in the top bar | Dates older than 20 days are listed with keep / delete choices; nothing is deleted without confirming | Not run |

## 9. Pipeline health dashboard

| ID | Steps | Expected | Status |
|---|---|---|---|
| PH-01 | Open the dashboard | Cards show last run, last download, next run, latest processed night, disk free, log errors, nights waiting; each stage shows PASS / WAIT / SKIP | Not run |
| PH-02 | Read **Next run** while a night is still incomplete | It shows the retry time (about an hour after the last try), not the next 06:00 | Not run |

## 10. Other pages

| ID | Steps | Expected | Status |
|---|---|---|---|
| OT-01 | Open **RGB** and pick a composite | The composite draws; with none built it says how to build it | Not run |
| OT-02 | Open **Economic Boom** | The map layer, the Top-20 growth list and the figures load | Not run |

## 11. Date format (DD/MM/YYYY)

All dates a person reads are shown as **DD/MM/YYYY** (for example `30/11/2026`). Data and the API keep ISO internally.

| ID | Steps | Expected | Status |
|---|---|---|---|
| DT-01 | Look at the timeline ticks, the status-bar date pill, and the date badge in the Intensity panel | Every date reads `DD/MM/YYYY` | Verified 2026-12-01 |
| DT-02 | Open **Change Detection** → *Analysis Date Range*: read FROM, TO and the "Window: … ➔ …" line | All in `DD/MM/YYYY` | Verified 2026-12-01 |
| DT-03 | Hover a timeline tick and a calendar day | The tooltip shows the date as `DD/MM/YYYY` | Verified 2026-12-01 |
| DT-04 | **Data Hub** → *Time range*: the **From** and **To** boxes | Each shows `DD/MM/YYYY` with a small calendar button | Verified 2026-12-01 |
| DT-05 | Type `05012026` in **From** | It formats to `05/01/2026` and is accepted | Verified 2026-12-01 |
| DT-06 | Type an impossible date such as `31/02/2026` and leave the box | It is rejected and the box returns to the last valid date | Verified 2026-12-01 |
| DT-07 | Click the calendar button next to a date box and pick a day | The box updates to that day in `DD/MM/YYYY` | Not run |
| DT-08 | Open the Pipeline health dashboard, the Storage Retention message and the alerts bell | Dates and times there read `DD/MM/YYYY` (times keep `HH:MM`) | Not run |
