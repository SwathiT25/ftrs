# Integration Plan: `osm_liveserver_nas` Daily Diff Dashboard → GeoInt OSM Monitor

**Untouched Reference Folder:** [`osm_liveserver_nas/`](file:///C:/pravartak/Fotress_SICD/osm_liveserver_nas) (**do NOT modify any file inside this folder**)  
**Allowed Integration Folders Only:**
- Backend: [`services/satellite_imagery_service/fortress/src/fortress/modules/osm/`](file:///C:/pravartak/Fotress_SICD/services/satellite_imagery_service/fortress/src/fortress/modules/osm/__init__.py)
- Frontend: [`frontend/fortress/src/osm/`](file:///C:/pravartak/Fotress_SICD/frontend/fortress/src/osm/OsmRailPanel.tsx)  
**Companion Search Plan:** [`docs/OSM_GEOCODING_SEARCH_PLAN.md`](file:///C:/pravartak/Fotress_SICD/docs/OSM_GEOCODING_SEARCH_PLAN.md)

---

## 1. Ground Rules & Boundary Constraints

1. **`C:\pravartak\Fotress_SICD\osm_liveserver_nas\` remains 100% unchanged** — treated purely as an external upstream service (`:8091` tileserver, `:8092` geocoding, `:8094` dashboard) and/or a read-only local data snapshot (`dashboard/static/changes/*.json`).
2. **All new/modified backend code** stays strictly inside `services/satellite_imagery_service/fortress/src/fortress/modules/osm/` (passing [`test_import_boundaries.py`](file:///C:/pravartak/Fotress_SICD/services/satellite_imagery_service/geoint/tests/unit/test_import_boundaries.py) cleanly without editing `geoint/sdk`).
3. **All new/modified frontend code** stays strictly inside `frontend/fortress/src/osm/` (using existing `@geoint/ui`, `@app/admin/ui`, and `mapControllerRef` without touching GeoInt shell files).
4. **Preserve [`monitor.router`](file:///C:/pravartak/Fotress_SICD/services/satellite_imagery_service/fortress/src/fortress/modules/osm/api/monitor.py) 23-route invariant** ([`test_osm_monitor_api.py:218`](file:///C:/pravartak/Fotress_SICD/services/satellite_imagery_service/fortress/tests/test_osm_monitor_api.py#L218)) by mounting tile-sync integration endpoints on [`routes.py`](file:///C:/pravartak/Fotress_SICD/services/satellite_imagery_service/fortress/src/fortress/modules/osm/api/routes.py) (`/fortress/osm/tiles-sync/*`) with entries in [`policy.py`](file:///C:/pravartak/Fotress_SICD/services/satellite_imagery_service/fortress/src/fortress/modules/osm/api/policy.py).

---

## 2. Structural Mapping: `osm_liveserver_nas` → GeoInt `fortress/modules/osm` + `frontend/fortress/src/osm`

| Component in `osm_liveserver_nas` (Untouched) | What It Provides Today | How GeoInt Integrates It (Services + Frontend Only) |
| :--- | :--- | :--- |
| [`dashboard/dashboard_server.py`](file:///C:/pravartak/Fotress_SICD/osm_liveserver_nas/dashboard/dashboard_server.py) (`:8094`) | `/api/status`, `/api/regions`, `/api/logs`, `/api/changes`, `/api/changes/sequences`, `/api/pipeline/start\|stop`, `/api/report/{csv,json}` | **Proxied via `infrastructure/tilesync_client.py`** (reads live `FORTRESS_OSM_TILESYNC_URL`, with read-only fallback to `static/changes/*.json` if `:8094` is offline). |
| [`dashboard/static/changes/*.json`](file:///C:/pravartak/Fotress_SICD/osm_liveserver_nas/dashboard/static/changes) | Continental `.osc.gz` summaries (`roads`, `buildings`, `amenities_pois`, `waterways`, `landuse`) + up to 100 notable `changed_features` with `geometry_coords` | Normalized in `application/tilesync.py`, spatially matched against GeoInt's watched areas/borders, and displayed in **`ContinentalDiffsTab.tsx`**. |
| [`dashboard/index.html`](file:///C:/pravartak/Fotress_SICD/osm_liveserver_nas/dashboard/index.html) (`ops-control-card`, 5-stage stepper, 8-region grid, audit table, logs drawer) | Standalone dark operations console | Native React tab **`Basemap & tiles sync`** (`BasemapSyncTab.tsx`) inside [`OsmOperationsPage.tsx`](file:///C:/pravartak/Fotress_SICD/frontend/fortress/src/osm/OsmOperationsPage.tsx). |
| [`dashboard/map_viewer.html`](file:///C:/pravartak/Fotress_SICD/osm_liveserver_nas/dashboard/map_viewer.html) (`:8091/map-viewer`) | Opens single feature from diff JSON on MapLibre + calls `api.openstreetmap.org` | Replaced cleanly inside GeoInt: clicking any row flies GeoInt's main MapLibre canvas to `(lat, lon)`, draws `geometry_coords` on `osm-mon-tile-diff`, and opens [`ObjectDetail.tsx`](file:///C:/pravartak/Fotress_SICD/frontend/fortress/src/osm/monitor/ObjectDetail.tsx). |
| [`geocoding/app/main.py`](file:///C:/pravartak/Fotress_SICD/osm_liveserver_nas/geocoding/app/main.py) (`:8092`) | `GAZETTEER_DB_PATH` (`gazetteer` table: `norm_name`, `latitude`, `longitude`, `population`, `country_code`, `feature_code`) | Consumed by `2 · Time range & search` + reverse geocode per [`OSM_GEOCODING_SEARCH_PLAN.md`](file:///C:/pravartak/Fotress_SICD/docs/OSM_GEOCODING_SEARCH_PLAN.md). |

---

## 3. Critical Technical Fixes Built into the Adapter

1. **Auth & CSRF Protection:** `dashboard_server.py` (`:8094`) has no auth and wide-open `CORS *`. GeoInt proxies it exclusively through authenticated FastAPI endpoints (`fortress_sicd.osm.view` for read-only telemetry; `geoint.scan.run` + `_ADMINS` for `run`, `stop`, and `logs`).
2. **Rewrite Hardcoded IP `10.10.180.241:8091`:** `dashboard_server.py` and `extract_osm_changes.py` emit `http://10.10.180.241:8091/...` URLs. `application/tilesync.py` strips internal host URLs and rewrites `map_url` / `xray_url` to same-origin `/osm-tiles/...`.
3. **Never Proxy `:8094/api/feature-history`:** That endpoint hits public `api.openstreetmap.org` without RBAC. In GeoInt, feature inspection routes through GeoInt's existing RBAC-enforced [`/fortress/osm-monitor/api/object/{kind}/{id}/history`](file:///C:/pravartak/Fotress_SICD/services/satellite_imagery_service/fortress/src/fortress/modules/osm/api/monitor.py).
4. **Windows / Offline Graceful Fallback:** Because `dashboard_server.py` relies on Linux NAS paths (`/mnt/satellite_nets/...`), `os.statvfs`, and `os.killpg`, `tilesync_client.py` supports **two modes** seamlessly without changing `osm_liveserver_nas`:
   - **Live Upstream Mode:** When `FORTRESS_OSM_TILESYNC_URL` (e.g., `http://127.0.0.1:8094`) responds.
   - **Read-Only Local Snapshot Mode:** When `FORTRESS_OSM_TILESYNC_STATIC_DIR` points to `osm_liveserver_nas/dashboard/static/changes` (auto-detected if present), reads `*_latest.json` and `*_diff_*.json` directly in read-only mode (`connected: false, snapshot_mode: true`) so continental diffs stay inspectable even when `:8094` is off.

---

## 4. UI Architecture (GeoInt Native Components)

```mermaid
flowchart TB
    subgraph ADMIN["Surface 1: /admin/osm (OsmOperationsPage.tsx) — Admin Only"]
        T4["New Tab: Basemap & tiles sync (BasemapSyncTab.tsx)"]
        T4 --> KPI["KPI Strip: Pipeline State · TileServer · 24h Growth · NAS Free"]
        T4 --> CTRL["Run / Stop Region (All 8 or Single Continent) + Cron Status"]
        T4 --> STEP["Active 5-Stage Stepper + Planetiler pass1/pass2 % Bar"]
        T4 --> GRID["8-Continent Coverage Cards + Audit Timeline + Logs + CSV/JSON"]
    end

    subgraph MAPUI["Surface 2: Map Panel + Drawer — Viewers & Analysts"]
        RAIL["OsmRailPanel.tsx Header: Active Basemap Seq Pill"]
        DRAWER["OsmDrawer.tsx Tab 7: Tile diffs (ContinentalDiffsTab.tsx)"]
        DRAWER --> FILT["Continent (Asia) · Sequence/Date · Action · In-Watched-Border Filter"]
        DRAWER -->|"Click feature row"| CANVAS["Main MapLibre Canvas: Fly + osm-mon-tile-diff Layer"]
        CANVAS --> DET["ObjectDetail.tsx (Past vs Now + Tags)"]
    end
```

---

## 5. Exact Code-Level Module Blueprint

### 5.1 Backend (`services/satellite_imagery_service/fortress/src/fortress/modules/osm/`)

```text
fortress/modules/osm/
├── infrastructure/
│   └── tilesync_client.py       # [CREATE]
│       - Config: FORTRESS_OSM_TILESYNC_URL (optional), FORTRESS_OSM_TILESYNC_STATIC_DIR, timeout=6.0s
│       - Functions: get_status(), get_regions(), get_logs(), get_changes(region, file),
│                    get_sequences(region), get_report_csv(), start_pipeline(region), stop_pipeline()
│       - Fallback: when URL unreachable/unset, parses read-only *_latest.json / *_diff_*.json from STATIC_DIR
│
├── application/
│   └── tilesync.py              # [CREATE]
│       - sanitize_tile_url(raw_url) -> rewrites 10.10.180.241:8091 / http://*:8091 -> /osm-tiles/...
│       - region_lag_summary() -> normalized status/progress/regions payload for UI & HealthTab
│       - annotated_changes(region, file, border_code=None) -> annotates each feature in changed_features
│         with `in_watched_area`, `matched_areas` using domain/areas.py bbox/polygon check against
│         store.list_areas() + domain/borders.py
│
└── api/
    ├── routes.py                # [UPDATE] Add /fortress/osm/tiles-sync/* endpoints (keeps monitor.py untouched!)
    │   - GET  /fortress/osm/tiles-sync/status
    │   - GET  /fortress/osm/tiles-sync/regions
    │   - GET  /fortress/osm/tiles-sync/logs
    │   - GET  /fortress/osm/tiles-sync/changes
    │   - GET  /fortress/osm/tiles-sync/sequences
    │   - GET  /fortress/osm/tiles-sync/report.csv
    │   - POST /fortress/osm/tiles-sync/run       (query: region="all")
    │   - POST /fortress/osm/tiles-sync/stop
    └── policy.py                # [UPDATE] Add policy specs:
        - status, regions, changes, sequences -> "fortress_sicd.osm.view"
        - logs, report.csv, run, stop         -> ("geoint.scan.run", _ADMINS)
```

### 5.2 Frontend (`frontend/fortress/src/osm/`)

```text
frontend/fortress/src/osm/
├── monitor/
│   ├── tilesyncApi.ts           # [CREATE] Types (TileSyncStatus, TileRegion, TileChanges, TileFeature)
│   │                            #          + fetchTileSync{Status,Regions,Logs,Changes,Sequences} + run/stop actions
│   ├── tilesyncLogic.ts         # [CREATE] Pure formatting, lag badges, geometry_coords -> GeoJSON Feature builder
│   ├── BasemapSyncTab.tsx       # [CREATE] /admin/osm tab: telemetry pills, 5-stage progress, 8-region cards, audit table, logs
│   ├── ContinentalDiffsTab.tsx  # [CREATE] OsmDrawer tab: continent + sequence picker, category KPIs, feature list + raw JSON view
│   └── HealthTab.tsx            # [UPDATE] Add compact "Basemap tile replication" card linking to /admin/osm
├── OsmOperationsPage.tsx        # [UPDATE] Add 4th tab `{ id: "basemap", label: "Basemap & tiles sync" }` + fast poll when running
├── OsmDrawer.tsx                # [UPDATE] Add 7th DockTab `"tile-diffs"` + `onFocusTileFeature` prop
├── OsmRailPanel.tsx             # [UPDATE] Add `osm-mon-tile-diff` GeoJSON source/layers on MapLibre + fly/clear handler
└── osm.test.ts                  # [UPDATE] Unit tests for tilesync URL rewriting, GeoJSON feature building, and sequence labels
```

---

## 6. Verification Plan (No Untracked Repo Outside Scope)
1. **Verify `osm_liveserver_nas/` integrity:** `git status -s` shows zero modifications inside `osm_liveserver_nas/`.
2. **Backend tests (`pytest`):**
   - Route count check: `len(monitor.router.routes) == 23` still passes.
   - RBAC tests in [`test_osm_monitor_api.py`](file:///C:/pravartak/Fotress_SICD/services/satellite_imagery_service/fortress/tests/test_osm_monitor_api.py) pattern: `403` for non-admin calling `/run`, `/stop`, `/logs`.
   - Mocked `:8094` responses + read-only `static/changes/*.json` snapshot fallback + `10.10.180.241` URL sanitization + `border` spatial match tests.
   - `test_import_boundaries.py`: passes 100%.
3. **Frontend tests & typecheck:**
   - `node frontend/run-tests.mjs` (all suites including `tilesyncLogic` in `osm.test.ts`).
   - `tsc -p frontend/geoint/tsconfig.json --noEmit`.

---

## 7. Auto-Sync Scheduler Integration Plan (No Execution / Plan Only)

### 7.1 Upstream Finding in `osm_liveserver_nas`
In [`dashboard_server.py`](file:///C:/pravartak/Fotress_SICD/osm_liveserver_nas/dashboard/dashboard_server.py#L672-L704) (`get_cron_info`) and [lines 1103–1104](file:///C:/pravartak/Fotress_SICD/osm_liveserver_nas/dashboard/dashboard_server.py#L1103-L1104):
- `:8094` reads host `crontab -l` for `daily_diff_nas.sh`, **but** `POST /api/cron/toggle` and `POST /api/cron/set-time` are currently stubbed (`"Auto-sync scheduling is managed on host; manual run is enabled."`).
- Because `osm_liveserver_nas/` stays **unchanged**, GeoInt should own the Auto-Sync schedule state in DuckDB and dispatch `POST :8094/api/pipeline/start?region=...` only when enabled and due.

### 7.2 Backend Design (`fortress/modules/osm/`)
1. **Persistent Schedule Store (`infrastructure/store.py` → `monitoring_osm_state`):**
   - Store JSON under key `tilesync_autosync`:
     `{ "enabled": false, "cadence": "daily" | "weekly", "time_ist": "22:00", "day_of_week": 0, "region": "all", "last_triggered_at": null, "last_status": null }`.
   - Defaults to **`enabled: false`** so nothing runs automatically until an administrator explicitly enables it.
2. **Scheduler Loop (`application/tilesync_scheduler.py` — `[CREATE]`):**
   - Lightweight `asyncio` background loop checking every 60s in `Asia/Kolkata` (`IST`).
   - **Safety Interlocks before calling `tilesync_client.start_pipeline(region)`:**
     - Skip if `enabled` is `false` or `FORTRESS_OSM_TILESYNC_URL` is unset.
     - Skip if `last_triggered_at` already matches the current scheduled window (prevents duplicate runs on restart).
     - Query `tilesync_client.get_status()` first; skip if `pipeline_running` or `is_locked` is already true.
     - Detect host crontab conflict (`cron_enabled: true` from `:8094`) and surface a warning in UI so host cron and GeoInt scheduler never overlap.
3. **API Routes (`api/routes.py` + `api/policy.py`):**
   - `GET /fortress/osm/tiles-sync/autosync` (`fortress_sicd.osm.view`): returns GeoInt schedule + computed `next_run_ist` + host `cron_enabled` / `cron_status`.
   - `PUT /fortress/osm/tiles-sync/autosync` (`geoint.scan.run`, `_ADMINS`): validates `HH:MM`, `cadence`, `day_of_week` (`0–6`), and `region`, saves config **without** triggering a run.

### 7.3 Frontend UI (`frontend/fortress/src/osm/monitor/BasemapSyncTab.tsx`)
Add an **Automated Sync Scheduler** card next to **Replication & report controls** in `/admin/osm`:
- **Auto-sync switch (`Enabled` / `Paused`)** + host crontab conflict banner when `:8094` reports an active host cron.
- **Cadence & Day:** `Daily (Nightly)` or `Weekly (Sunday–Saturday)`.
- **IST Time Picker & Quick Presets:** `22:00`, `22:30`, `23:00`, `00:00`, `01:00`, `02:00`, `03:00` IST.
- **Target Scope:** `All 8 continents` or single region (e.g., `Asia` only).
- **Live Preview & Save:** Shows computed cron expression (`0 22 * * *`) + next scheduled run timestamp; **Save schedule** persists config only and never runs the pipeline.
