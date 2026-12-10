# GeoInt · Fortress (Medium Resolution) — Step-by-Step Help Knowledge Base

> **Purpose:** Complete step-by-step operational & user guide for the **Medium-Resolution Satellite Imagery (`imagery` / MRS)** workspace and **Administration** console, structured with clear role rules so it can also be ingested directly by the **AI Assistant / Chatbot** to answer *"How do I..."* and *"Who can..."* questions.

---

## 1. Roles & Permissions Quick Reference

Every account has one **standard role** plus optional **custom access profiles** and **place/region assignments**:

| Role (UI Label) | Internal Name | Visibility | Key Capabilities |
|---|---|---|---|
| **User** | `watchstander` | Assigned places + places they add | View map, mosaic timeline, satellite imagery, detected changes, trend analysis, alerts (acknowledge), ask AI Assistant, open Review Viewer & submit corrections, download permitted results (GeoJSON/Shapefile/PNG/ZIP), add new places. **Cannot** start/pause/cancel scans by default or access Administration. |
| **OSM analyst** | `osm_analyst` | Assigned places + self-added + own OSM areas | Everything **User** has, plus **OSM Monitor** panel/table (`fortress_sicd.osm.view`) and add/pause/remove their own watched OSM areas (`fortress_sicd.osm.areas`). |
| **Admin** | `customer_admin` | **All** places & borders | Everything above + start/pause/resume/cancel scans, schedule & threshold settings, border/region operations, bulk Excel place import/export, user/role/region management, alert email settings & retry, data/ingest checks, corrections approval, audit log. |
| **Super admin** | `platform_admin` | **All** places & borders | All 28 permissions: everything **Admin** has + PostGIS connections, advanced ML/stitching GIS tools, and managing **Super admin** accounts. |
| **Custom Profile** | e.g. `User + start scans` | Same as base role | Admins can clone/compose custom profiles under **User management → Roles** (for example, granting `geoint.scan.run` to let a User run standard scans on their assigned places only). |

---

## 2. Signing In & Workspace Navigation

### 2.1 Signing In
- **Inside SNSF (Production):** Open **Satellite Imagery** in SNSF (`https://<geoint-host>/?workspace=imagery` or `/`). You are signed in automatically via SNSF SSO and inherit SNSF's light/dark theme.
- **Standalone / Development (`?local=1` or `development` mode):**
  1. Open `https://<geoint-host>/`.
  2. Choose **SNSF account** or **GeoInt account** (for GeoInt-only local accounts).
  3. Enter username and password; if prompted on first login, set a new password (minimum 10 characters).
- **My Account:** Click your avatar/initials (top-right) → **Account** to view your active roles, assigned places, or change your local password.

### 2.2 Switching Workspaces
- In the top toolbar, use the **Workspace** switcher (`Satellite imagery` ↔ `Night light`) to move between Medium-Resolution (MRS) and Night-Light.
- Direct URLs: `/?workspace=imagery` (MRS) and `/?workspace=nightlight` (Night-Light).

---

## 3. Map, Layers & GIS Workstation Flows (User & Admin)

### 3.1 Exploring Imagery & the Mosaic Timeline
1. Open the **Mosaic Timeline** panel on the left rail.
2. Browse **Places** (filtered to your assigned/added places for Users, or all places for Admins) or search by name.
3. Click a place to fly the map to its AOI.
4. Use the **Timeline scrubber** at the bottom (or play/pause controls) to step across available acquisition dates (`before` / `after`).
5. Toggle **Dual View / Swipe** from the **View** menu to compare two dates or basemaps side-by-side.

### 3.2 Layers, Symbology & Map Tools
1. Open the **Layers** panel on the left rail to toggle visibility, reorder layers, adjust opacity, or open **Layer Properties** (raster symbology, stretch, band settings).
2. Toggle the **India Boundary** overlay from the Layers panel when needed.
3. Use the right-side map controls to switch **2D / 3D (Cesium)**, pick a **Basemap** (OSM, Satellite, Dark, etc.), measure distance/area, or zoom to extent.

### 3.3 Adding, Editing, Viewing & Converting Data (`Project`, `Edit`, `View`, `Add Data`, `Processing`, `Plugins`)
1. **Project Menu:** Create a **New Project**, **Open** (from File, URL, Gallery, or Recent), **Save / Save As / Duplicate / Save as Template**, **Share**, **Export HTML**, **Collaborate**, **Print Layout**, **Offline Basemap**, or **Storymap**.
2. **Edit Menu:** **Undo / Redo**, copy/paste/delete features, **Invert Selection**, **Clear Selection**, or **Export Selection**.
3. **View Menu:** **Zoom In / Out**, **View History (Back / Forward)**, **Reset Pitch / Reset North / Set View**, or open the current extent in **Google Maps / Google Earth**.
4. **Add Data (Quick-Add Upload):** Open **Add Data** → upload GeoJSON, Shapefile (`.zip`), KML, CSV, or GeoTIFF/COG to inspect on the map.
5. **Tables, Charts, SQL, Python & Dashboards:**
   - Right-click a vector layer → **Attribute Table** (filter, sort, **Stats**, **Charts**, **Column Explorer**, **Joins**, **Virtual Fields**).
   - Open **SQL Workspace** (DuckDB-WASM spatial SQL), **Python Console / Notebook** (Pyodide), **Style Manager**, **Dashboard / Widgets**, **Time Slider**, **Sun / Shadow**, **Route Animation**, or **Flight Simulator**.
6. **Processing & Plugins:** Use **Processing** for vector buffers/clips/conversions (GeoParquet, GeoPackage, FlatGeobuf, PMTiles, Shapefile) and raster COG conversion, and **Plugins** to toggle optional extensions. *(PostGIS connections and advanced ML/stitching tools require **Super admin**).*

### 3.4 Adding a Place (User & Admin)
1. Click **Add Place** (or draw an AOI polygon / enter coordinates in DD, DMS, or DDM format + radius).
2. Enter a unique **Place Name** and confirm if an overlap warning appears.
3. **Result:**
   - The place is immediately visible to you (and to Admins under **Places** and **Activity**).
   - **Note for Users:** Adding a place grants visibility to that place, **not** scan permission (unless you have a custom role with `geoint.scan.run`).

---

## 4. Trend Analysis (User & Admin)

1. Open **Trend Analysis** from the left rail / dock panel.
2. Choose **Place-wise** (select a monitored place) or **Draw AOI** (draw a polygon live on the map).
3. Select the **Start Date** and **End Date**.
4. Inspect the **Trend Graph** (time-series values across dates) and click points on the chart/timeline to synchronize the map view.
5. Export the chart/data if needed.

---

## 5. Change Detection & Review Workflow (User & Admin)

### 5.1 Viewing & Comparing Change Results
1. Open an alert from the **Alerts Bell** (top-right) or select a completed scan run from the map/timeline.
2. The **Before / After Compare Overlay** loads the `past` (`before_date`) and `present` (`after_date`) aligned imagery along with detected change polygons (`GeoJSON`) and cloud masks.
3. Adjust **Brightness, Contrast, Gamma, and Sharpen** sliders in the viewer if needed to inspect subtle ground features.

### 5.2 Reviewing & Submitting Corrections
1. Open the **Review** tab for the selected change run.
2. Inspect each detected polygon (`Kept`, `Edited`, `Removed`, `Added`) and assign/verify its **label** and color key.
3. Use the **Polygon Editor (`Edit` tab)** to reshape, split, delete, or draw missed change polygons.
4. Add a **Review Note** explaining the ground truth observation and click **Submit**.
5. **Download Results:** Export the change bundle as **ZIP** (aligned PNGs, GeoJSON, report) or **GeoJSON / Shapefile** (`geoint.export`).

### 5.3 Approving Corrections as Trusted Samples (Admin / Super admin)
1. Go to **Administration → Activity & review → Corrections**.
2. Filter by user, place, date, or decision.
3. Inspect exact polygon edits (`Kept`, `Edited`, `Removed`, `Added`) and notes.
4. Approve or reject the submission as a trusted training/evaluation sample, or export all corrections as **Excel** or **JSON Lines**.

---

## 6. Alerts & Email Notifications

### 6.1 Viewing & Acknowledging Alerts (User & Admin)
1. Click the **Alerts Bell** icon in the top-right bar to see unread alerts for your visible places.
2. Click an alert to open **Alert Details** (area changed in m² and %, feature count, before/after dates, or aircraft notice).
3. Click **Open on Map / Review** to jump straight to the result, or **Mark as Read** (`geoint.alerts.ack`).
4. Click **View All Alerts** to filter historical alerts by date, place, or status.

### 6.2 Managing Alert Emails (Admin / Super admin)
1. Go to **Administration → Scans & data → Alerts** (or **Email Alerts** dialog).
2. Configure recipient email addresses and SMTP settings.
3. Click **Test Email** to verify SMTP delivery.
4. If emails failed during a scan run, click **Retry Failed Emails** (`POST /fortress/alerts/retry-email`).

---

## 7. Border Monitoring & Operations (Admin / Super admin)

> **Access Note:** Generic Users cannot view or run border corridor scans unless explicitly granted those border places; border operations and schedules are restricted to **Admin** and **Super admin**.

1. **Border Explorer (Map):** Open **Border Scan** on the left rail to browse border sectors and corridor blocks on the map.
2. **Border Map (Admin):** Go to **Administration → Places & regions → Border map** to inspect all registered corridor blocks.
3. **Operations Manager:** Go to **Administration → Scans & data → Operations**:
   - Create a **New Operation** (select border corridor, region, or custom places; choose **4 operation modes** including one-time comparison or recurring scheduled scan).
   - Set frequency (**Daily / Weekly / Monthly**), local time, and timezone.
   - Start, pause, inspect results, or purge an operation's scan runs.

---

## 8. Running Scans & Managing Schedules

### 8.1 Manual / Ad-Hoc Scan (Admin, or User with `geoint.scan.run`)
1. Go to **Administration → Scans & data → Manual scan** (or **Scan** panel).
2. Select target **Places** (Users with `geoint.scan.run` only see and can only select their visible non-border places).
3. Choose **Single Date** (compares `date` vs previous day) or **Two Dates (`before_date` & `after_date`)**.
4. **Preflight Check:** The system checks imagery availability and date window limits (`FORTRESS_MAX_COMPARE_DAYS`, default 400 days) before queueing.
5. Click **Run Now** and monitor live progress in **Scan Progress** (per-place status, timings, and messages scoped to your role).

### 8.2 Pause, Resume, Cancel & Automatic Scanning (Admin / Super admin)
- **Active Run Controls:** From **Scans & data**, click **Pause**, **Resume**, or **Cancel** on an active scan run.
- **Global Scheduler:** Pause or resume the background scheduler.
- **Automatic Daily Scan Toggle:** Switching **Automatic scanning ON** requires entering **your own Admin password** (step-up confirmation); switching it **OFF** takes effect immediately.
- **Scan Settings:** Configure change model, change threshold, minimum changed area (≥ 500 m²), minimum feature count, max cloud %, Planet zoom level, and validate credentials via **Validate Planet**.

---

## 9. Aircraft / Flight Detection (User & Admin)

1. Go to **Aircraft / Flight** (from toolbar/navigation).
2. **Place Aircraft Tab (User & Admin):** View detected aircraft counts over monitored airfields and inspect aircraft alert notices (note: aircraft alerts are point/count notices without change-polygon review).
3. **Count a Picture Tab (User & Admin):** Upload a satellite/aerial image (up to `FORTRESS_FLIGHT_MAX_UPLOAD_MB`, default 60 MB) to run on-demand aircraft detection and view bounding boxes + counts.
4. **Aircraft Settings (Admin / Super admin):** Adjust confidence threshold, overlap, and model parameters.

---

## 10. OpenStreetMap (OSM) Border Monitor

### 10.1 Viewing OSM Changes (`OSM analyst`, `Admin`, `Super admin`)
1. Open the **OSM Monitor** panel on the left rail (next to Border scan).
2. Switch between tabs: **Areas**, **Changes / Changesets**, **Compare (Past vs Now / XML Compare)**, and **Analytics**.
3. Click a changed feature or changeset to inspect **Tag Changes**, **Object Detail**, **Editor**, and **XML diff**, or zoom the map to the geometry.

### 10.2 Managing Watched OSM Areas (`OSM analyst` for own areas; `Admin` for all)
1. Click **Add Area** → draw a polygon on the map or upload GeoJSON (within `FORTRESS_OSM_MAX_AREA_KM2` and per-person limit).
2. Pause, resume, or remove areas you own.

### 10.3 OSM Operations (`Admin` / `Super admin`)
1. Go to **Administration → Scans & data → OSM operations**.
2. Trigger **Scan Now** (calls the isolated `ingest` container), view live run progress, configure daily schedule (`INGEST_OSM_RUN_AT`), and inspect **Health** & storage.

---

## 11. Uploading & Georeferencing Unlocated Pictures (User & Admin)

1. Open **Upload / Compare Picture** to upload two unlocated images (`before` and `after`) or a single image.
2. If the image has no geotransform, place **Ground Control Points (GCPs)** on the map to georeference it (checked against `FORTRESS_GEOREF_MAX_RMSE_PX`, default 6 px).
3. Run comparison and view tiles/results; temporary uploaded comparisons expire automatically after their configured TTL.

---

## 12. AI Assistant / Chatbot (User & Admin)

1. Click the **Assistant** button (bottom/side launcher) to open **AssistantPanel**.
2. Ask questions in plain language about **places, recent scans, detected changes, alerts, border status, or how to use GeoInt features** (scoped strictly to your visible places).
3. You can close/detach the panel while a long answer is running without cancelling it, or click **Stop** to cancel explicitly.

---

## 13. Administration Console Reference (`Admin` & `Super admin`)

| Section | Page | What You Do There | Who |
|---|---|---|---|
| **Overview** | Overview | Live health of DuckDB, NAS imagery/mosaic/annotation shares, latest verified backup, ingest connection, and SNSF SSO status. | Admin, Super admin |
| **User management** | Users | Add **SNSF** or **GeoInt-only** users (single or **Bulk Invite**), edit roles, assign places/regions (**Edit regions**), reset passwords, disable/enable users. | Admin, Super admin *(only Super admin manages Super admins)* |
| **User management** | Roles | Create/edit custom access profiles using granular capability checkboxes. | Admin, Super admin |
| **User management** | Sessions / Service accounts | Inspect/revoke active sessions or manage API service accounts/keys. | Admin, Super admin |
| **User management** | Security | View password policy, lockout thresholds, session limits, origin check, and SNSF sign-in mode. | Admin, Super admin |
| **Places & regions** | Places | Add, edit, enable/disable, or delete places; **Add along border / inside region**; bulk **Excel/CSV/GeoJSON Import** (Preview → Edit → Commit) & **Export Template**. | Admin, Super admin |
| **Places & regions** | Region groups | Group places (e.g. *Eastern Ladakh*) and assign groups to users with optional expiry dates. | Admin, Super admin |
| **Places & regions** | Border map & Map data | Inspect registered border corridor blocks (**Border map**) and replace the India outline or border corridor GeoJSON files (**Map data**). | Admin, Super admin |
| **Scans & data** | Manual scan / Operations / Settings | Trigger scans, manage recurring operations, tune thresholds, toggle Automatic Scanning (password-confirmed), validate Planet & SMTP. | Admin, Super admin |
| **Scans & data** | Data | View imagery coverage **Health**, **Picture check (Ingest)**, **By border**, **By region**, and trigger pre-ingested catalog sync. | Admin, Super admin |
| **Scans & data** | Feeds / OSM operations | View and manually trigger `ingest` feeds (`osm_sync`, `imagery_catalog`, `annotations`, `nightlight`). | Admin, Super admin |
| **Activity & review** | Activity / Audit | View immutable audit trail (`monitoring_audit_log` + security audit events) of logins, role changes, place edits, and scan runs. | Admin, Super admin |
| **Activity & review** | Corrections | Review user polygon edits and approve trusted samples; export Excel / JSON Lines. | Admin, Super admin |
