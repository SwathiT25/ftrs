# SNSF Dev Snapshot — 27 Nov 2026

A description of everything in the SNSF development snapshot that was promoted to the
`Dev` branch and pushed to `origin` (`Kavin-kavi/Fotress_SICD.git`).

## At a glance

| Item | Value |
|---|---|
| Snapshot commit | `185d858` — *SNSF dev: full working-tree snapshot before promoting Dev* |
| Follow-up commit | `969cc36` — merge of upstream `Dev` (`70c6cd5`), no content change |
| Branch | `Dev` (tracks `origin/Dev`) |
| Scope | 608 files changed, +33,448 / -5,027 lines |
| Areas touched | `services/` (593), `frontend/` (151), `docs/` (12), `tools/` (10), root config (4) |
| Production | Not touched. Deployed from the separate `geoint` checkout only when you decide. |

## 1. Service layout and packaging

- The satellite imagery service is now split into a neutral core
  (`services/satellite_imagery_service/geoint`) and the customer add-on layer
  (`.../fortress`), where fortress imports only `geoint.sdk`.
- `services/ingestion_service` is a standalone service with its own Dockerfile,
  pyproject, trigger API, run ledger, feed scheduling and dead-letter handling.
- Python packages were renamed to `geoint` / `fortress`; the customer id `fortress_sicd`
  is preserved, so external contracts stay stable.
- Old `capabilities/` folders were folded into domain modules. The change-detection
  GPU entry point is now
  `geoint.modules.medium_resolution.change_detection.gpu.runner:app`.

## 2. Module re-layering

Every module follows `api/`, `application/`, `domain/`, `infrastructure/` — HTTP
handlers in `api/`, business logic in `application/`.

- **`imagery/`** — shared GIS foundation: `gis/`, `geoprocessing/`,
  `raster_processing/`, `vector_processing/`, `clipping/`, `reprojection/`,
  `stitching/`, `mosaics/`, `tiling/`, `validation/`, `cloud_store/` (NAS),
  `coordinate_systems/`, `spatial_indexing/`.
- **`medium_resolution/`** — alerts, flight detection, scans, change detection
  (engine / GPU / models / review / preprocessing / postprocessing), trend
  analysis, reports, store.
- **`nightlight/`** — clip, corridor, intensity, maritime, raster, RGB/export,
  spikes, region sheets, daily export, anomaly detection, trend analysis.
- **`osm/`** — diff processing, object histories, rules, geocoding, tiles, store.
- Database tables renamed `fortress_*` → `monitoring_*` with a transactional,
  idempotent first-start migration. No HTTP method/path changed (route inventory
  baseline is unchanged).

## 3. OSM Border Monitoring

- Watched areas can be managed/paused without deleting them; optional auto-watch
  of configured regions and monitored places.
- Live clustered map, changes log, per-object version history and a past-vs-now
  comparison of any two object versions (raw XML and map shape).
- Health model with verdict, checks, collector status, recent runs and daily chart.
- Ingestion parses OSM object histories as a stream (a 123 MB border relation
  previously needed over 1 GB and killed the container); oversized histories are
  reported instead of failing the area.
- Overpass query metadata fix and new OSM changeset worker.

## 4. Night-light support

- JPSS/NASA download and processing pipeline with retention, plus dev data paths.
- New India / neighbouring-country / EEZ / offshore-rig boundary reference files.
- Backend: region access, GeoTIFF reader, repository, dashboard, series/RGB export.
- Frontend: a full nightlight area in `frontend/fortress/src/nightlight/` with
  dashboards, border maps, calibration, data hub, events, intensity, maritime,
  region groups/admin, retention, RGB and trend panels.

## 5. Frontend

- Fortress: workspace switch, e-mail alerts dialog, OSM drawer/rail/operations
  pages, richer OSM monitor tabs (areas, analytics, changes, object detail,
  period picker, XML compare), admin corrections and user tools.
- GeoInt: workspace mode/snapshots, role groups, mosaic layer and scrubber dock,
  monitoring panels, change-detection defaults and tests, admin dialogs.
- Route handlers and UI stay contract-compatible with the existing API baseline.

## 6. Deployment and tooling

- `tools/geoint.sh` (doctor, up, status, backup, update with rollback, rollback),
  `tools/doctor.py` (preflight), `tools/models.py` + `weights/MANIFEST.json`,
  `tools/smoke.py`, `tools/run-tests.sh`, `tools/ci.sh`, `tools/test-stack.sh`.
- Environment-neutral `docker-compose.yml`, updated `.env.example`, `.gitignore`,
  `Dockerfile`s and frontend `nginx.conf`.
- Data feeds admin page, operator-triggered backup, read-only feature check,
  runbook in `docs/DEPLOY.md`.

## 7. Docs and tests

- New/updated: `docs/README.md`, `NIGHTLIGHT.md`, `NIGHTLIGHT_ALGORITHMS.md`,
  `JPSS_VS_SNSF_NIGHTLIGHT.md`, `OSM_MONITOR.md`, `RELEASE_NEXT.md`,
  `REVAMP_PROGRESS.md`, `RESTRUCTURE_PLAN.md`, `ROLES.md`, `restructure_map.html`.
- Unit/integration tests added or updated across ingestion, fortress, geoint and
  the frontend, including route inventory, OSM diff, nightlight engine/corridor,
  mosaic preview/tiles, role groups and workspace snapshots.

## 8. Git history notes

- The development work was authored on `snsf-fortress-copy` and fast-forwarded
  to `Dev` — no new branch, no merge commit at that step.
- GitHub's "Sync/Update fork" later replaced the fork's `Dev` with upstream's
  `70c6cd5`. The upstream merge was then merged back into local `Dev` as
  `969cc36`; its tree is byte-identical to `185d858`, so **no code was lost or
  changed** and no force-push was needed.
- `Dev` now matches `origin/Dev` and sits ahead of upstream, so another
  "Update fork" action is not expected. If GitHub offers it again, do **not** use
  it — it would overwrite `Dev`.

## 9. Safety / rollback

- Full pre-change backup: `/data/keerthana/Kavin/backups/geoint_snsf_20261127-184653`
  (taken at `1103c0e` with the original 564 pending changes).
- In-repo recovery tags: `pre-restructure-20261124-2145` and
  `pre-msr-nightlight-revamp-20261124-1701`.
- The production checkout (`/data/keerthana/Kavin/geoint`) was never pulled or
  modified during this work.
