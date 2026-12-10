# NightLight JPSS Live: Help Desk Guide (UI)

For the help desk and testing team. It explains what the screen does, answers the questions users ask most, and says what to collect before passing an issue on.

**Address:** `http://10.10.180.241:8099/`  ·  **First fix for most problems:** hard-refresh the page with **Ctrl + Shift + R**.

---

## 1. The screen in one minute

| Part | Where | What it does |
|---|---|---|
| **Left rail** | Left edge | Six pages: **Layers**, **Intensity**, **Change Detection**, **Economic Boom**, **Data Hub**, **RGB** |
| **Map** | Centre | Night-lights over Asia. Buttons at the top right: zoom, compass, globe, **Change basemap**, **search** |
| **Timeline** | Bottom | One tick per night, labelled with its date (`DD/MM/YYYY`). Click a tick to see that night. Play, step back / forward, `All` / `6D` button, scroller |
| **Top bar** | Top | Storage-retention message and the **System Alerts** bell (new light spikes at monitored sites) |

**Default when the page opens:** OSM Dark map, newest night selected, timeline showing all nights scrolled to the newest.

## 2. What users can do

### Pick a night
* Click a tick on the timeline, or use the previous / next buttons (they keep going past the edge of the row).
* **All / 6D button:** `All` shows every night in a scrolling row; `6D` shows only the last 6 nights. The circular-arrow button resets to all nights, newest selected.
* To scroll the row: drag the thin bar under it, drag the row, or use the mouse wheel.

### Change the map background
Click the folded-map button (top right of the map) → **Change basemap** → **OSM Dark**, **OSM Light** or **ESRI Satellite**. The page always reopens on OSM Dark.

### Find a place
Click the magnifier (top right of the map), type a name and press Enter. The map zooms in and drops a pin. **Clear the text** and the pin goes and the map returns to where it was.

### Show or hide layers
**Layers** tab: Border shapefile (India), DNB Layer (the night lights), Cloud Confidence Mask, Observation Quality Mask. Each has an on/off switch and an opacity slider.

### Choose what brightness to show
**Intensity** tab: pick the observation date, then switch the **Low** (under 5 nW), **Avg** (5 to 30 nW) and **High** (30 nW and above) classes on or off.

### Watch a site change over time (Change Detection)
1. Open **Change Detection** and pick a monitored site, or draw an area.
2. Choose the dates in *Analysis Date Range* (All Available, Last 14d, Last 7d, Latest Night, or pick From and To on the calendar). The timeline at the bottom shows the same range.
3. Click **Submit & Run Analysis**.
4. Read the badges on the timeline (below) and the night-by-night chart. **Export CSV** saves the table.

**Drawing tools** (Change Detection → *Choose drawing tool*):
* **Draw Polygon:** click each corner (as many as you need). Close it by clicking the first yellow point, by double-click, by Enter, or with **Finish**. **Undo** removes the last corner, **Esc** cancels.
* **Draw Rectangle:** click two opposite corners.
* **Select Point (Pixel Analysis):** click one spot. The map zooms in close (zoom 16) and marks the single satellite pixel.

### Timeline badges (when a site is chosen)
| Badge | Meaning |
|---|---|
| red **▲N** | N new light spikes that night |
| **☁** | Cloudy night, not usable |
| **⚑** | Night flagged (for example moonlit) |
| **0** | Clear night, no spike |

### Data Hub
Search, download and track NASA satellite data: area, dates, satellites and data types; **Run now** starts a daily cycle; **Open health dashboard** shows whether each pipeline stage is healthy.

## 3. Questions users ask

| Question or symptom | Answer / what to do |
|---|---|
| The page looks old or a fix is not there | Hard-refresh: **Ctrl + Shift + R** |
| The map background is empty (grey or black) | Try **Change basemap → OSM Dark**. If still empty, the map tile service may be down: **escalate** |
| ESRI Satellite does not load | It needs internet access. Check the user's connection, then try again. If other basemaps work, report it |
| Search says "Search unavailable" | The place-name service is down: **escalate** |
| Search finds nothing | Try a shorter or different spelling. "No places found" is normal for a misspelt name |
| The newest night is not on the timeline yet | NASA publishes late. The system checks every hour and adds the night by itself. It is normal for a night to arrive several hours after midnight. If it is still missing the next day: **escalate** |
| A night shows no light at all | Normal when the moon is more than about 60% lit: the night is skipped on purpose (a gap, not darkness) |
| A night shows `☁` | That night was cloudy over the site; nothing to fix |
| Only 6 nights show on the timeline | Click the **6D** button to switch to `All` |
| The timeline shows a **Range** button | It is showing the dates picked in the Analysis Date Range. Click it to go back to all nights |
| The timeline row will not scroll | Drag the thin bar under it, or use the mouse wheel. If it still does not move, reload and retry |
| Polygon stops adding corners | Press **Esc**, choose **Draw Polygon** again and restart. If it repeats: **escalate** with the steps |
| The map jumped somewhere else after clearing the search | That is correct: it returns to where it was before the search |
| The page keeps opening on OSM Dark | That is correct: the basemap choice lasts for the session only |
| An error message appears in the panel | Take a screenshot and note the time: **escalate** |

## 4. Before you escalate, collect

1. **What the user did**, step by step, and the **page** (tab) they were on.
2. **What they expected** and **what happened**.
3. **Date and time** (with time zone) and the **night** they were viewing.
4. **Browser and version**, and whether a hard refresh (Ctrl + Shift + R) changed anything.
5. **A screenshot.** For a page that does not work, also a screenshot of the browser console: press **F12 → Console** and capture any red lines.

Short report format:

```
Page / tab:            Night / site:
Steps:
Expected:              Actual:
Time:                  Browser:
Screenshot attached:   Hard refresh tried:  yes / no
```

## 5. Severity guide

| Level | Examples | Action |
|---|---|---|
| **Critical** | Page does not load at all; every user affected | Escalate immediately |
| **High** | A whole page (tab) fails; no newest night after a full day; drawing or analysis cannot complete | Escalate the same day |
| **Medium** | One control misbehaves but there is a way around it | Log it; fix in the next update |
| **Low** | Wording, spacing, colour | Log it |

## 6. Good to know

* **Date format:** every date is shown as **DD/MM/YYYY** (for example `30/11/2026`). In Data Hub the date boxes accept typing (`05012026` becomes `05/01/2026`) or the calendar button.
* The page works in recent **Chrome** and **Edge**; **Firefox** is also supported. Use a window at least 1280 × 720.
* Viewing and analysing never change the satellite data. Data Hub downloads only add new data, and the only thing that deletes anything is the **Storage Retention** message, which always asks first.
* For step-by-step test cases see `docs/FRONTEND_TEST_PLAN.md`.
