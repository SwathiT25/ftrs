# Frontend Testing Documentation

**Project:** GeoCast Weather Portal  
**Document Type:** Frontend Testing Report  
**Version:** 1.0  
**Testing Date:**  
**Tested By:**  

---

## 1. Introduction

This document describes the frontend testing activities for the **GeoCast Weather Visualization Portal** (`http://10.10.180.241:5173`). It covers UI validation, functional testing, weather layer rendering, wind particle animation, timeline playback, visualization API integration, and responsive behaviour.

---

## 2. Testing Scope

- User interface validation
- Functional behaviour of frontend weather components
- Map navigation and profile switching (`India` / `Global`)
- Weather layer & isobar visualization (`Wind`, `Rain`, `Temperature`, `Clouds`, `Humidity`, `Snow depth`)
- 10-Day timeline playback and time scrubbing
- Point inspection popup & Scientific Inspector panel
- Visualization API integration and error handling (DevTools Network tab)
- Responsive layout validation

---

## 3. Testing Environment

| Parameter | Details |
|---|---|
| Application URL | `http://10.10.180.241:5173` |
| Environment | Testing |
| Operating System | |
| Browser | |
| Browser Version | |
| Screen Resolution | |
| Testing Date | |

---

## 4. Module-wise Testing

### 4.1 Map Canvas & Profile Switcher (`India` / `Global` / `Locations`)
- **Module Description:** Interactive MapLibre GL world map with smooth pan/zoom, regional profile switching, and city weather station badges.
- **Available Frontend Features:** Base map tiles, `India` / `Global` profile buttons, `Locations` station toggle.
- **Test Scenarios:**
  1. Load `http://10.10.180.241:5173` and verify base map renders.
  2. Switch between `India` and `Global` profiles.
  3. Toggle `Locations` to show/hide city temperature badges.
- **Expected Results:** Smooth camera fly-to transitions; station badges display city names and temperatures cleanly.
- **Actual Results:** *(To be filled by QA)*
- **Testing Status:** `[ ] Pass  [ ] Fail`

### 4.2 Weather Layers & Dynamic Legend
- **Module Description:** Right-side `WEATHER LAYERS` selector and bottom-left dynamic color scale legend.
- **Available Frontend Features:** `Wind` (streamlines), `Rain, thunder`, `Temperature`, `Clouds`, `Humidity`, `Snow depth`, and dynamic legend bar.
- **Test Scenarios:**
  1. Select `Wind` and verify animated wind particle streamlines.
  2. Switch through `Temperature`, `Rain, thunder`, `Clouds`, `Humidity`, and `Snow depth`.
  3. Verify bottom-left legend units and color ramp update for each layer.
- **Expected Results:** Active layer highlights; smooth color raster renders without missing tiles; legend units (`km/h`, `°C`, `mm/h`, `%`, `cm`) match active layer.
- **Actual Results:** *(To be filled by QA)*
- **Testing Status:** `[ ] Pass  [ ] Fail`

### 4.3 10-Day Timeline Player & Scrubber
- **Module Description:** Bottom timeline bar covering Past 5 Days → Today → Next 5 Days.
- **Available Frontend Features:** `PLAY`/`PAUSE`, speed multiplier (`0.5x`–`8x`), `LIVE` indicator, `TODAY` jump button, hourly slider, `MINIMIZE` toggle.
- **Test Scenarios:**
  1. Click `PLAY` and test speed multipliers (`1x` → `2x` → `4x` → `8x`).
  2. Scrub manually to a past date and a future forecast date.
  3. Click `TODAY` to return to live UTC time.
- **Expected Results:** Smooth hourly animation; map layers and wind vectors update to match the selected UTC timestamp.
- **Actual Results:** *(To be filled by QA)*
- **Testing Status:** `[ ] Pass  [ ] Fail`

### 4.4 City Search, Point Analytics Popup & Scientific Inspector
- **Module Description:** Top-left location search, click-anywhere weather popup, and Scientific Inspector panel.
- **Available Frontend Features:** `Search city or location...`, map-click HUD popup, `Inspector` panel, `Refresh` button.
- **Test Scenarios:**
  1. Search a city (e.g., `Chennai`, `Delhi`) and verify map centers on it.
  2. Click on land/ocean to open the Point Analytics popup.
  3. Open `Inspector` and verify model resolution (`NOAA GFS 0.25°`) and range metrics.
  4. Click `Refresh` in the top bar.
- **Expected Results:** Popup displays Coordinates, Temperature, Humidity, Precipitation, Wind Speed/Direction, Cloud Cover, and MSL Pressure; `Inspector` opens cleanly.
- **Actual Results:** *(To be filled by QA)*
- **Testing Status:** `[ ] Pass  [ ] Fail`

---

## 5. UI/UX Validation

- Layout and alignment (navbar, layer panel, legend, timeline)
- Font consistency (labels and numeric weather units)
- Button and icon visibility
- Colour consistency (dark glassmorphism panels over map)
- Modal and popup behaviour (Point Analytics popup open/close)
- Loading indicators (popup query spinner)
- Empty-state / outside-bounds message presentation

---

## 6. Functional Testing

- Button functionality (`India`, `Global`, `Locations`, `Refresh`, `Inspector`, `PLAY`, `TODAY`, `MINIMIZE`)
- Weather layer selection (`Wind`, `Rain`, `Temperature`, `Clouds`, `Humidity`, `Snow depth`)
- City/location search functionality
- Timeline scrubbing and playback speed controls
- Map click point inspection and data updates

---

## 7. Map and Geospatial Testing

- Base map loading
- Zoom and pan functionality
- Weather layer visibility controls
- Layer ordering (weather overlays beneath labels, badges, and UI panels)
- Isobar contour line rendering
- Dynamic legend display
- Coordinate display (`lat` / `lon` in Point Analytics popup)

---

## 8. API Integration Testing (Main UI Visualization Endpoints)

Verify the following UI visualization endpoints in **Browser DevTools (`F12`) → Network Tab**:

| UI Feature | Endpoint | Expected Status | Actual Status *(QA)* |
|---|---|---|---|
| Timeline Horizon | `GET /api/timeline?profile=global&model=gfs` | `200 OK` | |
| Profile Metadata | `GET /api/metadata` | `200 OK` | |
| Weather Raster Tiles | `GET /weather/{variable}/{z}/{x}/{y}.png?time=...` | `200 OK` | |
| Wind Particle Vectors | `GET /weather/wind/{z}/{x}/{y}.json?time=...` | `200 OK` | |
| Isobar Contours | `GET /weather/isobars.geojson?time=...` | `200 OK` | |
| Point Click Query | `GET /weather/point?lat=..&lon=..&time=..` | `200 OK` | |
| Station Badges | `GET /api/db/stations/weather?model=gfs` | `200 OK` | |
| Dynamic Legend | `GET /weather/legend/{variable}` | `200 OK` | |
| Forecast Refresh | `POST /api/refresh` | `200 OK` | |

- API response handling & zero CORS errors
- Loading state validation
- API failure message handling
- Data consistency between API response and UI display

---

## 9. Responsive and Browser Testing

- Desktop layout (`1920×1080`)
- Laptop layout (`1440×900`)
- Tablet / narrow viewport layout (using `MINIMIZE` & panel collapse)
- Browser compatibility (Chrome, Firefox, Edge)

---

## 10. Test Evidence (Reference UI Screenshots)

Attach additional screenshots/recordings for any failed or important test cases below.

### Global Weather Layer & Timeline View
![Global Temperature Layer and 10-Day Timeline](./images/ui_wind_global.png)

### Global Base Map & Weather Layers Panel
![Global Base Map and Weather Layer Panel](./images/ui_temperature_global.png)

### India Profile & Point Analytics Popup
![India Profile with Point Analytics Popup](./images/ui_india_point_popup.png)

### Scientific Inspector & Station Locations
![Scientific Inspector Panel and Station Badges](./images/ui_scientific_inspector.png)
