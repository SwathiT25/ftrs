# GeoInt + customer: how it works, and how to work on it

> **As built (2026-11-22).** The monitoring behaviour described below (daily scan, places, review, uploads, retention, maintenance, the `/fortress/*` routes)
> now lives in the customer package `fortress` (`fortress/modules/<module>/{api,application,domain}` and `fortress/api/routes.py`), not in GeoInt.
> GeoInt keeps the neutral parts: the shared operations store (`modules/store`: schema and `with_ops_*` helpers), the imagery code (`modules/imagery`: Planet
> download, tile math, clip, cloud store, change bundles) and the engines. The engines reach the customer only through the port `geoint.sdk.monitoring`
> (router, scheduler, regrid, "is the automatic scan on", review layer); the customer reaches GeoInt only through `geoint.sdk` and `geoint.sdk.core.*`.
> Paths that say `modules/fortress/...` or a `geoint.modules.fortress` package in the text below are the pre-revamp locations. See `docs/REVAMP_PROGRESS.md`.

A working guide. Read this first; go to the long documents only for detail.
Long references: `DB_GIS_LATENCY_BENCHMARK.md` (DuckDB vs ShaktiDB+ShaktiGIS vs GeoServer, measured on this data, with the recommendation), `ARCHITECTURE.md` (the full contract), `MASTER.md` (the whole product), `CUSTOMER_MODULES.md` (the module rules), `ROLES.md`, `ACCESS.md`, `BORDERS.md`, `REVIEW.md`, `USER_MANUAL.md`, and the editable flow page `geoint-data-flow.html`.

---

## 1. The idea in one minute

**GeoInt is the platform.** It owns the map, the GIS tools, the imagery engines (scans, change detection, mosaics, alerts, assistant, trend) and the login/permission engine. It has **no customer data and no customer rules**.

**A customer is a thin module beside it** (today: **Fortress_SICD**). It says *which* GeoInt engines it runs, *which* GeoInt features it switches on, what its data looks like (its picture folders, its places), and who may do what (roles and permissions). It never changes GeoInt's code.

So the rule for new work is:

> **Build a capability once in GeoInt. Let each customer switch it on.**
> Customer-specific things (a folder layout, a role name, a branded screen) go in the customer module. Everything reusable goes in GeoInt core.

---

## 2. The picture

```text
 Browser
   │  http://<server>:8096 (production)      http://<server>:8196 (dev)
   ▼
 FRONTEND container (nginx)  ── serves the built web app = GeoInt shell + the customer's UI manifest
   │  /api/...  (same origin)
   ▼
 BACKEND container (one gunicorn worker)
   ├─ FastAPI app  ........ GeoInt engines (routes), Access Engine (login, roles, scope), customer module
   ├─ scheduler thread .... daily/weekly scans, retention, place sync, regrid job
   ├─ change-detection process (model, 127.0.0.1:8000, private to the container; CUDA in production, CPU in dev)
   └─ DuckDB master database  (/app/db/geoint_master.duckdb, one process owns it)
        │                       │                        │
        ▼                       ▼                        ▼
   NAS pictures            Planet API              SNSF (single sign-on) and the Sakthi user database
 (GeoInt/locations …)   (imagery, exact date)       (people sign in through SNSF)

 PHOENIX container ... traces/telemetry only
```

Three containers per stack. Production and dev are **two separate stacks** (section 8).

---

## 3. Who owns what

| Layer | Folder | Owns |
|---|---|---|
| **GeoInt backend (core)** | `services/satellite_imagery_service/geoint/src/geoint/` | `platform/` config, DB access, module loader, engine registry · `sdk/` the **only** surface a customer may import · `access/` the Access Engine · `capabilities/` raster, vector, change detection, stitching · `modules/` the engines with HTTP routes · `ops/` start-up gate and verify |
| **Customer backend** | `services/satellite_imagery_service/fortress/src/fortress/` | `module.py` (names the engines it runs, supplies the ports) · `capabilities/mosaics` (its catalog and picture layout) · `capabilities/ingestion` (NAS scanner) · `access/` (roles, permissions, region rules) · `config/` (`access.json`, defaults) · `capabilities/borders` (border corridor scanning) |
| **GeoInt frontend (core)** | `frontend/geoint/src/` | the shell: map, menus, access gate, admin console, plugin system · `features/monitoring/` the **reusable monitoring tools** (section 5) · `modules/` the customer contract (`types.ts` = `CustomerUiManifest`) |
| **Customer frontend** | `frontend/fortress/src/` | `index.ts` = the customer's **manifest** (what it enables) · its own pages (Places, Scan places, Data, Alerts, Corrections, border map) · its review overlays and assistant panels |
| **Shared UI packages** | `frontend/geoint/packages/` | `@geoint/ui`, `@geoint/map`, `@geoint/plugins`, `@geoint/processing`, `@geoint/core` |

### Rules that tests enforce (do not work around them)
* GeoInt never imports a customer. A customer imports GeoInt **only** through `geoint.sdk` (`tests/unit/test_import_boundaries.py`).
* The shell never imports a customer UI except through the build-time alias `@customer/active`; a customer UI reaches the shell only through `@app/*` and `@geoint/*` (`frontend/geoint/src/modules/boundaries.test.ts`).
* Every HTTP route must have an access-policy entry (`access/policy.py`) and be listed in the route inventory test (`tests/integration/test_route_inventory.py`). A route with no policy answers `403 no_policy`.
* All change detection goes through one function, `run_change_detection` (`tests/unit/test_one_engine.py`). Never call the model service another way.

---

## 4. What a customer provides, and how GeoInt picks it

| Part | Where | Says |
|---|---|---|
| Manifest | `services/satellite_imagery_service/fortress/module.json`, `module.py` | id `fortress_sicd`, API prefix `/fortress`, **engines** it runs: `mosaics, assistant, ingestion, alerts, trend_analysis, scans` |
| Mosaic backend | `capabilities/mosaics/` | its places, catalog, how to find pictures |
| Access policy | `access/`, `config/access.json` | roles, permission grants, region resolvers |
| UI manifest | `frontend/fortress/src/index.ts` | `chrome` (which shell parts show), `features` (which GeoInt tools it enables), `apiPrefix`, `adminPages`, `railPanels`, `slots`, `plugins` |
| Data | the customer's DuckDB + NAS folders | places, scans, pictures, users |

Selecting a customer: runtime `GEOINT_CUSTOMER=Fortress_SICD`; backend image `GEOINT_CUSTOMER_BUILD=fortress`; frontend bundle `VITE_CUSTOMER=fortress`.

**Engines** (`platform/engines.py`): `mosaics`, `assistant`, `ingestion`, `alerts`, `trend_analysis`, `scans`. A customer *names* the ones it wants; GeoInt then mounts their routes, start-up hooks and background jobs. The `scans` engine is `modules/fortress/` (daily and manual scans, uploads, areas, history, regrid, retention).

---

## 5. GeoInt features a customer can switch on (frontend)

The **monitoring tools** live in core, `frontend/geoint/src/features/monitoring/`, and appear **inside GeoInt's own menu bar**, next to the tools GeoInt already has. A customer lists what it wants in its manifest:

```ts
// frontend/fortress/src/index.ts  (the customer's whole "feature configuration")
apiPrefix: "/fortress",
features: ["measure", "cd-polygon", "cd-geojson", "cd-pictures", "cd-history", "scan-history"],
featureHooks: { openReview: (changeRunId) => /* the customer's own review viewer */ },
chrome: { gisMenus: true, ... },
```

| Feature id | What the person gets | Where it sits in the bar | Core permission | Backend (Fortress package `fortress/modules/`) |
|---|---|---|---|---|
| `measure` | Measure distance / area | **Tools** (the only thing in Tools) | none | (browser only) |
| `cd-polygon` | **Draw a polygon** on the main map (drag corners to adjust), choose a **past** and a **present** date, see which days really have a picture (nearby days are offered when a day has none), find what changed. **Temporary: nothing is saved.** | **Processing → Change detection → Draw a polygon…** | `geoint.changes.compare` | `analysis_area.py`, `POST /fortress/analysis/area/check` (Planet metadata only) and `POST /fortress/analysis/area` |
| `cd-geojson` | **Upload GeoJSON / KML / Shapefile**, keep up to 5 shapes, the same dates / nearby-day choice. **Temporary: nothing is saved.** | **Processing → Change detection → Upload GeoJSON…** | `geoint.changes.compare` | `aoi_shapes.py` (preview), then the same two area routes |
| `cd-pictures` | **Upload past and present pictures** (GeoTIFF, or PNG/JPG with its `.pgw`/`.jgw`, TIFF with `.tfw`; optional `.prj`/EPSG): same engine; with a position the changes are drawn on the map as layers, without one they are shown on the pictures. Temporary. | **Processing → Change detection → Upload past and present pictures…** | `geoint.changes.compare` | `uploads_api.py` (`POST /analysis/unlocated` takes optional `before_world`, `after_world`, `*_prj`, `crs`), `analysis.py` |
| `cd-history` | **History of this session**: every comparison made with the three tools above, newest first; open its before/after review again, show it on the map, or delete it. Tabs: *This session* (kept until the tab is closed), *All kept* (the server holds them a few days) and, for administrators, *Everyone's*. | **Processing → Change detection → History of this session…** | `geoint.changes.compare` | `GET /fortress/analysis` (`?all=true` for unrestricted people), session ids in `sessionStorage` |
| `scan-history` | **Every scan of every place** in one table (place, scan date, status, pictures used, what was found) with filters for outcome, place name and scan dates; not a menu item | **Administration → Scans & data → Scan history** (the customer lists the page in `adminPages`; core page `features/monitoring/ScanHistoryPage.tsx`) | `geoint.imagery.view` (people see only their own places) | `GET /fortress/scans` (`scan_history.recent`) |

**The windows stay open.** The tools are floating windows beside the map, not blocking dialogs: nothing closes by itself (not when a result opens in the review viewer, not when a run ends), the map stays usable behind them, and a window can be folded to its title bar. **Clearing the map.** When a new result is about to be shown and the map already has layers, the person is asked once whether to remove them all so the result stands out ("Remove all layers" / "Keep them"); earlier comparisons stay in the history. The same question is asked by GeoInt's own Change detection dialog.

**Who may use them.** One permission, `geoint.changes.compare` ("Compare pictures and areas" in the Administration role editor), covers all three tools and their routes (`/fortress/analysis/...`). The **User** role holds it, so ordinary users can use the tools without any scan right; Admin and Super admin hold it through `*`. A person limited to certain places confirms their password to start a comparison and sees only their own comparisons. When a version introduces a permission like this, it is added to standard roles an administrator had already edited, so nobody is left without the new tool (an administrator who removes it on purpose keeps it removed).

**Temporary means temporary.** The three change-detection tools create **no place, scan item, imagery record, alert or history row and write nothing to the database**. A comparison is a folder under `<change outputs>/_analyses/<id>/` (its pictures, its result files and a small `meta.json`); it is listed in the person's own list ("My comparisons") for `FORTRESS_ANALYSIS_TTL_DAYS` (default 7) and then the whole folder is deleted, or at once when the person deletes it. The only database row is the audit-log line saying who started it (an audit trail, not a result). For an area, the two satellite pictures are downloaded into that folder for the comparison only and deleted straight after it. A person who wants an area watched for good adds it as a place on the Places page, a separate, deliberate action.

**Before/after review and the feedback loop.** Every result whose pictures have a position (a drawn area, an uploaded shape, or pictures with a GeoTIFF / world file) opens in the SAME review viewer as a scan result: the before/after slider, the change outlines, and the edit mode where a person corrects, adds or deletes outlines and submits the correction (`geoint.changes.review`, which the User role holds). A single result opens in the viewer by itself when it finishes; several (a GeoJSON with more shapes) each get an "Open before/after review" button. The viewer's manifest comes from `GET /fortress/analysis/{id}/review` (`analysis_review.py`); the customer supplies `featureHooks.openAnalysisReview`, and the review key is `{kind: "analysis"}`. Corrections are keyed `analysis:<id>` and store their own geometry, dates and model, so the feedback survives after the temporary pictures are deleted; an administrator approves them in the usual samples list. Pictures with **no position** cannot be placed on the map, so they keep the picture view with the opacity slider and a one-line hint to add a position.

**Nearby pictures.** `POST /analysis/area/check` asks Planet only for scene metadata (nothing downloaded) for the area and each requested day. If a day has no picture, or only one that covers part of the area, the nearest days within `FORTRESS_NEARBY_WINDOW_DAYS` (default 10) are returned with their number of scenes, clearest cloud cover and how much of the area they cover; the person picks the day to use on each side (the pictures themselves are always an exact day).

The shell passes the enabled items to its own menus (`TopToolbar` owns one `useMonitoringTools`; `ProcessingMenu` turns **Change detection** into a submenu holding them). If the Processing menu is hidden for a customer, the change-detection types fall back into **Tools** so they stay reachable. Add an area / Upload picture / Compare / History as buttons on the customer's Places page are unchanged.

**To enable a feature for another customer: add its id to that customer's `features` list and set `apiPrefix` to where its backend serves the routes. Nothing else.** To hide one: remove it. The customer's own pages (Places, Scan places, Data, Alerts...) import the same dialogs from `@app/features/monitoring/...`, so there is one copy of each tool. The module rules are also summarised in `CUSTOMER_MODULES.md`.

### The bar and who sees what
* `chrome` in the manifest decides which parts of the shell exist (`gisMenus`, `sidePanels`, `settings`, `mapControls`, `hideAdminPages`). Fortress turns the GeoInt menu bar on.
* The customer's **profile** curates it: `frontend/fortress/admin-profile.json` lists the menus and the menu items to hide. Fortress shows only two menus: **Tools** (Measure distance and Measure area, nothing else) and **Processing** (**Change detection**, a submenu: Draw a polygon, Upload GeoJSON, Upload past and present pictures, and GeoInt's own panel). Project, Edit, View, Add data, Controls, Plugins and Help are hidden. Scan history is in **Administration**. To show another GeoInt menu to this customer, remove it from `hiddenMenus` in `frontend/fortress/admin-profile.json`.
* At runtime `GEOINT_UI_PROFILE` chooses: `locked` = apply the customer's file (production and dev); `open` = remove it and show every GeoInt menu.
* A **locked** customer profile applies to **everybody**, including administrators (their server-side persona is the full workstation, but the customer's file still wins; `lib/session-profile-merge.ts`). The only way to see every GeoInt menu is to run the deployment with `GEOINT_UI_PROFILE=open` (it ships no file). After a deploy, reload the page twice (the app caches itself) before judging the menus.
* **Change detection** (the GeoInt dialog under Processing) needs `geoint.changes.view` (models, status) and `geoint.changes.run` (run). Administrators have `*`; the Fortress `User` role (`watchstander`) has no `changes.run`, so it sees the item but a run answers 403 until that permission is added in `services/satellite_imagery_service/fortress/src/fortress/access/policy.py`.

---

## 6. How the main flows run

**Scan (daily / manual).** Scheduler or `POST /fortress/scan/run-now` → `create_scan_run` → one item per place → `process_scan_item`: find imagery for the exact date (the database first: Planet pictures *and uploaded pictures*; Planet only if missing and a key is set) → change detection through `run_change_detection` (clipped to the polygon for polygon places) → results, polygons and stats saved → alert rules → in-app alert and (if allowed) e-mail. Files: `modules/fortress/pipeline.py`, `planet_adapter.py`, `clip.py`.

**Download grid.** A circle place downloads the **tight** tile rectangle that the circle touches (`FORTRESS_TILE_GRID=tight`; `square` = the older centred square). A polygon place downloads the rectangle around its bounding box. Planet problems have stable codes (`planet_auth`, `planet_quota`, `planet_rate_limited`, `planet_bad_request`, `planet_unavailable`); a bad key or quota is not retried.

**Upload picture.** `POST /fortress/imagery/inspect` says whether the picture carries a position → located: `/imagery/upload` converts it once to the Planet mosaic format (`upload_<date>_zoom<z>.png` + `.pgw`, WGS84, north up) in the place's `mosaics` folder, registers it as the place's imagery for that date (provider `upload`) → not located: `/imagery/georeference/check` + `gcps` on upload, or `/analysis/unlocated`.

**Marker / history.** A place's marker is the newest scan item that **completed** (picture + change + alert step), not the newest picture (`scan_history.py`, states `ok / scanning / failing / baseline / never`).

**Place registration.** A place lives in three tables (`monitoring_locations` + AOI, `catalog_locations`, canonical `locations`). `api._add_location` writes all three; `places_sync.py` repairs drift at start-up and hourly.

**Access scope.** `sdk/scope.py`: a limited person sees only their places (the places they added are granted to them automatically). A platform administrator can limit an administrator to **themself + assigned users** (`admin_service.set_admin_scope`, stored in the user's attributes; platform administrators are never limited).

---

## 7. Data: where everything is

* **Database:** one DuckDB file, `data/db/geoint_master.duckdb` (+ `.wal`). **Only one process can open it**, so two running servers can never share one file. Nightly **online backup** at 03:00 IST (`EXPORT DATABASE` as Parquet, verified by importing it) to the NAS `GeoInt/db_backups` (7 daily + 4 weekly); `platform/backup.py: restore_latest` rebuilds a database from the newest verified backup.
* **Pictures (NAS, read-write):** `$GEOINT_NAS_ROOT/GeoInt/`
  * `locations/zoom_<z>/<place>/<date>/…` tiles and `…/mosaics/` stitched pictures (and uploads),
  * `regions/<region>/zoom_<z>/<block>/<date>/…` border corridor pictures,
  * `change_outputs/` scan products (temporary, 48 h; the database is the record),
  * `db_backups/` backups. A marker file `.geoint_nas_ok` must exist in `locations` and `regions`, or downloads refuse to write (protects against an unmounted share).
* **Local:** `data/` (db, logs, cache, tmp). Logs: `data/logs/backend/` (`error.log`, `change-detection.log`, `verify.log`, `security.log`).
* **Settings:** `.env` (production), `.env.test` (dev), templates `.env.example`, all explained in `docker-compose.yml`. Secrets are never committed (`.gitignore`).
* A stale NAS mount inside the container is detected and healed by `platform/nas_watch.py` (restart, at most 3 per hour).

---

## 8. Two stacks: production (8096) and dev (8196)

| | Production | Dev |
|---|---|---|
| URL | `:8096` (TLS `:8443`) | `:8196` (TLS `:8543`) |
| Compose | the default project (`docker compose …` in `geoint/`) | project `geoint_test`, env file `.env.test` |
| Images / containers | `geoint-*:fortress`, `geoint-fortress-*` | `geoint-*:test`, `geoint-test-*` |
| Database | `data/db` | its **own copy** in `data/db` |
| Pictures | `GeoInt/locations` (read-write) | its own copy `GeoInt_dev/locations` (read-write); production's `regions` read-only |
| Scheduler, Planet, e-mail | on | **off** (no scans, no Planet key, no SMTP) |

**Never run a plain `docker compose up` in `geoint/` to deploy dev: without options it is production.** Use only:

```bash
tools/dev.sh up                # build the dev images from the current source and (re)start dev
tools/dev.sh status            # dev and production side by side (read-only)
tools/dev.sh logs [service]
tools/dev.sh refresh-db        # replace dev's database by production's newest verified nightly backup
tools/dev.sh refresh-pictures  # add pictures production gained to dev's copy (never removes)
tools/dev.sh down
```
`tools/dev.sh` refuses to run if the configuration would use a production name, port or image or mount production data. Production is composed **only when the owner says so**.

---

## 9. Add a new GeoInt feature (the recipe)

1. **Backend, in core.** New file in `services/satellite_imagery_service/geoint/src/geoint/modules/<engine>/`; routes on that engine's router. Anything that must be stored: add the table to `modules/fortress/schema.py` (the master bootstrap reads the same DDL).
2. **Access.** Add each route to `access/policy.py` with a permission id (reuse an existing `geoint.*` id from `access/catalog.py` unless you really need a new one) and to `tests/integration/test_route_inventory.py`.
3. **Limits and safety.** Size / count limits as settings (`FORTRESS_*` env, passed in `docker-compose.yml`, documented in `.env.example`); never trust the client (re-validate on the server); audit entries for writes; no Planet calls in tests.
4. **Tests.** Unit tests for the logic; an HTTP test through the real router with access enforced (copy `tests/access/test_uploads_http.py`) covering: allowed user, other user (404), no permission (403), admin.
5. **Frontend, in core.** Code under `frontend/geoint/src/features/monitoring/` (or a new `features/<feature>/` folder): components, API calls through `api.ts` (they use the customer's `apiPrefix`; there is no default), pure logic with `node:test` tests. Add the id and its permission in `features.ts`, add the entry in `MonitoringToolsMenu.tsx` (the dialogs are mounted by `useMonitoringTools.tsx`), and add the id to the `features` union in `modules/types.ts`.
6. **Customer switch.** Add the id to the customer's `features` list in its manifest. Customer-only behaviour goes through `featureHooks`, never an import.
7. **Docs.** One row in `geoint-data-flow.html` (known problems / settings) and this guide's feature table.
8. **Verify on dev**, then wait for the owner to say "compose prod".

---

## 10. Testing and checking

Backend (the host has no pytest; use the test image `geoint-backend-test:local`):
```bash
cd services
docker run --rm -e USER=t --tmpfs /tmp:exec -v $PWD:/svc:ro --entrypoint python \
  -e GEOINT_ACCESS_MODE=off -e GEOINT_MASTER_DB_PATH=/tmp/m.duckdb -e GEOINT_MOSAIC_DB_PATH=/tmp/m.duckdb \
  -e FORTRESS_PUBLIC_BASE_URL=http://x -e GEOINT_CUSTOMER_DATA_DIR=/tmp/cust \
  -e PYTHONPATH=/svc/geoint/src:/svc/fortress/src geoint-backend-test:local \
  -c "import os,subprocess,sys; os.chdir('/svc/geoint'); sys.exit(subprocess.call([sys.executable,'-B','-m','pytest','tests/unit','tests/integration','tests/contract','-q','-p','no:cacheprovider']))"
# the same with tests/access (about 5 min), and with cd /svc/fortress + tests (about 3.5 min)
```
Frontend: `npm run build` (this is also the type check) and `node frontend/run-tests.mjs`. Six tests fail at the last commit already (`DateInput`, three `PasswordSwitch`, `ScanProgress`, one date-format case); anything beyond them is new.

**Never run a scan, an ingest or a Planet download while testing** (fake the network, as the existing tests do). Check a comparison change with the real model in the dev container without the database (copy a small script in and run it; see how `run_change_detection` is called in `analysis.py`).

Health: `tools/dev.sh status`, `docker logs <container>`, the start-up gate and SNSF check in `data/logs/backend/verify.log`.

---

## 11. Analyse a problem: where to look

| Symptom | Likely cause and where to look |
|---|---|
| Backend restarts in a loop | `docker logs`; `data/logs/backend/error.log`. `UnsafeConfiguration … SSO_CLIENT_SECRET` = `APP_ENV=production` without the SNSF shared secret (use `staging` like production does). |
| `403 no_policy` on a new route | the route is missing from `access/policy.py` |
| Route inventory test fails | add the route to `tests/integration/test_route_inventory.py` after review |
| "Something went wrong on the server" after hours | a stale NAS mount; `nas_watch` restarts the backend; check `docker logs` for `Stale file handle` |
| Pictures refuse to save | the NAS marker `.geoint_nas_ok` is missing (share not mounted) or the folder is read-only |
| Comparison of pictures with no position returned 500 | model service fallback grid; fixed by `PIXEL_SPACE_PGW` in `capabilities/change_detection/inference.py` |
| Scan item failed with a `planet_*` code | the code names the problem (key, quota, rate limit, outage); `planet_auth` / `planet_quota` are not retried |
| A place is missing from the map or the chatbot | `places_sync.py` repairs it within the hour; the Data page health line shows the count |
| Two servers cannot open the database | by design: one process owns the DuckDB file; use a copy (dev) |
| Marker shows an old date | it follows the newest **completed** scan; open the place's scan history |

Read the database safely: copy `geoint_master.duckdb` (and `.wal`) to a scratch folder, open the copy with the test image and `duckdb`. Never open the live file from a second process.

---

## 12. Words used here

**Place** a monitored location (circle or polygon) · **AOI** its area of interest, versioned · **Picture / imagery** a stitched image of a place on one date · **Tile** a 256-pixel web-map square · **Tight grid** only the tile rows and columns the area touches · **Scan** one run that finds pictures, compares two dates and raises alerts · **Marker** a place's last good scan · **Regrid** the one-time job that trimmed old square pictures to the tight grid · **Engine** a GeoInt backend capability a customer switches on · **Feature** a GeoInt frontend capability a customer switches on · **Manifest** the customer's list of what it uses · **Dev** the separate stack on 8196.
