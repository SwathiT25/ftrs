# Next release - what changes and how to release it

Status: release candidate. It runs on the dev stack (:8196, project `geoint_test`) only. Production (`geoint_fortress`, :8096) is not changed until you decide.

## What changed

| Area | Change |
|---|---|
| Layout | `services/satellite_imagery_service/{geoint,fortress}` plus `services/ingestion_service`. `geoint` is the neutral core, `fortress` holds the customer add-ons and imports only `geoint.sdk`. |
| Modules | Every module has `api/`, `application/`, `domain/`, `infrastructure/`. HTTP handlers live in `api/`, logic in `application/`. |
| Capabilities | The old `capabilities/` folders are folded into the modules. The change-detection engine entry point is now `geoint.modules.medium_resolution.change_detection.gpu.runner:app`. |
| Database | The 30 customer-store tables are renamed `fortress_*` -> `monitoring_*` (indexes `idx_monitoring_*`). The customer's own `fortress_*` tables are untouched. |
| API | No route changed: the method and path pairs are identical to the baseline (`tests/data/route_inventory_baseline.json`). Frontends and the gateway need no change. |
| Build | The real Dockerfile builds the image; the private Yukta source comes from GitHub (token) or a local copy (`YUKTA_SRC_DIR`). |

## The database migration (read this before releasing)

- It runs **automatically on the first start** of this code against a database that still has `fortress_*` tables. It copies each table to its new name, checks the row counts, then drops the old table, all in one transaction. It is safe to run twice.
- After it ran, **the old release cannot read the database**. Rolling back the code means restoring the backup taken before the release.
- Verified on a copy of the real dev database: 30 tables, 195,485 rows, identical before and after.

## Release checklist (run by hand, in this order)

1. Dev passes: full tests, browser check on :8196, no errors in the startup log.
2. Note the tested commit id (no version tag is created).
3. Push to git; pull on the production server into `/data/keerthana/Kavin/geoint`.
4. Back up the production database (copy `db/` while the backend is stopped, or use the newest verified nightly backup) and keep the old image tag as the rollback target.
5. Build the images, start production, wait for healthy.
6. Check: `/sidecar/health`, `/sidecar/customer`, the startup log (preflight and verify: 0 failures), a trend query, an alert list, and one browser login.
7. Rollback if needed: stop, restore the backup database, start the old image tag.

## Added for deployment (2026-11-23)

`tools/geoint.sh` (doctor, up, status, backup, update with automatic rollback, rollback), `tools/doctor.py` (preflight), `tools/models.py` + `weights/MANIFEST.json`, `tools/smoke.py`, `tools/run-tests.sh`, `tools/ci.sh`, `frontend/geoint/e2e/feature-check.mjs` (read-only check through a real login), a **Data feeds** admin page, an operator-triggered backup inside the backend, compose made environment-neutral. Runbook: `docs/DEPLOY.md`. Last verification: `docs/VERIFICATION_REPORT.md` (21/21), geoint 581, fortress 419, ingestion 49, frontend 294.

## Not part of this release

Three separate containers, the real OSM / night-light / aircraft-detection sources, and the satellite-query capability endpoint.

## Go-live data steps (written 2026-12-02, rehearsed on copies of prod, prod itself untouched)

Verified on 2026-12-02: every row of the 52 prod tables is in the dev database (the 30 `fortress_*` tables as `monitoring_*`); the only
differences are rows the new code recalculated (cloud/snow exclusion), timestamps of the catalog re-sync, and dev-only test runs.

1. **Stop prod's backend, back up `data/db` (copy the .duckdb and .wal files), start the new code** - the `fortress_*` -> `monitoring_*` rename migrates on first start.
2. **OSM history (two months, 3 Sep - 30 Nov 2026, 61,221 edits, 3 areas):** put the dev `osm.duckdb` into prod's `data/db/` (the OSM backend owns that file; start the `osm` profile after it is there).
   Dev's `osm.duckdb` was built by `tools/merge_osm_store.py` (older OSM history of the main database + the live OSM store; idempotent).
3. **OSM alerts (22, 23-27 Nov):** with prod's main backend STOPPED, run in the backend image
   `python tools/copy_osm_alerts.py <dev geoint_master.duckdb> <prod geoint_master.duckdb>` (idempotent; the source is opened read-only; run it on a copy first).
4. **Night light is off:** `GEOINT_MODULES=mrs,osm`, `COMPOSE_PROFILES=osm`, `INGEST_NIGHTLIGHT_ACQUIRE=off` (the defaults of `.env.example` and `tools/geoint.sh`).
   Its tables stay in the schema, empty or with the few dev rows; nothing reads them while the `nl` module is off.
5. The OSM collector keeps adding edits after go-live; use *Administration -> OSM operations -> Tools -> Load history* if a gap shows (days without any edit in the stored history:
   2 Oct, 11 Oct, 12 Oct, 12 Nov, 1 Dec - probably quiet days, not verified against Overpass).

## Cutover record (2026-12-02, done)

* **How:** the old prod containers (`geoint-fortress-*`, project `geoint_fortress`, tag `fortress`) were STOPPED, not removed, and their folder `geoint/` is untouched: `docker start geoint-fortress-phoenix geoint-fortress-backend geoint-fortress-frontend`
  puts the old prod back (stop the new one first: it holds 8096/8443/6096). A pre-cutover copy of the old database is in `data-prod/backups-pre-cutover/`.
* **New prod:** this checkout, `GEOINT_ENV_FILE=.env.prod tools/geoint.sh ...`, project `geoint_prod`, tag `prod`, containers `geoint-prod-*`, UI 8096, HTTPS 8443, data in `data-prod/` (git-ignored, like every `.env.*`).
  Dev stays on `.env` (project `geoint_test`, :8196). One env file per stack; the compose file and the code are the same.
* **Data:** migrated by the new code on first start (`fortress_*` -> `monitoring_*`; the canonical change store also copies 114 runs / ~34k features of older results, and 123 runs are recalculated by the cloud/snow exclusion). Every old row is present (checked row by row).
  OSM history (3 Sep - now, two default areas) came from `tools/merge_osm_store.py` + `tools/clean_osm_store.py`; the 22 OSM alerts from `tools/copy_osm_alerts.py`.
* **SNSF:** the 8301 instances already framed `http://10.10.180.241:8096`; the 9002 SNSF got `VITE_SATELLITE_IMAGERY_URL=http://10.10.180.241:8096/` (its `.env`, backup beside it) and a rebuilt frontend + recreated backend. The feature check passes 23/23 through both 9002 and 8301 (`E2E_TRIGGER=0`).
* **Backups - read this:** GEOINT_BACKUP_DAILY / GEOINT_BACKUP_WEEKLY are applied literally by this code. The old prod env said 1 / 0, so the first backup of the new stack pruned the nine older nightly backups (22-30 Nov). `.env.prod` now says 7 / 4 (the documented default).
* **Night light:** off (`GEOINT_MODULES=mrs,osm`); the browser hides its workspace (the module list reaches it through the runtime config) and the ingest container does not acquire granules.
