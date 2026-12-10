# Night light (VIIRS DNB) in GeoInt / Fortress

Status (2026-11-24): **built, tested, and deployed to the dev stack (:8196).** 3 real nights (2026-11-10 to 12) are registered; no place is switched on yet; browser walk-through still to do (needs the SNSF dev login). Plan and reasoning: `NIGHTLIGHT_INTEGRATION_PLAN.md`. Source project (read, never edited): `/data/keerthana/Kavin/NightLight_JPSS_Live`.

## What it is

Every night the VIIRS Day/Night Band on NOAA-20 and NOAA-21 sees the light on the ground. The NightLight pipeline turns that into one accepted-radiance GeoTIFF per night and satellite (EPSG:4326, 15 arc-seconds, about 463 m, float32, NaN = nothing accepted). GeoInt now treats a night the way it treats a satellite mosaic: it is **found** by the ingestion container, **registered** by the backend, **served** as one georeferenced picture, and **judged** per place by Fortress.

```
 night-light folder  ──(read-only)──►  ingestion container   feed `nightlight`
 nightly/…/vnl_<sat>_<date>_radiance.tif      │  fetch_known → (acquire) → catalog → deliver
 pngs_bright/<date>.png, qa/…, masks          ▼  HTTP, idempotent, collector token
                              Fortress  /internal/v1/ingest/nightlight
                                      │  geoint.sdk.core.nightlight
                                      ▼
                              geoint modules/nightlight  (rasterio only)
                              nightlight_nights · nightlight_place_stats
                                      │
                                      ▼
                              Fortress modules/nightlight: places, rules, alerts, routes
                                      │
                                      ▼
                              Night lights panel (map) + Night-light operations (Administration)
```

## Where the code is

| Layer | Path |
|---|---|
| Engine (customer-neutral) | `services/satellite_imagery_service/geoint/src/geoint/modules/nightlight/` (`domain` classes + unit validation, `infrastructure` GeoTIFF reader / repository / safe paths, `application` register / dates / image / bbox / zonal stats / place history / judge, `anomaly_detection`, `trend_analysis`) |
| SDK door | `geoint.sdk.core.nightlight` |
| Tables | `ops_schema.py`: `nightlight_nights`, `nightlight_place_stats`, `monitoring_nightlight_{settings,places,runs,events}` |
| Customer add-on | `services/satellite_imagery_service/fortress/src/fortress/modules/nightlight/` (`domain/rules`, `infrastructure/{store,places}`, `application/service`, `api/{routes,internal,policy}`) |
| Collector | `services/ingestion_service/src/ingestion_service/workers/nightlight.py` |
| UI | `frontend/fortress/src/nightlight/` (`NightLightRailPanel`, `NightLightOpsPage`, `api`, `logic`), registered in `frontend/fortress/src/index.ts` |
| Alerts | source `nightlight` (bell, list filter "Night light", detail dialog, e-mail) |

## What the data looks like (checked against the real project outputs)

* `nightly/<yyyy>/<mm>/vnl_<noaa20|noaa21>_<yyyymmdd>_radiance.tif`: 21600 x 37200 cells, lon 25-180, lat -15-75, about 220 MB each.
* `pngs_bright/<date>.png`: the picture the map shows, Web Mercator over the raster's extent.
* `qa/qa_<sat>_<yyyymmdd>.json`: `surviving_clean_pixels` = accepted cells. **0 means a night with no accepted light** (cloud, moon, view angle). It is shown as a gap, never as darkness.
* `nightly_catalogue.csv`: date, satellite, granules, valid_cells, mean radiance.
* Brightness classes: Low < 5, Average < 30, High >= 30 nW/cm2/sr; under 0.5 counts as no light.
* **Where it lives today:** `outputs/nightly` and `outputs/composites` of the NightLight project are **symlinks** to the NAS (`/mnt/satellite_nets_2/.../Night_Light_data/raw/nightly`); `pngs_bright/`, `pngs_masks/`, `qa/` and `nightly_catalogue.csv` are real folders inside `outputs/`. The backend refuses a symlink that leaves the night-light folder unless its target is under `GEOINT_NIGHTLIGHT_LINK_ROOTS`; compose mounts that NAS folder read-only at the same path in the backend and the ingestion container (`GEOINT_NIGHTLIGHT_LINK_HOST_PATH` / `_MOUNT`, set in `.env.test`).

## How a place is judged

1. A place is measured on a night: mean, median, p90, peak, sum, and the Low / Average / High cell counts, over the cells whose centre is inside the place (a place smaller than one cell is judged by the cell under its centre). Windowed read: the whole grid is never loaded.
2. **Seen %** = cells with usable light / all cells in the place. A night where less than `min_observed_percent` (default 50) was seen is **not trusted**: no verdict, never an alert.
3. The place's **normal** = the median of its observed nights in the last `baseline_days` (default 14). Fewer than `min_baseline_nights` (default 3) earlier nights means no normal yet and no verdict, so there is no alert storm on the first days. A normal dimmer than `min_baseline_radiance` (default 1.0) is too dim for a percentage to mean anything.
4. **Outage** when the mean is at least `drop_percent` (default 40) below normal; **surge** when at least `surge_percent` (default 100) above. 0 turns a rule off.
5. One in-app alert per place, night and rule; **one e-mail per night** listing them. A night older than `alert_recent_days` (default 3) is history (a back-fill or late delivery): numbers and events are stored, **no alert, no e-mail**.
6. Only places switched on (Places tab, administrators) are watched; everything else can still be opened and charted on demand.

## Routes (all behind the access guard; machine routes behind the collector token)

`GET /fortress/nightlight/{status,dates,image/{day},bbox/{day},places,places/{id}/series,events,settings,health}`, `POST .../aoi/{stats,timeline}`, `PUT .../settings`, `PUT .../places/{id}`, `POST .../places/bulk`, `POST .../reprocess`. Machine: `GET /internal/v1/nightlight/known-nights`, `POST /internal/v1/ingest/nightlight`. Permission `fortress_sicd.nightlight.view` (held by the User role and administrators); changing anything needs `geoint.scan.configure` / `geoint.scan.run`.

## Running it (dev only)

* `.env.test`: `GEOINT_NIGHTLIGHT_HOST_PATH=/data/keerthana/Kavin/NightLight_JPSS_Live/outputs` (read-only in the stack; compose mounts it into the backend and the ingestion container).
* The feed catalogs what is in the folder; trigger it from **Administration > Night-light operations** (Run now / Dry run) or `POST /fortress/feeds/nightlight/run`. **It never downloads from NASA**: `acquire` needs a download source, which is not configured.
* First run: use a Dry run, then "Newest nights only" = a few, then all. Old nights are delivered quietly.

## Not built (honest list)

* **The NASA download source** (LAADS / CMR with an Earthdata token): the `NightLightSource` port and the `acquire` stage exist and say plainly that no source is configured. Porting `downloader.py`, `cmr.py`, `pairing.py`, `preprocess.py` and the quality code into `ingestion_service/infrastructure/nightlight/` needs your go for ONE live download on dev.
* Pattern engine, visible-light candidates, growth composites, maritime / AIS, flares, electrification, calibration pages (plan phases 6 and 7).
* A bottom dock of tables under the map (the panel holds the tables; the OSM-style dock was not repeated).
* A browser walk-through of the panel and the operations page (the dev login is needed; routes were checked only as far as: mounted, 401 without a login, machine route not reachable through the proxy).
