# NightLight JPSS Live: User Guide

NightLight shows **how bright the Earth is at night**, night by night, from the VIIRS satellites NOAA-20 and NOAA-21. Use it to look at the lights of a region, follow how they change, watch a chosen site for new light spikes, and check that the daily data pipeline is healthy.

**Open it:** `http://10.10.180.241:8099/` in Chrome, Edge or Firefox (window at least 1280 × 720). If something looks out of date, hard-refresh with **Ctrl + Shift + R**.

---

## 1. The screen

![The NightLight screen with the five main areas numbered](images/01-overview.png)

| # | Area | What it does |
|---|---|---|
| 1 | **Left rail** | Four pages: **Layers**, **Intensity**, **Change Detection** and **Data Hub**. Click one to open its panel. |
| 2 | **Basemap button** | Changes the map background (dark, light, satellite). |
| 3 | **Search** | Finds a place and zooms to it. |
| 4 | **Timeline** | One tick per night. Click a night to see it. Play, step and scroll through time. |
| 5 | **Alerts bell** | New light spikes at monitored sites. |

The map also has **+ / −** zoom buttons, a **compass** (click to point north again) and a **globe** button (3D view) at the top right. The status bar at the bottom shows the selected night, the pointer's latitude and longitude, and the zoom level.

**Dates** everywhere are written **DD/MM/YYYY**, for example `01/12/2026`.

![The left rail](images/02-left-rail.png)

---

## 2. The map

### Change the map background

Click the **folded-map button** (2) at the top right of the map.

![Change basemap dialog](images/03-basemap-picker.png)

| Choice | Use it for |
|---|---|
| **OpenStreetMap Dark** (default) | Night-light work: lights stand out on a dark map. |
| **OpenStreetMap Light** | Reading streets and place names. |
| **ESRI Satellite** | Seeing what is on the ground (needs internet access). |
| **Blank** | A plain background. |
| **Custom URL** | Your own map tiles. Paste a tile address ending in `{z}/{x}/{y}.png` and press **Apply**. |

![OpenStreetMap Light](images/04-osm-light.png)

![ESRI Satellite](images/05-esri-satellite.png)

The map always **opens on OpenStreetMap Dark**. A background you pick stays only until you reload the page.

### Find a place

1. Click the **magnifier** (3) and type a place name, for example `Delhi`.
2. Pick a result with the mouse, or use the arrow keys and **Enter**.

![Search results](images/06-search-results.png)

The map zooms in close (a town opens at zoom 12) and drops a pin.

![The map after searching for Delhi](images/07-search-zoomed.png)

To go back, click the magnifier again and **clear the text**: the pin disappears and the map returns to where it was before the search.

![After clearing the search box the map is back where it was](images/07b-search-cleared.png)

---

## 3. Layers

The **Layers** page lists everything drawn on the map.

![Layers panel](images/08-layers-overlays.png)

| Layer | What it shows |
|---|---|
| **Border shapefile (India)** | The national and state borders. |
| **DNB Layer** | The night-light picture for the selected night. |
| **Cloud Confidence Mask** | Where clouds hid the ground. |
| **Observation Quality Mask** | Pixels removed for quality reasons (moonlight, view angle and so on). |

Each layer has an on/off switch, an **opacity** slider, ↑ ↓ arrows to change which layer is on top, a zoom-to-layer button, an **ⓘ** button for its details, and a trash button to remove it from the list.

**Basemaps** sits below the overlays. It lists **OSM Dark**, with its own opacity slider. Use the folded-map icon beside the heading to open *Change basemap*.

![Basemaps section of the Layers panel](images/08b-layers-basemaps.png)

---

## 4. The timeline

![Timeline at the bottom of the screen: 1 All / 6D button, 2 scroller, 3 counter, 4 reset](images/09-timeline-all.png)

In the picture: **1** the All / 6D button, **2** the scroller, **3** the counter, **4** the reset button.

| Control | What it does |
|---|---|
| **Ticks** | One per night, labelled with its date. The selected night is the **amber** one. Click any tick to see that night. |
| **◀◀ / ▶▶** | Previous / next night. They keep going past the edge of the row. |
| **▶ Play** | Steps through the nights automatically. Choose **.5x**, **1x** or **2x**. |
| **Scroller** (thin bar under the ticks) | Drag it, drag the row itself, or use the mouse wheel to move through older nights. |
| **All / 6D** button | `All` shows every night in a scrolling row (default). `6D` shows only the last 6 nights. |
| **↻ Reset** | Back to all nights with the newest night selected. |
| **Counter** (for example `37 / 37`) | Position of the selected night in the row. |
| **Intensity / DNB** switches | Turn the two night-light layers on or off. |
| **✕** | Hides the timeline. Reopen it from the date at the bottom of the screen. |

![The last 6 nights](images/09b-timeline-6d.png)

When you pick a **date range** in Change Detection, the button reads **Range** and the timeline shows only those nights. Click it to return to all nights.

---

## 5. Intensity

The **Intensity** page controls which night you look at and which brightness classes are drawn.

![Intensity panel](images/10-intensity.png)

1. **Observation date:** use the arrows, or open the calendar, to pick a night. **Latest** jumps to the newest night.
2. Read the **night card**: how many passes and granules each satellite made that night, and the times (IST).
3. **Raw DNB** shows the unfiltered radiance. **Calibrated Intensity** shows the cleaned values, split into three classes you can switch on or off:

| Class | Brightness |
|---|---|
| **Low** | below 5 nW |
| **Avg** | 5 to 30 nW |
| **High** | 30 nW and above |

Use **Show All Tiers** / **Hide All Tiers** to switch all three at once, and the **opacity** slider to fade the layer.

The yellow notice about **near-real-time cloud masks** is normal for the newest night: the standard cloud masks come later, and the night is updated automatically when they arrive.

---

## 6. Change Detection

Use this page to watch a **site** and find **new light spikes**: places that are suddenly much brighter than on the previous clear night.

### Step 1: choose a target

![Change Detection panel](images/11-change-detection.png)

* **Presets** lists the monitored sites. Click the list and pick one.

![The list of monitored sites](images/11b-site-list.png)

* **BBOX radius** (5, 10, 20 or 50 km) sets how large an area around the site is analysed. The default is 20 km.
* **Custom Draw** lets you outline your own area (see below).

The map zooms to the site and builds a **heat map**.

### Step 2: choose the dates

![Analysis Date Range](images/12b-date-range.png)

* Click **All Available**, **Last 14d**, **Last 7d** or **Latest Night**, or pick **From** and **To** on the calendar (click the first day, then the last day).
* The button shows the number of nights, for example **Submit & Run Analysis (36 Nights)**. The timeline at the bottom shows the same range.

### Step 3: run the analysis

Click **Submit & Run Analysis**. The heat map and spikes draw on the map.

![A site with its heat map and the timeline](images/12-site-heatmap-timeline.png)

Under the date range you find the heat-map controls: the **Overlay** switch, the **heat map opacity** slider, and buttons to export the results.

![Heat map controls and exports](images/12c-panel-results.png)

| Export | What you get |
|---|---|
| **Peak table CSV** | A table with every night's peak brightness and status |
| **Spikes GeoJSON** | The spike locations as a map file |
| **Export PNG / JPEG** | The map picture |

**Timeline badges:** when a site is chosen, each night on the timeline carries a badge.

| Badge | Meaning |
|---|---|
| red **▲N** | N new light spikes that night |
| **☁** | Cloudy night, not usable |
| **⚑** | Night flagged (for example a moonlit night) |
| **0** | Clear night, no spike |

### Draw your own area

Choose **Custom Draw**, then pick a tool:

![Drawing tools](images/13-drawing-tools.png)

**Draw Polygon:** click each corner of the area (as many as you need). Close the shape by clicking the first yellow point, by double-clicking, by pressing **Enter**, or with **Finish**. **Undo** removes the last corner, and **Esc** cancels.

![Drawing a polygon](images/13b-polygon.png)

When the shape closes, its area is shown and you pick the dates and run the analysis as above.

![A closed polygon](images/13c-polygon-closed.png)

**Draw Rectangle:** click one corner, then the opposite corner.

![A rectangle](images/13d-rectangle.png)

**Select Point (Pixel Analysis):** click one spot. The map zooms in very close (zoom 16) and marks **one satellite pixel** (about 0.55 km²). Pick the dates and submit to see that pixel night by night: its brightness, the maximum of the 3 × 3 pixels around it, the background level, the change from the previous night and any spike.

![Pixel analysis](images/14-pixel-analysis.png)

Click **Clear** to remove the drawing and return to the default view. When a new area is drawn you can choose to add it to the daily monitored sites.

---

## 7. System alerts

The **bell** at the top right lists the **new spikes** found across all monitored sites. Each entry shows the site, the date, the brightness before and after (in nW), the location, and the cloud and moon conditions. Click an entry to open that site on the map. An entry marked *not confirmed yet* means the next clear night has not been seen, so the spike is not yet confirmed.

![System alerts](images/17-alerts-bell.png)

---

## 8. Data Hub

The **Data Hub** page is where you follow and control the daily data download.

![Data Hub: download](images/15-data-hub-download.png)

At the top, a notice announces NASA news (here, the end of S-NPP data on 02/11/2026). Click **See more ↗** for NASA's page. Below it, four tiles show **Health**, **Pipeline** status, **Next run** and **Last sync**.

### Download tab

Three steps: **1 Area of interest** (default is all of India and its seas; use *Edit AOI* to change it), **2 Time range** (Latest, the past 3, 7 or 14 nights, or your own **From** and **To** dates in DD/MM/YYYY, which you can type or pick with the calendar button), and **3 Data sources** (satellites and products). Then search for the granules and download them. The log shows what happened, and **Stop** cancels a download.

### Pipeline & Health tab

![Pipeline and health](images/15b-data-hub-pipeline.png)

* **Daily ingestion:** the switch turns the automatic daily run on or off. The panel shows the status, the schedule (06:00 IST), the next run, the last download and the last result. **Run now** starts a cycle immediately, and **View log** shows its progress.
* **Pipeline health:** **Open health dashboard** opens the detailed view.

![The pipeline health dashboard](images/16-pipeline-health.png)

The dashboard shows when the last run and download happened, when the next one is due, the disk space, the number of nights waiting, and one card per night with its download and processing state. Click a night to see its stages and any warning.

### Storage tab

![Storage and retention](images/15c-data-hub-storage.png)

Raw granules older than **90 days** are listed here for a decision: **Keep** it on the NAS or **Delete** it. Nothing is ever deleted without your confirmation. The same message appears under the speech-bubble icon at the top right.

![Storage retention message](images/18-retention-message.png)

---

## 9. Understanding what you see

* **Moonlit nights give gaps.** The pipeline keeps a pixel only if the moon is below the horizon or at most 8% lit, so that moonlight is not mistaken for city lights. Around the full moon, several nights show little or no light. This is a **data gap, not darkness**. As the moon wanes the layers fill again.
* **Clouds.** Cloudy pixels are removed. A night marked **☁** was cloudy over your site.
* **Newest night.** The newest night first appears with provisional cloud masks, then the system updates it automatically within about a day.
* **Units.** Brightness is in **nW** (nanowatts per square centimetre per steradian). A single pixel is about 0.55 km².
* **Times** are Indian Standard Time (IST), and dates are DD/MM/YYYY.

---

## 10. Quick fixes

| Problem | What to do |
|---|---|
| The page looks old, or a button is missing | Hard-refresh: **Ctrl + Shift + R** |
| The map background is empty | Choose **Change basemap → OSM Dark**. If it stays empty, tell your administrator: the map tile service may be down |
| ESRI Satellite does not load | It needs internet access; try again later |
| Search says "Search unavailable" | The place-name service is down; tell your administrator |
| The newest night is missing | NASA publishes late. It is added automatically; if it is still missing the next day, tell your administrator |
| A night looks empty | Check the moon: a bright moon removes the data (section 9) |
| The timeline shows only 6 nights | Click the **6D** button to switch to **All** |

---

## 11. Words used in this guide

| Word | Meaning |
|---|---|
| **VIIRS / DNB** | The satellite instrument and its Day/Night Band, which sees faint night lights |
| **NOAA-20 / NOAA-21** | The two satellites that provide the data |
| **Granule** | One 6-minute piece of satellite data |
| **Pass** | One flight of a satellite over the area |
| **Pixel** | One measurement square on the ground, about 0.55 km² |
| **nW** | Nanowatts per cm² per steradian, the unit of brightness |
| **AOI** | Area of interest |
| **BBOX** | A rectangular box around a site |
| **Heat map** | A map coloured by how much the light changed |
| **Spike** | A pixel much brighter than on the previous clear night |
| **NAS** | The shared storage where the data is kept |
